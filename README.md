# ShipFast

This is my Week 2 project from the DATAI Services data engineering
internship. ShipFast is a delivery aggregator in Uzbekistan and
Kazakhstan. It does not own any trucks. Partner carriers move the
parcels, and each carrier sends its data in its own way.

That is where the trouble starts.

The same amount of money shows up as `1 250,50`, `1250.50`, and a few
other shapes. Dates come in four formats, plus epoch seconds. Tracking
events arrive in three time zones, some lines are just broken JSON, and
the exchange-rate API sometimes answers 429 or 500 and expects you to
wait. On top of that, a shipment can appear in the file several times,
because every update adds a new row instead of replacing the old one.

So the job of this pipeline is simple to say and annoying to do right:
take the mess, keep the newest version of each shipment, throw out the
rows that break the rules (and say why), work out from the tracking
events which parcels were actually delivered and whether they were on
time, convert what each carrier earned into dollars, and load the clean
shipments into Postgres. Running it twice should not change anything
the second time.

The rules I had to follow are in [DATASET.md](DATASET.md) and
[TASKS.md](TASKS.md). I wrote the code against those rules, not against
the one dataset I could see, because the grading dataset is different.

## How it went

Parsing took longer than I expected. Money was the worst part. A comma
can be a decimal point or a thousands separator, and guessing wrong
changes the amount by a factor of a thousand. In the end the parsers
only accept the shapes the rules describe. Empty input gives `None`.
Anything else that does not fit raises `ValueError`. No guessing. Money
is stored as `Decimal`, never as a float.

Dates had a similar trap. Every datetime the pipeline returns is naive
Tashkent time (UTC+5). Whatever zone a value arrives in, it gets
converted before anyone compares it with anything else. Comparing a
delivery event in one zone with a creation time in another is an easy
way to get transit hours that are off by a few hours and look fine.

Cleaning had one decision that mattered. A shipment's newest version
wins first, and only then do I validate it. If the newest version is
broken, the shipment is rejected. I do not fall back to an older, valid
version, because operations would then be looking at stale data. When
two versions have the same `updated_at`, the row that comes later in
the file wins. Each rejected row gets one reason, the first check it
fails, in the order the rules give.

Delivery comes from events, not from the status column. A shipment is
delivered when there is a `delivered` event at or after its creation
time, and the earliest one counts. A cancelled shipment is never
delivered, even if an event says otherwise. Bad event lines are
counted and skipped, and if the same `event_id` shows up twice, the
first valid one wins.

The API client retries on 429 and the usual 5xx codes, on timeouts, and
on connection errors. If the server sends `Retry-After`, that wait
replaces the normal backoff. All the waiting goes through a `sleep`
function I can swap out, so the tests check the retry timing without
actually sleeping. Exchange rates fall back up to seven days when a day
has no rates yet, and the answers are cached.

For the carrier report, cancelled shipments do not count anywhere.
Revenue is summed as exact fractions of `cost / rate` and rounded to
cents once, at the end. Rounding every shipment first can move the
final cent, and I did not want to explain that to anyone.

The Postgres load is an upsert. A stored row only changes when the new
version is strictly newer, so re-running the pipeline, or replaying an
old export, does not duplicate or overwrite anything.

## The numbers

On the public dataset the run reads 35,680 rows. 28,068 shipments come
out clean, 1,970 are rejected with a reason, and 5,642 older versions
are dropped. Clean plus rejected plus superseded adds back up to the
rows read, which is the first thing I check after a run. The event
files hold 113,140 lines, with 263 bad lines and 3,340 duplicates, and
2,500 customers come down from the API.

## Running it

You need Python 3.11 or 3.12.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pytest -q
```

There is a tiny sample dataset in `sample_data/`, so you can run the
whole thing without the internship data. Start the mock partner API in
one terminal:

```bash
python mock_api/server.py --customers sample_data/customers.json --no-failures
```

Then run the pipeline in another:

```bash
python -m shipfast.main --data sample_data --out out \
    --api-url http://localhost:8000 --api-key dev-key
```

You should get 5 rows read, 2 clean, 2 rejected (`MISSING_ID` and
`UNKNOWN_CARRIER`), 1 bad event line, 1 duplicate, and 1 customer in
`out/summary.json`. The `SWF` row in `out/carrier_report.csv` shows one
shipment, delivered on time, with 24.00 average transit hours.

With the full dataset, put it in `data/` (shipments.csv, carriers.json,
cities.json, and the events folder) and run the same command with
`--data data`. The outputs are `clean_shipments.csv`, `rejects.csv`,
`delivery_metrics.csv`, `carrier_report.csv`, and `summary.json`.

To also load into Postgres, start the database and pass a DSN. The API
key and the database password here are local demo values only:

```bash
docker compose up -d
python -m shipfast.main --data data --out out \
    --api-url http://localhost:8000 --api-key dev-key \
    --dsn postgresql://shipfast:shipfast@localhost:5433/shipfast
```

## Tests

There are 82 tests in `tests/test_shipfast.py`, plus the small examples
in `tests/test_examples.py`. They cover the money separator traps, time
zone conversion, the reject-reason order, bad and duplicate event
lines, retries and `Retry-After` with a fake transport, the rate
fallback and cache, pagination, report rounding, empty inputs, and one
full run over a tiny dataset with a fake API client. CI runs the tests
on Python 3.11 and 3.12, and also runs the real CLI against the mock
API and a real Postgres, twice, to check the outputs and that the load
stays idempotent. Coverage is about 85%; the Postgres load is covered
by the integration test instead.

## What I would do next

This is a batch job. It reads files, calls one API, and writes files.
There is no scheduler yet; that is the Airflow week, and this pipeline
is the thing that will get scheduled. The data-quality checks are the
reject reasons from the rules. On a real team I would add freshness and
row-count checks per carrier, because a carrier quietly sending half
its usual volume is exactly the kind of problem nobody notices until
the report looks wrong.

## Layout

```
shipfast/          parsing, cleaning, events, api, report, load, main
tests/             the test suite
mock_api/          a local stand-in for the partner API
sample_data/       five rows that exercise the interesting paths
DATASET.md         the data and the business rules
TASKS.md           the ten tasks
docker-compose.yml local Postgres for the load step
```

The raw dataset (`data/`) and the output (`out/`) are not committed.
