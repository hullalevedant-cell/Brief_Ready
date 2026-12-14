"""Optional email integration: send the confirmation email (SMTP) and read the customer's reply (IMAP).
Replies are matched to a project by the tag [BR-<project id>] in the subject line."""
import email
import html as html_mod
import imaplib
import re
import smtplib
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import parseaddr
from . import config


def _smtp_host() -> str:
    return config.SMTP_HOST or ("smtp.gmail.com" if config.SMTP_USER else "")


def _smtp_from() -> str:
    return config.SMTP_FROM or config.SMTP_USER


def _imap_user() -> str:
    return config.IMAP_USER or config.SMTP_USER


def _imap_password() -> str:
    return config.IMAP_PASSWORD or config.SMTP_PASSWORD


def _imap_host() -> str:
    return config.IMAP_HOST or ("imap.gmail.com" if _imap_user() else "")


def smtp_ready() -> bool:
    return bool(_smtp_host() and config.SMTP_USER and config.SMTP_PASSWORD and _smtp_from())


def imap_ready() -> bool:
    return bool(_imap_host() and _imap_user() and _imap_password())


def tag(pid: int) -> str:
    return f"[BR-{pid}]"


def send_email(to: str, subject: str, body: str, pid: int):
    if not smtp_ready():
        raise RuntimeError("Email sending is not set up. Fill the SMTP_* values in .env.")
    msg = EmailMessage()
    msg["From"], msg["To"] = _smtp_from(), to
    msg["Subject"] = subject if tag(pid) in subject else f"{subject} {tag(pid)}"
    msg["X-BriefReady-Outbound"] = "1"
    msg.set_content(body)
    host = _smtp_host()
    if config.SMTP_PORT == 465:
        with smtplib.SMTP_SSL(host, config.SMTP_PORT, timeout=30) as s:
            s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, config.SMTP_PORT, timeout=30) as s:
            s.starttls()
            s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(msg)


def strip_quoted(text: str) -> str:
    """Keep only what the customer newly wrote: drop quoted lines and the 'On ... wrote:' tail."""
    lines = text.splitlines()
    out = []
    for i, line in enumerate(lines):
        if line.lstrip().startswith(">"):
            continue
        if re.match(r"^\s*(On .+wrote:|-{2,}\s*Original Message.*|_{10,}|From:\s.+)\s*$", line, re.I):
            break
        if (
            re.match(r"^\s*On\s+.+$", line, re.I)
            and i + 1 < len(lines)
            and re.match(r"^\s*wrote:\s*$", lines[i + 1], re.I)
        ):
            break
        out.append(line)
    return "\n".join(out).strip()


def _strip_html(raw_html: str) -> str:
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", "", raw_html)
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</(p|div|li|tr|h[1-6])>", "\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return html_mod.unescape(text)


def _decode_part(part) -> str:
    payload = part.get_payload(decode=True)
    if not payload:
        return ""
    return payload.decode(part.get_content_charset() or "utf-8", "replace")


def _body(msg) -> str:
    if msg.is_multipart():
        html_fallback = ""
        for part in msg.walk():
            if part.get_filename():
                continue
            ctype = part.get_content_type()
            if ctype == "text/plain":
                txt = _decode_part(part)
                if txt.strip():
                    return txt
            elif ctype == "text/html" and not html_fallback:
                html_fallback = _strip_html(_decode_part(part))
        return html_fallback
    txt = _decode_part(msg)
    return _strip_html(txt) if msg.get_content_type() == "text/html" else txt


def parse_reply(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw)
    from_addr = parseaddr(msg.get("From", ""))[1].lower()
    subject = str(make_header(decode_header(msg.get("Subject", ""))))
    smtp_from = _smtp_from().lower()
    is_outbound = (msg.get("X-BriefReady-Outbound") or "").strip() == "1" or (
        bool(smtp_from)
        and from_addr == smtp_from
        and not subject.lower().lstrip().startswith("re:")
        and not msg.get("In-Reply-To")
    )
    return {
        "ext_id": (msg.get("Message-ID") or "").strip(),
        "from": from_addr,
        "subject": subject,
        "text": strip_quoted(_body(msg)),
        "is_outbound": is_outbound,
    }


def fetch_replies(pid: int, from_addr: str = "") -> list[dict]:
    """Return unseen replies in the inbox whose subject carries this project's tag."""
    if not imap_ready():
        raise RuntimeError("Reading replies is not set up. Fill the IMAP_* values in .env.")
    out = []
    box = imaplib.IMAP4_SSL(_imap_host(), config.IMAP_PORT)
    try:
        box.login(_imap_user(), _imap_password())
        box.select("INBOX")
        _, data = box.search(None, "UNSEEN", "SUBJECT", f'"{tag(pid)}"')
        for num in (data[0] or b"").split():
            _, parts = box.fetch(num, "(BODY.PEEK[])")
            raw = parts[0][1] if parts and isinstance(parts[0], tuple) else None
            if not raw:
                continue
            r = parse_reply(raw)
            if tag(pid).lower() not in r["subject"].lower():
                continue
            if from_addr and r["from"] != from_addr.lower():
                continue
            if r.get("is_outbound") or not r["text"]:
                continue  # skip our own sent mail and empty replies
            box.store(num, "+FLAGS", "\\Seen")
            out.append(r)
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return out
