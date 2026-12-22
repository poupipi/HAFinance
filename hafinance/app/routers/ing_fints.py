"""ING Germany FinTS 3.0 routes (Extra-Konto + Direkt-Depot read-only sync)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.connectors.ing_fints import IngFinTSConnector, IngFinTSError
from app.routers import compute_summary, get_db, publish_ha_sensors, record_snapshot
from app.services.ai_categorizer import GeminiCategorizerService

router = APIRouter()


class IngFinTSConfigPayload(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=120)
    pin: str | None = Field(None, max_length=120)
    product_id: str | None = Field(None, max_length=120)
    url: str | None = Field(None, max_length=250)
    blz: str | None = Field(None, max_length=20)
    enabled: bool = True


class IngFinTSTanConfirmPayload(BaseModel):
    tan_id: str = Field(..., min_length=4, max_length=120)
    tan: str = Field("", max_length=40)


@router.get("/api/ing-fints/status")
def ing_fints_status() -> dict[str, Any]:
    return IngFinTSConnector(get_db()).get_config()


@router.post("/api/ing-fints/config")
def ing_fints_save_config(payload: IngFinTSConfigPayload) -> dict[str, Any]:
    return IngFinTSConnector(get_db()).save_config(
        user_id=payload.user_id,
        pin=payload.pin,
        product_id=payload.product_id,
        url=payload.url,
        blz=payload.blz,
        enabled=payload.enabled,
    )


@router.delete("/api/ing-fints/pin")
def ing_fints_clear_pin() -> dict[str, Any]:
    return IngFinTSConnector(get_db()).clear_pin()


@router.post("/api/ing-fints/test")
def ing_fints_test() -> dict[str, Any]:
    try:
        return IngFinTSConnector(get_db()).test_connection()
    except IngFinTSError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/ing-fints/sync")
def ing_fints_sync(days_back: int = Query(90, ge=1, le=365)) -> dict[str, Any]:
    ai_svc = GeminiCategorizerService(get_db())
    before_max_id = ai_svc.get_max_transaction_id()
    try:
        res = IngFinTSConnector(get_db()).sync_all(days_back=days_back)
    except IngFinTSError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if res.get("status") != "need_tan":
        ai_res = ai_svc.auto_categorize_new_transactions(since_tx_id=before_max_id)
        if ai_res.get("considered", 0) > 0:
            res["ai_auto"] = ai_res
            if ai_res.get("categorized", 0) > 0 and isinstance(res.get("message"), str):
                res["message"] = f"{res['message']} (+ {ai_res['categorized']} classée(s) par IA)"
        summary = compute_summary()
        record_snapshot(summary)
        publish_ha_sensors(summary)
    return res


@router.post("/api/ing-fints/confirm-tan")
def ing_fints_confirm_tan(payload: IngFinTSTanConfirmPayload) -> dict[str, Any]:
    ai_svc = GeminiCategorizerService(get_db())
    before_max_id = ai_svc.get_max_transaction_id()
    try:
        res = IngFinTSConnector(get_db()).confirm_tan(payload.tan_id, payload.tan)
    except IngFinTSError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if res.get("status") not in ("need_tan", "ok"):
        ai_res = ai_svc.auto_categorize_new_transactions(since_tx_id=before_max_id)
        if ai_res.get("considered", 0) > 0:
            res["ai_auto"] = ai_res
            if ai_res.get("categorized", 0) > 0 and isinstance(res.get("message"), str):
                res["message"] = f"{res['message']} (+ {ai_res['categorized']} classée(s) par IA)"
        summary = compute_summary()
        record_snapshot(summary)
        publish_ha_sensors(summary)
    return res
