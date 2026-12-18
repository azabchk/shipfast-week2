# Shipment cleaning for ShipFast Week 2 (T4).
# Steps, in order: reject missing ids, keep the latest version of each
# shipment, then validate the kept row with the first reject reason that applies.
"""T4: shipment cleaning."""
from __future__ import annotations

import contextlib
import json
import pathlib

import pandas as pd

from .parsing import normalize_phone, parse_amount, parse_date, parse_datetime, parse_weight

CLEAN_COLUMNS = ["shipment_id", "customer_phone", "carrier_code", "origin_city", "dest_city", "created_at",
                 "promised_date", "weight_kg", "cost", "currency", "status", "updated_at"]

REJECT_COLUMNS = ["row", "shipment_id", "reason"]

# The only valid statuses after normalisation (DATASET.md section 1).
VALID_STATUSES = {"created", "in_transit", "delivered", "cancelled", "lost"}


def load_reference(data_dir) -> tuple[list[dict], dict]:
    """Given: returns (carriers, cities) from carriers.json and cities.json."""
    # Read the two reference files exactly as provided by the task.
    d = pathlib.Path(data_dir)
    carriers = json.loads((d / "carriers.json").read_text(encoding="utf-8"))["carriers"]
    cities = json.loads((d / "cities.json").read_text(encoding="utf-8"))
    return carriers, cities


def read_shipments(path) -> pd.DataFrame:
    """Given: every column as a string, empty cells as "" (not NaN)."""
    # Keep every value as text so the parsers see the original spellings.
    return pd.read_csv(path, dtype=str, keep_default_na=False, encoding="utf-8")


def _text(value) -> str:
    """Normalise a raw cell to text; missing values become an empty string."""
    # Raw values are strings; treat None/NaN/NA defensively as empty text.
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return value if isinstance(value, str) else str(value)


def _city_lookup(cities: dict) -> dict:
    """Build the case-insensitive alias-to-canonical city lookup."""
    # Map every trimmed, case-folded alias and canonical name to the canonical
    # name. Canonical names are added last so they win over another city's alias.
    lookup = {}
    for canonical, aliases in cities.items():
        for alias in aliases or []:
            lookup[str(alias).strip().casefold()] = canonical
    for canonical in cities:
        lookup[str(canonical).strip().casefold()] = canonical
    return lookup


def _normalize_status(value: str) -> str:
    """Normalise a raw status spelling to its canonical form."""
    # Trim, lower-case, replace "-" and spaces with "_", spell canceled with two l's.
    status = value.strip().lower().replace("-", "_").replace(" ", "_")
    return "cancelled" if status == "canceled" else status


def clean_shipments(raw: pd.DataFrame, carriers: list[dict], cities: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Clean raw shipments into (clean, rejects).

    The winning version of each shipment (greatest updated_at, later file
    row on a tie) is selected before validation, so an invalid latest
    version rejects the shipment. Reject row numbers are one-based data
    rows, and only the first failing reason is reported.
    """
    # Reference lookups: carrier codes match after trim + upper-case (inactive
    # carriers are still valid); cities match after trim + casefold.
    carrier_codes = {str(c["code"]).strip().upper() for c in carriers}
    city_lookup = _city_lookup(cities)

    rejects = []
    latest = {}  # shipment_id -> (updated_at, row number, raw row as dict)

    # Walk rows positionally: row number n is the n-th data row, counting from 1,
    # whatever the DataFrame index says.
    for row_number, raw_record in enumerate(raw.to_dict("records"), start=1):
        record = {column: _text(raw_record.get(column, "")) for column in raw.columns}
        shipment_id = record.get("shipment_id", "").strip()

        # Step 1: a row with an empty shipment_id is rejected at once.
        if not shipment_id:
            rejects.append({"row": row_number, "shipment_id": "", "reason": "MISSING_ID"})
            continue

        # Step 2: keep only the latest version. updated_at is always valid;
        # on a tie the later row in the file wins, so ">=" replaces.
        updated_at = parse_datetime(record.get("updated_at", ""))
        current = latest.get(shipment_id)
        if current is None or updated_at >= current[0]:
            latest[shipment_id] = (updated_at, row_number, record)

    clean_records = []
    for shipment_id, (updated_at, row_number, record) in latest.items():
        # Step 3: validate the kept row in the exact documented order and
        # reject with the first reason that applies.
        def reject(reason, row_number=row_number, shipment_id=shipment_id):
            """Record one rejected row with its first failing reason."""
            # Record one reject for this kept row.
            rejects.append({"row": row_number, "shipment_id": shipment_id, "reason": reason})

        # 1) Dates: created_at must parse; promised_date may be empty.
        try:
            created_at = parse_datetime(record.get("created_at", ""))
            promised_date = parse_date(record.get("promised_date", ""))
        except ValueError:
            reject("BAD_DATE")
            continue
        if created_at is None:
            reject("BAD_DATE")
            continue

        # 2) Weight: must parse and be greater than zero (after rounding).
        try:
            weight_kg = parse_weight(record.get("weight_kg", ""))
        except ValueError:
            weight_kg = None
        if weight_kg is None or weight_kg <= 0:
            reject("BAD_WEIGHT")
            continue

        # 3) Cost: must parse and be greater than zero.
        try:
            cost = parse_amount(record.get("cost", ""))
        except ValueError:
            cost = None
        if cost is None or cost <= 0:
            reject("BAD_COST")
            continue

        # 4) Carrier: the trimmed, upper-cased code must be known.
        carrier_code = record.get("carrier_code", "").strip().upper()
        if carrier_code not in carrier_codes:
            reject("UNKNOWN_CARRIER")
            continue

        # 5) Cities: both ends must resolve to a canonical city name.
        origin_city = city_lookup.get(record.get("origin_city", "").strip().casefold())
        dest_city = city_lookup.get(record.get("dest_city", "").strip().casefold())
        if origin_city is None or dest_city is None:
            reject("UNKNOWN_CITY")
            continue

        # 6) Status: must be valid after normalisation.
        status = _normalize_status(record.get("status", ""))
        if status not in VALID_STATUSES:
            reject("BAD_STATUS")
            continue

        # A valid row: phone and currency never reject; an invalid phone is None.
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

    # Clean rows are sorted by shipment_id; rejects by original row number.
    clean_records.sort(key=lambda r: r["shipment_id"])
    rejects.sort(key=lambda r: r["row"])

    # Build DataFrames with exact columns and stable dtypes, even when empty.
    clean = pd.DataFrame(clean_records, columns=CLEAN_COLUMNS, dtype=object)
    for column in ["created_at", "updated_at"]:
        # Normal dates become datetime64; a year outside the nanosecond range
        # stays as plain datetimes instead of aborting the whole task.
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
