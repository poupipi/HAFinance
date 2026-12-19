"""Official ECB / German mortgage & benchmark interest rate tracker.

Fetches free, public, no-key official series from the European Central Bank (ECB Data Portal):
- German Mortgage Rate (5-10Y initial fixation, new business): MIR/M.DE.B.A2C.O.R.A.2250.EUR.N
- German 10-Year Bund Yield (leading indicator for Baufinanzierung): IRS/M.DE.L.L40.CI.0000.EUR.N.Z
- ECB Deposit Facility Rate (Leitzins): FM/B.U2.EUR.4F.KR.DFR.LEV (sampled monthly)

Cached in SQLite `app_settings` so the UI loads instantaneously.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from typing import Any

import httpx

from app.database import Database, db as default_db, utc_now_iso

logger = logging.getLogger(__name__)

CACHE_KEY = "market_rates_cache"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; HAFinance/0.3; +https://github.com/poupipi/HAFinance)",
    "Accept": "text/csv,text/plain,*/*",
}


def _parse_ecb_csv(text: str, aggregate_monthly: bool = False) -> list[dict[str, Any]]:
    """Parse ECB SDMX CSV (format=csvdata&detail=dataonly) into sorted [{month, value}]."""
    if not text or not text.strip():
        return []
    reader = csv.DictReader(io.StringIO(text))
    by_month: dict[str, float] = {}
    for row in reader:
        tp = str(row.get("TIME_PERIOD") or "").strip()
        raw_val = str(row.get("OBS_VALUE") or "").strip()
        if not tp or not raw_val:
            continue
        try:
            val = round(float(raw_val), 3)
        except ValueError:
            continue
        month_key = tp[:7]  # 'YYYY-MM' from either 'YYYY-MM' or 'YYYY-MM-DD'
        if len(month_key) == 7 and month_key[4] == "-":
            by_month[month_key] = val
    return [{"month": m, "value": v} for m, v in sorted(by_month.items())]


def _compute_trend(points: list[dict[str, Any]]) -> dict[str, Any]:
    if not points:
        return {"latest": None, "latest_month": None, "delta_6m": 0.0, "direction": "unknown"}
    latest = points[-1]
    prev_idx = max(0, len(points) - 7)
    prev = points[prev_idx]
    delta = round(float(latest["value"]) - float(prev["value"]), 2)
    if delta >= 0.12:
        direction = "rising"
    elif delta <= -0.12:
        direction = "falling"
    else:
        direction = "stable"
    return {
        "latest": latest["value"],
        "latest_month": latest["month"],
        "delta_6m": delta,
        "direction": direction,
    }


class InterestRateService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def _fetch_one(self, key: str, url: str, aggregate_monthly: bool = False) -> tuple[str, list[dict[str, Any]]]:
        try:
            with httpx.Client(timeout=22.0, headers=HEADERS) as client:
                resp = client.get(url)
                if resp.status_code != 200:
                    logger.warning("ECB %s HTTP %s", key, resp.status_code)
                    return key, []
                return key, _parse_ecb_csv(resp.text, aggregate_monthly=aggregate_monthly)
        except Exception as exc:
            logger.warning("ECB %s échoué: %s", key, exc)
            return key, []

    def get_cached(self) -> dict[str, Any] | None:
        raw = self.db.get_setting(CACHE_KEY, "")
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None

    def refresh_rates(self) -> dict[str, Any]:
        """Fetch fresh official ECB rates (5 years monthly) and persist them in SQLite cache."""
        start_5y = (date.today() - timedelta(days=365 * 5)).replace(day=1).isoformat()
        specs = [
            (
                "de_mortgage_5_10y",
                "https://data-api.ecb.europa.eu/service/data/MIR/M.DE.B.A2C.O.R.A.2250.EUR.N?lastNObservations=60&format=csvdata&detail=dataonly",
                False,
            ),
            (
                "de_bund_10y",
                "https://data-api.ecb.europa.eu/service/data/IRS/M.DE.L.L40.CI.0000.EUR.N.Z?lastNObservations=60&format=csvdata&detail=dataonly",
                False,
            ),
            (
                "ecb_deposit_rate",
                f"https://data-api.ecb.europa.eu/service/data/FM/B.U2.EUR.4F.KR.DFR.LEV?startPeriod={start_5y}&format=csvdata&detail=dataonly",
                True,
            ),
        ]

        fetched: dict[str, list[dict[str, Any]]] = {}
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = [pool.submit(self._fetch_one, k, u, agg) for k, u, agg in specs]
            for fut in futs:
                k, pts = fut.result()
                fetched[k] = pts

        existing = self.get_cached() or {}
        existing_series = {s["key"]: s["points"] for s in existing.get("series", []) if s.get("points")}

        meta = [
            ("de_mortgage_5_10y", "🇩🇪 Crédit immo Allemagne (5–10 ans fixe)", "#ef4444"),
            ("de_bund_10y", "🇩🇪 Bund allemand 10 ans (indicateur avancé)", "#f59e0b"),
            ("ecb_deposit_rate", "🇪🇺 Taux directeur BCE (dépôt)", "#3b82f6"),
        ]

        series_out: list[dict[str, Any]] = []
        updated_count = 0
        for key, label, color in meta:
            pts = fetched.get(key) or existing_series.get(key) or []
            if fetched.get(key):
                updated_count += 1
            trend = _compute_trend(pts)
            series_out.append(
                {
                    "key": key,
                    "label": label,
                    "color": color,
                    "points": pts,
                    **trend,
                }
            )

        payload = {
            "source": "Banque Centrale Européenne (ECB Data Portal)",
            "updated_at": utc_now_iso(),
            "updated_series_count": updated_count,
            "series": series_out,
        }
        if any(s["points"] for s in series_out):
            self.db.set_setting(CACHE_KEY, json.dumps(payload, ensure_ascii=False))
        return payload

    def get_rates(self, auto_refresh_if_stale: bool = False) -> dict[str, Any]:
        cached = self.get_cached()
        if cached and cached.get("series"):
            if not auto_refresh_if_stale:
                return cached
            try:
                upd = datetime.fromisoformat(cached["updated_at"].replace("Z", "+00:00"))
                if datetime.now(timezone.utc) - upd < timedelta(hours=24):
                    return cached
            except Exception:
                return cached
        if auto_refresh_if_stale:
            return self.refresh_rates()
        return {
            "source": "Banque Centrale Européenne (ECB Data Portal)",
            "updated_at": None,
            "updated_series_count": 0,
            "series": [],
        }
