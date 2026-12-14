"""Tests run without a Groq key: the AI steps are replaced by fakes, everything else is real."""
import os, tempfile
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(tempfile.mkdtemp(), "t.db")
os.environ["GROQ_API_KEY"] = "test-key"
os.environ["TEAM_PASSWORD"] = ""
os.environ["DISABLE_AUTH"] = "true"

import pytest
from fastapi.testclient import TestClient
from app import config, crews, extraction, pipeline
from app.main import app
from app.schemas import EmailParts, Extraction, FieldItem, QuestionOut, QuestionSet, Verdict, VerdictSet

client = TestClient(app)
REQ = "Build a modern website quickly. It needs 5 pages and a contact form. I will send the photos later."


def fake_extract(ptype, fields, message, kind, questions):
    if kind == "request":
        return Extraction(items=[
            FieldItem(key="pages", value="5 pages", quote="It needs 5 pages", clarity="clear"),
            FieldItem(key="features", value="Contact form", quote="a contact form", clarity="clear"),
            FieldItem(key="deadline", value="quickly", quote="Build a modern website quickly", clarity="vague", vague_reason="quickly"),
            FieldItem(key="budget", value="10000 rupees", quote="my budget is 10000", clarity="clear"),  # invented quote
        ])
    if "ok sure" in message:
        return Extraction(items=[], general_agreement=True)
    return Extraction(items=[
        FieldItem(key="deadline", value="20 December 2026", quote="by 20 December", clarity="clear"),
        FieldItem(key="pages", value="7 pages", quote="actually 7 pages", clarity="clear"),
        FieldItem(key="budget", value="around 20k maybe", quote="around 20k maybe", clarity="vague", vague_reason="maybe"),
    ])


@pytest.fixture(autouse=True)
def patch_ai(monkeypatch):
    monkeypatch.setattr(config, "DISABLE_AUTH", True)
    monkeypatch.setattr(config, "TEAM_PASSWORD", "")
    monkeypatch.setattr(extraction, "extract", fake_extract)
    monkeypatch.setattr(crews, "write_email_parts", lambda name, cust, gaps: (
        QuestionSet(questions=[QuestionOut(key=g["key"], question=f"Please tell us about {g['label'].lower()}.") for g in gaps]),
        EmailParts(subject="Confirming your project", intro="Thanks for the request.", closing="Please reply to the numbered questions.")))
    monkeypatch.setattr(crews, "review_reply", lambda reply, q, props: VerdictSet(verdicts=[Verdict(key="budget", verdict="ambiguous", reason="maybe")]))


def new_project():
    r = client.post("/api/projects", json={"name": "Bakery site", "type": "website", "customer": "Riya"})
    assert r.status_code == 200
    return r.json()["id"]


def field(p, key):
    return next(f for f in p["fields"] if f["key"] == key)


def test_first_message_fills_fields_and_drops_invented_quotes():
    pid = new_project()
    r = client.post(f"/api/projects/{pid}/messages", json={"text": REQ}).json()
    p = r["project"]
    assert field(p, "pages")["status"] == "confirmed" and field(p, "pages")["quote"] == "It needs 5 pages"
    assert field(p, "deadline")["status"] == "unclear"
    assert field(p, "budget")["status"] == "missing"  # invented quote was discarded
    assert [d["key"] for d in r["result"]["discarded"]] == ["budget"]
    assert field(p, "goal")["status"] == "missing"


def test_email_cycle_conflict_and_approval():
    pid = new_project()
    client.post(f"/api/projects/{pid}/messages", json={"text": REQ})
    p = client.post(f"/api/projects/{pid}/email/draft").json()
    e = p["emails"][0]
    assert "It needs 5 pages" in e["body"] and "1." in e["body"] and "Confirming your project" == e["subject"]
    assert all(q["key"] != "pages" for q in e["questions"])  # confirmed fields are not asked again
    p = client.post(f"/api/emails/{e['id']}/sent").json()
    assert field(p, "goal")["status"] == "awaiting" and field(p, "deadline")["status"] == "awaiting"

    reply = "Deadline is by 20 December. Actually 7 pages. Budget around 20k maybe."
    r = client.post(f"/api/projects/{pid}/messages", json={"text": reply}).json()
    p = r["project"]
    assert r["result"]["kind"] == "reply"
    assert field(p, "deadline")["status"] == "confirmed" and field(p, "deadline")["value"] == "20 December 2026"
    assert field(p, "pages")["value"] == "5 pages"  # the conflict is NOT applied silently
    kinds = sorted(c["kind"] for c in p["pending"])
    assert kinds == ["ambiguous", "conflict"]
    assert field(p, "budget")["status"] == "awaiting"

    conflict = next(c for c in p["pending"] if c["kind"] == "conflict")
    p = client.post(f"/api/projects/{pid}/changes/{conflict['id']}/approve").json()
    assert field(p, "pages")["value"] == "7 pages"
    amb = next(c for c in p["pending"] if c["kind"] == "ambiguous")
    p = client.post(f"/api/projects/{pid}/changes/{amb['id']}/reject").json()
    assert field(p, "budget")["status"] == "awaiting" and not p["pending"]
    assert any(h["key"] == "pages" and h["old"] == "5 pages" for h in p["history"])


def test_general_agreement_never_confirms():
    pid = new_project()
    client.post(f"/api/projects/{pid}/messages", json={"text": REQ})
    p = client.post(f"/api/projects/{pid}/messages", json={"text": "ok sure sounds good"}).json()["project"]
    assert len(p["pending"]) == 1 and p["pending"][0]["key"] == ""
    assert p["summary"]["counts"]["confirmed"] == 2


def test_team_edit_ready_and_brief():
    pid = new_project()
    p = client.get(f"/api/projects/{pid}").json()
    for f in p["fields"]:
        if f["required"]:
            p = client.patch(f"/api/projects/{pid}/fields/{f['key']}", json={"value": "x"}).json()
    assert p["summary"]["ready"] and p["summary"]["progress"] == 100
    md = client.get(f"/api/projects/{pid}/brief").text
    assert md.startswith("# Project brief: Bakery site") and "Confirmed" in md
    assert client.post(f"/api/projects/{pid}/email/draft").status_code == 400  # nothing left to ask


def test_dashboard_lists_projects_and_delete():
    pid = new_project()
    assert any(x["id"] == pid for x in client.get("/api/projects").json())
    assert client.delete(f"/api/projects/{pid}").status_code == 200
    assert client.get(f"/api/projects/{pid}").status_code == 404


def test_email_falls_back_when_crew_fails(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("crew down")
    monkeypatch.setattr(crews, "write_email_parts", boom)
    pid = new_project()
    client.post(f"/api/projects/{pid}/messages", json={"text": REQ})
    e = client.post(f"/api/projects/{pid}/email/draft").json()["emails"][0]
    assert e["llm_used"] is False and "What we still need from you" in e["body"]


def test_crewai_crews_build():
    pytest.importorskip("crewai")
    assert len(crews.build_email_crew().tasks) == 2
    assert len(crews.build_review_crew().tasks) == 1


def test_quote_verifier():
    from app.verify import quote_in_text
    assert quote_in_text("it needs 5   pages", "It needs 5 pages and more")
    assert quote_in_text("I\u2019ll send", "I'll send the photos")
    assert quote_in_text("needs ... contact form", "It needs 5 pages and a contact form")
    assert not quote_in_text("budget is 10000", REQ)


# ---------------- optional email integration ----------------
def test_strip_quoted_and_parse_reply():
    from app import mailer
    raw = (b"From: Riya <riya@example.com>\nTo: me@x.com\nSubject: Re: Questions [BR-1]\nMessage-ID: <abc@mail>\n"
           b"Content-Type: text/plain; charset=utf-8\n\nDeadline is by 20 December.\n\nOn Mon, 1 Dec 2026, Team wrote:\n> 1. When is the deadline?\n> thanks\n")
    r = mailer.parse_reply(raw)
    assert r["from"] == "riya@example.com" and r["ext_id"] == "<abc@mail>"
    assert r["text"] == "Deadline is by 20 December."
    assert mailer.strip_quoted("Yes\n> old\nNo more") == "Yes\nNo more"


def test_send_and_check_replies_with_mocked_mail(monkeypatch):
    from app import mailer
    sent = []
    monkeypatch.setattr(mailer, "send_email", lambda to, subj, body, pid: sent.append((to, subj, pid)))
    monkeypatch.setattr(mailer, "smtp_ready", lambda: True)
    pid = client.post("/api/projects", json={"name": "Mail test", "type": "website", "customer": "Riya", "customer_email": "riya@example.com"}).json()["id"]
    client.post(f"/api/projects/{pid}/messages", json={"text": REQ})
    e = client.post(f"/api/projects/{pid}/email/draft").json()["emails"][0]
    p = client.post(f"/api/emails/{e['id']}/send").json()
    assert sent == [("riya@example.com", "Confirming your project", pid)]
    assert field(p, "goal")["status"] == "awaiting"

    inbox = [{"ext_id": "<m1@x>", "from": "riya@example.com", "subject": "", "text": "Deadline is by 20 December."}]
    monkeypatch.setattr(mailer, "fetch_replies", lambda pid_, frm="": inbox)
    r = client.post(f"/api/projects/{pid}/replies/check").json()
    assert r["check"]["new_replies"] == 1
    assert field(r["project"], "deadline")["status"] == "confirmed"
    r2 = client.post(f"/api/projects/{pid}/replies/check").json()  # the same email is not read twice
    assert r2["check"]["new_replies"] == 0 and r2["check"]["already_read"] == 1


def test_send_needs_customer_email(monkeypatch):
    from app import mailer
    monkeypatch.setattr(mailer, "smtp_ready", lambda: True)
    pid = new_project()
    client.post(f"/api/projects/{pid}/messages", json={"text": REQ})
    e = client.post(f"/api/projects/{pid}/email/draft").json()["emails"][0]
    assert client.post(f"/api/emails/{e['id']}/send").status_code == 400
    p = client.patch(f"/api/projects/{pid}", json={"customer_email": "a@b.com"}).json()
    assert p["customer_email"] == "a@b.com"


def test_email_features_off_by_default():
    cfg = client.get("/api/config").json()
    assert cfg["smtp_ready"] is False and cfg["imap_ready"] is False and cfg["smtp_user"] == ""


def test_gmail_defaults_from_user_and_password(monkeypatch):
    monkeypatch.setattr(config, "SMTP_HOST", "")
    monkeypatch.setattr(config, "IMAP_HOST", "")
    monkeypatch.setattr(config, "SMTP_FROM", "")
    monkeypatch.setattr(config, "IMAP_USER", "")
    monkeypatch.setattr(config, "IMAP_PASSWORD", "")
    monkeypatch.setattr(config, "SMTP_USER", "demo.inbox@gmail.com")
    monkeypatch.setattr(config, "SMTP_PASSWORD", "app-secret-1234")
    cfg = client.get("/api/config").json()
    assert cfg["smtp_ready"] is True
    assert cfg["imap_ready"] is True
    assert cfg["smtp_user"] == "demo.inbox@gmail.com"
    assert "app-secret-1234" not in str(cfg)


def test_strip_multiline_gmail_quote():
    from app import mailer
    raw = (
        "Deadline is by 20 December.\n\n"
        "On Mon, Dec 14, 2026 at 5:15 PM BriefReady <demo@gmail.com>\n"
        "wrote:\n\n"
        "> Hi there,\n"
        "> Please tell us the deadline.\n"
    )
    assert mailer.strip_quoted(raw) == "Deadline is by 20 December."


def test_send_accepts_recipient_override_and_adds_br_tag(monkeypatch):
    import smtplib
    from app import mailer
    sent_msgs = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=30):
            self.host, self.port = host, port
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def starttls(self):
            pass
        def login(self, u, p):
            pass
        def send_message(self, msg):
            sent_msgs.append(msg)

    monkeypatch.setattr(config, "SMTP_USER", "connected@gmail.com")
    monkeypatch.setattr(config, "SMTP_PASSWORD", "app-pw")
    monkeypatch.setattr(config, "SMTP_HOST", "")
    monkeypatch.setattr(config, "SMTP_FROM", "")
    monkeypatch.setattr(smtplib, "SMTP", FakeSMTP)

    pid = new_project()
    client.post(f"/api/projects/{pid}/messages", json={"text": REQ})
    e = client.post(f"/api/projects/{pid}/email/draft").json()["emails"][0]
    p = client.post(f"/api/emails/{e['id']}/send", json={"customer_email": "judge@personal.com"}).json()
    assert p["customer_email"] == "judge@personal.com"
    assert len(sent_msgs) == 1
    assert sent_msgs[0]["To"] == "judge@personal.com"
    assert sent_msgs[0]["From"] == "connected@gmail.com"
    assert f"[BR-{pid}]" in sent_msgs[0]["Subject"]
    assert sent_msgs[0]["X-BriefReady-Outbound"] == "1"


def test_fetch_replies_searches_unseen_and_marks_seen(monkeypatch):
    import imaplib
    from app import mailer
    calls = []

    outbound_raw = (
        b"From: connected@gmail.com\nTo: judge@personal.com\n"
        b"Subject: Confirming your project [BR-7]\nMessage-ID: <out@gmail>\n"
        b"X-BriefReady-Outbound: 1\nContent-Type: text/plain; charset=utf-8\n\nHi there\n"
    )
    reply_raw = (
        b"From: judge@personal.com\nTo: connected@gmail.com\n"
        b"Subject: Re: Confirming your project [BR-7]\nMessage-ID: <rep@gmail>\n"
        b"In-Reply-To: <out@gmail>\nContent-Type: text/plain; charset=utf-8\n\n"
        b"Deadline is by 20 December.\n\nOn Mon, Dec 14, 2026 BriefReady <connected@gmail.com>\nwrote:\n> Hi there\n"
    )

    class FakeIMAP:
        def __init__(self, host, port):
            pass
        def login(self, u, p):
            calls.append(("login", u))
        def select(self, box):
            calls.append(("select", box))
        def search(self, charset, *criteria):
            calls.append(("search", criteria))
            return "OK", [b"1 2"]
        def fetch(self, num, parts):
            raw = outbound_raw if num == b"1" else reply_raw
            return "OK", [(b"RFC822", raw)]
        def store(self, num, mode, flags):
            calls.append(("store", num, flags))
        def logout(self):
            pass

    monkeypatch.setattr(config, "SMTP_USER", "connected@gmail.com")
    monkeypatch.setattr(config, "SMTP_PASSWORD", "app-pw")
    monkeypatch.setattr(config, "IMAP_USER", "")
    monkeypatch.setattr(config, "IMAP_PASSWORD", "")
    monkeypatch.setattr(config, "IMAP_HOST", "")
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeIMAP)

    replies = mailer.fetch_replies(7)
    assert len(replies) == 1
    assert replies[0]["ext_id"] == "<rep@gmail>"
    assert replies[0]["text"] == "Deadline is by 20 December."
    assert ("search", ("UNSEEN", "SUBJECT", '"[BR-7]"')) in calls
    assert ("store", b"2", "\\Seen") in calls
    assert ("store", b"1", "\\Seen") not in calls


def test_simulate_reply_uses_same_reply_pipeline(monkeypatch):
    from app import db as db_mod
    pid = new_project()
    client.post(f"/api/projects/{pid}/messages", json={"text": REQ})

    # Verify auto-generated simulated reply contains realistic answers + quoted history, and quoted history is stripped
    with db_mod.SessionLocal() as db:
        proj = db.get(db_mod.Project, pid)
        sim_text = pipeline.build_simulated_reply(proj)
        assert "15 March 2027" in sim_text and "On Mon," in sim_text

    # Test with realistic extraction matching the simulated reply text
    def sim_extract(ptype, fields, message, kind, questions):
        assert "On Mon," not in message  # quoted email history was stripped before AI ran
        return Extraction(items=[
            FieldItem(key="deadline", value="15 March 2027", quote="by 15 March 2027", clarity="clear"),
            FieldItem(key="pages", value="8 pages", quote="8 pages total", clarity="clear"),
            FieldItem(key="design_refs", value="clean and dark like Cult.fit", quote="maybe something clean and dark like Cult.fit", clarity="vague", vague_reason="maybe, clean"),
        ])

    monkeypatch.setattr(extraction, "extract", sim_extract)
    monkeypatch.setattr(crews, "review_reply", lambda reply, q, props: VerdictSet(verdicts=[Verdict(key="design_refs", verdict="ambiguous", reason="maybe")]))

    r = client.post(f"/api/projects/{pid}/replies/simulate")
    assert r.status_code == 200
    data = r.json()
    p = data["project"]
    assert data["result"]["kind"] == "reply"
    assert field(p, "deadline")["status"] == "confirmed"
    assert field(p, "deadline")["value"] == "15 March 2027"
    assert sorted(c["kind"] for c in p["pending"]) == ["ambiguous", "conflict"]
    assert any(m["kind"] == "reply" and "On Mon," not in m["text"] for m in p["messages"])
