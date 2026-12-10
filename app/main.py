import json
from pathlib import Path
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session
from . import config, mailer, pipeline
from .db import Change, EmailDraft, Message, Project, SessionLocal, init_db
from .llm import LLMUnavailable, llm_ready
from .templates_data import TYPES

app = FastAPI(title="BriefReady")
init_db()
STATIC = Path(__file__).resolve().parent.parent / "static"


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def auth(x_team_password: str = Header(default="")):
    if config.TEAM_PASSWORD and x_team_password != config.TEAM_PASSWORD:
        raise HTTPException(401, "Wrong or missing team password")


def project_or_404(db: Session, pid: int) -> Project:
    p = db.get(Project, pid)
    if not p:
        raise HTTPException(404, "Project not found")
    return p


def iso(d):
    return d.isoformat() if d else None


def full(db: Session, p: Project) -> dict:
    changes = db.query(Change).filter_by(project_id=p.id).order_by(Change.id.desc()).all()
    return {
        "id": p.id, "name": p.name, "type": p.ptype, "type_label": TYPES[p.ptype]["label"], "customer": p.customer,
        "customer_email": p.customer_email,
        "summary": pipeline.summarize(p),
        "fields": [{"key": f.key, "label": f.label, "hint": f.hint, "required": f.required, "value": f.value,
                    "quote": f.quote, "note": f.note, "status": f.status} for f in p.fields],
        "messages": [{"id": m.id, "kind": m.kind, "text": m.text, "at": iso(m.created_at)}
                     for m in db.query(Message).filter_by(project_id=p.id).order_by(Message.id)],
        "emails": [{"id": e.id, "round": e.round, "subject": e.subject, "body": e.body, "sent": e.sent,
                    "llm_used": e.llm_used, "questions": json.loads(e.questions), "at": iso(e.created_at)}
                   for e in db.query(EmailDraft).filter_by(project_id=p.id).order_by(EmailDraft.id.desc())],
        "pending": [c_dict(c, p) for c in changes if c.status == "pending"],
        "history": [c_dict(c, p) for c in changes if c.status != "pending"],
    }


def c_dict(c: Change, p: Project):
    label = next((f.label for f in p.fields if f.key == c.field_key), "General reply" if not c.field_key else c.field_key)
    return {"id": c.id, "key": c.field_key, "label": label, "old": c.old_value, "new": c.new_value, "quote": c.quote,
            "kind": c.kind, "status": c.status, "reason": c.reason, "at": iso(c.created_at)}


@app.get("/api/config")
def get_config():
    return {"auth_required": bool(config.TEAM_PASSWORD), "llm_ready": llm_ready(), "model": config.GROQ_MODEL,
            "smtp_ready": mailer.smtp_ready(), "imap_ready": mailer.imap_ready()}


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


@app.post("/api/projects", dependencies=[Depends(auth)])
def new_project(body: NewProject, db: Session = Depends(get_db)):
    try:
        p = pipeline.create_project(db, body.name, body.type, body.customer, body.customer_email)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return full(db, p)


@app.get("/api/projects", dependencies=[Depends(auth)])
def list_projects(db: Session = Depends(get_db)):
    out = []
    for p in db.query(Project).order_by(Project.id.desc()):
        pend = db.query(Change).filter_by(project_id=p.id, status="pending").count()
        out.append({"id": p.id, "name": p.name, "type_label": TYPES[p.ptype]["label"], "customer": p.customer,
                    "summary": pipeline.summarize(p), "pending": pend})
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


@app.patch("/api/projects/{pid}/fields/{key}", dependencies=[Depends(auth)])
def edit_field(pid: int, key: str, body: FieldEdit, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
    try:
        pipeline.edit_field(db, p, key, body.value, body.status)
    except KeyError:
        raise HTTPException(404, "Field not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    return full(db, p)


class Resolve(BaseModel):
    value: str | None = None


@app.post("/api/projects/{pid}/changes/{cid}/{action}", dependencies=[Depends(auth)])
def resolve(pid: int, cid: int, action: str, body: Resolve | None = None, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
    c = db.get(Change, cid)
    if not c or c.project_id != pid or action not in ("approve", "reject"):
        raise HTTPException(404, "Not found")
    try:
        pipeline.resolve_change(db, p, c, action == "approve", body.value if body else None)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return full(db, p)


@app.post("/api/projects/{pid}/email/draft", dependencies=[Depends(auth)])
def draft(pid: int, db: Session = Depends(get_db)):
    p = project_or_404(db, pid)
    try:
        pipeline.draft_email(db, p)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return full(db, p)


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


@app.post("/api/emails/{eid}/send", dependencies=[Depends(auth)])
def send(eid: int, db: Session = Depends(get_db)):
    e = db.get(EmailDraft, eid)
    if not e:
        raise HTTPException(404, "Not found")
    p = db.get(Project, e.project_id)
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
    return {"check": {k: v for k, v in r.items() if k != "results"}, "project": full(db, p)}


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


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")
