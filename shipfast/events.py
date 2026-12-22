from __future__ import annotations

import datetime as dt
import json
import pathlib

import pandas as pd

from .parsing import parse_datetime

EVENT_COLUMNS = ["event_id", "shipment_id", "type", "ts"]

VALID_EVENT_TYPES = {"picked_up", "in_transit", "out_for_delivery", "failed_attempt", "delivered"}
METRIC_COLUMNS = ["shipment_id", "delivered_at", "transit_hours", "on_time"]


def read_events(folder) -> tuple[pd.DataFrame, dict]:
    files = sorted(
        (p for p in pathlib.Path(folder).glob("*.jsonl") if p.is_file()),
        key=lambda p: p.name,
    )

    records = []
    seen_ids = set()
    lines = bad_lines = duplicates = 0

    for path in files:
        with path.open("rb") as handle:
            for raw_line in handle:
                try:
                    line = raw_line.decode("utf-8")
                except UnicodeDecodeError:
                    lines += 1
                    bad_lines += 1
                    continue
                if not line.strip():
                    continue
                lines += 1

                try:
                    obj = json.loads(
                        line,
                        parse_constant=lambda name: (_ for _ in ()).throw(ValueError(name)),
                    )
                except (json.JSONDecodeError, ValueError):
                    bad_lines += 1
                    continue
                if not isinstance(obj, dict):
                    bad_lines += 1
                    continue
                fields = [obj.get(name) for name in ("event_id", "shipment_id", "type", "ts")]
                if any(not isinstance(v, str) or not v.strip() for v in fields):
                    bad_lines += 1
                    continue
                if obj["type"] not in VALID_EVENT_TYPES:
                    bad_lines += 1
                    continue
                if not (obj["ts"].strip().endswith("Z")
                        or obj["ts"].strip()[-6:-5] in "+-"):
                    bad_lines += 1
                    continue
                try:
                    ts = parse_datetime(obj["ts"])
                except ValueError:
                    ts = None
                if ts is None:
                    bad_lines += 1
                    continue

                if obj["event_id"] in seen_ids:
                    duplicates += 1
                    continue
                seen_ids.add(obj["event_id"])
                records.append({
                    "event_id": obj["event_id"],
                    "shipment_id": obj["shipment_id"],
                    "type": obj["type"],
                    "ts": ts,
                })

    records.sort(key=lambda r: (r["ts"], r["event_id"]))
    events = pd.DataFrame(records, columns=EVENT_COLUMNS)
    try:
        events["ts"] = pd.to_datetime(events["ts"])
    except (pd.errors.OutOfBoundsDatetime, ValueError, OverflowError):
        events["ts"] = events["ts"].astype(object)
    for column in ["event_id", "shipment_id", "type"]:
        events[column] = events[column].astype(object)

    stats = {
        "files": len(files),
        "lines": int(lines),
        "bad_lines": int(bad_lines),
        "duplicates": int(duplicates),
        "events": len(events),
    }
    return events.reset_index(drop=True), stats


def _as_datetime(value):
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        value = value.to_pydatetime()
    if isinstance(value, dt.datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    return None


def _as_date(value):
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    return None


def delivery_metrics(clean: pd.DataFrame, events: pd.DataFrame) -> pd.DataFrame:
    delivered_by_shipment = {}
    if events is not None and len(events):
        for shipment_id, event_type, raw_ts in zip(
            events["shipment_id"], events["type"], events["ts"], strict=True
        ):
            if event_type != "delivered":
                continue
            ts = _as_datetime(raw_ts)
            if ts is None:
                continue
            delivered_by_shipment.setdefault(shipment_id, []).append(ts)

    records = []
    ordered = clean.sort_values("shipment_id", kind="mergesort") if len(clean) else clean
    for shipment in ordered.to_dict("records"):
        shipment_id = shipment.get("shipment_id")
        created_at = _as_datetime(shipment.get("created_at"))
        promised_date = _as_date(shipment.get("promised_date"))

        delivered_at = None
        if shipment.get("status") != "cancelled" and created_at is not None:
            candidates = [ts for ts in delivered_by_shipment.get(shipment_id, []) if ts >= created_at]
            if candidates:
                delivered_at = min(candidates)

        transit_hours = None
        if delivered_at is not None and created_at is not None:
            transit_hours = round((delivered_at - created_at).total_seconds() / 3600, 2)

        on_time = None
        if delivered_at is not None and promised_date is not None:
            on_time = delivered_at.date() <= promised_date

        records.append({
            "shipment_id": shipment_id,
            "delivered_at": delivered_at,
            "transit_hours": transit_hours,
            "on_time": on_time,
        })

    # dtype=object keeps None as None; pandas would make it NaN
    metrics = pd.DataFrame(records, columns=METRIC_COLUMNS, dtype=object)
    return metrics.reset_index(drop=True)
