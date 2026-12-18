# Our own tests for ShipFast Week 2, beyond the public examples.
# They pin the documented rules and the edge cases the hidden dataset can
# contain: separator traps, time zones, reject order, retries and upserts.
"""Edge-case tests written from DATASET.md and TASKS.md."""
import datetime as dt
import json
from decimal import Decimal

import pandas as pd
import pytest
import requests

from shipfast.api import ApiClient, ApiError
from shipfast.cleaning import clean_shipments
from shipfast.events import delivery_metrics, read_events
from shipfast.parsing import normalize_phone, parse_amount, parse_date, parse_datetime, parse_weight
from shipfast.report import carrier_report

# --- T1: money parsing -------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    # Both separators: the last one is the decimal separator.
    ("1,250.50", "1250.50"), ("1.250,50", "1250.50"), ("1 250,50", "1250.50"),
    # One separator with 1-2 digits after it is decimal.
    ("12,5", "12.50"), ("12.50", "12.50"), ("1250,50", "1250.50"),
    # One separator with exactly 3 digits, or repeated, is thousands.
    ("125,000", "125000.00"), ("12.500", "12500.00"), ("1.250.000", "1250000.00"),
    # Currency tokens, signs and plain integers.
    ("$12.50", "12.50"), ("98 000 so'm", "98000.00"), ("-12,50", "-12.50"),
    ("125000", "125000.00"), ("12.50 USD", "12.50"),
])
def test_amount_valid(text, expected):
    # Valid money strings become a Decimal with exactly two places.
    result = parse_amount(text)
    assert result == Decimal(expected)
    assert result.as_tuple().exponent == -2


@pytest.mark.parametrize("text", ["", " ", "-", "n/a", "N/A", "na", "null", "none", None])
def test_amount_empty(text):
    # Empty markers mean "no value", not an error.
    assert parse_amount(text) is None


@pytest.mark.parametrize("text", [
    "12,3456", "1.250.50", "12,34.56", "1250,000", "1,250.500", ".50", "12.",
    "1_000", "12 EUR", "abc", "+12", "--12", "USD", "$",
])
def test_amount_invalid(text):
    # Anything outside the documented shapes raises instead of guessing.
    with pytest.raises(ValueError):
        parse_amount(text)


def test_amount_non_string():
    # int and Decimal are accepted; float and bool are not.
    assert parse_amount(12) == Decimal("12.00")
    assert parse_amount(Decimal("1.2")) == Decimal("1.20")
    with pytest.raises(ValueError):
        parse_amount(Decimal("1.234"))
    with pytest.raises(ValueError):
        parse_amount(12.5)
    with pytest.raises(ValueError):
        parse_amount(True)


# --- T2: dates and datetimes -------------------------------------------------

def test_datetime_formats():
    # Every documented naive format is Tashkent local time.
    assert parse_datetime("2026-11-03 09:22") == dt.datetime(2026, 11, 3, 9, 22)
    assert parse_datetime("2026-11-03T09:22:05") == dt.datetime(2026, 11, 3, 9, 22, 5)
    assert parse_datetime("03.11.2026 14:22") == dt.datetime(2026, 11, 3, 14, 22)
    assert parse_datetime("11/03/2026 14:22") == dt.datetime(2026, 11, 3, 14, 22)
    assert parse_datetime("") is None
    assert parse_datetime(None) is None


def test_datetime_timezones_and_epoch():
    # Z and offsets convert to naive Tashkent time (UTC+5).
    assert parse_datetime("2026-11-03T09:22:05Z") == dt.datetime(2026, 11, 3, 14, 22, 5)
    assert parse_datetime("2026-11-03T09:22+03:00") == dt.datetime(2026, 11, 3, 11, 22)
    assert parse_datetime("2026-11-03T23:30-02:00") == dt.datetime(2026, 11, 4, 6, 30)
    # Epoch seconds are UTC: 1760000000 is 2025-10-09 08:53:20 UTC.
    assert parse_datetime("1760000000") == dt.datetime(2025, 10, 9, 13, 53, 20)


@pytest.mark.parametrize("text", [
    "2026-11-03", "31.11.2026 10:00", "2026-02-29 10:00", "13/01/2026 10:00",
    "2026-11-03 09:22:05.123", "12345678", "123456789012", "n/a",
])
def test_datetime_invalid(text):
    # Date-only, impossible and undocumented shapes raise ValueError.
    with pytest.raises(ValueError):
        parse_datetime(text)


def test_parse_date():
    # Dotted is day-first, slashed is month-first.
    assert parse_date("2026-11-05") == dt.date(2026, 11, 5)
    assert parse_date("05.11.2026") == dt.date(2026, 11, 5)
    assert parse_date("11/05/2026") == dt.date(2026, 11, 5)
    assert parse_date("") is None
    with pytest.raises(ValueError):
        parse_date("2026-11-05 00:00")


# --- T3: phone and weight ----------------------------------------------------

def test_phone():
    # The three documented Uzbek shapes normalise to +998 plus 9 digits.
    assert normalize_phone("+998 90 123 45 67") == "+998901234567"
    assert normalize_phone("90-123-45-67") == "+998901234567"
    assert normalize_phone("8 90 123-45-67") == "+998901234567"
    assert normalize_phone("n/a") is None
    assert normalize_phone("00998901234567") is None
    assert normalize_phone(None) is None


def test_weight():
    # Grams convert to kilograms; the comma is always a decimal separator.
    assert parse_weight("1,5") == 1.5
    assert parse_weight("1500g") == 1.5
    assert parse_weight("2.25 KG") == 2.25
    assert parse_weight("0.4g") == 0.0
    assert parse_weight("") is None
    with pytest.raises(ValueError):
        parse_weight("2mg")
    with pytest.raises(ValueError):
        parse_weight("1.250.000")


# --- T4: cleaning ------------------------------------------------------------

CARRIERS = [{"code": "SWF", "name": "Swift"}, {"code": "BRQ", "name": "Barq"}]
CITIES = {"Tashkent": ["toshkent", "ташкент"], "Bukhara": ["buxoro"]}


def _raw(rows):
    # Build a raw frame of strings, like read_shipments returns.
    columns = ["shipment_id", "customer_phone", "carrier_code", "origin_city", "dest_city",
               "created_at", "promised_date", "weight_kg", "cost", "currency", "status", "updated_at"]
    return pd.DataFrame(rows, columns=columns)


def _row(**overrides):
    # One valid raw row; tests override single fields to break single rules.
    row = ["SF-1", "90 123 45 67", " swf ", "toshkent", "Bukhara", "2026-11-03 09:00:00",
           "2026-11-05", "1,5", "125 000", " uzs ", "In Transit", "2026-11-03 10:00:00"]
    columns = ["shipment_id", "customer_phone", "carrier_code", "origin_city", "dest_city",
               "created_at", "promised_date", "weight_kg", "cost", "currency", "status", "updated_at"]
    for key, value in overrides.items():
        row[columns.index(key)] = value
    return row


def test_clean_valid_row():
    # A valid row is normalised field by field.
    clean, rejects = clean_shipments(_raw([_row()]), CARRIERS, CITIES)
    assert len(rejects) == 0
    row = clean.iloc[0]
    assert row["customer_phone"] == "+998901234567"
    assert row["carrier_code"] == "SWF"
    assert row["origin_city"] == "Tashkent"
    assert row["weight_kg"] == 1.5
    assert row["cost"] == Decimal("125000.00")
    assert row["currency"] == "UZS"
    assert row["status"] == "in_transit"
    assert row["promised_date"] == dt.date(2026, 11, 5)


def test_clean_latest_version_wins_and_tie_goes_to_later_row():
    # Equal updated_at: the later row in the file is the kept version.
    rows = [_row(dest_city="Bukhara"), _row(dest_city="Tashkent")]
    clean, _ = clean_shipments(_raw(rows), CARRIERS, CITIES)
    assert len(clean) == 1
    assert clean.iloc[0]["dest_city"] == "Tashkent"


def test_clean_invalid_latest_rejects_even_if_older_valid():
    # Deduplication happens before validation; no reviving older versions.
    rows = [_row(updated_at="2026-11-03 10:00:00"),
            _row(cost="0", updated_at="2026-11-04 10:00:00")]
    clean, rejects = clean_shipments(_raw(rows), CARRIERS, CITIES)
    assert len(clean) == 0
    assert rejects.iloc[0]["reason"] == "BAD_COST"
    assert rejects.iloc[0]["row"] == 2


@pytest.mark.parametrize("overrides,reason", [
    ({"shipment_id": "  "}, "MISSING_ID"),
    ({"created_at": ""}, "BAD_DATE"),
    ({"promised_date": "32.01.2026"}, "BAD_DATE"),
    ({"weight_kg": "0.4g"}, "BAD_WEIGHT"),
    ({"cost": "-5"}, "BAD_COST"),
    ({"carrier_code": "DHL"}, "UNKNOWN_CARRIER"),
    ({"dest_city": "London"}, "UNKNOWN_CITY"),
    ({"status": "returned??"}, "BAD_STATUS"),
])
def test_clean_reject_reasons(overrides, reason):
    # Each broken rule rejects with its documented reason.
    clean, rejects = clean_shipments(_raw([_row(**overrides)]), CARRIERS, CITIES)
    assert len(clean) == 0
    assert rejects.iloc[0]["reason"] == reason


def test_clean_reject_order_first_reason_wins():
    # Bad date + bad weight + unknown carrier reports only BAD_DATE.
    _, rejects = clean_shipments(
        _raw([_row(promised_date="bad", weight_kg="0", carrier_code="XXX")]), CARRIERS, CITIES)
    assert rejects.iloc[0]["reason"] == "BAD_DATE"


# --- T5/T6: events and metrics ------------------------------------------------

def test_read_events(tmp_path):
    # Bad lines, blanks and duplicates are counted exactly; first valid wins.
    (tmp_path / "a.jsonl").write_text("\n".join([
        "",
        '{"event_id": "E1", "shipment_id": "SF-1", "type": "delivered", "ts": "2026-11-03T09:00:00+03:00"}',
        "not json",
        '{"event_id": "E2", "shipment_id": "SF-1"}',
        "[1, 2]",
    ]), encoding="utf-8")
    (tmp_path / "b.jsonl").write_text(
        '{"event_id": "E1", "shipment_id": "SF-9", "type": "delivered", "ts": "2026-11-04T09:00:00Z"}\n',
        encoding="utf-8")
    (tmp_path / "ignore.txt").write_text("{}", encoding="utf-8")
    events, stats = read_events(tmp_path)
    assert stats == {"files": 2, "lines": 5, "bad_lines": 3, "duplicates": 1, "events": 1}
    # +03:00 converts to Tashkent time by adding two hours.
    assert events.iloc[0]["ts"] == pd.Timestamp("2026-11-03 11:00:00")
    assert events.iloc[0]["shipment_id"] == "SF-1"


def test_delivery_metrics_rules():
    # Pre-creation events are ignored; cancelled overrides; dates decide on_time.
    clean = pd.DataFrame([
        {"shipment_id": "SF-1", "status": "in_transit",
         "created_at": dt.datetime(2026, 11, 3, 9), "promised_date": dt.date(2026, 11, 4)},
        {"shipment_id": "SF-2", "status": "cancelled",
         "created_at": dt.datetime(2026, 11, 3, 9), "promised_date": dt.date(2026, 11, 4)},
    ])
    events = pd.DataFrame([
        {"event_id": "E1", "shipment_id": "SF-1", "type": "delivered", "ts": dt.datetime(2026, 11, 3, 8)},
        {"event_id": "E2", "shipment_id": "SF-1", "type": "delivered", "ts": dt.datetime(2026, 11, 4, 21)},
        {"event_id": "E3", "shipment_id": "SF-2", "type": "delivered", "ts": dt.datetime(2026, 11, 4, 10)},
    ])
    metrics = delivery_metrics(clean, events)
    first, second = metrics.iloc[0], metrics.iloc[1]
    assert first["delivered_at"] == dt.datetime(2026, 11, 4, 21)
    assert first["transit_hours"] == 36.0
    assert first["on_time"] is True
    assert second["delivered_at"] is None
    assert second["on_time"] is None


# --- T7: API client ------------------------------------------------------------

class FakeResponse:
    # A minimal stand-in for requests.Response.
    def __init__(self, status_code, payload=None, headers=None):
        # Store the status, JSON payload and headers the client reads.
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}

    def json(self):
        # Return the canned JSON body.
        return self._payload


def test_api_retries_and_retry_after(monkeypatch):
    # 429 with Retry-After waits that long; the next retry uses backoff * 2.
    responses = [FakeResponse(429, headers={"Retry-After": "3"}),
                 FakeResponse(503),
                 FakeResponse(200, {"ok": True})]
    monkeypatch.setattr(requests, "get", lambda *a, **k: responses.pop(0))
    sleeps = []
    client = ApiClient("http://api", "key", sleep=sleeps.append)
    assert client.get_json("/rates") == {"ok": True}
    assert sleeps == [3.0, 1.0]


def test_api_no_retry_on_401(monkeypatch):
    # A non-retryable status raises at once, with no sleep.
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse(401))
    sleeps = []
    client = ApiClient("http://api", "key", sleep=sleeps.append)
    with pytest.raises(ApiError) as error:
        client.get_json("/rates")
    assert error.value.status == 401
    assert sleeps == []


def test_api_timeout_exhaustion(monkeypatch):
    # Timeouts retry max_retries times, then raise with status None.
    def always_timeout(*args, **kwargs):
        # Simulate a request that never answers in time.
        raise requests.Timeout()
    monkeypatch.setattr(requests, "get", always_timeout)
    sleeps = []
    client = ApiClient("http://api", "key", max_retries=2, sleep=sleeps.append)
    with pytest.raises(ApiError) as error:
        client.get_json("/rates")
    assert error.value.status is None
    assert sleeps == [0.5, 1.0]


def test_api_rates_fallback_and_cache(monkeypatch):
    # Sunday 404 falls back to Saturday; a repeat ask sends no new request.
    calls = []

    def fake_get(url, headers=None, params=None, timeout=None):
        # Answer 404 for 2026-11-08 and rates for 2026-11-07.
        calls.append(params["date"])
        if params["date"] == "2026-11-08":
            return FakeResponse(404)
        return FakeResponse(200, {"rates": {"UZS": 12800.0}})

    monkeypatch.setattr(requests, "get", fake_get)
    client = ApiClient("http://api", "key", sleep=lambda s: None)
    assert client.get_rate(dt.date(2026, 11, 8), "UZS") == 12800.0
    assert client.get_rate(dt.date(2026, 11, 8), "UZS") == 12800.0
    assert calls == ["2026-11-08", "2026-11-07"]
    # USD never touches the network.
    assert client.get_rate(dt.date(2026, 11, 8), "USD") == 1.0
    assert calls == ["2026-11-08", "2026-11-07"]


def test_api_customers_pagination(monkeypatch):
    # Pagination follows next_page until it is null, preserving order.
    pages = {1: {"items": [{"id": 1}], "next_page": 2},
             2: {"items": [{"id": 2}], "next_page": None}}
    monkeypatch.setattr(requests, "get",
                        lambda url, headers=None, params=None, timeout=None: FakeResponse(200, pages[params["page"]]))
    client = ApiClient("http://api", "key", sleep=lambda s: None)
    assert client.get_all_customers() == [{"id": 1}, {"id": 2}]


# --- T8: carrier report --------------------------------------------------------

def test_carrier_report_rules():
    # Cancelled excluded everywhere; empty carriers still get a zero row.
    clean = pd.DataFrame([
        {"shipment_id": "SF-1", "carrier_code": "SWF", "status": "delivered",
         "created_at": dt.datetime(2026, 11, 3, 9), "cost": Decimal("12800.00"), "currency": "UZS"},
        {"shipment_id": "SF-2", "carrier_code": "SWF", "status": "cancelled",
         "created_at": dt.datetime(2026, 11, 3, 9), "cost": Decimal("12800.00"), "currency": "UZS"},
    ])
    metrics = pd.DataFrame([
        {"shipment_id": "SF-1", "delivered_at": dt.datetime(2026, 11, 4, 9),
         "transit_hours": 24.0, "on_time": True},
        {"shipment_id": "SF-2", "delivered_at": None, "transit_hours": None, "on_time": None},
    ])
    report = carrier_report(clean, metrics, CARRIERS, lambda day, currency: 12800.0)
    assert list(report["carrier_code"]) == ["BRQ", "SWF"]
    swift = report.iloc[1]
    assert swift["shipments"] == 1
    assert swift["delivered"] == 1
    assert swift["on_time_rate"] == 1.0
    assert swift["avg_transit_hours"] == 24.0
    assert swift["revenue_usd"] == 1.0
    empty = report.iloc[0]
    assert empty["shipments"] == 0
    assert empty["on_time_rate"] is None
    assert empty["revenue_usd"] == 0.0


# --- Fixes from the Codex code review -----------------------------------------

def test_amount_decimal_precision_edges():
    # Excess fractional digits must not round away; huge whole amounts work.
    with pytest.raises(ValueError):
        parse_amount(Decimal("1.00000000000000000000000000001"))
    assert parse_amount(Decimal("1E+60")) == Decimal("1E+60")


def test_weight_leading_decimal_point():
    # ".5 kg" is a documented decimal weight.
    assert parse_weight(".5 kg") == 0.5
    assert parse_weight(",5") == 0.5


def test_read_events_invalid_utf8_line_is_bad(tmp_path):
    # A line with invalid UTF-8 counts as bad; later lines still process.
    (tmp_path / "a.jsonl").write_bytes(
        b"\xff\xfe broken\n"
        b'{"event_id": "E1", "shipment_id": "SF-1", "type": "delivered", '
        b'"ts": "2026-11-03T09:00:00Z"}\n'
    )
    _events, stats = read_events(tmp_path)
    assert stats["bad_lines"] == 1
    assert stats["events"] == 1


# --- Empty inputs and end-to-end pipeline --------------------------------------

def test_empty_inputs_keep_columns(tmp_path):
    # Empty data must still produce exact columns, not exceptions.
    clean, rejects = clean_shipments(_raw([]), CARRIERS, CITIES)
    assert next(iter(clean.columns)) == "shipment_id" and len(clean) == 0
    assert list(rejects.columns) == ["row", "shipment_id", "reason"]
    events, stats = read_events(tmp_path)
    assert stats == {"files": 0, "lines": 0, "bad_lines": 0, "duplicates": 0, "events": 0}
    metrics = delivery_metrics(clean, events)
    assert list(metrics.columns) == ["shipment_id", "delivered_at", "transit_hours", "on_time"]
    report = carrier_report(clean, metrics, CARRIERS, lambda day, currency: 1.0)
    assert len(report) == len(CARRIERS)
    assert (report["shipments"] == 0).all()


def test_amount_format_roundtrip():
    # Every documented spelling of the same amount parses to the same Decimal.
    spellings = ["1250.50", "1250,50", "1,250.50", "1.250,50", "1 250,50",
                 "$1,250.50", "1250.50 USD"]
    assert {parse_amount(s) for s in spellings} == {Decimal("1250.50")}


def test_pipeline_end_to_end(tmp_path, monkeypatch):
    # The CLI writes all five files with exact formats on a tiny dataset.
    import shipfast.main as main_module

    data = tmp_path / "data"
    (data / "events").mkdir(parents=True)
    (data / "carriers.json").write_text(json.dumps(
        {"carriers": [{"code": "SWF", "name": "Swift", "active": True}]}), encoding="utf-8")
    (data / "cities.json").write_text(json.dumps({"Tashkent": [], "Bukhara": []}), encoding="utf-8")
    (data / "shipments.csv").write_text(
        "shipment_id,customer_phone,carrier_code,origin_city,dest_city,created_at,"
        "promised_date,weight_kg,cost,currency,status,updated_at\n"
        "SF-1,901234567,SWF,Tashkent,Bukhara,2026-11-03 09:00:00,2026-11-05,"
        "1.5,12800,UZS,delivered,2026-11-03 10:00:00\n",
        encoding="utf-8")
    (data / "events" / "a.jsonl").write_text(
        '{"event_id": "E1", "shipment_id": "SF-1", "type": "delivered", '
        '"ts": "2026-11-04T09:00:00+05:00"}\n', encoding="utf-8")

    class FakeClient:
        # Stand-in API client: fixed rate, two customers.
        def __init__(self, *args):
            pass

        def get_rate(self, day, currency):
            return 12800.0

        def get_all_customers(self):
            return [{"id": 1}, {"id": 2}]

    monkeypatch.setattr(main_module, "ApiClient", FakeClient)
    out = tmp_path / "out"
    assert main_module.main(["--data", str(data), "--out", str(out),
                             "--api-url", "http://api", "--api-key", "key"]) == 0
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert summary == {"rows_read": 1, "clean": 1, "rejected": 0, "rejects_by_reason": {},
                       "events": {"files": 1, "lines": 1, "bad_lines": 0,
                                  "duplicates": 0, "events": 1},
                       "customers": 2}
    metrics_csv = (out / "delivery_metrics.csv").read_text(encoding="utf-8")
    assert "SF-1,2026-11-04 09:00:00,24.00,true" in metrics_csv
    # Raw bytes: text mode would translate CRLF and hide a line-ending bug.
    metrics_bytes = (out / "delivery_metrics.csv").read_bytes()
    assert b"\r" not in metrics_bytes and metrics_bytes.endswith(b"\n")
    clean_csv = (out / "clean_shipments.csv").read_text(encoding="utf-8")
    assert "SF-1,+998901234567,SWF,Tashkent,Bukhara" in clean_csv
    rejects_csv = (out / "rejects.csv").read_text(encoding="utf-8")
    assert rejects_csv == "row,shipment_id,reason\n"
    report_csv = (out / "carrier_report.csv").read_text(encoding="utf-8")
    assert "SWF,Swift,1,1,1.0000,24.00,1.00" in report_csv


def test_revenue_exact_cent_rounding():
    # Exact 2.675 rounds half-even to 2.68, never 2.67 through float error.
    clean = pd.DataFrame([{"shipment_id": "SF-1", "carrier_code": "SWF",
                           "status": "delivered", "created_at": dt.datetime(2026, 11, 3, 9),
                           "cost": Decimal("2.675"), "currency": "USD"}])
    metrics = pd.DataFrame([{"shipment_id": "SF-1", "delivered_at": None,
                             "transit_hours": None, "on_time": None}])
    report = carrier_report(clean, metrics, CARRIERS, lambda day, currency: 1.0)
    assert report.set_index("carrier_code").loc["SWF", "revenue_usd"] == 2.68


def test_events_reject_nan_constant(tmp_path):
    # NaN is not valid JSON, so the line is bad.
    (tmp_path / "a.jsonl").write_text(
        '{"event_id": "E1", "shipment_id": "SF-1", "type": "delivered", '
        '"ts": "2026-11-04T09:00:00+05:00", "reading": NaN}\n', encoding="utf-8")
    events, stats = read_events(tmp_path)
    assert stats["bad_lines"] == 1 and len(events) == 0
