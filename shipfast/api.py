from __future__ import annotations

import datetime as dt
import time

import requests

RETRY_STATUSES = {429, 500, 502, 503, 504}


class ApiError(Exception):
    def __init__(self, status, message=""):
        super().__init__(f"API error {status}: {message}")
        self.status = status


class ApiClient:
    def __init__(self, base_url, api_key, timeout=2.0, max_retries=4, backoff=0.5, sleep=time.sleep):
        self.base_url = str(base_url).rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff = backoff
        self.sleep = sleep
        self._rates_cache = {}
        self._rates_missing = set()

    def _wait_seconds(self, response, retry_number):
        headers = getattr(response, "headers", None) or {}
        retry_after = headers.get("Retry-After")
        if retry_after is not None:
            try:
                seconds = float(retry_after)
            except (TypeError, ValueError):
                seconds = None
            if seconds is not None and seconds >= 0:
                return seconds
        return self.backoff * 2 ** retry_number

    def get_json(self, path, params=None):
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
                last_status = None
                if attempt == self.max_retries:
                    raise ApiError(None, "timeout or connection error") from None
                self.sleep(self.backoff * 2 ** attempt)
                continue

            if response.status_code == 200:
                return response.json()

            last_status = response.status_code
            if response.status_code not in RETRY_STATUSES:
                raise ApiError(response.status_code)
            if attempt == self.max_retries:
                raise ApiError(last_status)
            self.sleep(self._wait_seconds(response, attempt))

        raise ApiError(last_status)

    def get_rates(self, day: dt.date) -> dict:
        if day in self._rates_cache:
            return self._rates_cache[day][0]
        if day in self._rates_missing:
            raise ApiError(404)

        for offset in range(8):
            candidate = day - dt.timedelta(days=offset)
            if candidate in self._rates_cache:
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
            self._rates_cache[day] = (rates, candidate)
            self._rates_cache[candidate] = (rates, candidate)
            return rates

        self._rates_missing.add(day)
        raise ApiError(404, f"no rates for {day} or the previous 7 days")

    def get_rate(self, day: dt.date, currency: str) -> float:
        code = str(currency).strip().upper()
        if code == "USD":
            return 1.0
        rates = self.get_rates(day)
        return float(rates[code] if code in rates else rates[currency])

    def get_all_customers(self) -> list:
        customers = []
        page = 1
        while page is not None:
            payload = self.get_json("/customers", params={"page": page})
            customers.extend(payload.get("items", []))
            page = payload.get("next_page")
        return customers
