# Partner API client for ShipFast Week 2 (T7).
# Retries happen only on 429/500/502/503/504, timeouts and connection errors.
# Every wait goes through the injected sleep function so tests can replace it.
"""T7: client for the ShipFast partner API (mock_api/server.py)."""
from __future__ import annotations

import datetime as dt
import time

import requests

# HTTP statuses that are worth retrying; every other error fails at once.
RETRY_STATUSES = {429, 500, 502, 503, 504}


class ApiError(Exception):
    """Raised for API failures. `status` is the HTTP status code, or None for a timeout/connection error."""

    def __init__(self, status, message=""):
        # Keep the status on the exception so callers can branch on it (e.g. 404).
        super().__init__(f"API error {status}: {message}")
        self.status = status


class ApiClient:
    def __init__(self, base_url, api_key, timeout=2.0, max_retries=4, backoff=0.5, sleep=time.sleep):
        """Configure the client and its retry policy.

        All waiting goes through the injected sleep function, so retry
        timing is testable without real delays.
        """
        # Store the configuration; a trailing slash on base_url is normalised
        # so base_url + path never produces a double slash.
        self.base_url = str(base_url).rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff = backoff
        self.sleep = sleep
        # Successful rate lookups are cached by the requested day, together
        # with the day the rates were actually published, so a cached entry
        # is never reused outside the 7-day fallback window. Days with no
        # rates in the whole window are cached too.
        self._rates_cache = {}
        self._rates_missing = set()

    def _wait_seconds(self, response, retry_number):
        """Seconds to wait before retry number k; Retry-After wins over backoff."""
        # A Retry-After header (seconds) replaces the exponential wait for
        # this retry only; an unreadable header falls back to backoff.
        headers = getattr(response, "headers", None) or {}
        retry_after = headers.get("Retry-After")
        if retry_after is not None:
            try:
                seconds = float(retry_after)
            except (TypeError, ValueError):
                seconds = None
            if seconds is not None and seconds >= 0:
                return seconds
        # Before retry number k (k = 0, 1, 2, ...) wait backoff * 2**k.
        return self.backoff * 2 ** retry_number

    def get_json(self, path, params=None):
        """GET base_url + path with retries. Returns the parsed JSON body."""
        # Total attempts are max_retries + 1; sleeps happen only between them.
        last_status = None
        for attempt in range(self.max_retries + 1):
            try:
                response = requests.get(
                    self.base_url + path,
                    headers={"X-API-Key": self.api_key},
                    params=params,
                    timeout=self.timeout,
                )
            except (requests.Timeout, requests.ConnectionError):
                # Timeout/connection error: retryable, with no HTTP status.
                last_status = None
                if attempt == self.max_retries:
                    raise ApiError(None, "timeout or connection error") from None
                self.sleep(self.backoff * 2 ** attempt)
                continue

            if response.status_code == 200:
                return response.json()

            last_status = response.status_code
            if response.status_code not in RETRY_STATUSES:
                # Any other status (401, 404, ...) fails at once, no retry.
                raise ApiError(response.status_code)
            if attempt == self.max_retries:
                raise ApiError(last_status)
            self.sleep(self._wait_seconds(response, attempt))

        # Unreachable when max_retries >= 0, but keeps the contract explicit.
        raise ApiError(last_status)

    def get_rates(self, day: dt.date) -> dict:
        """Rates for `day` (or the closest earlier day that has rates, at most 7 days back). Cached."""
        # Asking for the same day twice must not send a second request.
        if day in self._rates_cache:
            return self._rates_cache[day][0]
        if day in self._rates_missing:
            raise ApiError(404)

        # 404 fallback: try the previous day, going back at most 7 days.
        for offset in range(8):
            candidate = day - dt.timedelta(days=offset)
            if candidate in self._rates_cache:
                # A fallback day answered before: reuse it only if the rates
                # were published inside this lookup's 7-day window.
                rates, published = self._rates_cache[candidate]
                if (day - published).days <= 7:
                    self._rates_cache[day] = (rates, published)
                    return rates
                continue
            try:
                payload = self.get_json("/rates", params={"date": candidate.isoformat()})
            except ApiError as error:
                if error.status == 404:
                    continue
                raise
            rates = payload["rates"]
            # Cache under the requested day (and the day that answered), so a
            # repeated Sunday lookup does not repeat the whole fallback walk.
            self._rates_cache[day] = (rates, candidate)
            self._rates_cache[candidate] = (rates, candidate)
            return rates

        # No rates in the whole 8-day window; cache the miss so asking for
        # the same day again sends no second request.
        self._rates_missing.add(day)
        raise ApiError(404, f"no rates for {day} or the previous 7 days")

    def get_rate(self, day: dt.date, currency: str) -> float:
        """Units of `currency` per 1 USD on `day`. USD is always 1.0 (no request)."""
        # USD is the base currency: always 1.0, with no request at all.
        code = str(currency).strip().upper()
        if code == "USD":
            return 1.0
        rates = self.get_rates(day)
        return float(rates[code] if code in rates else rates[currency])

    def get_all_customers(self) -> list:
        """Every customer, following next_page until it is null."""
        # Follow next_page exactly as returned; stop only when it is null.
        customers = []
        page = 1
        while page is not None:
            payload = self.get_json("/customers", params={"page": page})
            customers.extend(payload.get("items", []))
            page = payload.get("next_page")
        return customers
