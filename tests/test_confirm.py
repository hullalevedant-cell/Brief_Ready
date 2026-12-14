"""Tests for the public Customer Confirmation Page feature."""
import os
import tempfile

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(tempfile.mkdtemp(), "confirm_test.db"))

from app import config, crews, extraction  # noqa: E402
from app.db import Base, engine  # noqa: E402
from app.llm import LLMUnavailable  # noqa: E402
from app.main import app  # noqa: E402
from app.schemas import Extraction, FieldItem, Verdict, VerdictSet  # noqa: E402


@pytest.fixture(autouse=True)
def clean_db_and_config(monkeypatch):
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(config, "DISABLE_AUTH", False)
    monkeypatch.setattr(config, "TEAM_PASSWORD", "")
    yield


def make_client():
    return TestClient(app)


def register_lead(client):
    r = client.post(
        "/api/auth/register",
        json={"name": "Lead User", "email": "lead@example.com", "password": "password123", "role": "lead"},
    )
    assert r.status_code == 200
    return r.json()["user"]


def test_public_confirm_routes_no_auth_and_safe_fields(monkeypatch):
    def fake_extract(ptype, fields, message, kind, questions):
        return Extraction(
            items=[
                FieldItem(key="pages", value="5 pages", quote="We need 5 pages", clarity="clear"),
                FieldItem(
                    key="deadline",
                    value="soon",
                    quote="launch soon",
                    clarity="vague",
                    vague_reason="Internal team note: ask for exact date",
                ),
            ]
        )

    monkeypatch.setattr(extraction, "extract", fake_extract)

    team = make_client()
    register_lead(team)
    p1 = team.post(
        "/api/projects",
        json={"name": "Bakery Site", "type": "website", "customer": "Riya", "customer_email": "riya@secret.example"},
    ).json()
    team.post(f"/api/projects/{p1['id']}/messages", json={"text": "We need 5 pages and want to launch soon."})

    # Second project that must never leak
    team.post("/api/projects", json={"name": "Top Secret Project", "type": "mobile_app", "customer": "Hidden Corp"})

    token = p1["share_token"]
    assert token

    # Unauthenticated public client
    anon = make_client()
    assert anon.get("/confirm/does-not-exist").status_code == 404
    assert anon.get("/api/public/confirm/does-not-exist").status_code == 404

    page = anon.get(f"/confirm/{token}")
    assert page.status_code == 200
    assert "Brief Confirmation" in page.text

    res = anon.get(f"/api/public/confirm/{token}")
    assert res.status_code == 200
    data = res.json()
    assert data["name"] == "Bakery Site"
    assert data["customer"] == "Riya"
    assert data["type"] == "website"
    assert data["type_label"] == "Website"
    assert len(data["fields"]) == len(p1["fields"])

    pages_field = next(f for f in data["fields"] if f["key"] == "pages")
    assert pages_field["value"] == "5 pages"
    assert pages_field["status"] == "confirmed"
    assert pages_field["quote"] == "We need 5 pages"

    # Never expose internal notes, emails, owner info, or other projects
    raw_dump = res.text
    assert "Internal team note" not in raw_dump
    assert "riya@secret.example" not in raw_dump
    assert "Top Secret Project" not in raw_dump
    assert "Hidden Corp" not in raw_dump
    for sensitive_key in ("id", "owner_id", "owner_name", "customer_email", "messages", "emails", "pending", "history"):
        assert sensitive_key not in data
    for f in data["fields"]:
        assert "note" not in f
        assert "source_message_id" not in f


def test_public_confirm_approve_updates_status_and_logs_history():
    team = make_client()
    register_lead(team)
    p = team.post("/api/projects", json={"name": "Gym App", "type": "mobile_app", "customer": "Vikram"}).json()
    token = p["share_token"]

    anon = make_client()
    assert anon.post("/api/public/confirm/bad-token/approve").status_code == 404

    res = anon.post(f"/api/public/confirm/{token}/approve")
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["status"] == "customer_confirmed"
    assert body["customer_confirmed_at"] is not None
    assert body["project"]["customer_confirmed_at"] == body["customer_confirmed_at"]

    # Idempotent second call does not duplicate history
    res2 = anon.post(f"/api/public/confirm/{token}/approve")
    assert res2.status_code == 200

    full = team.get(f"/api/projects/{p['id']}").json()
    assert full["status"] == "customer_confirmed"
    assert full["customer_confirmed_at"] is not None
    confirms = [h for h in full["history"] if h["reason"] == "Confirmed by Customer"]
    assert len(confirms) == 1
    assert confirms[0]["new"] == "Confirmed by Customer"
    assert confirms[0]["actor_name"] == "Vikram"


def test_public_request_change_validates_and_queues_approval(monkeypatch):
    def fake_extract(ptype, fields, message, kind, questions):
        if kind == "request":
            return Extraction(items=[FieldItem(key="pages", value="5 pages", quote="5 pages", clarity="clear")])
        return Extraction(
            items=[
                FieldItem(key="pages", value="7 pages", quote="actually 7 pages", clarity="clear"),
                FieldItem(key="deadline", value="15 Jan 2027", quote="deadline 15 Jan 2027", clarity="clear"),
            ]
        )

    monkeypatch.setattr(extraction, "extract", fake_extract)
    monkeypatch.setattr(crews, "review_reply", lambda reply, q, props: VerdictSet(verdicts=[]))

    team = make_client()
    register_lead(team)
    p = team.post("/api/projects", json={"name": "Studio Site", "type": "website", "customer": "Meera"}).json()
    team.post(f"/api/projects/{p['id']}/messages", json={"text": "We want 5 pages."})
    token = p["share_token"]

    anon = make_client()
    # First confirm, then request a change
    assert anon.post(f"/api/public/confirm/{token}/approve").status_code == 200

    # Validation: empty message rejected
    assert anon.post(f"/api/public/confirm/{token}/request-change", json={"message": "   "}).status_code == 400
    assert anon.post("/api/public/confirm/bad-token/request-change", json={"message": "hello"}).status_code == 404

    req = anon.post(
        f"/api/public/confirm/{token}/request-change",
        json={"message": "We need actually 7 pages and deadline 15 Jan 2027."},
    )
    assert req.status_code == 200
    assert req.json()["pending_count"] == 2
    assert req.json()["project"]["status"] == "changes_requested"
    assert req.json()["project"]["customer_confirmed_at"] is None

    full = team.get(f"/api/projects/{p['id']}").json()
    assert len(full["pending"]) == 2
    assert all(item["kind"] == "customer_change_request" for item in full["pending"])
    assert all("Customer Change Request" in item["reason"] for item in full["pending"])
    assert {item["key"] for item in full["pending"]} == {"pages", "deadline"}
    assert any(h["reason"] == "Customer Change Request" and h["actor_name"] == "Meera" for h in full["history"])

    # Team approves one requested change -> field updates
    pages_change = next(item for item in full["pending"] if item["key"] == "pages")
    after = team.post(f"/api/projects/{p['id']}/changes/{pages_change['id']}/approve").json()
    pages_field = next(f for f in after["fields"] if f["key"] == "pages")
    assert pages_field["value"] == "7 pages"
    assert pages_field["status"] == "confirmed"


def test_public_request_change_fallback_when_llm_unavailable(monkeypatch):
    def no_llm(*args, **kwargs):
        raise LLMUnavailable("GROQ_API_KEY is not set")

    monkeypatch.setattr(extraction, "extract", no_llm)

    team = make_client()
    register_lead(team)
    p = team.post("/api/projects", json={"name": "Cafe App", "type": "website", "customer": "Asha"}).json()
    token = p["share_token"]

    anon = make_client()
    res = anon.post(
        f"/api/public/confirm/{token}/request-change",
        json={"message": "Please add dark mode and an Instagram feed."},
    )
    assert res.status_code == 200
    assert res.json()["pending_count"] == 1

    full = team.get(f"/api/projects/{p['id']}").json()
    assert len(full["pending"]) == 1
    item = full["pending"][0]
    assert item["label"] == "Customer Change Request"
    assert item["kind"] == "customer_change_request"
    assert item["quote"] == "Please add dark mode and an Instagram feed."
    assert any(h["reason"] == "Customer Change Request" for h in full["history"])

    # Team acknowledges ("Got it")
    cleared = team.post(f"/api/projects/{p['id']}/changes/{item['id']}/approve").json()
    assert cleared["pending"] == []


def test_legacy_db_migration_adds_share_token_and_backfills(monkeypatch):
    from sqlalchemy import create_engine, inspect, text
    from app import db as db_mod

    db_path = os.path.join(tempfile.mkdtemp(), "legacy_confirm.db")
    legacy_engine = create_engine("sqlite:///" + db_path)
    with legacy_engine.begin() as cx:
        cx.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, ptype TEXT, customer TEXT, created_at DATETIME)"))
        cx.execute(text("INSERT INTO projects (id, name, ptype, customer) VALUES (1, 'Legacy 1', 'website', 'A')"))
        cx.execute(text("INSERT INTO projects (id, name, ptype, customer) VALUES (2, 'Legacy 2', 'website', 'B')"))
        cx.execute(text("CREATE TABLE messages (id INTEGER PRIMARY KEY, project_id INTEGER, kind TEXT, text TEXT, created_at DATETIME)"))
        cx.execute(text("CREATE TABLE changes (id INTEGER PRIMARY KEY, project_id INTEGER, field_key TEXT, old_value TEXT, new_value TEXT, quote TEXT, message_id INTEGER, kind TEXT, status TEXT, reason TEXT, created_at DATETIME)"))

    monkeypatch.setattr(db_mod, "engine", legacy_engine)
    db_mod.init_db()

    insp = inspect(legacy_engine)
    cols = [c["name"] for c in insp.get_columns("projects")]
    assert "share_token" in cols
    assert "customer_confirmed_at" in cols
    assert "status" in cols
    with legacy_engine.connect() as cx:
        tokens = [row[0] for row in cx.execute(text("SELECT share_token FROM projects")).fetchall()]
    assert len(tokens) == 2 and all(tokens) and len(set(tokens)) == 2
    legacy_engine.dispose()
