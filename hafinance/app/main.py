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
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import __version__
from app.config import settings
from app.connectors.enable_banking import EnableBankingConnector, EnableBankingError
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
            INSERT INTO net_worth_snapshots (snapshot_date, cash_total, investments_total, loans_total, net_worth)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_date) DO UPDATE SET
                cash_total = excluded.cash_total,
                investments_total = excluded.investments_total,
                loans_total = excluded.loans_total,
                net_worth = excluded.net_worth
            """,
            (
                today,
                summary["cash_total"],
                summary["investments_total"],
                summary["loans_total"],
                summary["net_worth"],
            ),
        )


def scheduled_bank_sync() -> None:
    eb = EnableBankingConnector(db)
    notifier = HomeAssistantNotifier()
    if eb.get_status()["configured"]:
        try:
            eb.sync_all(days_back=90)
        except Exception as exc:
            logger.exception("Erreur job synchro Enable Banking: %s", exc)

    expiring = eb.get_expiring_connections(within_days=7)
    for item in expiring:
        notifier.send_notification(
            "HAFinance — Renouvellement bancaire DSP2",
            f"Le consentement {item['aspsp_name']} expire dans {item['days_left']} jour(s). "
            "Ouvre HAFinance → Synchro pour le renouveler.",
        )

    summary = _compute_summary_numbers()
    _record_net_worth_snapshot(summary)
    notifier.publish_sensors(summary)


def scheduled_market_sync() -> None:
    try:
        MarketPriceService(db).refresh_all_prices()
        InterestRateService(db).refresh_rates()
        summary = _compute_summary_numbers()
        _record_net_worth_snapshot(summary)
        HomeAssistantNotifier().publish_sensors(summary)
    except Exception as exc:
        logger.exception("Erreur job cours boursiers: %s", exc)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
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
    category_id: int


class CategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=60)
    kind: str = Field("expense", pattern="^(expense|income|transfer|investment)$")
    color: str = "#3b82f6"


class CategoryBulkCreate(BaseModel):
    categories: list[CategoryCreate]


class AIConfigPayload(BaseModel):
    api_key: str | None = None
    model: str | None = None


class AIApplyItem(BaseModel):
    tx_ids: list[int]
    category_id: int
    create_rule: bool = False
    rule_pattern: str = ""
    rule_name: str = ""


class AIApplyPayload(BaseModel):
    items: list[AIApplyItem]


class RecurringConfirmPayload(BaseModel):
    name: str
    match_pattern: str
    frequency: str = Field("monthly", pattern="^(weekly|monthly|quarterly|yearly)$")
    expected_amount: float = Field(..., ge=0)
    category_id: int | None = None
    last_date: str | None = None
    occurrences: int = 0
    tx_ids: list[int] | None = None
    apply_category: bool = True
    create_rule: bool = True
    notes: str = ""


class RecurringIgnorePayload(BaseModel):
    name: str
    match_pattern: str
    frequency: str = Field("monthly", pattern="^(weekly|monthly|quarterly|yearly)$")


class RuleCreate(BaseModel):
    name: str
    pattern: str
    match_field: str = Field("any", pattern="^(any|counterparty|description)$")
    category_id: int
    priority: int = 50
    is_regex: bool = False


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


class ManualTradeCreate(BaseModel):
    account_id: int
    isin: str
    security_name: str
    ticker: str | None = None
    asset_class: str = "ETF"
    trade_date: str
    trade_type: str = Field("buy", pattern="^(buy|sell|dividend|fee|transfer_in)$")
    quantity: float = 0.0
    unit_price: float = 0.0
    fees: float = 0.0
    taxes: float = 0.0
    total_amount: float = 0.0
    currency: str = "EUR"
    notes: str = ""


class LoanCreate(BaseModel):
    name: str
    institution: str = "ING"
    initial_principal: float = Field(..., gt=0)
    annual_interest_rate: float = Field(..., ge=0, le=30)
    monthly_payment: float = Field(..., gt=0)
    start_date: str
    fixed_rate_end_date: str | None = None
    payment_day: int = Field(1, ge=1, le=28)
    linked_checking_account_id: int | None = None
    loan_iban: str = ""
    match_keyword: str = "ING"
    notes: str = ""


class LoanPatch(BaseModel):
    name: str | None = None
    fixed_rate_end_date: str | None = None
    linked_checking_account_id: int | None = None
    loan_iban: str | None = None
    match_keyword: str | None = None
    notes: str | None = None


class LoanApplyEventsPayload(BaseModel):
    events: list[LoanEventCreate]


class LoanEventCreate(BaseModel):
    event_date: str
    event_type: str = Field(..., pattern="^(sondertilgung|rate_change|payment_change)$")
    amount: float = 0.0
    new_value: float | None = None
    notes: str = ""


class LoanSimulationPayload(BaseModel):
    annual_sondertilgung: float = Field(0.0, ge=0)
    annual_sondertilgung_month: int = Field(6, ge=1, le=12)
    max_annual_sondertilgung: float | None = Field(None, ge=0)
    one_time_sondertilgung: float = Field(0.0, ge=0)
    new_monthly_payment: float | None = Field(None, ge=0)
    post_fixed_rate: float | None = Field(None, ge=0, le=20)


class RealEstateCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    purchase_price: float = Field(0.0, ge=0)
    estimated_value: float = Field(..., ge=0)
    purchase_date: str | None = None
    valuation_date: str | None = None
    notes: str = ""


class RealEstatePatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=120)
    purchase_price: float | None = Field(None, ge=0)
    estimated_value: float | None = Field(None, ge=0)
    purchase_date: str | None = None
    valuation_date: str | None = None
    notes: str | None = None


# ------------------------------------------------------------------
# Root / PWA Entry
# ------------------------------------------------------------------
@app.get("/", response_class=FileResponse)
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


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
        "snapshots": snapshots,
        "expiring_connections": expiring,
        "has_demo_data": has_demo,
        "is_haos": settings.is_haos,
    }


# ------------------------------------------------------------------
# Recurring Expenses (Weekly / Monthly / Quarterly / Yearly + Confirm)
# ------------------------------------------------------------------
@app.get("/api/recurring")
def get_recurring(months: int = Query(12, ge=0, le=120)) -> dict[str, Any]:
    return RecurringService(db).get_overview(lookback_months=months)


@app.post("/api/recurring/reset")
def reset_recurring() -> dict[str, int]:
    return {"deleted": RecurringService(db).reset_all()}


@app.post("/api/recurring/{item_id}/archive")
def toggle_archive_recurring(item_id: int, is_active: bool = Query(False)) -> dict[str, Any]:
    ok = RecurringService(db).set_active(item_id, is_active=is_active)
    if not ok:
        raise HTTPException(status_code=404, detail="Dépense récurrente introuvable")
    return {"updated": True, "is_active": is_active}


@app.post("/api/recurring/confirm")
def confirm_recurring(payload: RecurringConfirmPayload) -> dict[str, Any]:
    return RecurringService(db).confirm_item(**payload.model_dump())


@app.post("/api/recurring/ignore")
def ignore_recurring(payload: RecurringIgnorePayload) -> dict[str, Any]:
    return RecurringService(db).ignore_item(
        name=payload.name,
        match_pattern=payload.match_pattern,
        frequency=payload.frequency,
    )


class RecurringPatchPayload(BaseModel):
    name: str | None = None
    match_pattern: str | None = None
    frequency: str | None = None
    expected_amount: float | None = None


@app.patch("/api/recurring/{item_id}")
def patch_recurring(item_id: int, payload: RecurringPatchPayload) -> dict[str, Any]:
    updated = RecurringService(db).update_item(
        item_id,
        name=payload.name,
        match_pattern=payload.match_pattern,
        frequency=payload.frequency,
        expected_amount=payload.expected_amount,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Dépense récurrente introuvable")
    return updated


@app.delete("/api/recurring/{item_id}")
def delete_recurring(item_id: int) -> dict[str, Any]:
    deleted = RecurringService(db).delete_item(item_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Dépense récurrente introuvable")
    return {"deleted": True}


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
    month: str | None = None,
    period: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    search: str | None = None,
    direction: str | None = Query(None, pattern="^(expense|income)$"),
    fixed_filter: str = Query("all", pattern="^(all|fixed|variable)$"),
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
        clauses.append("(LOWER(t.counterparty) LIKE ? OR LOWER(t.description) LIKE ?)")
        like = f"%{search.lower().strip()}%"
        params.extend([like, like])
    if direction == "expense":
        clauses.append("t.amount < 0")
    elif direction == "income":
        clauses.append("t.amount > 0")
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
                    t.counterparty, t.description, t.status,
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

    fixed_map = RecurringService(db).classify_fixed_transactions(all_rows)
    for r in all_rows:
        r["is_fixed"] = r["id"] in fixed_map
        r["recurring_name"] = fixed_map.get(r["id"])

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
    month: str | None = None,
    period: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    search: str | None = None,
    direction: str | None = Query(None, pattern="^(expense|income)$"),
    fixed_filter: str = Query("all", pattern="^(all|fixed|variable)$"),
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
        month=month,
        period=period,
        date_from=date_from,
        date_to=date_to,
        search=search,
        direction=direction,
        fixed_filter=fixed_filter,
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
        "categorie",
        "cout_fixe",
        "abonnement",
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
            t["category_name"],
            "Oui" if t.get("is_fixed") else "Non",
            t.get("recurring_name") or "",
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
    tx["raw_data"] = raw_data
    tx["amazon_match"] = amazon_match
    tx.pop("raw_json", None)
    return tx


@app.patch("/api/transactions/{tx_id}")
def update_transaction_category(tx_id: int, payload: TransactionCategoryPatch) -> dict[str, Any]:
    with db.session() as conn:
        cur = conn.execute(
            "UPDATE transactions SET category_id = ? WHERE id = ?",
            (payload.category_id, tx_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Transaction introuvable")
    return {"updated": True}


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
# Gemini AI Anonymized Categorizer & Taxonomy Advisor
# ------------------------------------------------------------------
@app.get("/api/ai/status")
def ai_status() -> dict[str, Any]:
    return GeminiCategorizerService(db).get_status()


@app.get("/api/ai/models")
def ai_list_models() -> list[str]:
    try:
        return GeminiCategorizerService(db).list_available_models()
    except AICategorizerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ai/config")
def ai_save_config(payload: AIConfigPayload) -> dict[str, Any]:
    svc = GeminiCategorizerService(db)
    svc.save_config(api_key=payload.api_key, model=payload.model)
    return svc.get_status()


@app.delete("/api/ai/key")
def ai_clear_key() -> dict[str, Any]:
    svc = GeminiCategorizerService(db)
    svc.clear_api_key()
    return svc.get_status()


@app.post("/api/ai/propose-taxonomy")
def ai_propose_taxonomy(
    max_sample_groups: int = Query(120, ge=10, le=250),
    period: str = Query(""),
) -> dict[str, Any]:
    try:
        return GeminiCategorizerService(db).propose_taxonomy(
            max_sample_groups=max_sample_groups,
            period=period,
        )
    except AICategorizerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ai/categorize/preview")
def ai_categorize_preview(
    max_groups: int = Query(35, ge=1, le=60),
    scope: str = Query("uncategorized", pattern="^(uncategorized|all|amazon)$"),
    offset: int = Query(0, ge=0),
    period: str = Query(""),
) -> dict[str, Any]:
    try:
        return GeminiCategorizerService(db).preview_categorization(
            max_groups=max_groups,
            scope=scope,
            offset=offset,
            period=period,
        )
    except AICategorizerError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ai/categorize/apply")
def ai_categorize_apply(payload: AIApplyPayload) -> dict[str, int]:
    return GeminiCategorizerService(db).apply_proposals([i.model_dump() for i in payload.items])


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
    with db.session() as conn:
        cur = conn.execute(
            """
            INSERT INTO categorization_rules (name, pattern, match_field, category_id, priority, is_regex, enabled)
            VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            (
                payload.name.strip(),
                payload.pattern.strip(),
                payload.match_field,
                payload.category_id,
                payload.priority,
                1 if payload.is_regex else 0,
            ),
        )
        row = conn.execute("SELECT * FROM categorization_rules WHERE id = ?", (cur.lastrowid,)).fetchone()
    return dict(row)


@app.delete("/api/rules/{rule_id}")
def delete_rule(rule_id: int) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("DELETE FROM categorization_rules WHERE id = ?", (rule_id,))
    return {"deleted": True}


@app.post("/api/rules/apply")
def apply_rules(only_uncategorized: bool = False) -> dict[str, Any]:
    updated = CategorizerService(db).recategorize_all(only_uncategorized=only_uncategorized)
    return {"updated": updated}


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
# Enable Banking Endpoints (DKB + EU DSP2)
# ------------------------------------------------------------------
@app.get("/api/enablebanking/status")
def eb_status() -> dict[str, Any]:
    return EnableBankingConnector(db).get_status()


@app.post("/api/enablebanking/config")
def eb_save_config(payload: EnableBankingConfigPayload) -> dict[str, Any]:
    eb = EnableBankingConnector(db)
    eb.save_config(app_id=payload.app_id, redirect_url=payload.redirect_url)
    return eb.get_status()


@app.post("/api/enablebanking/key")
async def eb_upload_key(file: UploadFile = File(...)) -> dict[str, Any]:
    content = await file.read()
    eb = EnableBankingConnector(db)
    try:
        eb.save_private_key(content)
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return eb.get_status()


@app.get("/api/enablebanking/aspsps")
def eb_list_aspsps(country: str = "DE", search: str = "") -> list[dict[str, Any]]:
    try:
        return EnableBankingConnector(db).list_aspsps(country=country, search=search)
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/enablebanking/auth/start")
def eb_start_auth(payload: EnableBankingAuthStart) -> dict[str, Any]:
    try:
        return EnableBankingConnector(db).start_auth(
            aspsp_name=payload.aspsp_name,
            aspsp_country=payload.aspsp_country,
            valid_days=payload.valid_days,
            redirect_url=payload.redirect_url,
        )
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/enablebanking/callback", response_class=HTMLResponse)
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
        res = EnableBankingConnector(db).complete_session(code)
        sync_res = EnableBankingConnector(db).sync_all(days_back=90)
        return HTMLResponse(
            f"<h2>Connexion réussie : {res['aspsp_name']}</h2>"
            f"<p>{len(res['accounts'])} compte(s) relié(s). {sync_res['imported']} opération(s) importée(s).</p>"
            "<p>Tu peux fermer cet onglet et revenir dans HAFinance.</p>"
        )
    except EnableBankingError as exc:
        return HTMLResponse(f"<h2>Erreur Enable Banking</h2><pre>{exc}</pre>", status_code=400)


@app.post("/api/enablebanking/auth/complete")
def eb_complete_auth(payload: EnableBankingAuthComplete) -> dict[str, Any]:
    eb = EnableBankingConnector(db)
    try:
        conn_res = eb.complete_session(payload.code_or_url)
        sync_res = eb.sync_all(days_back=90)
        summary = _compute_summary_numbers()
        HomeAssistantNotifier().publish_sensors(summary)
        return {"connection": conn_res, "sync": sync_res}
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/enablebanking/connections")
def eb_list_connections() -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT id, provider, aspsp_name, aspsp_country, session_id, valid_until, status, created_at "
            "FROM bank_connections ORDER BY id DESC"
        ).fetchall()
    return [dict(r) for r in rows]


@app.delete("/api/enablebanking/connections/{connection_id}")
def eb_delete_connection(connection_id: int) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("UPDATE bank_connections SET status = 'revoked' WHERE id = ?", (connection_id,))
    return {"revoked": True}


@app.post("/api/enablebanking/sync")
def eb_sync(request: Request, days_back: int = 90, force_full: bool = False) -> dict[str, Any]:
    try:
        fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
        psu_ip = fwd or (request.client.host if request.client else None)
        psu_ua = request.headers.get("user-agent")
        res = EnableBankingConnector(db).sync_all(
            days_back=days_back,
            force_full=force_full,
            psu_ip=psu_ip,
            psu_user_agent=psu_ua,
        )
        summary = _compute_summary_numbers()
        _record_net_worth_snapshot(summary)
        HomeAssistantNotifier().publish_sensors(summary)
        return res
    except EnableBankingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ------------------------------------------------------------------
# Investments (ING ETF + SG CTO + Market Prices)
# ------------------------------------------------------------------
def _upsert_security_and_trade(account_id: int, trade: dict[str, Any]) -> bool:
    now = utc_now_iso()
    isin = trade["isin"].strip().upper()
    with db.session() as conn:
        sec = conn.execute("SELECT id FROM securities WHERE isin = ?", (isin,)).fetchone()
        if sec:
            sec_id = sec["id"]
            if trade.get("ticker"):
                conn.execute("UPDATE securities SET ticker = COALESCE(ticker, ?) WHERE id = ?", (trade["ticker"], sec_id))
        else:
            c = conn.execute(
                """
                INSERT INTO securities (isin, ticker, name, asset_class, currency)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    isin,
                    trade.get("ticker"),
                    trade.get("security_name") or f"Titre {isin}",
                    trade.get("asset_class") or ("ETF" if "etf" in (trade.get("security_name") or "").lower() else "Stock"),
                    trade.get("currency") or "EUR",
                ),
            )
            sec_id = int(c.lastrowid)

        h = make_hash(
            "trade",
            account_id,
            isin,
            trade["trade_date"],
            trade["trade_type"],
            f"{float(trade['quantity']):.6f}",
            f"{float(trade['total_amount']):.2f}",
        )
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO investment_trades
                (account_id, security_id, trade_date, trade_type, quantity, unit_price,
                 fees, taxes, total_amount, currency, source_file, dedup_hash, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                sec_id,
                trade["trade_date"],
                trade["trade_type"],
                float(trade["quantity"]),
                float(trade["unit_price"]),
                float(trade.get("fees") or 0.0),
                float(trade.get("taxes") or 0.0),
                float(trade["total_amount"]),
                trade.get("currency") or "EUR",
                trade.get("source_file") or "",
                h,
                trade.get("notes") or "",
                now,
            ),
        )
        return cur.rowcount > 0


@app.get("/api/investments/portfolio")
def get_portfolio(account_id: int | None = None) -> dict[str, Any]:
    svc = MarketPriceService(db)
    holdings = svc.get_portfolio_holdings(account_id=account_id)
    total_value = round(sum(h["market_value"] for h in holdings), 2)
    total_cost = round(sum(h["cost_basis"] for h in holdings), 2)
    total_pnl = round(total_value - total_cost, 2)
    total_pnl_pct = round((total_pnl / total_cost) * 100, 2) if total_cost > 0 else 0.0
    total_dividends = round(sum(h["dividends"] for h in holdings), 2)
    return {
        "total_value": total_value,
        "total_cost": total_cost,
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl_pct,
        "total_dividends": total_dividends,
        "holdings": holdings,
    }


@app.get("/api/investments/trades")
def list_trades(account_id: int | None = None, limit: int = 100) -> list[dict[str, Any]]:
    query = """
        SELECT t.*, a.name AS account_name, s.isin, s.name AS security_name, s.ticker
        FROM investment_trades t
        JOIN accounts a ON t.account_id = a.id
        JOIN securities s ON t.security_id = s.id
    """
    params: list[Any] = []
    if account_id is not None:
        query += " WHERE t.account_id = ?"
        params.append(account_id)
    query += " ORDER BY t.trade_date DESC, t.id DESC LIMIT ?"
    params.append(limit)
    with db.session() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


@app.post("/api/investments/trades")
def create_manual_trade(payload: ManualTradeCreate) -> dict[str, Any]:
    total = payload.total_amount
    if total == 0.0 and payload.quantity > 0 and payload.unit_price > 0:
        total = round(payload.quantity * payload.unit_price + payload.fees, 2)
    inserted = _upsert_security_and_trade(
        payload.account_id,
        {**payload.model_dump(), "total_amount": total, "source_file": "manual"},
    )
    MarketPriceService(db).recalculate_investment_account_balances()
    return {"inserted": inserted}


@app.delete("/api/investments/trades/{trade_id}")
def delete_trade(trade_id: int) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("DELETE FROM investment_trades WHERE id = ?", (trade_id,))
    MarketPriceService(db).recalculate_investment_account_balances()
    return {"deleted": True}


@app.get("/api/investments/history")
def get_investments_history(
    period: str = Query("1y", pattern="^(1m|3m|6m|1y|3y|5y|max)$"),
    security_id: int | None = None,
    account_id: int | None = None,
) -> dict[str, Any]:
    return MarketPriceService(db).get_securities_history(
        period=period, security_id=security_id, account_id=account_id
    )


@app.post("/api/investments/prices/refresh")
def refresh_market_prices(full_history: bool = Query(False)) -> dict[str, Any]:
    res = MarketPriceService(db).refresh_all_prices(full_history=full_history)
    summary = _compute_summary_numbers()
    _record_net_worth_snapshot(summary)
    HomeAssistantNotifier().publish_sensors(summary)
    return res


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
            cat_id = categorizer.match_category_id(tx["counterparty"], tx["description"], tx["amount"])
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO transactions
                    (account_id, dedup_hash, booking_date, value_date, amount, currency,
                     counterparty, description, category_id, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'BOOK', ?)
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
                    now,
                ),
            )
            if cur.rowcount > 0:
                imported += 1
            else:
                skipped += 1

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
                cat_id = categorizer.match_category_id(tx["counterparty"], tx["description"], tx["amount"])

            h = make_hash(
                "fg_xlsx",
                target_account_id,
                tx["booking_date"],
                f"{tx['amount']:.2f}",
                tx["counterparty"],
                tx["description"],
            )
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO transactions
                    (account_id, dedup_hash, booking_date, value_date, amount, currency,
                     counterparty, description, category_id, status, raw_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'BOOK', ?, ?)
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
                    _json.dumps(
                        {
                            "source": "finanzguru_xlsx",
                            "hauptkategorie": tx["hauptkategorie"],
                            "unterkategorie": tx["unterkategorie"],
                            "vertrag": tx["vertrag"],
                            **({"counterparty_iban": tx["counterparty_iban"]} if tx.get("counterparty_iban") else {}),
                            **({"counterparty_bic": tx["counterparty_bic"]} if tx.get("counterparty_bic") else {}),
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
    target: str = Field(..., pattern="^(finanzguru_xlsx|bank_csv|sg_csv|ing_pdf|ing_depot_csv|amazon_csv|categories_csv)$")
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


# ------------------------------------------------------------------
# Loans (ING Baufinanzierung)
# ------------------------------------------------------------------
@app.get("/api/loans")
def list_loans() -> list[dict[str, Any]]:
    return LoanService(db).get_all_loans_with_schedule()


@app.post("/api/loans")
def create_loan(payload: LoanCreate) -> dict[str, Any]:
    now = utc_now_iso()
    with db.session() as conn:
        acc_cur = conn.execute(
            """
            INSERT INTO accounts (name, institution, account_type, currency, balance, balance_updated_at, created_at)
            VALUES (?, ?, 'loan', 'EUR', ?, ?, ?)
            """,
            (payload.name.strip(), payload.institution.strip(), -abs(payload.initial_principal), now, now),
        )
        account_id = int(acc_cur.lastrowid)
        cur = conn.execute(
            """
            INSERT INTO loans
                (account_id, name, institution, initial_principal, annual_interest_rate,
                 monthly_payment, start_date, fixed_rate_end_date, payment_day,
                 linked_checking_account_id, loan_iban, match_keyword, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                account_id,
                payload.name.strip(),
                payload.institution.strip(),
                payload.initial_principal,
                payload.annual_interest_rate,
                payload.monthly_payment,
                payload.start_date,
                payload.fixed_rate_end_date,
                payload.payment_day,
                payload.linked_checking_account_id,
                "".join(payload.loan_iban.split()).upper(),
                payload.match_keyword,
                payload.notes,
            ),
        )
        loan_id = int(cur.lastrowid)

    all_loans = LoanService(db).get_all_loans_with_schedule()
    return next(l for l in all_loans if l["id"] == loan_id)


@app.delete("/api/loans/{loan_id}")
def delete_loan(loan_id: int) -> dict[str, Any]:
    with db.session() as conn:
        row = conn.execute("SELECT account_id FROM loans WHERE id = ?", (loan_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Crédit introuvable")
        if row["account_id"]:
            conn.execute("DELETE FROM accounts WHERE id = ?", (row["account_id"],))
        else:
            conn.execute("DELETE FROM loans WHERE id = ?", (loan_id,))
    return {"deleted": True}


@app.post("/api/loans/{loan_id}/events")
def add_loan_event(loan_id: int, payload: LoanEventCreate) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute(
            """
            INSERT INTO loan_events (loan_id, event_date, event_type, amount, new_value, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (loan_id, payload.event_date, payload.event_type, payload.amount, payload.new_value, payload.notes),
        )
    all_loans = LoanService(db).get_all_loans_with_schedule()
    return next((l for l in all_loans if l["id"] == loan_id), {"updated": True})


@app.delete("/api/loans/events/{event_id}")
def delete_loan_event(event_id: int) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("DELETE FROM loan_events WHERE id = ?", (event_id,))
    LoanService(db).get_all_loans_with_schedule()
    return {"deleted": True}


@app.post("/api/loans/{loan_id}/simulate")
def simulate_loan(loan_id: int, payload: LoanSimulationPayload) -> dict[str, Any]:
    res = LoanService(db).simulate_loan(
        loan_id,
        annual_sondertilgung=payload.annual_sondertilgung,
        annual_sondertilgung_month=payload.annual_sondertilgung_month,
        max_annual_sondertilgung=payload.max_annual_sondertilgung,
        one_time_sondertilgung=payload.one_time_sondertilgung,
        new_monthly_payment=payload.new_monthly_payment,
        post_fixed_rate=payload.post_fixed_rate,
    )
    if not res:
        raise HTTPException(status_code=404, detail="Crédit introuvable")
    return res


@app.patch("/api/loans/{loan_id}")
def patch_loan(loan_id: int, payload: LoanPatch) -> dict[str, Any]:
    data = payload.model_dump(exclude_unset=True)
    with db.session() as conn:
        existing = conn.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Crédit introuvable")
        name = data["name"].strip() if "name" in data and data["name"] else existing["name"]
        fixed_end = data["fixed_rate_end_date"] if "fixed_rate_end_date" in data else existing["fixed_rate_end_date"]
        linked_acc = data["linked_checking_account_id"] if "linked_checking_account_id" in data else existing["linked_checking_account_id"]
        loan_iban = "".join(str(data["loan_iban"] or "").split()).upper() if "loan_iban" in data else existing["loan_iban"]
        match_kw = str(data["match_keyword"] or "").strip() if "match_keyword" in data else existing["match_keyword"]
        notes = str(data["notes"] or "") if "notes" in data else existing["notes"]
        conn.execute(
            """
            UPDATE loans
            SET name = ?, fixed_rate_end_date = ?, linked_checking_account_id = ?,
                loan_iban = ?, match_keyword = ?, notes = ?
            WHERE id = ?
            """,
            (name, fixed_end or None, linked_acc, loan_iban, match_kw, notes, loan_id),
        )
    all_loans = LoanService(db).get_all_loans_with_schedule()
    return next((l for l in all_loans if l["id"] == loan_id), {"updated": True})


@app.get("/api/loans/{loan_id}/detect-transactions")
def detect_loan_transactions(loan_id: int) -> dict[str, Any]:
    res = LoanService(db).detect_transactions_for_loan(loan_id)
    if not res:
        raise HTTPException(status_code=404, detail="Crédit introuvable")
    return res


@app.post("/api/loans/{loan_id}/apply-detected-events")
def apply_loan_detected_events(loan_id: int, payload: LoanApplyEventsPayload) -> dict[str, Any]:
    added = 0
    with db.session() as conn:
        if not conn.execute("SELECT id FROM loans WHERE id = ?", (loan_id,)).fetchone():
            raise HTTPException(status_code=404, detail="Crédit introuvable")
        for ev in payload.events:
            conn.execute(
                """
                INSERT INTO loan_events (loan_id, event_date, event_type, amount, new_value, notes)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (loan_id, ev.event_date, ev.event_type, ev.amount, ev.new_value, ev.notes),
            )
            added += 1
    LoanService(db).get_all_loans_with_schedule()
    return {"added": added}


@app.get("/api/market-rates")
def get_market_rates() -> dict[str, Any]:
    return InterestRateService(db).get_rates(auto_refresh_if_stale=False)


@app.post("/api/market-rates/refresh")
def refresh_market_rates() -> dict[str, Any]:
    return InterestRateService(db).refresh_rates()


# ------------------------------------------------------------------
# Real Estate Assets (Maison / Immobilier)
# ------------------------------------------------------------------
@app.get("/api/real-estate")
def list_real_estate() -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute(
            "SELECT * FROM real_estate_assets ORDER BY estimated_value DESC, id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/real-estate")
def create_real_estate(payload: RealEstateCreate) -> dict[str, Any]:
    now = utc_now_iso()
    val_date = payload.valuation_date or datetime.now(timezone.utc).date().isoformat()
    purchase_price = payload.purchase_price if payload.purchase_price > 0 else payload.estimated_value
    with db.session() as conn:
        cur = conn.execute(
            """
            INSERT INTO real_estate_assets
                (name, purchase_price, estimated_value, purchase_date, valuation_date, notes, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.name.strip(),
                round(float(purchase_price), 2),
                round(float(payload.estimated_value), 2),
                payload.purchase_date or None,
                val_date,
                payload.notes.strip(),
                now,
                now,
            ),
        )
        row = conn.execute("SELECT * FROM real_estate_assets WHERE id = ?", (cur.lastrowid,)).fetchone()
    summary = _compute_summary_numbers()
    _record_net_worth_snapshot(summary)
    HomeAssistantNotifier().publish_sensors(summary)
    return dict(row)


@app.patch("/api/real-estate/{asset_id}")
def update_real_estate(asset_id: int, payload: RealEstatePatch) -> dict[str, Any]:
    with db.session() as conn:
        existing = conn.execute("SELECT * FROM real_estate_assets WHERE id = ?", (asset_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Bien immobilier introuvable")
        name = payload.name.strip() if payload.name is not None else existing["name"]
        purchase_price = (
            round(float(payload.purchase_price), 2)
            if payload.purchase_price is not None
            else existing["purchase_price"]
        )
        estimated_value = (
            round(float(payload.estimated_value), 2)
            if payload.estimated_value is not None
            else existing["estimated_value"]
        )
        purchase_date = payload.purchase_date if payload.purchase_date is not None else existing["purchase_date"]
        valuation_date = (
            payload.valuation_date
            if payload.valuation_date is not None
            else (datetime.now(timezone.utc).date().isoformat() if payload.estimated_value is not None else existing["valuation_date"])
        )
        notes = payload.notes.strip() if payload.notes is not None else existing["notes"]
        now = utc_now_iso()
        conn.execute(
            """
            UPDATE real_estate_assets
            SET name = ?, purchase_price = ?, estimated_value = ?, purchase_date = ?, valuation_date = ?, notes = ?, updated_at = ?
            WHERE id = ?
            """,
            (name, purchase_price, estimated_value, purchase_date, valuation_date, notes, now, asset_id),
        )
        row = conn.execute("SELECT * FROM real_estate_assets WHERE id = ?", (asset_id,)).fetchone()
    summary = _compute_summary_numbers()
    _record_net_worth_snapshot(summary)
    HomeAssistantNotifier().publish_sensors(summary)
    return dict(row)


@app.delete("/api/real-estate/{asset_id}")
def delete_real_estate(asset_id: int) -> dict[str, Any]:
    with db.session() as conn:
        conn.execute("DELETE FROM real_estate_assets WHERE id = ?", (asset_id,))
    summary = _compute_summary_numbers()
    _record_net_worth_snapshot(summary)
    HomeAssistantNotifier().publish_sensors(summary)
    return {"deleted": True}


# ------------------------------------------------------------------
# Analytics (Stacked Bar Charts by Category for Expenses & Income)
# ------------------------------------------------------------------
@app.get("/api/analytics")
def get_analytics(
    period: str = Query("12m"),  # "6m", "12m", "24m", "all", or "YYYY"
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: int | None = None,
    exclude_transfers: bool = Query(True),
    exclude_investments: bool = Query(False),
    mode: str = Query("category", pattern="^(category|fixed_vs_variable|fixed_only|variable_only)$"),
) -> dict[str, Any]:
    clauses = ["1=1"]
    params: list[Any] = []

    if account_id is not None:
        clauses.append("t.account_id = ?")
        params.append(account_id)
    if exclude_transfers:
        clauses.append("COALESCE(c.kind, 'expense') != 'transfer'")
    if exclude_investments:
        clauses.append("COALESCE(c.kind, 'expense') != 'investment'")

    df = (date_from or "").strip()[:10]
    dt = (date_to or "").strip()[:10]
    has_custom_range = False
    if len(df) == 10 and df[4] == "-" and df[7] == "-":
        clauses.append("t.booking_date >= ?")
        params.append(df)
        has_custom_range = True
    if len(dt) == 10 and dt[4] == "-" and dt[7] == "-":
        clauses.append("t.booking_date <= ?")
        params.append(dt)
        has_custom_range = True

    p = (period or "12m").strip().lower()
    if not has_custom_range and len(p) == 4 and p.isdigit():
        clauses.append("substr(t.booking_date, 1, 4) = ?")
        params.append(p)

    where_sql = " AND ".join(clauses)
    with db.session() as conn:
        available_years = [
            r["y"]
            for r in conn.execute(
                "SELECT DISTINCT substr(booking_date, 1, 4) AS y FROM transactions ORDER BY y DESC"
            ).fetchall()
            if r["y"]
        ]

        raw_txs = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT
                    t.id,
                    substr(t.booking_date, 1, 7) AS month,
                    t.booking_date,
                    t.amount,
                    t.counterparty,
                    t.description,
                    t.category_id,
                    COALESCE(c.name, 'Non catégorisé') AS cat_name,
                    COALESCE(c.color, '#64748b') AS cat_color
                FROM transactions t
                LEFT JOIN categories c ON t.category_id = c.id
                WHERE {where_sql} AND t.amount != 0
                ORDER BY t.booking_date ASC
                """,
                params,
            ).fetchall()
        ]

    rec_svc = RecurringService(db)
    fixed_map = rec_svc.classify_fixed_transactions(raw_txs)
    fixed_monthly_threshold = rec_svc.get_active_monthly_threshold()

    all_months = sorted({r["month"] for r in raw_txs if r["month"]})
    if has_custom_range:
        selected_months = all_months
    elif p in ("6m", "12m", "24m"):
        limit_m = int(p[:-1])
        selected_months = all_months[-limit_m:]
    else:
        selected_months = all_months
    selected_set = set(selected_months)

    in_period = [r for r in raw_txs if r["month"] in selected_set]

    # Compute fixed vs variable totals on full period before mode filtering (for KPIs)
    fixed_exp_total = round(sum(abs(float(r["amount"])) for r in in_period if float(r["amount"]) < 0 and r["id"] in fixed_map), 2)
    var_exp_total = round(sum(abs(float(r["amount"])) for r in in_period if float(r["amount"]) < 0 and r["id"] not in fixed_map), 2)
    all_exp_total = round(fixed_exp_total + var_exp_total, 2)
    fixed_exp_pct = round((fixed_exp_total / all_exp_total) * 100.0, 1) if all_exp_total > 0 else 0.0

    fixed_inc_total = round(sum(float(r["amount"]) for r in in_period if float(r["amount"]) > 0 and r["id"] in fixed_map), 2)
    var_inc_total = round(sum(float(r["amount"]) for r in in_period if float(r["amount"]) > 0 and r["id"] not in fixed_map), 2)

    def build_series(direction: str, series_mode: str = mode) -> dict[str, Any]:
        dir_rows = [
            r for r in in_period
            if (float(r["amount"]) < 0 if direction == "expense" else float(r["amount"]) > 0)
        ]
        if series_mode == "fixed_only":
            dir_rows = [r for r in dir_rows if r["id"] in fixed_map]
        elif series_mode == "variable_only":
            dir_rows = [r for r in dir_rows if r["id"] not in fixed_map]

        cat_totals: dict[str, dict[str, Any]] = {}
        month_bucket: dict[tuple[str, str, bool], dict[str, Any]] = {}

        for r in dir_rows:
            is_fixed = r["id"] in fixed_map
            if series_mode == "fixed_vs_variable":
                if direction == "expense":
                    cname = "🔁 Coûts fixes (Abonnements)" if is_fixed else "🛒 Dépenses variables"
                    ccolor = "#6366f1" if is_fixed else "#f59e0b"
                else:
                    cname = "🔁 Revenus fixes (Salaire / Réguliers)" if is_fixed else "✨ Revenus ponctuels"
                    ccolor = "#10b981" if is_fixed else "#06b6d4"
                cid = None
                f_mode = "fixed" if is_fixed else "variable"
            else:
                cname = r["cat_name"]
                ccolor = r["cat_color"]
                cid = r["category_id"]
                f_mode = "fixed" if is_fixed else "variable"

            val = abs(float(r["amount"]))
            if cname not in cat_totals:
                cat_totals[cname] = {
                    "category_id": cid,
                    "name": cname,
                    "color": ccolor,
                    "fixed_filter": f_mode if series_mode != "category" else "all",
                    "total": 0.0,
                }
            cat_totals[cname]["total"] = round(cat_totals[cname]["total"] + val, 2)

            mk = (r["month"], cname, is_fixed)
            if mk not in month_bucket:
                month_bucket[mk] = {
                    "category_id": cid,
                    "name": cname,
                    "color": ccolor,
                    "is_fixed": is_fixed,
                    "fixed_filter": f_mode,
                    "amount": 0.0,
                }
            month_bucket[mk]["amount"] = round(month_bucket[mk]["amount"] + val, 2)

        if series_mode == "fixed_vs_variable":
            sorted_cats = sorted(cat_totals.values(), key=lambda x: 0 if x["fixed_filter"] == "fixed" else 1)
        else:
            sorted_cats = sorted(cat_totals.values(), key=lambda x: x["total"], reverse=True)
        cat_order = {c["name"]: idx for idx, c in enumerate(sorted_cats)}

        bars = []
        for m in selected_months:
            segs = [v for (mm, _, _), v in month_bucket.items() if mm == m]
            # Always stack fixed segments together at the bottom of each bar, variable above!
            segs.sort(key=lambda s: (0 if s.get("is_fixed") else 1, cat_order.get(s["name"], 999)))
            m_total = round(sum(s["amount"] for s in segs), 2)
            m_fixed = round(sum(s["amount"] for s in segs if s.get("is_fixed")), 2)
            bars.append({"month": m, "total": m_total, "fixed_total": m_fixed, "segments": segs})

        grand_total = round(sum(b["total"] for b in bars), 2)
        for c in sorted_cats:
            c["pct"] = round((c["total"] / grand_total) * 100.0, 1) if grand_total > 0 else 0.0
            c["monthly_avg"] = round(c["total"] / len(selected_months), 2) if selected_months else 0.0

        return {
            "total": grand_total,
            "categories": sorted_cats,
            "bars": bars,
        }

    expenses = build_series("expense")
    expenses_by_category = expenses if mode == "category" else build_series("expense", "category")
    income = build_series("income")
    income_by_category = income if mode == "category" else build_series("income", "category")
    n_months = max(1, len(selected_months))
    net_savings = round(income["total"] - expenses["total"], 2)
    savings_rate = round((net_savings / income["total"]) * 100.0, 1) if income["total"] > 0 else 0.0

    return {
        "period": period,
        "date_from": df if has_custom_range and df else None,
        "date_to": dt if has_custom_range and dt else None,
        "mode": mode,
        "months": selected_months,
        "available_years": available_years,
        "expenses": expenses,
        "expenses_by_category": expenses_by_category,
        "income": income,
        "income_by_category": income_by_category,
        "summary": {
            "total_income": income["total"],
            "total_expenses": expenses["total"],
            "net_savings": net_savings,
            "savings_rate_pct": savings_rate,
            "avg_monthly_income": round(income["total"] / n_months, 2),
            "avg_monthly_expenses": round(expenses["total"] / n_months, 2),
            "months_count": len(selected_months),
            "fixed_monthly_threshold": fixed_monthly_threshold,
            "fixed_expenses_total": fixed_exp_total,
            "variable_expenses_total": var_exp_total,
            "fixed_expenses_pct": fixed_exp_pct,
            "avg_monthly_fixed_expenses": round(fixed_exp_total / n_months, 2),
            "fixed_income_total": fixed_inc_total,
            "variable_income_total": var_inc_total,
        },
    }


# ------------------------------------------------------------------
# Sync Logs & Demo Data Controls
# ------------------------------------------------------------------
@app.get("/api/sync-runs")
def list_sync_runs(limit: int = 30) -> list[dict[str, Any]]:
    with db.session() as conn:
        rows = conn.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/demo/seed")
def api_seed_demo() -> dict[str, Any]:
    return seed_demo_data(db)


class ResetDataPayload(BaseModel):
    keep_eb_connections: bool = True


@app.post("/api/admin/reset-data")
def api_reset_data(payload: ResetDataPayload) -> dict[str, Any]:
    """Wipe financial data for a clean restart while keeping keys, API config, categories & rules."""
    with db.session() as conn:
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


@app.get("/api/admin/backup.db")
def download_sqlite_backup() -> Response:
    """Create a WAL-consistent hot backup of the SQLite database using sqlite3.backup()."""
    import sqlite3 as _sqlite3
    import tempfile as _tempfile

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    tmp_file = Path(_tempfile.gettempdir()) / f"hafinance_backup_{ts}.db"
    try:
        with db.connect() as src:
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


@app.post("/api/demo/clear")
def api_clear_demo() -> dict[str, Any]:
    return clear_demo_data(db)
