# Requirements and evidence

Tests are in `tests/`; the ID is part of each test name.

| ID | Behaviour | Evidence |
|---|---|---|
| A01 | Invalid briefs refused before queuing | `test_A01_*` |
| A02 | Idempotent submits | `test_A02_*` |
| A03 | Brief text cannot change the workflow | `test_A03_*` |
| A04 | Bad replies and unsupported claims stopped | `test_A04_*` |
| A05 | Metrics calculated in code | `test_A05_*` |
| A06 | Separate reviewer, exact version and hash | `test_A06_*` |
| A07 | Rejection with reason, history kept | `test_A07_*` |
| A08 | Approval and outbox saved together; safe restart | `test_A08_*` |
| A09 | Three attempts, waits, operator retry | `test_A09_*`, with mock failures |
| A10 | Run log, provider label, no network, clean log | `test_A10_*`, Runs page |
| C01 | Repeatable demo | `test_C01_*`; clean install **not verified** |
| C02 | Localhost, sign-in, roles, CSRF | `test_C02_*`; public version: `tests/test_hosted.py` |
| C03 | Input limits | `test_A01_*`; requests over 64 KB are refused. No CSV import |
| C04 | UTC times, exact money, formula-safe text | `test_C04_*`, `test_A05_*` |
| C05 | 360 and 1366 px; brief and approval by keyboard | `docs/screenshots/`, scripted browser run. No screen-reader test |
| C06 | Approval survives a storage failure | `test_C06_*` |
| C07 | p95 under 2 s | At most 14 ms over 30 warm in-process loads of four pages (`tests/bench.py`; Ryzen 7 260, 23 GB, Windows 11). Target hardware **not tested** |
| C08 | Synthetic data | [DATA_PROVENANCE.md](DATA_PROVENANCE.md) |

## Differs from the specification

- SQLite replaces PostgreSQL.
- n8n is not installed, so the workflow runs inside the app and there is no workflow export.
- There is no Google Sheets sync and no real provider. Both need separate approval.

## Open

- n8n workflow and its import test.
- A real model adapter, with a cost and privacy decision, before calling this AI-assisted.
- Install from `requirements.lock` in a clean environment.
- Repeat the timing on a 4-core, 8 GB computer.
- Demo recording and the owner's manual walkthrough.
