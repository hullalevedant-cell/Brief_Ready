"""Tests for personal accounts, roles, demo login seeding, ownership, and ChangeHistory audit trail."""
import os
import tempfile

import pytest
from fastapi.testclient import TestClient

os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(tempfile.mkdtemp(), "auth_test.db"))

from app import config, crews, extraction  # noqa: E402
from app.db import Base, Change, Project, User, engine, SessionLocal  # noqa: E402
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


def test_auth_required_by_default():
    c = make_client()
    cfg = c.get("/api/config").json()
    assert cfg["auth_required"] is True
    assert c.get("/api/projects").status_code == 401
    assert c.get("/api/auth/me").status_code == 401
    assert c.post("/api/projects", json={"name": "X", "type": "website"}).status_code == 401


def test_register_login_me_and_logout():
    c = make_client()
    r = c.post(
        "/api/auth/register",
        json={"name": "Riya Sharma", "email": "Riya@Example.com", "password": "secret123", "role": "lead"},
    )
    assert r.status_code == 200
    user = r.json()["user"]
    assert user["name"] == "Riya Sharma"
    assert user["email"] == "riya@example.com"
    assert user["role"] == "lead"
    assert "br_session" in c.cookies

    # Password stored securely with bcrypt (not plaintext)
    with SessionLocal() as db:
        db_user = db.query(User).filter_by(email="riya@example.com").one()
        assert db_user.password_hash != "secret123"
        assert db_user.password_hash.startswith("$2")

    # Duplicate email rejected
    dup = c.post(
        "/api/auth/register",
        json={"name": "Other", "email": "riya@example.com", "password": "secret123"},
    )
    assert dup.status_code == 409

    # /me works with cookie
    me = c.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["email"] == "riya@example.com"

    # Logout clears session
    assert c.post("/api/auth/logout").status_code == 200
    assert c.get("/api/auth/me").status_code == 401

    # Wrong password rejected
    bad = c.post("/api/auth/login", json={"email": "riya@example.com", "password": "wrong"})
    assert bad.status_code == 401

    # Valid login restores session
    ok = c.post("/api/auth/login", json={"email": "riya@example.com", "password": "secret123"})
    assert ok.status_code == 200
    assert c.get("/api/auth/me").json()["user"]["name"] == "Riya Sharma"


def test_demo_login_creates_user_and_seeds_gym_app_once():
    c = make_client()
    r = c.post("/api/auth/demo-login")
    assert r.status_code == 200
    data = r.json()
    assert data["user"]["name"] == "Atharv (Demo Lead)"
    assert data["user"]["email"] == "demo@briefready.app"
    assert data["user"]["role"] == "lead"
    assert data["seeded"] is True

    projects = c.get("/api/projects").json()
    assert len(projects) == 1
    assert projects[0]["name"] == "Gym booking app"
    assert projects[0]["owner_name"] == "Atharv (Demo Lead)"

    proj = c.get(f"/api/projects/{projects[0]['id']}").json()
    statuses = {f["status"] for f in proj["fields"]}
    assert {"confirmed", "unclear", "missing"}.issubset(statuses)

    # Calling demo-login again does not duplicate the seeded project
    c2 = make_client()
    r2 = c2.post("/api/auth/demo-login").json()
    assert r2["seeded"] is False
    assert len(c2.get("/api/projects").json()) == 1


def test_team_password_fallback_and_disable_auth(monkeypatch):
    monkeypatch.setattr(config, "TEAM_PASSWORD", "legacy-pass")
    c = make_client()
    assert c.get("/api/config").json()["team_password_enabled"] is True
    assert c.get("/api/projects").status_code == 401
    assert c.get("/api/projects", headers={"X-Team-Password": "wrong"}).status_code == 401
    ok = c.get("/api/projects", headers={"X-Team-Password": "legacy-pass"})
    assert ok.status_code == 200

    monkeypatch.setattr(config, "TEAM_PASSWORD", "")
    monkeypatch.setattr(config, "DISABLE_AUTH", True)
    assert c.get("/api/config").json()["auth_required"] is False
    assert c.get("/api/projects").status_code == 200
    assert c.get("/api/auth/me").json()["user"] is None


def test_project_ownership_filter_and_audit_trail(monkeypatch):
    def fake_extract(ptype, fields, message, kind, questions):
        if kind == "request":
            return Extraction(
                items=[FieldItem(key="pages", value="5 pages", quote="5 pages", clarity="clear")]
            )
        return Extraction(
            items=[
                FieldItem(key="pages", value="7 pages", quote="actually 7 pages", clarity="clear"),
                FieldItem(key="budget", value="maybe 20k", quote="maybe 20k", clarity="vague", vague_reason="maybe"),
            ]
        )

    monkeypatch.setattr(extraction, "extract", fake_extract)
    monkeypatch.setattr(
        crews,
        "review_reply",
        lambda reply, q, props: VerdictSet(verdicts=[Verdict(key="budget", verdict="ambiguous", reason="maybe")]),
    )

    alice = make_client()
    alice.post("/api/auth/register", json={"name": "Alice Lead", "email": "alice@test.app", "password": "password1", "role": "lead"})
    p_alice = alice.post("/api/projects", json={"name": "Alice Site", "type": "website", "customer": "Acme"}).json()
    assert p_alice["owner_name"] == "Alice Lead"

    bob = make_client()
    bob.post("/api/auth/register", json={"name": "Bob Member", "email": "bob@test.app", "password": "password2", "role": "member"})
    p_bob = bob.post("/api/projects", json={"name": "Bob Store", "type": "online_store", "customer": "Beta"}).json()
    assert p_bob["owner_name"] == "Bob Member"

    all_for_bob = bob.get("/api/projects").json()
    assert {p["name"] for p in all_for_bob} == {"Bob Store"}
    mine_for_bob = bob.get("/api/projects?mine=true").json()
    assert [p["name"] for p in mine_for_bob] == ["Bob Store"]

    # User B (member) cannot read or edit User A's project
    alice_pid = p_alice["id"]
    assert bob.get(f"/api/projects/{alice_pid}").status_code == 403
    assert bob.patch(f"/api/projects/{alice_pid}/fields/goal", json={"value": "Hacked"}).status_code == 403
    assert bob.delete(f"/api/projects/{alice_pid}").status_code == 403
    assert bob.post(f"/api/projects/{alice_pid}/messages", json={"text": "hi"}).status_code == 403
    assert bob.post(f"/api/projects/{alice_pid}/email/draft").status_code == 403
    assert bob.get(f"/api/projects/{alice_pid}/brief").status_code == 403
    assert bob.get(f"/api/projects/{alice_pid}/share-link").status_code == 403
    assert bob.post(f"/api/projects/{alice_pid}/share-link/revoke").status_code == 403

    # Lead (Alice) can access all projects and edit/approve/reject on Bob's project
    all_for_alice = alice.get("/api/projects").json()
    assert {p["name"] for p in all_for_alice} == {"Alice Site", "Bob Store"}

    bob_pid = p_bob["id"]
    edited = alice.patch(f"/api/projects/{bob_pid}/fields/goal", json={"value": "Increase bookings"}).json()
    assert any(h["key"] == "goal" and h["actor_name"] == "Alice Lead" for h in edited["history"])

    bob.post(f"/api/projects/{bob_pid}/messages", json={"text": "We need 5 pages."})
    res = bob.post(f"/api/projects/{bob_pid}/messages", json={"text": "actually 7 pages, budget maybe 20k"}).json()
    pending = res["project"]["pending"]
    conflict = next(x for x in pending if x["kind"] == "conflict")
    ambiguous = next(x for x in pending if x["kind"] == "ambiguous")

    after_approve = alice.post(f"/api/projects/{bob_pid}/changes/{conflict['id']}/approve").json()
    assert any(
        h["key"] == "pages" and h["actor_name"] == "Alice Lead" and "Approved by Alice Lead" in h["reason"]
        for h in after_approve["history"]
    )

    after_reject = bob.post(f"/api/projects/{bob_pid}/changes/{ambiguous['id']}/reject").json()
    assert any(
        h["key"] == "budget" and h["status"] == "rejected" and h["actor_name"] == "Bob Member" and "Rejected by Bob Member" in h["reason"]
        for h in after_reject["history"]
    )


def test_role_rules_reviewer_and_unauthenticated(monkeypatch):
    def fake_extract(ptype, fields, message, kind, questions):
        if kind == "request":
            return Extraction(items=[FieldItem(key="pages", value="5 pages", quote="5 pages", clarity="clear")])
        return Extraction(items=[FieldItem(key="pages", value="8 pages", quote="actually 8 pages", clarity="clear")])

    monkeypatch.setattr(extraction, "extract", fake_extract)
    monkeypatch.setattr(crews, "review_reply", lambda reply, q, props: VerdictSet(verdicts=[]))

    # Unauthenticated gets 401
    anon = make_client()
    assert anon.get("/api/projects").status_code == 401
    assert anon.get("/api/projects/1").status_code == 401
    assert anon.patch("/api/projects/1/fields/pages", json={"value": "x"}).status_code == 401

    # Lead creates a project
    lead = make_client()
    lead.post("/api/auth/register", json={"name": "Lead", "email": "lead@test.app", "password": "password1", "role": "lead"})
    p_lead = lead.post("/api/projects", json={"name": "Lead Project", "type": "website"}).json()

    # Reviewer creates own project: can view & approve/reject, cannot edit field values or delete
    rev = make_client()
    rev.post("/api/auth/register", json={"name": "Rev", "email": "rev@test.app", "password": "password1", "role": "reviewer"})
    assert rev.get(f"/api/projects/{p_lead['id']}").status_code == 403

    p_rev = rev.post("/api/projects", json={"name": "Rev Project", "type": "website"}).json()
    rpid = p_rev["id"]
    assert rev.get(f"/api/projects/{rpid}").status_code == 200
    assert rev.patch(f"/api/projects/{rpid}/fields/pages", json={"value": "10"}).status_code == 403
    assert rev.patch(f"/api/projects/{rpid}", json={"customer": "New"}).status_code == 403
    assert rev.delete(f"/api/projects/{rpid}").status_code == 403

    rev.post(f"/api/projects/{rpid}/messages", json={"text": "We want 5 pages."})
    res = rev.post(f"/api/projects/{rpid}/messages", json={"text": "actually 8 pages."}).json()
    cid = res["project"]["pending"][0]["id"]
    approved = rev.post(f"/api/projects/{rpid}/changes/{cid}/approve")
    assert approved.status_code == 200
    assert approved.json()["pending"] == []


def test_cookie_security_flags_and_jwt_secret_warning(caplog):
    import importlib
    c = make_client()

    # HTTP request: HttpOnly, SameSite=lax, not Secure
    r_http = c.post("/api/auth/register", json={"name": "U1", "email": "u1@test.app", "password": "password1"})
    assert r_http.status_code == 200
    cookie_http = r_http.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie_http
    assert "samesite=lax" in cookie_http
    assert "; secure" not in cookie_http

    # HTTPS request (via X-Forwarded-Proto): includes Secure
    r_https = c.post(
        "/api/auth/login",
        json={"email": "u1@test.app", "password": "password1"},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert r_https.status_code == 200
    cookie_https = r_https.headers.get("set-cookie", "").lower()
    assert "httponly" in cookie_https
    assert "samesite=lax" in cookie_https
    assert "secure" in cookie_https

    # Default JWT_SECRET with DISABLE_AUTH=False logs a warning on config load
    with caplog.at_level("WARNING", logger="briefready"):
        importlib.reload(config)
    assert any("JWT_SECRET" in rec.message for rec in caplog.records)


def test_init_db_migrates_legacy_sqlite_schema(monkeypatch):
    from sqlalchemy import create_engine, inspect, text
    from app import db as db_mod

    db_path = os.path.join(tempfile.mkdtemp(), "legacy.db")
    legacy_engine = create_engine("sqlite:///" + db_path)
    with legacy_engine.begin() as cx:
        cx.execute(text("CREATE TABLE projects (id INTEGER PRIMARY KEY, name TEXT, ptype TEXT, customer TEXT, created_at DATETIME)"))
        cx.execute(text("CREATE TABLE messages (id INTEGER PRIMARY KEY, project_id INTEGER, kind TEXT, text TEXT, created_at DATETIME)"))
        cx.execute(text("CREATE TABLE changes (id INTEGER PRIMARY KEY, project_id INTEGER, field_key TEXT, old_value TEXT, new_value TEXT, quote TEXT, message_id INTEGER, kind TEXT, status TEXT, reason TEXT, created_at DATETIME)"))

    monkeypatch.setattr(db_mod, "engine", legacy_engine)
    db_mod.init_db()

    insp = inspect(legacy_engine)
    assert "owner_id" in [c["name"] for c in insp.get_columns("projects")]
    assert "actor_name" in [c["name"] for c in insp.get_columns("changes")]
    assert "users" in insp.get_table_names()
    legacy_engine.dispose()
