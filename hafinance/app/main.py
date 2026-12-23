"""HAFinance FastAPI backend & Home Assistant Add-on server."""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import __version__
from app.config import settings
from app.connectors.amazon_imap import AmazonImapConnector
from app.connectors.enable_banking import EnableBankingConnector, EnableBankingError
from app.connectors.ing_fints import IngFinTSConnector
from app.database import db, make_hash, utc_now_iso
from app.importers.amazon_csv import import_and_reconcile_amazon_csv, reconcile_amazon_orders
from app.importers.csv_importer import parse_bank_csv
from app.importers.finanzguru_xlsx import parse_finanzguru_xlsx
from app.importers.ing_depot_csv import import_ing_depot_csv
from app.importers.ing_pdf import parse_ing_pdf_bytes
from app.importers.sg_cto import parse_sg_cto_csv
from app.services.ai_categorizer import AICategorizerError, GeminiCategorizerService, amount_bucket, anonymize_text
from app.services.categorizer import CategorizerService
from app.services.demo_seed import clear_demo_data, seed_demo_data
from app.services.duplicates import DuplicateService, detect_tx_source
from app.services.ha_notifier import HomeAssistantNotifier
from app.services.interest_rates import InterestRateService
from app.services.loan_engine import LoanService
from app.services.market_prices import MarketPriceService
from app.services.recurring import RecurringService
from app.services.tx_types import TX_TYPE_VALUES, TransactionTypeService

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("hafinance")

STATIC_DIR = Path(__file__).resolve().parent / "static"
scheduler = BackgroundScheduler(timezone="UTC")


# ------------------------------------------------------------------
# Background Jobs
# ------------------------------------------------------------------
def _compute_summary_numbers() -> dict[str, float]:
    MarketPriceService(db).recalculate_investment_account_balances()
    LoanService(db).get_all_loans_with_schedule()

    with db.session() as conn:
        rows = conn.execute(
            "SELECT account_type, balance FROM accounts WHERE is_active = 1"
        ).fetchall()
        re_row = conn.execute(
            "SELECT COALESCE(SUM(estimated_value), 0.0) AS total FROM real_estate_assets"
        ).fetchone()

    cash_total = sum(r["balance"] for r in rows if r["account_type"] in ("checking", "savings"))
    investments_total = sum(r["balance"] for r in rows if r["account_type"] == "investment")
    real_estate_total = float(re_row["total"] or 0.0) if re_row else 0.0
    loans_total = sum(abs(r["balance"]) for r in rows if r["account_type"] == "loan")
    assets_total = cash_total + investments_total + real_estate_total
    net_worth = assets_total - loans_total
    return {
        "cash_total": round(cash_total, 2),
        "investments_total": round(investments_total, 2),
        "real_estate_total": round(real_estate_total, 2),
        "assets_total": round(assets_total, 2),
        "loans_total": round(loans_total, 2),
        "net_worth": round(net_worth, 2),
    }


def _record_net_worth_snapshot(summary: dict[str, float]) -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    with db.session() as conn:
        conn.execute(
            """
            INSERT INTO net_worth_snapshots
                (snapshot_date, cash_total, investments_total, real_estate_total, loans_total, net_worth)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_date) DO UPDATE SET
                cash_total = excluded.cash_total,
                investments_total = excluded.investments_total,
                real_estate_total = excluded.real_estate_total,
                loans_total = excluded.loans_total,
                net_worth = excluded.net_worth
            """,
            (
                today,
                summary["cash_total"],
                summary["investments_total"],
                summary.get("real_estate_total", 0.0),
                summary["loans_total"],
                summary["net_worth"],
            ),
        )


def _publish_ha_sensors(summary: dict[str, float]) -> None:
    try:
        HomeAssistantNotifier().publish_all_from_db(db, summary)
    except Exception as exc:
        logger.warning("Erreur publication capteurs HA: %s", exc)


def scheduled_bank_sync() -> None:
    eb = EnableBankingConnector(db)
    notifier = HomeAssistantNotifier()
    ai_svc = GeminiCategorizerService(db)
    before_max_id = ai_svc.get_max_transaction_id()
    if eb.get_status()["configured"]:
        try:
            eb.sync_all(days_back=90)
            LoanService(db).sync_detected_events_for_all_loans()
        except Exception as exc:
            logger.exception("Erreur job synchro Enable Banking: %s", exc)

    try:
        ing_fints = IngFinTSConnector(db)
        if ing_fints.get_config()["enabled"] and ing_fints.get_config()["configured"]:
            ing_fints.sync_all(days_back=90)
    except Exception as exc:
        logger.warning("Erreur job synchro ING FinTS: %s", exc)

    try:
        amz_imap = AmazonImapConnector(db)
        if amz_imap.get_status()["enabled"]:
            amz_imap.sync_orders(days_back=30)
        else:
            reconcile_amazon_orders(db)
    except Exception as exc:
        logger.warning("Erreur job synchro Amazon IMAP: %s", exc)

    try:
        ai_svc.auto_categorize_new_transactions(since_tx_id=before_max_id)
    except Exception as exc:
        logger.warning("Erreur job auto-catégorisation IA Gemini: %s", exc)

    expiring = eb.get_expiring_connections(within_days=7)
    for item in expiring:
        notifier.send_notification(
            "HAFinance — Renouvellement bancaire DSP2",
            f"Le consentement {item['aspsp_name']} expire dans {item['days_left']} jour(s). "
            "Ouvre HAFinance → Synchro pour le renouveler.",
        )

    summary = _compute_summary_numbers()
    _record_net_worth_snapshot(summary)
    _publish_ha_sensors(summary)


def scheduled_market_sync() -> None:
    try:
        MarketPriceService(db).refresh_all_prices()
        InterestRateService(db).refresh_rates()
        summary = _compute_summary_numbers()
        _record_net_worth_snapshot(summary)
        _publish_ha_sensors(summary)
    except Exception as exc:
        logger.exception("Erreur job cours boursiers: %s", exc)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    try:
        TransactionTypeService(db).recompute_all(only_missing=True)
    except Exception as exc:
        logger.warning("Erreur calcul initial tx_type: %s", exc)
    _publish_ha_sensors(_compute_summary_numbers())
    if not scheduler.running:
        scheduler.add_job(
            scheduled_bank_sync,
            "interval",
            hours=max(1, settings.sync_interval_hours),
            id="bank_sync",
            replace_existing=True,
        )
        scheduler.add_job(
            scheduled_market_sync,
            "cron",
            hour=settings.market_sync_hour,
            minute=15,
            id="market_sync",
            replace_existing=True,
        )
        scheduler.start()
        logger.info("HAFinance v%s démarré (data_dir=%s, haos=%s)", __version__, settings.data_dir, settings.is_haos)
    try:
        yield
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)


app = FastAPI(title="HAFinance", version=__version__, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.middleware("http")
async def _static_no_cache_middleware(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


from app.routers.admin import router as admin_router
from app.routers.analytics import router as analytics_router
from app.routers.ing_fints import router as ing_fints_router
from app.routers.investments import _upsert_security_and_trade, router as investments_router
from app.routers.loans import router as loans_router

app.include_router(analytics_router)
app.include_router(investments_router)
app.include_router(loans_router)
app.include_router(ing_fints_router)
app.include_router(admin_router)


# ------------------------------------------------------------------
# Pydantic Models
# ------------------------------------------------------------------
class AccountCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    institution: str = Field(..., min_length=1, max_length=120)
    account_type: str = Field(..., pattern="^(checking|savings|investment|loan)$")
    iban: str = ""
    currency: str = "EUR"
    balance: float = 0.0


class TransactionCategoryPatch(BaseModel):
    category_id: int | None = None
    notes: str | None = None


class TransactionBulkCategoryPayload(BaseModel):
    tx_ids: list[int] = Field(..., min_length=1)
    category_id: int


class CategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    kind: str = Field("expense", pattern="^(expense|income|transfer|investment)$")
    color: str = "#3b82f6"


class CategoryBulkCreate(BaseModel):
    categories: list[CategoryCreate]



class RuleCreate(BaseModel):
    name: str
    pattern: str = ""
    match_field: str = Field("any", pattern="^(any|counterparty|description)$")
    category_id: int
    priority: int = 50
    is_regex: bool = False
    direction: str = Field("any", pattern="^(any|debit|credit)$")
    amount_min: float | None = Field(None, ge=0)
    amount_max: float | None = Field(None, ge=0)
    creditor_iban: str = ""
    debtor_iban: str = ""
    tx_type: str = ""


def _normalize_rule_tx_type(raw: str | None) -> str:
    val = (raw or "").strip()
    if val and val not in TX_TYPE_VALUES:
        raise HTTPException(status_code=400, detail=f"Type d'opération invalide : '{val}'.")
    return val


def _normalize_rule_iban_list(raw: str | None, label: str) -> str:
    """Normalize 'DE12 3456..., DE98...' into 'DE123456..., DE98...' and validate each entry."""
    from app.services.categorizer import parse_iban_list

    ibans = sorted(parse_iban_list(raw or ""))
    for ib in ibans:
        if len(ib) < 5 or len(ib) > 34:
            raise HTTPException(status_code=400, detail=f"{label} invalide : '{ib}' (5 à 34 caractères attendus).")
    return ", ".join(ibans)


def _validate_rule_conditions(
    pattern: str,
    is_regex: bool,
    amount_min: float | None,
    amount_max: float | None,
    creditor_iban: str,
    debtor_iban: str,
    tx_type: str = "",
) -> None:
    import re as _re

    if pattern and len(pattern) < 2:
        raise HTTPException(status_code=400, detail="Le motif de la règle doit contenir au moins 2 caractères.")
    if pattern and is_regex:
        try:
            _re.compile(pattern)
        except _re.error as exc:
            raise HTTPException(status_code=400, detail=f"Expression régulière invalide : {exc}") from exc
    if amount_min is not None and amount_max is not None and amount_min > amount_max:
        raise HTTPException(status_code=400, detail="Le montant minimum doit être inférieur ou égal au montant maximum.")
    if not (pattern or tx_type or amount_min is not None or amount_max is not None or creditor_iban or debtor_iban):
        raise HTTPException(
            status_code=400,
            detail="Une règle doit avoir au moins une condition : mot-clé / regex, type d'opération, montant, IBAN créditeur ou IBAN débiteur.",
        )



# ------------------------------------------------------------------
# Root / PWA Entry
# ------------------------------------------------------------------
@app.get("/", response_class=FileResponse)
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/m")
def redirect_mobile_slash() -> RedirectResponse:
    return RedirectResponse(url="m/", status_code=307)


@app.get("/m/", response_class=FileResponse)
def serve_mobile_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "mobile" / "index.html")


@app.get("/manifest.json", response_class=FileResponse)
def serve_manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.json")


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": __version__,
        "is_haos": settings.is_haos,
        "data_dir": str(settings.data_dir),
    }


# ------------------------------------------------------------------
# Dashboard Overview
# ------------------------------------------------------------------
@app.get("/api/dashboard")
def get_dashboard() -> dict[str, Any]:
    summary = _compute_summary_numbers()
    _record_net_worth_snapshot(summary)

    with db.session() as conn:
        accounts = [
            dict(r)
            for r in conn.execute(
                """
                SELECT a.*,
                    (SELECT COUNT(*) FROM transactions t WHERE t.account_id = a.id) AS tx_count,
                    (SELECT COUNT(*) FROM investment_trades it WHERE it.account_id = a.id) AS trade_count
                FROM accounts a
                WHERE a.is_active = 1
                ORDER BY a.account_type, a.institution, a.name
                """
            ).fetchall()
        ]

        # Monthly cashflow (last 6 months, excluding internal transfers)
        cashflow_rows = conn.execute(
            """
            SELECT
                substr(t.booking_date, 1, 7) AS month,
                ROUND(SUM(CASE WHEN t.amount > 0 THEN t.amount ELSE 0 END), 2) AS income,
                ROUND(SUM(CASE WHEN t.amount < 0 THEN ABS(t.amount) ELSE 0 END), 2) AS expenses
            FROM transactions t
            LEFT JOIN categories c ON t.category_id = c.id
            WHERE COALESCE(c.kind, 'expense') != 'transfer'
            GROUP BY substr(t.booking_date, 1, 7)
            ORDER BY month DESC
            LIMIT 6
            """
        ).fetchall()
        monthly_cashflow = [dict(r) for r in reversed(cashflow_rows)]

        # Latest month expenses by category (excluding internal transfers)
        latest_month = monthly_cashflow[-1]["month"] if monthly_cashflow else datetime.now(timezone.utc).strftime("%Y-%m")
        cat_rows = conn.execute(
            """
            SELECT
                COALESCE(c.name, 'Non catégorisé') AS name,
                COALESCE(c.color, '#64748b') AS color,
                ROUND(SUM(ABS(t.amount)), 2) AS total
            FROM transactions t
            LEFT JOIN categories c ON t.category_id = c.id
            WHERE t.amount < 0
              AND COALESCE(c.kind, 'expense') != 'transfer'
              AND substr(t.booking_date, 1, 7) = ?
            GROUP BY COALESCE(c.name, 'Non catégorisé'), COALESCE(c.color, '#64748b')
            ORDER BY total DESC
            """,
            (latest_month,),
        ).fetchall()

        snapshots = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM net_worth_snapshots ORDER BY snapshot_date ASC LIMIT 90"
            ).fetchall()
        ]
        real_estate = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM real_estate_assets ORDER BY estimated_value DESC, id ASC"
            ).fetchall()
        ]
        has_demo = conn.execute("SELECT COUNT(*) FROM accounts WHERE is_demo = 1").fetchone()[0] > 0

    rec_overview = RecurringService(db).get_overview()
    expiring = EnableBankingConnector(db).get_expiring_connections(within_days=14)

    # Month-end cashflow forecast ("Reste à vivre") & upcoming fixed bills in next 30 days
    import calendar as _cal
    from datetime import date as _date, timedelta as _td

    today_dt = _date.today()
    last_day = _cal.monthrange(today_dt.year, today_dt.month)[1]
    month_end_dt = _date(today_dt.year, today_dt.month, last_day)
    horizon_30d = today_dt + _td(days=30)

    upcoming_this_month: list[dict[str, Any]] = []
    upcoming_30d: list[dict[str, Any]] = []
    for rec in rec_overview["confirmed"]:
        nxt = str(rec.get("next_expected_date") or "")[:10]
        if len(nxt) != 10:
            continue
        try:
            nxt_dt = datetime.strptime(nxt, "%Y-%m-%d").date()
        except ValueError:
            continue
        if today_dt <= nxt_dt <= horizon_30d:
            days_left = (nxt_dt - today_dt).days
            entry = {
                "id": rec["id"],
                "name": rec["name"],
                "frequency": rec["frequency"],
                "expected_amount": float(rec["expected_amount"] or 0.0),
                "next_expected_date": nxt,
                "days_until": days_left,
                "category_name": rec.get("category_name", ""),
                "category_color": rec.get("category_color", "#64748b"),
                "in_current_month": nxt_dt <= month_end_dt,
            }
            upcoming_30d.append(entry)
            if nxt_dt <= month_end_dt:
                upcoming_this_month.append(entry)

    upcoming_30d.sort(key=lambda x: (x["next_expected_date"], -x["expected_amount"]))
    remaining_fixed_month = round(sum(x["expected_amount"] for x in upcoming_this_month), 2)
    upcoming_30d_total = round(sum(x["expected_amount"] for x in upcoming_30d), 2)
    projected_month_end_cash = round(summary["cash_total"] - remaining_fixed_month, 2)

    return {
        "summary": summary,
        "accounts": accounts,
        "real_estate": real_estate,
        "monthly_cashflow": monthly_cashflow,
        "active_month": latest_month,
        "category_breakdown": [dict(r) for r in cat_rows],
        "recurring": rec_overview["confirmed"],
        "recurring_proposals_count": rec_overview["summary"]["proposals_count"],
        "recurring_monthly_total": rec_overview["summary"]["monthly_total"],
        "cash_forecast": {
            "today": today_dt.isoformat(),
            "month_end": month_end_dt.isoformat(),
            "days_left_in_month": (month_end_dt - today_dt).days,
            "current_cash": summary["cash_total"],
            "remaining_fixed_this_month": remaining_fixed_month,
            "projected_month_end_cash": projected_month_end_cash,
            "upcoming_this_month_count": len(upcoming_this_month),
            "upcoming_30d_total": upcoming_30d_total,
            "upcoming_30d": upcoming_30d,
        },
        "snapshots": snapshots,
        "expiring_connections": expiring,
        "has_demo_data": has_demo,
        "is_haos": settings.is_haos,
    }



# ------------------------------------------------------------------
# Accounts, Categories, Rules & Transactions
# ------------------------------------------------------------------
@app.get("/api/accounts")
def list_accounts() -> list[dict[str, Any]]:
    _compute_summary_numbers()
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT a.*,
                (SELECT COUNT(*) FROM transactions t WHERE t.account_id = a.id) AS tx_count,
                (SELECT COUNT(*) FROM investment_trades it WHERE it.account_id = a.id) AS trade_count
            FROM accounts a
            ORDER BY a.account_type, a.institution, a.name
            """
        ).fetchall()
    return [dict(r) for r in rows]


class AccountMergePayload(BaseModel):
    target_account_id: int


@app.post("/api/accounts/{source_id}/merge")
def merge_accounts(source_id: int, payload: AccountMergePayload) -> dict[str, Any]:
    target_id = payload.target_account_id
    if source_id == target_id:
        raise HTTPException(status_code=400, detail="Impossible de fusionner un compte avec lui-même.")

    moved_tx = 0
    skipped_tx = 0
    moved_trades = 0
    with db.session() as conn:
        src = conn.execute("SELECT id, name FROM accounts WHERE id = ?", (source_id,)).fetchone()
        dst = conn.execute("SELECT id, name FROM accounts WHERE id = ?", (target_id,)).fetchone()
        if not src or not dst:
            raise HTTPException(status_code=404, detail="Compte source ou cible introuvable.")

        # Existing target (booking_date, amount) counts for overlap safety
        existing_keys = {
            (r["booking_date"], f"{float(r['amount']):.2f}", r["counterparty"])
            for r in conn.execute(
                "SELECT booking_date, amount, counterparty FROM transactions WHERE account_id = ?",
                (target_id,),
            ).fetchall()
        }

        src_txs = conn.execute("SELECT * FROM transactions WHERE account_id = ?", (source_id,)).fetchall()
        for t in src_txs:
            key = (t["booking_date"], f"{float(t['amount']):.2f}", t["counterparty"])
            if key in existing_keys:
                skipped_tx += 1
                continue
            new_hash = make_hash("merged", target_id, t["dedup_hash"])
            cur = conn.execute(
                "UPDATE OR IGNORE transactions SET account_id = ?, dedup_hash = ? WHERE id = ?",
                (target_id, new_hash, t["id"]),
            )
            if cur.rowcount > 0:
                moved_tx += 1
                existing_keys.add(key)
            else:
                skipped_tx += 1

        src_trades = conn.execute("SELECT id, dedup_hash FROM investment_trades WHERE account_id = ?", (source_id,)).fetchall()
        for tr in src_trades:
            new_h = make_hash("merged_tr", target_id, tr["dedup_hash"])
            cur = conn.execute(
                "UPDATE OR IGNORE investment_trades SET account_id = ?, dedup_hash = ? WHERE id = ?",
                (target_id, new_h, tr["id"]),
            )
            if cur.rowcount > 0:
                moved_trades += 1

        conn.execute("DELETE FROM accounts WHERE id = ?", (source_id,))

    MarketPriceService(db).recalculate_investment_account_balances()
    return {
        "merged": True,
        "moved_transactions": moved_tx,
        "skipped_duplicates": skipped_tx,
        "moved_trades": moved_trades,
    }


@app.post("/api/accounts")
def create_account(payload: AccountCreate) -> dict[str, Any]:
    now = utc_now_iso()
    with db.session() as conn:
        cur = conn.execute(
            """
            INSERT INTO accounts (name, institution, account_type, iban, currency, balance, balance_updated_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.name.strip(),
                payload.institution.strip(),
                payload.account_type,
                payload.iban.strip(),
                payload.currency.upper(),
                payload.balance,
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


class AccountPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    iban: str | None = Field(None, max_length=64)


@app.patch("/api/accounts/{account_id}")
def patch_account(account_id: int, payload: AccountPatch) -> dict[str, Any]:
    data = payload.model_dump(exclude_unset=True)
    with db.session() as conn:
        existing = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Compte introuvable")
        new_name = data["name"].strip() if "name" in data and data["name"] is not None else existing["name"]
        new_iban = (
            "".join(str(data["iban"] or "").split()).upper()
            if "iban" in data
            else (existing["iban"] or "")
        )
        conn.execute(
            "UPDATE accounts SET name = ?, iban = ? WHERE id = ?",
            (new_name, new_iban, account_id),
        )
        if existing["account_type"] == "loan":
            conn.execute(
                "UPDATE loans SET name = ?, loan_iban = ? WHERE account_id = ?",
                (new_name, new_iban, account_id),
            )
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if "iban" in data:
        try:
            TransactionTypeService(db).recompute_all(only_missing=False)
        except Exception as exc:
            logger.warning("Erreur recalcul tx_type après mise à jour IBAN: %s", exc)
    return dict(row)


@app.delete("/api/accounts/{account_id}")
def delete_account(account_id: int) -> dict[str, Any]:
    with db.session() as conn:
        cur = conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Compte introuvable")
    return {"deleted": True}


@app.get("/api/transactions")
def list_transactions(
    account_id: int | None = None,
    category_id: int | None = None,
    category_ids: str | None = None,
    tx_type: str | None = None,
    tx_types: str | None = None,
    month: str | None = None,
    period: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    search: str | None = None,
    direction: str | None = Query(None, pattern="^(expense|income)$"),
    fixed_filter: str = Query("all", pattern="^(all|fixed|variable)$"),
    amazon_filter: str = Query("all", pattern="^(all|amazon|amazon_matched|amazon_unmatched|non_amazon)$"),
    min_amount: float | None = Query(None, ge=0),
    max_amount: float | None = Query(None, ge=0),
    sort: str = Query("date_desc", pattern="^(date_desc|date_asc|amount_desc|amount_asc)$"),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    clauses = ["1=1"]
    params: list[Any] = []
    if account_id is not None:
        clauses.append("t.account_id = ?")
        params.append(account_id)

    parsed_cat_ids: list[int] = []
    if category_ids:
        for tok in str(category_ids).split(","):
            tok = tok.strip()
            if tok.isdigit():
                parsed_cat_ids.append(int(tok))
    elif category_id is not None:
        parsed_cat_ids.append(category_id)

    if parsed_cat_ids:
        include_null = 0 in parsed_cat_ids
        non_zero = sorted({cid for cid in parsed_cat_ids if cid > 0})
        if non_zero and include_null:
            placeholders = ",".join("?" for _ in non_zero)
            clauses.append(f"(t.category_id IN ({placeholders}) OR t.category_id IS NULL)")
            params.extend(non_zero)
        elif non_zero:
            placeholders = ",".join("?" for _ in non_zero)
            clauses.append(f"t.category_id IN ({placeholders})")
            params.extend(non_zero)
        elif include_null:
            clauses.append("t.category_id IS NULL")

    parsed_tx_types: list[str] = []
    if tx_types:
        for tok in str(tx_types).split(","):
            t_clean = tok.strip().lower()
            if t_clean in TX_TYPE_VALUES and t_clean not in parsed_tx_types:
                parsed_tx_types.append(t_clean)
    elif tx_type:
        t_clean = str(tx_type).strip().lower()
        if t_clean in TX_TYPE_VALUES:
            parsed_tx_types.append(t_clean)
    if parsed_tx_types:
        ph_t = ",".join("?" for _ in parsed_tx_types)
        clauses.append(f"t.tx_type IN ({ph_t})")
        params.extend(parsed_tx_types)

    df = (date_from or "").strip()[:10]
    dt = (date_to or "").strip()[:10]
    if len(df) == 10 and df[4] == "-" and df[7] == "-":
        clauses.append("t.booking_date >= ?")
        params.append(df)
    if len(dt) == 10 and dt[4] == "-" and dt[7] == "-":
        clauses.append("t.booking_date <= ?")
        params.append(dt)

    eff_period = (period or month or "").strip()
    if not df and not dt:
        if len(eff_period) == 4 and eff_period.isdigit():
            clauses.append("substr(t.booking_date, 1, 4) = ?")
            params.append(eff_period)
        elif len(eff_period) == 7 and eff_period[4] == "-":
            clauses.append("substr(t.booking_date, 1, 7) = ?")
            params.append(eff_period)
    if search:
        clauses.append(
            "("
            "LOWER(t.counterparty) LIKE ? OR "
            "LOWER(t.description) LIKE ? OR "
            "LOWER(COALESCE(t.notes, '')) LIKE ? OR "
            "LOWER(COALESCE(t.external_id, '')) LIKE ? OR "
            "(json_valid(t.raw_json) AND ("
            "  LOWER(COALESCE(json_extract(t.raw_json, '$.counterparty_iban'), '')) LIKE ? OR "
            "  LOWER(COALESCE(json_extract(t.raw_json, '$.mandate_id'), '')) LIKE ? OR "
            "  LOWER(COALESCE(json_extract(t.raw_json, '$.creditor_id'), '')) LIKE ? OR "
            "  LOWER(COALESCE(json_extract(t.raw_json, '$.end_to_end_id'), '')) LIKE ? OR "
            "  LOWER(COALESCE(json_extract(t.raw_json, '$.fg_buchungs_id'), '')) LIKE ? OR "
            "  LOWER(COALESCE(json_extract(t.raw_json, '$.creditor_account.iban'), '')) LIKE ? OR "
            "  LOWER(COALESCE(json_extract(t.raw_json, '$.debtor_account.iban'), '')) LIKE ?"
            "))"
            ")"
        )
        like = f"%{search.lower().strip()}%"
        params.extend([like] * 11)
    if direction == "expense":
        clauses.append("t.amount < 0")
    elif direction == "income":
        clauses.append("t.amount > 0")
    if amazon_filter != "all":
        is_amz_sql = (
            "(LOWER(t.counterparty) LIKE '%amazon%' OR LOWER(t.counterparty) LIKE '%amzn%' "
            "OR LOWER(t.description) LIKE '%amazon%' OR LOWER(t.description) LIKE '%amzn%' "
            "OR LOWER(COALESCE(t.raw_json, '')) LIKE '%\"amazon_match\"%' "
            "OR EXISTS (SELECT 1 FROM amazon_orders ao WHERE ao.matched_transaction_id = t.id))"
        )
        matched_amz_sql = (
            "(LOWER(COALESCE(t.raw_json, '')) LIKE '%\"amazon_match\"%' "
            "OR EXISTS (SELECT 1 FROM amazon_orders ao WHERE ao.matched_transaction_id = t.id))"
        )
        if amazon_filter == "amazon":
            clauses.append(is_amz_sql)
        elif amazon_filter == "amazon_matched":
            clauses.append(matched_amz_sql)
        elif amazon_filter == "amazon_unmatched":
            clauses.append(f"({is_amz_sql} AND NOT {matched_amz_sql})")
        elif amazon_filter == "non_amazon":
            clauses.append(f"(NOT {is_amz_sql})")
    if min_amount is not None:
        clauses.append("ABS(t.amount) >= ?")
        params.append(float(min_amount))
    if max_amount is not None:
        clauses.append("ABS(t.amount) <= ?")
        params.append(float(max_amount))

    order_sql = {
        "date_desc": "t.booking_date DESC, t.id DESC",
        "date_asc": "t.booking_date ASC, t.id ASC",
        "amount_desc": "ABS(t.amount) DESC, t.booking_date DESC",
        "amount_asc": "ABS(t.amount) ASC, t.booking_date DESC",
    }[sort]

    where_sql = " AND ".join(clauses)
    with db.session() as conn:
        all_rows = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT
                    t.id, t.account_id, a.name AS account_name, a.institution,
                    t.booking_date, t.value_date, t.amount, t.currency,
                    t.counterparty, t.description, COALESCE(t.notes, '') AS notes,
                    COALESCE(t.tx_type, '') AS tx_type, t.status,
                    t.category_id, COALESCE(c.name, 'Non catégorisé') AS category_name,
                    COALESCE(c.color, '#64748b') AS category_color,
                    COALESCE(c.kind, 'expense') AS category_kind
                FROM transactions t
                JOIN accounts a ON t.account_id = a.id
                LEFT JOIN categories c ON t.category_id = c.id
                WHERE {where_sql}
                ORDER BY {order_sql}
                """,
                params,
            ).fetchall()
        ]

    rec_svc = RecurringService(db)
    fixed_map = rec_svc.classify_fixed_transactions(all_rows)
    confirmed_rec_map = rec_svc.classify_fixed_transactions(all_rows, include_heuristic_income=False, active_only=True)
    for r in all_rows:
        r["is_fixed"] = r["id"] in fixed_map
        r["is_recurring_item"] = r["id"] in confirmed_rec_map
        r["recurring_name"] = confirmed_rec_map.get(r["id"]) or fixed_map.get(r["id"])

    if fixed_filter == "fixed":
        filtered_rows = [r for r in all_rows if r["is_fixed"]]
    elif fixed_filter == "variable":
        filtered_rows = [r for r in all_rows if not r["is_fixed"]]
    else:
        filtered_rows = all_rows

    total = len(filtered_rows)
    dates = [r["booking_date"] for r in filtered_rows if r.get("booking_date")]
    total_income = round(sum(float(r["amount"]) for r in filtered_rows if float(r["amount"]) > 0), 2)
    total_expenses = round(sum(abs(float(r["amount"])) for r in filtered_rows if float(r["amount"]) < 0), 2)
    net_total = round(sum(float(r["amount"]) for r in filtered_rows), 2)

    cat_agg: dict[tuple[Any, str], dict[str, Any]] = {}
    for r in filtered_rows:
        ckey = (r["category_id"], r["category_name"])
        if ckey not in cat_agg:
            cat_agg[ckey] = {
                "category_id": r["category_id"],
                "name": r["category_name"],
                "color": r["category_color"],
                "kind": r["category_kind"],
                "count": 0,
                "total_amount": 0.0,
                "total_abs": 0.0,
            }
        cat_agg[ckey]["count"] += 1
        cat_agg[ckey]["total_amount"] = round(cat_agg[ckey]["total_amount"] + float(r["amount"]), 2)
        cat_agg[ckey]["total_abs"] = round(cat_agg[ckey]["total_abs"] + abs(float(r["amount"])), 2)

    cat_list = sorted(cat_agg.values(), key=lambda x: x["total_abs"], reverse=True)
    grand_abs = sum(c["total_abs"] for c in cat_list)
    by_category = [
        {**c, "pct": round((c["total_abs"] / grand_abs) * 100.0, 1) if grand_abs > 0 else 0.0}
        for c in cat_list
    ]

    page_items = filtered_rows[offset : offset + limit]
    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "min_date": min(dates) if dates else None,
        "max_date": max(dates) if dates else None,
        "summary": {
            "total_income": total_income,
            "total_expenses": total_expenses,
            "net_total": net_total,
        },
        "by_category": by_category,
        "items": page_items,
    }


class DuplicatePreservePair(BaseModel):
    from_id: int
    to_id: int


class DuplicateDeletePayload(BaseModel):
    delete_ids: list[int]
    preserve_pairs: list[DuplicatePreservePair] = []


@app.get("/api/transactions/export.csv")
def export_transactions_csv(
    account_id: int | None = None,
    category_id: int | None = None,
    category_ids: str | None = None,
    tx_type: str | None = None,
    tx_types: str | None = None,
    month: str | None = None,
    period: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    search: str | None = None,
    direction: str | None = Query(None, pattern="^(expense|income)$"),
    fixed_filter: str = Query("all", pattern="^(all|fixed|variable)$"),
    amazon_filter: str = Query("all", pattern="^(all|amazon|amazon_matched|amazon_unmatched|non_amazon)$"),
    min_amount: float | None = Query(None, ge=0),
    max_amount: float | None = Query(None, ge=0),
    sort: str = Query("date_desc", pattern="^(date_desc|date_asc|amount_desc|amount_asc)$"),
) -> Response:
    import csv as _csv
    import io as _io

    data = list_transactions(
        account_id=account_id,
        category_id=category_id,
        category_ids=category_ids,
        tx_type=tx_type,
        tx_types=tx_types,
        month=month,
        period=period,
        date_from=date_from,
        date_to=date_to,
        search=search,
        direction=direction,
        fixed_filter=fixed_filter,
        amazon_filter=amazon_filter,
        min_amount=min_amount,
        max_amount=max_amount,
        sort=sort,
        limit=100000,
        offset=0,
    )
    items = data["items"]

    # Fetch external_id & raw_json for source column
    with db.session() as conn:
        src_map = {
            r["id"]: detect_tx_source(dict(r))
            for r in conn.execute("SELECT id, external_id, raw_json FROM transactions").fetchall()
        }

    buf = _io.StringIO()
    buf.write("\ufeff")  # UTF-8 BOM for clean Excel & Google Sheets opening
    writer = _csv.writer(buf, delimiter=";")
    writer.writerow([
        "id",
        "date",
        "compte",
        "banque",
        "tiers",
        "libelle",
        "montant",
        "devise",
        "type",
        "categorie",
        "cout_fixe",
        "abonnement",
        "note",
        "source",
    ])
    for t in items:
        bd = str(t.get("booking_date") or "")
        if len(bd) >= 10 and bd[4] == "-" and bd[7] == "-":
            bd = f"{bd[8:10]}-{bd[5:7]}-{bd[0:4]}"
        writer.writerow([
            t["id"],
            bd,
            t["account_name"],
            t["institution"],
            t["counterparty"],
            t["description"],
            f"{float(t['amount']):.2f}".replace(".", ","),
            t["currency"],
            t.get("tx_type") or "",
            t["category_name"],
            "Oui" if t.get("is_fixed") else "Non",
            t.get("recurring_name") or "",
            t.get("notes") or "",
            src_map.get(t["id"], "csv"),
        ])

    filename = f"hafinance_transactions_{datetime.now(timezone.utc).strftime('%Y%m%d')}.csv"
    return Response(
        content=buf.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.get("/api/transactions/export-anonymized.csv")
def export_transactions_anonymized_csv(
    account_id: int | None = None,
    category_id: int | None = None,
    category_ids: str | None = None,
    tx_type: str | None = None,
    tx_types: str | None = None,
    month: str | None = None,
    period: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    search: str | None = None,
    direction: str | None = Query(None, pattern="^(expense|income)$"),
    fixed_filter: str = Query("all", pattern="^(all|fixed|variable)$"),
    min_amount: float | None = Query(None, ge=0),
    max_amount: float | None = Query(None, ge=0),
) -> Response:
    """Export strictly anonymized CSV (no dates, no exact amounts, no IBAN/refs, no account names) for AI classification."""
    import csv as _csv
    import io as _io
    import json as _json

    data = list_transactions(
        account_id=account_id,
        category_id=category_id,
        category_ids=category_ids,
        tx_type=tx_type,
        tx_types=tx_types,
        month=month,
        period=period,
        date_from=date_from,
        date_to=date_to,
        search=search,
        direction=direction,
        fixed_filter=fixed_filter,
        min_amount=min_amount,
        max_amount=max_amount,
        sort="date_desc",
        limit=100000,
        offset=0,
    )
    items = data["items"]

    with db.session() as conn:
        raw_map = {
            r["id"]: r["raw_json"]
            for r in conn.execute("SELECT id, raw_json FROM transactions WHERE raw_json LIKE '%\"amazon_match\"%'").fetchall()
        }

    buf = _io.StringIO()
    buf.write("\ufeff")
    writer = _csv.writer(buf, delimiter=";")
    writer.writerow([
        "id",
        "sens",
        "tranche_montant",
        "tiers_anonyme",
        "libelle_anonyme",
        "categorie",
        "cout_fixe",
    ])
    for t in items:
        amt = float(t["amount"])
        desc_src = t["description"] or ""
        raw_j = raw_map.get(t["id"])
        if raw_j:
            try:
                amz_items = (_json.loads(raw_j).get("amazon_match") or {}).get("items") or []
                if amz_items:
                    desc_src = "Produits Amazon : " + " ; ".join(str(x) for x in amz_items[:6])
            except Exception:
                pass
        writer.writerow([
            t["id"],
            "revenu" if amt >= 0 else "depense",
            amount_bucket(amt),
            anonymize_text(t["counterparty"] or ""),
            anonymize_text(desc_src),
            t["category_name"],
            "Oui" if t.get("is_fixed") else "Non",
        ])

    filename = f"hafinance_anonyme_ia_{datetime.now(timezone.utc).strftime('%Y%m%d')}.csv"
    return Response(
        content=buf.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


_CATEGORY_COLOR_PALETTE: list[str] = [
    "#f97316", "#6366f1", "#10b981", "#ec4899", "#0ea5e9", "#eab308",
    "#14b8a6", "#a855f7", "#ef4444", "#3b82f6", "#fb7185", "#8b5cf6",
    "#22c55e", "#f59e0b", "#d946ef", "#06b6d4", "#84cc16", "#f43f5e",
    "#38bdf8", "#2dd4bf", "#fb923c", "#dc2626", "#64748b", "#78716c",
]

_CATEGORY_META_HINTS: list[tuple[tuple[str, ...], str, str]] = [
    (("virement", "transfer"), "transfer", "#94a3b8"),
    (("épargne", "epargne", "invest", "bourse", "etf"), "investment", "#22c55e"),
    (("salaire",), "income", "#10b981"),
    (("allocation", "kindergeld"), "income", "#34d399"),
    (("participation", "foyer"), "income", "#06b6d4"),
    (("dividende", "intérêt", "interet"), "income", "#84cc16"),
    (("remboursement", "retour"), "income", "#38bdf8"),
    (("revenu",), "income", "#10b981"),
    (("logement", "crédit", "credit", "loyer", "immo"), "expense", "#6366f1"),
    (("énergie", "energie", "charge", "eau"), "expense", "#f59e0b"),
    (("course", "aliment", "supermarch"), "expense", "#f97316"),
    (("drogerie", "hygiène", "hygiene", "beauté", "beaute"), "expense", "#ec4899"),
    (("bricolage", "jardin", "maison", "meuble"), "expense", "#a855f7"),
    (("enfant", "scolar", "crèche", "creche", "école", "ecole"), "expense", "#0ea5e9"),
    (("santé", "sante", "pharma", "médecin", "medecin"), "expense", "#ef4444"),
    (("assurance",), "expense", "#8b5cf6"),
    (("auto", "voiture", "carburant", "transport", "mobilit"), "expense", "#eab308"),
    (("voyage", "vacance", "tourisme"), "expense", "#14b8a6"),
    (("restaurant", "sortie", "bar", "café", "cafe"), "expense", "#fb7185"),
    (("travail", "professionnel", "cantine"), "expense", "#64748b"),
    (("sport", "loisir", "culture", "fitness"), "expense", "#2dd4bf"),
    (("vêtement", "vetement", "mode", "chaussure"), "expense", "#d946ef"),
    (("tech", "télécom", "telecom", "logiciel", "internet", "abonnement"), "expense", "#3b82f6"),
    (("shopping", "divers", "cadeau"), "expense", "#fb923c"),
    (("espèce", "espece", "retrait", "cash"), "expense", "#a3a3a3"),
    (("impôt", "impot", "taxe"), "expense", "#dc2626"),
    (("bancaire", "banque"), "expense", "#78716c"),
    (("don", "association"), "expense", "#f43f5e"),
]


def _infer_category_meta(name: str, used_colors: set[str]) -> tuple[str, str]:
    low = (name or "").strip().lower()
    inferred_kind = "expense"
    preferred_color: str | None = None
    for keywords, kind, color in _CATEGORY_META_HINTS:
        if any(k in low for k in keywords):
            inferred_kind = kind
            preferred_color = color
            break
    if preferred_color and preferred_color.lower() not in used_colors:
        return inferred_kind, preferred_color
    for col in _CATEGORY_COLOR_PALETTE:
        if col.lower() not in used_colors:
            return inferred_kind, col
    return inferred_kind, preferred_color or _CATEGORY_COLOR_PALETTE[len(used_colors) % len(_CATEGORY_COLOR_PALETTE)]


def _process_categories_csv_bytes(raw: bytes) -> dict[str, int]:
    import csv as _csv
    import io as _io
    from app.importers.sg_cto import _decode_bytes, _normalize_header

    text = _decode_bytes(raw)
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        return {"updated": 0, "created_categories": 0, "unchanged": 0, "total_rows": 0}
    sample = "\n".join(lines[:10])
    delimiter = ";" if sample.count(";") >= sample.count(",") else ","
    reader = _csv.DictReader(_io.StringIO("\n".join(lines)), delimiter=delimiter)

    updated = 0
    unchanged = 0
    created_categories = 0
    total_rows = 0

    with db.session() as conn:
        existing_cats = conn.execute("SELECT id, name, kind, color FROM categories").fetchall()
        cat_by_lower = {r["name"].strip().lower(): r["id"] for r in existing_cats}
        used_colors = {(r["color"] or "").strip().lower() for r in existing_cats if r["color"]}
        tx_cat_map = {
            r["id"]: r["category_id"]
            for r in conn.execute("SELECT id, category_id FROM transactions").fetchall()
        }

        for row in reader:
            norm = {_normalize_header(k): (v or "").strip() for k, v in row.items() if k}
            raw_id = norm.get("id", "")
            raw_cat = norm.get("categorie") or norm.get("category") or norm.get("category_name") or ""
            if not raw_id.isdigit() or not raw_cat:
                continue
            total_rows += 1
            tx_id = int(raw_id)
            if tx_id not in tx_cat_map:
                continue
            cat_key = raw_cat.strip().lower()
            if cat_key not in cat_by_lower:
                inferred_kind, inferred_color = _infer_category_meta(raw_cat.strip(), used_colors)
                csv_kind = (norm.get("type") or norm.get("kind") or "").lower()
                if csv_kind in ("expense", "income", "transfer", "investment"):
                    inferred_kind = csv_kind
                csv_color = norm.get("couleur") or norm.get("color") or ""
                if csv_color.startswith("#") and len(csv_color) in (4, 7):
                    inferred_color = csv_color
                c = conn.execute(
                    "INSERT INTO categories (name, kind, color, icon) VALUES (?, ?, ?, 'tag')",
                    (raw_cat.strip(), inferred_kind, inferred_color),
                )
                cat_by_lower[cat_key] = int(c.lastrowid)
                used_colors.add(inferred_color.lower())
                created_categories += 1
            new_cat_id = cat_by_lower[cat_key]
            if tx_cat_map[tx_id] == new_cat_id:
                unchanged += 1
            else:
                conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?", (new_cat_id, tx_id))
                tx_cat_map[tx_id] = new_cat_id
                updated += 1

    db.log_sync_run(
        source="categories_csv",
        status="success",
        items_imported=updated,
        items_skipped=unchanged,
        message=f"{updated} catégorie(s) mise(s) à jour depuis CSV ({created_categories} créée(s)).",
    )
    return {
        "updated": updated,
        "created_categories": created_categories,
        "unchanged": unchanged,
        "total_rows": total_rows,
    }


@app.post("/api/transactions/import-categories-csv")
async def import_categories_csv(file: UploadFile = File(...)) -> dict[str, int]:
    return _process_categories_csv_bytes(await file.read())


@app.get("/api/transactions/duplicates")
def list_duplicate_transactions(include_same_source: bool = Query(False)) -> dict[str, Any]:
    return DuplicateService(db).find_duplicates(include_same_source=include_same_source)


class DuplicateDismissPayload(BaseModel):
    group_keys: list[str]


@app.post("/api/transactions/duplicates/delete")
def delete_duplicate_transactions(payload: DuplicateDeletePayload) -> dict[str, int]:
    return DuplicateService(db).delete_duplicates(
        delete_ids=payload.delete_ids,
        preserve_pairs=[p.model_dump() for p in payload.preserve_pairs],
    )


@app.post("/api/transactions/duplicates/dismiss")
def dismiss_duplicate_groups(payload: DuplicateDismissPayload) -> dict[str, int]:
    return {"dismissed": DuplicateService(db).dismiss_groups(payload.group_keys)}


@app.post("/api/transactions/duplicates/restore")
def restore_duplicate_groups() -> dict[str, int]:
    return {"restored": DuplicateService(db).restore_dismissed()}


@app.post("/api/transactions/bulk-category")
def bulk_update_transaction_category(payload: TransactionBulkCategoryPayload) -> dict[str, Any]:
    tx_ids = sorted({int(i) for i in payload.tx_ids if int(i) > 0})
    if not tx_ids:
        raise HTTPException(status_code=400, detail="Aucune opération sélectionnée.")
    with db.session() as conn:
        cat = conn.execute("SELECT id, name FROM categories WHERE id = ?", (payload.category_id,)).fetchone()
        if not cat:
            raise HTTPException(status_code=404, detail="Catégorie introuvable.")
        placeholders = ",".join("?" for _ in tx_ids)
        cur = conn.execute(
            f"UPDATE transactions SET category_id = ? WHERE id IN ({placeholders})",
            [payload.category_id, *tx_ids],
        )
    return {"updated": cur.rowcount, "category_id": payload.category_id, "category_name": cat["name"]}


@app.get("/api/transactions/{tx_id}")
def get_transaction_detail(tx_id: int) -> dict[str, Any]:
    with db.session() as conn:
        row = conn.execute(
            """
            SELECT
                t.id, t.account_id, a.name AS account_name, a.institution,
                a.iban AS account_iban, a.account_type,
                t.external_id, t.dedup_hash, t.booking_date, t.value_date,
                t.amount, t.currency, t.counterparty, t.description,
                COALESCE(t.notes, '') AS notes,
                COALESCE(t.tx_type, '') AS tx_type,
                t.status, t.is_demo, t.raw_json, t.created_at,
                t.category_id, COALESCE(c.name, 'Non catégorisé') AS category_name,
                COALESCE(c.color, '#64748b') AS category_color,
                COALESCE(c.kind, 'expense') AS category_kind
            FROM transactions t
            JOIN accounts a ON t.account_id = a.id
            LEFT JOIN categories c ON t.category_id = c.id
            WHERE t.id = ?
            """,
            (tx_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Transaction introuvable")

    tx = dict(row)
    tx["source"] = detect_tx_source(tx)

    fixed_map = RecurringService(db).classify_fixed_transactions([tx])
    tx["is_fixed"] = tx["id"] in fixed_map
    tx["recurring_name"] = fixed_map.get(tx["id"])

    raw_data: Any = None
    amazon_match: dict[str, Any] | None = None
    if tx.get("raw_json"):
        try:
            raw_data = json.loads(tx["raw_json"])
            if isinstance(raw_data, dict) and isinstance(raw_data.get("amazon_match"), dict):
                amazon_match = raw_data["amazon_match"]
        except Exception:
            raw_data = tx["raw_json"]

    # Extract structured counterparty account (recipient for expenses, sender for incomes)
    import re as _re

    is_expense = float(tx.get("amount") or 0.0) < 0
    own_iban_clean = "".join(str(tx.get("account_iban") or "").split()).upper()
    cp_name = str(tx.get("counterparty") or "").strip()
    cp_iban = ""
    cp_bic = ""

    if isinstance(raw_data, dict):
        primary_party_key = "creditor" if is_expense else "debtor"
        primary_acc_key = "creditor_account" if is_expense else "debtor_account"
        primary_agent_key = "creditor_agent" if is_expense else "debtor_agent"
        alt_party_key = "debtor" if is_expense else "creditor"
        alt_acc_key = "debtor_account" if is_expense else "creditor_account"
        alt_agent_key = "debtor_agent" if is_expense else "creditor_agent"

        def _extract_eb_side(p_key: str, a_key: str, ag_key: str) -> tuple[str, str, str]:
            p = raw_data.get(p_key) or {}
            a = raw_data.get(a_key) or {}
            ag = raw_data.get(ag_key) or {}
            p_name = str(p.get("name") or "").strip() if isinstance(p, dict) else ""
            a_iban = ""
            if isinstance(a, dict):
                a_iban = str(a.get("iban") or a.get("bban") or a.get("other") or "").strip()
                if isinstance(a.get("other"), dict):
                    a_iban = str(a.get("other", {}).get("identification") or "").strip()
            a_bic = str(ag.get("bic_fi") or ag.get("bic") or "").strip() if isinstance(ag, dict) else ""
            return p_name, "".join(a_iban.split()).upper(), a_bic.upper()

        p_name, p_iban, p_bic = _extract_eb_side(primary_party_key, primary_acc_key, primary_agent_key)
        if p_name and not cp_name:
            cp_name = p_name
        if p_iban and p_iban != own_iban_clean:
            cp_iban = p_iban
            cp_bic = p_bic
        else:
            a_name, a_iban, a_bic = _extract_eb_side(alt_party_key, alt_acc_key, alt_agent_key)
            if a_iban and a_iban != own_iban_clean:
                cp_iban = a_iban
                cp_bic = a_bic
                if a_name and not cp_name:
                    cp_name = a_name

        if not cp_iban:
            for k in ("counterparty_iban", "iban_gegenkonto", "gegenkonto_iban", "iban_beguenstigter", "iban_auftraggeber"):
                v = "".join(str(raw_data.get(k) or "").split()).upper()
                if v and v != own_iban_clean:
                    cp_iban = v
                    break
        if not cp_bic:
            for k in ("counterparty_bic", "bic_gegenkonto", "bic"):
                v = str(raw_data.get(k) or "").strip().upper()
                if v:
                    cp_bic = v
                    break

    # Fallback: scan description for an IBAN different from own account IBAN
    if not cp_iban and tx.get("description"):
        for m in _re.finditer(r"\b([A-Z]{2}\d{2}[A-Z0-9]{11,30})\b", str(tx["description"]).upper().replace(" ", "")):
            cand = m.group(1)
            if cand != own_iban_clean:
                cp_iban = cand
                break

    matched_account_id: int | None = None
    matched_account_name: str | None = None
    matched_institution: str | None = None

    with db.session() as conn:
        all_accs = conn.execute("SELECT id, name, institution, iban FROM accounts").fetchall()
        if cp_iban:
            for a in all_accs:
                a_iban = "".join(str(a["iban"] or "").split()).upper()
                if a_iban and a_iban == cp_iban:
                    matched_account_id = int(a["id"])
                    matched_account_name = a["name"]
                    matched_institution = a["institution"]
                    break
        # Fallback for internal transfers without IBAN: find exact opposite transaction on another own account within ±3 days
        if matched_account_id is None and tx.get("booking_date") and float(tx.get("amount") or 0.0) != 0.0:
            opp = conn.execute(
                """
                SELECT a.id, a.name, a.institution, a.iban
                FROM transactions t2
                JOIN accounts a ON t2.account_id = a.id
                WHERE t2.account_id != ?
                  AND ABS(t2.amount + ?) < 0.01
                  AND ABS(julianday(t2.booking_date) - julianday(?)) <= 3
                ORDER BY ABS(julianday(t2.booking_date) - julianday(?)) ASC
                LIMIT 1
                """,
                (tx["account_id"], float(tx["amount"]), tx["booking_date"], tx["booking_date"]),
            ).fetchone()
            if opp:
                matched_account_id = int(opp["id"])
                matched_account_name = opp["name"]
                matched_institution = opp["institution"]
                if not cp_iban and opp["iban"]:
                    cp_iban = "".join(str(opp["iban"]).split()).upper()

    tx["counterparty_account"] = {
        "role": "recipient" if is_expense else "sender",
        "name": cp_name,
        "iban": cp_iban or None,
        "bic": cp_bic or None,
        "matched_account_id": matched_account_id,
        "matched_account_name": matched_account_name,
        "matched_institution": matched_institution,
    }

    # Extract unified SEPA references (Mandatsreferenz, Gläubiger-ID, E-Ref, Finanzguru Buchungs-ID)
    # across both Finanzguru XLSX imports and Enable Banking (PSD2 / ISO 20022) transactions
    sepa_mandate = ""
    sepa_creditor_id = ""
    sepa_end_to_end = ""
    fg_buchungs_id = ""

    remit_blob = str(tx.get("description") or "")
    if isinstance(raw_data, dict):
        sepa_mandate = str(
            raw_data.get("mandate_id")
            or raw_data.get("mandatsreferenz")
            or (raw_data.get("creditor") or {}).get("mandate_id")
            or ""
        ).strip()
        sepa_creditor_id = str(
            raw_data.get("creditor_id")
            or raw_data.get("glaeubiger_id")
            or (raw_data.get("creditor") or {}).get("creditor_id")
            or ((raw_data.get("creditor") or {}).get("organisation_id") or {}).get("identification")
            or ""
        ).strip().upper()
        sepa_end_to_end = str(
            raw_data.get("end_to_end_id")
            or raw_data.get("e_ref")
            or raw_data.get("reference_number")
            or ""
        ).strip()
        fg_buchungs_id = str(raw_data.get("fg_buchungs_id") or raw_data.get("buchungs_id") or "").strip()

        raw_remit = raw_data.get("remittance_information")
        if isinstance(raw_remit, list):
            remit_blob = " ".join([remit_blob, *[str(x) for x in raw_remit if x]])
        elif isinstance(raw_remit, str):
            remit_blob = f"{remit_blob} {raw_remit}"

    if not sepa_mandate and remit_blob:
        m_mref = _re.search(r"(?:MREF\+|Mandatsreferenz\s*[:=]?\s*)([A-Za-z0-9./:+_-]{3,50})", remit_blob, _re.IGNORECASE)
        if m_mref:
            sepa_mandate = m_mref.group(1).strip()
    if not sepa_creditor_id and remit_blob:
        m_cred = _re.search(r"(?:CRED\+|Gl(?:ä|ae|a)ubiger-?ID\s*[:=]?\s*)([A-Z]{2}\d{2}[A-Za-z0-9]{3}[A-Za-z0-9]{1,28})", remit_blob, _re.IGNORECASE)
        if m_cred:
            sepa_creditor_id = m_cred.group(1).strip().upper()
    if not sepa_end_to_end and remit_blob:
        m_eref = _re.search(r"(?:EREF\+|E-Ref\s*[:=]?\s*)([A-Za-z0-9./:+_-]{3,50})", remit_blob, _re.IGNORECASE)
        if m_eref:
            sepa_end_to_end = m_eref.group(1).strip()

    tx["sepa_references"] = {
        "mandate_id": sepa_mandate or None,
        "creditor_id": sepa_creditor_id or None,
        "end_to_end_id": sepa_end_to_end or None,
        "fg_buchungs_id": fg_buchungs_id or None,
    }
    tx["raw_data"] = raw_data

    # Enrich amazon_match with direct product & order links (using ASIN from amazon_orders if available, else Amazon search link)
    from app.importers.amazon_csv import (
        AMAZON_ORDER_ID_RE,
        build_amazon_order_url,
        build_amazon_product_url,
        normalize_amazon_website,
    )

    with db.session() as conn:
        linked_amz = [
            dict(r)
            for r in conn.execute(
                "SELECT order_id, order_date, product_name, COALESCE(asin, '') AS asin, COALESCE(website, 'amazon.de') AS website, item_total "
                "FROM amazon_orders WHERE matched_transaction_id = ? ORDER BY id ASC",
                (tx_id,),
            ).fetchall()
        ]

    if linked_amz:
        base_amz = dict(amazon_match) if isinstance(amazon_match, dict) else {}
        website = normalize_amazon_website(linked_amz[0].get("website") or base_amz.get("website"))
        oid = linked_amz[0].get("order_id") or base_amz.get("order_id")
        base_amz["order_id"] = oid
        base_amz["order_date"] = linked_amz[0].get("order_date") or base_amz.get("order_date")
        base_amz["website"] = website
        base_amz["order_url"] = build_amazon_order_url(oid, website)
        base_amz["items"] = [it["product_name"] for it in linked_amz]
        base_amz["item_links"] = [
            {
                "name": it["product_name"],
                "asin": (it.get("asin") or "").strip().upper() or None,
                "url": build_amazon_product_url(it["product_name"], it.get("asin"), website),
                "is_direct": bool((it.get("asin") or "").strip()),
            }
            for it in linked_amz
        ]
        amazon_match = base_amz
    elif isinstance(amazon_match, dict):
        base_amz = dict(amazon_match)
        website = normalize_amazon_website(base_amz.get("website"))
        base_amz["website"] = website
        base_amz["order_url"] = build_amazon_order_url(base_amz.get("order_id"), website)
        raw_details = base_amz.get("item_details") if isinstance(base_amz.get("item_details"), list) else None
        if raw_details:
            base_amz["item_links"] = [
                {
                    "name": d.get("name", ""),
                    "asin": d.get("asin") or None,
                    "url": d.get("url") or build_amazon_product_url(d.get("name", ""), d.get("asin"), website),
                    "is_direct": bool(d.get("asin")),
                }
                for d in raw_details
                if d.get("name")
            ]
        elif isinstance(base_amz.get("items"), list):
            base_amz["item_links"] = [
                {
                    "name": str(nm),
                    "asin": None,
                    "url": build_amazon_product_url(str(nm), None, website),
                    "is_direct": False,
                }
                for nm in base_amz["items"]
                if nm
            ]
        amazon_match = base_amz
    else:
        # Even without CSV reconciliation, detect Amazon order ID inside bank description for a 1-click order link
        hay = f"{tx.get('counterparty') or ''} {tx.get('description') or ''}"
        if "amazon" in hay.lower() or "amzn" in hay.lower():
            m_oid = AMAZON_ORDER_ID_RE.search(hay)
            if m_oid:
                oid = m_oid.group(1)
                amazon_match = {
                    "order_id": oid,
                    "website": "amazon.de",
                    "order_url": build_amazon_order_url(oid, "amazon.de"),
                    "items": [],
                    "item_links": [],
                }

    tx["amazon_match"] = amazon_match
    matching_rules = CategorizerService(db).find_matching_rules_for_tx(tx)
    tx["matching_rule"] = matching_rules[0] if matching_rules else None
    tx["matching_rules"] = matching_rules
    tx.pop("raw_json", None)
    return tx


@app.patch("/api/transactions/{tx_id}")
def update_transaction_category(tx_id: int, payload: TransactionCategoryPatch) -> dict[str, Any]:
    updates: list[str] = []
    params: list[Any] = []
    if payload.category_id is not None:
        updates.append("category_id = ?")
        params.append(payload.category_id)
    if payload.notes is not None:
        updates.append("notes = ?")
        params.append(payload.notes.strip())
    if not updates:
        raise HTTPException(status_code=400, detail="Aucun champ à mettre à jour.")
    params.append(tx_id)
    with db.session() as conn:
        cur = conn.execute(
            f"UPDATE transactions SET {', '.join(updates)} WHERE id = ?",
            params,
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Transaction introuvable")
        row = conn.execute("SELECT id, category_id, COALESCE(notes, '') AS notes FROM transactions WHERE id = ?", (tx_id,)).fetchone()
    return {"updated": True, "id": row["id"], "category_id": row["category_id"], "notes": row["notes"]}


@app.get("/api/categories")
def list_categories() -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT c.*, (SELECT COUNT(*) FROM transactions t WHERE t.category_id = c.id) AS tx_count
            FROM categories c
            ORDER BY c.kind, c.name
            """
        ).fetchall()
    return [dict(r) for r in rows]


class CategoryPatch(BaseModel):
    name: str | None = None
    kind: str | None = Field(None, pattern="^(expense|income|transfer|investment)$")
    color: str | None = None


class CategoryMergePayload(BaseModel):
    target_category_id: int


@app.patch("/api/categories/{category_id}")
def patch_category(category_id: int, payload: CategoryPatch) -> dict[str, Any]:
    with db.session() as conn:
        row = conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Catégorie introuvable")
        if row["name"] == "Non catégorisé" and payload.name and payload.name.strip() != "Non catégorisé":
            raise HTTPException(status_code=400, detail="Impossible de renommer 'Non catégorisé'.")
        new_name = payload.name.strip() if payload.name else row["name"]
        new_kind = payload.kind if payload.kind else row["kind"]
        new_color = payload.color.strip() if payload.color else row["color"]
        try:
            conn.execute(
                "UPDATE categories SET name = ?, kind = ?, color = ? WHERE id = ?",
                (new_name, new_kind, new_color, category_id),
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Nom déjà utilisé ou invalide : {exc}") from exc
        updated = conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
    return dict(updated)


@app.post("/api/categories/{source_id}/merge")
def merge_categories(source_id: int, payload: CategoryMergePayload) -> dict[str, Any]:
    target_id = payload.target_category_id
    if source_id == target_id:
        raise HTTPException(status_code=400, detail="Impossible de fusionner une catégorie avec elle-même.")
    with db.session() as conn:
        src = conn.execute("SELECT * FROM categories WHERE id = ?", (source_id,)).fetchone()
        dst = conn.execute("SELECT * FROM categories WHERE id = ?", (target_id,)).fetchone()
        if not src or not dst:
            raise HTTPException(status_code=404, detail="Catégorie source ou cible introuvable.")
        if src["name"] == "Non catégorisé":
            raise HTTPException(status_code=400, detail="Impossible de fusionner 'Non catégorisé' comme source.")
        tx_moved = conn.execute(
            "UPDATE transactions SET category_id = ? WHERE category_id = ?", (target_id, source_id)
        ).rowcount
        rules_moved = conn.execute(
            "UPDATE categorization_rules SET category_id = ? WHERE category_id = ?", (target_id, source_id)
        ).rowcount
        rec_moved = conn.execute(
            "UPDATE recurring_items SET category_id = ? WHERE category_id = ?", (target_id, source_id)
        ).rowcount
        conn.execute("DELETE FROM categories WHERE id = ?", (source_id,))
    return {
        "merged": True,
        "moved_transactions": tx_moved,
        "moved_rules": rules_moved,
        "moved_recurring": rec_moved,
    }


@app.post("/api/categories")
def create_category(payload: CategoryCreate) -> dict[str, Any]:
    with db.session() as conn:
        try:
            cur = conn.execute(
                "INSERT INTO categories (name, kind, color, icon) VALUES (?, ?, ?, 'tag')",
                (payload.name.strip(), payload.kind, payload.color.strip() or "#3b82f6"),
            )
            row = conn.execute("SELECT * FROM categories WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Impossible de créer la catégorie : {exc}") from exc


@app.post("/api/categories/bulk")
def create_categories_bulk(payload: CategoryBulkCreate) -> dict[str, int]:
    created = 0
    with db.session() as conn:
        for cat in payload.categories:
            cur = conn.execute(
                "INSERT OR IGNORE INTO categories (name, kind, color, icon) VALUES (?, ?, ?, 'tag')",
                (cat.name.strip(), cat.kind, cat.color.strip() or "#3b82f6"),
            )
            created += cur.rowcount
    return {"created": created}


@app.post("/api/categories/cleanup-empty")
def cleanup_empty_categories() -> dict[str, Any]:
    """Delete categories with 0 transactions (keeping 'Non catégorisé')."""
    with db.session() as conn:
        empty_rows = conn.execute(
            """
            SELECT c.id, c.name
            FROM categories c
            WHERE c.name != 'Non catégorisé'
              AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.category_id = c.id)
            ORDER BY c.name
            """
        ).fetchall()
        deleted_names = [r["name"] for r in empty_rows]
        for r in empty_rows:
            conn.execute("DELETE FROM categories WHERE id = ?", (r["id"],))
    return {"deleted": len(deleted_names), "deleted_names": deleted_names}


@app.post("/api/categories/harmonize-colors")
def harmonize_category_colors() -> dict[str, Any]:
    """Assign distinct curated colors and inferred kinds to all categories."""
    updated = 0
    with db.session() as conn:
        rows = conn.execute("SELECT id, name, kind, color FROM categories ORDER BY id ASC").fetchall()
        used_colors: set[str] = set()
        for r in rows:
            if r["name"] == "Non catégorisé":
                used_colors.add("#475569")
                continue
            new_kind, new_color = _infer_category_meta(r["name"], used_colors)
            used_colors.add(new_color.lower())
            if r["color"] != new_color or r["kind"] != new_kind:
                conn.execute(
                    "UPDATE categories SET color = ?, kind = ? WHERE id = ?",
                    (new_color, new_kind, r["id"]),
                )
                updated += 1
    return {"updated": updated}


@app.delete("/api/categories/{category_id}")
def delete_category(category_id: int) -> dict[str, Any]:
    with db.session() as conn:
        row = conn.execute("SELECT id, name FROM categories WHERE id = ?", (category_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Catégorie introuvable")
        if row["name"] == "Non catégorisé":
            raise HTTPException(status_code=400, detail="Impossible de supprimer la catégorie par défaut 'Non catégorisé'.")
        uncat = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()
        if uncat:
            conn.execute("UPDATE transactions SET category_id = ? WHERE category_id = ?", (uncat["id"], category_id))
        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
    return {"deleted": True}


# ------------------------------------------------------------------

@app.get("/api/rules")
def list_rules() -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT r.*, c.name AS category_name, c.color AS category_color
            FROM categorization_rules r
            JOIN categories c ON r.category_id = c.id
            ORDER BY r.priority ASC, r.id ASC
            """
        ).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/rules")
def create_rule(payload: RuleCreate) -> dict[str, Any]:
    clean_pattern = payload.pattern.strip()
    creditor_iban = _normalize_rule_iban_list(payload.creditor_iban, "IBAN créditeur")
    debtor_iban = _normalize_rule_iban_list(payload.debtor_iban, "IBAN débiteur")
    tx_type = _normalize_rule_tx_type(payload.tx_type)
    _validate_rule_conditions(
        clean_pattern, payload.is_regex, payload.amount_min, payload.amount_max, creditor_iban, debtor_iban, tx_type
    )
    with db.session() as conn:
        cur = conn.execute(
            """
            INSERT INTO categorization_rules
                (name, pattern, match_field, category_id, priority, is_regex, enabled,
                 direction, amount_min, amount_max, creditor_iban, debtor_iban, tx_type)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.name.strip(),
                clean_pattern,
                payload.match_field,
                payload.category_id,
                payload.priority,
                1 if payload.is_regex else 0,
                payload.direction,
                payload.amount_min,
                payload.amount_max,
                creditor_iban,
                debtor_iban,
                tx_type,
            ),
        )
        row = conn.execute("SELECT * FROM categorization_rules WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


class RulePatch(BaseModel):
    name: str | None = None
    pattern: str | None = None
    category_id: int | None = None
    match_field: str | None = None
    priority: int | None = None
    is_regex: bool | None = None
    enabled: bool | None = None
    direction: str | None = Field(None, pattern="^(any|debit|credit)$")
    amount_min: float | None = Field(None, ge=0)
    amount_max: float | None = Field(None, ge=0)
    creditor_iban: str | None = None
    debtor_iban: str | None = None
    tx_type: str | None = None


@app.patch("/api/rules/{rule_id}")
def update_rule(rule_id: int, payload: RulePatch) -> dict[str, Any]:
    with db.session() as conn:
        existing = conn.execute("SELECT * FROM categorization_rules WHERE id = ?", (rule_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Règle introuvable.")
        sent = payload.model_fields_set

        next_name = existing["name"] if payload.name is None else payload.name.strip()
        if not next_name:
            raise HTTPException(status_code=400, detail="Le nom de la règle ne peut pas être vide.")

        next_pattern = (existing["pattern"] or "") if payload.pattern is None else payload.pattern.strip()
        next_is_regex = bool(existing["is_regex"]) if payload.is_regex is None else bool(payload.is_regex)
        next_direction = (existing["direction"] or "any") if payload.direction is None else payload.direction
        next_amount_min = payload.amount_min if "amount_min" in sent else existing["amount_min"]
        next_amount_max = payload.amount_max if "amount_max" in sent else existing["amount_max"]
        next_creditor = (
            _normalize_rule_iban_list(payload.creditor_iban, "IBAN créditeur")
            if payload.creditor_iban is not None
            else (existing["creditor_iban"] or "")
        )
        next_debtor = (
            _normalize_rule_iban_list(payload.debtor_iban, "IBAN débiteur")
            if payload.debtor_iban is not None
            else (existing["debtor_iban"] or "")
        )
        next_tx_type = (
            _normalize_rule_tx_type(payload.tx_type)
            if payload.tx_type is not None
            else (existing["tx_type"] or "")
        )
        _validate_rule_conditions(
            next_pattern, next_is_regex, next_amount_min, next_amount_max, next_creditor, next_debtor, next_tx_type
        )

        next_cat_id = existing["category_id"] if payload.category_id is None else int(payload.category_id)
        cat_row = conn.execute("SELECT id FROM categories WHERE id = ?", (next_cat_id,)).fetchone()
        if not cat_row:
            raise HTTPException(status_code=400, detail="Catégorie introuvable.")

        next_match_field = existing["match_field"] if payload.match_field is None else payload.match_field
        if next_match_field not in ("any", "counterparty", "description"):
            raise HTTPException(status_code=400, detail="Champ de correspondance invalide.")

        next_priority = existing["priority"] if payload.priority is None else int(payload.priority)
        next_enabled = int(existing["enabled"]) if payload.enabled is None else (1 if payload.enabled else 0)

        conn.execute(
            """
            UPDATE categorization_rules
            SET name = ?, pattern = ?, match_field = ?, category_id = ?, priority = ?, is_regex = ?, enabled = ?,
                direction = ?, amount_min = ?, amount_max = ?, creditor_iban = ?, debtor_iban = ?, tx_type = ?
            WHERE id = ?
            """,
            (
                next_name,
                next_pattern,
                next_match_field,
                next_cat_id,
                next_priority,
                1 if next_is_regex else 0,
                next_enabled,
                next_direction,
                next_amount_min,
                next_amount_max,
                next_creditor,
                next_debtor,
                next_tx_type,
                rule_id,
            ),
        )
        row = conn.execute(
            """
            SELECT r.*, c.name AS category_name, c.color AS category_color
            FROM categorization_rules r
            JOIN categories c ON r.category_id = c.id
            WHERE r.id = ?
            """,
            (rule_id,),
        ).fetchone()
    return dict(row)


@app.delete("/api/rules/{rule_id}")
def delete_rule(rule_id: int) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("DELETE FROM categorization_rules WHERE id = ?", (rule_id,))
    return {"deleted": True}


class RulePreviewPayload(BaseModel):
    pattern: str = ""
    match_field: str = Field("any", pattern="^(any|counterparty|description)$")
    category_id: int | None = None
    is_regex: bool = False
    direction: str = Field("any", pattern="^(any|debit|credit)$")
    amount_min: float | None = Field(None, ge=0)
    amount_max: float | None = Field(None, ge=0)
    creditor_iban: str = ""
    debtor_iban: str = ""
    tx_type: str = ""
    limit: int = Field(100, ge=1, le=500)


@app.post("/api/rules/preview")
def preview_rule(payload: RulePreviewPayload) -> dict[str, Any]:
    clean_pattern = payload.pattern.strip()
    creditor_iban = _normalize_rule_iban_list(payload.creditor_iban, "IBAN créditeur")
    debtor_iban = _normalize_rule_iban_list(payload.debtor_iban, "IBAN débiteur")
    tx_type = _normalize_rule_tx_type(payload.tx_type)
    _validate_rule_conditions(
        clean_pattern, payload.is_regex, payload.amount_min, payload.amount_max, creditor_iban, debtor_iban, tx_type
    )
    rule_dict = {
        "pattern": clean_pattern,
        "match_field": payload.match_field,
        "category_id": payload.category_id,
        "is_regex": 1 if payload.is_regex else 0,
        "direction": payload.direction,
        "amount_min": payload.amount_min,
        "amount_max": payload.amount_max,
        "creditor_iban": creditor_iban,
        "debtor_iban": debtor_iban,
        "tx_type": tx_type,
    }
    return CategorizerService(db).preview_rule(rule_dict, limit=payload.limit)


@app.post("/api/rules/{rule_id}/apply")
def apply_single_rule(rule_id: int, only_uncategorized: bool = False) -> dict[str, Any]:
    updated = CategorizerService(db).apply_single_rule(rule_id, only_uncategorized=only_uncategorized)
    return {"updated": updated}


@app.post("/api/rules/apply")
def apply_rules(only_uncategorized: bool = True) -> dict[str, Any]:
    updated = CategorizerService(db).recategorize_all(only_uncategorized=only_uncategorized)
    return {"updated": updated}


@app.post("/api/transactions/recompute-types")
def recompute_transaction_types() -> dict[str, Any]:
    """Recompute automatic system `tx_type` for all transactions without modifying user categories."""
    return TransactionTypeService(db).recompute_all(only_missing=False)


@app.post("/api/rules/detect-account-transfers")
def detect_account_transfers(only_uncategorized: bool = False) -> dict[str, Any]:
    """Recompute automatic system `tx_type` across all transactions (categories stay untouched)."""
    return TransactionTypeService(db).recompute_all(only_missing=only_uncategorized)


@app.post("/api/rules/learn-from-history")
def learn_rules_from_history(min_occurrences: int = Query(2, ge=2, le=20)) -> dict[str, Any]:
    """Generate/update high-priority local counterparty rules from consistent categorized history."""
    import re as _re
    from collections import Counter as _Counter, defaultdict as _dd

    generic_skip = {
        "amazon", "amzn", "paypal", "ebay", "sumup", "payone", "ing", "dkb", "dkb ag",
        "abrechnung", "abbuchung", "visa", "girocard", "lastschrift", "ueberweisung",
        "amazon payments europe s.c.a.", "amazon eu s.a r.l., niederlassung deutschland",
        "paypal europe s.a.r.l. et cie s.c.a", "airbus",
    }

    with db.session() as conn:
        rows = conn.execute(
            """
            SELECT t.counterparty, t.category_id, c.name AS category_name
            FROM transactions t
            JOIN categories c ON t.category_id = c.id
            WHERE t.counterparty IS NOT NULL
              AND TRIM(t.counterparty) != ''
              AND c.name != 'Non catégorisé'
            """
        ).fetchall()

        cp_cats: dict[str, _Counter] = _dd(_Counter)
        cp_display: dict[str, str] = {}
        cat_names: dict[int, str] = {}
        for r in rows:
            cp = (r["counterparty"] or "").strip()
            cp_low = cp.lower()
            if len(cp_low) < 3 or cp_low in generic_skip:
                continue
            if any(cp_low.startswith(p) for p in ("amazon ", "amzn ", "paypal", "abrechnung ")):
                continue
            cp_cats[cp_low][(int(r["category_id"]), r["category_name"])] += 1
            cp_display.setdefault(cp_low, cp)
            cat_names[int(r["category_id"])] = r["category_name"]

        merchants_by_cat: dict[int, list[str]] = _dd(list)
        for cp_low, counter in cp_cats.items():
            total = sum(counter.values())
            if total < min_occurrences:
                continue
            (best_cat_id, _), best_cnt = counter.most_common(1)[0]
            if best_cnt / total >= 0.90:
                merchants_by_cat[best_cat_id].append(cp_display[cp_low])

        created = 0
        updated = 0
        total_merchants = 0
        for cat_id, merchants in merchants_by_cat.items():
            # Sort longest first so specific names match cleanly; cap regex size safely
            uniq = sorted(set(merchants), key=lambda s: (-len(s), s.lower()))[:80]
            if not uniq:
                continue
            pattern = "^(?:" + "|".join(_re.escape(m) for m in uniq) + ")$"
            rule_name = f"Auto : {cat_names[cat_id]}"
            existing = conn.execute(
                "SELECT id FROM categorization_rules WHERE name = ?",
                (rule_name,),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE categorization_rules
                    SET pattern = ?, match_field = 'counterparty', category_id = ?, priority = 5, is_regex = 1, enabled = 1
                    WHERE id = ?
                    """,
                    (pattern, cat_id, existing["id"]),
                )
                updated += 1
            else:
                conn.execute(
                    """
                    INSERT INTO categorization_rules (name, pattern, match_field, category_id, priority, is_regex, enabled)
                    VALUES (?, ?, 'counterparty', ?, 5, 1, 1)
                    """,
                    (rule_name, pattern, cat_id),
                )
                created += 1
            total_merchants += len(uniq)

    return {
        "created": created,
        "updated": updated,
        "categories_covered": len(merchants_by_cat),
        "merchants_learned": total_merchants,
    }


# ------------------------------------------------------------------

# ------------------------------------------------------------------
# File Imports (ING PDF, SG CTO CSV, Bank CSV, Finanzguru XLSX + Chunked Upload)
# ------------------------------------------------------------------
def _process_ing_depot_csv_bytes(account_id: int | None, raw: bytes, fname: str) -> dict[str, Any]:
    safe_name = f"ing_depot_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{Path(fname).name}"
    (settings.imports_dir / safe_name).write_bytes(raw)
    res = import_ing_depot_csv(account_id, raw, filename=safe_name, database=db)
    summary = _compute_summary_numbers()
    _record_net_worth_snapshot(summary)
    HomeAssistantNotifier().publish_sensors(summary)
    db.log_sync_run(
        source="ing_depot_csv",
        status="success",
        items_imported=res["imported"],
        items_skipped=0,
        message=f"{res['imported']} position(s) ETF ING -> {res['account_name']} (Depot {res.get('depot_number') or '?'}).",
    )
    return res


def _process_ing_pdf_bytes(account_id: int, raw: bytes, fname: str) -> dict[str, Any]:
    safe_name = f"ing_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{Path(fname).name}"
    (settings.imports_dir / safe_name).write_bytes(raw)
    trade = parse_ing_pdf_bytes(raw, filename=safe_name)
    was_inserted = _upsert_security_and_trade(account_id, trade.to_dict())
    MarketPriceService(db).recalculate_investment_account_balances()
    return {
        "imported": 1 if was_inserted else 0,
        "skipped": 0 if was_inserted else 1,
        "items": [{**trade.to_dict(), "inserted": was_inserted}],
        "errors": [],
    }


def _process_sg_csv_bytes(account_id: int, raw: bytes, fname: str) -> dict[str, Any]:
    safe_name = f"sg_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{Path(fname).name}"
    (settings.imports_dir / safe_name).write_bytes(raw)
    trades = parse_sg_cto_csv(raw, filename=safe_name)
    imported = 0
    skipped = 0
    for t in trades:
        if _upsert_security_and_trade(account_id, t):
            imported += 1
        else:
            skipped += 1
    MarketPriceService(db).recalculate_investment_account_balances()
    db.log_sync_run(
        source="sg_csv",
        status="success" if trades else "warning",
        items_imported=imported,
        items_skipped=skipped,
        message=f"{imported} ligne(s) SG CTO importée(s), {skipped} doublon(s).",
    )
    return {"imported": imported, "skipped": skipped, "parsed_count": len(trades), "items": trades[:25]}


def _process_bank_csv_bytes(account_id: int, raw: bytes, fname: str) -> dict[str, Any]:
    safe_name = f"csv_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{Path(fname).name}"
    (settings.imports_dir / safe_name).write_bytes(raw)

    txs = parse_bank_csv(raw)
    categorizer = CategorizerService(db)
    tx_type_svc = TransactionTypeService(db)
    imported = 0
    skipped = 0
    now = utc_now_iso()

    with db.session() as conn:
        for tx in txs:
            h = make_hash(
                "csv",
                account_id,
                tx["booking_date"],
                f"{tx['amount']:.2f}",
                tx["counterparty"],
                tx["description"],
            )
            cat_id = categorizer.match_category_id(
                tx["counterparty"],
                tx["description"],
                tx["amount"],
                account_id=account_id,
            )
            tx_type = tx_type_svc.classify_single(
                account_id=account_id,
                amount=tx["amount"],
                counterparty=tx["counterparty"],
                description=tx["description"],
            )
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO transactions
                    (account_id, dedup_hash, booking_date, value_date, amount, currency,
                     counterparty, description, category_id, tx_type, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'BOOK', ?)
                """,
                (
                    account_id,
                    h,
                    tx["booking_date"],
                    tx["value_date"],
                    tx["amount"],
                    tx["currency"],
                    tx["counterparty"],
                    tx["description"],
                    cat_id,
                    tx_type,
                    now,
                ),
            )
            if cur.rowcount > 0:
                imported += 1
            else:
                skipped += 1

    if imported > 0:
        tx_type_svc.recompute_all(only_missing=False)

    db.log_sync_run(
        source="bank_csv",
        status="success" if txs else "warning",
        items_imported=imported,
        items_skipped=skipped,
        message=f"{imported} opération(s) CSV importée(s), {skipped} doublon(s).",
    )
    return {"imported": imported, "skipped": skipped, "parsed_count": len(txs)}


def _process_finanzguru_xlsx_bytes(
    raw: bytes,
    fname: str,
    fallback_account_id: int | None = None,
    auto_create_accounts: bool = True,
) -> dict[str, Any]:
    import json as _json

    safe_name = f"fg_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{Path(fname).name}"
    (settings.imports_dir / safe_name).write_bytes(raw)

    try:
        txs = parse_finanzguru_xlsx(raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    categorizer = CategorizerService(db)
    tx_type_svc = TransactionTypeService(db)
    imported = 0
    skipped = 0
    accounts_created = 0
    routed_accounts: dict[str, int] = {}
    now = utc_now_iso()

    with db.session() as conn:
        existing_accounts = conn.execute("SELECT id, name, iban, institution FROM accounts").fetchall()
        iban_to_id: dict[str, int] = {}
        name_to_id: dict[str, int] = {}
        for a in existing_accounts:
            if a["iban"]:
                iban_to_id["".join(a["iban"].split()).upper()] = a["id"]
            name_to_id[a["name"].strip().lower()] = a["id"]

        cat_name_to_id = {
            r["name"]: r["id"]
            for r in conn.execute("SELECT id, name FROM categories").fetchall()
        }

        eb_overlap_remaining: dict[tuple[int, str, str], int] = {}
        for r in conn.execute(
            "SELECT account_id, booking_date, value_date, amount "
            "FROM transactions WHERE external_id IS NOT NULL"
        ).fetchall():
            amt_key = f"{float(r['amount']):.2f}"
            k1 = (r["account_id"], r["booking_date"], amt_key)
            eb_overlap_remaining[k1] = eb_overlap_remaining.get(k1, 0) + 1
            if r["value_date"] and r["value_date"] != r["booking_date"]:
                k2 = (r["account_id"], r["value_date"], amt_key)
                eb_overlap_remaining[k2] = eb_overlap_remaining.get(k2, 0) + 1

        for tx in txs:
            acc_iban = tx["account_iban"]
            acc_name = tx["account_name"]
            target_account_id: int | None = None

            if acc_iban and acc_iban in iban_to_id:
                target_account_id = iban_to_id[acc_iban]
            elif acc_name and acc_name.lower() in name_to_id:
                target_account_id = name_to_id[acc_name.lower()]
            elif fallback_account_id is not None and not acc_iban:
                target_account_id = fallback_account_id
            elif auto_create_accounts and (acc_iban or acc_name):
                display_name = acc_name or f"Compte {acc_iban[-6:]}"
                institution = "DKB" if "dkb" in display_name.lower() else ("ING" if "ing" in display_name.lower() else "Import Finanzguru")
                c_acc = conn.execute(
                    """
                    INSERT INTO accounts (name, institution, account_type, iban, currency, balance, balance_updated_at, created_at)
                    VALUES (?, ?, 'checking', ?, ?, 0.0, ?, ?)
                    """,
                    (display_name, institution, acc_iban, tx["currency"], now, now),
                )
                target_account_id = int(c_acc.lastrowid)
                accounts_created += 1
                if acc_iban:
                    iban_to_id[acc_iban] = target_account_id
                name_to_id[display_name.lower()] = target_account_id
                categorizer.invalidate_cache()
            elif fallback_account_id is not None:
                target_account_id = fallback_account_id

            if target_account_id is None:
                skipped += 1
                continue

            overlap_key = (target_account_id, tx["booking_date"], f"{tx['amount']:.2f}")
            if eb_overlap_remaining.get(overlap_key, 0) > 0:
                eb_overlap_remaining[overlap_key] -= 1
                skipped += 1
                continue

            cat_id = (
                cat_name_to_id.get(tx["mapped_category"])
                if tx["mapped_category"]
                else None
            )
            if not cat_id:
                cat_id = categorizer.match_category_id(
                    tx["counterparty"],
                    tx["description"],
                    tx["amount"],
                    account_id=target_account_id,
                    counterparty_iban=tx.get("counterparty_iban"),
                )
            tx_type = tx_type_svc.classify_single(
                account_id=target_account_id,
                amount=tx["amount"],
                counterparty=tx["counterparty"],
                description=tx["description"],
                counterparty_iban=tx.get("counterparty_iban"),
            )

            h = make_hash(
                "fg_xlsx",
                target_account_id,
                tx["booking_date"],
                f"{tx['amount']:.2f}",
                tx["counterparty"],
                tx["description"],
            )
            # Also prevent duplicates against older imports that appended "| Vertrag: ..." to description
            if tx.get("vertrag"):
                legacy_desc = f"{tx['description']} | Vertrag: {tx['vertrag']}".strip(" |")
                legacy_h = make_hash(
                    "fg_xlsx",
                    target_account_id,
                    tx["booking_date"],
                    f"{tx['amount']:.2f}",
                    tx["counterparty"],
                    legacy_desc,
                )
                if conn.execute("SELECT 1 FROM transactions WHERE dedup_hash = ?", (legacy_h,)).fetchone():
                    skipped += 1
                    continue
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO transactions
                    (account_id, dedup_hash, booking_date, value_date, amount, currency,
                     counterparty, description, category_id, tx_type, status, raw_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'BOOK', ?, ?)
                """,
                (
                    target_account_id,
                    h,
                    tx["booking_date"],
                    tx["value_date"],
                    tx["amount"],
                    tx["currency"],
                    tx["counterparty"],
                    tx["description"],
                    cat_id,
                    tx_type,
                    _json.dumps(
                        {
                            "source": "finanzguru_xlsx",
                            "hauptkategorie": tx["hauptkategorie"],
                            "unterkategorie": tx["unterkategorie"],
                            "vertrag": tx["vertrag"],
                            **({"counterparty_iban": tx["counterparty_iban"]} if tx.get("counterparty_iban") else {}),
                            **({"counterparty_bic": tx["counterparty_bic"]} if tx.get("counterparty_bic") else {}),
                            **({"mandate_id": tx["mandatsreferenz"]} if tx.get("mandatsreferenz") else {}),
                            **({"creditor_id": tx["glaeubiger_id"]} if tx.get("glaeubiger_id") else {}),
                            **({"end_to_end_id": tx["e_ref"]} if tx.get("e_ref") else {}),
                            **({"fg_buchungs_id": tx["buchungs_id"]} if tx.get("buchungs_id") else {}),
                        },
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )
            if cur.rowcount > 0:
                imported += 1
                label = acc_name or acc_iban or f"Compte #{target_account_id}"
                routed_accounts[label] = routed_accounts.get(label, 0) + 1
            else:
                skipped += 1

    if imported > 0:
        tx_type_svc.recompute_all(only_missing=False)

    msg = f"{imported} opération(s) Finanzguru importée(s), {skipped} doublon(s)"
    if accounts_created:
        msg += f", {accounts_created} compte(s) créé(s)"
    db.log_sync_run(
        source="finanzguru_xlsx",
        status="success" if txs else "warning",
        items_imported=imported,
        items_skipped=skipped,
        message=msg,
        details={"routed_accounts": routed_accounts, "accounts_created": accounts_created},
    )
    return {
        "imported": imported,
        "skipped": skipped,
        "parsed_count": len(txs),
        "accounts_created": accounts_created,
        "routed_accounts": routed_accounts,
        "message": msg,
    }


def _strip_vertrag_suffix(desc: str) -> str:
    import re as _re

    s = (desc or "").strip()
    if not s:
        return ""
    cleaned = _re.sub(r"\s*\|\s*vertrag\s*:.*$", "", s, flags=_re.IGNORECASE).strip()
    if _re.fullmatch(r"vertrag\s*:\s*(nein|ja|no|yes|false|true|-)?", cleaned, flags=_re.IGNORECASE):
        return ""
    return cleaned


def _enrich_finanzguru_xlsx_bytes(
    raw: bytes,
    fname: str,
    fallback_account_id: int | None = None,
) -> dict[str, Any]:
    """Enrich existing transactions in-place from a Finanzguru .xlsx without creating duplicates or touching categories."""
    import json as _json
    from collections import defaultdict as _dd

    try:
        txs = parse_finanzguru_xlsx(raw)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    enriched_iban = 0
    enriched_sepa = 0
    cleaned_descriptions = 0
    matched_rows = 0
    unmatched_rows = 0
    rows_with_iban_in_file = sum(1 for t in txs if (t.get("counterparty_iban") or "").strip())

    with db.session() as conn:
        existing_accounts = conn.execute("SELECT id, name, iban FROM accounts").fetchall()
        iban_to_id: dict[str, int] = {}
        name_to_id: dict[str, int] = {}
        for a in existing_accounts:
            if a["iban"]:
                iban_to_id["".join(str(a["iban"]).split()).upper()] = int(a["id"])
            name_to_id[str(a["name"]).strip().lower()] = int(a["id"])

        # Index existing transactions by (account_id, date, amount) AND globally by (date, amount)
        all_db_txs = conn.execute(
            """
            SELECT id, account_id, external_id, booking_date, value_date, amount, counterparty, description, raw_json
            FROM transactions
            """
        ).fetchall()

        by_acc_key: dict[tuple[int, str, str], list[dict[str, Any]]] = _dd(list)
        by_acc_amt: dict[tuple[int, str], list[dict[str, Any]]] = _dd(list)
        by_global_key: dict[tuple[str, str], list[dict[str, Any]]] = _dd(list)
        by_global_amt: dict[str, list[dict[str, Any]]] = _dd(list)
        db_by_id: dict[int, dict[str, Any]] = {}
        for r in all_db_txs:
            d = dict(r)
            bd = str(d["booking_date"])[:10]
            try:
                d["_dt"] = datetime.strptime(bd, "%Y-%m-%d").date()
            except ValueError:
                d["_dt"] = None
            db_by_id[d["id"]] = d
            amt_s = f"{float(d['amount']):.2f}"
            by_acc_key[(int(d["account_id"]), bd, amt_s)].append(d)
            by_acc_amt[(int(d["account_id"]), amt_s)].append(d)
            by_global_key[(bd, amt_s)].append(d)
            by_global_amt[amt_s].append(d)
            vd = str(d.get("value_date") or "")[:10]
            if vd and vd != bd:
                by_acc_key[(int(d["account_id"]), vd, amt_s)].append(d)
                by_global_key[(vd, amt_s)].append(d)

        consumed_ids: set[int] = set()
        updated_desc_ids: set[int] = set()

        for tx in txs:
            acc_iban = tx.get("account_iban") or ""
            acc_name = tx.get("account_name") or ""
            target_account_id: int | None = None
            if acc_iban and acc_iban in iban_to_id:
                target_account_id = iban_to_id[acc_iban]
            elif acc_name and acc_name.lower() in name_to_id:
                target_account_id = name_to_id[acc_name.lower()]
            elif fallback_account_id is not None:
                target_account_id = int(fallback_account_id)

            amt_s = f"{float(tx['amount']):.2f}"
            tx_cp_low = (tx.get("counterparty") or "").strip().lower()
            tx_desc_low = (tx.get("description") or "").strip().lower()
            try:
                tx_dt = datetime.strptime(str(tx["booking_date"])[:10], "%Y-%m-%d").date()
            except ValueError:
                tx_dt = None

            def _cp_matches(c: dict[str, Any]) -> bool:
                c_cp = (c.get("counterparty") or "").strip().lower()
                if not tx_cp_low or not c_cp:
                    return False
                return tx_cp_low == c_cp or tx_cp_low in c_cp or c_cp in tx_cp_low

            # Level 1a: exact (account_id, booking_date/value_date, amount)
            cands: list[dict[str, Any]] = []
            if target_account_id is not None:
                cands = [c for c in by_acc_key.get((target_account_id, tx["booking_date"], amt_s), []) if c["id"] not in consumed_ids]
                if not cands and tx.get("value_date") and tx["value_date"] != tx["booking_date"]:
                    cands = [c for c in by_acc_key.get((target_account_id, tx["value_date"], amt_s), []) if c["id"] not in consumed_ids]

            # Level 1b: same account + same amount within ±3 days (handles Finanzguru vs DKB booking date shifts)
            if not cands and target_account_id is not None and tx_dt is not None:
                near = [
                    c for c in by_acc_amt.get((target_account_id, amt_s), [])
                    if c["id"] not in consumed_ids and c.get("_dt") is not None and abs((c["_dt"] - tx_dt).days) <= 3
                ]
                if near:
                    cp_near = [c for c in near if _cp_matches(c)]
                    cands = cp_near if cp_near else (near if len(near) == 1 else [])

            # Level 2a: cross-account fallback by exact (booking_date, amount)
            if not cands:
                global_cands = [c for c in by_global_key.get((tx["booking_date"], amt_s), []) if c["id"] not in consumed_ids]
                if not global_cands and tx.get("value_date") and tx["value_date"] != tx["booking_date"]:
                    global_cands = [c for c in by_global_key.get((tx["value_date"], amt_s), []) if c["id"] not in consumed_ids]
                if global_cands:
                    cp_filtered = [c for c in global_cands if _cp_matches(c)]
                    if cp_filtered:
                        cands = cp_filtered
                    elif len(global_cands) == 1:
                        cands = global_cands

            # Level 2b: cross-account fallback within ±3 days with counterparty match
            if not cands and tx_dt is not None:
                near_g = [
                    c for c in by_global_amt.get(amt_s, [])
                    if c["id"] not in consumed_ids and c.get("_dt") is not None and abs((c["_dt"] - tx_dt).days) <= 3 and _cp_matches(c)
                ]
                if near_g:
                    cands = near_g

            if not cands:
                unmatched_rows += 1
                continue

            # Rank candidates: prefer Finanzguru rows (external_id IS NULL / source=finanzguru) & exact counterparty/desc match
            def _score(c: dict[str, Any]) -> tuple[int, int, int, int]:
                acc_match = 1 if (target_account_id is not None and int(c["account_id"]) == target_account_id) else 0
                raw_s = str(c.get("raw_json") or "")
                is_fg = 1 if ("finanzguru" in raw_s.lower() or not c.get("external_id")) else 0
                c_cp_low = (c.get("counterparty") or "").strip().lower()
                cp_match = 2 if (tx_cp_low and c_cp_low == tx_cp_low) else (1 if (tx_cp_low and (tx_cp_low in c_cp_low or c_cp_low in tx_cp_low)) else 0)
                c_desc_clean = _strip_vertrag_suffix(c.get("description") or "").lower()
                desc_match = 1 if (tx_desc_low and c_desc_clean == tx_desc_low) else 0
                return (acc_match, is_fg, cp_match, desc_match)

            cands.sort(key=_score, reverse=True)
            chosen = cands[0]
            consumed_ids.add(chosen["id"])
            matched_rows += 1

            # Merge counterparty_iban & counterparty_bic into existing raw_json (preserving amazon_match & all keys)
            raw_obj: dict[str, Any] = {}
            if chosen.get("raw_json"):
                try:
                    parsed = _json.loads(chosen["raw_json"])
                    if isinstance(parsed, dict):
                        raw_obj = parsed
                except Exception:
                    raw_obj = {}

            raw_changed = False
            new_iban = (tx.get("counterparty_iban") or "").strip().upper()
            new_bic = (tx.get("counterparty_bic") or "").strip().upper()
            if new_iban and raw_obj.get("counterparty_iban") != new_iban:
                raw_obj["counterparty_iban"] = new_iban
                raw_changed = True
                enriched_iban += 1
            if new_bic and raw_obj.get("counterparty_bic") != new_bic:
                raw_obj["counterparty_bic"] = new_bic
                raw_changed = True

            sepa_updated = False
            for src_key, dst_key in (
                ("mandatsreferenz", "mandate_id"),
                ("glaeubiger_id", "creditor_id"),
                ("e_ref", "end_to_end_id"),
                ("buchungs_id", "fg_buchungs_id"),
            ):
                val = (tx.get(src_key) or "").strip()
                if val and raw_obj.get(dst_key) != val:
                    raw_obj[dst_key] = val
                    raw_changed = True
                    sepa_updated = True
            if sepa_updated:
                enriched_sepa += 1

            # Clean "| Vertrag: ..." from description without overwriting Amazon-enriched descriptions
            old_desc = str(chosen.get("description") or "")
            new_desc = old_desc
            if not old_desc.startswith("[Amazon]"):
                stripped = _strip_vertrag_suffix(old_desc)
                if stripped != old_desc:
                    new_desc = stripped if stripped else (tx.get("description") or "")
                elif not old_desc and tx.get("description"):
                    new_desc = tx["description"]

            desc_changed = new_desc != old_desc
            if desc_changed:
                cleaned_descriptions += 1
                updated_desc_ids.add(chosen["id"])

            if raw_changed or desc_changed:
                conn.execute(
                    "UPDATE transactions SET description = ?, raw_json = ? WHERE id = ?",
                    (new_desc, _json.dumps(raw_obj, ensure_ascii=False), chosen["id"]),
                )

        # Also clean any remaining "| Vertrag: ..." suffix on existing Finanzguru transactions not present in this file
        for tid, row in db_by_id.items():
            if tid in updated_desc_ids:
                continue
            old_desc = str(row.get("description") or "")
            if "vertrag:" not in old_desc.lower() or old_desc.startswith("[Amazon]"):
                continue
            cleaned = _strip_vertrag_suffix(old_desc)
            if cleaned != old_desc:
                conn.execute("UPDATE transactions SET description = ? WHERE id = ?", (cleaned, tid))
                cleaned_descriptions += 1

    msg = (
        f"Enrichissement Finanzguru terminé : {enriched_iban} IBAN destinataire ajouté(s), "
        f"{enriched_sepa} réf. SEPA ajoutée(s), {cleaned_descriptions} libellé(s) nettoyé(s) "
        f"({matched_rows}/{len(txs)} lignes rapprochées, {rows_with_iban_in_file} IBAN détectés dans le fichier) — "
        f"0 doublon créé, 0 catégorie modifiée."
    )
    db.log_sync_run(
        source="finanzguru_enrich",
        status="success",
        items_imported=enriched_iban + enriched_sepa,
        items_skipped=unmatched_rows,
        message=msg,
        details={
            "matched_rows": matched_rows,
            "unmatched_rows": unmatched_rows,
            "rows_with_iban_in_file": rows_with_iban_in_file,
            "enriched_iban": enriched_iban,
            "enriched_sepa": enriched_sepa,
            "cleaned_descriptions": cleaned_descriptions,
        },
    )
    return {
        "parsed_count": len(txs),
        "rows_with_iban_in_file": rows_with_iban_in_file,
        "matched_rows": matched_rows,
        "unmatched_rows": unmatched_rows,
        "enriched_iban": enriched_iban,
        "enriched_sepa": enriched_sepa,
        "cleaned_descriptions": cleaned_descriptions,
        "message": msg,
    }


@app.post("/api/imports/ing-pdf")
async def import_ing_pdfs(
    account_id: int = Form(...),
    files: list[UploadFile] = File(...),
) -> dict[str, Any]:
    imported = 0
    skipped = 0
    parsed_items: list[dict[str, Any]] = []
    errors: list[str] = []

    for f in files:
        raw = await f.read()
        fname = f.filename or "ing.pdf"
        try:
            res = _process_ing_pdf_bytes(account_id, raw, fname)
            imported += res["imported"]
            skipped += res["skipped"]
            parsed_items.extend(res["items"])
        except Exception as exc:
            errors.append(f"{fname}: {exc}")

    db.log_sync_run(
        source="ing_pdf",
        status="success" if not errors else ("partial" if imported > 0 else "error"),
        items_imported=imported,
        items_skipped=skipped,
        message=f"{imported} PDF ING importé(s), {skipped} doublon(s).",
        details={"errors": errors},
    )
    return {"imported": imported, "skipped": skipped, "items": parsed_items, "errors": errors}


@app.post("/api/imports/ing-depot-csv")
async def import_ing_depot_csv_endpoint(
    account_id: int | None = Form(None),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    try:
        return _process_ing_depot_csv_bytes(account_id, await file.read(), file.filename or "ing_depot.csv")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/imports/sg-csv")
async def import_sg_csv(
    account_id: int = Form(...),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    return _process_sg_csv_bytes(account_id, await file.read(), file.filename or "sg_cto.csv")


@app.post("/api/imports/bank-csv")
async def import_bank_csv(
    account_id: int = Form(...),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    return _process_bank_csv_bytes(account_id, await file.read(), file.filename or "bank.csv")


@app.post("/api/imports/finanzguru-xlsx")
async def import_finanzguru_xlsx(
    file: UploadFile = File(...),
    fallback_account_id: int | None = Form(None),
    auto_create_accounts: bool = Form(True),
) -> dict[str, Any]:
    return _process_finanzguru_xlsx_bytes(
        await file.read(),
        file.filename or "finanzguru.xlsx",
        fallback_account_id=fallback_account_id,
        auto_create_accounts=auto_create_accounts,
    )


@app.post("/api/imports/finanzguru-xlsx/enrich")
async def enrich_finanzguru_xlsx(
    file: UploadFile = File(...),
    fallback_account_id: int | None = Form(None),
) -> dict[str, Any]:
    return _enrich_finanzguru_xlsx_bytes(
        await file.read(),
        file.filename or "finanzguru.xlsx",
        fallback_account_id=fallback_account_id,
    )


def _process_amazon_csv_bytes(raw: bytes, fname: str) -> dict[str, Any]:
    safe_name = f"amz_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{Path(fname).name}"
    (settings.imports_dir / safe_name).write_bytes(raw)
    return import_and_reconcile_amazon_csv(raw, db)


@app.post("/api/imports/amazon-csv")
async def import_amazon_csv(file: UploadFile = File(...)) -> dict[str, Any]:
    return _process_amazon_csv_bytes(await file.read(), file.filename or "amazon.csv")


@app.post("/api/amazon/reconcile")
def api_reconcile_amazon() -> dict[str, Any]:
    return reconcile_amazon_orders(db)


class ChunkFinalizePayload(BaseModel):
    target: str = Field(..., pattern="^(finanzguru_xlsx|finanzguru_enrich|bank_csv|sg_csv|ing_pdf|ing_depot_csv|amazon_csv|categories_csv)$")
    filename: str
    account_id: int | None = None
    fallback_account_id: int | None = None
    auto_create_accounts: bool = True


def _chunk_tmp_path(upload_id: str) -> Path:
    if not upload_id.isalnum() or len(upload_id) > 64:
        raise HTTPException(status_code=400, detail="upload_id invalide")
    return settings.imports_dir / f".chunk_{upload_id}.tmp"


@app.post("/api/uploads/init")
def chunk_upload_init() -> dict[str, str]:
    import secrets as _secrets

    upload_id = _secrets.token_hex(16)
    _chunk_tmp_path(upload_id).write_bytes(b"")
    return {"upload_id": upload_id}


@app.post("/api/uploads/{upload_id}/chunk")
async def chunk_upload_append(upload_id: str, request: Request) -> dict[str, int]:
    tmp = _chunk_tmp_path(upload_id)
    if not tmp.exists():
        raise HTTPException(status_code=404, detail="Session d'upload introuvable")
    chunk = await request.body()
    with tmp.open("ab") as fh:
        fh.write(chunk)
    return {"received": len(chunk), "total_size": tmp.stat().st_size}


@app.post("/api/uploads/{upload_id}/finalize")
def chunk_upload_finalize(upload_id: str, payload: ChunkFinalizePayload) -> dict[str, Any]:
    tmp = _chunk_tmp_path(upload_id)
    if not tmp.exists():
        raise HTTPException(status_code=404, detail="Session d'upload introuvable")
    try:
        raw = tmp.read_bytes()
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass

    if payload.target == "finanzguru_xlsx":
        return _process_finanzguru_xlsx_bytes(
            raw,
            payload.filename,
            fallback_account_id=payload.fallback_account_id,
            auto_create_accounts=payload.auto_create_accounts,
        )
    if payload.target == "finanzguru_enrich":
        return _enrich_finanzguru_xlsx_bytes(
            raw,
            payload.filename,
            fallback_account_id=payload.fallback_account_id,
        )
    if payload.target == "amazon_csv":
        return _process_amazon_csv_bytes(raw, payload.filename)
    if payload.target == "categories_csv":
        return _process_categories_csv_bytes(raw)
    if payload.target == "ing_depot_csv":
        try:
            return _process_ing_depot_csv_bytes(payload.account_id, raw, payload.filename)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"{payload.filename}: {exc}") from exc
    if payload.account_id is None:
        raise HTTPException(status_code=400, detail="account_id requis pour ce type d'import")
    if payload.target == "bank_csv":
        return _process_bank_csv_bytes(payload.account_id, raw, payload.filename)
    if payload.target == "sg_csv":
        return _process_sg_csv_bytes(payload.account_id, raw, payload.filename)
    if payload.target == "ing_pdf":
        try:
            res = _process_ing_pdf_bytes(payload.account_id, raw, payload.filename)
            db.log_sync_run(
                source="ing_pdf",
                status="success",
                items_imported=res["imported"],
                items_skipped=res["skipped"],
                message=f"{res['imported']} PDF ING importé(s), {res['skipped']} doublon(s).",
            )
            return res
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"{payload.filename}: {exc}") from exc
    raise HTTPException(status_code=400, detail="Type d'import non supporté")


