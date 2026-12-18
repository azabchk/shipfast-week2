# Sample data

A tiny synthetic dataset so the pipeline runs from a fresh clone without
the internship data. Five shipment rows exercise the interesting paths:

| Row | What it proves |
|---|---|
| SF-1 (two versions) | Latest version wins; aliases `Toshkent`/`Бухара`, gram weight, spaced money, and lower-case carrier/status all normalise |
| SF-2 | Cancelled shipment: never delivered, excluded from the carrier report |
| SF-3 | Unknown carrier `XXX` is rejected with `UNKNOWN_CARRIER` |
| (empty id) | Rejected with `MISSING_ID` |

`events/2026-11-04.jsonl` holds a pickup, a delivery, a duplicate
`event_id`, a delivery event for the cancelled shipment, and one broken
line. `customers.json` is the one-customer file the mock API serves with
`--customers sample_data/customers.json`.

Expected result: 5 rows read, 2 clean, 2 rejected, 1 bad event line,
1 duplicate, 1 customer. The five output files are committed under
`examples/out/`.
