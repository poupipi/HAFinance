"""Smart multi-cadence recurring expense detector & confirmation manager.

Detects:
- weekly (hebdomadaire, ~7 days)
- monthly (mensuel, ~30 days)
- quarterly (trimestriel, ~91 days)
- yearly (annuel, ~365 days)

Proposes candidates with suggested classification for user confirmation,
persists confirmed/ignored items, and optionally applies the category + creates a rule.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any

from app.database import Database, db as default_db, utc_now_iso
from app.services.categorizer import CategorizerService

FREQUENCY_FACTORS = {
    "weekly": 52.0 / 12.0,
    "monthly": 1.0,
    "quarterly": 1.0 / 3.0,
    "yearly": 1.0 / 12.0,
}

FREQUENCY_DAYS = {
    "weekly": 7,
    "monthly": 30,
    "quarterly": 91,
    "yearly": 365,
}

RECURRING_CATEGORY_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("netflix", "spotify", "disney", "telekom", "vodafone", "o2", "1&1", "apple.com", "icloud", "openai", "youtube", "prime", "mobilfunk", "internet"), "Télécom & Abonnements"),
    (("allianz", "huk", "axa", "ergo", "adac", "techniker", "aok", "barmer", "versicherung", "haftpflicht", "hausrat", "mutuelle"), "Assurances & Santé"),
    (("vattenfall", "e.on", "enbw", "stadtwerke", "strom", "gas", "edf", "engie", "wasser", "heizung"), "Énergie & Charges"),
    (("miete", "hausgeld", "baufinanzierung", "darlehen", "kredit", "hypothek", "weg", "loyer"), "Logement & Crédit"),
    (("rundfunk", "gez", "finanzamt", "steuer", "grundsteuer", "impot"), "Impôts & Taxes"),
    (("db vertrieb", "deutschlandticket", "bvg", "mvg", "sncf", "bahn", "parkhaus"), "Transports & Mobilité"),
    (("fitness", "mcfit", "urban sports", "verein", "club", "sport", "gym", "kita", "musikschule"), "Loisirs & Voyages"),
    (("sparplan", "direkt-depot", "wertpapier", "trade republic", "scalable"), "Épargne & Investissement"),
]


def normalize_merchant_key(counterparty: str, description: str = "") -> str:
    raw = (counterparty or "").strip() or (description or "").strip()
    s = raw.lower()
    # Remove dates, IBAN fragments, long numbers, punctuation
    s = re.sub(r"\b\d{2}[./-]\d{2}[./-]\d{2,4}\b", " ", s)
    s = re.sub(r"\d+", " ", s)
    s = re.sub(r"[^a-zäöüßéèêàâôûîç\s&-]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:42]


def compute_monthly_equivalent(amount: float, frequency: str) -> float:
    return round(abs(amount) * FREQUENCY_FACTORS.get(frequency, 1.0), 2)


def classify_cadence(dates: list[date]) -> tuple[str, float] | None:
    """Return (frequency, interval_consistency_score) or None if not periodic."""
    unique_dates = sorted(set(dates))
    if len(unique_dates) < 2:
        return None
    deltas = [(unique_dates[i] - unique_dates[i - 1]).days for i in range(1, len(unique_dates))]
    if not deltas:
        return None

    med = statistics.median(deltas)

    # Weekly: needs >= 3 occurrences to avoid random 1-week grocery coincidence
    if 5 <= med <= 9 and len(unique_dates) >= 3:
        good = sum(1 for d in deltas if 4 <= d <= 11)
        ratio = good / len(deltas)
        if ratio >= 0.6:
            return ("weekly", ratio)

    # Monthly: ~25..35 days, at least 2 distinct months
    if 24 <= med <= 37:
        months = {(d.year, d.month) for d in unique_dates}
        good = sum(1 for d in deltas if 20 <= d <= 42)
        ratio = good / len(deltas)
        if len(months) >= 2 and ratio >= 0.6:
            return ("monthly", ratio)

    # Quarterly: ~80..105 days
    if 78 <= med <= 108:
        good = sum(1 for d in deltas if 70 <= d <= 115)
        ratio = good / len(deltas)
        if ratio >= 0.6:
            return ("quarterly", ratio)

    # Yearly: ~335..395 days across distinct years
    if 335 <= med <= 395:
        years = {d.year for d in unique_dates}
        good = sum(1 for d in deltas if 325 <= d <= 405)
        ratio = good / len(deltas)
        if len(years) >= 2 and ratio >= 0.6:
            return ("yearly", ratio)

    return None


def suggest_recurring_category(
    merchant: str,
    description: str,
    existing_cat_ids: list[int | None],
    uncat_id: int | None,
    cat_name_to_id: dict[str, int],
    categorizer: CategorizerService,
) -> int | None:
    # 1. If transactions already have a non-default majority category, keep it
    valid_existing = [cid for cid in existing_cat_ids if cid is not None and cid != uncat_id]
    if valid_existing:
        return Counter(valid_existing).most_common(1)[0][0]

    # 2. Try user's custom rules
    rule_cat = categorizer.match_category_id(merchant, description, -10.0)
    if rule_cat and rule_cat != uncat_id:
        return rule_cat

    # 3. Try recurring-specific keyword hints
    combined = f"{merchant} {description}".lower()
    for keywords, cat_name in RECURRING_CATEGORY_HINTS:
        if any(kw in combined for kw in keywords) and cat_name in cat_name_to_id:
            return cat_name_to_id[cat_name]

    return uncat_id


class RecurringService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def _load_debit_transactions(self) -> list[dict[str, Any]]:
        with self.db.session() as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.booking_date, t.amount, t.counterparty, t.description,
                       t.category_id, COALESCE(c.kind, 'expense') AS cat_kind
                FROM transactions t
                LEFT JOIN categories c ON t.category_id = c.id
                WHERE t.amount < 0
                  AND COALESCE(c.kind, 'expense') != 'transfer'
                ORDER BY t.booking_date ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def get_overview(self) -> dict[str, Any]:
        """Return confirmed recurring items, newly detected proposals, ignored items, and totals."""
        txs = self._load_debit_transactions()
        categorizer = CategorizerService(self.db)

        with self.db.session() as conn:
            categories = [dict(r) for r in conn.execute("SELECT id, name, color FROM categories").fetchall()]
            saved_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT r.*, COALESCE(c.name, 'Non catégorisé') AS category_name,
                           COALESCE(c.color, '#64748b') AS category_color
                    FROM recurring_items r
                    LEFT JOIN categories c ON r.category_id = c.id
                    ORDER BY r.monthly_equivalent DESC, r.name ASC
                    """
                ).fetchall()
            ]

        cat_by_id = {c["id"]: c for c in categories}
        cat_name_to_id = {c["name"]: c["id"] for c in categories}
        uncat_id = cat_name_to_id.get("Non catégorisé")

        saved_by_pattern = {r["match_pattern"].lower(): r for r in saved_rows}

        # Group transactions by normalized merchant key
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for tx in txs:
            key = normalize_merchant_key(tx["counterparty"], tx["description"])
            if len(key) < 3:
                continue
            grouped[key].append(tx)

        # Refresh live stats (last_date, occurrences, next_expected_date) on confirmed items
        confirmed: list[dict[str, Any]] = []
        ignored: list[dict[str, Any]] = []
        for item in saved_rows:
            if item["status"] == "ignored":
                ignored.append(item)
                continue
            pat = item["match_pattern"].lower()
            # Match either exact normalized key or substring in counterparty/description
            matched = grouped.get(pat) or [
                t for t in txs if pat in f"{t['counterparty']} {t['description']}".lower()
            ]
            if matched:
                last_d = matched[-1]["booking_date"][:10]
                item["last_date"] = last_d
                item["occurrences"] = len(matched)
                try:
                    nd = date.fromisoformat(last_d) + timedelta(days=FREQUENCY_DAYS.get(item["frequency"], 30))
                    item["next_expected_date"] = nd.isoformat()
                except ValueError:
                    pass
            confirmed.append(item)

        # Detect new proposals not yet in saved_by_pattern
        proposals: list[dict[str, Any]] = []
        for key, items in grouped.items():
            if key in saved_by_pattern:
                continue
            # Also skip if any confirmed/ignored pattern already matches this merchant
            if any(pat in key or key in pat for pat in saved_by_pattern):
                continue

            dates = []
            for it in items:
                try:
                    dates.append(date.fromisoformat(it["booking_date"][:10]))
                except ValueError:
                    continue
            cadence = classify_cadence(dates)
            if not cadence:
                continue
            freq, interval_score = cadence

            amounts = [abs(float(it["amount"])) for it in items]
            med_amt = statistics.median(amounts)
            if med_amt <= 0:
                continue

            # Amount consistency check (allow up to 35% variance for utilities/bills)
            within_tol = sum(1 for a in amounts if abs(a - med_amt) / med_amt <= 0.35)
            amt_score = within_tol / len(amounts)
            if amt_score < 0.6:
                continue

            latest = items[-1]
            last_d_obj = max(dates)
            next_d_obj = last_d_obj + timedelta(days=FREQUENCY_DAYS[freq])
            display_name = (latest["counterparty"] or latest["description"] or key).strip()[:70]

            sugg_cat_id = suggest_recurring_category(
                latest["counterparty"] or "",
                latest["description"] or "",
                [it["category_id"] for it in items],
                uncat_id,
                cat_name_to_id,
                categorizer,
            )
            cat_info = cat_by_id.get(sugg_cat_id) or {"id": uncat_id, "name": "Non catégorisé", "color": "#64748b"}

            confidence = "high" if (interval_score >= 0.8 and amt_score >= 0.85 and len(items) >= 3) else "medium"
            monthly_eq = compute_monthly_equivalent(med_amt, freq)

            proposals.append(
                {
                    "name": display_name,
                    "match_pattern": key,
                    "frequency": freq,
                    "expected_amount": round(med_amt, 2),
                    "monthly_equivalent": monthly_eq,
                    "occurrences": len(items),
                    "last_date": last_d_obj.isoformat(),
                    "next_expected_date": next_d_obj.isoformat(),
                    "confidence": confidence,
                    "suggested_category_id": cat_info["id"],
                    "suggested_category_name": cat_info["name"],
                    "suggested_category_color": cat_info["color"],
                    "tx_ids": [it["id"] for it in items],
                }
            )

        proposals.sort(key=lambda p: (p["confidence"] != "high", -p["monthly_equivalent"]))

        monthly_total = round(sum(float(c["monthly_equivalent"] or 0.0) for c in confirmed if c.get("is_active", 1)), 2)
        yearly_total = round(monthly_total * 12.0, 2)

        return {
            "confirmed": confirmed,
            "proposals": proposals[:40],
            "ignored": ignored,
            "summary": {
                "confirmed_count": len(confirmed),
                "proposals_count": len(proposals),
                "monthly_total": monthly_total,
                "yearly_total": yearly_total,
            },
        }

    def confirm_item(
        self,
        name: str,
        match_pattern: str,
        frequency: str,
        expected_amount: float,
        category_id: int | None = None,
        last_date: str | None = None,
        occurrences: int = 0,
        tx_ids: list[int] | None = None,
        apply_category: bool = True,
        create_rule: bool = True,
        notes: str = "",
    ) -> dict[str, Any]:
        pat = match_pattern.strip().lower()
        monthly_eq = compute_monthly_equivalent(expected_amount, frequency)
        next_date = None
        if last_date:
            try:
                next_date = (
                    date.fromisoformat(last_date[:10]) + timedelta(days=FREQUENCY_DAYS.get(frequency, 30))
                ).isoformat()
            except ValueError:
                pass

        now = utc_now_iso()
        categorized_tx = 0
        rule_created = False

        with self.db.session() as conn:
            conn.execute(
                """
                INSERT INTO recurring_items
                    (name, match_pattern, frequency, expected_amount, monthly_equivalent,
                     category_id, status, last_date, next_expected_date, occurrences, is_active, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, 1, ?, ?)
                ON CONFLICT(match_pattern) DO UPDATE SET
                    name = excluded.name,
                    frequency = excluded.frequency,
                    expected_amount = excluded.expected_amount,
                    monthly_equivalent = excluded.monthly_equivalent,
                    category_id = excluded.category_id,
                    status = 'confirmed',
                    last_date = COALESCE(excluded.last_date, recurring_items.last_date),
                    next_expected_date = COALESCE(excluded.next_expected_date, recurring_items.next_expected_date),
                    occurrences = MAX(excluded.occurrences, recurring_items.occurrences),
                    is_active = 1,
                    notes = excluded.notes
                """,
                (
                    name.strip(),
                    pat,
                    frequency,
                    round(abs(expected_amount), 2),
                    monthly_eq,
                    category_id,
                    last_date,
                    next_date,
                    occurrences,
                    notes,
                    now,
                ),
            )

            # Classify past matching transactions
            if apply_category and category_id:
                if tx_ids:
                    for tid in tx_ids:
                        cur = conn.execute(
                            "UPDATE transactions SET category_id = ? WHERE id = ?",
                            (int(category_id), int(tid)),
                        )
                        categorized_tx += cur.rowcount
                else:
                    like = f"%{pat}%"
                    cur = conn.execute(
                        "UPDATE transactions SET category_id = ? "
                        "WHERE LOWER(counterparty) LIKE ? OR LOWER(description) LIKE ?",
                        (int(category_id), like, like),
                    )
                    categorized_tx += cur.rowcount

            # Optionally save a reusable categorization rule
            if create_rule and category_id and len(pat) >= 3:
                exists = conn.execute(
                    "SELECT id FROM categorization_rules WHERE LOWER(pattern) = ?",
                    (pat,),
                ).fetchone()
                if not exists:
                    conn.execute(
                        """
                        INSERT INTO categorization_rules
                            (name, pattern, match_field, category_id, priority, is_regex, enabled)
                        VALUES (?, ?, 'any', ?, 25, 0, 1)
                        """,
                        (f"Abo: {name.strip()[:45]}", pat, int(category_id)),
                    )
                    rule_created = True

            row = conn.execute("SELECT * FROM recurring_items WHERE match_pattern = ?", (pat,)).fetchone()

        return {
            "item": dict(row),
            "categorized_transactions": categorized_tx,
            "rule_created": rule_created,
        }

    def ignore_item(self, name: str, match_pattern: str, frequency: str = "monthly") -> dict[str, Any]:
        pat = match_pattern.strip().lower()
        now = utc_now_iso()
        with self.db.session() as conn:
            conn.execute(
                """
                INSERT INTO recurring_items
                    (name, match_pattern, frequency, expected_amount, monthly_equivalent, status, created_at)
                VALUES (?, ?, ?, 0.0, 0.0, 'ignored', ?)
                ON CONFLICT(match_pattern) DO UPDATE SET status = 'ignored', is_active = 0
                """,
                (name.strip(), pat, frequency, now),
            )
        return {"ignored": True, "match_pattern": pat}

    def delete_item(self, item_id: int) -> bool:
        with self.db.session() as conn:
            cur = conn.execute("DELETE FROM recurring_items WHERE id = ?", (item_id,))
            return cur.rowcount > 0
