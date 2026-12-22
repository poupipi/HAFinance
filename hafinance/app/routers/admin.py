"""Enable Banking (DSP2), Gemini AI Categorizer, Sync Logs, Backup & Demo routes."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel

from app.connectors.amazon_imap import AmazonImapConnector, AmazonImapError
from app.connectors.enable_banking import EnableBankingConnector, EnableBankingError
from app.importers.amazon_csv import reconcile_amazon_orders
from app.routers import compute_summary, get_db, publish_ha_sensors, record_snapshot
from app.services.ai_categorizer import AICategorizerError, GeminiCategorizerService
from app.services.demo_seed import clear_demo_data, seed_demo_data
from app.services.ha_notifier import HomeAssistantNotifier
from app.services.loan_engine import LoanService

router = APIRouter()

class AIConfigPayload(BaseModel):
    api_key: str | None = None
    model: str | None = None
    auto_categorize_new: bool | None = None


class AIApplyItem(BaseModel):
    tx_ids: list[int]
    category_id: int
    create_rule: bool = False
    rule_pattern: str = ""
    rule_name: str = ""


class AIApplyPayload(BaseModel):
    items: list[AIApplyItem]



class EnableBankingConfigPayload(BaseModel):
    app_id: str | None = None
    redirect_url: str | None = None


class EnableBankingAuthStart(BaseModel):
    aspsp_name: str
    aspsp_country: str = "DE"
    valid_days: int = 90
    redirect_url: str | None = None


class EnableBankingAuthComplete(BaseModel):
    code_or_url: str


class AmazonImapConfigPayload(BaseModel):
    enabled: bool | None = None
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password: str | None = None
    folder: str | None = None



# Gemini AI Anonymized Categorizer & Taxonomy Advisor
# ------------------------------------------------------------------
@router.get("/api/ai/status")
def ai_status() -> dict[str, Any]:
    return GeminiCategorizerService(get_db()).get_status()


@router.get("/api/ai/models")
def ai_list_models() -> list[str]:
    try:
        return GeminiCategorizerService(get_db()).list_available_models()
    except AICategorizerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/ai/config")
def ai_save_config(payload: AIConfigPayload) -> dict[str, Any]:
    svc = GeminiCategorizerService(get_db())
    svc.save_config(
        api_key=payload.api_key,
        model=payload.model,
        auto_categorize_new=payload.auto_categorize_new,
    )
    return svc.get_status()


@router.delete("/api/ai/key")
def ai_clear_key() -> dict[str, Any]:
    svc = GeminiCategorizerService(get_db())
    svc.clear_api_key()
    return svc.get_status()


@router.post("/api/ai/propose-taxonomy")
def ai_propose_taxonomy(
    max_sample_groups: int = Query(120, ge=10, le=250),
    period: str = Query(""),
) -> dict[str, Any]:
    try:
        return GeminiCategorizerService(get_db()).propose_taxonomy(
            max_sample_groups=max_sample_groups,
            period=period,
        )
    except AICategorizerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/ai/categorize/preview")
def ai_categorize_preview(
    max_groups: int = Query(35, ge=1, le=60),
    scope: str = Query("uncategorized", pattern="^(uncategorized|all|amazon)$"),
    offset: int = Query(0, ge=0),
    period: str = Query(""),
) -> dict[str, Any]:
    try:
        return GeminiCategorizerService(get_db()).preview_categorization(
            max_groups=max_groups,
            scope=scope,
            offset=offset,
            period=period,
        )
    except AICategorizerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/ai/categorize/apply")
def ai_categorize_apply(payload: AIApplyPayload) -> dict[str, int]:
    return GeminiCategorizerService(get_db()).apply_proposals([i.model_dump() for i in payload.items])



# Enable Banking Endpoints (DKB + EU DSP2)
# ------------------------------------------------------------------
@router.get("/api/enablebanking/status")
def eb_status() -> dict[str, Any]:
    return EnableBankingConnector(get_db()).get_status()


@router.post("/api/enablebanking/config")
def eb_save_config(payload: EnableBankingConfigPayload) -> dict[str, Any]:
    eb = EnableBankingConnector(get_db())
    eb.save_config(app_id=payload.app_id, redirect_url=payload.redirect_url)
    return eb.get_status()


@router.post("/api/enablebanking/key")
async def eb_upload_key(file: UploadFile = File(...)) -> dict[str, Any]:
    content = await file.read()
    eb = EnableBankingConnector(get_db())
    try:
        eb.save_private_key(content)
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return eb.get_status()


@router.get("/api/enablebanking/aspsps")
def eb_list_aspsps(country: str = "DE", search: str = "") -> list[dict[str, Any]]:
    try:
        return EnableBankingConnector(get_db()).list_aspsps(country=country, search=search)
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/enablebanking/auth/start")
def eb_start_auth(payload: EnableBankingAuthStart) -> dict[str, Any]:
    try:
        return EnableBankingConnector(get_db()).start_auth(
            aspsp_name=payload.aspsp_name,
            aspsp_country=payload.aspsp_country,
            valid_days=payload.valid_days,
            redirect_url=payload.redirect_url,
        )
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/enablebanking/callback", response_class=HTMLResponse)
def eb_callback(code: str | None = None, error: str | None = None, error_description: str | None = None) -> HTMLResponse:
    if error:
        return HTMLResponse(
            f"<h2>Autorisation refusée</h2><p>{error}: {error_description or ''}</p>"
            "<p>Tu peux fermer cet onglet et revenir dans HAFinance.</p>",
            status_code=400,
        )
    if not code:
        return HTMLResponse("<h2>Paramètre code manquant</h2>", status_code=400)
    try:
        res = EnableBankingConnector(get_db()).complete_session(code)
        sync_res = EnableBankingConnector(get_db()).sync_all(days_back=90)
        return HTMLResponse(
            f"<h2>Connexion réussie : {res['aspsp_name']}</h2>"
            f"<p>{len(res['accounts'])} compte(s) relié(s). {sync_res['imported']} opération(s) importée(s).</p>"
            "<p>Tu peux fermer cet onglet et revenir dans HAFinance.</p>"
        )
    except EnableBankingError as exc:
        return HTMLResponse(f"<h2>Erreur Enable Banking</h2><pre>{exc}</pre>", status_code=400)


@router.post("/api/enablebanking/auth/complete")
def eb_complete_auth(payload: EnableBankingAuthComplete) -> dict[str, Any]:
    eb = EnableBankingConnector(get_db())
    try:
        conn_res = eb.complete_session(payload.code_or_url)
        sync_res = eb.sync_all(days_back=90)
        summary = compute_summary()
        publish_ha_sensors(summary)
        return {"connection": conn_res, "sync": sync_res}
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/enablebanking/connections")
def eb_list_connections() -> list[dict[str, Any]]:
    with get_db().session() as conn:
        rows = conn.execute(
            "SELECT id, provider, aspsp_name, aspsp_country, session_id, valid_until, status, created_at "
            "FROM bank_connections ORDER BY id DESC"
        ).fetchall()
    return [dict(r) for r in rows]


@router.delete("/api/enablebanking/connections/{connection_id}")
def eb_delete_connection(connection_id: int) -> dict[str, Any]:
    with get_db().session() as conn:
        conn.execute("UPDATE bank_connections SET status = 'revoked' WHERE id = ?", (connection_id,))
    return {"revoked": True}


@router.post("/api/enablebanking/sync")
def eb_sync(request: Request, days_back: int = 90, force_full: bool = False) -> dict[str, Any]:
    try:
        fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        psu_ip = fwd or (request.client.host if request.client else None)
        psu_ua = request.headers.get("user-agent")
        ai_svc = GeminiCategorizerService(get_db())
        before_max_id = ai_svc.get_max_transaction_id()
        res = EnableBankingConnector(get_db()).sync_all(
            days_back=days_back,
            force_full=force_full,
            psu_ip=psu_ip,
            psu_user_agent=psu_ua,
        )
        LoanService(get_db()).sync_detected_events_for_all_loans()
        try:
            amz_imap = AmazonImapConnector(get_db())
            if amz_imap.get_status()["enabled"]:
                res["amazon_imap"] = amz_imap.sync_orders(days_back=30)
            else:
                reconcile_amazon_orders(get_db())
        except Exception as exc:
            res["amazon_imap_error"] = str(exc)
        ai_res = ai_svc.auto_categorize_new_transactions(since_tx_id=before_max_id)
        if ai_res.get("considered", 0) > 0:
            res["ai_auto"] = ai_res
            if ai_res.get("categorized", 0) > 0 and isinstance(res.get("message"), str):
                res["message"] = f"{res['message']} (+ {ai_res['categorized']} classée(s) par IA)"
        summary = compute_summary()
        record_snapshot(summary)
        publish_ha_sensors(summary)
        return res
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ------------------------------------------------------------------
# Amazon IMAP Auto-Enrichment (Read-Only Mail Connector)
# ------------------------------------------------------------------
@router.get("/api/amazon/imap/status")
def amazon_imap_status() -> dict[str, Any]:
    return AmazonImapConnector(get_db()).get_status()


@router.post("/api/amazon/imap/config")
def amazon_imap_save_config(payload: AmazonImapConfigPayload) -> dict[str, Any]:
    return AmazonImapConnector(get_db()).save_config(**payload.model_dump())


@router.delete("/api/amazon/imap/password")
def amazon_imap_clear_password() -> dict[str, Any]:
    return AmazonImapConnector(get_db()).clear_password()


@router.post("/api/amazon/imap/test")
def amazon_imap_test() -> dict[str, Any]:
    try:
        return AmazonImapConnector(get_db()).test_connection()
    except AmazonImapError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/amazon/imap/sync")
def amazon_imap_sync(days_back: int = Query(90, ge=1, le=3650)) -> dict[str, Any]:
    try:
        return AmazonImapConnector(get_db()).sync_orders(days_back=days_back)
    except AmazonImapError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc



# ------------------------------------------------------------------
# Sync Logs & Demo Data Controls
# ------------------------------------------------------------------
@router.get("/api/sync-runs")
def list_sync_runs(limit: int = 30) -> list[dict[str, Any]]:
    with get_db().session() as conn:
        rows = conn.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


@router.post("/api/demo/seed")
def api_seed_demo() -> dict[str, Any]:
    return seed_demo_data(get_db())


class ResetDataPayload(BaseModel):
    keep_eb_connections: bool = True


@router.post("/api/admin/reset-data")
def api_reset_data(payload: ResetDataPayload) -> dict[str, Any]:
    """Wipe financial data for a clean restart while keeping keys, API config, categories & rules."""
    with get_db().session() as conn:
        tx_del = conn.execute("DELETE FROM transactions").rowcount
        tr_del = conn.execute("DELETE FROM investment_trades").rowcount
        conn.execute("DELETE FROM price_history")
        conn.execute("DELETE FROM securities")
        conn.execute("DELETE FROM loan_events")
        loans_del = conn.execute("DELETE FROM loans").rowcount
        re_del = conn.execute("DELETE FROM real_estate_assets").rowcount
        rec_del = conn.execute("DELETE FROM recurring_items").rowcount
        amz_del = conn.execute("DELETE FROM amazon_orders").rowcount
        conn.execute("DELETE FROM net_worth_snapshots")
        conn.execute("DELETE FROM sync_runs")

        if payload.keep_eb_connections:
            acc_del = conn.execute("DELETE FROM accounts WHERE connection_id IS NULL").rowcount
            conn.execute("UPDATE accounts SET balance = 0.0, balance_updated_at = NULL")
        else:
            acc_del = conn.execute("DELETE FROM accounts").rowcount
            conn.execute("DELETE FROM bank_connections")

    return {
        "reset": True,
        "keep_eb_connections": payload.keep_eb_connections,
        "deleted": {
            "transactions": tx_del,
            "trades": tr_del,
            "loans": loans_del,
            "real_estate": re_del,
            "recurring": rec_del,
            "amazon_orders": amz_del,
            "accounts": acc_del,
        },
    }


@router.get("/api/admin/backup.db")
def download_sqlite_backup() -> Response:
    """Create a WAL-consistent hot backup of the SQLite database using sqlite3.backup()."""
    import sqlite3 as _sqlite3
    import tempfile as _tempfile

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    tmp_file = Path(_tempfile.gettempdir()) / f"hafinance_backup_{ts}.db"
    try:
        with get_db().connect() as src:
            dst = _sqlite3.connect(str(tmp_file))
            try:
                src.backup(dst)
            finally:
                dst.close()
        raw = tmp_file.read_bytes()
    finally:
        try:
            tmp_file.unlink(missing_ok=True)
        except OSError:
            pass

    return Response(
        content=raw,
        media_type="application/x-sqlite3",
        headers={"Content-Disposition": f'attachment; filename="hafinance_backup_{ts}.db"'},
    )


@router.post("/api/demo/clear")
def api_clear_demo() -> dict[str, Any]:
    return clear_demo_data(get_db())
