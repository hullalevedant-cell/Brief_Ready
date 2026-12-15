"""Tests for reliable, transparent AI confirmation email drafting."""
import os
import tempfile
import threading
import time

os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(tempfile.mkdtemp(), "draft_test.db"))
os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("TEAM_PASSWORD", "")
os.environ.setdefault("DISABLE_AUTH", "true")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, inspect, text  # noqa: E402

from app import config, crews, extraction, pipeline  # noqa: E402
from app.db import Base, engine  # noqa: E402
from app.llm import LLMUnavailable  # noqa: E402
from app.main import app  # noqa: E402
from app.schemas import EmailParts, Extraction, FieldItem, QuestionOut, QuestionSet  # noqa: E402

client = TestClient(app)


@pytest.fixture(autouse=True)
def reset_db_and_config(monkeypatch):
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(config, "DISABLE_AUTH", True)
    monkeypatch.setattr(config, "TEAM_PASSWORD", "")
    yield


def _setup_project_with_confirmed_pages(monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract",
        lambda *a, **k: Extraction(
            items=[FieldItem(key="pages", value="5 pages", quote="5 pages", clarity="clear")]
        ),
    )
    p = client.post("/api/projects", json={"name": "Bakery Site", "type": "website", "customer": "Riya"}).json()
    client.post(f"/api/projects/{p['id']}/messages", json={"text": "We need 5 pages."})
    return p["id"]


def _ai_parts(gaps):
    return (
        QuestionSet(questions=[QuestionOut(key=g["key"], question=f"AI question for {g['key']}?") for g in gaps]),
        EmailParts(
            subject="Confirming Bakery Site",
            intro="Thanks for reaching out.",
            closing="Please reply to the numbered questions above.",
        ),
    )


def test_draft_success(monkeypatch):
    pid = _setup_project_with_confirmed_pages(monkeypatch)
    monkeypatch.setattr(crews, "write_email_parts", lambda name, cust, gaps: _ai_parts(gaps))

    res = client.post(f"/api/projects/{pid}/email/draft")
    assert res.status_code == 200
    data = res.json()
    assert data["source"] == "ai"
    assert data["fail_reason"] == ""
    e0 = data["emails"][0]
    assert e0["source"] == "ai"
    assert e0["fail_reason"] == ""
    assert e0["llm_used"] is True
    assert e0["subject"] == "Confirming Bakery Site"
    assert all(q["key"] != "pages" for q in e0["questions"])


def test_draft_failure_then_retry_success(monkeypatch):
    pid = _setup_project_with_confirmed_pages(monkeypatch)
    sleeps = []
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: sleeps.append(s))

    attempts = {"n": 0}

    def flaky_ai(name, cust, gaps):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise TimeoutError("Request timed out")
        return _ai_parts(gaps)

    monkeypatch.setattr(crews, "write_email_parts", flaky_ai)

    res = client.post(f"/api/projects/{pid}/email/draft")
    assert res.status_code == 200
    data = res.json()
    assert attempts["n"] == 3
    assert sleeps == [1.0, 3.0]
    assert data["source"] == "ai"
    assert data["fail_reason"] == ""
    assert data["emails"][0]["source"] == "ai"


def test_draft_all_retries_failed_gives_template_with_reason_and_retry_ai(monkeypatch):
    pid = _setup_project_with_confirmed_pages(monkeypatch)
    sleeps = []
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: sleeps.append(s))

    attempts = {"n": 0}

    def always_timeout(name, cust, gaps):
        attempts["n"] += 1
        raise TimeoutError("socket timed out")

    monkeypatch.setattr(crews, "write_email_parts", always_timeout)

    res = client.post(f"/api/projects/{pid}/email/draft")
    assert res.status_code == 200
    data = res.json()
    assert attempts["n"] == 3
    assert sleeps == [1.0, 3.0]
    assert data["source"] == "template"
    assert data["fail_reason"] == "AI service timed out"
    e0 = data["emails"][0]
    assert e0["source"] == "template"
    assert e0["fail_reason"] == "AI service timed out"
    assert e0["llm_used"] is False
    # Template fallback must never ask about confirmed fields and must keep numbered questions
    assert all(q["key"] != "pages" for q in e0["questions"])
    assert "1. " in e0["body"] and "2. " in e0["body"]

    # "Try AI again" when AI still fails -> keeps existing template draft without replacing
    retry_fail = client.post(f"/api/projects/{pid}/email/draft/retry").json()
    assert retry_fail["replaced"] is False
    assert retry_fail["fail_reason"] == "AI service timed out"
    assert len(retry_fail["emails"]) == 1
    assert retry_fail["emails"][0]["body"] == e0["body"]

    # "Try AI again" when AI succeeds -> replaces the draft in-place
    monkeypatch.setattr(crews, "write_email_parts", lambda name, cust, gaps: _ai_parts(gaps))
    retry_ok = client.post(f"/api/projects/{pid}/email/draft/retry").json()
    assert retry_ok["replaced"] is True
    assert retry_ok["source"] == "ai"
    assert retry_ok["fail_reason"] == ""
    assert len(retry_ok["emails"]) == 1
    assert retry_ok["emails"][0]["source"] == "ai"
    assert retry_ok["emails"][0]["subject"] == "Confirming Bakery Site"


def test_draft_missing_key_falls_back_immediately_with_reason(monkeypatch):
    pid = _setup_project_with_confirmed_pages(monkeypatch)
    sleeps = []
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: sleeps.append(s))

    def missing_key(name, cust, gaps):
        raise LLMUnavailable("GROQ_API_KEY is empty. Add it to your .env file.")

    monkeypatch.setattr(crews, "write_email_parts", missing_key)

    res = client.post(f"/api/projects/{pid}/email/draft")
    assert res.status_code == 200
    data = res.json()
    assert sleeps == []  # no retry backoff on missing API key
    assert data["source"] == "template"
    assert data["fail_reason"] == "API key missing or invalid"
    assert data["emails"][0]["source"] == "template"
    assert data["emails"][0]["fail_reason"] == "API key missing or invalid"


def test_draft_overall_timeout_caps_hang(monkeypatch):
    pid = _setup_project_with_confirmed_pages(monkeypatch)
    monkeypatch.setattr(pipeline, "DRAFT_AI_TIMEOUT_SECONDS", 0.15)
    monkeypatch.setattr(pipeline, "DRAFT_RETRY_DELAYS", (1.0, 3.0))

    def slow_ai(name, cust, gaps):
        time.sleep(0.5)
        return _ai_parts(gaps)

    monkeypatch.setattr(crews, "write_email_parts", slow_ai)

    t0 = time.monotonic()
    res = client.post(f"/api/projects/{pid}/email/draft")
    elapsed = time.monotonic() - t0
    assert res.status_code == 200
    assert elapsed < 1.0
    data = res.json()
    assert data["source"] == "template"
    assert data["fail_reason"] == "AI service timed out"


def test_draft_double_request_creates_only_one_draft(monkeypatch):
    pid = _setup_project_with_confirmed_pages(monkeypatch)
    calls = {"n": 0}
    started = threading.Event()
    release = threading.Event()

    def slow_ai_once(name, cust, gaps):
        calls["n"] += 1
        started.set()
        release.wait(timeout=2.0)
        return _ai_parts(gaps)

    monkeypatch.setattr(crews, "write_email_parts", slow_ai_once)

    results = []

    def post_draft():
        results.append(client.post(f"/api/projects/{pid}/email/draft"))

    t1 = threading.Thread(target=post_draft)
    t2 = threading.Thread(target=post_draft)
    t1.start()
    started.wait(timeout=2.0)
    t2.start()
    time.sleep(0.05)
    release.set()
    t1.join(timeout=3.0)
    t2.join(timeout=3.0)

    assert len(results) == 2
    assert all(r.status_code == 200 for r in results)
    assert calls["n"] == 1
    assert len(results[0].json()["emails"]) == 1
    assert len(results[1].json()["emails"]) == 1

    # Sequential duplicate request also returns the same single draft
    r3 = client.post(f"/api/projects/{pid}/email/draft")
    assert r3.status_code == 200
    assert calls["n"] == 1
    assert len(r3.json()["emails"]) == 1


def test_legacy_sqlite_migration_adds_email_source_and_fail_reason(monkeypatch):
    from app import db as db_mod

    db_path = os.path.join(tempfile.mkdtemp(), "legacy_emails.db")
    legacy_engine = create_engine("sqlite:///" + db_path)
    with legacy_engine.begin() as cx:
        cx.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, ptype TEXT, customer TEXT, created_at DATETIME)"))
        cx.execute(text("CREATE TABLE messages (id INTEGER PRIMARY KEY, project_id INTEGER, kind TEXT, text TEXT, created_at DATETIME)"))
        cx.execute(text("CREATE TABLE changes (id INTEGER PRIMARY KEY, project_id INTEGER, field_key TEXT, old_value TEXT, new_value TEXT, quote TEXT, message_id INTEGER, kind TEXT, status TEXT, reason TEXT, created_at DATETIME)"))
        cx.execute(text("CREATE TABLE emails (id INTEGER PRIMARY KEY, project_id INTEGER, round INTEGER, subject TEXT, body TEXT, questions TEXT, sent BOOLEAN, llm_used BOOLEAN, created_at DATETIME)"))
        cx.execute(text("INSERT INTO emails (id, project_id, round, subject, body, questions, sent, llm_used) VALUES (1, 1, 1, 'S', 'B', '[]', 0, 0)"))

    monkeypatch.setattr(db_mod, "engine", legacy_engine)
    db_mod.init_db()

    cols = [c["name"] for c in inspect(legacy_engine).get_columns("emails")]
    assert "source" in cols
    assert "fail_reason" in cols
    with legacy_engine.connect() as cx:
        src = cx.execute(text("SELECT source FROM emails WHERE id = 1")).scalar()
    assert src == "template"
    legacy_engine.dispose()
