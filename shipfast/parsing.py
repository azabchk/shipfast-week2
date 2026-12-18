# Parsing helpers for ShipFast Week 2 (T1-T3).
# Every function follows DATASET.md section 5 exactly: it returns a value,
# returns None for an empty input, or raises ValueError. It never guesses.
"""T1–T3: parsing helpers. Rules: TASKS.md and DATASET.md."""
from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal, InvalidOperation, localcontext

# Tashkent is UTC+5 all year (no daylight saving), so a fixed offset is exact.
TASHKENT = dt.timezone(dt.timedelta(hours=5))

# Money empty markers, compared case-insensitively after trimming.
_EMPTY_AMOUNT = {"", "-", "n/a", "na", "null", "none"}

# Currency tokens removed before money parsing; "so'm" must match before "som".
_CURRENCY_TOKEN = re.compile(r"so['’]m|som|uzs|usd|kzt", re.IGNORECASE)


def _quantize_money(value: Decimal) -> Decimal:
    """Round a Decimal to exactly two places, rejecting finer precision."""
    # Return the Decimal with exactly two decimal places, without rounding:
    # a value with more than two decimals is invalid, never silently rounded.
    if not value.is_finite():
        raise ValueError(f"invalid amount: {value!r}")
    # A generous precision (covering the exponent too) keeps the checks exact
    # for very large or very precise Decimals instead of rounding them first.
    with localcontext() as ctx:
        ctx.prec = max(60, len(value.as_tuple().digits) + abs(value.adjusted()) + 10)
        scaled = value * 100
        if scaled != scaled.to_integral_value():
            raise ValueError(f"amount has more than 2 decimals: {value!r}")
        return value.quantize(Decimal("0.01"))


def _valid_thousands_groups(integer_part: str, separator: str) -> bool:
    """True when digit groups follow thousands grouping rules."""
    # Thousands grouping: first group 1-3 digits, every later group exactly 3.
    return re.fullmatch(r"\d{1,3}(?:%s\d{3})+" % re.escape(separator), integer_part) is not None


def parse_amount(value) -> Decimal | None:
    """T1. A money string (or int/Decimal) -> Decimal with exactly 2 decimals, None if empty, ValueError if invalid."""
    # Non-string inputs: only int and Decimal are documented as accepted.
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"invalid amount: {value!r}")
    if isinstance(value, int):
        return _quantize_money(Decimal(value))
    if isinstance(value, Decimal):
        return _quantize_money(value)
    if not isinstance(value, str):
        raise ValueError(f"invalid amount: {value!r}")

    # Empty markers are checked on the trimmed original text.
    if value.strip().casefold() in _EMPTY_AMOUNT:
        return None

    # Remove whitespace (including non-breaking spaces), "$" and currency tokens.
    text = re.sub(r"\s+", "", value).replace("$", "")
    text = _CURRENCY_TOKEN.sub("", text)
    if not text:
        raise ValueError(f"invalid amount: {value!r}")

    # A leading "-" makes the amount negative; no other sign is allowed.
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:]
    if not text or re.fullmatch(r"[0-9.,]+", text) is None:
        raise ValueError(f"invalid amount: {value!r}")

    dots, commas = text.count("."), text.count(",")
    if dots and commas:
        # Both separators present: the last one is the decimal separator and
        # the other one is the thousands separator.
        decimal_sep = "." if text.rfind(".") > text.rfind(",") else ","
        thousands_sep = "," if decimal_sep == "." else "."
        integer_part, fraction = text.rsplit(decimal_sep, 1)
        if decimal_sep in integer_part or not (1 <= len(fraction) <= 2) or not fraction.isdigit():
            raise ValueError(f"invalid amount: {value!r}")
        if not _valid_thousands_groups(integer_part, thousands_sep):
            raise ValueError(f"invalid amount: {value!r}")
        integer_digits = integer_part.replace(thousands_sep, "")
    elif dots or commas:
        separator = "." if dots else ","
        if text.count(separator) > 1:
            # A repeated separator is a thousands separator; there is no fraction.
            if not _valid_thousands_groups(text, separator):
                raise ValueError(f"invalid amount: {value!r}")
            integer_digits, fraction = text.replace(separator, ""), ""
        else:
            integer_part, fraction = text.split(separator)
            if not integer_part.isdigit() or not fraction.isdigit():
                raise ValueError(f"invalid amount: {value!r}")
            if len(fraction) <= 2:
                # One separator followed by 1-2 digits is a decimal separator.
                integer_digits = integer_part
            elif len(fraction) == 3:
                # One separator followed by exactly 3 digits is thousands.
                if not _valid_thousands_groups(text, separator):
                    raise ValueError(f"invalid amount: {value!r}")
                integer_digits, fraction = text.replace(separator, ""), ""
            else:
                raise ValueError(f"invalid amount: {value!r}")
    else:
        # A plain integer amount, with no separators at all.
        integer_digits, fraction = text, ""

    # Build the result with exactly two decimal places.
    return Decimal(f"{sign}{integer_digits}.{fraction.ljust(2, '0')}")


def _make_datetime(year, month, day, hour, minute, second, original) -> dt.datetime:
    """Build a datetime, turning impossible dates into ValueError."""
    # Build a datetime, turning impossible dates/times into ValueError.
    try:
        return dt.datetime(int(year), int(month), int(day), int(hour), int(minute), int(second))
    except ValueError:
        raise ValueError(f"invalid datetime: {original!r}") from None


def parse_datetime(value) -> dt.datetime | None:
    """T2. Any supported timestamp -> NAIVE datetime in Tashkent local time (UTC+5). None if empty."""
    # Empty input means "no value"; anything non-string is invalid.
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"invalid datetime: {value!r}")
    text = value.strip()
    if not text:
        return None

    # Unix epoch seconds (UTC): 9-11 digits, converted to Tashkent time.
    if re.fullmatch(r"\d{9,11}", text):
        try:
            return dt.datetime.fromtimestamp(int(text), tz=dt.timezone.utc).astimezone(TASHKENT).replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            raise ValueError(f"invalid datetime: {value!r}") from None

    # ISO datetime with "Z" or a numeric offset: convert to Tashkent time.
    match = re.fullmatch(
        r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?(Z|[+-]\d{2}:\d{2})", text
    )
    if match:
        year, month, day, hour, minute, second, offset = match.groups()
        naive = _make_datetime(year, month, day, hour, minute, second or 0, value)
        if offset == "Z":
            tz = dt.timezone.utc
        else:
            off_hours, off_minutes = int(offset[1:3]), int(offset[4:6])
            if off_hours > 23 or off_minutes > 59:
                raise ValueError(f"invalid datetime: {value!r}")
            delta = dt.timedelta(hours=off_hours, minutes=off_minutes)
            tz = dt.timezone(-delta if offset[0] == "-" else delta)
        try:
            return naive.replace(tzinfo=tz).astimezone(TASHKENT).replace(tzinfo=None)
        except OverflowError:
            raise ValueError(f"invalid datetime: {value!r}") from None

    # Naive Tashkent formats: ISO, dotted (day first) and US (month first).
    patterns = [
        (r"(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?", (0, 1, 2)),
        (r"(\d{2})\.(\d{2})\.(\d{4}) (\d{2}):(\d{2})(?::(\d{2}))?", (2, 1, 0)),
        (r"(\d{2})/(\d{2})/(\d{4}) (\d{2}):(\d{2})(?::(\d{2}))?", (2, 0, 1)),
    ]
    for pattern, (year_i, month_i, day_i) in patterns:
        match = re.fullmatch(pattern, text)
        if match:
            groups = match.groups()
            return _make_datetime(
                groups[year_i], groups[month_i], groups[day_i],
                groups[3], groups[4], groups[5] or 0, value,
            )

    # A date without a time, fractional seconds and every other shape are invalid.
    raise ValueError(f"invalid datetime: {value!r}")


def parse_date(value) -> dt.date | None:
    """T2. YYYY-MM-DD, DD.MM.YYYY or MM/DD/YYYY -> date. None if empty."""
    # Empty input means "no value"; anything non-string is invalid.
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"invalid date: {value!r}")
    text = value.strip()
    if not text:
        return None

    # The three documented date formats, with exact field widths.
    patterns = [
        (r"(\d{4})-(\d{2})-(\d{2})", (0, 1, 2)),
        (r"(\d{2})\.(\d{2})\.(\d{4})", (2, 1, 0)),
        (r"(\d{2})/(\d{2})/(\d{4})", (2, 0, 1)),
    ]
    for pattern, (year_i, month_i, day_i) in patterns:
        match = re.fullmatch(pattern, text)
        if match:
            groups = match.groups()
            try:
                return dt.date(int(groups[year_i]), int(groups[month_i]), int(groups[day_i]))
            except ValueError:
                raise ValueError(f"invalid date: {value!r}") from None
    raise ValueError(f"invalid date: {value!r}")


def parse_weight(value) -> float | None:
    """T3. '1.5', '1,5', '2.25 kg', '1500g' -> kilograms rounded to 3 decimals. None if empty."""
    # Empty input means "no value"; anything non-string is invalid.
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"invalid weight: {value!r}")
    text = value.strip()
    if not text:
        return None

    # A number with "." or "," as decimal separator, then an optional kg/g unit.
    # "kg" is matched before "g" so the longer unit wins.
    match = re.fullmatch(r"([+-]?(?:\d+(?:[.,]\d+)?|[.,]\d+))\s*(kg|g)?", text, re.IGNORECASE)
    if not match:
        raise ValueError(f"invalid weight: {value!r}")
    number, unit = match.groups()
    try:
        kilograms = Decimal(number.replace(",", "."))
    except InvalidOperation:
        raise ValueError(f"invalid weight: {value!r}") from None
    if unit and unit.casefold() == "g":
        kilograms = kilograms / Decimal(1000)
    # Round to 3 decimals here, before any later validation compares to zero.
    return round(float(kilograms), 3)


def normalize_phone(value) -> str | None:
    """T3. Any Uzbek phone spelling -> '+998XXXXXXXXX', or None if it isn't a valid Uzbek number."""
    # An invalid phone is None, never an error: it must not reject a shipment.
    if not isinstance(value, str):
        return None
    # Keep ASCII digits only; punctuation, spaces and letters are ignored.
    digits = "".join(re.findall(r"[0-9]", value))
    if len(digits) == 12 and digits.startswith("998"):
        return "+" + digits
    if len(digits) == 9:
        return "+998" + digits
    if len(digits) == 10 and digits.startswith("8"):
        # Old format: replace the leading 8 with the +998 country code.
        return "+998" + digits[1:]
    return None
