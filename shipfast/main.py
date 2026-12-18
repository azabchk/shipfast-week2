# Command-line pipeline for ShipFast Week 2 (T10).
# Reads shipments, events and reference data, calls the partner API for
# exchange rates and customers, and writes the five output files.
"""T10: the pipeline.

    python -m shipfast.main --data data --out out --api-url http://localhost:8000 --api-key dev-key [--dsn ...]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import pathlib
import sys
from collections import Counter
from decimal import Decimal

import pandas as pd

from .api import ApiClient
from .cleaning import CLEAN_COLUMNS, clean_shipments, load_reference, read_shipments
from .events import delivery_metrics, read_events
from .load import load_shipments
from .report import REPORT_COLUMNS, carrier_report


def _is_missing(value) -> bool:
    """True for None, NaT, and NaN: the three shapes of a missing cell."""
    # True for None/NaT/NaN; missing values are written as empty CSV fields.
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _format_datetime(value) -> str:
    """Format a datetime as YYYY-MM-DD HH:MM:SS, empty when missing."""
    # Datetimes are written as YYYY-MM-DD HH:MM:SS, empty when missing.
    if _is_missing(value):
        return ""
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    # Manual formatting keeps years below 1000 zero-padded on every platform.
    return (f"{value.year:04d}-{value.month:02d}-{value.day:02d} "
            f"{value.hour:02d}:{value.minute:02d}:{value.second:02d}")


def _format_date(value) -> str:
    """Format a date as YYYY-MM-DD, empty when missing."""
    # Dates are written as YYYY-MM-DD, empty when missing.
    if _is_missing(value):
        return ""
    if isinstance(value, pd.Timestamp):
        value = value.date()
    elif isinstance(value, dt.datetime):
        value = value.date()
    return f"{value.year:04d}-{value.month:02d}-{value.day:02d}"


def _format_number(value, decimals: int) -> str:
    """Format a number with fixed decimals, empty when missing."""
    # Fixed-decimal formatting, empty when missing (0 still prints as 0.00).
    if _is_missing(value):
        return ""
    return f"{float(value):.{decimals}f}"


def _write_csv(path, header, rows) -> None:
    """Write rows to a CSV file with a header and Unix line endings."""
    # Write one UTF-8 CSV file with an exact header and no index column.
    with path.open("w", newline="", encoding="utf-8") as handle:
        # Unix line endings, matching pandas to_csv byte for byte.
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def main(argv=None) -> int:
    """Run the full pipeline from the command line; returns the exit code."""
    # Parse the documented command-line arguments.
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--api-url", required=True)
    ap.add_argument("--api-key", required=True)
    ap.add_argument("--dsn", help="optional: also load the clean shipments into PostgreSQL")
    a = ap.parse_args(argv)

    data_dir = pathlib.Path(a.data)
    out_dir = pathlib.Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1) Reference data, shipments and cleaning (T4).
    carriers, cities = load_reference(data_dir)
    raw = read_shipments(data_dir / "shipments.csv")
    clean, rejects = clean_shipments(raw, carriers, cities)

    # 2) Tracking events and delivery metrics (T5, T6).
    events, event_stats = read_events(data_dir / "events")
    metrics = delivery_metrics(clean, events)

    # 3) Carrier report with exchange rates from the API (T7, T8). Passing the
    # bound get_rate reuses its cache and Sunday/holiday fallback.
    client = ApiClient(a.api_url, a.api_key)
    report = carrier_report(clean, metrics, carriers, client.get_rate)

    # 4) Download all customers through pagination (T7).
    customers = client.get_all_customers()

    # 5) Optionally load the clean shipments into PostgreSQL (T9).
    if a.dsn:
        load_shipments(clean, a.dsn)

    # clean_shipments.csv: exact T4 columns and formats.
    clean_rows = []
    for _, row in clean.iterrows():
        clean_rows.append([
            row["shipment_id"],
            "" if _is_missing(row["customer_phone"]) else row["customer_phone"],
            row["carrier_code"],
            row["origin_city"],
            row["dest_city"],
            _format_datetime(row["created_at"]),
            _format_date(row["promised_date"]),
            _format_number(row["weight_kg"], 3),
            # Format the Decimal directly: going through float can move cents.
            f"{Decimal(str(row['cost'])):.2f}",
            row["currency"],
            row["status"],
            _format_datetime(row["updated_at"]),
        ])
    _write_csv(out_dir / "clean_shipments.csv", CLEAN_COLUMNS, clean_rows)

    # rejects.csv: row, shipment_id, reason.
    _write_csv(
        out_dir / "rejects.csv",
        ["row", "shipment_id", "reason"],
        [[int(row["row"]), row["shipment_id"], row["reason"]] for _, row in rejects.iterrows()],
    )

    # delivery_metrics.csv: transit_hours with 2 decimals, on_time true/false.
    metric_rows = []
    for _, row in metrics.iterrows():
        metric_rows.append([
            row["shipment_id"],
            _format_datetime(row["delivered_at"]),
            _format_number(row["transit_hours"], 2),
            "" if _is_missing(row["on_time"]) else ("true" if bool(row["on_time"]) else "false"),
        ])
    _write_csv(
        out_dir / "delivery_metrics.csv",
        ["shipment_id", "delivered_at", "transit_hours", "on_time"],
        metric_rows,
    )

    # carrier_report.csv: rates with 4 decimals, hours and revenue with 2.
    report_rows = []
    for _, row in report.iterrows():
        report_rows.append([
            row["carrier_code"],
            row["carrier_name"],
            int(row["shipments"]),
            int(row["delivered"]),
            _format_number(row["on_time_rate"], 4),
            _format_number(row["avg_transit_hours"], 2),
            _format_number(row["revenue_usd"], 2),
        ])
    _write_csv(out_dir / "carrier_report.csv", REPORT_COLUMNS, report_rows)

    # summary.json: raw rows read (not clean + rejected, because superseded
    # versions are dropped silently), counts, reject reasons that occur,
    # the T5 event stats and the customer count. Plain ints for JSON.
    summary = {
        "rows_read": int(len(raw)),
        "clean": int(len(clean)),
        "rejected": int(len(rejects)),
        "rejects_by_reason": dict(sorted(Counter(rejects["reason"]).items())),
        "events": {key: int(value) for key, value in event_stats.items()},
        "customers": int(len(customers)),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    # Exit with the pipeline's status code (0 on success).
    sys.exit(main())
