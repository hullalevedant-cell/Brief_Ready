"""Optional email integration: send the confirmation email (SMTP) and read the customer's reply (IMAP).
Replies are matched to a project by the tag [BR-<project id>] in the subject line."""
import email
import imaplib
import re
import smtplib
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import parseaddr
from . import config


def smtp_ready() -> bool:
    return bool(config.SMTP_HOST and config.SMTP_USER and config.SMTP_FROM)


def imap_ready() -> bool:
    return bool(config.IMAP_HOST and config.IMAP_USER and config.IMAP_PASSWORD)


def tag(pid: int) -> str:
    return f"[BR-{pid}]"


def send_email(to: str, subject: str, body: str, pid: int):
    if not smtp_ready():
        raise RuntimeError("Email sending is not set up. Fill the SMTP_* values in .env.")
    msg = EmailMessage()
    msg["From"], msg["To"] = config.SMTP_FROM, to
    msg["Subject"] = subject if tag(pid) in subject else f"{subject} {tag(pid)}"
    msg.set_content(body)
    if config.SMTP_PORT == 465:
        with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as s:
            s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(msg)
    else:
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=30) as s:
            s.starttls()
            s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(msg)


def strip_quoted(text: str) -> str:
    """Keep only what the customer newly wrote: drop quoted lines and the 'On ... wrote:' tail."""
    out = []
    for line in text.splitlines():
        if re.match(r"^\s*(On .+wrote:|-{2,}\s*Original Message|From:\s.+)\s*$", line, re.I) or line.lstrip().startswith(">"):
            if line.lstrip().startswith(">"):
                continue
            break
        out.append(line)
    return "\n".join(out).strip()


def _body(msg) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and not part.get_filename():
                return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        return ""
    return (msg.get_payload(decode=True) or b"").decode(msg.get_content_charset() or "utf-8", "replace")


def parse_reply(raw: bytes) -> dict:
    msg = email.message_from_bytes(raw)
    return {"ext_id": (msg.get("Message-ID") or "").strip(),
            "from": parseaddr(msg.get("From", ""))[1].lower(),
            "subject": str(make_header(decode_header(msg.get("Subject", "")))),
            "text": strip_quoted(_body(msg))}


def fetch_replies(pid: int, from_addr: str = "") -> list[dict]:
    """Return replies in the inbox whose subject carries this project's tag."""
    if not imap_ready():
        raise RuntimeError("Reading replies is not set up. Fill the IMAP_* values in .env.")
    out = []
    box = imaplib.IMAP4_SSL(config.IMAP_HOST, config.IMAP_PORT)
    try:
        box.login(config.IMAP_USER, config.IMAP_PASSWORD)
        box.select("INBOX", readonly=True)
        _, data = box.search(None, "SUBJECT", f'"{tag(pid)}"')
        for num in (data[0] or b"").split():
            _, parts = box.fetch(num, "(RFC822)")
            r = parse_reply(parts[0][1])
            if from_addr and r["from"] != from_addr.lower():
                continue
            if r["from"] == config.SMTP_FROM.lower() or not r["text"]:
                continue  # skip our own sent mail and empty replies
            out.append(r)
    finally:
        try:
            box.logout()
        except Exception:
            pass
    return out
