# Design decisions

Why the pipeline is built the way it is. Each decision protects a business
rule that is easy to break with a plausible-looking simplification.

## Shipment version selection

A shipment can appear several times in the export; each appearance is a
version. The pipeline selects the latest version first (greatest
`updated_at`, later file row on a tie) and validates only that version.
Validating first and then deduplicating would let an older valid version
resurrect a shipment whose newest state is invalid — the operations team
would act on stale data. The tie-break uses `>=` when scanning, so the
later row wins, exactly as the rules state.

## Event validation before deduplication

Tracking events are validated before their `event_id` is recorded as seen.
A malformed line therefore cannot suppress a later valid occurrence of the
same event. The first *valid* occurrence wins, completely.

## Exact money

Amounts parse to `Decimal` with exactly two places; binary floating point
never touches money. Carrier revenue goes one step further and sums exact
fractions of `cost / rate`, rounding half-even to cents only at the end.
Decimal division alone can round each shipment's contribution before the
sum and shift the final cent.

## One time zone out

Events arrive in three time zones, shipments in four datetime spellings
plus epoch seconds. Every datetime the pipeline returns is naive Tashkent
time (UTC+5, no daylight saving), so comparisons never mix zones silently.

## Testable retries

The API client waits only through an injected `sleep` function. Retry
timing, `Retry-After` handling, and the retry budget are therefore unit
tests that run in milliseconds, not integration tests that really sleep.
Rate lookups fall back at most 7 days on 404, and the cache stores the
publication date alongside the rates so a cached fallback can never
silently exceed that window.

## Idempotent load

The PostgreSQL load is an upsert guarded by `updated_at`: a stored row is
updated only when the incoming version is strictly newer (`>`). Equal or
older versions change nothing, so re-running the pipeline, or replaying an
older export, cannot duplicate or overwrite newer data. Shipments use
`>=` for version selection inside one file (later row wins a tie) but `>`
against the database (a tie there means "already loaded").

## Missing values stay missing

pandas converts `None` in datetime and numeric columns to `NaT`/`NaN`.
The metrics and report frames are built with object dtype where a literal
`None` is part of the contract, so "unknown" never becomes a fake number
or date downstream.
