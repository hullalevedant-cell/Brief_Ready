import re

_SUBS = {"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-", "\u00a0": " "}


def norm(s: str) -> str:
    for a, b in _SUBS.items():
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", s).strip().lower()


def quote_in_text(quote: str, text: str) -> bool:
    """True only if the quoted words really appear in the customer's message.
    A quote may use '...' to skip words; every piece must appear."""
    q = norm(quote or "")
    if len(q) < 3:
        return False
    t = norm(text)
    parts = [p.strip() for p in re.split(r"\.\.\.|\u2026", q) if len(p.strip()) >= 3]
    return bool(parts) and all(p in t for p in parts)


def same_value(a: str, b: str) -> bool:
    clean = lambda s: re.sub(r"[^a-z0-9 ]", "", norm(s))
    return clean(a) == clean(b)
