from collections import deque
import html
import json
from pathlib import Path
import threading
import time
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session
from . import auth as auth_mod
from . import config, mailer, pipeline
from .auth import AuthPrincipal, get_db, require_auth
from .db import Change, EmailDraft, Message, Project, ShareLink, User, init_db
from .llm import LLMUnavailable, llm_ready
from .templates_data import TYPES

app = FastAPI(title="BriefReady")
init_db()
STATIC = Path(__file__).resolve().parent.parent / "static"


def auth(
    request: Request,
    db: Session = Depends(get_db),
    x_team_password: str = Header(default=""),
) -> AuthPrincipal | None:
    return require_auth(request, db, x_team_password)


def require_project_access(p: Project, user: AuthPrincipal | None) -> Project:
    if user is None or user.role == "lead":
        return p
    if p.owner_id is None or p.owner_id != user.id:
        raise HTTPException(403, "You do not have access to this project.")
    return p


def require_not_reviewer(user: AuthPrincipal | None, action: str = "perform this action") -> None:
    if user is not None and user.role == "reviewer":
        raise HTTPException(403, f"Reviewers cannot {action}.")


def project_or_404(db: Session, pid: int, user: AuthPrincipal | None = None) -> Project:
    p = db.get(Project, pid)
    if not p:
        raise HTTPException(404, "Project not found")
    return require_project_access(p, user)


_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_BUCKETS: dict[tuple[str, str], deque[float]] = {}


def check_rate_limit(request: Request, bucket: str, limit: int = 60, window: float = 60.0) -> None:
    ip = request.client.host if request.client else "unknown"
    now_ts = time.monotonic()
    key = (ip, bucket)
    with _RATE_LIMIT_LOCK:
        q = _RATE_LIMIT_BUCKETS.setdefault(key, deque())
        while q and now_ts - q[0] > window:
            q.popleft()
        if len(q) >= limit:
            raise HTTPException(429, "Too many requests. Please wait a moment and try again.")
        q.append(now_ts)


def resolve_share_link(db: Session, token: str) -> tuple[ShareLink | None, Project | None, str]:
    tok = (token or "").strip()
    if not tok:
        return None, None, "invalid"
    link = db.query(ShareLink).filter_by(token=tok).first()
    if link:
        if link.revoked:
            return link, None, "revoked"
        p = db.get(Project, link.project_id)
        if not p:
            return None, None, "invalid"
        return link, p, "ok"
    p = db.query(Project).filter_by(share_token=tok).first()
    if p:
        return None, p, "ok"
    return None, None, "invalid"


def public_project_or_404(db: Session, share_token: str) -> Project:
    _, p, state = resolve_share_link(db, share_token)
    if state == "revoked":
        raise HTTPException(410, "This confirmation link has been revoked.")
    if state != "ok" or not p:
        raise HTTPException(404, "Confirmation link not found")
    return p


def public_view(p: Project) -> dict:
    return {
        "name": p.name,
        "customer": p.customer,
        "type": p.ptype,
        "type_label": TYPES[p.ptype]["label"],
        "status": p.status,
        "customer_confirmed_at": iso(p.customer_confirmed_at),
        "summary": pipeline.summarize(p),
        "fields": [
            {
                "key": f.key,
                "label": f.label,
                "hint": f.hint,
                "required": f.required,
                "value": f.value,
                "status": f.status,
                "quote": f.quote,
            }
            for f in p.fields
        ],
    }


def iso(d):
    return d.isoformat() if d else None


def full(db: Session, p: Project) -> dict:
    changes = db.query(Change).filter_by(project_id=p.id).order_by(Change.id.desc()).all()
    owner_name = p.owner.name if p.owner else "Unassigned"
    active_link = (
        db.query(ShareLink)
        .filter_by(project_id=p.id, revoked=False)
        .order_by(ShareLink.id.desc())
        .first()
    )
    tok = active_link.token if active_link else p.share_token
    return {
        "id": p.id, "name": p.name, "type": p.ptype, "type_label": TYPES[p.ptype]["label"], "customer": p.customer,
        "customer_email": p.customer_email,
        "owner_id": p.owner_id,
        "owner_name": owner_name,
        "share_token": tok,
        "share_link": {
            "token": tok,
            "url": f"/c/{tok}" if tok else "",
            "created_at": iso(active_link.created_at) if active_link else iso(p.created_at),
            "revoked": active_link.revoked if active_link else False,
        },
        "status": p.status,
        "customer_confirmed_at": iso(p.customer_confirmed_at),
        "summary": pipeline.summarize(p),
        "fields": [{"key": f.key, "label": f.label, "hint": f.hint, "required": f.required, "value": f.value,
                    "quote": f.quote, "note": f.note, "status": f.status} for f in p.fields],
        "messages": [{"id": m.id, "kind": m.kind, "text": m.text, "at": iso(m.created_at)}
                     for m in db.query(Message).filter_by(project_id=p.id).order_by(Message.id)],
        "emails": [
            {
                "id": e.id,
                "round": e.round,
                "subject": e.subject,
                "body": e.body,
                "sent": e.sent,
                "llm_used": e.llm_used,
                "source": e.source or ("ai" if e.llm_used else "template"),
                "fail_reason": "" if (e.source == "ai" or (not e.source and e.llm_used)) else (e.fail_reason or ""),
                "questions": json.loads(e.questions),
                "at": iso(e.created_at),
            }
            for e in db.query(EmailDraft).filter_by(project_id=p.id).order_by(EmailDraft.id.desc())
        ],
        "pending": [c_dict(c, p) for c in changes if c.status == "pending"],
        "history": [c_dict(c, p) for c in changes if c.status != "pending"],
    }


def c_dict(c: Change, p: Project):
    if c.field_key:
        label = next((f.label for f in p.fields if f.key == c.field_key), c.field_key)
    elif c.kind == "customer_confirm":
        label = "Brief confirmation"
    elif c.kind == "customer_change_request":
        label = "Customer Change Request"
    else:
        label = "General reply"
    return {"id": c.id, "key": c.field_key, "label": label, "old": c.old_value, "new": c.new_value, "quote": c.quote,
            "kind": c.kind, "status": c.status, "reason": c.reason, "actor_name": c.actor_name or None,
            "actor_id": c.actor_id, "at": iso(c.created_at)}


@app.get("/api/config")
def get_config():
    smtp_ok = mailer.smtp_ready()
    imap_ok = mailer.imap_ready()
    return {
        "auth_required": not config.DISABLE_AUTH,
        "disable_auth": config.DISABLE_AUTH,
        "team_password_enabled": bool(config.TEAM_PASSWORD),
        "llm_ready": llm_ready(),
        "model": config.GROQ_MODEL,
        "smtp_ready": smtp_ok,
        "imap_ready": imap_ok,
        "smtp_user": (config.SMTP_USER or config.SMTP_FROM) if smtp_ok else "",
    }


class RegisterBody(BaseModel):
    name: str
    email: str
    password: str
    role: str = "member"


class LoginBody(BaseModel):
    email: str
    password: str


@app.post("/api/auth/register")
def register(body: RegisterBody, request: Request, response: Response, db: Session = Depends(get_db)):
    name = body.name.strip()
    email = body.email.strip().lower()
    role = body.role.strip().lower() or "member"
    if not name:
        raise HTTPException(400, "Name is required.")
    if "@" not in email or "." not in email.split("@")[-1]:
        raise HTTPException(400, "Enter a valid email address.")
    if len(body.password) < 6:
        raise HTTPException(400, "Password must be at least 6 characters.")
    if role not in auth_mod.ROLES:
        raise HTTPException(400, f"Invalid role. Choose from: {', '.join(auth_mod.ROLES)}")
    if db.query(User).filter_by(email=email).first():
        raise HTTPException(409, "An account with this email already exists.")
    try:
        pw_hash = auth_mod.hash_password(body.password)
    except ValueError as e:
        raise HTTPException(400, str(e))
    user = User(name=name, email=email, password_hash=pw_hash, role=role)
    db.add(user)
    db.commit()
    db.refresh(user)
    auth_mod.set_session_cookie(response, user, request=request)
    return {"user": auth_mod.user_dict(user)}


@app.post("/api/auth/login")
def login_user(body: LoginBody, request: Request, response: Response, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    user = db.query(User).filter_by(email=email).first()
    if not user or not auth_mod.verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Invalid email or password.")
    auth_mod.set_session_cookie(response, user, request=request)
    return {"user": auth_mod.user_dict(user)}


@app.post("/api/auth/logout")
def logout_user(response: Response):
    auth_mod.clear_session_cookie(response)
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: AuthPrincipal | None = Depends(auth)):
    return {"user": auth_mod.user_dict(user) if user else None}


@app.post("/api/auth/demo-login")
def demo_login(request: Request, response: Response, db: Session = Depends(get_db)):
    demo_user = auth_mod.get_or_create_demo_user(db)
    seeded = auth_mod.seed_demo_project(db, demo_user)
    auth_mod.set_session_cookie(response, demo_user, request=request)
    return {"user": auth_mod.user_dict(demo_user), "seeded": seeded}


@app.get("/api/check", dependencies=[Depends(auth)])
def check():
    return {"ok": True}


@app.get("/api/templates", dependencies=[Depends(auth)])
def templates():
    return [{"key": k, "label": v["label"], "fields": len(v["fields"])} for k, v in TYPES.items()]


class NewProject(BaseModel):
    name: str
    type: str
    customer: str = ""
    customer_email: str = ""


@app.post("/api/projects")
def new_project(body: NewProject, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    try:
        owner_id = user.id if user else None
        p = pipeline.create_project(db, body.name, body.type, body.customer, body.customer_email, owner_id=owner_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return full(db, p)


@app.get("/api/projects")
def list_projects(mine: bool = False, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    q = db.query(Project).order_by(Project.id.desc())
    if mine or (user is not None and user.role != "lead"):
        if user and user.id is not None:
            q = q.filter(Project.owner_id == user.id)
        else:
            return []
    out = []
    for p in q:
        pend = db.query(Change).filter_by(project_id=p.id, status="pending").count()
        out.append({
            "id": p.id,
            "name": p.name,
            "type_label": TYPES[p.ptype]["label"],
            "customer": p.customer,
            "owner_id": p.owner_id,
            "owner_name": p.owner.name if p.owner else "Unassigned",
            "status": p.status,
            "customer_confirmed_at": iso(p.customer_confirmed_at),
            "summary": pipeline.summarize(p),
            "pending": pend,
        })
    return out


@app.get("/api/projects/{pid}")
def get_project(pid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    return full(db, project_or_404(db, pid, user))


@app.delete("/api/projects/{pid}")
def delete_project(pid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    require_not_reviewer(user, "delete projects")
    for model in (Change, EmailDraft, Message, ShareLink):
        db.query(model).filter_by(project_id=pid).delete()
    db.delete(p)
    db.commit()
    return {"ok": True}


@app.get("/api/projects/{pid}/share-link")
def get_share_link(pid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    link = pipeline.get_or_create_share_link(db, p)
    return {
        "token": link.token,
        "url": f"/c/{link.token}",
        "created_at": iso(link.created_at),
        "revoked": link.revoked,
    }


@app.post("/api/projects/{pid}/share-link")
def create_or_get_share_link(pid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    link = pipeline.get_or_create_share_link(db, p)
    return {
        "token": link.token,
        "url": f"/c/{link.token}",
        "created_at": iso(link.created_at),
        "revoked": link.revoked,
    }


@app.post("/api/projects/{pid}/share-link/revoke")
def revoke_share_link(pid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    link = pipeline.revoke_share_link(db, p)
    return {
        "token": link.token,
        "url": f"/c/{link.token}",
        "created_at": iso(link.created_at),
        "revoked": link.revoked,
        "project": full(db, p),
    }


class NewMessage(BaseModel):
    text: str
    kind: str | None = None


@app.post("/api/projects/{pid}/messages")
def add_message(pid: int, body: NewMessage, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    try:
        result = pipeline.process_message(db, p, body.text, body.kind)
    except LLMUnavailable as e:
        db.rollback()
        raise HTTPException(503, str(e))
    except ValueError as e:
        db.rollback()
        raise HTTPException(400, str(e))
    except Exception as e:
        db.rollback()
        raise HTTPException(502, f"The AI step failed: {e}")
    return {"result": result, "project": full(db, p)}


class FieldEdit(BaseModel):
    value: str | None = None
    status: str | None = None


@app.patch("/api/projects/{pid}/fields/{key}")
def edit_field(
    pid: int,
    key: str,
    body: FieldEdit,
    db: Session = Depends(get_db),
    user: AuthPrincipal | None = Depends(auth),
):
    p = project_or_404(db, pid, user)
    require_not_reviewer(user, "edit field values")
    try:
        pipeline.edit_field(
            db,
            p,
            key,
            body.value,
            body.status,
            actor_name=user.name if user else "",
            actor_id=user.id if user else None,
        )
    except KeyError:
        raise HTTPException(404, "Field not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return full(db, p)


class Resolve(BaseModel):
    value: str | None = None


@app.post("/api/projects/{pid}/changes/{cid}/{action}")
def resolve(
    pid: int,
    cid: int,
    action: str,
    body: Resolve | None = None,
    db: Session = Depends(get_db),
    user: AuthPrincipal | None = Depends(auth),
):
    p = project_or_404(db, pid, user)
    c = db.get(Change, cid)
    if not c or c.project_id != pid or action not in ("approve", "reject"):
        raise HTTPException(404, "Not found")
    try:
        pipeline.resolve_change(
            db,
            p,
            c,
            action == "approve",
            body.value if body else None,
            actor_name=user.name if user else "",
            actor_id=user.id if user else None,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    return full(db, p)


@app.post("/api/projects/{pid}/email/draft")
def draft(pid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    try:
        e = pipeline.draft_email(db, p)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    return {**full(db, p), "source": e.source, "fail_reason": e.fail_reason}


@app.post("/api/projects/{pid}/email/draft/retry")
def retry_draft_ai(pid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    try:
        e, replaced, fail_reason = pipeline.retry_draft_ai(db, p)
    except KeyError:
        raise HTTPException(404, "No draft found to retry")
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    return {
        **full(db, p),
        "replaced": replaced,
        "source": e.source if replaced else "template",
        "fail_reason": "" if replaced else fail_reason,
    }


class EmailEdit(BaseModel):
    subject: str
    body: str


@app.put("/api/emails/{eid}")
def edit_email(eid: int, body: EmailEdit, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    e = db.get(EmailDraft, eid)
    if not e:
        raise HTTPException(404, "Not found")
    p = project_or_404(db, e.project_id, user)
    e.subject, e.body = body.subject, body.body
    db.commit()
    return full(db, p)


class ProjectEdit(BaseModel):
    customer_email: str | None = None
    customer: str | None = None


@app.patch("/api/projects/{pid}")
def edit_project(pid: int, body: ProjectEdit, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    require_not_reviewer(user, "edit project details")
    if body.customer_email is not None:
        p.customer_email = body.customer_email.strip()
    if body.customer is not None:
        p.customer = body.customer.strip()
    db.commit()
    return full(db, p)


class SendEmailBody(BaseModel):
    customer_email: str | None = None


@app.post("/api/emails/{eid}/send")
def send(eid: int, body: SendEmailBody | None = None, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    e = db.get(EmailDraft, eid)
    if not e:
        raise HTTPException(404, "Not found")
    p = project_or_404(db, e.project_id, user)
    if body and body.customer_email is not None:
        p.customer_email = body.customer_email.strip()
        db.commit()
    try:
        pipeline.send_draft(db, p, e)
    except (ValueError, RuntimeError) as ex:
        raise HTTPException(400, str(ex))
    except Exception as ex:
        raise HTTPException(502, f"Could not send the email: {ex}")
    return full(db, p)


@app.post("/api/projects/{pid}/replies/check")
def check_replies(pid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    try:
        r = pipeline.check_replies(db, p)
    except LLMUnavailable as ex:
        db.rollback()
        raise HTTPException(503, str(ex))
    except RuntimeError as ex:
        db.rollback()
        raise HTTPException(400, str(ex))
    except Exception as ex:
        db.rollback()
        raise HTTPException(502, f"Could not read replies: {ex}")
    return {
        "check": {k: v for k, v in r.items() if k != "results"},
        "result": r["results"][-1] if r["results"] else None,
        "project": full(db, p),
    }


class SimulateReplyBody(BaseModel):
    text: str | None = None


@app.post("/api/projects/{pid}/replies/simulate")
def simulate_reply(pid: int, body: SimulateReplyBody | None = None, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    p = project_or_404(db, pid, user)
    try:
        res = pipeline.simulate_reply(db, p, body.text if body else None)
    except LLMUnavailable as ex:
        db.rollback()
        raise HTTPException(503, str(ex))
    except ValueError as ex:
        db.rollback()
        raise HTTPException(400, str(ex))
    except Exception as ex:
        db.rollback()
        raise HTTPException(502, f"The AI step failed: {ex}")
    return {"result": res, "project": full(db, p)}


@app.post("/api/emails/{eid}/sent")
def sent(eid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    e = db.get(EmailDraft, eid)
    if not e:
        raise HTTPException(404, "Not found")
    p = project_or_404(db, e.project_id, user)
    pipeline.mark_sent(db, p, e)
    return full(db, p)


@app.get("/api/projects/{pid}/brief", response_class=PlainTextResponse)
def brief(pid: int, db: Session = Depends(get_db), user: AuthPrincipal | None = Depends(auth)):
    return pipeline.brief_markdown(db, project_or_404(db, pid, user))


# ---------------- public customer confirmation routes (no auth required) ----------------
_CONFIRM_404_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Link Not Found - BriefReady</title>
<style>
:root{--bg:#f4f3ef;--card:#fff;--ink:#1c1f24;--mut:#6a707a;--line:#e4e1d9;--acc:#2f5d50;--miss:#b3261e;--missbg:#fde7e5}
@media(prefers-color-scheme:dark){:root{--bg:#121417;--card:#1b1e23;--ink:#ecebe6;--mut:#9a9fa8;--line:#2d3138;--acc:#7fc4ae;--miss:#ff8f86;--missbg:#3a1d1b}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;padding:40px 16px}
.card{max-width:520px;margin:40px auto;background:var(--card);border:1px solid var(--line);border-radius:14px;padding:24px;text-align:center}
h1{font:700 26px Georgia,serif;margin:0 0 12px}h1 span{color:var(--acc)}
.tag{display:inline-block;padding:4px 10px;border-radius:99px;background:var(--missbg);color:var(--miss);font-size:12px;font-weight:700;margin-bottom:10px}
p{color:var(--mut);margin:8px 0 0}
</style></head><body>
<div class="card">
  <h1>Brief<span>Ready</span></h1>
  <div class="tag">404 - Link Not Found</div>
  <h2 style="margin:6px 0 4px;font-size:18px">This confirmation link is invalid or unavailable</h2>
  <p>Please check the URL or ask your project team for a fresh confirmation link.</p>
</div>
</body></html>"""


_PUBLIC_CSS = """
:root{--bg:#f4f3ef;--card:#fff;--ink:#1c1f24;--mut:#6a707a;--line:#e4e1d9;--acc:#2f5d50;--accfg:#fff;--soft:#f0efe9;--shadow:0 1px 2px #0000000d,0 4px 14px #00000008;
--ok:#1f7a4d;--okbg:#e4f3ea;--warn:#946200;--warnbg:#fff3d1;--miss:#b3261e;--missbg:#fde7e5}
@media(prefers-color-scheme:dark){:root{--bg:#121417;--card:#1b1e23;--ink:#ecebe6;--mut:#9a9fa8;--line:#2d3138;--acc:#7fc4ae;--accfg:#0e1f19;--soft:#23272d;--shadow:0 1px 2px #0006;
--ok:#6fd49d;--okbg:#17301f;--warn:#e8b64a;--warnbg:#332a10;--miss:#ff8f86;--missbg:#3a1d1b}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:740px;margin:0 auto;padding:20px 16px 64px}
h1{font:700 25px Georgia,serif;margin:0}h1 span{color:var(--acc)}
h2{font-size:17px;margin:0 0 8px}
.top{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:16px}
.chip{font-size:12px;color:var(--mut);background:var(--card);border:1px solid var(--line);border-radius:99px;padding:4px 11px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px;margin-bottom:14px;box-shadow:var(--shadow)}
.open-card{border-color:var(--warn)}
button,textarea{font:inherit;color:var(--ink)}
button{cursor:pointer;border-radius:10px;border:1px solid var(--line);background:var(--card);padding:10px 16px;font-weight:500}
button:hover{border-color:var(--acc)}
button.p{background:var(--acc);color:var(--accfg);border-color:var(--acc);font-weight:600}
button:disabled{opacity:.6;cursor:not-allowed}
textarea{background:var(--soft);border:1px solid var(--line);border-radius:10px;padding:10px 12px;width:100%;min-height:110px;resize:vertical}
textarea:focus{outline:2px solid var(--acc);outline-offset:1px}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}.sp{justify-content:space-between}
.mut{color:var(--mut);font-size:13.5px}
.badge{font:700 10.5px system-ui;padding:3px 9px;border-radius:99px;text-transform:uppercase;letter-spacing:.03em;white-space:nowrap}
.b-confirmed{background:var(--okbg);color:var(--ok)}.b-unclear{background:var(--warnbg);color:var(--warn)}.b-missing{background:var(--missbg);color:var(--miss)}
.frow{padding:12px 14px;border:1px solid var(--line);border-left:4px solid var(--line);border-radius:10px;margin-top:10px;background:var(--card)}
.frow.s-confirmed{border-left-color:var(--ok)}.frow.s-unclear{border-left-color:var(--warn)}.frow.s-missing{border-left-color:var(--miss)}
.fhead{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.val{margin:5px 0 0;font-size:15px}
.q{display:block;color:var(--mut);font-style:italic;font-size:13.5px;margin:6px 0 0;border-left:3px solid var(--line);padding-left:10px}
.banner{padding:12px 14px;border-radius:10px;margin-bottom:14px;font-size:14px}
.banner.ok{background:var(--okbg);color:var(--ok)}
.banner.warn{background:var(--warnbg);color:var(--warn)}
.banner.err{background:var(--missbg);color:var(--miss)}
.actions{display:flex;gap:10px;flex-wrap:wrap}
.actions button{flex:1;min-width:170px}
.empty{text-align:center;color:var(--mut);padding:14px 8px}
@media(max-width:600px){
  .wrap{padding:14px 12px 52px}
  .card{padding:14px}
  .actions{flex-direction:column}
  .actions button{width:100%}
}
""".strip()


def _esc(val: str | None) -> str:
    return html.escape(str(val or ""), quote=True)


def _render_status_page(title: str, tag: str, heading: str, message: str, status_code: int) -> HTMLResponse:
    body = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} - BriefReady</title>
<style>{_PUBLIC_CSS}</style></head><body>
<div class="wrap">
  <div class="card" style="text-align:center;margin-top:36px;padding:28px 20px">
    <h1 style="margin-bottom:12px">Brief<span>Ready</span></h1>
    <div class="badge b-missing" style="display:inline-block;margin-bottom:10px">{_esc(tag)}</div>
    <h2 style="margin:6px 0">{_esc(heading)}</h2>
    <p class="mut">{_esc(message)}</p>
  </div>
</div>
</body></html>"""
    return HTMLResponse(content=body, status_code=status_code)


def _render_customer_page(p: Project, token: str) -> HTMLResponse:
    confirmed_fields = [f for f in p.fields if f.status in ("confirmed", "done")]
    open_fields = [f for f in p.fields if f.status in ("unclear", "missing")]
    is_confirmed = p.customer_confirmed_at is not None and p.status == "customer_confirmed"
    type_label = TYPES[p.ptype]["label"]

    confirmed_html = ""
    if confirmed_fields:
        rows = []
        for f in confirmed_fields:
            val_html = f'<div class="val">{_esc(f.value)}</div>' if f.value else '<div class="mut" style="margin-top:4px">Confirmed</div>'
            quote_html = f'<span class="q">Your words: &ldquo;{_esc(f.quote)}&rdquo;</span>' if f.quote else ""
            rows.append(
                f'<div class="frow s-confirmed">'
                f'<div class="fhead"><b>{_esc(f.label)}</b><span class="badge b-confirmed">Confirmed</span></div>'
                f'{val_html}{quote_html}'
                f'</div>'
            )
        confirmed_html = "".join(rows)
    else:
        confirmed_html = '<div class="empty">No details have been confirmed yet.</div>'

    open_html = ""
    if open_fields:
        rows = []
        for f in open_fields:
            st = "unclear" if f.status == "unclear" else "missing"
            badge_lbl = "Needs clarification" if st == "unclear" else "Still needed"
            q_text = f.hint or "Please share more details about this item."
            rows.append(
                f'<div class="frow s-{st}">'
                f'<div class="fhead"><b>{_esc(f.label)}</b><span class="badge b-{st}">{_esc(badge_lbl)}</span></div>'
                f'<div class="mut" style="margin-top:6px">Question: {_esc(q_text)}</div>'
                f'</div>'
            )
        open_html = "".join(rows)
    else:
        open_html = '<div class="empty">No open questions remaining.</div>'

    status_banner = ""
    if is_confirmed:
        status_banner = '<div class="banner ok" id="status-banner">Thank you! You have already confirmed this brief. No further action is needed.</div>'
    elif p.status == "changes_requested":
        status_banner = '<div class="banner warn" id="status-banner">Your change request has been sent to the team for review.</div>'
    else:
        status_banner = '<div id="status-banner"></div>'

    confirm_disabled = " disabled" if is_confirmed else ""
    confirm_label = "Already Confirmed" if is_confirmed else "Confirm"
    tok_escaped = _esc(token)

    page = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(p.name)} - Brief Confirmation</title>
<style>{_PUBLIC_CSS}</style></head><body>
<div class="wrap">
  <div class="top">
    <h1>Brief<span>Ready</span></h1>
    <span class="chip">Customer Confirmation</span>
  </div>
  <div class="card">
    <div class="row sp">
      <div>
        <h2 style="font-size:21px;margin:0">{_esc(p.name)}</h2>
        <div class="mut" style="margin-top:2px">{_esc(type_label)}</div>
      </div>
      {'<span class="badge b-confirmed" id="hdr-badge">Confirmed</span>' if is_confirmed else ''}
    </div>
  </div>
  {status_banner}
  <div class="card">
    <h2>What we understood</h2>
    <div class="mut">Confirmed details along with your own words.</div>
    {confirmed_html}
  </div>
  <div class="card{' open-card' if open_fields else ''}">
    <div class="row sp">
      <h2 style="margin:0">Open questions</h2>
      {'<span class="badge b-unclear">Needs input</span>' if open_fields else '<span class="badge b-confirmed">All clear</span>'}
    </div>
    <div class="mut" style="margin-top:4px">Items that still need clarification or details.</div>
    {open_html}
  </div>
  <div class="card">
    <h2>Your response</h2>
    <div class="mut" style="margin-bottom:12px">If everything above looks accurate, press Confirm. Otherwise, request a change below.</div>
    <div class="actions">
      <button class="p" id="confirm-brief-btn"{confirm_disabled} type="button">{confirm_label}</button>
    </div>
    <div style="margin-top:16px;padding-top:14px;border-top:1px solid var(--line)">
      <label for="change-message" style="display:block;font-weight:600;margin-bottom:6px">Request a change</label>
      <textarea id="change-message" maxlength="2000" placeholder="Describe what you would like to change or clarify (max 2000 characters)..."></textarea>
      <div class="row sp" style="margin-top:8px">
        <span class="mut" id="char-count">0 / 2000</span>
        <button id="submit-change-btn" type="button">Request change</button>
      </div>
      <div id="action-msg" class="mut" style="margin-top:8px"></div>
    </div>
  </div>
</div>
<script>
const TOKEN = {json.dumps(token)};
const confirmBtn = document.getElementById('confirm-brief-btn');
const changeBox = document.getElementById('change-message');
const submitBtn = document.getElementById('submit-change-btn');
const charCount = document.getElementById('char-count');
const actionMsg = document.getElementById('action-msg');
const banner = document.getElementById('status-banner');

function setBanner(kind, text) {{
  banner.className = 'banner ' + kind;
  banner.replaceChildren(document.createTextNode(text));
}}

changeBox.addEventListener('input', () => {{
  charCount.textContent = changeBox.value.length + ' / 2000';
}});

confirmBtn.addEventListener('click', async () => {{
  confirmBtn.disabled = true;
  actionMsg.textContent = '';
  try {{
    const r = await fetch('/api/public/c/' + encodeURIComponent(TOKEN) + '/confirm', {{ method: 'POST' }});
    const d = await r.json().catch(() => ({{}}));
    if (!r.ok) throw new Error(d.detail || 'Could not confirm right now.');
    confirmBtn.textContent = 'Already Confirmed';
    setBanner('ok', 'Thank you! Your confirmation has been recorded.');
  }} catch (err) {{
    confirmBtn.disabled = false;
    actionMsg.textContent = err.message;
  }}
}});

submitBtn.addEventListener('click', async () => {{
  const msg = changeBox.value.trim();
  if (!msg) {{
    actionMsg.textContent = 'Please enter your requested change first.';
    changeBox.focus();
    return;
  }}
  if (msg.length > 2000) {{
    actionMsg.textContent = 'Please keep your message under 2000 characters.';
    return;
  }}
  submitBtn.disabled = true;
  actionMsg.textContent = '';
  try {{
    const r = await fetch('/api/public/c/' + encodeURIComponent(TOKEN) + '/request-change', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ message: msg }})
    }});
    const d = await r.json().catch(() => ({{}}));
    if (!r.ok) throw new Error(d.detail || 'Could not submit request.');
    changeBox.value = '';
    charCount.textContent = '0 / 2000';
    setBanner('warn', 'Thank you! Your change request has been sent to the team for review.');
  }} catch (err) {{
    actionMsg.textContent = err.message;
  }} finally {{
    submitBtn.disabled = false;
  }}
}});
</script>
</body></html>"""
    return HTMLResponse(content=page, status_code=200)


@app.get("/c/{token}")
def customer_confirm_page(token: str, request: Request, db: Session = Depends(get_db)):
    check_rate_limit(request, "public_get", limit=60, window=60.0)
    _, p, state = resolve_share_link(db, token)
    if state == "revoked":
        return _render_status_page(
            "Link Revoked",
            "Link Revoked",
            "This confirmation link is no longer active",
            "This link has been revoked by the project team. Please ask them to share your updated link.",
            410,
        )
    if state != "ok" or not p:
        return _render_status_page(
            "Link Not Found",
            "Unavailable",
            "This confirmation link is invalid or unavailable",
            "Please check the web address or ask your project team for a fresh link.",
            404,
        )
    return _render_customer_page(p, token)


@app.get("/api/public/c/{token}")
def get_public_c(token: str, request: Request, db: Session = Depends(get_db)):
    check_rate_limit(request, "public_get", limit=60, window=60.0)
    p = public_project_or_404(db, token)
    return {
        "name": p.name,
        "type": p.ptype,
        "type_label": TYPES[p.ptype]["label"],
        "status": p.status,
        "customer_confirmed": bool(p.customer_confirmed_at and p.status == "customer_confirmed"),
        "confirmed_fields": [
            {"key": f.key, "label": f.label, "value": f.value, "quote": f.quote}
            for f in p.fields
            if f.status in ("confirmed", "done")
        ],
        "open_questions": [
            {"key": f.key, "label": f.label, "status": f.status, "question": f.hint}
            for f in p.fields
            if f.status in ("unclear", "missing")
        ],
    }


@app.post("/api/public/c/{token}/confirm")
def confirm_public_c(token: str, request: Request, db: Session = Depends(get_db)):
    check_rate_limit(request, "public_post", limit=30, window=60.0)
    p = public_project_or_404(db, token)
    already = bool(p.customer_confirmed_at is not None and p.status == "customer_confirmed")
    p = pipeline.confirm_brief(db, p, actor_name="Customer (link)", mark_fields=True)
    return {"ok": True, "already_confirmed": already, "status": p.status}


class RequestChangeBody(BaseModel):
    message: str


@app.post("/api/public/c/{token}/request-change")
def request_change_public_c(token: str, body: RequestChangeBody, request: Request, db: Session = Depends(get_db)):
    check_rate_limit(request, "public_post", limit=30, window=60.0)
    p = public_project_or_404(db, token)
    msg = (body.message or "").strip()
    if not msg:
        raise HTTPException(400, "Message cannot be empty.")
    if len(msg) > 2000:
        raise HTTPException(400, "Message must be 2000 characters or fewer.")
    try:
        res = pipeline.request_customer_change(db, p, msg, actor_name="Customer (link)")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "pending_count": len(res["pending"])}


@app.get("/confirm/{share_token}")
def confirm_page(share_token: str, request: Request, db: Session = Depends(get_db)):
    check_rate_limit(request, "public_get", limit=60, window=60.0)
    _, p, state = resolve_share_link(db, share_token)
    if state == "revoked":
        return _render_status_page(
            "Link Revoked",
            "Link Revoked",
            "This confirmation link is no longer active",
            "This link has been revoked by the project team. Please ask them to share your updated link.",
            410,
        )
    if state != "ok" or not p:
        return HTMLResponse(content=_CONFIRM_404_HTML, status_code=404)
    return FileResponse(STATIC / "confirm.html")


@app.get("/api/public/confirm/{share_token}")
def get_public_confirm(share_token: str, request: Request, db: Session = Depends(get_db)):
    check_rate_limit(request, "public_get", limit=60, window=60.0)
    return public_view(public_project_or_404(db, share_token))


@app.post("/api/public/confirm/{share_token}/approve")
def approve_public_confirm(share_token: str, request: Request, db: Session = Depends(get_db)):
    check_rate_limit(request, "public_post", limit=30, window=60.0)
    p = pipeline.confirm_brief(db, public_project_or_404(db, share_token))
    return {"ok": True, "status": p.status, "customer_confirmed_at": iso(p.customer_confirmed_at), "project": public_view(p)}


@app.post("/api/public/confirm/{share_token}/request-change")
def request_public_change(share_token: str, body: RequestChangeBody, request: Request, db: Session = Depends(get_db)):
    check_rate_limit(request, "public_post", limit=30, window=60.0)
    p = public_project_or_404(db, share_token)
    if not body.message or not body.message.strip():
        raise HTTPException(400, "Message cannot be empty.")
    try:
        res = pipeline.request_customer_change(db, p, body.message)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "pending_count": len(res["pending"]), "project": public_view(p)}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
