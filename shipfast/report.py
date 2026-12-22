from __future__ import annotations

import datetime as dt
from decimal import Decimal
from fractions import Fraction

import pandas as pd

REPORT_COLUMNS = ["carrier_code", "carrier_name", "shipments", "delivered", "on_time_rate",
                  "avg_transit_hours", "revenue_usd"]


def _is_missing(value) -> bool:
    if value is None:
        return True
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False


def _created_date(value) -> dt.date:
    if isinstance(value, pd.Timestamp):
        return value.date()
    if isinstance(value, dt.datetime):
        return value.date()
    return value


def _round_cents(value):
    cents = value * 100
    floor = cents.numerator // cents.denominator
    remainder = cents - floor
    if remainder > Fraction(1, 2) or (remainder == Fraction(1, 2) and floor % 2 == 1):
        floor += 1
    return floor / 100


def carrier_report(clean: pd.DataFrame, metrics: pd.DataFrame, carriers: list[dict], get_rate) -> pd.DataFrame:
    metrics_by_id = {}
    if metrics is not None and len(metrics):
        for metric in metrics.to_dict("records"):
            metrics_by_id.setdefault(metric.get("shipment_id"), metric)

    shipments_by_carrier = {}
    if clean is not None and len(clean):
        for shipment in clean.to_dict("records"):
            if shipment.get("status") == "cancelled":
                continue
            code = str(shipment.get("carrier_code", "")).strip().upper()
            shipments_by_carrier.setdefault(code, []).append(shipment)

    records = []
    for carrier in sorted(carriers, key=lambda c: str(c["code"])):
        code = carrier["code"]
        shipments = shipments_by_carrier.get(str(code).strip().upper(), [])

        delivered = 0
        on_time_known = 0
        on_time_yes = 0
        transit_values = []
        revenue = Fraction(0)

        for shipment in shipments:
            metric = metrics_by_id.get(shipment.get("shipment_id"))
            if metric is not None and not _is_missing(metric.get("delivered_at")):
                delivered += 1
                if not _is_missing(metric.get("transit_hours")):
                    transit_values.append(float(metric.get("transit_hours")))
            if metric is not None and not _is_missing(metric.get("on_time")):
                on_time_known += 1
                if bool(metric.get("on_time")):
                    on_time_yes += 1
            # exact fractions, rounded once at the end
            rate = get_rate(_created_date(shipment.get("created_at")), shipment.get("currency"))
            revenue += Fraction(Decimal(str(shipment.get("cost")))) / Fraction(str(rate))

        records.append({
            "carrier_code": code,
            "carrier_name": carrier.get("name"),
            "shipments": len(shipments),
            "delivered": int(delivered),
            "on_time_rate": round(on_time_yes / on_time_known, 4) if on_time_known else None,
            "avg_transit_hours": round(sum(transit_values) / len(transit_values), 2) if transit_values else None,
            "revenue_usd": _round_cents(revenue) if shipments else 0.0,
        })

    # dtype=object keeps None as None; pandas would make it NaN
    report = pd.DataFrame(records, columns=REPORT_COLUMNS, dtype=object)
    return report.reset_index(drop=True)
