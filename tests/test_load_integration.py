import datetime as dt
import os
from decimal import Decimal

import pandas as pd
import pytest

from shipfast.load import load_shipments

DSN = os.environ.get("SHIPFAST_TEST_DSN")
pytestmark = pytest.mark.skipif(not DSN, reason="SHIPFAST_TEST_DSN not set")


def _clean(status="delivered", updated_at=dt.datetime(2026, 11, 3, 10)):
    return pd.DataFrame([{
        "shipment_id": "SF-IT-1", "customer_phone": "+998901234567",
        "carrier_code": "SWF", "origin_city": "Tashkent", "dest_city": "Bukhara",
        "created_at": dt.datetime(2026, 11, 3, 9), "promised_date": dt.date(2026, 11, 5),
        "weight_kg": 1.5, "cost": Decimal("12800.00"), "currency": "UZS",
        "status": status, "updated_at": updated_at,
    }])


def _stored():
    import psycopg
    with psycopg.connect(DSN) as conn:
        return conn.execute(
            "SELECT status, updated_at FROM shipfast.shipments WHERE shipment_id = 'SF-IT-1'"
        ).fetchall()


def test_load_idempotent_and_version_guarded():
    # Only a strictly newer version updates the stored row.
    load_shipments(_clean(), DSN)
    assert _stored() == [("delivered", dt.datetime(2026, 11, 3, 10))]
    load_shipments(_clean(), DSN)
    load_shipments(_clean(status="lost", updated_at=dt.datetime(2026, 11, 2, 10)), DSN)
    load_shipments(_clean(status="lost"), DSN)
    assert _stored() == [("delivered", dt.datetime(2026, 11, 3, 10))]
    load_shipments(_clean(status="in_transit", updated_at=dt.datetime(2026, 11, 4, 10)), DSN)
    assert _stored() == [("in_transit", dt.datetime(2026, 11, 4, 10))]
