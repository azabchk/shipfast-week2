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
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _format_datetime(value) -> str:
    if _is_missing(value):
        return ""
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    return (f"{value.year:04d}-{value.month:02d}-{value.day:02d} "
            f"{value.hour:02d}:{value.minute:02d}:{value.second:02d}")


def _format_date(value) -> str:
    if _is_missing(value):
        return ""
    if isinstance(value, (pd.Timestamp, dt.datetime)):
        value = value.date()
    return f"{value.year:04d}-{value.month:02d}-{value.day:02d}"


def _format_number(value, decimals: int) -> str:
    if _is_missing(value):
        return ""
    return f"{float(value):.{decimals}f}"


def _write_csv(path, header, rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)


def main(argv=None) -> int:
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

    carriers, cities = load_reference(data_dir)
    raw = read_shipments(data_dir / "shipments.csv")
    clean, rejects = clean_shipments(raw, carriers, cities)

    events, event_stats = read_events(data_dir / "events")
    metrics = delivery_metrics(clean, events)

    client = ApiClient(a.api_url, a.api_key)
    report = carrier_report(clean, metrics, carriers, client.get_rate)

    customers = client.get_all_customers()

    if a.dsn:
        load_shipments(clean, a.dsn)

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
            f"{Decimal(str(row['cost'])):.2f}",
            row["currency"],
            row["status"],
            _format_datetime(row["updated_at"]),
        ])
    _write_csv(out_dir / "clean_shipments.csv", CLEAN_COLUMNS, clean_rows)

    _write_csv(
        out_dir / "rejects.csv",
        ["row", "shipment_id", "reason"],
        [[int(row["row"]), row["shipment_id"], row["reason"]] for _, row in rejects.iterrows()],
    )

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

    summary = {
        "rows_read": len(raw),
        "clean": len(clean),
        "rejected": len(rejects),
        "rejects_by_reason": dict(sorted(Counter(rejects["reason"]).items())),
        "events": {key: int(value) for key, value in event_stats.items()},
        "customers": len(customers),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
