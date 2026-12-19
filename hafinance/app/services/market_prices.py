"""Market price updater by ISIN or Ticker using public Yahoo Finance endpoints (no API key needed)."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone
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

    def fetch_price_history(
        self, ticker: str, range_str: str = "5y", interval: str = "1d"
    ) -> tuple[list[tuple[str, float]], str] | None:
        """Fetch historical daily/weekly close prices from Yahoo Finance chart API.

        Returns ([(price_date_iso, close_price), ...], currency) or None.
        """
        try:
            with httpx.Client(timeout=20.0, headers=HEADERS) as client:
                resp = client.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}",
                    params={"range": range_str, "interval": interval},
                )
                if resp.status_code != 200:
                    return None
                data = resp.json()
        except Exception as exc:
            logger.warning("Yahoo history échoué pour %s (%s): %s", ticker, range_str, exc)
            return None

        results = (data.get("chart") or {}).get("result") or []
        if not results:
            return None
        r0 = results[0]
        meta = r0.get("meta") or {}
        currency = str(meta.get("currency") or "EUR").upper()
        timestamps = r0.get("timestamp") or []
        closes = ((r0.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []

        by_date: dict[str, float] = {}
        for ts, cl in zip(timestamps, closes):
            if cl is None:
                continue
            try:
                val = round(float(cl), 4)
                if val <= 0:
                    continue
                d_iso = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
                by_date[d_iso] = val
            except Exception:
                continue

        # Ensure regularMarketPrice is included for latest trading day if present
        reg_price = meta.get("regularMarketPrice")
        if reg_price is not None and timestamps:
            try:
                val = round(float(reg_price), 4)
                if val > 0:
                    last_d = datetime.fromtimestamp(timestamps[-1], tz=timezone.utc).date().isoformat()
                    by_date[last_d] = val
            except Exception:
                pass

        if not by_date:
            return None
        return sorted(by_date.items()), currency

    def refresh_all_prices(self, full_history: bool = False) -> dict[str, Any]:
        started_at = utc_now_iso()
        with self.db.session() as conn:
            securities = conn.execute("SELECT id, isin, ticker, name FROM securities").fetchall()
            hist_counts = {
                int(r["security_id"]): int(r["cnt"])
                for r in conn.execute(
                    "SELECT security_id, COUNT(*) AS cnt FROM price_history GROUP BY security_id"
                ).fetchall()
            }

        updated = 0
        history_points_saved = 0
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

            # Automatically fetch 5 years of daily history on first sync (or when full_history=True)
            need_full = full_history or hist_counts.get(int(sec["id"]), 0) < 30
            hist_res = self.fetch_price_history(ticker, range_str="5y" if need_full else "1mo", interval="1d")
            if hist_res:
                points, currency = hist_res
                price_date, price = points[-1]
                with self.db.session() as conn:
                    conn.execute(
                        "UPDATE securities SET last_price = ?, last_price_date = ?, currency = ? WHERE id = ?",
                        (price, price_date, currency, sec["id"]),
                    )
                    conn.executemany(
                        """
                        INSERT INTO price_history (security_id, price_date, close_price, currency)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(security_id, price_date)
                        DO UPDATE SET close_price = excluded.close_price
                        """,
                        [(sec["id"], d_iso, p_val, currency) for d_iso, p_val in points],
                    )
                history_points_saved += len(points)
                updated += 1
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
            history_points_saved += 1
            updated += 1

        # Also update investment account balances based on latest positions
        self.recalculate_investment_account_balances()

        status = "success" if not failed else ("partial" if updated > 0 else "error")
        msg = (
            f"{updated}/{len(securities)} cours mis à jour ({history_points_saved} points d'historique)."
            + (f" Échecs: {', '.join(failed)}" if failed else "")
        )
        self.db.log_sync_run(
            source="market_prices",
            status=status,
            items_imported=updated,
            items_skipped=len(failed),
            message=msg,
            started_at=started_at,
        )
        return {
            "status": status,
            "updated": updated,
            "total": len(securities),
            "history_points": history_points_saved,
            "failed": failed,
            "message": msg,
        }

    def get_securities_history(
        self,
        period: str = "1y",
        security_id: int | None = None,
        account_id: int | None = None,
    ) -> dict[str, Any]:
        """Return historical price series for active held securities over the requested period."""
        period_days = {
            "1m": 31,
            "3m": 92,
            "6m": 183,
            "1y": 366,
            "3y": 365 * 3 + 1,
            "5y": 365 * 5 + 2,
            "max": None,
        }
        days = period_days.get(period, 366)
        cutoff = (date.today() - timedelta(days=days)).isoformat() if days else None

        holdings = self.get_portfolio_holdings(account_id=account_id)
        # Aggregate holdings by security_id (in case same ETF is held across parent + child accounts)
        sec_meta: dict[int, dict[str, Any]] = {}
        for h in holdings:
            sid = int(h["security_id"])
            if security_id is not None and sid != security_id:
                continue
            if sid not in sec_meta:
                sec_meta[sid] = {
                    "security_id": sid,
                    "isin": h["isin"],
                    "ticker": h["ticker"],
                    "name": h["name"],
                    "currency": h["currency"],
                    "quantity": 0.0,
                    "cost_basis": 0.0,
                    "current_price": h["current_price"],
                }
            sec_meta[sid]["quantity"] += float(h["quantity"])
            sec_meta[sid]["cost_basis"] += float(h["cost_basis"])

        # Sort securities by descending current market value so the largest holding sits at the bottom of stacked charts
        sorted_meta = sorted(
            sec_meta.values(),
            key=lambda m: float(m["quantity"]) * float(m["current_price"] or 0.0),
            reverse=True,
        )

        palette = ["#3b82f6", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899", "#06b6d4", "#ef4444", "#84cc16"]
        series_list: list[dict[str, Any]] = []
        raw_prices_by_sid: dict[int, dict[str, float]] = {}
        first_price_by_sid: dict[int, float] = {}
        qty_by_sid: dict[int, float] = {}
        all_dates_set: set[str] = set()

        with self.db.session() as conn:
            for idx, meta in enumerate(sorted_meta):
                sid = meta["security_id"]
                if cutoff:
                    rows = conn.execute(
                        "SELECT price_date, close_price FROM price_history WHERE security_id = ? AND price_date >= ? ORDER BY price_date ASC",
                        (sid, cutoff),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT price_date, close_price FROM price_history WHERE security_id = ? ORDER BY price_date ASC",
                        (sid,),
                    ).fetchall()

                qty = float(meta["quantity"])
                qty_by_sid[sid] = qty
                raw_pts = [
                    {
                        "date": r["price_date"],
                        "price": round(float(r["close_price"]), 4),
                        "value": round(float(r["close_price"]) * qty, 2),
                    }
                    for r in rows
                ]
                if raw_pts:
                    raw_prices_by_sid[sid] = {p["date"]: p["price"] for p in raw_pts}
                    first_price_by_sid[sid] = raw_pts[0]["price"]
                    for p in raw_pts:
                        all_dates_set.add(p["date"])

                pts = raw_pts
                # Downsample gently to <= 180 points while preserving first & last exact points
                if len(pts) > 180:
                    step = (len(pts) - 1) / 179.0
                    sampled = [pts[int(round(i * step))] for i in range(180)]
                    sampled[-1] = pts[-1]
                    pts = sampled

                start_p = pts[0]["price"] if pts else 0.0
                end_p = pts[-1]["price"] if pts else meta["current_price"]
                ret_pct = round(((end_p - start_p) / start_p) * 100.0, 2) if start_p > 0 else 0.0
                avg_cost = round(meta["cost_basis"] / qty, 4) if qty > 0 else 0.0
                cost_basis = round(meta["cost_basis"], 2)

                series_list.append(
                    {
                        "security_id": sid,
                        "isin": meta["isin"],
                        "ticker": meta["ticker"],
                        "name": meta["name"],
                        "currency": meta["currency"],
                        "avg_cost": avg_cost,
                        "cost_basis": cost_basis,
                        "quantity": round(qty, 6),
                        "color": palette[idx % len(palette)],
                        "start_price": start_p,
                        "end_price": end_p,
                        "start_value": round(start_p * qty, 2),
                        "end_value": round(end_p * qty, 2),
                        "period_return_pct": ret_pct,
                        "points_count": len(pts),
                        "points": pts,
                    }
                )

        # Build unified quantity-weighted portfolio timeline with forward/initial-fill to avoid exchange-holiday dips
        all_dates = sorted(all_dates_set)
        included_series = [s for s in series_list if s["security_id"] in raw_prices_by_sid]
        weighted_points: list[dict[str, Any]] = []

        if all_dates and included_series:
            last_known = {s["security_id"]: first_price_by_sid[s["security_id"]] for s in included_series}
            full_weighted: list[dict[str, Any]] = []
            for dt in all_dates:
                vals: dict[str, float] = {}
                total_val = 0.0
                for s in included_series:
                    sid = s["security_id"]
                    p = raw_prices_by_sid[sid].get(dt)
                    if p is not None:
                        last_known[sid] = p
                    val = round(last_known[sid] * qty_by_sid[sid], 2)
                    vals[str(sid)] = val
                    total_val += val
                full_weighted.append(
                    {
                        "date": dt,
                        "total_value": round(total_val, 2),
                        "values": vals,
                    }
                )

            if len(full_weighted) > 180:
                step = (len(full_weighted) - 1) / 179.0
                sampled_w = [full_weighted[int(round(i * step))] for i in range(180)]
                sampled_w[-1] = full_weighted[-1]
                weighted_points = sampled_w
            else:
                weighted_points = full_weighted

        w_start = weighted_points[0]["total_value"] if weighted_points else 0.0
        w_end = weighted_points[-1]["total_value"] if weighted_points else 0.0
        w_diff = round(w_end - w_start, 2)
        w_ret_pct = round((w_diff / w_start) * 100.0, 2) if w_start > 0 else 0.0
        total_cost_basis = round(sum(s["cost_basis"] for s in included_series), 2)

        return {
            "period": period,
            "series": series_list,
            "portfolio_weighted": {
                "total_cost_basis": total_cost_basis,
                "start_value": w_start,
                "end_value": w_end,
                "period_diff_eur": w_diff,
                "period_return_pct": w_ret_pct,
                "points_count": len(weighted_points),
                "points": weighted_points,
            },
        }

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
