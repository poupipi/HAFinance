"""Home Assistant Supervisor integration (push notifications & sensors)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger(__name__)

HA_CORE_API = "http://supervisor/core/api"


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

    def publish_sensors(self, summary: dict[str, Any]) -> bool:
        if not self.available or not settings.ha_publish_sensors:
            return False

        sensors = [
            (
                "sensor.hafinance_net_worth",
                summary.get("net_worth", 0.0),
                "Patrimoine Net HAFinance",
                "mdi:scale-balance",
                {
                    "cash_total": summary.get("cash_total", 0.0),
                    "investments_total": summary.get("investments_total", 0.0),
                    "real_estate_total": summary.get("real_estate_total", 0.0),
                    "loans_total": summary.get("loans_total", 0.0),
                },
            ),
            ("sensor.hafinance_cash_total", summary.get("cash_total", 0.0), "Liquidités HAFinance", "mdi:bank", {}),
            (
                "sensor.hafinance_investments_total",
                summary.get("investments_total", 0.0),
                "Portefeuille ETF/CTO HAFinance",
                "mdi:chart-line",
                {},
            ),
            (
                "sensor.hafinance_real_estate_total",
                summary.get("real_estate_total", 0.0),
                "Immobilier HAFinance",
                "mdi:home-city",
                {},
            ),
            (
                "sensor.hafinance_loans_total",
                summary.get("loans_total", 0.0),
                "Crédits Restants HAFinance",
                "mdi:home-percent",
                {},
            ),
        ]

        ok = True
        try:
            with httpx.Client(timeout=10.0) as client:
                for entity_id, value, friendly, icon, extra_attrs in sensors:
                    payload = {
                        "state": round(float(value), 2),
                        "attributes": {
                            "unit_of_measurement": "EUR",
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
