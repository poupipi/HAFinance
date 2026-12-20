"""FastAPI routers for HAFinance (dynamic db accessor preserves test monkeypatching)."""

from __future__ import annotations

from typing import Any


def get_db():
    import app.main as main_mod
    return main_mod.db


def compute_summary() -> dict[str, float]:
    import app.main as main_mod
    return main_mod._compute_summary_numbers()


def record_snapshot(summary: dict[str, float]) -> None:
    import app.main as main_mod
    main_mod._record_net_worth_snapshot(summary)


def publish_ha_sensors(summary: dict[str, float]) -> None:
    import app.main as main_mod
    main_mod._publish_ha_sensors(summary)
