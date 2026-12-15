# BriefReady Parser Accuracy Report

<!-- metrics: {"requests": 25, "fields_total": 375, "exact_matches": 343, "gaps_found": 258, "gaps_missed": 13, "wrong_fills": 2, "quote_drops": 0, "overall_accuracy_pct": 91.5, "gap_detection_pct": 95.2} -->

- **Date:** 2026-12-15 23:06
- **Mode:** Live Groq (openai/gpt-oss-120b)
- **Dataset:** `tests/accuracy/requests.json` (25 requests, 375 fields)

## Summary Totals

| Metric | Value |
|---|---:|
| Gaps found | 258 |
| Gaps missed | 13 |
| Gap detection rate | 95.2% |
| Wrong fills (value stated when expected missing) | 2 |
| Quote-check drops | 0 |
| Exact field matches | 343 / 375 |
| Overall accuracy | 91.5% |

## Before vs After Comparison

| Metric | Baseline (Before) | Current (After) | Change |
|---|---:|---:|---:|
| Gaps found | 252 | 258 | +6 |
| Gaps missed | 19 | 13 | -6 |
| Gap detection rate | 93.0% | 95.2% | +2.2% |
| Wrong fills | 13 | 2 | -11 |
| Quote-check drops | 2 | 0 | -2 |
| Overall accuracy | 84.0% | 91.5% | +7.5% |

## Per-Request Results

| ID | Project type | Gaps found | Gaps missed | Wrong fills | Quote-check drops | Accuracy | Notes / Mismatches |
|---|---|---:|---:|---:|---:|---:|---|
| req-01 | website | 14 | 1 | 0 | 0 | 93.3% | design_refs: exp=unclear, got=confirmed |
| req-02 | website | 14 | 0 | 0 | 0 | 100.0% | Exact match |
| req-03 | website | 1 | 0 | 0 | 0 | 100.0% | Exact match |
| req-04 | website | 13 | 2 | 0 | 0 | 80.0% | pages: exp=unclear, got=confirmed; content_owner: exp=unclear, got=confirmed; budget: exp=unclear, got=missing |
| req-05 | website | 12 | 0 | 0 | 0 | 73.3% | audience: exp=confirmed, got=missing; features: exp=confirmed, got=missing; platform: exp=confirmed, got=missing; deadline: exp=unclear, got=missing |
| req-06 | website | 10 | 0 | 0 | 0 | 60.0% | audience: exp=confirmed, got=missing; pages: exp=confirmed, got=missing; features: exp=confirmed, got=missing; content_owner: exp=confirmed, got=missing; budget: exp=confirmed, got=missing; definition_of_done: exp=unclear, got=missing |
| req-07 | website | 15 | 0 | 0 | 0 | 93.3% | design_refs: exp=unclear, got=missing |
| req-08 | website | 11 | 0 | 0 | 0 | 60.0% | goal: exp=confirmed, got=missing; audience: exp=confirmed, got=missing; pages: exp=unclear, got=missing; features: exp=confirmed, got=missing; content_owner: exp=unclear, got=missing; deadline: exp=confirmed, got=missing |
| req-09 | website | 7 | 0 | 0 | 0 | 100.0% | Exact match |
| req-10 | mobile_app | 12 | 0 | 0 | 0 | 100.0% | Exact match |
| req-11 | mobile_app | 1 | 0 | 0 | 0 | 100.0% | Exact match |
| req-12 | mobile_app | 9 | 2 | 0 | 0 | 86.7% | screens: exp=unclear, got=confirmed; design_refs: exp=unclear, got=confirmed |
| req-13 | mobile_app | 12 | 1 | 0 | 0 | 93.3% | content_owner: exp=unclear, got=confirmed |
| req-14 | mobile_app | 9 | 1 | 0 | 0 | 93.3% | definition_of_done: exp=unclear, got=confirmed |
| req-15 | mobile_app | 10 | 0 | 0 | 0 | 93.3% | features: exp=confirmed, got=missing |
| req-16 | mobile_app | 9 | 1 | 0 | 0 | 93.3% | screens: exp=unclear, got=confirmed |
| req-17 | mobile_app | 11 | 2 | 1 | 0 | 86.7% | audience: exp=missing, got=confirmed; design_refs: exp=unclear, got=confirmed |
| req-18 | online_store | 13 | 0 | 0 | 0 | 100.0% | Exact match |
| req-19 | online_store | 9 | 0 | 0 | 0 | 100.0% | Exact match |
| req-20 | online_store | 14 | 0 | 0 | 0 | 100.0% | Exact match |
| req-21 | online_store | 13 | 2 | 1 | 0 | 86.7% | products: exp=missing, got=confirmed; pages: exp=unclear, got=confirmed |
| req-22 | online_store | 4 | 1 | 0 | 0 | 93.3% | definition_of_done: exp=unclear, got=confirmed |
| req-23 | online_store | 10 | 0 | 0 | 0 | 100.0% | Exact match |
| req-24 | online_store | 10 | 0 | 0 | 0 | 100.0% | Exact match |
| req-25 | online_store | 15 | 0 | 0 | 0 | 100.0% | Exact match |
| **TOTAL** | **25 requests** | **258** | **13** | **2** | **0** | **91.5%** | |
