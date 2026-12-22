from __future__ import annotations

import contextlib
import json
import pathlib

import pandas as pd

from .parsing import normalize_phone, parse_amount, parse_date, parse_datetime, parse_weight

CLEAN_COLUMNS = ["shipment_id", "customer_phone", "carrier_code", "origin_city", "dest_city", "created_at",
                 "promised_date", "weight_kg", "cost", "currency", "status", "updated_at"]

REJECT_COLUMNS = ["row", "shipment_id", "reason"]

VALID_STATUSES = {"created", "in_transit", "delivered", "cancelled", "lost"}


def load_reference(data_dir) -> tuple[list[dict], dict]:
    d = pathlib.Path(data_dir)
    carriers = json.loads((d / "carriers.json").read_text(encoding="utf-8"))["carriers"]
    cities = json.loads((d / "cities.json").read_text(encoding="utf-8"))
    return carriers, cities


def read_shipments(path) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")


def _text(value) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return value if isinstance(value, str) else str(value)


def _city_lookup(cities: dict) -> dict:
    lookup = {}
    for canonical, aliases in cities.items():
        for alias in aliases or []:
            lookup[str(alias).strip().casefold()] = canonical
    for canonical in cities:
        lookup[str(canonical).strip().casefold()] = canonical
    return lookup


def _normalize_status(value: str) -> str:
    status = value.strip().lower().replace("-", "_").replace(" ", "_")
    return "cancelled" if status == "canceled" else status


def clean_shipments(raw: pd.DataFrame, carriers: list[dict], cities: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    carrier_codes = {str(c["code"]).strip().upper() for c in carriers}
    city_lookup = _city_lookup(cities)

    rejects = []
    latest = {}

    for row_number, raw_record in enumerate(raw.to_dict("records"), start=1):
        record = {column: _text(raw_record.get(column, "")) for column in raw.columns}
        shipment_id = record.get("shipment_id", "").strip()

        if not shipment_id:
            rejects.append({"row": row_number, "shipment_id": "", "reason": "MISSING_ID"})
            continue

        updated_at = parse_datetime(record.get("updated_at", ""))
        current = latest.get(shipment_id)
        if current is None or updated_at >= current[0]:
            latest[shipment_id] = (updated_at, row_number, record)

    clean_records = []
    for shipment_id, (updated_at, row_number, record) in latest.items():
        def reject(reason, row_number=row_number, shipment_id=shipment_id):
            rejects.append({"row": row_number, "shipment_id": shipment_id, "reason": reason})

        try:
            created_at = parse_datetime(record.get("created_at", ""))
            promised_date = parse_date(record.get("promised_date", ""))
        except ValueError:
            reject("BAD_DATE")
            continue
        if created_at is None:
            reject("BAD_DATE")
            continue

        try:
            weight_kg = parse_weight(record.get("weight_kg", ""))
        except ValueError:
            weight_kg = None
        if weight_kg is None or weight_kg <= 0:
            reject("BAD_WEIGHT")
            continue

        try:
            cost = parse_amount(record.get("cost", ""))
        except ValueError:
            cost = None
        if cost is None or cost <= 0:
            reject("BAD_COST")
            continue

        carrier_code = record.get("carrier_code", "").strip().upper()
        if carrier_code not in carrier_codes:
            reject("UNKNOWN_CARRIER")
            continue

        origin_city = city_lookup.get(record.get("origin_city", "").strip().casefold())
        dest_city = city_lookup.get(record.get("dest_city", "").strip().casefold())
        if origin_city is None or dest_city is None:
            reject("UNKNOWN_CITY")
            continue

        status = _normalize_status(record.get("status", ""))
        if status not in VALID_STATUSES:
            reject("BAD_STATUS")
            continue

        clean_records.append({
            "shipment_id": shipment_id,
            "customer_phone": normalize_phone(record.get("customer_phone", "")),
            "carrier_code": carrier_code,
            "origin_city": origin_city,
            "dest_city": dest_city,
            "created_at": created_at,
            "promised_date": promised_date,
            "weight_kg": float(weight_kg),
            "cost": cost,
            "currency": record.get("currency", "").strip().upper(),
            "status": status,
            "updated_at": updated_at,
        })

    clean_records.sort(key=lambda r: r["shipment_id"])
    rejects.sort(key=lambda r: r["row"])

    clean = pd.DataFrame(clean_records, columns=CLEAN_COLUMNS, dtype=object)
    for column in ["created_at", "updated_at"]:
        with contextlib.suppress(pd.errors.OutOfBoundsDatetime, ValueError, OverflowError):
            clean[column] = pd.to_datetime(clean[column])
    clean["weight_kg"] = clean["weight_kg"].astype(float)
    for column in ["shipment_id", "customer_phone", "carrier_code", "origin_city",
                   "dest_city", "promised_date", "cost", "currency", "status"]:
        clean[column] = clean[column].astype(object)

    rejects_df = pd.DataFrame(rejects, columns=REJECT_COLUMNS)
    rejects_df["row"] = rejects_df["row"].astype(int)
    rejects_df["shipment_id"] = rejects_df["shipment_id"].astype(object)
    rejects_df["reason"] = rejects_df["reason"].astype(object)

    return clean.reset_index(drop=True), rejects_df.reset_index(drop=True)
