"""Exact German Baufinanzierung (Annuitätendarlehen) amortization engine.

Computes monthly interest/principal split, supports Sondertilgungen (extra repayments),
rate changes, payment changes, and updates the linked loan account balance automatically.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from typing import Any

from app.database import Database, db as default_db, utc_now_iso


def _add_months(d: date, months: int) -> date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    # Clamp day to end of month
    for day in (d.day, 30, 29, 28):
        try:
            return date(y, m, day)
        except ValueError:
            continue
    return date(y, m, 28)


def compute_amortization_schedule(
    initial_principal: float,
    annual_interest_rate: float,
    monthly_payment: float,
    start_date_str: str,
    events: list[dict[str, Any]] | None = None,
    as_of: date | None = None,
    max_months: int = 480,
    fixed_rate_end_date: str | None = None,
) -> dict[str, Any]:
    """Simulate a German annuity mortgage month-by-month."""
    today = as_of or date.today()
    start = datetime.strptime(start_date_str[:10], "%Y-%m-%d").date()
    fixed_end = (
        datetime.strptime(fixed_rate_end_date[:10], "%Y-%m-%d").date()
        if fixed_rate_end_date
        else None
    )

    sorted_events = sorted(events or [], key=lambda e: str(e.get("event_date", "")))
    event_idx = 0

    balance = float(initial_principal)
    rate = float(annual_interest_rate)
    payment = float(monthly_payment)

    schedule: list[dict[str, Any]] = []
    current_balance = balance
    balance_at_fixed_end: float | None = balance if fixed_end else None
    interest_paid_to_date = 0.0
    principal_paid_to_date = 0.0
    sondertilgung_to_date = 0.0
    total_sondertilgung_all = 0.0
    total_interest_all = 0.0
    months_elapsed = 0

    for month_num in range(1, max_months + 1):
        if balance <= 0.01:
            break
        pay_date = _add_months(start, month_num)

        # Apply any loan events occurring before or on pay_date
        extra_repayment = 0.0
        extra_repayment_to_date = 0.0
        while event_idx < len(sorted_events):
            ev = sorted_events[event_idx]
            ev_date = datetime.strptime(str(ev["event_date"])[:10], "%Y-%m-%d").date()
            if ev_date <= pay_date:
                etype = ev.get("event_type")
                if etype == "sondertilgung":
                    amt = min(balance, max(0.0, float(ev.get("amount") or 0.0)))
                    balance -= amt
                    extra_repayment += amt
                    if ev_date <= today:
                        extra_repayment_to_date += amt
                elif etype == "rate_change" and ev.get("new_value") is not None:
                    rate = float(ev["new_value"])
                elif etype == "payment_change" and ev.get("new_value") is not None:
                    payment = float(ev["new_value"])
                event_idx += 1
            else:
                break

        monthly_interest = round(balance * (rate / 100.0) / 12.0, 2)
        if payment <= monthly_interest and balance > 0:
            # Avoid infinite loop on invalid negative amortization config
            principal_part = 0.0
            actual_payment = monthly_interest
        else:
            principal_part = round(min(balance, payment - monthly_interest), 2)
            actual_payment = round(monthly_interest + principal_part, 2)

        balance = round(max(0.0, balance - principal_part), 2)
        total_interest_all += monthly_interest
        total_sondertilgung_all += extra_repayment

        row = {
            "month": month_num,
            "date": pay_date.isoformat(),
            "payment": actual_payment,
            "interest": monthly_interest,
            "principal": principal_part,
            "sondertilgung": round(extra_repayment, 2),
            "remaining_balance": balance,
            "annual_rate": rate,
            "is_past": pay_date <= today,
        }
        schedule.append(row)

        if pay_date <= today:
            current_balance = balance
            interest_paid_to_date += monthly_interest
            principal_paid_to_date += principal_part + extra_repayment
            sondertilgung_to_date += extra_repayment
            months_elapsed = month_num
        elif extra_repayment_to_date > 0:
            # Sondertilgung already occurred between the last installment and today:
            # immediately deduct it from current_balance without waiting for next month's pay_date!
            current_balance = round(max(0.0, current_balance - extra_repayment_to_date), 2)
            principal_paid_to_date += extra_repayment_to_date
            sondertilgung_to_date += extra_repayment_to_date

        if fixed_end is not None and pay_date <= fixed_end:
            balance_at_fixed_end = balance

    # If the loan is already completely paid off before fixed_end, balance_at_fixed_end is 0
    if fixed_end is not None and schedule and datetime.strptime(schedule[-1]["date"], "%Y-%m-%d").date() <= fixed_end:
        balance_at_fixed_end = 0.0

    payoff_date = schedule[-1]["date"] if schedule else start_date_str
    remaining_months = max(0, len(schedule) - months_elapsed)
    remaining_interest = round(max(0.0, total_interest_all - interest_paid_to_date), 2)
    progress_pct = (
        round(((initial_principal - current_balance) / initial_principal) * 100.0, 2)
        if initial_principal > 0
        else 100.0
    )

    # Compact yearly summary for clean charts
    yearly: dict[str, dict[str, Any]] = {}
    for row in schedule:
        yr = row["date"][:4]
        if yr not in yearly:
            yearly[yr] = {
                "year": yr,
                "interest": 0.0,
                "principal": 0.0,
                "sondertilgung": 0.0,
                "remaining_balance": row["remaining_balance"],
            }
        yearly[yr]["interest"] = round(yearly[yr]["interest"] + row["interest"], 2)
        yearly[yr]["principal"] = round(yearly[yr]["principal"] + row["principal"], 2)
        yearly[yr]["sondertilgung"] = round(yearly[yr]["sondertilgung"] + row["sondertilgung"], 2)
        yearly[yr]["remaining_balance"] = row["remaining_balance"]

    return {
        "current_balance": round(current_balance, 2),
        "initial_principal": round(initial_principal, 2),
        "progress_pct": progress_pct,
        "interest_paid_to_date": round(interest_paid_to_date, 2),
        "principal_paid_to_date": round(principal_paid_to_date, 2),
        "sondertilgung_to_date": round(sondertilgung_to_date, 2),
        "total_sondertilgung": round(total_sondertilgung_all, 2),
        "remaining_interest": remaining_interest,
        "total_interest": round(total_interest_all, 2),
        "balance_at_fixed_end": round(balance_at_fixed_end, 2) if balance_at_fixed_end is not None else None,
        "payoff_date": payoff_date,
        "remaining_months": remaining_months,
        "monthly_payment": round(payment, 2),
        "current_rate": round(rate, 4),
        "yearly_summary": list(yearly.values()),
        "past_payments": [r for r in schedule if r["is_past"]],
        "next_payments": [r for r in schedule if not r["is_past"]][:12],
    }


class LoanService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def get_all_loans_with_schedule(self) -> list[dict[str, Any]]:
        with self.db.session() as conn:
            loans = conn.execute("SELECT * FROM loans ORDER BY id ASC").fetchall()
            result = []
            for loan in loans:
                events = [
                    dict(e)
                    for e in conn.execute(
                        "SELECT * FROM loan_events WHERE loan_id = ? ORDER BY event_date ASC",
                        (loan["id"],),
                    ).fetchall()
                ]
                calc = compute_amortization_schedule(
                    initial_principal=loan["initial_principal"],
                    annual_interest_rate=loan["annual_interest_rate"],
                    monthly_payment=loan["monthly_payment"],
                    start_date_str=loan["start_date"],
                    events=events,
                    fixed_rate_end_date=loan["fixed_rate_end_date"],
                )
                # Keep linked liability account balance synchronized (stored as negative value)
                if loan["account_id"]:
                    conn.execute(
                        "UPDATE accounts SET balance = ?, balance_updated_at = ? WHERE id = ?",
                        (-abs(calc["current_balance"]), utc_now_iso(), loan["account_id"]),
                    )
                item = dict(loan)
                item["events"] = events
                item["computed"] = calc
                result.append(item)
        return result

    def simulate_loan(
        self,
        loan_id: int,
        *,
        annual_sondertilgung: float = 0.0,
        annual_sondertilgung_month: int = 6,
        max_annual_sondertilgung: float | None = None,
        one_time_sondertilgung: float = 0.0,
        new_monthly_payment: float | None = None,
        post_fixed_rate: float | None = None,
        as_of: date | None = None,
    ) -> dict[str, Any] | None:
        """Compare current loan trajectory vs simulated Sondertilgungen / payment / refinancing rate."""
        with self.db.session() as conn:
            loan = conn.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
            if not loan:
                return None
            base_events = [
                dict(e)
                for e in conn.execute(
                    "SELECT * FROM loan_events WHERE loan_id = ? ORDER BY event_date ASC",
                    (loan_id,),
                ).fetchall()
            ]

        today = as_of or date.today()
        fixed_end_str = loan["fixed_rate_end_date"]

        # Optional post-fixed-rate stress test applied on the month following fixed_rate_end_date
        post_fixed_events: list[dict[str, Any]] = []
        if fixed_end_str and post_fixed_rate is not None:
            fe_date = datetime.strptime(fixed_end_str[:10], "%Y-%m-%d").date()
            if fe_date >= today:
                post_fixed_events.append(
                    {
                        "event_date": _add_months(fe_date, 1).replace(day=1).isoformat(),
                        "event_type": "rate_change",
                        "new_value": float(post_fixed_rate),
                    }
                )

        # Baseline with current rate kept forever (for refinancing impact comparison)
        baseline_same_rate = compute_amortization_schedule(
            initial_principal=loan["initial_principal"],
            annual_interest_rate=loan["annual_interest_rate"],
            monthly_payment=loan["monthly_payment"],
            start_date_str=loan["start_date"],
            events=base_events,
            as_of=today,
            fixed_rate_end_date=fixed_end_str,
        )

        # Baseline with simulated post-fixed-rate (apples-to-apples benchmark)
        baseline = compute_amortization_schedule(
            initial_principal=loan["initial_principal"],
            annual_interest_rate=loan["annual_interest_rate"],
            monthly_payment=loan["monthly_payment"],
            start_date_str=loan["start_date"],
            events=[*base_events, *post_fixed_events],
            as_of=today,
            fixed_rate_end_date=fixed_end_str,
        )

        # Build simulated future events
        sim_events: list[dict[str, Any]] = [*base_events, *post_fixed_events]
        next_month = _add_months(today, 1)

        if one_time_sondertilgung > 0:
            sim_events.append(
                {
                    "event_date": today.isoformat(),
                    "event_type": "sondertilgung",
                    "amount": float(one_time_sondertilgung),
                }
            )

        if new_monthly_payment is not None and new_monthly_payment > 0:
            if abs(float(new_monthly_payment) - baseline["monthly_payment"]) >= 0.01:
                sim_events.append(
                    {
                        "event_date": next_month.replace(day=1).isoformat(),
                        "event_type": "payment_change",
                        "new_value": float(new_monthly_payment),
                    }
                )

        effective_annual = max(0.0, float(annual_sondertilgung))
        was_capped = False
        if max_annual_sondertilgung is not None and max_annual_sondertilgung > 0 and effective_annual > max_annual_sondertilgung:
            effective_annual = float(max_annual_sondertilgung)
            was_capped = True

        if effective_annual > 0:
            m = max(1, min(12, int(annual_sondertilgung_month)))
            start_year = today.year if m > today.month else today.year + 1
            for yr in range(start_year, start_year + 40):
                sim_events.append(
                    {
                        "event_date": date(yr, m, 15).isoformat(),
                        "event_type": "sondertilgung",
                        "amount": effective_annual,
                    }
                )

        simulated = compute_amortization_schedule(
            initial_principal=loan["initial_principal"],
            annual_interest_rate=loan["annual_interest_rate"],
            monthly_payment=loan["monthly_payment"],
            start_date_str=loan["start_date"],
            events=sim_events,
            as_of=today,
            fixed_rate_end_date=fixed_end_str,
        )

        interest_saved = round(baseline["total_interest"] - simulated["total_interest"], 2)
        months_saved = max(0, int(baseline["remaining_months"]) - int(simulated["remaining_months"]))
        extra_sondertilgung_total = round(
            max(0.0, simulated["total_sondertilgung"] - baseline["total_sondertilgung"]), 2
        )
        fixed_end_diff = (
            round(baseline["balance_at_fixed_end"] - simulated["balance_at_fixed_end"], 2)
            if baseline["balance_at_fixed_end"] is not None and simulated["balance_at_fixed_end"] is not None
            else None
        )
        cur_rate = float(baseline_same_rate["current_rate"])
        # Germany Abgeltungssteuer (25% + 5.5% Soli = 26.375%) equivalent gross pre-tax yield
        equiv_gross_pct = round(cur_rate / (1.0 - 0.26375), 2) if cur_rate > 0 else 0.0
        refinance_rate_impact = round(baseline["total_interest"] - baseline_same_rate["total_interest"], 2)

        return {
            "loan_id": loan_id,
            "loan_name": loan["name"],
            "start_date": loan["start_date"],
            "fixed_rate_end_date": fixed_end_str,
            "params": {
                "annual_sondertilgung": round(effective_annual, 2),
                "annual_sondertilgung_month": annual_sondertilgung_month,
                "max_annual_sondertilgung": max_annual_sondertilgung,
                "was_capped": was_capped,
                "one_time_sondertilgung": round(float(one_time_sondertilgung), 2),
                "new_monthly_payment": round(float(new_monthly_payment), 2) if new_monthly_payment else baseline["monthly_payment"],
                "post_fixed_rate": round(float(post_fixed_rate), 3) if post_fixed_rate is not None else cur_rate,
            },
            "baseline": baseline,
            "simulated": simulated,
            "comparison": {
                "interest_saved": interest_saved,
                "months_saved": months_saved,
                "fixed_end_balance_diff": fixed_end_diff,
                "extra_sondertilgung_total": extra_sondertilgung_total,
                "interest_saved_per_euro": round(interest_saved / extra_sondertilgung_total, 2)
                if extra_sondertilgung_total > 0
                else 0.0,
                "guaranteed_net_return_pct": round(cur_rate, 3),
                "equivalent_gross_savings_pct": equiv_gross_pct,
                "refinance_rate_impact_eur": refinance_rate_impact,
            },
        }

    @staticmethod
    def _parse_de_amount(raw: str) -> float | None:
        s = (raw or "").strip().replace(" ", "")
        if not s:
            return None
        if "," in s and "." in s:
            s = s.replace(".", "").replace(",", ".")
        elif "," in s:
            s = s.replace(",", ".")
        try:
            return round(float(s), 2)
        except ValueError:
            return None

    @staticmethod
    def _extract_tx_ibans(raw_json_str: str | None, description: str) -> set[str]:
        ibans: set[str] = set()
        if raw_json_str:
            try:
                raw = json.loads(raw_json_str)
            except Exception:
                raw = None
            if isinstance(raw, dict):
                for side in ("creditor_account", "debtor_account"):
                    obj = raw.get(side)
                    if isinstance(obj, dict):
                        v = "".join(str(obj.get("iban") or obj.get("bban") or "").split()).upper()
                        if v:
                            ibans.add(v)
                for k in ("counterparty_iban", "iban_gegenkonto", "gegenkonto_iban", "iban_beguenstigter", "iban_auftraggeber"):
                    v = "".join(str(raw.get(k) or "").split()).upper()
                    if v:
                        ibans.add(v)
        if description:
            for m in re.finditer(r"\b([A-Z]{2}\d{2}[A-Z0-9]{11,30})\b", description.upper().replace(" ", "")):
                ibans.add(m.group(1))
        return ibans

    def detect_transactions_for_loan(self, loan_id: int) -> dict[str, Any] | None:
        """Scan bank transactions linked by loan IBAN and/or contract keyword to detect
        installments (Zinsen/Tilgung), payment changes, intercalary interest, and Sondertilgungen.
        """
        with self.db.session() as conn:
            loan = conn.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
            if not loan:
                return None
            existing_events = [
                dict(e)
                for e in conn.execute(
                    "SELECT * FROM loan_events WHERE loan_id = ? ORDER BY event_date ASC",
                    (loan_id,),
                ).fetchall()
            ]

            start_dt = datetime.strptime(str(loan["start_date"])[:10], "%Y-%m-%d").date()
            lookback_start = (start_dt - timedelta(days=35)).isoformat()

            params: list[Any] = [lookback_start]
            acc_filter_sql = ""
            if loan["linked_checking_account_id"]:
                acc_filter_sql = " AND t.account_id = ?"
                params.append(int(loan["linked_checking_account_id"]))
            else:
                acc_filter_sql = " AND a.account_type IN ('checking', 'savings')"

            rows = conn.execute(
                f"""
                SELECT
                    t.id, t.account_id, a.name AS account_name, t.booking_date,
                    t.amount, t.counterparty, t.description, t.raw_json
                FROM transactions t
                JOIN accounts a ON t.account_id = a.id
                WHERE t.amount < 0
                  AND t.booking_date >= ?
                  {acc_filter_sql}
                ORDER BY t.booking_date ASC, t.id ASC
                """,
                params,
            ).fetchall()

        loan_iban_clean = "".join(str(loan["loan_iban"] or "").split()).upper()
        keyword = str(loan["match_keyword"] or "").strip()
        keyword_low = keyword.lower()
        generic_kw = keyword_low in ("", "ing", "ing-diba", "ing diba", "kredit", "darlehen")

        # Pass 1: find direct matches (by IBAN or explicit contract keyword) and auto-discover ING contract numbers
        tx_ibans_map: dict[int, set[str]] = {}
        discovered_contracts: set[str] = set()
        direct_matched_ids: set[int] = set()

        for r in rows:
            desc = str(r["description"] or "")
            cp = str(r["counterparty"] or "")
            blob_low = f"{cp} {desc}".lower()
            ibans = self._extract_tx_ibans(r["raw_json"], desc)
            tx_ibans_map[int(r["id"])] = ibans

            is_etf_noise = any(tok in blob_low for tok in ("sparplan", "isin ", "direkt-depot", "wertpapier", "etf "))
            iban_hit = bool(loan_iban_clean and loan_iban_clean in ibans)

            kw_hit = False
            if not is_etf_noise:
                if keyword_low and not generic_kw and keyword_low in blob_low:
                    kw_hit = True
                elif generic_kw:
                    # Generic keyword ('ING') -> require explicit mortgage markers to avoid false positives
                    has_bank = (not keyword_low) or (keyword_low in blob_low) or ("ing-diba" in blob_low) or ("ing diba" in blob_low)
                    has_loan_marker = any(m in blob_low for m in ("zinsen", "tilgung", "sondertilgung", "darlehen", "baufinanz"))
                    if has_bank and has_loan_marker:
                        kw_hit = True

            if iban_hit or kw_hit:
                direct_matched_ids.add(int(r["id"]))
                # Auto-discover 8-12 digit ING loan contract number from matched description
                m_ct = re.search(r"(?:ing-?diba(?:\s+ag)?|darlehen)\s+(\d{8,12})\b", desc, re.IGNORECASE)
                if m_ct:
                    discovered_contracts.add(m_ct.group(1))

        # Pass 2: if a contract number was discovered via IBAN on recent EB txs, also match older Finanzguru txs carrying it!
        matched_rows = []
        for r in rows:
            tid = int(r["id"])
            desc = str(r["description"] or "")
            cp = str(r["counterparty"] or "")
            blob_low = f"{cp} {desc}".lower()
            is_etf_noise = any(tok in blob_low for tok in ("sparplan", "isin ", "direkt-depot", "wertpapier", "etf "))
            contract_hit = (not is_etf_noise) and any(ct in desc for ct in discovered_contracts)
            if tid in direct_matched_ids or contract_hit:
                matched_rows.append(r)

        # Classify each matched transaction and extract Zinsen / Tilgung + running remaining balance
        detected_items: list[dict[str, Any]] = []
        base_monthly = float(loan["monthly_payment"])
        running_bal = float(loan["initial_principal"])
        annual_rate = float(loan["annual_interest_rate"])

        for r in matched_rows:
            desc = str(r["description"] or "")
            cp = str(r["counterparty"] or "")
            blob_low = f"{cp} {desc}".lower()
            amt = round(abs(float(r["amount"])), 2)

            m_z = re.search(r"zinsen\s*[:=]?\s*([\d.,]+)", desc, re.IGNORECASE)
            m_t = re.search(r"tilgung\s*[:=]?\s*([\d.,]+)", desc, re.IGNORECASE)
            zinsen = self._parse_de_amount(m_z.group(1)) if m_z else None
            tilgung = self._parse_de_amount(m_t.group(1)) if m_t else None

            if zinsen is not None and tilgung is not None:
                kind = "installment"
                interest = zinsen
                principal = tilgung
                running_bal = round(max(0.0, running_bal - tilgung), 2)
            elif zinsen is not None and tilgung is None and abs(zinsen - amt) <= 1.0:
                kind = "interest_only"
                interest = amt
                principal = 0.0
            elif "sondertilgung" in blob_low:
                kind = "sondertilgung"
                interest = 0.0
                principal = amt
                running_bal = round(max(0.0, running_bal - amt), 2)
            elif abs(amt - base_monthly) <= max(2.0, base_monthly * 0.02):
                kind = "installment"
                interest = None
                principal = None
                est_int = round(running_bal * (annual_rate / 100.0) / 12.0, 2)
                est_prin = max(0.0, round(amt - est_int, 2))
                running_bal = round(max(0.0, running_bal - est_prin), 2)
            else:
                kind = "sondertilgung"
                interest = 0.0
                principal = amt
                running_bal = round(max(0.0, running_bal - amt), 2)

            detected_items.append(
                {
                    "tx_id": int(r["id"]),
                    "booking_date": r["booking_date"],
                    "account_name": r["account_name"],
                    "counterparty": cp,
                    "description": desc,
                    "amount": amt,
                    "kind": kind,
                    "interest": interest,
                    "principal": principal,
                    "remaining_balance": running_bal,
                    "matched_by_iban": bool(loan_iban_clean and loan_iban_clean in tx_ibans_map.get(int(r["id"]), set())),
                }
            )

        # Detect missing loan_events (payment changes & Sondertilgungen)
        def _has_similar_event(etype: str, dt_str: str, val: float, tol_val: float = 1.0, tol_days: int = 40) -> bool:
            target_dt = datetime.strptime(dt_str[:10], "%Y-%m-%d").date()
            for ev in existing_events:
                if ev["event_type"] != etype:
                    continue
                ev_dt = datetime.strptime(str(ev["event_date"])[:10], "%Y-%m-%d").date()
                ev_val = float(ev["amount"] if etype == "sondertilgung" else (ev["new_value"] or 0.0))
                if abs((ev_dt - target_dt).days) <= tol_days and abs(ev_val - val) <= tol_val:
                    return True
            return False

        proposed_events: list[dict[str, Any]] = []
        running_payment = base_monthly
        for item in detected_items:
            if item["kind"] == "installment":
                if abs(item["amount"] - running_payment) >= 0.50:
                    if not _has_similar_event("payment_change", item["booking_date"], item["amount"], tol_val=0.50):
                        proposed_events.append(
                            {
                                "event_date": item["booking_date"],
                                "event_type": "payment_change",
                                "amount": 0.0,
                                "new_value": item["amount"],
                                "notes": f"Mensualité détectée ({running_payment:.2f} € → {item['amount']:.2f} €)",
                                "tx_id": item["tx_id"],
                            }
                        )
                    running_payment = item["amount"]
            elif item["kind"] == "sondertilgung":
                if not _has_similar_event("sondertilgung", item["booking_date"], item["amount"], tol_val=1.0, tol_days=5):
                    proposed_events.append(
                        {
                            "event_date": item["booking_date"],
                            "event_type": "sondertilgung",
                            "amount": item["amount"],
                            "new_value": None,
                            "notes": f"Sondertilgung détectée ({item['booking_date']})",
                            "tx_id": item["tx_id"],
                        }
                    )

        # Compute exact real reconciliation from parsed Zinsen/Tilgung + Sondertilgungen
        computed = compute_amortization_schedule(
            initial_principal=loan["initial_principal"],
            annual_interest_rate=loan["annual_interest_rate"],
            monthly_payment=loan["monthly_payment"],
            start_date_str=loan["start_date"],
            events=existing_events,
            fixed_rate_end_date=loan["fixed_rate_end_date"],
        )

        installments = [it for it in detected_items if it["kind"] == "installment"]
        sondertilgungen = [it for it in detected_items if it["kind"] == "sondertilgung"]
        interest_only = [it for it in detected_items if it["kind"] == "interest_only"]

        all_have_tilgung = bool(installments) and all(it["principal"] is not None for it in installments)
        real_tilgung = round(sum(float(it["principal"] or 0.0) for it in installments), 2) if all_have_tilgung else None
        real_st = round(sum(float(it["amount"]) for it in sondertilgungen), 2)
        real_interest = round(sum(float(it["interest"] or 0.0) for it in detected_items if it["interest"] is not None), 2)
        real_principal_paid = round((real_tilgung or 0.0) + real_st, 2) if all_have_tilgung else None
        real_remaining = (
            round(float(loan["initial_principal"]) - real_principal_paid, 2)
            if real_principal_paid is not None
            else None
        )
        diff_eur = (
            round(real_remaining - float(computed["current_balance"]), 2)
            if real_remaining is not None
            else None
        )

        return {
            "loan_id": loan_id,
            "loan_iban": loan_iban_clean,
            "match_keyword": keyword,
            "discovered_contracts": sorted(discovered_contracts),
            "matched_transactions": detected_items,
            "proposed_events": proposed_events,
            "reconciliation": {
                "matched_count": len(detected_items),
                "installments_count": len(installments),
                "sondertilgungen_count": len(sondertilgungen),
                "interest_only_count": len(interest_only),
                "all_have_tilgung_split": all_have_tilgung,
                "real_tilgung_paid": real_tilgung,
                "real_sondertilgung_paid": real_st,
                "real_principal_paid": real_principal_paid,
                "real_interest_paid": real_interest,
                "real_remaining_balance": real_remaining,
                "computed_remaining_balance": computed["current_balance"],
                "diff_eur": diff_eur,
            },
        }

    def sync_detected_events_for_all_loans(self) -> int:
        """Auto-apply newly detected bank Sondertilgungen & payment changes on bank-linked loans."""
        with self.db.session() as conn:
            linked_loans = [
                dict(r)
                for r in conn.execute(
                    "SELECT id FROM loans WHERE COALESCE(TRIM(loan_iban), '') != '' OR linked_checking_account_id IS NOT NULL"
                ).fetchall()
            ]
        total_added = 0
        for loan in linked_loans:
            det = self.detect_transactions_for_loan(int(loan["id"]))
            props = (det or {}).get("proposed_events") or []
            if not props:
                continue
            with self.db.session() as conn:
                for ev in props:
                    conn.execute(
                        """
                        INSERT INTO loan_events (loan_id, event_date, event_type, amount, new_value, notes)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            int(loan["id"]),
                            ev["event_date"],
                            ev["event_type"],
                            float(ev.get("amount") or 0.0),
                            ev.get("new_value"),
                            ev.get("notes") or "",
                        ),
                    )
                    total_added += 1
        if total_added > 0:
            self.get_all_loans_with_schedule()
        return total_added
