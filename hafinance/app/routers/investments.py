"""Investments (ING ETF, SG CTO, Sharinbox, Market Prices) routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.database import make_hash, utc_now_iso
from app.routers import compute_summary, get_db, record_snapshot
from app.services.ha_notifier import HomeAssistantNotifier
from app.services.market_prices import MarketPriceService

router = APIRouter()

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


class ManualTradePatch(BaseModel):
    account_id: int | None = None
    trade_date: str | None = None
    trade_type: str | None = Field(None, pattern="^(buy|sell|dividend|fee|transfer_in)$")
    quantity: float | None = None
    unit_price: float | None = None
    fees: float | None = None
    taxes: float | None = None
    total_amount: float | None = None
    notes: str | None = None



# ------------------------------------------------------------------
# Investments (ING ETF + SG CTO + Market Prices)
# ------------------------------------------------------------------
def _upsert_security_and_trade(account_id: int, trade: dict[str, Any]) -> bool:
    now = utc_now_iso()
    isin = trade["isin"].strip().upper()
    with get_db().session() as conn:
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


@router.get("/api/investments/portfolio")
def get_portfolio(account_id: int | None = None) -> dict[str, Any]:
    svc = MarketPriceService(get_db())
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


@router.get("/api/investments/trades")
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
    with get_db().session() as conn:
        return [dict(r) for r in conn.execute(query, params).fetchall()]


@router.post("/api/investments/trades")
def create_manual_trade(payload: ManualTradeCreate) -> dict[str, Any]:
    total = payload.total_amount
    if total == 0.0 and payload.quantity > 0 and payload.unit_price > 0:
        total = round(payload.quantity * payload.unit_price + payload.fees, 2)
    inserted = _upsert_security_and_trade(
        payload.account_id,
        {**payload.model_dump(), "total_amount": total, "source_file": "manual"},
    )
    MarketPriceService(get_db()).recalculate_investment_account_balances()
    return {"inserted": inserted}


@router.patch("/api/investments/trades/{trade_id}")
def update_trade(trade_id: int, payload: ManualTradePatch) -> dict[str, Any]:
    with get_db().session() as conn:
        existing = conn.execute("SELECT * FROM investment_trades WHERE id = ?", (trade_id,)).fetchone()
        if not existing:
            raise HTTPException(status_code=404, detail="Opération boursière introuvable.")

        new_account_id = payload.account_id if payload.account_id is not None else int(existing["account_id"])
        if payload.account_id is not None:
            acc = conn.execute("SELECT id FROM accounts WHERE id = ?", (new_account_id,)).fetchone()
            if not acc:
                raise HTTPException(status_code=404, detail="Compte cible introuvable.")

        new_date = (payload.trade_date or existing["trade_date"]).strip()
        new_type = payload.trade_type or existing["trade_type"]
        new_qty = float(payload.quantity) if payload.quantity is not None else float(existing["quantity"])
        new_price = float(payload.unit_price) if payload.unit_price is not None else float(existing["unit_price"])
        new_fees = float(payload.fees) if payload.fees is not None else float(existing["fees"] or 0.0)
        new_taxes = float(payload.taxes) if payload.taxes is not None else float(existing["taxes"] or 0.0)
        new_notes = payload.notes.strip() if payload.notes is not None else (existing["notes"] or "")

        if payload.total_amount is not None:
            new_total = round(float(payload.total_amount), 2)
        elif (
            new_type != "dividend"
            and new_qty > 0
            and new_price > 0
            and any(v is not None for v in (payload.quantity, payload.unit_price, payload.fees))
        ):
            new_total = round(new_qty * new_price + new_fees, 2)
        else:
            new_total = float(existing["total_amount"])

        conn.execute(
            """
            UPDATE investment_trades
            SET account_id = ?, trade_date = ?, trade_type = ?,
                quantity = ?, unit_price = ?, fees = ?, taxes = ?,
                total_amount = ?, notes = ?
            WHERE id = ?
            """,
            (
                new_account_id,
                new_date,
                new_type,
                new_qty,
                new_price,
                new_fees,
                new_taxes,
                new_total,
                new_notes,
                trade_id,
            ),
        )
        updated = conn.execute(
            """
            SELECT t.*, a.name AS account_name, s.isin, s.name AS security_name, s.ticker
            FROM investment_trades t
            JOIN accounts a ON t.account_id = a.id
            JOIN securities s ON t.security_id = s.id
            WHERE t.id = ?
            """,
            (trade_id,),
        ).fetchone()

    MarketPriceService(get_db()).recalculate_investment_account_balances()
    summary = compute_summary()
    record_snapshot(summary)
    HomeAssistantNotifier().publish_sensors(summary)
    return dict(updated)


@router.delete("/api/investments/trades/{trade_id}")
def delete_trade(trade_id: int) -> dict[str, Any]:
    with get_db().session() as conn:
        conn.execute("DELETE FROM investment_trades WHERE id = ?", (trade_id,))
    MarketPriceService(get_db()).recalculate_investment_account_balances()
    return {"deleted": True}


@router.get("/api/investments/history")
def get_investments_history(
    period: str = Query("1y", pattern="^(1m|3m|6m|1y|3y|5y|max)$"),
    security_id: int | None = None,
    account_id: int | None = None,
) -> dict[str, Any]:
    return MarketPriceService(get_db()).get_securities_history(
        period=period, security_id=security_id, account_id=account_id
    )


@router.post("/api/investments/prices/refresh")
def refresh_market_prices(full_history: bool = Query(False)) -> dict[str, Any]:
    res = MarketPriceService(get_db()).refresh_all_prices(full_history=full_history)
    summary = compute_summary()
    record_snapshot(summary)
    HomeAssistantNotifier().publish_sensors(summary)
    return res


