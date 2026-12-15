"""Accuracy test runner for the BriefReady parser pipeline.

Runs every request in tests/accuracy/requests.json through pipeline.process_message
(using the live Groq model when GROQ_API_KEY is set, or a deterministic mocked
parser otherwise), compares predicted field statuses against expected labels,
prints a summary table, and writes docs/accuracy_report.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

# Isolate database writes from briefready.db before importing app.db
_TMP_DIR = tempfile.mkdtemp(prefix="briefready_acc_")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{os.path.join(_TMP_DIR, 'accuracy.db')}")
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")
_cred_file = os.path.join(os.environ.get("LOCALAPPDATA", ""), "crewai", "credentials", "secret.key")
try:
    if not os.environ.get("LOCALAPPDATA"):
        raise PermissionError("LOCALAPPDATA unset")
    if os.path.exists(_cred_file):
        with open(_cred_file, "rb"):
            pass
except OSError:
    _app_tmp = os.path.join(_TMP_DIR, "appdata")
    os.makedirs(_app_tmp, exist_ok=True)
    os.environ["LOCALAPPDATA"] = _app_tmp
    os.environ["APPDATA"] = _app_tmp

from app import config, extraction, pipeline  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.schemas import Extraction, FieldItem  # noqa: E402

REQUESTS_PATH = Path(__file__).resolve().parent / "requests.json"
DEFAULT_REPORT = ROOT / "docs" / "accuracy_report.md"
BASELINE_REPORT = ROOT / "docs" / "accuracy_baseline.md"

_VAGUE_TIME_RE = re.compile(
    r"\b(before the new year|asap|soon|quickly|end of the month|next week|in a few days|jaldi chahiye|jaldi|urgent)\b",
    re.IGNORECASE,
)
_EXACT_DATE_RE = re.compile(
    r"\b(\d{1,2}\s+(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:tember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\s+\d{4})\b",
    re.IGNORECASE,
)


def mock_extract(ptype: str, fields_desc: str, message: str, kind: str, questions: str) -> Extraction:
    """Deterministic fallback parser used when GROQ_API_KEY is not set."""
    items: list[FieldItem] = []
    allowed = {
        line.split(":", 1)[0][2:].strip()
        for line in fields_desc.splitlines()
        if line.startswith("- ") and ":" in line
    }

    def add(key: str, value: str, quote: str, clarity: str = "clear", vague_reason: str = ""):
        if key in allowed and not any(it.key == key for it in items):
            items.append(FieldItem(key=key, value=value, quote=quote, clarity=clarity, vague_reason=vague_reason))

    low = message.lower()
    if re.fullmatch(r"\W*(ok|okay|sure|sounds good|ok sure|haan|haan theek hai|theek hai)\W*", low.strip()):
        return Extraction(items=[], general_agreement=True)

    for sent in [s.strip() for s in re.split(r"(?<=[.!?])\s+", message) if s.strip()]:
        sl = sent.lower()
        # Scope: pages / screens
        if "pages" in allowed:
            if m := re.search(r"(\d+)\s*(?:-\s*\d+\s*)?pages?\s*:\s*([^.]+)", sent, re.I):
                add("pages", m.group(0), m.group(0), "clear")
            elif m := re.search(r"(\d+)-page\s+website\s*\(([^)]+)\)", sent, re.I):
                add("pages", m.group(0), m.group(0), "clear")
            elif m := re.search(r"pages\s+needed:\s*([^.]+)", sent, re.I):
                add("pages", m.group(1).strip(), m.group(0), "clear")
            elif m := re.search(r"(a few pages|around \d+ or \d+ pages|\d+(?:-\d+)?\s*pages\s*chalega|standard pages[^.]+)", sent, re.I):
                add("pages", m.group(1), m.group(0), "vague", m.group(1))
        if "screens" in allowed:
            if m := re.search(r"required screens:\s*([^.]+)", sent, re.I):
                add("screens", m.group(1).strip(), m.group(0), "clear")
            elif m := re.search(r"(basic screens[^.]+|some screens[^.]+|\d+-\d+\s*screens\s*chalega(?:\s*shayed)?)", sent, re.I):
                add("screens", m.group(1), m.group(0), "vague", m.group(1))

        # Deadline
        if m := _EXACT_DATE_RE.search(sent):
            if "deadline" in sl or "launch" in sl or "target" in sl:
                add("deadline", m.group(1), sent, "clear")
        if m := _VAGUE_TIME_RE.search(sent):
            add("deadline", m.group(0), sent, "vague", m.group(0))

        # Budget
        if m := re.search(r"(?:rs\.?\s*[\d,]+|\$[\d,]+)\s*fixed", sl, re.I):
            add("budget", m.group(0), sent, "clear")
        elif m := re.search(r"(around\s+\d+k\s*maybe|budget thoda tight|\d+k\s*ke aas paas)", sl, re.I):
            add("budget", m.group(0), sent, "vague", m.group(0))

        # Content owner
        if re.search(r"(coordinator|manager|lead)\s+\w+\s+will\s+(?:send|provide|share)\s+all", sl):
            add("content_owner", sent, sent, "clear")
        elif re.search(r"(photos baad mein|send the copy later|baad mein denge|probably send photos later)", sl):
            add("content_owner", sent, sent, "vague", "unspecified timing or partial assets")

        # Design refs
        if m := re.search(r"(modern[^.]*like \w+|clean like \w+|simple[^.]*like \w+|simple sa design)", sl):
            add("design_refs", m.group(0), sent, "vague", m.group(0))

        # Platforms / Platform
        if "platforms" in allowed:
            if "ios and android" in sl:
                add("platforms", "iOS and Android", sent, "clear")
            elif "android" in sl:
                add("platforms", "Android", sent, "clear")
            elif "ios" in sl:
                add("platforms", "iOS", sent, "clear")
        if "platform" in allowed:
            for plat in ("WordPress", "Next.js", "Webflow", "Shopify", "WooCommerce"):
                if plat.lower() in sl:
                    add("platform", plat, sent, "clear")
                    break

        # Payments / Products / Shipping / Features / Definition of done
        if "payments" in allowed and any(w in sl for w in ("upi", "razorpay", "stripe", "cashfree", "cash on delivery")):
            if "stripe subscriptions" not in sl and "razorpay donation" not in sl:
                add("payments", sent, sent, "clear")
        if "products" in allowed:
            if m := re.search(r"(\d+\s*(?:products|skus))[^.]*(?:myself|team|manager|lead|staff)", sl):
                add("products", m.group(0), sent, "clear")
            elif "maybe 100+ items" in sl:
                add("products", "maybe 100+ items", sent, "vague", "maybe")
        if "shipping" in allowed and any(w in sl for w in ("shipping", "shiprocket", "delivery across")):
            add("shipping", sent, sent, "clear")
        if "definition_of_done" in allowed:
            if any(w in sl for w in ("pass end-to-end", "all 5 pages are live")):
                add("definition_of_done", sent, sent, "clear")
            elif any(w in sl for w in ("looks great", "feels peaceful", "place orders nicely")):
                add("definition_of_done", sent, sent, "vague", "subjective quality criteria")

    return Extraction(items=items, general_agreement=False)


def evaluate_request(req: dict, use_live: bool) -> dict:
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    with SessionLocal() as db:
        proj = pipeline.create_project(db, name=f"Accuracy {req['id']}", ptype=req["project_type"])
        res = None
        last_err = None
        attempts = 3 if use_live else 1
        for attempt in range(attempts):
            try:
                res = pipeline.process_message(db, proj, req["text"], kind="request")
                break
            except Exception as exc:
                last_err = exc
                if attempt < attempts - 1:
                    time.sleep(2 * (attempt + 1))
        if res is None:
            raise RuntimeError(f"Parser failed on {req['id']}: {last_err}")

        by_key = {f.key: f for f in proj.fields}
        expected = req["expected"]
        exact_matches = 0
        gaps_found = 0
        gaps_missed = 0
        wrong_fills = 0
        mismatches = []

        for key, exp_status in expected.items():
            f = by_key[key]
            act_status = f.status
            if act_status == exp_status:
                exact_matches += 1
            else:
                mismatches.append(f"{key}: exp={exp_status}, got={act_status}")

            if exp_status in ("missing", "unclear"):
                if act_status in ("missing", "unclear"):
                    gaps_found += 1
                else:
                    gaps_missed += 1

            if exp_status == "missing" and (act_status != "missing" or bool((f.value or "").strip())):
                wrong_fills += 1

        quote_drops = sum(
            1 for d in res.get("discarded", []) if "quote" in d.get("reason", "").lower()
        )
        total_fields = len(expected)
        accuracy_pct = round(100.0 * exact_matches / total_fields, 1) if total_fields else 0.0

        return {
            "id": req["id"],
            "project_type": req["project_type"],
            "fields_total": total_fields,
            "exact_matches": exact_matches,
            "gaps_found": gaps_found,
            "gaps_missed": gaps_missed,
            "wrong_fills": wrong_fills,
            "quote_drops": quote_drops,
            "accuracy_pct": accuracy_pct,
            "mismatches": mismatches,
        }


def compute_totals(rows: list[dict]) -> dict:
    fields_total = sum(r["fields_total"] for r in rows)
    exact_matches = sum(r["exact_matches"] for r in rows)
    gaps_found = sum(r["gaps_found"] for r in rows)
    gaps_missed = sum(r["gaps_missed"] for r in rows)
    wrong_fills = sum(r["wrong_fills"] for r in rows)
    quote_drops = sum(r["quote_drops"] for r in rows)
    overall_acc = round(100.0 * exact_matches / fields_total, 1) if fields_total else 0.0
    gap_total = gaps_found + gaps_missed
    gap_rate = round(100.0 * gaps_found / gap_total, 1) if gap_total else 0.0
    return {
        "requests": len(rows),
        "fields_total": fields_total,
        "exact_matches": exact_matches,
        "gaps_found": gaps_found,
        "gaps_missed": gaps_missed,
        "wrong_fills": wrong_fills,
        "quote_drops": quote_drops,
        "overall_accuracy_pct": overall_acc,
        "gap_detection_pct": gap_rate,
    }


def _load_baseline_totals(path: Path) -> dict | None:
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8")
    m = re.search(r"<!--\s*metrics:\s*(\{.*?\})\s*-->", text)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def print_table(rows: list[dict], totals: dict, mode_label: str):
    print(f"\nBriefReady Parser Accuracy Test ({mode_label})")
    header = f"{'ID':<8} {'Type':<13} {'GapsFound':>9} {'GapsMiss':>8} {'WrongFill':>9} {'QuoteDrop':>9} {'Accuracy':>9}"
    print("-" * len(header))
    print(header)
    print("-" * len(header))
    for r in rows:
        print(
            f"{r['id']:<8} {r['project_type']:<13} {r['gaps_found']:>9} {r['gaps_missed']:>8} "
            f"{r['wrong_fills']:>9} {r['quote_drops']:>9} {r['accuracy_pct']:>8.1f}%"
        )
    print("-" * len(header))
    print(
        f"{'TOTAL':<8} {str(totals['requests']) + ' reqs':<13} {totals['gaps_found']:>9} {totals['gaps_missed']:>8} "
        f"{totals['wrong_fills']:>9} {totals['quote_drops']:>9} {totals['overall_accuracy_pct']:>8.1f}%"
    )
    print(f"Gap detection rate: {totals['gap_detection_pct']:.1f}% ({totals['gaps_found']}/{totals['gaps_found'] + totals['gaps_missed']})\n")


def render_markdown(rows: list[dict], totals: dict, mode_label: str, run_date: str, baseline: dict | None = None) -> str:
    lines = [
        "# BriefReady Parser Accuracy Report",
        "",
        f"<!-- metrics: {json.dumps(totals)} -->",
        "",
        f"- **Date:** {run_date}",
        f"- **Mode:** {mode_label}",
        f"- **Dataset:** `tests/accuracy/requests.json` ({totals['requests']} requests, {totals['fields_total']} fields)",
        "",
        "## Summary Totals",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Gaps found | {totals['gaps_found']} |",
        f"| Gaps missed | {totals['gaps_missed']} |",
        f"| Gap detection rate | {totals['gap_detection_pct']:.1f}% |",
        f"| Wrong fills (value stated when expected missing) | {totals['wrong_fills']} |",
        f"| Quote-check drops | {totals['quote_drops']} |",
        f"| Exact field matches | {totals['exact_matches']} / {totals['fields_total']} |",
        f"| Overall accuracy | {totals['overall_accuracy_pct']:.1f}% |",
        "",
    ]

    if baseline:
        def delta(curr, prev, suffix=""):
            diff = round(curr - prev, 1) if isinstance(curr, float) else curr - prev
            sign = "+" if diff > 0 else ""
            return f"{sign}{diff}{suffix}"

        lines += [
            "## Before vs After Comparison",
            "",
            "| Metric | Baseline (Before) | Current (After) | Change |",
            "|---|---:|---:|---:|",
            f"| Gaps found | {baseline['gaps_found']} | {totals['gaps_found']} | {delta(totals['gaps_found'], baseline['gaps_found'])} |",
            f"| Gaps missed | {baseline['gaps_missed']} | {totals['gaps_missed']} | {delta(totals['gaps_missed'], baseline['gaps_missed'])} |",
            f"| Gap detection rate | {baseline['gap_detection_pct']:.1f}% | {totals['gap_detection_pct']:.1f}% | {delta(totals['gap_detection_pct'], baseline['gap_detection_pct'], '%')} |",
            f"| Wrong fills | {baseline['wrong_fills']} | {totals['wrong_fills']} | {delta(totals['wrong_fills'], baseline['wrong_fills'])} |",
            f"| Quote-check drops | {baseline['quote_drops']} | {totals['quote_drops']} | {delta(totals['quote_drops'], baseline['quote_drops'])} |",
            f"| Overall accuracy | {baseline['overall_accuracy_pct']:.1f}% | {totals['overall_accuracy_pct']:.1f}% | {delta(totals['overall_accuracy_pct'], baseline['overall_accuracy_pct'], '%')} |",
            "",
        ]

    lines += [
        "## Per-Request Results",
        "",
        "| ID | Project type | Gaps found | Gaps missed | Wrong fills | Quote-check drops | Accuracy | Notes / Mismatches |",
        "|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for r in rows:
        notes = "; ".join(r["mismatches"]) if r["mismatches"] else "Exact match"
        lines.append(
            f"| {r['id']} | {r['project_type']} | {r['gaps_found']} | {r['gaps_missed']} | "
            f"{r['wrong_fills']} | {r['quote_drops']} | {r['accuracy_pct']:.1f}% | {notes} |"
        )
    lines += [
        f"| **TOTAL** | **{totals['requests']} requests** | **{totals['gaps_found']}** | **{totals['gaps_missed']}** | "
        f"**{totals['wrong_fills']}** | **{totals['quote_drops']}** | **{totals['overall_accuracy_pct']:.1f}%** | |",
        "",
    ]
    return "\n".join(lines)


def run_accuracy(
    requests_path: Path = REQUESTS_PATH,
    output_path: Path = DEFAULT_REPORT,
    baseline_path: Path | None = BASELINE_REPORT,
    force_mock: bool = False,
) -> tuple[list[dict], dict]:
    requests = json.loads(requests_path.read_text(encoding="utf-8"))
    key = config.GROQ_API_KEY
    use_live = bool(key) and key not in ("test-key", "demo") and not force_mock

    orig_extract = extraction.extract
    if not use_live:
        extraction.extract = mock_extract
        mode_label = "Mocked parser (no live GROQ_API_KEY)"
    else:
        mode_label = f"Live Groq ({config.GROQ_MODEL})"

    try:
        rows = [evaluate_request(req, use_live=use_live) for req in requests]
    finally:
        extraction.extract = orig_extract

    totals = compute_totals(rows)
    run_date = datetime.now().strftime("%Y-%m-%d %H:%M")
    baseline = None
    if baseline_path and output_path.resolve() != baseline_path.resolve():
        baseline = _load_baseline_totals(baseline_path)

    print_table(rows, totals, mode_label)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    md = render_markdown(rows, totals, mode_label, run_date, baseline=baseline)
    output_path.write_text(md, encoding="utf-8")
    print(f"Report written to {output_path}")
    return rows, totals


def main():
    parser = argparse.ArgumentParser(description="Run BriefReady parser accuracy tests.")
    parser.add_argument("--mock", action="store_true", help="Force the mocked parser even if GROQ_API_KEY is set.")
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT, help="Markdown output path.")
    parser.add_argument("--no-baseline", action="store_true", help="Skip before/after comparison against baseline.")
    args = parser.parse_args()
    baseline = None if args.no_baseline else BASELINE_REPORT
    run_accuracy(output_path=args.output, baseline_path=baseline, force_mock=args.mock)


if __name__ == "__main__":
    main()
