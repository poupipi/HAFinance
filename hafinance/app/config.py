"""Configuration loader supporting Home Assistant OS (/data/options.json) and local dev."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def _resolve_data_dir() -> Path:
    env_dir = os.environ.get("HAFINANCE_DATA_DIR")
    if env_dir:
        path = Path(env_dir)
    elif Path("/data").exists() and os.access("/data", os.W_OK):
        path = Path("/data")
    else:
        # Local dev fallback inside repository root / data
        path = Path(__file__).resolve().parents[2] / "data"
    path.mkdir(parents=True, exist_ok=True)
    (path / "imports").mkdir(parents=True, exist_ok=True)
    (path / "keys").mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class Settings:
    data_dir: Path
    db_path: Path
    imports_dir: Path
    keys_dir: Path
    enable_banking_app_id: str
    enable_banking_redirect_url: str
    sync_interval_hours: int
    market_sync_hour: int
    ha_notify_service: str
    ha_publish_sensors: bool
    supervisor_token: str
    log_level: str

    @property
    def private_key_path(self) -> Path:
        return self.keys_dir / "enable_banking.pem"

    @property
    def is_haos(self) -> bool:
        return bool(self.supervisor_token)


def load_settings() -> Settings:
    data_dir = _resolve_data_dir()
    ha_options: dict[str, Any] = {}
    options_file = data_dir / "options.json"
    if options_file.exists():
        try:
            ha_options = json.loads(options_file.read_text(encoding="utf-8"))
        except Exception:
            ha_options = {}

    def _get(key: str, default: Any) -> Any:
        env_key = f"HAFINANCE_{key.upper()}"
        if env_key in os.environ and os.environ[env_key] != "":
            return os.environ[env_key]
        if key in ha_options and ha_options[key] not in (None, ""):
            return ha_options[key]
        return default

    return Settings(
        data_dir=data_dir,
        db_path=data_dir / "finance.db",
        imports_dir=data_dir / "imports",
        keys_dir=data_dir / "keys",
        enable_banking_app_id=str(_get("enable_banking_app_id", "")),
        enable_banking_redirect_url=str(
            _get("enable_banking_redirect_url", "https://localhost:8099/api/enablebanking/callback")
        ),
        sync_interval_hours=int(_get("sync_interval_hours", 12)),
        market_sync_hour=int(_get("market_sync_hour", 22)),
        ha_notify_service=str(_get("ha_notify_service", "")),
        ha_publish_sensors=bool(_get("ha_publish_sensors", True)),
        supervisor_token=os.environ.get("SUPERVISOR_TOKEN", ""),
        log_level=str(_get("log_level", "info")).lower(),
    )


settings = load_settings()
