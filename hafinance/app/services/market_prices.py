"""Market price updater by ISIN or Ticker using public Yahoo Finance endpoints (no API key needed)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx

from app.database import Database, db as default_db, utc_now_iso

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; HAFinance/0.1; +https://github.com/poupipi/HAFinance)",
    "Accept": "application/json",
}

# Preferred European exchanges for EUR-denominated ETFs & French stocks
PREFERRED_SUFFIXES = (".DE", ".PA", ".AS", ".MI", ".F", ".SW", "")


class MarketPriceService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def resolve_ticker_from_isin(self, isin: str) -> str | None:
        try:
            with httpx.Client(timeout=15.0, headers=HEADERS) as client:
                resp = client.get(
                    "https://query1.finance.yahoo.com/v1/finance/search",
                    params={"q": isin, "quotesCount": 10, "newsCount": 0},
                )
                if resp.status_code != 200:
                    return None
                quotes = resp.json().get("quotes", [])
        except Exception as exc:
            logger.warning("Yahoo search échoué pour %s: %s", isin, exc)
            return None

        if not quotes:
            return None

        # Prefer German (.DE) or Paris (.PA) exchanges for EUR pricing
        for suffix in PREFERRED_SUFFIXES:
            for q in quotes:
                sym = str(q.get("symbol") or "")
                if suffix and sym.endswith(suffix):
                    return sym
        return str(quotes[0].get("symbol") or "") or None

    def fetch_latest_price(self, ticker: str) -> tuple[float, str, str] | None:
        """Return (close_price, price_date_iso, currency) or None."""
        try:
            with httpx.Client(timeout=15.0, headers=HEADERS) as client:
                resp = client.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
                    params={"range": "5d", "interval": "1d"},
                )
                if resp.status_code != 200:
                    return None
                data = resp.json()
        except Exception as exc:
            logger.warning("Yahoo chart échoué pour %s: %s", ticker, exc)
            return None

        results = (data.get("chart") or {}).get("result") or []
        if not results:
            return None
        r0 = results[0]
        meta = r0.get("meta") or {}
        currency = str(meta.get("currency") or "EUR").upper()

        price = meta.get("regularMarketPrice")
        timestamps = r0.get("timestamp") or []
        closes = ((r0.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []

        price_date = datetime.now(timezone.utc).date().isoformat()
        if price is None:
            for ts, cl in zip(reversed(timestamps), reversed(closes)):
                if cl is not None:
                    price = cl
                    price_date = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
                    break
        elif timestamps:
            price_date = datetime.fromtimestamp(timestamps[-1], tz=timezone.utc).date().isoformat()

        if price is None:
            return None
        return round(float(price), 4), price_date, currency

    def refresh_all_prices(self) -> dict[str, Any]:
        started_at = utc_now_iso()
        with self.db.session() as conn:
            securities = conn.execute("SELECT id, isin, ticker, name FROM securities").fetchall()

        updated = 0
        failed: list[str] = []

        for sec in securities:
            ticker = sec["ticker"]
            if not ticker:
                ticker = self.resolve_ticker_from_isin(sec["isin"])
                if ticker:
                    with self.db.session() as conn:
                        conn.execute("UPDATE securities SET ticker = ? WHERE id = ?", (ticker, sec["id"]))
            if not ticker:
                failed.append(f"{sec['isin']} (ticker introuvable)")
                continue

            quote = self.fetch_latest_price(ticker)
            if not quote:
                failed.append(f"{sec['isin']}/{ticker} (cours indisponible)")
                continue

            price, price_date, currency = quote
            with self.db.session() as conn:
                conn.execute(
                    "UPDATE securities SET last_price = ?, last_price_date = ?, currency = ? WHERE id = ?",
                    (price, price_date, currency, sec["id"]),
                )
                conn.execute(
                    """
                    INSERT INTO price_history (security_id, price_date, close_price, currency)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(security_id, price_date)
                    DO UPDATE SET close_price = excluded.close_price
                    """,
                    (sec["id"], price_date, price, currency),
                )
            updated += 1

        # Also update investment account balances based on latest positions
        self.recalculate_investment_account_balances()

        status = "success" if not failed else ("partial" if updated > 0 else "error")
        msg = f"{updated}/{len(securities)} cours mis à jour." + (f" Échecs: {', '.join(failed)}" if failed else "")
        self.db.log_sync_run(
            source="market_prices",
            status=status,
            items_imported=updated,
            items_skipped=len(failed),
            message=msg,
            started_at=started_at,
        )
        return {"status": status, "updated": updated, "total": len(securities), "failed": failed, "message": msg}

    def get_portfolio_holdings(self, account_id: int | None = None) -> list[dict[str, Any]]:
        """Compute current holdings, average cost basis (PRU), valuation, unrealized P&L, and dividends."""
        query = """
            SELECT
                t.account_id,
                a.name AS account_name,
                a.institution,
                s.id AS security_id,
                s.isin,
                s.ticker,
                s.name AS security_name,
                s.asset_class,
                s.currency,
                s.last_price,
                s.last_price_date,
                t.trade_date,
                t.trade_type,
                t.quantity,
                t.unit_price,
                t.fees,
                t.taxes,
                t.total_amount
            FROM investment_trades t
            JOIN accounts a ON t.account_id = a.id
            JOIN securities s ON t.security_id = s.id
        """
        params: list[Any] = []
        if account_id is not None:
            query += " WHERE t.account_id = ?"
            params.append(account_id)
        query += " ORDER BY t.trade_date ASC, t.id ASC"

        with self.db.session() as conn:
            rows = conn.execute(query, params).fetchall()

        positions: dict[tuple[int, int], dict[str, Any]] = {}
        for r in rows:
            key = (r["account_id"], r["security_id"])
            if key not in positions:
                positions[key] = {
                    "account_id": r["account_id"],
                    "account_name": r["account_name"],
                    "institution": r["institution"],
                    "security_id": r["security_id"],
                    "isin": r["isin"],
                    "ticker": r["ticker"],
                    "name": r["security_name"],
                    "asset_class": r["asset_class"],
                    "currency": r["currency"],
                    "last_price": r["last_price"],
                    "last_price_date": r["last_price_date"],
                    "quantity": 0.0,
                    "cost_basis": 0.0,
                    "dividends": 0.0,
                    "fees": 0.0,
                    "last_trade_price": 0.0,
                }
            pos = positions[key]
            ttype = r["trade_type"]
            qty = float(r["quantity"] or 0.0)
            total = float(r["total_amount"] or 0.0)
            fees = float(r["fees"] or 0.0)
            uprice = float(r["unit_price"] or 0.0)

            if ttype in ("buy", "transfer_in"):
                pos["quantity"] += qty
                pos["cost_basis"] += total if total > 0 else (qty * uprice + fees)
                pos["fees"] += fees
                if uprice > 0:
                    pos["last_trade_price"] = uprice
            elif ttype == "sell" and pos["quantity"] > 0:
                ratio = min(1.0, qty / pos["quantity"])
                pos["cost_basis"] *= 1.0 - ratio
                pos["quantity"] = max(0.0, pos["quantity"] - qty)
                pos["fees"] += fees
                if uprice > 0:
                    pos["last_trade_price"] = uprice
            elif ttype == "dividend":
                pos["dividends"] += total - float(r["taxes"] or 0.0)
            elif ttype == "fee":
                pos["fees"] += total

        output: list[dict[str, Any]] = []
        for pos in positions.values():
            if pos["quantity"] <= 1e-6:
                continue
            price = pos["last_price"] if pos["last_price"] is not None else pos["last_trade_price"]
            market_value = round(pos["quantity"] * price, 2)
            cost_basis = round(pos["cost_basis"], 2)
            avg_cost = round(cost_basis / pos["quantity"], 4) if pos["quantity"] > 0 else 0.0
            pnl = round(market_value - cost_basis, 2)
            pnl_pct = round((pnl / cost_basis) * 100, 2) if cost_basis > 0 else 0.0
            output.append(
                {
                    **pos,
                    "quantity": round(pos["quantity"], 6),
                    "cost_basis": cost_basis,
                    "avg_cost": avg_cost,
                    "current_price": round(price, 4),
                    "market_value": market_value,
                    "unrealized_pnl": pnl,
                    "unrealized_pnl_pct": pnl_pct,
                    "dividends": round(pos["dividends"], 2),
                    "fees": round(pos["fees"], 2),
                }
            )
        output.sort(key=lambda x: x["market_value"], reverse=True)
        return output

    def recalculate_investment_account_balances(self) -> None:
        holdings = self.get_portfolio_holdings()
        totals_by_acc: dict[int, float] = {}
        for h in holdings:
            totals_by_acc[h["account_id"]] = totals_by_acc.get(h["account_id"], 0.0) + h["market_value"]

        now = utc_now_iso()
        with self.db.session() as conn:
            inv_accounts = conn.execute(
                "SELECT id FROM accounts WHERE account_type = 'investment'"
            ).fetchall()
            for acc in inv_accounts:
                val = round(totals_by_acc.get(acc["id"], 0.0), 2)
                conn.execute(
                    "UPDATE accounts SET balance = ?, balance_updated_at = ? WHERE id = ?",
                    (val, now, acc["id"]),
                )
