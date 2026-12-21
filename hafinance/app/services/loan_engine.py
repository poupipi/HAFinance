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
        "source": "schedule",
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


def compute_bank_backed_schedule(
    initial_principal: float,
    annual_interest_rate: float,
    fallback_monthly_payment: float,
    start_date_str: str,
    matched_transactions: list[dict[str, Any]],
    future_events: list[dict[str, Any]] | None = None,
    as_of: date | None = None,
    max_months: int = 480,
    fixed_rate_end_date: str | None = None,
) -> dict[str, Any]:
    """Compute exact loan KPIs from detected bank transactions + project future amortization from that exact balance.

    Guarantees that `current_balance` ALWAYS equals the last `remaining_balance` of the detected bank transactions.
    """
    today = as_of or date.today()
    fixed_end = (
        datetime.strptime(fixed_rate_end_date[:10], "%Y-%m-%d").date()
        if fixed_rate_end_date
        else None
    )

    init_prin = round(float(initial_principal), 2)
    rate = float(annual_interest_rate)

    # 1. Exact historical figures exclusively from matched bank transactions
    current_balance = round(float(matched_transactions[-1]["remaining_balance"]), 2)
    principal_paid_to_date = round(max(0.0, init_prin - current_balance), 2)
    sondertilgung_to_date = round(
        sum(float(it["amount"]) for it in matched_transactions if it["kind"] == "sondertilgung"),
        2,
    )
    interest_paid_to_date = 0.0
    yearly: dict[str, dict[str, Any]] = {}
    past_payments: list[dict[str, Any]] = []

    installments = [it for it in matched_transactions if it["kind"] == "installment"]
    effective_payment = float(installments[-1]["amount"]) if installments else float(fallback_monthly_payment)
    last_inst_str = installments[-1]["booking_date"] if installments else matched_transactions[-1]["booking_date"]
    last_inst_date = datetime.strptime(str(last_inst_str)[:10], "%Y-%m-%d").date()
    last_tx_date = datetime.strptime(str(matched_transactions[-1]["booking_date"])[:10], "%Y-%m-%d").date()

    balance_at_fixed_end: float | None = current_balance if fixed_end is not None else None

    for idx, it in enumerate(matched_transactions, start=1):
        it_date_str = str(it["booking_date"])[:10]
        it_date = datetime.strptime(it_date_str, "%Y-%m-%d").date()
        yr = it_date_str[:4]
        it_int = float(it["interest"]) if it.get("interest") is not None else 0.0
        if it["kind"] == "installment" and it.get("interest") is None:
            # Estimate interest portion when bank description didn't include explicit ZINSEN
            it_prin_est = float(it["principal"]) if it.get("principal") is not None else 0.0
            it_int = max(0.0, round(float(it["amount"]) - it_prin_est, 2))
        interest_paid_to_date = round(interest_paid_to_date + it_int, 2)

        it_prin = float(it["principal"]) if it.get("principal") is not None else 0.0
        is_st = it["kind"] == "sondertilgung"
        it_bal = round(float(it["remaining_balance"]), 2)

        if yr not in yearly:
            yearly[yr] = {
                "year": yr,
                "interest": 0.0,
                "principal": 0.0,
                "sondertilgung": 0.0,
                "remaining_balance": it_bal,
            }
        yearly[yr]["interest"] = round(yearly[yr]["interest"] + it_int, 2)
        if is_st:
            yearly[yr]["sondertilgung"] = round(yearly[yr]["sondertilgung"] + float(it["amount"]), 2)
        else:
            yearly[yr]["principal"] = round(yearly[yr]["principal"] + it_prin, 2)
        yearly[yr]["remaining_balance"] = it_bal

        if fixed_end is not None and it_date <= fixed_end:
            balance_at_fixed_end = it_bal

        past_payments.append(
            {
                "month": idx,
                "date": it_date_str,
                "payment": round(float(it["amount"]), 2),
                "interest": round(it_int, 2),
                "principal": 0.0 if is_st else round(it_prin, 2),
                "sondertilgung": round(float(it["amount"]), 2) if is_st else 0.0,
                "remaining_balance": it_bal,
                "annual_rate": rate,
                "is_past": True,
            }
        )

    # 2. Future amortization projection starting from exact bank `current_balance`
    sorted_future = sorted(future_events or [], key=lambda e: str(e.get("event_date", "")))
    event_idx = 0
    balance = current_balance
    payment = effective_payment
    remaining_interest = 0.0
    future_sondertilgung = 0.0
    next_payments: list[dict[str, Any]] = []
    remaining_months = 0
    payoff_date = last_tx_date.isoformat()

    for step in range(1, max_months + 1):
        if balance <= 0.01:
            break
        pay_date = _add_months(last_inst_date, step)

        extra_repayment = 0.0
        while event_idx < len(sorted_future):
            ev = sorted_future[event_idx]
            ev_date = datetime.strptime(str(ev["event_date"])[:10], "%Y-%m-%d").date()
            if ev_date <= pay_date:
                etype = ev.get("event_type")
                if etype == "sondertilgung":
                    amt = min(balance, max(0.0, float(ev.get("amount") or 0.0)))
                    balance = round(max(0.0, balance - amt), 2)
                    extra_repayment += amt
                elif etype == "rate_change" and ev.get("new_value") is not None:
                    rate = float(ev["new_value"])
                elif etype == "payment_change" and ev.get("new_value") is not None:
                    payment = float(ev["new_value"])
                event_idx += 1
            else:
                break

        monthly_interest = round(balance * (rate / 100.0) / 12.0, 2)
        if payment <= monthly_interest and balance > 0:
            principal_part = 0.0
            actual_payment = monthly_interest
        else:
            principal_part = round(min(balance, payment - monthly_interest), 2)
            actual_payment = round(monthly_interest + principal_part, 2)

        balance = round(max(0.0, balance - principal_part), 2)
        remaining_interest = round(remaining_interest + monthly_interest, 2)
        future_sondertilgung = round(future_sondertilgung + extra_repayment, 2)
        remaining_months = step
        payoff_date = pay_date.isoformat()

        yr = payoff_date[:4]
        if yr not in yearly:
            yearly[yr] = {
                "year": yr,
                "interest": 0.0,
                "principal": 0.0,
                "sondertilgung": 0.0,
                "remaining_balance": balance,
            }
        yearly[yr]["interest"] = round(yearly[yr]["interest"] + monthly_interest, 2)
        yearly[yr]["principal"] = round(yearly[yr]["principal"] + principal_part, 2)
        yearly[yr]["sondertilgung"] = round(yearly[yr]["sondertilgung"] + extra_repayment, 2)
        yearly[yr]["remaining_balance"] = balance

        if fixed_end is not None and pay_date <= fixed_end:
            balance_at_fixed_end = balance

        if len(next_payments) < 12:
            next_payments.append(
                {
                    "month": len(past_payments) + step,
                    "date": payoff_date,
                    "payment": actual_payment,
                    "interest": monthly_interest,
                    "principal": principal_part,
                    "sondertilgung": round(extra_repayment, 2),
                    "remaining_balance": balance,
                    "annual_rate": rate,
                    "is_past": False,
                }
            )

    if fixed_end is not None and balance <= 0.01 and datetime.strptime(payoff_date, "%Y-%m-%d").date() <= fixed_end:
        balance_at_fixed_end = 0.0

    total_interest_all = round(interest_paid_to_date + remaining_interest, 2)
    total_sondertilgung_all = round(sondertilgung_to_date + future_sondertilgung, 2)
    progress_pct = (
        round(((init_prin - current_balance) / init_prin) * 100.0, 2)
        if init_prin > 0
        else 100.0
    )

    return {
        "source": "bank",
        "bank_transactions_count": len(matched_transactions),
        "current_balance": current_balance,
        "initial_principal": init_prin,
        "progress_pct": progress_pct,
        "interest_paid_to_date": round(interest_paid_to_date, 2),
        "principal_paid_to_date": principal_paid_to_date,
        "sondertilgung_to_date": sondertilgung_to_date,
        "total_sondertilgung": total_sondertilgung_all,
        "remaining_interest": remaining_interest,
        "total_interest": total_interest_all,
        "balance_at_fixed_end": round(balance_at_fixed_end, 2) if balance_at_fixed_end is not None else None,
        "payoff_date": payoff_date,
        "remaining_months": remaining_months,
        "monthly_payment": round(effective_payment, 2),
        "current_rate": round(float(annual_interest_rate), 4),
        "yearly_summary": [yearly[k] for k in sorted(yearly.keys())],
        "past_payments": past_payments,
        "next_payments": next_payments,
    }


class LoanService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def get_all_loans_with_schedule(self) -> list[dict[str, Any]]:
        with self.db.session() as conn:
            loans = conn.execute("SELECT * FROM loans ORDER BY id ASC").fetchall()
            result = []
            for loan in loans:
                detected_items, discovered_contracts = self._detect_bank_transactions(conn, loan)
                if detected_items:
                    calc = compute_bank_backed_schedule(
                        initial_principal=loan["initial_principal"],
                        annual_interest_rate=loan["annual_interest_rate"],
                        fallback_monthly_payment=loan["monthly_payment"],
                        start_date_str=loan["start_date"],
                        matched_transactions=detected_items,
                        fixed_rate_end_date=loan["fixed_rate_end_date"],
                    )
                else:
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
                item["events"] = []
                item["matched_transactions"] = detected_items
                item["discovered_contracts"] = sorted(discovered_contracts)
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
            detected_items, _ = self._detect_bank_transactions(conn, loan)
            base_events = (
                []
                if detected_items
                else [
                    dict(e)
                    for e in conn.execute(
                        "SELECT * FROM loan_events WHERE loan_id = ? ORDER BY event_date ASC",
                        (loan_id,),
                    ).fetchall()
                ]
            )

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

        def _run_calc(ev_list: list[dict[str, Any]]) -> dict[str, Any]:
            if detected_items:
                return compute_bank_backed_schedule(
                    initial_principal=loan["initial_principal"],
                    annual_interest_rate=loan["annual_interest_rate"],
                    fallback_monthly_payment=loan["monthly_payment"],
                    start_date_str=loan["start_date"],
                    matched_transactions=detected_items,
                    future_events=ev_list,
                    as_of=today,
                    fixed_rate_end_date=fixed_end_str,
                )
            return compute_amortization_schedule(
                initial_principal=loan["initial_principal"],
                annual_interest_rate=loan["annual_interest_rate"],
                monthly_payment=loan["monthly_payment"],
                start_date_str=loan["start_date"],
                events=[*base_events, *ev_list],
                as_of=today,
                fixed_rate_end_date=fixed_end_str,
            )

        # Baseline with current rate kept forever (for refinancing impact comparison)
        baseline_same_rate = _run_calc([])

        # Baseline with simulated post-fixed-rate (apples-to-apples benchmark)
        baseline = _run_calc(post_fixed_events)

        # Build simulated future events
        sim_events: list[dict[str, Any]] = [*post_fixed_events]
        next_inst_date = (
            baseline["next_payments"][0]["date"]
            if baseline.get("next_payments")
            else _add_months(today, 1).replace(day=1).isoformat()
        )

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
                        "event_date": next_inst_date,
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

        simulated = _run_calc(sim_events)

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

    def _detect_bank_transactions(
        self,
        conn: Any,
        loan: Any,
    ) -> tuple[list[dict[str, Any]], set[str]]:
        """Scan checking/savings transactions for a loan and return (detected_items, discovered_contracts)."""
        start_dt = datetime.strptime(str(loan["start_date"])[:10], "%Y-%m-%d").date()
        lookback_start = (start_dt - timedelta(days=35)).isoformat()

        params: list[Any] = [lookback_start]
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
                    has_bank = (not keyword_low) or (keyword_low in blob_low) or ("ing-diba" in blob_low) or ("ing diba" in blob_low)
                    has_loan_marker = any(m in blob_low for m in ("zinsen", "tilgung", "sondertilgung", "darlehen", "baufinanz"))
                    if has_bank and has_loan_marker:
                        kw_hit = True

            if iban_hit or kw_hit:
                direct_matched_ids.add(int(r["id"]))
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
                est_int = round(running_bal * (annual_rate / 100.0) / 12.0, 2)
                est_prin = max(0.0, round(amt - est_int, 2))
                interest = None
                principal = None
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

        return detected_items, discovered_contracts

    def detect_transactions_for_loan(self, loan_id: int) -> dict[str, Any] | None:
        """Return bank transactions matched to a loan and exact bank-driven reconciliation metrics."""
        with self.db.session() as conn:
            loan = conn.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
            if not loan:
                return None
            detected_items, discovered_contracts = self._detect_bank_transactions(conn, loan)

        loan_iban_clean = "".join(str(loan["loan_iban"] or "").split()).upper()
        keyword = str(loan["match_keyword"] or "").strip()

        if detected_items:
            computed = compute_bank_backed_schedule(
                initial_principal=loan["initial_principal"],
                annual_interest_rate=loan["annual_interest_rate"],
                fallback_monthly_payment=loan["monthly_payment"],
                start_date_str=loan["start_date"],
                matched_transactions=detected_items,
                fixed_rate_end_date=loan["fixed_rate_end_date"],
            )
        else:
            computed = compute_amortization_schedule(
                initial_principal=loan["initial_principal"],
                annual_interest_rate=loan["annual_interest_rate"],
                monthly_payment=loan["monthly_payment"],
                start_date_str=loan["start_date"],
                events=[],
                fixed_rate_end_date=loan["fixed_rate_end_date"],
            )

        installments = [it for it in detected_items if it["kind"] == "installment"]
        sondertilgungen = [it for it in detected_items if it["kind"] == "sondertilgung"]
        interest_only = [it for it in detected_items if it["kind"] == "interest_only"]

        all_have_tilgung = bool(installments) and all(it["principal"] is not None for it in installments)
        real_tilgung = round(sum(float(it["principal"] or 0.0) for it in installments), 2) if all_have_tilgung else None
        real_st = round(sum(float(it["amount"]) for it in sondertilgungen), 2)
        real_interest = round(sum(float(it["interest"] or 0.0) for it in detected_items if it["interest"] is not None), 2)
        real_principal_paid = (
            round(float(loan["initial_principal"]) - float(detected_items[-1]["remaining_balance"]), 2)
            if detected_items
            else None
        )
        real_remaining = float(detected_items[-1]["remaining_balance"]) if detected_items else None

        return {
            "loan_id": loan_id,
            "loan_iban": loan_iban_clean,
            "match_keyword": keyword,
            "discovered_contracts": sorted(discovered_contracts),
            "matched_transactions": detected_items,
            "proposed_events": [],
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
                "diff_eur": 0.0 if real_remaining is not None else None,
            },
        }

    def sync_detected_events_for_all_loans(self) -> int:
        """Refresh bank-driven loan account balances after a bank synchronization."""
        self.get_all_loans_with_schedule()
        return 0

    SCENARIO_PALETTE = ("#10b981", "#3b82f6", "#f59e0b", "#a855f7", "#06b6d4", "#f43f5e", "#84cc16", "#ec4899")

    def simulate_scenarios(self, loan_id: int, as_of: date | None = None) -> dict[str, Any] | None:
        """Return the constant-payment grey baseline (no future Sondertilgung) plus all saved scenarios."""
        with self.db.session() as conn:
            loan = conn.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
            if not loan:
                return None
            detected_items, _ = self._detect_bank_transactions(conn, loan)
            base_events = (
                []
                if detected_items
                else [
                    dict(e)
                    for e in conn.execute(
                        "SELECT * FROM loan_events WHERE loan_id = ? ORDER BY event_date ASC",
                        (loan_id,),
                    ).fetchall()
                ]
            )
            saved_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM loan_scenarios WHERE loan_id = ? ORDER BY id ASC",
                    (loan_id,),
                ).fetchall()
            ]

        today = as_of or date.today()
        fixed_end_str = loan["fixed_rate_end_date"]

        def _run_calc(ev_list: list[dict[str, Any]]) -> dict[str, Any]:
            if detected_items:
                return compute_bank_backed_schedule(
                    initial_principal=loan["initial_principal"],
                    annual_interest_rate=loan["annual_interest_rate"],
                    fallback_monthly_payment=loan["monthly_payment"],
                    start_date_str=loan["start_date"],
                    matched_transactions=detected_items,
                    future_events=ev_list,
                    as_of=today,
                    fixed_rate_end_date=fixed_end_str,
                )
            return compute_amortization_schedule(
                initial_principal=loan["initial_principal"],
                annual_interest_rate=loan["annual_interest_rate"],
                monthly_payment=loan["monthly_payment"],
                start_date_str=loan["start_date"],
                events=[*base_events, *ev_list],
                as_of=today,
                fixed_rate_end_date=fixed_end_str,
            )

        # Curve 1 (always shown in grey): past real payments + constant current monthly payment, 0 future Sondertilgung
        baseline = _run_calc([])
        next_inst_date = (
            baseline["next_payments"][0]["date"]
            if baseline.get("next_payments")
            else _add_months(today, 1).replace(day=1).isoformat()
        )
        cur_rate = float(baseline["current_rate"])
        equiv_gross_pct = round(cur_rate / (1.0 - 0.26375), 2) if cur_rate > 0 else 0.0

        computed_scenarios: list[dict[str, Any]] = []
        for idx, row in enumerate(saved_rows):
            sim_events: list[dict[str, Any]] = []
            post_rate = row.get("post_fixed_rate")
            if fixed_end_str and post_rate is not None and abs(float(post_rate) - cur_rate) >= 0.001:
                fe_date = datetime.strptime(fixed_end_str[:10], "%Y-%m-%d").date()
                if fe_date >= today:
                    sim_events.append(
                        {
                            "event_date": _add_months(fe_date, 1).replace(day=1).isoformat(),
                            "event_type": "rate_change",
                            "new_value": float(post_rate),
                        }
                    )

            one_time = max(0.0, float(row.get("one_time_sondertilgung") or 0.0))
            if one_time > 0:
                sim_events.append(
                    {
                        "event_date": today.isoformat(),
                        "event_type": "sondertilgung",
                        "amount": one_time,
                    }
                )

            new_pmt = row.get("new_monthly_payment")
            if new_pmt is not None and float(new_pmt) > 0 and abs(float(new_pmt) - baseline["monthly_payment"]) >= 0.01:
                sim_events.append(
                    {
                        "event_date": next_inst_date,
                        "event_type": "payment_change",
                        "new_value": float(new_pmt),
                    }
                )

            raw_annual = max(0.0, float(row.get("annual_sondertilgung") or 0.0))
            max_cap = row.get("max_annual_sondertilgung")
            effective_annual = raw_annual
            was_capped = False
            if max_cap is not None and float(max_cap) > 0 and effective_annual > float(max_cap):
                effective_annual = float(max_cap)
                was_capped = True

            ann_month = max(1, min(12, int(row.get("annual_sondertilgung_month") or 6)))
            if effective_annual > 0:
                start_year = today.year if ann_month > today.month else today.year + 1
                for yr in range(start_year, start_year + 40):
                    sim_events.append(
                        {
                            "event_date": date(yr, ann_month, 15).isoformat(),
                            "event_type": "sondertilgung",
                            "amount": effective_annual,
                        }
                    )

            sim = _run_calc(sim_events)
            interest_saved = round(baseline["total_interest"] - sim["total_interest"], 2)
            months_saved = int(baseline["remaining_months"]) - int(sim["remaining_months"])
            extra_st = round(max(0.0, sim["total_sondertilgung"] - baseline["total_sondertilgung"]), 2)
            fixed_end_diff = (
                round(baseline["balance_at_fixed_end"] - sim["balance_at_fixed_end"], 2)
                if baseline["balance_at_fixed_end"] is not None and sim["balance_at_fixed_end"] is not None
                else None
            )

            computed_scenarios.append(
                {
                    "id": row["id"],
                    "loan_id": loan_id,
                    "name": row["name"],
                    "color": row.get("color") or self.SCENARIO_PALETTE[idx % len(self.SCENARIO_PALETTE)],
                    "is_visible": bool(row.get("is_visible", 1)),
                    "params": {
                        "annual_sondertilgung": round(effective_annual, 2),
                        "raw_annual_sondertilgung": round(raw_annual, 2),
                        "annual_sondertilgung_month": ann_month,
                        "max_annual_sondertilgung": float(max_cap) if max_cap is not None else None,
                        "was_capped": was_capped,
                        "one_time_sondertilgung": round(one_time, 2),
                        "new_monthly_payment": round(float(new_pmt), 2) if new_pmt is not None and float(new_pmt) > 0 else None,
                        "post_fixed_rate": round(float(post_rate), 3) if post_rate is not None else None,
                    },
                    "simulated": sim,
                    "comparison": {
                        "interest_saved": interest_saved,
                        "months_saved": months_saved,
                        "fixed_end_balance_diff": fixed_end_diff,
                        "extra_sondertilgung_total": extra_st,
                        "interest_saved_per_euro": round(interest_saved / extra_st, 2) if extra_st > 0 else 0.0,
                        "guaranteed_net_return_pct": round(cur_rate, 3),
                        "equivalent_gross_savings_pct": equiv_gross_pct,
                    },
                }
            )

        return {
            "loan_id": loan_id,
            "loan_name": loan["name"],
            "start_date": loan["start_date"],
            "fixed_rate_end_date": fixed_end_str,
            "current_rate": round(cur_rate, 4),
            "current_monthly_payment": baseline["monthly_payment"],
            "next_installment_date": next_inst_date,
            "baseline": baseline,
            "scenarios": computed_scenarios,
        }

    def create_scenario(
        self,
        loan_id: int,
        *,
        name: str | None = None,
        color: str | None = None,
        annual_sondertilgung: float = 0.0,
        annual_sondertilgung_month: int = 6,
        max_annual_sondertilgung: float | None = None,
        one_time_sondertilgung: float = 0.0,
        new_monthly_payment: float | None = None,
        post_fixed_rate: float | None = None,
        is_visible: bool = True,
    ) -> dict[str, Any] | None:
        with self.db.session() as conn:
            loan = conn.execute("SELECT id, monthly_payment FROM loans WHERE id = ?", (loan_id,)).fetchone()
            if not loan:
                return None
            existing_colors = {
                r["color"]
                for r in conn.execute("SELECT color FROM loan_scenarios WHERE loan_id = ?", (loan_id,)).fetchall()
            }
            existing_count = len(existing_colors)
            eff_color = (color or "").strip()
            if not eff_color:
                eff_color = next(
                    (c for c in self.SCENARIO_PALETTE if c not in existing_colors),
                    self.SCENARIO_PALETTE[existing_count % len(self.SCENARIO_PALETTE)],
                )

            eff_name = (name or "").strip()
            if not eff_name:
                parts = []
                if annual_sondertilgung > 0:
                    parts.append(f"ST {annual_sondertilgung:,.0f} €/an".replace(",", " "))
                if new_monthly_payment and new_monthly_payment > 0:
                    parts.append(f"Mens. {new_monthly_payment:,.0f} €".replace(",", " "))
                if one_time_sondertilgung > 0:
                    parts.append(f"+{one_time_sondertilgung:,.0f} €".replace(",", " "))
                eff_name = " • ".join(parts) if parts else f"Simulation #{existing_count + 1}"

            conn.execute(
                """
                INSERT INTO loan_scenarios
                    (loan_id, name, color, annual_sondertilgung, annual_sondertilgung_month,
                     max_annual_sondertilgung, one_time_sondertilgung, new_monthly_payment,
                     post_fixed_rate, is_visible, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    loan_id,
                    eff_name[:80],
                    eff_color,
                    round(max(0.0, float(annual_sondertilgung)), 2),
                    max(1, min(12, int(annual_sondertilgung_month))),
                    round(float(max_annual_sondertilgung), 2) if max_annual_sondertilgung is not None and float(max_annual_sondertilgung) > 0 else None,
                    round(max(0.0, float(one_time_sondertilgung)), 2),
                    round(float(new_monthly_payment), 2) if new_monthly_payment is not None and float(new_monthly_payment) > 0 else None,
                    round(float(post_fixed_rate), 3) if post_fixed_rate is not None else None,
                    1 if is_visible else 0,
                    utc_now_iso(),
                ),
            )
        return self.simulate_scenarios(loan_id)

    def update_scenario(self, scenario_id: int, updates: dict[str, Any]) -> dict[str, Any] | None:
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM loan_scenarios WHERE id = ?", (scenario_id,)).fetchone()
            if not row:
                return None
            loan_id = int(row["loan_id"])
            name = (updates["name"].strip()[:80] if "name" in updates and updates["name"] else row["name"])
            color = (updates["color"].strip() if "color" in updates and updates["color"] else row["color"])
            ann_st = round(max(0.0, float(updates["annual_sondertilgung"])), 2) if "annual_sondertilgung" in updates and updates["annual_sondertilgung"] is not None else row["annual_sondertilgung"]
            ann_m = max(1, min(12, int(updates["annual_sondertilgung_month"]))) if "annual_sondertilgung_month" in updates and updates["annual_sondertilgung_month"] is not None else row["annual_sondertilgung_month"]
            max_cap = (
                (round(float(updates["max_annual_sondertilgung"]), 2) if updates["max_annual_sondertilgung"] is not None and float(updates["max_annual_sondertilgung"]) > 0 else None)
                if "max_annual_sondertilgung" in updates
                else row["max_annual_sondertilgung"]
            )
            one_time = round(max(0.0, float(updates["one_time_sondertilgung"])), 2) if "one_time_sondertilgung" in updates and updates["one_time_sondertilgung"] is not None else row["one_time_sondertilgung"]
            new_pmt = (
                (round(float(updates["new_monthly_payment"]), 2) if updates["new_monthly_payment"] is not None and float(updates["new_monthly_payment"]) > 0 else None)
                if "new_monthly_payment" in updates
                else row["new_monthly_payment"]
            )
            post_rate = (
                (round(float(updates["post_fixed_rate"]), 3) if updates["post_fixed_rate"] is not None else None)
                if "post_fixed_rate" in updates
                else row["post_fixed_rate"]
            )
            is_vis = (1 if updates["is_visible"] else 0) if "is_visible" in updates and updates["is_visible"] is not None else row["is_visible"]

            conn.execute(
                """
                UPDATE loan_scenarios
                SET name = ?, color = ?, annual_sondertilgung = ?, annual_sondertilgung_month = ?,
                    max_annual_sondertilgung = ?, one_time_sondertilgung = ?, new_monthly_payment = ?,
                    post_fixed_rate = ?, is_visible = ?
                WHERE id = ?
                """,
                (name, color, ann_st, ann_m, max_cap, one_time, new_pmt, post_rate, is_vis, scenario_id),
            )
        return self.simulate_scenarios(loan_id)

    def delete_scenario(self, scenario_id: int) -> dict[str, Any] | None:
        with self.db.session() as conn:
            row = conn.execute("SELECT loan_id FROM loan_scenarios WHERE id = ?", (scenario_id,)).fetchone()
            if not row:
                return None
            loan_id = int(row["loan_id"])
            conn.execute("DELETE FROM loan_scenarios WHERE id = ?", (scenario_id,))
        return self.simulate_scenarios(loan_id)
