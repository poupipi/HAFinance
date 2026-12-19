"""Duplicate transaction detector & safe user-confirmed cleanup service.

Detects transactions on the same account with the exact same booking_date and amount,
identifies their origin (Enable Banking vs Finanzguru vs CSV), and proposes deleting
Finanzguru / redundant copies for user confirmation (preserving categories if needed).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any

from app.database import Database, db as default_db, utc_now_iso


def detect_tx_source(tx: dict[str, Any]) -> str:
    """Identify whether a transaction came from Enable Banking, Finanzguru XLSX, or CSV/other."""
    if tx.get("external_id"):
        return "enable_banking"
    raw = str(tx.get("raw_json") or "")
    if '"finanzguru_xlsx"' in raw or '"hauptkategorie"' in raw:
        return "finanzguru"
    return "csv"


def _norm_text(s: str | None) -> str:
    return re.sub(r"[^a-z0-9äöüß]+", "", (s or "").lower())


def _is_similar_merchant(a: dict[str, Any], b: dict[str, Any]) -> bool:
    cp_a = _norm_text(a.get("counterparty"))
    cp_b = _norm_text(b.get("counterparty"))
    if cp_a and cp_b and (cp_a in cp_b or cp_b in cp_a):
        return True
    d_a = _norm_text(a.get("description"))[:30]
    d_b = _norm_text(b.get("description"))[:30]
    if len(d_a) >= 6 and len(d_b) >= 6 and (d_a in d_b or d_b in d_a):
        return True
    return False


class DuplicateService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def find_duplicates(self, include_same_source: bool = False) -> dict[str, Any]:
        with self.db.session() as conn:
            ignored_keys = {
                r["group_key"]
                for r in conn.execute("SELECT group_key FROM ignored_duplicate_groups").fetchall()
            }
            dup_keys = conn.execute(
                """
                SELECT account_id, booking_date, ROUND(amount, 2) AS amt, COUNT(*) AS cnt
                FROM transactions
                GROUP BY account_id, booking_date, ROUND(amount, 2)
                HAVING COUNT(*) > 1
                ORDER BY booking_date DESC
                """
            ).fetchall()

            if not dup_keys:
                return {
                    "groups": [],
                    "summary": {
                        "total_groups": 0,
                        "eb_vs_fg_groups": 0,
                        "suggested_deletions": 0,
                        "ignored_groups": len(ignored_keys),
                    },
                }

            groups: list[dict[str, Any]] = []
            eb_vs_fg_groups = 0
            suggested_deletions = 0

            for k in dup_keys:
                gkey = f"{k['account_id']}:{k['booking_date']}:{float(k['amt']):.2f}"
                if gkey in ignored_keys:
                    continue

                rows = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT
                            t.id, t.account_id, a.name AS account_name,
                            t.external_id, t.booking_date, t.value_date,
                            t.amount, t.currency, t.counterparty, t.description,
                            t.category_id, COALESCE(c.name, 'Non catégorisé') AS category_name,
                            t.raw_json, t.created_at
                        FROM transactions t
                        JOIN accounts a ON t.account_id = a.id
                        LEFT JOIN categories c ON t.category_id = c.id
                        WHERE t.account_id = ? AND t.booking_date = ? AND ROUND(t.amount, 2) = ?
                        ORDER BY t.id ASC
                        """,
                        (k["account_id"], k["booking_date"], k["amt"]),
                    ).fetchall()
                ]
                if len(rows) < 2:
                    continue

                for r in rows:
                    r["source"] = detect_tx_source(r)
                    r.pop("raw_json", None)

                distinct_sources = {r["source"] for r in rows}
                if not include_same_source and len(distinct_sources) < 2:
                    # Same source (e.g. 2 real purchases from Enable Banking or 2 from Finanzguru) -> not a duplicate!
                    continue

                eb_rows = [r for r in rows if r["source"] == "enable_banking"]
                fg_rows = [r for r in rows if r["source"] == "finanzguru"]

                suggested_delete_ids: set[int] = set()
                keep_id: int

                if eb_rows and fg_rows:
                    kind = "eb_vs_finanzguru"
                    eb_vs_fg_groups += 1
                    keep_id = eb_rows[0]["id"]
                    for r in fg_rows:
                        suggested_delete_ids.add(r["id"])
                    for r in rows:
                        if r["source"] == "csv":
                            suggested_delete_ids.add(r["id"])
                else:
                    preferred = sorted(
                        rows,
                        key=lambda r: (
                            0 if r["source"] == "enable_banking" else 1,
                            0 if r["category_name"] != "Non catégorisé" else 1,
                            r["id"],
                        ),
                    )
                    keep_row = preferred[0]
                    keep_id = keep_row["id"]
                    # If ALL rows are official Enable Banking entries with distinct bank external_ids,
                    # the bank itself confirmed they are distinct transactions -> never auto-check!
                    distinct_eb_ids = (
                        len(eb_rows) == len(rows)
                        and len({r["external_id"] for r in eb_rows if r.get("external_id")}) == len(rows)
                    )
                    all_similar = all(_is_similar_merchant(keep_row, r) for r in rows[1:])
                    if all_similar and not distinct_eb_ids:
                        kind = "same_source_exact"
                        for r in rows:
                            if r["id"] != keep_id:
                                suggested_delete_ids.add(r["id"])
                    else:
                        kind = "same_amount_review"

                suggested_deletions += len(suggested_delete_ids)

                groups.append(
                    {
                        "group_key": gkey,
                        "account_id": k["account_id"],
                        "account_name": rows[0]["account_name"],
                        "booking_date": k["booking_date"],
                        "amount": float(k["amt"]),
                        "kind": kind,
                        "keep_id": keep_id,
                        "suggested_delete_ids": sorted(suggested_delete_ids),
                        "transactions": [
                            {
                                **r,
                                "suggested_action": (
                                    "delete"
                                    if r["id"] in suggested_delete_ids
                                    else ("keep" if r["id"] == keep_id else "review")
                                ),
                            }
                            for r in rows
                        ],
                    }
                )

        priority = {"eb_vs_finanzguru": 0, "same_source_exact": 1, "same_amount_review": 2}
        groups.sort(key=lambda g: g["booking_date"], reverse=True)
        groups.sort(key=lambda g: priority.get(g["kind"], 9))

        return {
            "groups": groups[:200],
            "summary": {
                "total_groups": len(groups),
                "eb_vs_fg_groups": eb_vs_fg_groups,
                "suggested_deletions": suggested_deletions,
                "ignored_groups": len(ignored_keys),
            },
        }

    def dismiss_groups(self, group_keys: list[str]) -> int:
        now = utc_now_iso()
        added = 0
        with self.db.session() as conn:
            for gk in group_keys:
                clean = str(gk).strip()
                if not clean:
                    continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO ignored_duplicate_groups (group_key, created_at) VALUES (?, ?)",
                    (clean, now),
                )
                added += cur.rowcount
        return added

    def restore_dismissed(self) -> int:
        with self.db.session() as conn:
            cur = conn.execute("DELETE FROM ignored_duplicate_groups")
            return int(cur.rowcount)

    def delete_duplicates(
        self,
        delete_ids: list[int],
        preserve_pairs: list[dict[str, int]] | None = None,
    ) -> dict[str, int]:
        if not delete_ids:
            return {"deleted_count": 0, "categories_preserved": 0}

        deleted_count = 0
        categories_preserved = 0

        with self.db.session() as conn:
            uncat_row = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()
            uncat_id = uncat_row["id"] if uncat_row else None

            # Before deleting a Finanzguru row, transfer its category to the kept EB row if the kept row is uncategorized
            for pair in preserve_pairs or []:
                from_id = pair.get("from_id")
                to_id = pair.get("to_id")
                if not from_id or not to_id or from_id == to_id:
                    continue
                src = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (from_id,)).fetchone()
                dst = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (to_id,)).fetchone()
                if src and dst and src["category_id"] and src["category_id"] != uncat_id:
                    if dst["category_id"] is None or dst["category_id"] == uncat_id:
                        conn.execute(
                            "UPDATE transactions SET category_id = ? WHERE id = ?",
                            (src["category_id"], to_id),
                        )
                        categories_preserved += 1

            for tid in set(int(x) for x in delete_ids):
                cur = conn.execute("DELETE FROM transactions WHERE id = ?", (tid,))
                deleted_count += cur.rowcount

        self.db.log_sync_run(
            source="dedup_cleanup",
            status="success",
            items_imported=0,
            items_skipped=deleted_count,
            message=f"{deleted_count} doublon(s) supprimé(s) ({categories_preserved} catégorie(s) préservée(s)).",
        )
        return {"deleted_count": deleted_count, "categories_preserved": categories_preserved}
