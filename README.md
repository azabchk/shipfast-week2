# ShipFast Logistics — Python Data Pipeline

[![tests](https://github.com/azabchk/shipfast-week2/actions/workflows/tests.yml/badge.svg)](https://github.com/azabchk/shipfast-week2/actions/workflows/tests.yml)
![Python 3.11 | 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)
![Ruff](https://img.shields.io/badge/lint-ruff-orange)

**Contents:** [Results](#results-on-the-public-dataset) · [Architecture](#architecture) · [Modules](#modules) · [Design decisions](#design-decisions) · [Run it](#run-it) · [Sample output](#sample-output) · [Limitations](#limitations-and-next-steps) · [Tests](#tests) · [Layout](#repository-layout)

## The story

ShipFast does not own a single truck. It is a delivery aggregator in Uzbekistan and Kazakhstan, so partner carriers move the parcels — and every partner sends data in its own way. Money arrives in mixed formats. Dates disagree with each other. Tracking events come in from three time zones, with broken lines mixed in. And the exchange-rate API that is supposed to tie the money together is, frankly, unreliable.

That is the mess this pipeline walks into. Its job sounds simple: turn it into answers the operations team can trust. Which carrier delivers on time? How long does delivery really take? How much revenue did each carrier bring in, in US dollars? Getting there means being strict about what counts as a valid value, careful about which version of a shipment is the real one, and honest about every row that gets turned away.

I built this during the DATAI Services data-engineering internship. The full business rules live in [DATASET.md](DATASET.md) and the task list in [TASKS.md](TASKS.md). One rule guided the whole build: every function follows those documented rules, never the quirks of one visible dataset. If the data changes tomorrow, the pipeline should still be right.

## Results on the public dataset

Here is what a full run over the public data looks like. The part I care about most is that every row is accounted for — nothing quietly disappears along the way.

| Metric | Value |
|---|---|
| Rows read | 35,680 |
| Clean shipments | 28,068 |
| Rejected rows (with first failing reason) | 1,970 |
| Superseded older versions dropped | 5,642 |
| Event lines processed | 113,140 (263 bad, 3,340 duplicates) |
| Customers downloaded | 2,500 |

Clean + rejected + superseded = rows read, and the counts reproduce the documented checkpoint exactly. That little equation is how you know the pipeline explained every row instead of losing a few in the dark.

## Architecture

Picture an assembly line with three entrances. Shipments come in from a CSV, tracking events stream in from JSONL files, and rates and customers come from the partner API. Each stream gets cleaned on its own terms, and then they meet in the report.

```mermaid
flowchart LR
    A[shipments.csv<br/>35,680 raw rows] --> B[cleaning.py<br/>latest version wins<br/>validate in fixed order]
    C[events/*.jsonl<br/>44 files, 3 time zones] --> D[events.py<br/>bad lines counted<br/>first event_id wins]
    B --> E[delivery_metrics<br/>events decide delivery]
    D --> E
    F[Partner API<br/>rates + customers] --> G[api.py<br/>retries, Retry-After<br/>7-day rate fallback, cache]
    B --> H[report.py<br/>one row per carrier<br/>revenue in USD]
    E --> H
    G --> H
    B --> I[load.py<br/>idempotent Postgres upsert]
    H --> J[main.py CLI<br/>4 CSV files + summary.json]
    E --> J
```

## Modules

Each module has one job, and each one tries to do it the boring, reliable way.

| Module | Tasks | What it does |
|---|---|---|
| `shipfast/parsing.py` | T1–T3 | Strict money, datetime, date, weight, and phone parsing. Empty input returns `None`; anything outside the documented shapes raises `ValueError` — the parsers never guess. Money is `Decimal` with exactly two places; every datetime is naive Tashkent time (UTC+5). |
| `shipfast/cleaning.py` | T4 | Rejects missing ids, keeps the latest version of each shipment (the later file row wins a tie), then validates in the documented order and reports only the first reject reason. |
| `shipfast/events.py` | T5–T6 | Reads `*.jsonl` files in file-name order, counts bad lines and duplicates (the first valid `event_id` wins), and computes delivery from events: the earliest `delivered` event not before creation; canceled shipments are never delivered. |
| `shipfast/api.py` | T7 | A `requests` client with retries on 429/500/502/503/504, timeouts, and connection errors. `Retry-After` replaces the exponential wait, and all waiting goes through the injected `sleep` so tests never really sleep. Rates fall back up to 7 days on 404 and are cached; customers follow `next_page`. |
| `shipfast/report.py` | T8 | One row per carrier, including empty and inactive ones. Canceled shipments are excluded everywhere; revenue is summed as exact fractions and rounded last, so cents never drift. |
| `shipfast/load.py` | T9 | Idempotent PostgreSQL upsert: a stored row is updated only when the incoming `updated_at` is strictly newer, so re-running the load changes nothing and creates no duplicates. |
| `shipfast/main.py` | T10 | The command-line pipeline writing `clean_shipments.csv`, `rejects.csv`, `delivery_metrics.csv`, `carrier_report.csv`, and `summary.json` in the exact documented formats. |

## Design decisions

A few choices shaped the whole pipeline. Each one came from a real way the data tried to mislead us, so they are worth spelling out.

- **Never guess.** A value outside the documented shapes is `None`, a `ValueError`, or a rejected row — exactly as the rules say. Silent guessing is how pipelines corrupt money.
- **Money is exact.** Amounts parse to `Decimal`; carrier revenue sums exact fractions of `cost / rate` and rounds half-even to cents only at the end.
- **One time zone out.** Every returned datetime is naive Tashkent time, whatever zone or format it arrived in (ISO, dotted, US, epoch, offsets).
- **Latest version, then validate.** Deduplication happens before validation, so an invalid latest version rejects the shipment instead of reviving an older valid one.
- **Events decide delivery.** Status alone never marks a shipment delivered; only a `delivered` event at or after creation does. Canceled shipments are never delivered, whatever the events say.
- **Retries are testable.** The API client waits only through the injected `sleep`, honors `Retry-After`, and raises `ApiError` with the last status after `max_retries` retries.
- **Re-runs are safe.** The Postgres load is an upsert guarded by `updated_at`, so re-running it changes nothing in the database. The CSV outputs are overwritten with the same content.

## Run it

Tested on Python 3.11 and 3.12 (CI runs both).

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -q
```

Want to see it work right away? Try the small synthetic sample in `sample_data/` — no internship dataset needed. Start the partner API in a second terminal:

```bash
python mock_api/server.py --customers sample_data/customers.json --no-failures
```

Then run the whole pipeline on the sample:

```bash
python -m shipfast.main --data sample_data --out out \
    --api-url http://localhost:8000 --api-key dev-key
```

Expected `out/summary.json`: 5 rows read, 2 clean, 2 rejected (`MISSING_ID`, `UNKNOWN_CARRIER`), 1 bad event line, 1 duplicate, 1 customer. The `SWF` row in `out/carrier_report.csv` shows 1 shipment, delivered on time, 24.00 average transit hours.

With the full internship dataset, put it in `data/` (shipments.csv, carriers.json, cities.json, events/) and run the same command with `--data data`.

For the PostgreSQL load, start the database and pass a DSN. The API key and database password below are local demo credentials only:

```bash
docker compose up -d
python -m shipfast.main --data data --out out \
    --api-url http://localhost:8000 --api-key dev-key \
    --dsn postgresql://shipfast:shipfast@localhost:5433/shipfast
```

## Sample output

This is `summary.json` from the public dataset — the receipt that proves the run accounted for everything:

```json
{
  "rows_read": 35680,
  "clean": 28068,
  "rejected": 1970,
  "rejects_by_reason": {
    "BAD_COST": 257,
    "BAD_DATE": 427,
    "BAD_STATUS": 204,
    "BAD_WEIGHT": 411,
    "MISSING_ID": 225,
    "UNKNOWN_CARRIER": 190,
    "UNKNOWN_CITY": 256
  },
  "events": {
    "files": 44,
    "lines": 113140,
    "bad_lines": 263,
    "duplicates": 3340,
    "events": 109537
  },
  "customers": 2500
}
```

## Limitations and next steps

No pipeline is ever really finished. This one is honest about where it stops:

- The pipeline is a batch job: it reads files and one API, with no streaming or scheduling layer yet. Airflow orchestration is the next internship week.
- Exchange rates come from the partner API only; if it is down beyond the retry budget, the run fails loudly instead of inventing a rate.
- Data-quality checks are the documented reject reasons. A production version would add freshness and volume checks per carrier.

## Tests

`tests/test_shipfast.py` holds 82 tests, and CI runs them on Python 3.11 and 3.12 on every push, plus a smoke job that runs the documented CLI on `sample_data/` against the mock API and a real PostgreSQL, twice, and checks the five output files. The unit pipeline test uses a fake API client; the smoke job is the real integration evidence. Unit coverage is 85% overall (the PostgreSQL load is covered by the integration test). Coverage includes the separator traps in money parsing, time-zone conversion, reject-reason order, bad and duplicate event lines, retry and `Retry-After` behavior with a fake transport, rate fallback and caching, pagination, carrier-report rounding, empty inputs, and an end-to-end pipeline run on a tiny synthetic dataset.

## Repository layout

```
shipfast/          the pipeline code (parsing, cleaning, events, api,
                   report, load, main)
tests/             public examples plus the full test suite
mock_api/          local stand-in for the partner API
DATASET.md         the data and the business rules
TASKS.md           the 10 tasks and their points
docker-compose.yml local PostgreSQL for the load step
```

The raw dataset (`data/`) and pipeline output (`out/`) are not committed. `examples/out/` holds the five output files from the sample run, so the result is visible without running anything.

That is the whole story: messy partner data comes in one end, and answers the operations team can defend come out the other.
