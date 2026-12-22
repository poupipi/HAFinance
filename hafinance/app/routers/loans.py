"""Loans (ING Baufinanzierung), Real Estate Assets, and ECB Market Rates routes."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.database import utc_now_iso
from app.routers import compute_summary, get_db, publish_ha_sensors, record_snapshot
from app.services.ha_notifier import HomeAssistantNotifier
from app.services.interest_rates import InterestRateService
from app.services.loan_engine import LoanService

router = APIRouter()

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


class LoanScenarioCreate(BaseModel):
    name: str | None = Field(None, max_length=80)
    color: str | None = Field(None, max_length=24)
    annual_sondertilgung: float = Field(0.0, ge=0)
    annual_sondertilgung_month: int = Field(6, ge=1, le=12)
    max_annual_sondertilgung: float | None = Field(None, ge=0)
    one_time_sondertilgung: float = Field(0.0, ge=0)
    new_monthly_payment: float | None = Field(None, ge=0)
    post_fixed_rate: float | None = Field(None, ge=0, le=20)
    is_visible: bool = True


class LoanScenarioPatch(BaseModel):
    name: str | None = Field(None, max_length=80)
    color: str | None = Field(None, max_length=24)
    annual_sondertilgung: float | None = Field(None, ge=0)
    annual_sondertilgung_month: int | None = Field(None, ge=1, le=12)
    max_annual_sondertilgung: float | None = Field(None, ge=0)
    one_time_sondertilgung: float | None = Field(None, ge=0)
    new_monthly_payment: float | None = Field(None, ge=0)
    post_fixed_rate: float | None = Field(None, ge=0, le=20)
    is_visible: bool | None = None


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
# Loans (ING Baufinanzierung)
# ------------------------------------------------------------------
@router.get("/api/loans")
def list_loans() -> list[dict[str, Any]]:
    return LoanService(get_db()).get_all_loans_with_schedule()


@router.post("/api/loans")
def create_loan(payload: LoanCreate) -> dict[str, Any]:
    now = utc_now_iso()
    clean_iban = "".join(payload.loan_iban.split()).upper()
    with get_db().session() as conn:
        acc_cur = conn.execute(
            """
            INSERT INTO accounts (name, institution, account_type, iban, currency, balance, balance_updated_at, created_at)
            VALUES (?, ?, 'loan', ?, 'EUR', ?, ?, ?)
            """,
            (payload.name.strip(), payload.institution.strip(), clean_iban, -abs(payload.initial_principal), now, now),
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
                clean_iban,
                payload.match_keyword,
                payload.notes,
            ),
        )
        loan_id = int(cur.lastrowid)

    all_loans = LoanService(get_db()).get_all_loans_with_schedule()
    return next(l for l in all_loans if l["id"] == loan_id)


@router.delete("/api/loans/{loan_id}")
def delete_loan(loan_id: int) -> dict[str, Any]:
    with get_db().session() as conn:
        row = conn.execute("SELECT account_id FROM loans WHERE id = ?", (loan_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Crédit introuvable")
        if row["account_id"]:
            conn.execute("DELETE FROM accounts WHERE id = ?", (row["account_id"],))
        else:
            conn.execute("DELETE FROM loans WHERE id = ?", (loan_id,))
    return {"deleted": True}


@router.post("/api/loans/{loan_id}/events")
def add_loan_event(loan_id: int, payload: LoanEventCreate) -> dict[str, Any]:
    with get_db().session() as conn:
        conn.execute(
            """
            INSERT INTO loan_events (loan_id, event_date, event_type, amount, new_value, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (loan_id, payload.event_date, payload.event_type, payload.amount, payload.new_value, payload.notes),
        )
    all_loans = LoanService(get_db()).get_all_loans_with_schedule()
    summary = compute_summary()
    record_snapshot(summary)
    publish_ha_sensors(summary)
    return next((l for l in all_loans if l["id"] == loan_id), {"updated": True})


@router.delete("/api/loans/events/{event_id}")
def delete_loan_event(event_id: int) -> dict[str, Any]:
    with get_db().session() as conn:
        conn.execute("DELETE FROM loan_events WHERE id = ?", (event_id,))
    LoanService(get_db()).get_all_loans_with_schedule()
    summary = compute_summary()
    record_snapshot(summary)
    publish_ha_sensors(summary)
    return {"deleted": True}


@router.post("/api/loans/{loan_id}/simulate")
def simulate_loan(loan_id: int, payload: LoanSimulationPayload) -> dict[str, Any]:
    res = LoanService(get_db()).simulate_loan(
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


@router.get("/api/loans/{loan_id}/scenarios")
def get_loan_scenarios(loan_id: int) -> dict[str, Any]:
    res = LoanService(get_db()).simulate_scenarios(loan_id)
    if not res:
        raise HTTPException(status_code=404, detail="Crédit introuvable")
    return res


@router.post("/api/loans/{loan_id}/scenarios")
def create_loan_scenario(loan_id: int, payload: LoanScenarioCreate) -> dict[str, Any]:
    res = LoanService(get_db()).create_scenario(loan_id, **payload.model_dump())
    if not res:
        raise HTTPException(status_code=404, detail="Crédit introuvable")
    return res


@router.patch("/api/loans/scenarios/{scenario_id}")
def patch_loan_scenario(scenario_id: int, payload: LoanScenarioPatch) -> dict[str, Any]:
    res = LoanService(get_db()).update_scenario(scenario_id, payload.model_dump(exclude_unset=True))
    if not res:
        raise HTTPException(status_code=404, detail="Simulation introuvable")
    return res


@router.delete("/api/loans/scenarios/{scenario_id}")
def delete_loan_scenario(scenario_id: int) -> dict[str, Any]:
    res = LoanService(get_db()).delete_scenario(scenario_id)
    if not res:
        raise HTTPException(status_code=404, detail="Simulation introuvable")
    return res


@router.patch("/api/loans/{loan_id}")
def patch_loan(loan_id: int, payload: LoanPatch) -> dict[str, Any]:
    data = payload.model_dump(exclude_unset=True)
    with get_db().session() as conn:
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
        if existing["account_id"]:
            conn.execute(
                "UPDATE accounts SET name = ?, iban = ? WHERE id = ?",
                (name, loan_iban or "", existing["account_id"]),
            )
    all_loans = LoanService(get_db()).get_all_loans_with_schedule()
    summary = compute_summary()
    record_snapshot(summary)
    publish_ha_sensors(summary)
    return next((l for l in all_loans if l["id"] == loan_id), {"updated": True})


@router.get("/api/loans/{loan_id}/detect-transactions")
def detect_loan_transactions(loan_id: int) -> dict[str, Any]:
    res = LoanService(get_db()).detect_transactions_for_loan(loan_id)
    if not res:
        raise HTTPException(status_code=404, detail="Crédit introuvable")
    return res


@router.post("/api/loans/{loan_id}/apply-detected-events")
def apply_loan_detected_events(loan_id: int, payload: LoanApplyEventsPayload) -> dict[str, Any]:
    added = 0
    with get_db().session() as conn:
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
    LoanService(get_db()).get_all_loans_with_schedule()
    summary = compute_summary()
    record_snapshot(summary)
    publish_ha_sensors(summary)
    return {"added": added}


@router.get("/api/market-rates")
def get_market_rates() -> dict[str, Any]:
    return InterestRateService(get_db()).get_rates(auto_refresh_if_stale=False)


@router.post("/api/market-rates/refresh")
def refresh_market_rates() -> dict[str, Any]:
    return InterestRateService(get_db()).refresh_rates()


# ------------------------------------------------------------------
# Real Estate Assets (Maison / Immobilier)
# ------------------------------------------------------------------
@router.get("/api/real-estate")
def list_real_estate() -> list[dict[str, Any]]:
    with get_db().session() as conn:
        rows = conn.execute(
            "SELECT * FROM real_estate_assets ORDER BY estimated_value DESC, id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


@router.post("/api/real-estate")
def create_real_estate(payload: RealEstateCreate) -> dict[str, Any]:
    now = utc_now_iso()
    val_date = payload.valuation_date or datetime.now(timezone.utc).date().isoformat()
    purchase_price = payload.purchase_price if payload.purchase_price > 0 else payload.estimated_value
    with get_db().session() as conn:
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
    summary = compute_summary()
    record_snapshot(summary)
    publish_ha_sensors(summary)
    return dict(row)


@router.patch("/api/real-estate/{asset_id}")
def update_real_estate(asset_id: int, payload: RealEstatePatch) -> dict[str, Any]:
    with get_db().session() as conn:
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
    summary = compute_summary()
    record_snapshot(summary)
    publish_ha_sensors(summary)
    return dict(row)


@router.delete("/api/real-estate/{asset_id}")
def delete_real_estate(asset_id: int) -> dict[str, Any]:
    with get_db().session() as conn:
        conn.execute("DELETE FROM real_estate_assets WHERE id = ?", (asset_id,))
    summary = compute_summary()
    record_snapshot(summary)
    publish_ha_sensors(summary)
    return {"deleted": True}


