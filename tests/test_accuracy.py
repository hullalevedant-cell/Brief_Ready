"""Fixed 5-case parser accuracy subset and Hinglish/vague-time checks for pytest (no API key needed)."""
import json
import os
import tempfile
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///" + os.path.join(tempfile.mkdtemp(), "acc_test.db"))
os.environ.setdefault("GROQ_API_KEY", "test-key")
os.environ.setdefault("TEAM_PASSWORD", "")
os.environ.setdefault("DISABLE_AUTH", "true")

import pytest  # noqa: E402
from app import crews, extraction, pipeline  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.schemas import Extraction, FieldItem, Verdict, VerdictSet  # noqa: E402
from tests.accuracy.run import evaluate_request, mock_extract  # noqa: E402

REQUESTS = {
    item["id"]: item
    for item in json.loads((Path(__file__).resolve().parent / "accuracy" / "requests.json").read_text(encoding="utf-8"))
}

FIXED_SUBSET_IDS = ["req-01", "req-04", "req-19", "req-21", "req-25"]


@pytest.fixture(autouse=True)
def reset_db_and_mock_ai(monkeypatch):
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    monkeypatch.setattr(extraction, "extract", mock_extract)
    yield


@pytest.mark.parametrize("req_id", FIXED_SUBSET_IDS)
def test_accuracy_fixed_subset(req_id):
    row = evaluate_request(REQUESTS[req_id], use_live=False)
    assert row["gaps_missed"] == 0
    assert row["wrong_fills"] == 0
    assert row["quote_drops"] == 0
    assert row["accuracy_pct"] == 100.0


@pytest.mark.parametrize(
    "phrase",
    [
        "before the new year",
        "ASAP",
        "soon",
        "quickly",
        "end of the month",
        "next week",
        "in a few days",
    ],
)
def test_vague_time_phrases_stay_unclear(phrase):
    with SessionLocal() as db:
        proj = pipeline.create_project(db, name="Vague time test", ptype="website")
        pipeline.process_message(db, proj, f"Need a dental clinic site {phrase}.", kind="request")
        deadline = next(f for f in proj.fields if f.key == "deadline")
        assert deadline.status == "unclear"


def test_hinglish_replies_go_to_approval_list(monkeypatch):
    def fake_hinglish_extract(ptype, fields_desc, message, kind, questions):
        low = message.lower()
        if "haan theek hai" in low:
            return Extraction(items=[], general_agreement=True)
        return Extraction(
            items=[
                FieldItem(key="pages", value="7 pages", quote="7 pages chalega", clarity="vague", vague_reason="chalega"),
                FieldItem(key="deadline", value="jaldi chahiye", quote="jaldi chahiye", clarity="vague", vague_reason="jaldi chahiye"),
            ]
        )

    monkeypatch.setattr(extraction, "extract", fake_hinglish_extract)
    monkeypatch.setattr(
        crews,
        "review_reply",
        lambda reply, q, props: VerdictSet(
            verdicts=[
                Verdict(key="pages", verdict="ambiguous", reason="chalega is tentative"),
                Verdict(key="deadline", verdict="ambiguous", reason="jaldi chahiye is vague"),
            ]
        ),
    )

    with SessionLocal() as db:
        proj = pipeline.create_project(db, name="Hinglish test", ptype="website")
        # 1. Pure Hinglish general agreement reply -> approval list, 0 auto-confirmed
        res1 = pipeline.process_message(db, proj, "haan theek hai", kind="reply")
        assert len(res1["pending"]) == 1
        assert res1["pending"][0]["label"] == "General reply"
        assert all(f.status == "missing" for f in proj.fields)

        # 2. Vague Hinglish reply -> approval list, never auto-confirmed
        res2 = pipeline.process_message(db, proj, "7 pages chalega, jaldi chahiye", kind="reply")
        assert sorted(p["key"] for p in res2["pending"]) == ["deadline", "pages"]
        assert all(p["kind"] == "ambiguous" for p in res2["pending"])
        pages = next(f for f in proj.fields if f.key == "pages")
        deadline = next(f for f in proj.fields if f.key == "deadline")
        assert pages.status == "missing"
        assert deadline.status == "missing"
