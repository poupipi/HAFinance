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
) -> dict[str, Any]:
    """Simulate a German annuity mortgage month-by-month."""
    today = as_of or date.today()
    start = datetime.strptime(start_date_str[:10], "%Y-%m-%d").date()

    sorted_events = sorted(events or [], key=lambda e: str(e.get("event_date", "")))
    event_idx = 0

    balance = float(initial_principal)
    rate = float(annual_interest_rate)
    payment = float(monthly_payment)

    schedule: list[dict[str, Any]] = []
    current_balance = balance
    interest_paid_to_date = 0.0
    principal_paid_to_date = 0.0
    sondertilgung_to_date = 0.0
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
                    amt = min(balance, float(ev.get("amount") or 0.0))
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
        "remaining_interest": remaining_interest,
        "total_interest": round(total_interest_all, 2),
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
