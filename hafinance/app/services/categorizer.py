"""Rule-based transaction categorizer and recurring expense detector."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from app.database import Database, db as default_db


class CategorizerService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def _load_rules(self) -> list[dict[str, Any]]:
        with self.db.session() as conn:
            rows = conn.execute(
                """
                SELECT id, name, pattern, match_field, category_id, priority, is_regex
                FROM categorization_rules
                WHERE enabled = 1
                ORDER BY priority ASC, id ASC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def _default_category_id(self) -> int | None:
        with self.db.session() as conn:
            row = conn.execute(
                "SELECT id FROM categories WHERE name = 'Non catégorisé'"
            ).fetchone()
            return row["id"] if row else None

    def match_category_id(
        self,
        counterparty: str,
        description: str,
        amount: float = 0.0,
        rules: list[dict[str, Any]] | None = None,
    ) -> int | None:
        active_rules = rules if rules is not None else self._load_rules()
        cp = (counterparty or "").strip()
        desc = (description or "").strip()
        combined = f"{cp} {desc}".strip()

        for rule in active_rules:
            field = rule["match_field"]
            haystack = cp if field == "counterparty" else (desc if field == "description" else combined)
            if not haystack:
                continue
            pattern = rule["pattern"]
            if rule["is_regex"]:
                try:
                    if re.search(pattern, haystack, flags=re.IGNORECASE):
                        return rule["category_id"]
                except re.error:
                    continue
            else:
                if pattern.lower() in haystack.lower():
                    return rule["category_id"]

        return self._default_category_id()

    def recategorize_all(self, only_uncategorized: bool = False) -> int:
        rules = self._load_rules()
        default_cat_id = self._default_category_id()
        updated = 0
        with self.db.session() as conn:
            if only_uncategorized and default_cat_id is not None:
                rows = conn.execute(
                    "SELECT id, counterparty, description, amount, category_id FROM transactions "
                    "WHERE category_id IS NULL OR category_id = ?",
                    (default_cat_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, counterparty, description, amount, category_id FROM transactions"
                ).fetchall()

            for row in rows:
                new_cat = self.match_category_id(
                    row["counterparty"], row["description"], row["amount"], rules=rules
                )
                if new_cat and new_cat != row["category_id"]:
                    conn.execute(
                        "UPDATE transactions SET category_id = ? WHERE id = ?",
                        (new_cat, row["id"]),
                    )
                    updated += 1
        return updated

    def detect_recurring(self, min_occurrences: int = 2) -> list[dict[str, Any]]:
        """Detect recurring expenses/subscriptions (similar counterparty & amount across >=2 months)."""
        with self.db.session() as conn:
            rows = conn.execute(
                """
                SELECT t.counterparty, t.amount, t.booking_date, c.name AS category_name, c.color AS category_color
                FROM transactions t
                LEFT JOIN categories c ON t.category_id = c.id
                WHERE t.amount < 0 AND t.counterparty != ''
                ORDER BY t.booking_date DESC
                """
            ).fetchall()

        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rows:
            key = re.sub(r"\d+", "", r["counterparty"].lower()).strip()
            key = re.sub(r"\s+", " ", key)[:40]
            if not key:
                continue
            groups[key].append(dict(r))

        recurring: list[dict[str, Any]] = []
        for _, items in groups.items():
            months = {it["booking_date"][:7] for it in items}
            if len(months) < min_occurrences:
                continue
            amounts = [abs(it["amount"]) for it in items]
            avg = sum(amounts) / len(amounts)
            if avg <= 0:
                continue
            # Check consistency (within 15% of average for fixed bills/subscriptions)
            consistent = sum(1 for a in amounts if abs(a - avg) / avg <= 0.15)
            if consistent >= min_occurrences:
                latest = items[0]
                recurring.append(
                    {
                        "counterparty": latest["counterparty"],
                        "monthly_amount": round(avg, 2),
                        "occurrences": len(months),
                        "last_date": latest["booking_date"],
                        "category_name": latest["category_name"] or "Non catégorisé",
                        "category_color": latest["category_color"] or "#64748b",
                    }
                )

        recurring.sort(key=lambda x: x["monthly_amount"], reverse=True)
        return recurring[:20]
