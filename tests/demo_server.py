"""Try the interface WITHOUT a Groq key. A tiny rule-based fake replaces the AI.
Run:  python tests/demo_server.py      then open http://localhost:8000
(Only for looking at the interface. Real extraction uses LangChain + Groq.)"""
import os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ["GROQ_API_KEY"] = "demo"
os.environ.setdefault("DATABASE_URL", "sqlite:///./demo.db")
import uvicorn
from app import crews, extraction
from app.schemas import Extraction, FieldItem


def fake_extract(ptype, fields, message, kind, questions):
    items = []
    def add(key, sent, value, clarity="clear", why=""):
        if f"- {key}:" in fields:
            items.append(FieldItem(key=key, value=value, quote=sent, clarity=clarity, vague_reason=why))
    for sent in [s.strip() for s in re.split(r"(?<=[.!?])\s+", message) if s.strip()]:
        low = sent.lower()
        if m := re.search(r"(\d+)\s*pages", low): add("pages", sent, f"{m.group(1)} pages")
        if "contact form" in low or "blog" in low or "login" in low or "payment" in low:
            add("features", sent, ", ".join(w for w in ("contact form", "blog", "login", "payment") if w in low))
        if m := re.search(r"(?:by|before)\s+(\d{1,2}\s+\w+)", low): add("deadline", sent, m.group(1))
        elif re.search(r"quickly|asap|soon", low): add("deadline", sent, "as soon as possible", "vague", "quickly / asap")
        if re.search(r"(?:rs\.?|\u20b9|\$)\s?\d[\d,]*", low): add("budget", sent, re.search(r"(?:rs\.?|\u20b9|\$)\s?\d[\d,]*", low).group(0))
        if re.search(r"modern|clean|simple|nice", low): add("design_refs", sent, "modern, clean look", "vague", "modern / clean")
        if re.search(r"(send|provide).*(photos|images|logo|content)", low): add("content_owner", sent, "Customer provides content")
        if "bakery" in low or "shop" in low: add("goal", sent, "Promote the business online", "vague", "no measurable goal")
    return Extraction(items=items, general_agreement=bool(re.fullmatch(r"\W*(ok|okay|sure|sounds good|ok sure)\W*", message.strip().lower())) and not items)


def no_crew(*a, **k):
    raise RuntimeError("demo mode: no AI crew")


extraction.extract = fake_extract
crews.write_email_parts = no_crew
crews.review_reply = no_crew

if __name__ == "__main__":
    from app.main import app
    uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]) if len(sys.argv) > 1 else 8000)
