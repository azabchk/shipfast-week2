# PostgreSQL load for ShipFast Week 2 (T9).
# The load is idempotent: re-running it never creates duplicates, and an
# existing row is updated only when the incoming updated_at is newer.
"""T9: idempotent load into PostgreSQL."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pandas as pd
import psycopg

DDL = """
CREATE SCHEMA IF NOT EXISTS shipfast;
CREATE TABLE IF NOT EXISTS shipfast.shipments (
    shipment_id    text PRIMARY KEY,
    customer_phone text,
    carrier_code   text NOT NULL,
    origin_city    text NOT NULL,
    dest_city      text NOT NULL,
    created_at     timestamp NOT NULL,
    promised_date  date,
    weight_kg      numeric(10,3) NOT NULL,
    cost           numeric(14,2) NOT NULL,
    currency       char(3) NOT NULL,
    status         text NOT NULL,
    updated_at     timestamp NOT NULL
);
"""

# Columns in table order; values are always passed as parameters.
COLUMNS = ["shipment_id", "customer_phone", "carrier_code", "origin_city", "dest_city",
           "created_at", "promised_date", "weight_kg", "cost", "currency", "status", "updated_at"]

# Upsert by shipment_id. The WHERE clause is the heart of T9: an older or
# equal incoming version must never overwrite the stored row.
UPSERT = """
INSERT INTO shipfast.shipments (
    shipment_id, customer_phone, carrier_code, origin_city, dest_city,
    created_at, promised_date, weight_kg, cost, currency, status, updated_at
) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (shipment_id) DO UPDATE SET
    customer_phone = EXCLUDED.customer_phone,
    carrier_code   = EXCLUDED.carrier_code,
    origin_city    = EXCLUDED.origin_city,
    dest_city      = EXCLUDED.dest_city,
    created_at     = EXCLUDED.created_at,
    promised_date  = EXCLUDED.promised_date,
    weight_kg      = EXCLUDED.weight_kg,
    cost           = EXCLUDED.cost,
    currency       = EXCLUDED.currency,
    status         = EXCLUDED.status,
    updated_at     = EXCLUDED.updated_at
WHERE EXCLUDED.updated_at > shipfast.shipments.updated_at
"""


def _db_value(column, value):
    """Convert a pandas/numpy cell to a plain value psycopg can store."""
    # Convert pandas/numpy values to native Python types for psycopg, and
    # None/NaT/NaN in nullable fields to SQL NULL.
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    if column == "promised_date" and isinstance(value, dt.datetime):
        return value.date()
    if column == "weight_kg":
        return float(value)
    if column == "cost" and not isinstance(value, Decimal):
        return Decimal(str(value))
    return value


def load_shipments(clean, dsn: str) -> None:
    """T9. Create the table if needed and upsert `clean` (re-running must not duplicate; older data never wins)."""
    # Build parameter rows by column name, never by position.
    rows = []
    if clean is not None and len(clean):
        for _, shipment in clean.iterrows():
            rows.append(tuple(_db_value(column, shipment.get(column)) for column in COLUMNS))

    # One transaction: DDL first (even for empty input), then the upserts.
    # Row-by-row executemany also handles duplicate ids inside one batch,
    # which a single multi-row INSERT ... ON CONFLICT cannot.
    with psycopg.connect(dsn) as connection:
        with connection.cursor() as cursor:
            cursor.execute(DDL)
            if rows:
                cursor.executemany(UPSERT, rows)
