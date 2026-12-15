import json
from pathlib import Path
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session
from . import auth as auth_mod
from . import config, mailer, pipeline
from .auth import AuthPrincipal, get_db, require_auth
from .db import Change, EmailDraft, Message, Project, User, init_db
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


def project_or_404(db: Session, pid: int) -> Project:
    p = db.get(Project, pid)
    if not p:
        raise HTTPException(404, "Project not found")
    return p


def public_project_or_404(db: Session, share_token: str) -> Project:
    tok = (share_token or "").strip()
    p = db.query(Project).filter_by(share_token=tok).first() if tok else None
    if not p:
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
    return {
        "id": p.id, "name": p.name, "type": p.ptype, "type_label": TYPES[p.ptype]["label"], "customer": p.customer,
        "customer_email": p.customer_email,
        "owner_id": p.owner_id,
        "owner_name": owner_name,
        "share_token": p.share_token,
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
def register(body: RegisterBody, response: Response, db: Session = Depends(get_db)):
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
    auth_mod.set_session_cookie(response, user)
    return {"user": auth_mod.user_dict(user)}


@app.post("/api/auth/login")
def login_user(body: LoginBody, response: Response, db: Session = Depends(get_db)):
    email = body.email.strip().lower()
    user = db.query(User).filter_by(email=email).first()
    if not user or not auth_mod.verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Invalid email or password.")
    auth_mod.set_session_cookie(response, user)
    return {"user": auth_mod.user_dict(user)}


@app.post("/api/auth/logout")
def logout_user(response: Response):
    auth_mod.clear_session_cookie(response)
    return {"ok": True}


@app.get("/api/auth/me")
def me(user: AuthPrincipal | None = Depends(auth)):
    return {"user": auth_mod.user_dict(user) if user else None}


@app.post("/api/auth/demo-login")
def demo_login(response: Response, db: Session = Depends(get_db)):
    demo_user = auth_mod.get_or_create_demo_user(db)
    seeded = auth_mod.seed_demo_project(db, demo_user)
    auth_mod.set_session_cookie(response, demo_user)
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
    if mine:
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


@app.get("/api/projects/{pid}", dependencies=[Depends(auth)])
def get_project(pid: int, db: Session = Depends(get_db)):
    return full(db, project_or_404(db, pid))


@app.delete("/api/projects/{pid}", dependencies=[Depends(auth)])
def delete_project(pid: int, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
    for model in (Change, EmailDraft, Message):
        db.query(model).filter_by(project_id=pid).delete()
    db.delete(p)
    db.commit()
    return {"ok": True}


class NewMessage(BaseModel):
    text: str
    kind: str | None = None


@app.post("/api/projects/{pid}/messages", dependencies=[Depends(auth)])
def add_message(pid: int, body: NewMessage, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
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
    p = project_or_404(db, pid)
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
    p = project_or_404(db, pid)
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


@app.post("/api/projects/{pid}/email/draft", dependencies=[Depends(auth)])
def draft(pid: int, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
    try:
        e = pipeline.draft_email(db, p)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    return {**full(db, p), "source": e.source, "fail_reason": e.fail_reason}


@app.post("/api/projects/{pid}/email/draft/retry", dependencies=[Depends(auth)])
def retry_draft_ai(pid: int, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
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


@app.put("/api/emails/{eid}", dependencies=[Depends(auth)])
def edit_email(eid: int, body: EmailEdit, db: Session = Depends(get_db)):
    e = db.get(EmailDraft, eid)
    if not e:
        raise HTTPException(404, "Not found")
    e.subject, e.body = body.subject, body.body
    db.commit()
    return full(db, db.get(Project, e.project_id))


class ProjectEdit(BaseModel):
    customer_email: str | None = None
    customer: str | None = None


@app.patch("/api/projects/{pid}", dependencies=[Depends(auth)])
def edit_project(pid: int, body: ProjectEdit, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
    if body.customer_email is not None:
        p.customer_email = body.customer_email.strip()
    if body.customer is not None:
        p.customer = body.customer.strip()
    db.commit()
    return full(db, p)


class SendEmailBody(BaseModel):
    customer_email: str | None = None


@app.post("/api/emails/{eid}/send", dependencies=[Depends(auth)])
def send(eid: int, body: SendEmailBody | None = None, db: Session = Depends(get_db)):
    e = db.get(EmailDraft, eid)
    if not e:
        raise HTTPException(404, "Not found")
    p = db.get(Project, e.project_id)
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


@app.post("/api/projects/{pid}/replies/check", dependencies=[Depends(auth)])
def check_replies(pid: int, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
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


@app.post("/api/projects/{pid}/replies/simulate", dependencies=[Depends(auth)])
def simulate_reply(pid: int, body: SimulateReplyBody | None = None, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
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


@app.post("/api/emails/{eid}/sent", dependencies=[Depends(auth)])
def sent(eid: int, db: Session = Depends(get_db)):
    e = db.get(EmailDraft, eid)
    if not e:
        raise HTTPException(404, "Not found")
    p = db.get(Project, e.project_id)
    pipeline.mark_sent(db, p, e)
    return full(db, p)


@app.get("/api/projects/{pid}/brief", dependencies=[Depends(auth)], response_class=PlainTextResponse)
def brief(pid: int, db: Session = Depends(get_db)):
    return pipeline.brief_markdown(db, project_or_404(db, pid))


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


@app.get("/confirm/{share_token}")
def confirm_page(share_token: str, db: Session = Depends(get_db)):
    tok = (share_token or "").strip()
    p = db.query(Project).filter_by(share_token=tok).first() if tok else None
    if not p:
        return HTMLResponse(content=_CONFIRM_404_HTML, status_code=404)
    return FileResponse(STATIC / "confirm.html")


@app.get("/api/public/confirm/{share_token}")
def get_public_confirm(share_token: str, db: Session = Depends(get_db)):
    return public_view(public_project_or_404(db, share_token))


@app.post("/api/public/confirm/{share_token}/approve")
def approve_public_confirm(share_token: str, db: Session = Depends(get_db)):
    p = pipeline.confirm_brief(db, public_project_or_404(db, share_token))
    return {"ok": True, "status": p.status, "customer_confirmed_at": iso(p.customer_confirmed_at), "project": public_view(p)}


class RequestChangeBody(BaseModel):
    message: str


@app.post("/api/public/confirm/{share_token}/request-change")
def request_public_change(share_token: str, body: RequestChangeBody, db: Session = Depends(get_db)):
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
