# BriefReady Parser Accuracy Report

<!-- metrics: {"requests": 25, "fields_total": 375, "exact_matches": 315, "gaps_found": 252, "gaps_missed": 19, "wrong_fills": 13, "quote_drops": 2, "overall_accuracy_pct": 84.0, "gap_detection_pct": 93.0} -->

- **Date:** 2026-12-15 22:52
- **Mode:** Live Groq (openai/gpt-oss-120b)
- **Dataset:** `tests/accuracy/requests.json` (25 requests, 375 fields)

## Summary Totals

| Metric | Value |
|---|---:|
| Gaps found | 252 |
| Gaps missed | 19 |
| Gap detection rate | 93.0% |
| Wrong fills (value stated when expected missing) | 13 |
| Quote-check drops | 2 |
| Exact field matches | 315 / 375 |
| Overall accuracy | 84.0% |

## Per-Request Results

| ID | Project type | Gaps found | Gaps missed | Wrong fills | Quote-check drops | Accuracy | Notes / Mismatches |
|---|---|---:|---:|---:|---:|---:|---|
| req-01 | website | 14 | 1 | 1 | 0 | 80.0% | goal: exp=missing, got=unclear; design_refs: exp=unclear, got=confirmed; deadline: exp=unclear, got=missing |
| req-02 | website | 12 | 2 | 1 | 0 | 86.7% | goal: exp=missing, got=confirmed; deadline: exp=unclear, got=confirmed |
| req-03 | website | 1 | 0 | 0 | 0 | 100.0% | Exact match |
| req-04 | website | 15 | 0 | 0 | 0 | 73.3% | pages: exp=unclear, got=missing; content_owner: exp=unclear, got=missing; deadline: exp=unclear, got=missing; budget: exp=unclear, got=missing |
| req-05 | website | 12 | 0 | 0 | 0 | 73.3% | audience: exp=confirmed, got=missing; features: exp=confirmed, got=missing; platform: exp=confirmed, got=missing; deadline: exp=unclear, got=missing |
| req-06 | website | 8 | 2 | 1 | 0 | 86.7% | deadline: exp=missing, got=confirmed; definition_of_done: exp=unclear, got=confirmed |
| req-07 | website | 15 | 0 | 0 | 0 | 86.7% | design_refs: exp=unclear, got=missing; deadline: exp=unclear, got=missing |
| req-08 | website | 10 | 1 | 0 | 0 | 93.3% | content_owner: exp=unclear, got=confirmed |
| req-09 | website | 7 | 0 | 0 | 0 | 100.0% | Exact match |
| req-10 | mobile_app | 11 | 1 | 1 | 0 | 93.3% | goal: exp=missing, got=confirmed |
| req-11 | mobile_app | 1 | 0 | 0 | 1 | 93.3% | features: exp=confirmed, got=missing |
| req-12 | mobile_app | 10 | 1 | 1 | 0 | 93.3% | goal: exp=missing, got=confirmed |
| req-13 | mobile_app | 13 | 0 | 0 | 0 | 66.7% | platforms: exp=confirmed, got=missing; screens: exp=unclear, got=missing; features: exp=confirmed, got=missing; content_owner: exp=unclear, got=missing; deadline: exp=unclear, got=missing |
| req-14 | mobile_app | 8 | 2 | 1 | 0 | 86.7% | goal: exp=missing, got=confirmed; definition_of_done: exp=unclear, got=confirmed |
| req-15 | mobile_app | 10 | 0 | 0 | 0 | 66.7% | audience: exp=confirmed, got=missing; platforms: exp=confirmed, got=missing; features: exp=confirmed, got=missing; deadline: exp=confirmed, got=missing; budget: exp=confirmed, got=missing |
| req-16 | mobile_app | 8 | 2 | 1 | 0 | 86.7% | goal: exp=missing, got=confirmed; screens: exp=unclear, got=confirmed |
| req-17 | mobile_app | 10 | 3 | 2 | 0 | 80.0% | goal: exp=missing, got=confirmed; audience: exp=missing, got=confirmed; deadline: exp=unclear, got=confirmed |
| req-18 | online_store | 13 | 0 | 0 | 0 | 80.0% | products: exp=confirmed, got=missing; payments: exp=confirmed, got=missing; deadline: exp=unclear, got=missing |
| req-19 | online_store | 8 | 1 | 0 | 0 | 93.3% | pages: exp=unclear, got=confirmed |
| req-20 | online_store | 14 | 0 | 0 | 0 | 86.7% | products: exp=unclear, got=missing; payments: exp=confirmed, got=missing |
| req-21 | online_store | 14 | 1 | 1 | 0 | 93.3% | products: exp=missing, got=confirmed |
| req-22 | online_store | 5 | 0 | 0 | 0 | 26.7% | goal: exp=confirmed, got=missing; audience: exp=confirmed, got=missing; products: exp=confirmed, got=missing; pages: exp=confirmed, got=missing; payments: exp=confirmed, got=missing; platform: exp=confirmed, got=missing; hosting: exp=confirmed, got=missing; deadline: exp=confirmed, got=missing; budget: exp=confirmed, got=missing; revisions: exp=confirmed, got=missing; definition_of_done: exp=unclear, got=missing |
| req-23 | online_store | 10 | 0 | 1 | 1 | 86.7% | features: exp=missing, got=unclear; decision_maker: exp=confirmed, got=missing |
| req-24 | online_store | 10 | 0 | 0 | 0 | 100.0% | Exact match |
| req-25 | online_store | 13 | 2 | 2 | 0 | 86.7% | deadline: exp=missing, got=confirmed; budget: exp=missing, got=confirmed |
| **TOTAL** | **25 requests** | **252** | **19** | **13** | **2** | **84.0%** | |
