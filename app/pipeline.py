"""The whole flow from the flowchart, in plain Python. Every step is a small function."""
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
from sqlalchemy.orm import Session
from . import config, crews, extraction, mailer, verify
from .db import Change, EmailDraft, Field, Message, Project, ShareLink, new_share_token, now
from .llm import LLMUnavailable
from .templates_data import LIB, TYPES

DRAFT_AI_TIMEOUT_SECONDS = 30.0
DRAFT_RETRY_DELAYS = (1.0, 3.0)
_DRAFT_LOCKS_GUARD = threading.Lock()
_DRAFT_LOCKS: dict[int, threading.Lock] = {}

OPEN = ("missing", "unclear", "awaiting")
CLOSED = ("confirmed", "done")


# ---------- step 2: create a project with its predefined fields ----------
def create_project(
    db: Session,
    name: str,
    ptype: str,
    customer: str = "",
    customer_email: str = "",
    owner_id: int | None = None,
) -> Project:
    if ptype not in TYPES:
        raise ValueError(f"Unknown project type: {ptype}")
    p = Project(
        name=name.strip() or "Untitled project",
        ptype=ptype,
        customer=customer.strip(),
        customer_email=customer_email.strip(),
        owner_id=owner_id,
    )
    for key in TYPES[ptype]["fields"]:
        label, hint, req = LIB[key]
        p.fields.append(Field(key=key, label=label, hint=hint, required=req))
    tok = new_share_token()
    p.share_token = tok
    p.share_links.append(ShareLink(token=tok))
    db.add(p)
    db.commit()
    return p


def get_or_create_share_link(db: Session, p: Project) -> ShareLink:
    link = (
        db.query(ShareLink)
        .filter_by(project_id=p.id, revoked=False)
        .order_by(ShareLink.id.desc())
        .first()
    )
    if link:
        if p.share_token != link.token:
            p.share_token = link.token
            db.commit()
        return link
    tok = new_share_token()
    link = ShareLink(project_id=p.id, token=tok, revoked=False)
    p.share_token = tok
    db.add(link)
    db.commit()
    db.refresh(link)
    return link


def revoke_share_link(db: Session, p: Project) -> ShareLink:
    db.query(ShareLink).filter_by(project_id=p.id, revoked=False).update({"revoked": True})
    tok = new_share_token()
    link = ShareLink(project_id=p.id, token=tok, revoked=False)
    p.share_token = tok
    db.add(link)
    db.commit()
    db.refresh(link)
    return link


def summarize(p: Project) -> dict:
    counts = {s: 0 for s in ("missing", "unclear", "awaiting", "confirmed", "done")}
    for f in p.fields:
        counts[f.status] = counts.get(f.status, 0) + 1
    req = [f for f in p.fields if f.required]
    closed = sum(1 for f in req if f.status in CLOSED)
    pending = 0
    return {"counts": counts, "required": len(req), "required_closed": closed,
            "progress": round(100 * closed / len(req)) if req else 0,
            "ready": bool(req) and closed == len(req)}


def _log(db, p, **kw) -> Change:
    c = Change(project_id=p.id, **kw)
    db.add(c)
    return c


def _apply(db, p, f: Field, value, quote, msg_id, status, kind="auto", reason="", note=""):
    _log(db, p, field_key=f.key, old_value=f.value, new_value=value, quote=quote, message_id=msg_id,
         kind=kind, status="applied", reason=reason)
    f.value, f.quote, f.status, f.source_message_id, f.note = value, quote, status, msg_id, note


def _pending(db, p, f: Field | None, item, msg_id, kind, reason, actor_name: str = ""):
    return _log(db, p, field_key=f.key if f else "", old_value=f.value if f else "",
                new_value=item.value if item else "", quote=item.quote if item else "",
                message_id=msg_id, kind=kind, status="pending", reason=reason, actor_name=actor_name)


# ---------- questions that were sent to the customer most recently ----------
def last_questions(db: Session, p: Project) -> list[dict]:
    e = (db.query(EmailDraft).filter_by(project_id=p.id, sent=True).order_by(EmailDraft.id.desc()).first()
         or db.query(EmailDraft).filter_by(project_id=p.id).order_by(EmailDraft.id.desc()).first())
    return json.loads(e.questions) if e else []


def _qtext(qs):
    return "\n".join(f"{q['number']}. [{q['key']}] {q['question']}" for q in qs)


# ---------- steps 3 to 6 and 9: message in, fields out ----------
def process_message(
    db: Session,
    p: Project,
    text: str,
    kind: str | None = None,
    ext_id: str = "",
    require_approval: bool = False,
    pending_kind: str = "",
    pending_prefix: str = "",
    actor_name: str = "",
    commit: bool = True,
) -> dict:
    text = text.strip()
    if not text:
        raise ValueError("The message is empty.")
    first = db.query(Message).filter_by(project_id=p.id, kind="request").count() == 0
    kind = kind if kind in ("request", "reply") else ("request" if first else "reply")
    msg = Message(project_id=p.id, kind=kind, text=text, ext_id=ext_id)
    db.add(msg)
    db.flush()

    fields = {f.key: f for f in p.fields}
    desc = "\n".join(f"- {f.key}: {f.label} [{f.status}]" + (f" (current: {f.value})" if f.value else "") for f in p.fields)
    qs = last_questions(db, p) if kind == "reply" else []
    ext = extraction.extract(p.ptype, desc, text, kind, _qtext(qs))  # LangChain + Groq

    verdicts, general = {}, bool(ext.general_agreement)
    if kind == "reply" and (ext.items or general):  # CrewAI reviewer
        try:
            props = "\n".join(f"{i.key} | {i.value} | {i.quote}" for i in ext.items)
            rv = crews.review_reply(text, _qtext(qs), props)
            verdicts = {v.key: v for v in rv.verdicts}
            general = general or rv.general_agreement_only
        except Exception:
            pass  # extraction's own 'clarity' still protects us

    res = {"message_id": msg.id, "kind": kind, "applied": [], "pending": [], "discarded": []}
    for it in ext.items:
        f = fields.get(it.key)
        if not f:
            res["discarded"].append({"key": it.key, "reason": "unknown field"})
            continue
        if not verify.quote_in_text(it.quote, text):  # step 5: the quote must really be in the message
            res["discarded"].append({"key": it.key, "label": f.label, "reason": "quote not found in the message, so the value was dropped"})
            continue
        v = verdicts.get(it.key)
        clear = it.clarity == "clear" and not (v and v.verdict == "ambiguous")
        why = (v.reason if v and v.verdict == "ambiguous" else it.vague_reason) or "Wording is vague"
        if require_approval:
            if f.status in CLOSED and verify.same_value(f.value, it.value):
                continue
            k_out = pending_kind or ("conflict" if f.status in CLOSED else "ambiguous")
            base_why = "New message differs from the value already confirmed" if f.status in CLOSED else (why if not clear else "Requested by customer")
            r_out = f"{pending_prefix}: {base_why}" if pending_prefix else base_why
            _pending(db, p, f, it, msg.id, k_out, r_out, actor_name=actor_name)
            res["pending"].append({"key": f.key, "label": f.label, "kind": k_out})
        elif f.status in CLOSED:
            if verify.same_value(f.value, it.value):
                continue
            c = _pending(db, p, f, it, msg.id, "conflict", "New message differs from the value already confirmed")
            res["pending"].append({"key": f.key, "label": f.label, "kind": "conflict"})
        elif clear:
            _apply(db, p, f, it.value, it.quote, msg.id, "confirmed")
            res["applied"].append({"key": f.key, "label": f.label, "status": "confirmed", "value": it.value})
        elif kind == "request" and f.status == "missing":
            _apply(db, p, f, it.value, it.quote, msg.id, "unclear", reason=why, note=why)
            res["applied"].append({"key": f.key, "label": f.label, "status": "unclear", "value": it.value})
        else:
            _pending(db, p, f, it, msg.id, "ambiguous", why)
            res["pending"].append({"key": f.key, "label": f.label, "kind": "ambiguous"})
    if general and not ext.items and not require_approval:
        _pending(db, p, None, None, msg.id, "ambiguous", "The reply only agrees in general terms. No fields were changed.")
        res["pending"].append({"key": "", "label": "General reply", "kind": "ambiguous"})
    if commit:
        db.commit()
    res["summary"] = summarize(p)
    return res


def confirm_brief(db: Session, p: Project, actor_name: str | None = None, mark_fields: bool = False) -> Project:
    if p.customer_confirmed_at is not None and p.status == "customer_confirmed":
        return p
    old_status = p.status or "draft"
    who = actor_name if actor_name is not None else (p.customer or "Customer")
    p.customer_confirmed_at = now()
    p.status = "customer_confirmed"
    _log(
        db,
        p,
        field_key="",
        old_value=old_status,
        new_value="Confirmed by Customer",
        kind="customer_confirm",
        status="applied",
        reason="Confirmed by Customer",
        actor_name=who,
    )
    if mark_fields:
        for f in p.fields:
            if f.status in CLOSED:
                _log(
                    db,
                    p,
                    field_key=f.key,
                    old_value=f.value,
                    new_value=f.value,
                    quote=f.quote,
                    kind="customer_confirm",
                    status="applied",
                    reason=f"Confirmed by {who}",
                    actor_name=who,
                )
    db.commit()
    db.refresh(p)
    return p


def request_customer_change(db: Session, p: Project, message: str, actor_name: str | None = None) -> dict:
    text = (message or "").strip()
    if not text:
        raise ValueError("Message cannot be empty.")
    if len(text) > 2000:
        raise ValueError("Message must be 2000 characters or fewer.")
    actor = actor_name if actor_name is not None else (p.customer or "Customer")
    sp = db.begin_nested()
    try:
        res = process_message(
            db,
            p,
            text,
            kind="reply",
            require_approval=True,
            pending_kind="customer_change_request",
            pending_prefix="Customer Change Request",
            actor_name=actor,
            commit=False,
        )
        msg_id = res["message_id"]
        sp.commit()
    except Exception:
        sp.rollback()
        msg = Message(project_id=p.id, kind="reply", text=text)
        db.add(msg)
        db.flush()
        msg_id = msg.id
        res = {"message_id": msg.id, "kind": "reply", "applied": [], "pending": [], "discarded": []}

    if not res["pending"]:
        _log(
            db,
            p,
            field_key="",
            old_value="",
            new_value=text,
            quote=text,
            message_id=msg_id,
            kind="customer_change_request",
            status="pending",
            reason="Customer Change Request",
            actor_name=actor,
        )
        res["pending"].append({"key": "", "label": "Customer Change Request", "kind": "customer_change_request"})

    p.customer_confirmed_at = None
    p.status = "changes_requested"
    _log(
        db,
        p,
        field_key="",
        old_value="",
        new_value=text,
        quote=text,
        message_id=msg_id,
        kind="customer_change_request",
        status="applied",
        reason="Customer Change Request",
        actor_name=actor,
    )
    db.commit()
    db.refresh(p)
    res["summary"] = summarize(p)
    return res


# ---------- team actions ----------
def edit_field(
    db: Session,
    p: Project,
    key: str,
    value: str | None = None,
    status: str | None = None,
    actor_name: str = "",
    actor_id: int | None = None,
):
    f = next((x for x in p.fields if x.key == key), None)
    if not f:
        raise KeyError(key)
    if status and status not in ("missing", "unclear", "awaiting", "confirmed", "done"):
        raise ValueError("Bad status")
    new_val = f.value if value is None else value.strip()
    new_status = status or f.status
    if value is not None and status is None:
        new_status = "confirmed" if new_val else "missing"
    who = actor_name.strip() or "Team"
    _log(
        db,
        p,
        field_key=key,
        old_value=f.value,
        new_value=new_val,
        kind="edit",
        status="applied",
        reason=f"Edited by {who} (status {f.status} to {new_status})",
        actor_name=who,
        actor_id=actor_id,
    )
    f.value, f.status = new_val, new_status
    if value is not None and value.strip() != "":
        f.quote = f.quote or ""
    db.commit()


def resolve_change(
    db: Session,
    p: Project,
    change: Change,
    approve: bool,
    value: str | None = None,
    actor_name: str = "",
    actor_id: int | None = None,
):
    if change.status != "pending":
        raise ValueError("Already resolved")
    who = actor_name.strip() or "Team"
    if approve and change.field_key:
        f = next(x for x in p.fields if x.key == change.field_key)
        new_val = (value if value is not None else change.new_value).strip()
        _log(
            db,
            p,
            field_key=f.key,
            old_value=f.value,
            new_value=new_val,
            quote=change.quote,
            message_id=change.message_id,
            kind=change.kind,
            status="applied",
            reason=f"Approved by {who}",
            actor_name=who,
            actor_id=actor_id,
        )
        f.value, f.quote, f.status, f.source_message_id = new_val, change.quote, "confirmed", change.message_id
    change.status = "applied" if approve else "rejected"
    change.actor_name = who
    change.actor_id = actor_id
    if not approve:
        change.reason = f"Rejected by {who}" + (f" ({change.reason})" if change.reason else "")
    elif not change.field_key:
        change.reason = f"Approved by {who}" + (f" ({change.reason})" if change.reason else "")
    db.commit()


# ---------- step 7: draft the confirmation email ----------
def gaps(p: Project) -> list[Field]:
    return [f for f in p.fields if (f.required and f.status in OPEN) or (not f.required and f.status in ("unclear", "awaiting"))]


def _project_draft_lock(project_id: int) -> threading.Lock:
    with _DRAFT_LOCKS_GUARD:
        lock = _DRAFT_LOCKS.get(project_id)
        if lock is None:
            lock = threading.Lock()
            _DRAFT_LOCKS[project_id] = lock
        return lock


def _human_ai_error(exc: Exception) -> str:
    if isinstance(exc, LLMUnavailable):
        return "API key missing or invalid"
    if isinstance(exc, (TimeoutError, FuturesTimeout)):
        return "AI service timed out"
    msg = str(exc).lower()
    if any(k in msg for k in ("api_key", "api key", "invalid_api_key", "401", "unauthorized", "authentication")):
        return "API key missing or invalid"
    if any(k in msg for k in ("timed out", "timeout")):
        return "AI service timed out"
    if any(k in msg for k in ("429", "rate limit", "rate_limit", "too many requests")):
        return "AI rate limit reached"
    if any(k in msg for k in ("connection", "network", "dns", "name or service", "unreachable", "reset by peer", "broken pipe")):
        return "Network error reaching AI service"
    if any(k in msg for k in ("json", "validation", "pydantic", "bad output", "invalid output", "expecting value")):
        return "AI returned an unreadable response"
    return "AI service unavailable"


def _is_non_retryable_ai_error(exc: Exception) -> bool:
    return isinstance(exc, LLMUnavailable) or _human_ai_error(exc) == "API key missing or invalid"


def _call_email_ai_with_retries(
    project_name: str, customer: str, gaps_list: list[dict]
) -> tuple[bool, dict[str, str], str | None, str | None, str | None, str]:
    deadline = time.monotonic() + DRAFT_AI_TIMEOUT_SECONDS
    max_attempts = 1 + len(DRAFT_RETRY_DELAYS)
    last_exc: Exception | None = None

    for attempt in range(max_attempts):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            last_exc = TimeoutError("AI service timed out")
            break
        ex = ThreadPoolExecutor(max_workers=1)
        try:
            fut = ex.submit(crews.write_email_parts, project_name, customer, gaps_list)
            qset, parts = fut.result(timeout=remaining)
            qmap = {q.key: q.question.strip() for q in qset.questions if q.question.strip()}
            subject = (parts.subject or "").strip()
            intro = (parts.intro or "").strip()
            closing = (parts.closing or "").strip()
            if not subject or not intro or not closing:
                raise ValueError("AI returned an invalid output")
            return True, qmap, subject, intro, closing, ""
        except Exception as exc:
            last_exc = exc
            if _is_non_retryable_ai_error(exc) or attempt >= len(DRAFT_RETRY_DELAYS):
                break
            delay = DRAFT_RETRY_DELAYS[attempt]
            if deadline - time.monotonic() <= delay:
                last_exc = TimeoutError("AI service timed out")
                break
            time.sleep(delay)
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

    return False, {}, None, None, None, _human_ai_error(last_exc or RuntimeError("AI service unavailable"))


def _render_email_content(
    p: Project,
    gs: list[Field],
    qmap: dict[str, str],
    subject: str | None,
    intro: str | None,
    closing: str | None,
) -> tuple[str, str, list[dict]]:
    subject = subject or f"Quick questions about your project: {p.name}"
    intro = intro or "Thank you for your request. Before we start, we would like to confirm a few details so that we build exactly what you need."
    closing = closing or "Please reply to the numbered questions above. If something is not decided yet, just tell us and we will wait."
    questions = [{"number": i + 1, "key": f.key, "question": qmap.get(f.key) or f.hint} for i, f in enumerate(gs)]

    understood = [f for f in p.fields if f.status in CLOSED and f.value]
    lines = [f"Hi {p.customer or 'there'},", "", intro, ""]
    if understood:
        lines.append("What we understood (in your words):")
        for f in understood:
            lines.append(f"- {f.label}: {f.value}" + (f"\n  You wrote: \u201c{f.quote}\u201d" if f.quote else ""))
        lines.append("")
    lines.append("What we still need from you:")
    byk = {f.key: f for f in gs}
    for q in questions:
        f = byk[q["key"]]
        lines.append(f"{q['number']}. {q['question']}")
        if f.quote:
            lines.append(f"   (You wrote: \u201c{f.quote}\u201d)")
    lines += ["", closing, "", "Thanks,", "[Your name]"]
    return subject, "\n".join(lines), questions


def draft_email(db: Session, p: Project) -> EmailDraft:
    with _project_draft_lock(p.id):
        gs = gaps(p)
        if not gs:
            raise ValueError("Nothing is left to ask: every required field is confirmed.")

        latest = db.query(EmailDraft).filter_by(project_id=p.id).order_by(EmailDraft.id.desc()).first()
        if latest is not None and not latest.sent:
            latest_keys = [q["key"] for q in json.loads(latest.questions or "[]")]
            current_keys = [f.key for f in gs]
            if latest_keys == current_keys:
                latest_msg = db.query(Message).filter_by(project_id=p.id).order_by(Message.id.desc()).first()
                latest_chg = db.query(Change).filter_by(project_id=p.id).order_by(Change.id.desc()).first()
                msg_newer = latest_msg is not None and latest_msg.created_at > latest.created_at
                chg_newer = latest_chg is not None and latest_chg.created_at > latest.created_at
                if not msg_newer and not chg_newer:
                    return latest

        gl = [{"key": f.key, "label": f.label, "hint": f.hint, "value": f.value} for f in gs]
        ok, qmap, subject, intro, closing, fail_reason = _call_email_ai_with_retries(p.name, p.customer, gl)
        subject_out, body_out, questions = _render_email_content(p, gs, qmap, subject, intro, closing)
        rnd = db.query(EmailDraft).filter_by(project_id=p.id).count() + 1
        e = EmailDraft(
            project_id=p.id,
            round=rnd,
            subject=subject_out,
            body=body_out,
            questions=json.dumps(questions),
            llm_used=ok,
            source="ai" if ok else "template",
            fail_reason="" if ok else fail_reason,
        )
        db.add(e)
        db.commit()
        return e


def retry_draft_ai(db: Session, p: Project, draft_id: int | None = None) -> tuple[EmailDraft, bool, str]:
    with _project_draft_lock(p.id):
        e = (
            db.get(EmailDraft, draft_id)
            if draft_id is not None
            else db.query(EmailDraft).filter_by(project_id=p.id).order_by(EmailDraft.id.desc()).first()
        )
        if not e or e.project_id != p.id:
            raise KeyError("Draft not found")
        if e.sent:
            raise ValueError("Cannot replace a draft that has already been sent.")
        gs = gaps(p)
        if not gs:
            raise ValueError("Nothing is left to ask: every required field is confirmed.")
        gl = [{"key": f.key, "label": f.label, "hint": f.hint, "value": f.value} for f in gs]
        ok, qmap, subject, intro, closing, fail_reason = _call_email_ai_with_retries(p.name, p.customer, gl)
        if not ok:
            return e, False, fail_reason
        subject_out, body_out, questions = _render_email_content(p, gs, qmap, subject, intro, closing)
        e.subject = subject_out
        e.body = body_out
        e.questions = json.dumps(questions)
        e.llm_used = True
        e.source = "ai"
        e.fail_reason = ""
        db.commit()
        return e, True, ""


def mark_sent(db: Session, p: Project, e: EmailDraft):
    e.sent = True
    keys = {q["key"] for q in json.loads(e.questions)}
    for f in p.fields:
        if f.key in keys and f.status in ("missing", "unclear"):
            f.status = "awaiting"
    db.commit()


# ---------- optional: send by email and read replies ----------
_SIMULATED_ANSWERS = {
    "goal": "Our main goal is to launch online bookings and reach 500 active monthly bookings within 60 days.",
    "audience": "Target users are local customers aged 20 to 45 and returning members.",
    "pages": "We need 6 pages: Home, Services, Pricing, Gallery, About Us, and Contact.",
    "screens": "Key screens needed are Login, Class Calendar, Booking Checkout, QR Check-in Pass, and Profile.",
    "features": "Must-have features are user login, online booking, and automated reminders.",
    "out_of_scope": "Desktop apps and multi-language translation are out of scope for v1.",
    "content_owner": "Our marketing manager will provide all copy, photos, and brand logos by 10 February 2027.",
    "platform": "Please build it using Next.js and Tailwind CSS.",
    "platforms": "It must run on both iOS and Android.",
    "integrations": "Connect to Razorpay for payments and SendGrid for email notifications.",
    "backend": "We do not have a backend yet, so please set up a PostgreSQL database and REST API.",
    "hosting": "We already own the domain on GoDaddy and will pay for cloud hosting.",
    "products": "We have 40 products and our store manager will upload them.",
    "payments": "Accept UPI, credit cards, and debit cards via Razorpay in INR.",
    "shipping": "Standard delivery across India within 3-5 business days.",
    "deadline": "We need the final launch by 15 March 2027.",
    "budget": "Our budget is fixed at Rs 1,50,000 paid across 3 milestones.",
    "revisions": "2 rounds of design revisions are included.",
    "definition_of_done": "Done means all core flows pass staging QA and live payments work end-to-end.",
    "support_after": "We need 30 days of post-launch bug-fix support.",
}


def send_draft(db: Session, p: Project, e: EmailDraft):
    if not p.customer_email:
        raise ValueError("Add the customer's email address first.")
    if "@" not in p.customer_email or "." not in p.customer_email.split("@")[-1]:
        raise ValueError("Enter a valid customer email address.")
    mailer.send_email(p.customer_email, e.subject, e.body, p.id)
    mark_sent(db, p, e)


def ingest_reply(db: Session, p: Project, raw_text: str, ext_id: str = "", commit: bool = True) -> dict:
    clean_text = mailer.strip_quoted(raw_text or "")
    if not clean_text:
        raise ValueError("The reply is empty after stripping quoted email history.")
    return process_message(db, p, clean_text, "reply", ext_id=ext_id, commit=commit)


def check_replies(db: Session, p: Project) -> dict:
    seen = {m.ext_id for m in db.query(Message).filter_by(project_id=p.id) if m.ext_id}
    results, skipped = [], 0
    for r in mailer.fetch_replies(p.id):
        if r["ext_id"] and r["ext_id"] in seen:
            skipped += 1
            continue
        results.append(ingest_reply(db, p, r["text"], ext_id=r["ext_id"] or f"no-id-{len(results)}-{hash(r['text'])}"))
        seen.add(r["ext_id"])
    return {"new_replies": len(results), "already_read": skipped, "results": results}


def build_simulated_reply(p: Project) -> str:
    customer = p.customer or "Client"
    lines = ["Hi team,", "", "Thanks for following up! Here are our answers:"]
    open_fields = [f for f in p.fields if f.status in OPEN]
    clear_keys = [f.key for f in open_fields if f.key != "design_refs"]
    picked = 0
    priority = ("deadline", "budget", "goal", "screens", "pages", "content_owner", "revisions", "definition_of_done")
    ordered = sorted(clear_keys, key=lambda k: (0, priority.index(k)) if k in priority else (1, 0))
    for k in ordered:
        if picked >= 4:
            break
        if k == "decision_maker":
            lines.append(f"- {customer} will give the final sign-off.")
            picked += 1
        elif k in _SIMULATED_ANSWERS:
            lines.append(f"- {_SIMULATED_ANSWERS[k]}")
            picked += 1

    # Also include one realistic ambiguous answer and/or scope conflict for the approval queue
    by_key = {f.key: f for f in p.fields}
    if "design_refs" in by_key and by_key["design_refs"].status in OPEN:
        lines.append("- For design references, maybe something clean and dark like Cult.fit or Nike Training Club.")
    if "platforms" in by_key and by_key["platforms"].status in CLOSED:
        lines.append("- Actually, please also include a web admin dashboard alongside iOS and Android.")
    elif "pages" in by_key and by_key["pages"].status in CLOSED:
        lines.append("- Actually, let's make it 8 pages total including a pricing FAQ page.")
    elif picked == 0 and not ("design_refs" in by_key and by_key["design_refs"].status in OPEN):
        lines.append("- Actually, let's target 30 March 2027 for launch and maybe add an automated WhatsApp reminder.")

    sender = config.SMTP_USER or "team@briefready.app"
    lines += [
        "",
        "Best,",
        customer,
        "",
        f"On Mon, 14 Dec 2026 at 17:00, BriefReady <{sender}> wrote:",
        f"> Hi {customer},",
        f"> Quick follow-up on {p.name} [BR-{p.id}]: could you confirm the open items above?",
    ]
    return "\n".join(lines)


def simulate_reply(db: Session, p: Project, custom_text: str | None = None) -> dict:
    raw = custom_text if (custom_text and custom_text.strip()) else build_simulated_reply(p)
    return ingest_reply(db, p, raw, ext_id=f"sim-{uuid.uuid4().hex[:12]}")


# ---------- export ----------
def brief_markdown(db: Session, p: Project) -> str:
    out = [f"# Project brief: {p.name}", "", f"Type: {TYPES[p.ptype]['label']}  |  Customer: {p.customer or '-'}", ""]
    s = summarize(p)
    out.append(f"Progress: {s['required_closed']} of {s['required']} required fields confirmed" + (" (ready to build)" if s["ready"] else ""))
    out.append("")
    for title, sts in (("Confirmed", ("confirmed", "done")), ("Unclear", ("unclear",)), ("Awaiting customer", ("awaiting",)), ("Missing", ("missing",))):
        fs = [f for f in p.fields if f.status in sts]
        out.append(f"## {title}")
        if not fs:
            out.append("- none")
        for f in fs:
            line = f"- **{f.label}**" + (f": {f.value}" if f.value else "")
            if f.status == "done":
                line += " (done)"
            out.append(line)
            if f.quote:
                out.append(f"  > \u201c{f.quote}\u201d")
        out.append("")
    out.append("## Original messages")
    for m in db.query(Message).filter_by(project_id=p.id).order_by(Message.id):
        out.append(f"**{m.kind.title()}** ({m.created_at:%d %b %Y})")
        out += [f"> {ln}" for ln in m.text.splitlines()]
        out.append("")
    return "\n".join(out)
