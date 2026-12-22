"""Home Assistant Supervisor integration (push notifications & sensors)."""

from __future__ import annotations

import calendar
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

HA_CORE_API = "http://supervisor/core/api"

ACCOUNT_TYPE_ICONS = {
    "checking": "mdi:bank",
    "savings": "mdi:piggy-bank",
    "investment": "mdi:chart-line",
    "loan": "mdi:home-percent",
}


def slugify_ha_entity(name: str, fallback: str = "account") -> str:
    """Convert any account name (FR/DE accents, umlauts, punctuation) into a valid HA entity slug."""
    s = (name or "").strip().lower()
    for src, dst in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(src, dst)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")
    return (s[:48].strip("_")) or fallback


def compute_cash_forecast_for_sensors(database: Any, cash_total: float) -> dict[str, Any]:
    """Compute projected month-end cash ('Reste à vivre') and 30-day upcoming fixed bills."""
    from app.services.recurring import RecurringService

    today_dt = date.today()
    last_day = calendar.monthrange(today_dt.year, today_dt.month)[1]
    month_end_dt = date(today_dt.year, today_dt.month, last_day)
    horizon_30d = today_dt + timedelta(days=30)

    rec_overview = RecurringService(database).get_overview(lookback_months=12)
    remaining_month = 0.0
    upcoming_30d_total = 0.0
    upcoming_30d_count = 0

    for rec in rec_overview.get("confirmed", []):
        if not rec.get("is_active", 1) or rec.get("is_overdue"):
            continue
        nxt = rec.get("next_expected_date")
        if not nxt:
            continue
        try:
            nxt_dt = datetime.strptime(str(nxt)[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        if today_dt <= nxt_dt <= horizon_30d:
            amt = float(rec.get("expected_amount") or 0.0)
            upcoming_30d_total += amt
            upcoming_30d_count += 1
            if nxt_dt <= month_end_dt:
                remaining_month += amt

    remaining_month = round(remaining_month, 2)
    upcoming_30d_total = round(upcoming_30d_total, 2)
    projected = round(float(cash_total) - remaining_month, 2)
    return {
        "projected_month_end_cash": projected,
        "remaining_fixed_this_month": remaining_month,
        "upcoming_30d_total": upcoming_30d_total,
        "upcoming_30d_count": upcoming_30d_count,
        "days_left_in_month": (month_end_dt - today_dt).days,
        "month_end": month_end_dt.isoformat(),
    }


class HomeAssistantNotifier:
    def __init__(self) -> None:
        self.token = settings.supervisor_token

    @property
    def available(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        }

    def send_notification(self, title: str, message: str) -> bool:
        if not self.available:
            logger.info("[HA Notify - mode local] %s : %s", title, message)
            return False

        service_path = settings.ha_notify_service.strip().lstrip("/")
        if service_path:
            # e.g. "notify.mobile_app_pixel" -> "notify/mobile_app_pixel"
            endpoint = f"{HA_CORE_API}/services/{service_path.replace('.', '/')}"
            payload = {"title": title, "message": message}
        else:
            endpoint = f"{HA_CORE_API}/services/persistent_notification/create"
            payload = {"title": title, "message": message, "notification_id": "hafinance_alert"}

        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.post(endpoint, json=payload, headers=self._headers())
                return resp.status_code < 400
        except Exception as exc:
            logger.warning("Échec notification Home Assistant : %s", exc)
            return False

    def publish_sensors(
        self,
        summary: dict[str, Any],
        accounts: list[dict[str, Any]] | None = None,
        cash_forecast: dict[str, Any] | None = None,
    ) -> bool:
        if not self.available or not settings.ha_publish_sensors:
            return False

        sensors: list[tuple[str, float, str, str, str, dict[str, Any]]] = [
            (
                "sensor.hafinance_net_worth",
                summary.get("net_worth", 0.0),
                "EUR",
                "Patrimoine Net HAFinance",
                "mdi:scale-balance",
                {
                    "cash_total": summary.get("cash_total", 0.0),
                    "investments_total": summary.get("investments_total", 0.0),
                    "real_estate_total": summary.get("real_estate_total", 0.0),
                    "loans_total": summary.get("loans_total", 0.0),
                },
            ),
            ("sensor.hafinance_cash_total", summary.get("cash_total", 0.0), "EUR", "Liquidités HAFinance", "mdi:bank", {}),
            (
                "sensor.hafinance_investments_total",
                summary.get("investments_total", 0.0),
                "EUR",
                "Portefeuille ETF/CTO HAFinance",
                "mdi:chart-line",
                {},
            ),
            (
                "sensor.hafinance_real_estate_total",
                summary.get("real_estate_total", 0.0),
                "EUR",
                "Immobilier HAFinance",
                "mdi:home-city",
                {},
            ),
            (
                "sensor.hafinance_loans_total",
                summary.get("loans_total", 0.0),
                "EUR",
                "Crédits Restants HAFinance",
                "mdi:home-percent",
                {},
            ),
        ]

        if cash_forecast is not None:
            sensors.append(
                (
                    "sensor.hafinance_projected_month_end_cash",
                    cash_forecast.get("projected_month_end_cash", summary.get("cash_total", 0.0)),
                    "EUR",
                    "Reste à vivre fin de mois HAFinance",
                    "mdi:cash-clock",
                    {
                        "remaining_fixed_this_month": cash_forecast.get("remaining_fixed_this_month", 0.0),
                        "upcoming_30d_total": cash_forecast.get("upcoming_30d_total", 0.0),
                        "upcoming_30d_count": cash_forecast.get("upcoming_30d_count", 0),
                        "days_left_in_month": cash_forecast.get("days_left_in_month", 0),
                        "month_end": cash_forecast.get("month_end"),
                    },
                )
            )

        # Publish individual sensor per active account (e.g. sensor.hafinance_account_compte_commun)
        used_entity_ids: set[str] = {s[0] for s in sensors}
        for acc in accounts or []:
            if not acc.get("is_active", 1):
                continue
            acc_id = acc.get("id")
            slug = slugify_ha_entity(str(acc.get("name") or ""), fallback=f"compte_{acc_id}")
            entity_id = f"sensor.hafinance_account_{slug}"
            if entity_id in used_entity_ids:
                entity_id = f"sensor.hafinance_account_{slug}_{acc_id}"
            used_entity_ids.add(entity_id)

            acc_type = str(acc.get("account_type") or "checking")
            iban_raw = re.sub(r"\s+", "", str(acc.get("iban") or ""))
            extra = {
                "account_id": acc_id,
                "account_name": acc.get("name"),
                "institution": acc.get("institution"),
                "account_type": acc_type,
                "balance_updated_at": acc.get("balance_updated_at"),
                **({"iban_last4": iban_raw[-4:]} if len(iban_raw) >= 4 else {}),
            }
            if acc.get("forecast_30d"):
                f30 = acc["forecast_30d"]
                extra["projected_30d_balance"] = f30.get("ending_balance")
                extra["projected_min_30d_balance"] = f30.get("min_balance")
                extra["projected_min_30d_date"] = f30.get("min_balance_date")
                if f30.get("threshold") is not None:
                    extra["alert_threshold"] = f30.get("threshold")
                extra["below_threshold_30d"] = bool(f30.get("below_threshold"))
            sensors.append(
                (
                    entity_id,
                    float(acc.get("balance") or 0.0),
                    str(acc.get("currency") or "EUR").upper(),
                    f"{acc.get('name')} (HAFinance)",
                    ACCOUNT_TYPE_ICONS.get(acc_type, "mdi:bank"),
                    extra,
                )
            )

        ok = True
        try:
            with httpx.Client(timeout=10.0) as client:
                for entity_id, value, currency, friendly, icon, extra_attrs in sensors:
                    payload = {
                        "state": round(float(value), 2),
                        "attributes": {
                            "unit_of_measurement": currency,
                            "device_class": "monetary",
                            "state_class": "total",
                            "friendly_name": friendly,
                            "icon": icon,
                            **extra_attrs,
                        },
                    }
                    resp = client.post(
                        f"{HA_CORE_API}/states/{entity_id}",
                        json=payload,
                        headers=self._headers(),
                    )
                    if resp.status_code >= 400:
                        ok = False
        except Exception as exc:
            logger.warning("Échec publication capteurs HA : %s", exc)
            return False
        return ok

    def publish_all_from_db(self, database: Any, summary: dict[str, Any]) -> bool:
        """Load active accounts + month-end forecast from DB and publish all HA sensors."""
        if not self.available or not settings.ha_publish_sensors:
            return False
        with database.session() as conn:
            accounts = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, name, institution, account_type, iban, currency, balance, balance_updated_at, is_active "
                    "FROM accounts WHERE is_active = 1 ORDER BY id ASC"
                ).fetchall()
            ]
        try:
            forecast = compute_cash_forecast_for_sensors(database, float(summary.get("cash_total", 0.0)))
        except Exception as exc:
            logger.warning("Calcul prévision fin de mois pour capteur HA ignoré : %s", exc)
            forecast = None

        # Attach 30-day per-account projected low-balance attributes to checking/savings HA sensors
        try:
            from app.services.cashflow_forecast import CashflowForecastService

            cf_svc = CashflowForecastService(database)
            for acc in accounts:
                if acc.get("account_type") in ("checking", "savings"):
                    fc = cf_svc.get_forecast(days=30, account_id=int(acc["id"]), include_detected_incomes=True)
                    fs = fc["summary"]
                    acc["forecast_30d"] = {
                        "ending_balance": fs["ending_balance"],
                        "min_balance": fs["min_balance"],
                        "min_balance_date": fs["min_balance_date"],
                        "threshold": fc.get("threshold"),
                        "below_threshold": fs["below_threshold"],
                    }
        except Exception as exc:
            logger.warning("Calcul prévision 30j par compte pour HA ignoré : %s", exc)

        return self.publish_sensors(summary, accounts=accounts, cash_forecast=forecast)
