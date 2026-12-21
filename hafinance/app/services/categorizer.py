"""Rule-based, sign-aware & history-learning transaction categorizer."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from app.database import Database, db as default_db

_UMLAUT_MAP = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_LEGAL_AND_NOISE_RE = re.compile(
    r"\b(?:gmbh|ggmbh|ag|kg|ohg|ug|mbh|co|e\s*v|a\s*g|s\s*a|s\s*a\s*r\s*l|sarl|sas|limited|ltd|inc|"
    r"sagt|danke|fil|filiale|nr|de|fr|eu|deutschland|germany|stadtkasse|marken|discount)\b",
    re.IGNORECASE,
)

# Multi-purpose aggregators / banks whose transactions must NOT be auto-inferred by counterparty alone
GENERIC_AGGREGATORS = {
    "amazon", "amzn", "paypal", "ebay", "sumup", "payone", "ing", "dkb", "dkb ag",
    "abrechnung", "abbuchung", "visa", "girocard", "lastschrift", "ueberweisung",
    "amazon payments europe s.c.a.", "amazon eu s.a r.l., niederlassung deutschland",
    "paypal europe s.a.r.l. et cie s.c.a", "klarna", "adyen", "stripe", "mollie",
}

GENERIC_BRAND_TOKENS = {
    "stadt", "bank", "hotel", "cafe", "restaurant", "restaurante", "ristorante", "pizzeria",
    "bistro", "bar", "shop", "store", "markt", "super", "supermarkt", "supermarche", "auto",
    "haus", "park", "city", "club", "verein", "center", "centre", "gastro", "food", "pizza",
    "munich", "muenchen", "paris", "berlin", "augsburg", "koeln", "hamburg", "bavaria",
    "compte", "visa", "mastercard", "paypal", "amazon", "amzn", "google", "apple",
}


def _fold(text: str) -> str:
    return (text or "").lower().translate(_UMLAUT_MAP)


def normalize_counterparty_brand(counterparty: str) -> str:
    """Normalize counterparty stripping branch city (/CITY), digits, legal suffixes & umlauts.

    Examples:
      'LIDL.SAGT.DANKE/MUENCHEN' -> 'lidl'
      'KAUFLAND.DONAUWOERTH.44/DONAUWOERTH' -> 'kaufland donauwoerth'
      'DM.DROGERIE.SAGT.DANKE/Augsburg' -> 'dm drogerie'
      'E.ON Energie Deutschland GmbH' -> 'e on energie'
    """
    raw = (counterparty or "").strip()
    if not raw:
        return ""
    s = _fold(raw)
    if s.strip() == "1&1" or re.search(r"\b1&1\b", s):
        return "1&1"
    # Strip trailing '/CITY' branch suffix commonly appended by VISA Debit / Enable Banking
    if "/" in s:
        left = s.split("/", 1)[0].strip()
        if len(left) >= 3:
            s = left
    s = re.sub(r"\b\d{2}[./-]\d{2}[./-]\d{2,4}\b", " ", s)
    s = re.sub(r"\d+", " ", s)
    s = re.sub(r"[^a-z\s&-]", " ", s)
    s = _LEGAL_AND_NOISE_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -")
    return s[:42]


def extract_brand_token(brand_key: str) -> str:
    """Return a distinctive primary brand token (e.g. 'kaufland', 'lidl', 'edeka') if unambiguous."""
    if not brand_key:
        return ""
    tokens = [t for t in brand_key.split() if len(t) >= 4 and t not in GENERIC_BRAND_TOKENS]
    return tokens[0] if tokens else ""


def _is_generic_aggregator(cp_low: str) -> bool:
    if not cp_low or len(cp_low) < 3 or cp_low in GENERIC_AGGREGATORS:
        return True
    return any(cp_low.startswith(p) for p in ("amazon ", "amzn ", "paypal", "abrechnung ", "sumup"))


class CategorizerService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db
        self._ctx: dict[str, Any] | None = None

    def invalidate_cache(self) -> None:
        self._ctx = None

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

    def _get_context(self) -> dict[str, Any]:
        if self._ctx is not None:
            return self._ctx

        with self.db.session() as conn:
            rules = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, name, pattern, match_field, category_id, priority, is_regex
                    FROM categorization_rules
                    WHERE enabled = 1
                    ORDER BY priority ASC, id ASC
                    """
                ).fetchall()
            ]
            cats = [
                dict(r)
                for r in conn.execute("SELECT id, name, kind FROM categories").fetchall()
            ]
            hist_rows = conn.execute(
                """
                SELECT t.counterparty, t.amount, t.category_id, c.name AS cat_name
                FROM transactions t
                JOIN categories c ON t.category_id = c.id
                WHERE t.counterparty IS NOT NULL
                  AND TRIM(t.counterparty) != ''
                  AND c.name != 'Non catégorisé'
                """
            ).fetchall()

        cats_by_id = {int(c["id"]): c for c in cats}
        cats_by_lower = {c["name"].strip().lower(): int(c["id"]) for c in cats}
        default_cat_id = cats_by_lower.get("non catégorisé")

        exact_counts: dict[tuple[str, str], Counter[int]] = defaultdict(Counter)
        brand_counts: dict[tuple[str, str], Counter[int]] = defaultdict(Counter)
        token_counts: dict[tuple[str, str], Counter[int]] = defaultdict(Counter)

        for r in hist_rows:
            cp = (r["counterparty"] or "").strip()
            cp_low = cp.lower()
            if _is_generic_aggregator(cp_low):
                continue
            amt = float(r["amount"] or 0.0)
            sign = "+" if amt > 0 else "-"
            cid = int(r["category_id"])
            exact_counts[(cp_low, sign)][cid] += 1

            bkey = normalize_counterparty_brand(cp)
            if len(bkey) >= 4:
                brand_counts[(bkey, sign)][cid] += 1
                tok = extract_brand_token(bkey)
                if tok:
                    token_counts[(tok, sign)][cid] += 1

        history_exact: dict[tuple[str, str], int] = {}
        for k, cnt in exact_counts.items():
            total = sum(cnt.values())
            best_cid, best_n = cnt.most_common(1)[0]
            if best_n / total >= 0.80:
                history_exact[k] = best_cid

        history_brand: dict[tuple[str, str], int] = {}
        for k, cnt in brand_counts.items():
            total = sum(cnt.values())
            best_cid, best_n = cnt.most_common(1)[0]
            if best_n / total >= 0.85:
                history_brand[k] = best_cid

        history_token: dict[tuple[str, str], int] = {}
        for k, cnt in token_counts.items():
            total = sum(cnt.values())
            best_cid, best_n = cnt.most_common(1)[0]
            if total >= 2 and best_n / total >= 0.90:
                history_token[k] = best_cid

        self._ctx = {
            "rules": rules,
            "cats_by_id": cats_by_id,
            "cats_by_lower": cats_by_lower,
            "default_cat_id": default_cat_id,
            "history_exact": history_exact,
            "history_brand": history_brand,
            "history_token": history_token,
        }
        return self._ctx

    @staticmethod
    def _resolve_cat(cats_by_lower: dict[str, int], candidates: tuple[str, ...]) -> int | None:
        for name in candidates:
            cid = cats_by_lower.get(name.lower())
            if cid is not None:
                return cid
        return None

    def _match_structural(
        self,
        cp_fold: str,
        desc_fold: str,
        amount: float,
        cats_by_lower: dict[str, int],
    ) -> int | None:
        combined = f"{cp_fold} {desc_fold}"

        if amount < 0:
            if ("ing-diba" in combined and any(k in combined for k in ("zinsen", "tilgung", "darlehen", "baufinanzierung", "sondertilgung"))) or (
                "zinsen" in desc_fold and "tilgung" in desc_fold
            ):
                return self._resolve_cat(cats_by_lower, ("Logement & Crédit",))
            if ("sparplan" in combined and "isin" in combined) or "wertpapier" in combined or "direkt-depot" in combined:
                return self._resolve_cat(cats_by_lower, ("Épargne & Investissement",))
            if "kreditkartenabrechnung" in desc_fold:
                return self._resolve_cat(cats_by_lower, ("Virements internes",))
            if any(k in desc_fold for k in ("entgelt giro", "entgelt karte", "kontofuehrungsgebuehr", "nacherstellung kontoauszug")):
                return self._resolve_cat(cats_by_lower, ("Frais bancaires",))
        elif amount > 0:
            if any(k in combined for k in ("lohn/gehalt", "lohn / gehalt", "entgeltabrechnung")):
                return self._resolve_cat(cats_by_lower, ("Salaire", "Salaire & Revenus"))
            if any(k in combined for k in ("kindergeld", "bayerngeld", "elterngeld", "familienkasse", "bundesagentur")):
                return self._resolve_cat(cats_by_lower, ("Allocations & Famille", "Salaire & Revenus"))
            if any(k in combined for k in ("dividende", "zinsabrechnung", "abrechnung siehe anlage", "pflichtinformation siehe anlage")):
                return self._resolve_cat(cats_by_lower, ("Dividendes & Intérêts", "Salaire & Revenus"))
            if any(k in desc_fold for k in ("rueckzahlung", "erstattung", "sofortbonus", "beitragsguthaben", "gutschrift", "mietkaution")):
                return self._resolve_cat(cats_by_lower, ("Remboursements & Retours", "Remboursements & Santé"))

        return None

    def match_category_id(
        self,
        counterparty: str,
        description: str,
        amount: float = 0.0,
        rules: list[dict[str, Any]] | None = None,
    ) -> int | None:
        ctx = self._get_context()
        active_rules = rules if rules is not None else ctx["rules"]
        cats_by_id = ctx["cats_by_id"]
        cats_by_lower = ctx["cats_by_lower"]
        default_cat_id = ctx["default_cat_id"]

        cp = (counterparty or "").strip()
        desc = (description or "").strip()
        combined = f"{cp} {desc}".strip()
        cp_fold = _fold(cp)
        desc_fold = _fold(desc)

        # 1. Sign- & description-aware structural bank signatures
        struct_cid = self._match_structural(cp_fold, desc_fold, amount, cats_by_lower)
        if struct_cid is not None:
            return struct_cid

        refund_cid = self._resolve_cat(cats_by_lower, ("Remboursements & Retours", "Remboursements & Santé"))

        # 2. Explicit categorization rules (with sign-aware refund safeguard for credits)
        for rule in active_rules:
            field = rule["match_field"]
            haystack = cp if field == "counterparty" else (desc if field == "description" else combined)
            if not haystack:
                continue
            pattern = rule["pattern"]
            matched = False
            if rule["is_regex"]:
                try:
                    if re.search(pattern, haystack, flags=re.IGNORECASE):
                        matched = True
                except re.error:
                    continue
            else:
                if pattern.lower() in haystack.lower():
                    matched = True

            if matched:
                rule_cid = int(rule["category_id"])
                if amount > 0 and refund_cid is not None:
                    cat_meta = cats_by_id.get(rule_cid)
                    if cat_meta and cat_meta.get("kind") == "expense":
                        return refund_cid
                return rule_cid

        # 3. Continuous local history memory (exact -> normalized brand -> primary brand token)
        cp_low = cp.lower()
        if not _is_generic_aggregator(cp_low):
            sign = "+" if amount > 0 else "-"
            if (cp_low, sign) in ctx["history_exact"]:
                return ctx["history_exact"][(cp_low, sign)]
            bkey = normalize_counterparty_brand(cp)
            if len(bkey) >= 4:
                if (bkey, sign) in ctx["history_brand"]:
                    return ctx["history_brand"][(bkey, sign)]
                tok = extract_brand_token(bkey)
                if tok and (tok, sign) in ctx["history_token"]:
                    return ctx["history_token"][(tok, sign)]

            # 4. Positive credit from a known expense merchant -> automatic refund!
            if amount > 0 and refund_cid is not None:
                if (cp_low, "-") in ctx["history_exact"] or (len(bkey) >= 4 and (bkey, "-") in ctx["history_brand"]):
                    return refund_cid

        return default_cat_id

    def apply_single_rule(self, rule_id: int, only_uncategorized: bool = False) -> int:
        """Apply ONLY one specific categorization rule without touching non-matching transactions."""
        self.invalidate_cache()
        ctx = self._get_context()
        cats_by_id = ctx["cats_by_id"]
        cats_by_lower = ctx["cats_by_lower"]
        default_cat_id = ctx["default_cat_id"]
        refund_cid = self._resolve_cat(cats_by_lower, ("Remboursements & Retours", "Remboursements & Santé"))

        updated = 0
        with self.db.session() as conn:
            rule = conn.execute(
                "SELECT * FROM categorization_rules WHERE id = ? AND enabled = 1",
                (int(rule_id),),
            ).fetchone()
            if not rule:
                return 0
            pattern = (rule["pattern"] or "").strip()
            if not pattern:
                return 0

            field = rule["match_field"]
            is_regex = bool(rule["is_regex"])
            rule_cid = int(rule["category_id"])
            if default_cat_id is not None and rule_cid == default_cat_id:
                return 0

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
                cp = (row["counterparty"] or "").strip()
                desc = (row["description"] or "").strip()
                combined = f"{cp} {desc}".strip()
                haystack = cp if field == "counterparty" else (desc if field == "description" else combined)
                if not haystack:
                    continue
                matched = False
                if is_regex:
                    try:
                        matched = bool(re.search(pattern, haystack, flags=re.IGNORECASE))
                    except re.error:
                        return 0
                else:
                    matched = pattern.lower() in haystack.lower()
                if not matched:
                    continue

                amt = float(row["amount"] or 0.0)
                target_cid = rule_cid
                if amt > 0 and refund_cid is not None:
                    cat_meta = cats_by_id.get(rule_cid)
                    if cat_meta and cat_meta.get("kind") == "expense":
                        target_cid = refund_cid

                if target_cid != row["category_id"]:
                    conn.execute(
                        "UPDATE transactions SET category_id = ? WHERE id = ?",
                        (target_cid, row["id"]),
                    )
                    updated += 1
        return updated

    def recategorize_all(self, only_uncategorized: bool = True) -> int:
        self.invalidate_cache()
        ctx = self._get_context()
        rules = ctx["rules"]
        default_cat_id = ctx["default_cat_id"]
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
                # SAFETY: NEVER decategorize an already-categorized transaction back to "Non catégorisé"!
                if default_cat_id is not None and new_cat == default_cat_id and row["category_id"] not in (None, default_cat_id):
                    continue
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
