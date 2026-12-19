"""Exact German Baufinanzierung (Annuitätendarlehen) amortization engine.

Computes monthly interest/principal split, supports Sondertilgungen (extra repayments),
rate changes, payment changes, and updates the linked loan account balance automatically.
"""

from __future__ import annotations

from datetime import date, datetime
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
        while event_idx < len(sorted_events):
            ev = sorted_events[event_idx]
            ev_date = datetime.strptime(str(ev["event_date"])[:10], "%Y-%m-%d").date()
            if ev_date <= pay_date:
                etype = ev.get("event_type")
                if etype == "sondertilgung":
                    amt = min(balance, max(0.0, float(ev.get("amount") or 0.0)))
                    balance -= amt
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
