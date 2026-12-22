"""Recurring Expenses and Analytics routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from app.routers import compute_summary, get_db, publish_ha_sensors
from app.services.cashflow_forecast import CashflowForecastService
from app.services.recurring import RecurringService

router = APIRouter()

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
    direction: str = Field("expense", pattern="^(expense|income)$")


class RecurringFromTxPreviewPayload(BaseModel):
    tx_ids: list[int] = Field(default_factory=list)


class RecurringFromTxCreatePayload(BaseModel):
    tx_ids: list[int] = Field(..., min_length=1)
    name: str | None = None
    frequency: str | None = Field(None, pattern="^(weekly|monthly|quarterly|yearly)$")
    category_id: int | None = None
    create_rule: bool = True
    apply_category: bool = True
    notes: str = ""


class RecurringIgnorePayload(BaseModel):
    name: str
    match_pattern: str
    frequency: str = Field("monthly", pattern="^(weekly|monthly|quarterly|yearly)$")



# ------------------------------------------------------------------
# Recurring Expenses & Incomes (Weekly / Monthly / Quarterly / Yearly)
# ------------------------------------------------------------------
@router.get("/api/recurring")
def get_recurring(months: int = Query(12, ge=0, le=120)) -> dict[str, Any]:
    return RecurringService(get_db()).get_overview(lookback_months=months)


@router.post("/api/recurring/from-transactions/preview")
def preview_recurring_from_transactions(payload: RecurringFromTxPreviewPayload) -> dict[str, Any]:
    return RecurringService(get_db()).analyze_transactions_for_recurring(payload.tx_ids)


@router.post("/api/recurring/from-transactions")
def create_recurring_from_transactions(payload: RecurringFromTxCreatePayload) -> dict[str, Any]:
    try:
        return RecurringService(get_db()).create_from_transactions(
            tx_ids=payload.tx_ids,
            name=payload.name,
            frequency=payload.frequency,
            category_id=payload.category_id,
            create_rule=payload.create_rule,
            apply_category=payload.apply_category,
            notes=payload.notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/recurring/reset")
def reset_recurring() -> dict[str, int]:
    return {"deleted": RecurringService(get_db()).reset_all()}


@router.post("/api/recurring/{item_id}/archive")
def toggle_archive_recurring(item_id: int, is_active: bool = Query(False)) -> dict[str, Any]:
    ok = RecurringService(get_db()).set_active(item_id, is_active=is_active)
    if not ok:
        raise HTTPException(status_code=404, detail="Dépense récurrente introuvable")
    return {"updated": True, "is_active": is_active}


@router.post("/api/recurring/confirm")
def confirm_recurring(payload: RecurringConfirmPayload) -> dict[str, Any]:
    return RecurringService(get_db()).confirm_item(**payload.model_dump())


@router.post("/api/recurring/ignore")
def ignore_recurring(payload: RecurringIgnorePayload) -> dict[str, Any]:
    return RecurringService(get_db()).ignore_item(
        name=payload.name,
        match_pattern=payload.match_pattern,
        frequency=payload.frequency,
    )


class RecurringPatchPayload(BaseModel):
    name: str | None = None
    match_pattern: str | None = None
    frequency: str | None = None
    expected_amount: float | None = None


@router.patch("/api/recurring/{item_id}")
def patch_recurring(item_id: int, payload: RecurringPatchPayload) -> dict[str, Any]:
    updated = RecurringService(get_db()).update_item(
        item_id,
        name=payload.name,
        match_pattern=payload.match_pattern,
        frequency=payload.frequency,
        expected_amount=payload.expected_amount,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="Dépense récurrente introuvable")
    return updated


@router.delete("/api/recurring/{item_id}")
def delete_recurring(item_id: int) -> dict[str, Any]:
    deleted = RecurringService(get_db()).delete_item(item_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Dépense récurrente introuvable")
    return {"deleted": True}



# ------------------------------------------------------------------
# Analytics (Stacked Bar Charts by Category for Expenses & Income)
# ------------------------------------------------------------------
@router.get("/api/analytics")
def get_analytics(
    period: str = Query("12m"),  # "3m", "6m", "12m", "24m", "all", or "YYYY"
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: int | None = None,
    exclude_transfers: bool = Query(True),
    exclude_investments: bool = Query(False),
    mode: str = Query("category", pattern="^(category|fixed_vs_variable|fixed_only|variable_only)$"),
) -> dict[str, Any]:
    base_clauses = ["1=1"]
    base_params: list[Any] = []

    if account_id is not None:
        base_clauses.append("t.account_id = ?")
        base_params.append(account_id)
    if exclude_transfers:
        base_clauses.append("NOT (t.tx_type = 'virement_interne' OR (COALESCE(t.tx_type, '') = '' AND COALESCE(c.kind, 'expense') = 'transfer'))")
    if exclude_investments:
        base_clauses.append("NOT (t.tx_type IN ('achat_actions', 'vente_actions') OR (COALESCE(t.tx_type, '') = '' AND COALESCE(c.kind, 'expense') = 'investment'))")

    clauses = list(base_clauses)
    params = list(base_params)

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

    base_where_sql = " AND ".join(base_clauses)
    where_sql = " AND ".join(clauses)
    with get_db().session() as conn:
        available_years = [
            r["y"]
            for r in conn.execute(
                "SELECT DISTINCT substr(booking_date, 1, 4) AS y FROM transactions ORDER BY y DESC"
            ).fetchall()
            if r["y"]
        ]
        bounds_row = conn.execute(
            f"""
            SELECT MIN(t.booking_date) AS min_date, MAX(t.booking_date) AS max_date
            FROM transactions t
            LEFT JOIN categories c ON t.category_id = c.id
            WHERE {base_where_sql} AND t.amount != 0
            """,
            base_params,
        ).fetchone()
        bounds = {
            "min_date": bounds_row["min_date"] if bounds_row else None,
            "max_date": bounds_row["max_date"] if bounds_row else None,
        }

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

    rec_svc = RecurringService(get_db())
    fixed_map = rec_svc.classify_fixed_transactions(raw_txs)
    fixed_monthly_threshold = rec_svc.get_active_monthly_threshold()

    all_months = sorted({r["month"] for r in raw_txs if r["month"]})
    if has_custom_range:
        selected_months = all_months
    elif p in ("3m", "6m", "12m", "24m"):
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
        "bounds": bounds,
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
# Cashflow Forecast (30 / 60 / 90 days per checking/savings account)
# ------------------------------------------------------------------
class CashflowThresholdPayload(BaseModel):
    account_id: int | None = None
    threshold: float | None = None


@router.get("/api/cashflow/forecast")
def get_cashflow_forecast(
    days: int = Query(60, ge=7, le=365),
    account_id: int | None = None,
    include_detected_incomes: bool = Query(True),
) -> dict[str, Any]:
    return CashflowForecastService(get_db()).get_forecast(
        days=days,
        account_id=account_id,
        include_detected_incomes=include_detected_incomes,
    )


@router.post("/api/cashflow/threshold")
def set_cashflow_threshold(payload: CashflowThresholdPayload) -> dict[str, Any]:
    svc = CashflowForecastService(get_db())
    saved = svc.set_threshold(payload.account_id, payload.threshold)
    try:
        publish_ha_sensors(compute_summary())
    except Exception:
        pass
    return {"account_id": payload.account_id, "threshold": saved}


