"""Per-account 30 / 60 / 90-day cashflow forecast engine.

Projects daily checking/savings balances forward using:
1. Confirmed active recurring expenses (weekly, monthly, quarterly, yearly — exact calendar cadence)
2. Confirmed active recurring incomes
3. Optional auto-detected recurring incomes (e.g. Salary, Kindergeld not yet formally registered)
4. Optional recurring internal standing orders when inspecting an individual account
   (automatically excluded in all-accounts aggregate where internal transfers cancel out)

Also tracks per-account user alert thresholds and exposes lowest-balance point ("creux de trésorerie")
for Dashboard charts and Home Assistant sensors.
"""

from __future__ import annotations

import re
import statistics
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from app.database import Database, db as default_db
from app.services.recurring import (
    MAX_OVERDUE_DAYS,
    RecurringService,
    _add_months_cal,
    classify_cadence,
    normalize_merchant_key,
)

_REFUND_CAT_RE = re.compile(r"remboursement|retour|refund", re.IGNORECASE)


def _advance_occurrence(d: date, frequency: str) -> date:
    if frequency == "weekly":
        return d + timedelta(days=7)
    if frequency == "quarterly":
        return _add_months_cal(d, 3)
    if frequency == "yearly":
        return _add_months_cal(d, 12)
    return _add_months_cal(d, 1)


def project_occurrences(
    last_date_str: str | None,
    frequency: str,
    start_date: date,
    end_date: date,
) -> list[date]:
    """Generate all calendar occurrences within [start_date, end_date] strictly after `last_date_str`."""
    if not last_date_str:
        return []
    try:
        cur = date.fromisoformat(str(last_date_str)[:10])
    except ValueError:
        return []

    # Never double-count a transaction already booked today or in the past: always step at least once
    cur = _advance_occurrence(cur, frequency)
    guard = 0
    while cur < start_date and guard < 200:
        cur = _advance_occurrence(cur, frequency)
        guard += 1

    out: list[date] = []
    while cur <= end_date and guard < 400:
        out.append(cur)
        cur = _advance_occurrence(cur, frequency)
        guard += 1
    return out


class CashflowForecastService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    @staticmethod
    def _threshold_key(account_id: int | None) -> str:
        return f"cashflow_threshold_{account_id if account_id is not None else 'all'}"

    def get_threshold(self, account_id: int | None) -> float | None:
        raw = self.db.get_setting(self._threshold_key(account_id), "")
        if raw is None or str(raw).strip() == "":
            return None
        try:
            return round(float(raw), 2)
        except ValueError:
            return None

    def set_threshold(self, account_id: int | None, threshold: float | None) -> float | None:
        key = self._threshold_key(account_id)
        if threshold is None:
            self.db.set_setting(key, "")
            return None
        val = round(float(threshold), 2)
        self.db.set_setting(key, f"{val:.2f}")
        return val

    def _detect_unregistered_recurring_incomes(
        self,
        conn: Any,
        account_ids: set[int],
        confirmed_income_keys: set[tuple[int | None, str]],
        today: date,
    ) -> list[dict[str, Any]]:
        """Detect active recurring positive credits (e.g. Salary, Kindergeld) not already in confirmed_incomes."""
        if not account_ids:
            return []
        cutoff = (today - timedelta(days=400)).isoformat()
        ph = ",".join("?" for _ in account_ids)
        rows = [
            dict(r)
            for r in conn.execute(
                f"""
                SELECT
                    t.id, t.account_id, a.name AS account_name,
                    t.booking_date, t.amount, t.counterparty, t.description,
                    COALESCE(c.name, 'Revenus') AS category_name,
                    COALESCE(c.color, '#10b981') AS category_color,
                    COALESCE(c.kind, 'income') AS category_kind
                FROM transactions t
                JOIN accounts a ON t.account_id = a.id
                LEFT JOIN categories c ON t.category_id = c.id
                WHERE t.account_id IN ({ph})
                  AND t.amount > 0
                  AND t.booking_date >= ?
                  AND NOT (t.tx_type IN ('virement_interne', 'vente_actions') OR (COALESCE(t.tx_type, '') = '' AND COALESCE(c.kind, 'income') = 'transfer'))
                ORDER BY t.booking_date ASC
                """,
                [*sorted(account_ids), cutoff],
            ).fetchall()
        ]

        grouped: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            if _REFUND_CAT_RE.search(r.get("category_name") or ""):
                continue
            key = normalize_merchant_key(r.get("counterparty") or "", r.get("description") or "")
            if len(key) < 3:
                continue
            if (r["account_id"], key) in confirmed_income_keys or (None, key) in confirmed_income_keys:
                continue
            grouped[(int(r["account_id"]), key)].append(r)

        detected: list[dict[str, Any]] = []
        for (acc_id, mkey), items in grouped.items():
            if len(items) < 2:
                continue
            amts = sorted(float(it["amount"]) for it in items)
            base_idx = min(len(amts) - 1, max(0, (len(amts) - 1) // 3))
            base_ref = amts[base_idx] if len(amts) >= 3 else amts[0]
            if base_ref <= 0:
                continue
            low = min(base_ref - 2.0, base_ref * 0.75)
            high = max(base_ref + 2.0, base_ref * 5.0)
            # Include bonus months for cadence & last_date tracking so salary never goes "overdue"
            consistent = [it for it in items if low <= float(it["amount"]) <= high]
            if len(consistent) < 2:
                continue
            dates = [date.fromisoformat(str(it["booking_date"])[:10]) for it in consistent]
            cad = classify_cadence(dates)
            if not cad:
                continue
            freq, _ = cad
            last_d = max(dates)
            if (today - last_d).days > MAX_OVERDUE_DAYS.get(freq, 65):
                continue
            latest = consistent[-1]
            # Project conservatively from regular (non-bonus) months so bonuses don't inflate forecasts
            regular = [it for it in consistent if abs(float(it["amount"]) - base_ref) <= max(2.0, base_ref * 0.25)]
            ref_pool = regular[-3:] if regular else consistent[-3:]
            est_amt = round(float(statistics.median([float(it["amount"]) for it in ref_pool])), 2)
            detected.append(
                {
                    "name": (latest.get("counterparty") or latest.get("description") or mkey).strip()[:60],
                    "account_id": acc_id,
                    "account_name": latest.get("account_name") or "",
                    "frequency": freq,
                    "expected_amount": est_amt,
                    "last_date": last_d.isoformat(),
                    "direction": "income",
                    "source_kind": "detected_income",
                    "category_name": latest.get("category_name") or "Revenus",
                    "category_color": latest.get("category_color") or "#10b981",
                }
            )
        return detected

    def _detect_recurring_standing_transfers(
        self,
        conn: Any,
        account_id: int,
        existing_signatures: set[tuple[int, str, int]],
        today: date,
    ) -> list[dict[str, Any]]:
        """For a single account view, detect steady monthly internal standing orders (e.g. Perso -> Commun)."""
        cutoff = (today - timedelta(days=200)).isoformat()
        rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT
                    t.id, t.account_id, a.name AS account_name,
                    t.booking_date, t.amount, t.counterparty, t.description,
                    COALESCE(c.name, 'Virements internes') AS category_name,
                    COALESCE(c.color, '#64748b') AS category_color
                FROM transactions t
                JOIN accounts a ON t.account_id = a.id
                LEFT JOIN categories c ON t.category_id = c.id
                WHERE t.account_id = ?
                  AND t.booking_date >= ?
                  AND (t.tx_type = 'virement_interne' OR (COALESCE(t.tx_type, '') = '' AND COALESCE(c.kind, 'expense') = 'transfer'))
                  AND t.amount != 0
                ORDER BY t.booking_date ASC
                """,
                (account_id, cutoff),
            ).fetchall()
        ]
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            direction = "income" if float(r["amount"]) > 0 else "expense"
            mkey = normalize_merchant_key(r.get("counterparty") or "", r.get("description") or "")
            if len(mkey) < 2:
                mkey = f"transfer_{round(abs(float(r['amount'])))}"
            grouped[(direction, mkey)].append(r)

        detected: list[dict[str, Any]] = []
        for (direction, mkey), items in grouped.items():
            if len(items) < 2:
                continue
            abs_amts = [abs(float(it["amount"])) for it in items]
            med = statistics.median(abs_amts)
            if med <= 0:
                continue
            # Tight ±5% tolerance for standing orders
            consistent = [it for it in items if abs(abs(float(it["amount"])) - med) <= max(1.0, med * 0.05)]
            if len(consistent) < 2:
                continue
            dates = [date.fromisoformat(str(it["booking_date"])[:10]) for it in consistent]
            cad = classify_cadence(dates)
            if not cad or cad[0] not in ("weekly", "monthly"):
                continue
            freq = cad[0]
            last_d = max(dates)
            if (today - last_d).days > MAX_OVERDUE_DAYS.get(freq, 65):
                continue
            sig = (account_id, direction, int(round(med)))
            if sig in existing_signatures:
                continue
            latest = consistent[-1]
            cp_label = (latest.get("counterparty") or latest.get("description") or "Virement récurrent").strip()[:50]
            detected.append(
                {
                    "name": f"Virement permanent — {cp_label}",
                    "account_id": account_id,
                    "account_name": latest.get("account_name") or "",
                    "frequency": freq,
                    "expected_amount": round(med, 2),
                    "last_date": last_d.isoformat(),
                    "direction": direction,
                    "source_kind": "detected_transfer",
                    "category_name": latest.get("category_name") or "Virements internes",
                    "category_color": latest.get("category_color") or "#64748b",
                }
            )
        return detected

    def get_forecast(
        self,
        *,
        days: int = 60,
        account_id: int | None = None,
        include_detected_incomes: bool = True,
        as_of: date | None = None,
    ) -> dict[str, Any]:
        today = as_of or date.today()
        horizon = max(7, min(365, int(days)))
        end_date = today + timedelta(days=horizon)

        with self.db.session() as conn:
            cash_accounts = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, name, institution, account_type, iban, currency, balance
                    FROM accounts
                    WHERE is_active = 1 AND account_type IN ('checking', 'savings')
                    ORDER BY CASE account_type WHEN 'checking' THEN 0 ELSE 1 END, balance DESC, id ASC
                    """
                ).fetchall()
            ]

        acc_by_id = {int(a["id"]): a for a in cash_accounts}
        for a in cash_accounts:
            a["threshold"] = self.get_threshold(int(a["id"]))

        if account_id is not None and int(account_id) in acc_by_id:
            selected_ids = {int(account_id)}
            selected_account_id: int | None = int(account_id)
            starting_balance = round(float(acc_by_id[int(account_id)]["balance"] or 0.0), 2)
        else:
            selected_ids = set(acc_by_id.keys())
            selected_account_id = None
            starting_balance = round(sum(float(a["balance"] or 0.0) for a in cash_accounts), 2)

        threshold = self.get_threshold(selected_account_id)

        # 1. Load confirmed recurring expenses & incomes
        rec_overview = RecurringService(self.db).get_overview(lookback_months=12)
        scheduled_sources: list[dict[str, Any]] = []
        confirmed_income_keys: set[tuple[int | None, str]] = set()
        existing_signatures: set[tuple[int, str, int]] = set()

        def _register_confirmed(item: dict[str, Any], direction: str) -> None:
            if not item.get("is_active", 1) or item.get("is_overdue"):
                return
            item_acc_id = item.get("account_id")
            if selected_account_id is not None:
                if item_acc_id is None or int(item_acc_id) != selected_account_id:
                    return
            elif item_acc_id is not None and int(item_acc_id) not in selected_ids:
                return

            amt = round(abs(float(item.get("expected_amount") or 0.0)), 2)
            if amt <= 0:
                return
            last_d = item.get("last_date")
            if not last_d and item.get("next_expected_date"):
                # Back-compute synthetic last_date when only next_expected_date exists
                try:
                    nd = date.fromisoformat(str(item["next_expected_date"])[:10])
                    freq = item.get("frequency") or "monthly"
                    if freq == "weekly":
                        last_d = (nd - timedelta(days=7)).isoformat()
                    elif freq == "quarterly":
                        last_d = _add_months_cal(nd, -3).isoformat()
                    elif freq == "yearly":
                        last_d = _add_months_cal(nd, -12).isoformat()
                    else:
                        last_d = _add_months_cal(nd, -1).isoformat()
                except ValueError:
                    return

            if direction == "income":
                nk = normalize_merchant_key(item.get("name") or "", item.get("match_pattern") or "")
                confirmed_income_keys.add((int(item_acc_id) if item_acc_id is not None else None, nk))
                pat_base = (item.get("match_pattern") or "").split("::")[0].strip().lower()
                if pat_base and not pat_base.startswith("mref:"):
                    confirmed_income_keys.add((int(item_acc_id) if item_acc_id is not None else None, pat_base))

            if item_acc_id is not None:
                existing_signatures.add((int(item_acc_id), direction, int(round(amt))))

            scheduled_sources.append(
                {
                    "name": item.get("name") or "Récurrent",
                    "account_id": int(item_acc_id) if item_acc_id is not None else None,
                    "account_name": item.get("account_name") or (acc_by_id[int(item_acc_id)]["name"] if item_acc_id in acc_by_id else ""),
                    "frequency": item.get("frequency") or "monthly",
                    "expected_amount": amt,
                    "last_date": last_d,
                    "direction": direction,
                    "source_kind": "confirmed_income" if direction == "income" else "confirmed_expense",
                    "category_name": item.get("category_name") or "Non catégorisé",
                    "category_color": item.get("category_color") or ("#10b981" if direction == "income" else "#64748b"),
                }
            )

        for exp in rec_overview.get("confirmed", []):
            _register_confirmed(exp, "expense")
        for inc in rec_overview.get("confirmed_incomes", []):
            _register_confirmed(inc, "income")

        # 2. Optional auto-detected recurring incomes & per-account recurring standing transfers
        with self.db.session() as conn:
            if include_detected_incomes and selected_ids:
                scheduled_sources.extend(
                    self._detect_unregistered_recurring_incomes(conn, selected_ids, confirmed_income_keys, today)
                )
            if selected_account_id is not None:
                scheduled_sources.extend(
                    self._detect_recurring_standing_transfers(conn, selected_account_id, existing_signatures, today)
                )

        # 3. Expand all calendar occurrences inside [today, end_date]
        events: list[dict[str, Any]] = []
        for src in scheduled_sources:
            occ_dates = project_occurrences(src["last_date"], src["frequency"], today, end_date)
            for occ in occ_dates:
                signed_amt = src["expected_amount"] if src["direction"] == "income" else -src["expected_amount"]
                events.append(
                    {
                        "date": occ.isoformat(),
                        "days_until": (occ - today).days,
                        "name": src["name"],
                        "account_id": src["account_id"],
                        "account_name": src["account_name"],
                        "amount": round(signed_amt, 2),
                        "abs_amount": round(abs(signed_amt), 2),
                        "direction": src["direction"],
                        "frequency": src["frequency"],
                        "source_kind": src["source_kind"],
                        "category_name": src["category_name"],
                        "category_color": src["category_color"],
                    }
                )

        # Sort chronologically; on the same day, credit inflows first then smaller debits before big debits
        events.sort(key=lambda e: (e["date"], 0 if e["amount"] >= 0 else 1, -e["abs_amount"], e["name"]))

        events_by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ev in events:
            events_by_day[ev["date"]].append(ev)

        # 4. Build daily balance curve & pinpoint exact min/max/breach dates
        running = starting_balance
        points: list[dict[str, Any]] = []
        min_balance = starting_balance
        min_balance_date = today.isoformat()
        max_balance = starting_balance
        max_balance_date = today.isoformat()
        first_breach_date: str | None = None
        eff_alert_level = threshold if threshold is not None else 0.0

        for day_offset in range(0, horizon + 1):
            cur_d = today + timedelta(days=day_offset)
            iso_d = cur_d.isoformat()
            day_evs = events_by_day.get(iso_d, [])
            day_delta = 0.0
            for ev in day_evs:
                running = round(running + ev["amount"], 2)
                day_delta = round(day_delta + ev["amount"], 2)
                ev["running_balance"] = running
            if running < min_balance:
                min_balance = running
                min_balance_date = iso_d
            if running > max_balance:
                max_balance = running
                max_balance_date = iso_d
            if first_breach_date is None and running < eff_alert_level:
                first_breach_date = iso_d

            points.append(
                {
                    "date": iso_d,
                    "balance": running,
                    "delta": day_delta,
                    "events_count": len(day_evs),
                }
            )

        total_inflows = round(sum(e["amount"] for e in events if e["amount"] > 0), 2)
        total_outflows = round(sum(abs(e["amount"]) for e in events if e["amount"] < 0), 2)
        net_change = round(total_inflows - total_outflows, 2)
        ending_balance = round(starting_balance + net_change, 2)

        return {
            "as_of": today.isoformat(),
            "end_date": end_date.isoformat(),
            "days": horizon,
            "selected_account_id": selected_account_id,
            "include_detected_incomes": bool(include_detected_incomes),
            "threshold": threshold,
            "accounts": cash_accounts,
            "summary": {
                "starting_balance": starting_balance,
                "ending_balance": ending_balance,
                "min_balance": round(min_balance, 2),
                "min_balance_date": min_balance_date,
                "max_balance": round(max_balance, 2),
                "max_balance_date": max_balance_date,
                "total_inflows": total_inflows,
                "total_outflows": total_outflows,
                "net_change": net_change,
                "events_count": len(events),
                "below_threshold": first_breach_date is not None,
                "first_breach_date": first_breach_date,
                "alert_level": eff_alert_level,
            },
            "points": points,
            "events": events,
        }
