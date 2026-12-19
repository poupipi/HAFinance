"""Smart multi-cadence recurring expense detector & confirmation manager.

Detects:
- weekly (hebdomadaire, ~7 days)
- monthly (mensuel, ~30 days)
- quarterly (trimestriel, ~91 days)
- yearly (annuel, ~365 days)

Supports multiple distinct contracts at the same merchant (e.g. E.ON Electricity 100€
and E.ON Gas 143€, or multiple insurance policies at Allianz) via amount sub-clustering
and distinguishing-keyword extraction.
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

# Maximum days since last payment before a recurring contract is considered expired/ended
MAX_OVERDUE_DAYS = {
    "weekly": 28,
    "monthly": 65,
    "quarterly": 140,
    "yearly": 420,
}

RECURRING_CATEGORY_HINTS: list[tuple[tuple[str, ...], str]] = [
    (("netflix", "spotify", "disney", "telekom", "vodafone", "o2", "1&1", "apple.com", "icloud", "openai", "youtube", "prime", "mobilfunk", "internet"), "Télécom & Abonnements"),
    (("allianz", "huk", "axa", "ergo", "adac", "techniker", "aok", "barmer", "versicherung", "haftpflicht", "hausrat", "mutuelle"), "Assurances & Santé"),
    (("vattenfall", "e.on", "e on", "eon", "enbw", "stadtwerke", "strom", "gas", "edf", "engie", "wasser", "heizung"), "Énergie & Charges"),
    (("miete", "hausgeld", "baufinanzierung", "darlehen", "kredit", "hypothek", "weg", "loyer"), "Logement & Crédit"),
    (("rundfunk", "gez", "finanzamt", "steuer", "grundsteuer", "impot"), "Impôts & Taxes"),
    (("db vertrieb", "deutschlandticket", "bvg", "mvg", "sncf", "bahn", "parkhaus"), "Transports & Mobilité"),
    (("fitness", "mcfit", "urban sports", "verein", "club", "sport", "gym", "kita", "musikschule"), "Loisirs & Voyages"),
    (("sparplan", "direkt-depot", "wertpapier", "trade republic", "scalable"), "Épargne & Investissement"),
]

# Meaningful domain words we prefer when naming split contracts from descriptions
PREFERRED_CONTRACT_WORDS = (
    "strom", "gas", "wärme", "waerme", "wasser", "heizung", "electricite", "électricité", "gaz",
    "mobilfunk", "internet", "festnetz", "glasfaser", "dsl", "icloud", "music", "tv",
    "kfz", "auto", "hausrat", "haftpflicht", "rechtsschutz", "wohngebäude", "kranken", "leben",
)


_UMLAUT_MAP = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_LEGAL_SUFFIX_RE = re.compile(
    r"\b(?:gmbh|ggmbh|ag|kg|ohg|ug|mbh|co|e\s*v|a\s*g|s\s*a|s\s*a\s*r\s*l|sarl|sas|limited|ltd|inc|stadtkasse)\b",
    re.IGNORECASE,
)


def _fold_text(text: str) -> str:
    return (text or "").lower().translate(_UMLAUT_MAP)


def normalize_merchant_key(counterparty: str, description: str = "") -> str:
    cp_fold = _fold_text(counterparty)
    desc_fold = _fold_text(description)
    combined = f"{cp_fold} {desc_fold}"

    # Canonicalize mortgage / loan installments whose counterparty drifts between bank exports
    # (e.g. Finanzguru 'ING' vs Enable Banking account-holder name, both having 'ING-DIBA AG ... ZINSEN ... TILGUNG')
    if "ing-diba" in combined and any(
        k in combined for k in ("zinsen", "tilgung", "darlehen", "baufinanzierung", "hypothek")
    ):
        return "ing-diba darlehen"
    if "zinsen" in desc_fold and "tilgung" in desc_fold:
        return "kredit darlehen"

    raw = (counterparty or "").strip() or (description or "").strip()
    s = _fold_text(raw)
    if s.strip() == "1&1" or re.search(r"\b1&1\b", s):
        return "1&1"
    s = re.sub(r"\b\d{2}[./-]\d{2}[./-]\d{2,4}\b", " ", s)
    s = re.sub(r"\d+", " ", s)
    s = re.sub(r"[^a-z\s&-]", " ", s)
    s = _LEGAL_SUFFIX_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -")
    return s[:42]


def compute_monthly_equivalent(amount: float, frequency: str) -> float:
    return round(abs(amount) * FREQUENCY_FACTORS.get(frequency, 1.0), 2)


def cluster_by_amount(items: list[dict[str, Any]], tolerance_pct: float = 0.15) -> list[list[dict[str, Any]]]:
    """Split a merchant's transactions into distinct amount clusters (separate contracts).

    Example: E.ON [100, 100, 100, 143, 143, 143] -> [[100, 100, 100], [143, 143, 143]].
    Small tariff adjustments (<= 15%, e.g. 100 -> 108) stay in the same contract cluster.
    """
    sorted_items = sorted(items, key=lambda x: abs(float(x["amount"])))
    clusters: list[list[dict[str, Any]]] = []
    for it in sorted_items:
        amt = abs(float(it["amount"]))
        if amt <= 0:
            continue
        placed = False
        for cl in clusters:
            med = statistics.median(abs(float(x["amount"])) for x in cl)
            # Allow ±15% or ±1.50€ for tiny subscriptions
            if abs(amt - med) <= max(1.5, med * tolerance_pct):
                cl.append(it)
                placed = True
                break
        if not placed:
            clusters.append([it])

    # Sort transactions inside each cluster chronologically
    for cl in clusters:
        cl.sort(key=lambda x: x["booking_date"])
    return clusters


def extract_distinguishing_label(cluster: list[dict[str, Any]], other_clusters: list[list[dict[str, Any]]]) -> str:
    """Find a distinguishing keyword (like 'Strom' vs 'Gas') between sibling contracts at the same merchant."""
    this_text = " ".join((x.get("description") or "").lower() for x in cluster)
    other_text = " ".join(
        (x.get("description") or "").lower() for oc in other_clusters for x in oc
    )

    for kw in PREFERRED_CONTRACT_WORDS:
        if kw in this_text and kw not in other_text:
            return kw.capitalize()

    # Fallback: distinctive word appearing in >=50% of this cluster's descriptions and absent from others
    def words_of(text: str) -> set[str]:
        return {w for w in re.findall(r"[a-zäöüßéèêàâôûîç]{4,}", text.lower()) if w not in ("sepa", "lastschrift", "abschlag", "vertrag", "kunden", "monat", "gmbh", "deutschland")}

    other_words = words_of(other_text)
    counts: Counter[str] = Counter()
    for x in cluster:
        for w in words_of(x.get("description") or ""):
            if w not in other_words:
                counts[w] += 1
    if counts:
        top_word, cnt = counts.most_common(1)[0]
        if cnt >= max(2, len(cluster) // 2):
            return top_word.capitalize()
    return ""


def parse_match_pattern(pattern: str) -> tuple[str, float | None]:
    """Parse 'merchant::100.00' -> ('merchant', 100.0) or 'merchant' -> ('merchant', None)."""
    if "::" in pattern:
        base, raw_amt = pattern.rsplit("::", 1)
        try:
            return base.strip().lower(), float(raw_amt)
        except ValueError:
            return pattern.strip().lower(), None
    return pattern.strip().lower(), None


def classify_cadence(dates: list[date]) -> tuple[str, float] | None:
    """Return (frequency, interval_consistency_score) or None if not periodic."""
    unique_dates = sorted(set(dates))
    if len(unique_dates) < 2:
        return None
    deltas = [(unique_dates[i] - unique_dates[i - 1]).days for i in range(1, len(unique_dates))]
    if not deltas:
        return None

    med = statistics.median(deltas)

    # Weekly: needs >= 3 occurrences
    if 5 <= med <= 9 and len(unique_dates) >= 3:
        good = sum(1 for d in deltas if 4 <= d <= 11)
        ratio = good / len(deltas)
        if ratio >= 0.6:
            return ("weekly", ratio)

    # Monthly: ~24..37 days, at least 2 distinct months
    if 24 <= med <= 37:
        months = {(d.year, d.month) for d in unique_dates}
        good = sum(1 for d in deltas if 20 <= d <= 42)
        ratio = good / len(deltas)
        if len(months) >= 2 and ratio >= 0.6:
            return ("monthly", ratio)

    # Quarterly: ~78..108 days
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
    valid_existing = [cid for cid in existing_cat_ids if cid is not None and cid != uncat_id]
    if valid_existing:
        return Counter(valid_existing).most_common(1)[0][0]

    rule_cat = categorizer.match_category_id(merchant, description, -10.0)
    if rule_cat and rule_cat != uncat_id:
        return rule_cat

    combined = f"{merchant} {description}".lower()
    for keywords, cat_name in RECURRING_CATEGORY_HINTS:
        if any(kw in combined for kw in keywords) and cat_name in cat_name_to_id:
            return cat_name_to_id[cat_name]

    return uncat_id


class RecurringService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def _load_debit_transactions(self, since_date: str | None = None) -> list[dict[str, Any]]:
        query = """
            SELECT t.id, t.booking_date, t.amount, t.counterparty, t.description,
                   t.category_id, COALESCE(c.kind, 'expense') AS cat_kind,
                   a.name AS account_name
            FROM transactions t
            JOIN accounts a ON t.account_id = a.id
            LEFT JOIN categories c ON t.category_id = c.id
            WHERE t.amount < 0
              AND COALESCE(c.kind, 'expense') != 'transfer'
        """
        params: list[Any] = []
        if since_date:
            query += " AND t.booking_date >= ?"
            params.append(since_date)
        query += " ORDER BY t.booking_date ASC"
        with self.db.session() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    @staticmethod
    def _is_cluster_covered_by_saved(
        merchant_key: str,
        med_amount: float,
        saved_rows: list[dict[str, Any]],
    ) -> bool:
        for row in saved_rows:
            base, target_amt = parse_match_pattern(row["match_pattern"])
            if not base:
                continue
            norm_base = normalize_merchant_key(base) or _fold_text(base)
            name_match = (
                norm_base == merchant_key
                or norm_base in merchant_key
                or merchant_key in norm_base
                or base == merchant_key
            )
            if not name_match:
                continue
            if target_amt is None:
                if row["status"] == "ignored":
                    return True
                exp = abs(float(row.get("expected_amount") or 0.0))
                if exp == 0 or abs(med_amount - exp) <= max(2.0, exp * 0.20):
                    return True
            else:
                if abs(med_amount - target_amt) <= max(2.0, target_amt * 0.20):
                    return True
        return False

    def get_overview(self, lookback_months: int = 12) -> dict[str, Any]:
        """Return confirmed recurring items, newly detected proposals, ignored items, and totals.

        When lookback_months > 0 (default 12):
        - Only contracts active within the last `lookback_months` months are proposed
          (last_date >= active_cutoff).
        - Weekly/monthly/quarterly cadence is evaluated strictly on the active window so
          old prices/cancelled contracts don't pollute current amounts.
        - Yearly cadence can look back an extra 14 months solely to confirm the ~365-day
          interval, while still requiring the latest payment to be within `lookback_months`.
        """
        today = date.today()
        active_cutoff: date | None = None
        yearly_cutoff_str: str | None = None
        if lookback_months > 0:
            active_cutoff = today - timedelta(days=int(lookback_months * 30.5))
            yearly_cutoff_str = (today - timedelta(days=int((lookback_months + 14) * 30.5))).isoformat()

        txs = self._load_debit_transactions(since_date=yearly_cutoff_str)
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

        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for tx in txs:
            key = normalize_merchant_key(tx["counterparty"], tx["description"])
            if len(key) < 3:
                continue
            grouped[key].append(tx)

        # Refresh live stats on confirmed items (using full debit history so tariff increases
        # and earlier installments are all visible!)
        all_debit_txs = self._load_debit_transactions(since_date=None) if yearly_cutoff_str else txs
        grouped_all: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for tx in all_debit_txs:
            k_all = normalize_merchant_key(tx["counterparty"], tx["description"])
            if len(k_all) >= 3:
                grouped_all[k_all].append(tx)

        confirmed_base_counts: Counter[str] = Counter()
        for it in saved_rows:
            if it["status"] == "confirmed":
                bp, _ = parse_match_pattern(it["match_pattern"])
                if bp:
                    confirmed_base_counts[normalize_merchant_key(bp) or bp] += 1

        confirmed: list[dict[str, Any]] = []
        archived: list[dict[str, Any]] = []
        ignored: list[dict[str, Any]] = []
        for item in saved_rows:
            if item["status"] == "ignored":
                ignored.append(item)
                continue
            base_pat, target_amt = parse_match_pattern(item["match_pattern"])
            norm_pat = normalize_merchant_key(base_pat) or base_pat
            has_sibling = confirmed_base_counts.get(norm_pat, 0) > 1
            item_cat_id = item.get("category_id")

            candidates = list(grouped_all.get(norm_pat, []))
            if not candidates:
                bp_fold = _fold_text(base_pat)
                candidates = [
                    t for t in all_debit_txs
                    if bp_fold in _fold_text(f"{t['counterparty']} {t['description']}")
                ]
            if target_amt is not None:
                matched = [
                    t for t in candidates
                    if abs(abs(float(t["amount"])) - target_amt) <= max(2.0, target_amt * 0.25)
                    or (not has_sibling and item_cat_id is not None and t.get("category_id") == item_cat_id)
                ]
            else:
                matched = candidates
            if matched:
                last_d = matched[-1]["booking_date"][:10]
                item["last_date"] = last_d
                item["occurrences"] = len(matched)
                try:
                    last_d_obj = date.fromisoformat(last_d)
                    nd = last_d_obj + timedelta(days=FREQUENCY_DAYS.get(item["frequency"], 30))
                    item["next_expected_date"] = nd.isoformat()
                    item["is_overdue"] = (today - last_d_obj).days > MAX_OVERDUE_DAYS.get(item["frequency"], 65)
                except ValueError:
                    item["is_overdue"] = False
                item["transactions"] = [
                    {
                        "id": t["id"],
                        "booking_date": t["booking_date"],
                        "amount": t["amount"],
                        "counterparty": t["counterparty"],
                        "description": t["description"],
                        "account_name": t.get("account_name", ""),
                    }
                    for t in reversed(matched[-24:])
                ]
            else:
                item["transactions"] = []
                item["is_overdue"] = False
            if item.get("is_active", 1):
                confirmed.append(item)
            else:
                archived.append(item)

        # Detect proposals per (merchant, amount-cluster), merging sequential tariff changes
        # and separating active vs expired (ended) contracts!
        proposals: list[dict[str, Any]] = []
        expired_proposals: list[dict[str, Any]] = []

        for key, merchant_items in grouped.items():
            recent_items = (
                [it for it in merchant_items if date.fromisoformat(it["booking_date"][:10]) >= active_cutoff]
                if active_cutoff
                else merchant_items
            )
            if not recent_items:
                continue

            raw_clusters = cluster_by_amount(merchant_items, tolerance_pct=0.15)
            valid_clusters: list[dict[str, Any]] = []
            for cl_full in raw_clusters:
                cl_recent = (
                    [it for it in cl_full if date.fromisoformat(it["booking_date"][:10]) >= active_cutoff]
                    if active_cutoff
                    else cl_full
                )
                if not cl_recent:
                    continue

                cadence = None
                chosen_cl = cl_recent
                if len(cl_recent) >= 2:
                    recent_dates = [date.fromisoformat(it["booking_date"][:10]) for it in cl_recent]
                    c_recent = classify_cadence(recent_dates)
                    if c_recent and c_recent[0] in ("weekly", "monthly", "quarterly"):
                        cadence = c_recent
                        chosen_cl = cl_recent

                if cadence is None and len(cl_full) >= 2:
                    full_dates = [date.fromisoformat(it["booking_date"][:10]) for it in cl_full]
                    c_full = classify_cadence(full_dates)
                    if c_full and c_full[0] == "yearly":
                        cadence = c_full
                        chosen_cl = cl_full

                if not cadence:
                    continue
                freq, interval_score = cadence
                med_amt = round(statistics.median(abs(float(it["amount"])) for it in chosen_cl), 2)
                if med_amt <= 0:
                    continue
                cl_dates = [date.fromisoformat(it["booking_date"][:10]) for it in chosen_cl]
                valid_clusters.append(
                    {
                        "items": chosen_cl,
                        "freq": freq,
                        "score": interval_score,
                        "amount": med_amt,
                        "min_date": min(cl_dates),
                        "max_date": max(cl_dates),
                        "price_change_note": "",
                    }
                )

            # Merge sequential tariff increases on the SAME merchant & frequency
            # (non-overlapping date ranges: old ended before new started -> 1 contract at new price!)
            valid_clusters.sort(key=lambda c: c["min_date"])
            merged_clusters: list[dict[str, Any]] = []
            for cl in valid_clusters:
                merged = False
                for prev in merged_clusters:
                    if prev["freq"] != cl["freq"]:
                        continue
                    gap_days = (cl["min_date"] - prev["max_date"]).days
                    max_gap = FREQUENCY_DAYS[cl["freq"]] * 2 + 15
                    # Strictly sequential (non-overlapping): prev ended before cl started
                    if 0 < gap_days <= max_gap:
                        old_amt = prev["amount"]
                        new_amt = cl["amount"]
                        prev["items"] = sorted(prev["items"] + cl["items"], key=lambda x: x["booking_date"])
                        prev["amount"] = new_amt
                        prev["max_date"] = max(prev["max_date"], cl["max_date"])
                        prev["score"] = max(prev["score"], cl["score"])
                        prev["price_change_note"] = f"Tarif mis à jour : {old_amt:.2f} € → {new_amt:.2f} €"
                        merged = True
                        break
                if not merged:
                    merged_clusters.append(cl)

            active_parallel_count = sum(
                1 for c in merged_clusters if (today - c["max_date"]).days <= MAX_OVERDUE_DAYS[c["freq"]]
            )
            is_multi_contract = active_parallel_count > 1

            for cl_idx, cl_obj in enumerate(merged_clusters):
                cl = cl_obj["items"]
                freq = cl_obj["freq"]
                interval_score = cl_obj["score"]
                med_amt = cl_obj["amount"]

                if self._is_cluster_covered_by_saved(key, med_amt, saved_rows):
                    continue

                latest = cl[-1]
                last_d_obj = cl_obj["max_date"]
                days_since_last = (today - last_d_obj).days
                is_expired = days_since_last > MAX_OVERDUE_DAYS[freq]
                next_d_obj = last_d_obj + timedelta(days=FREQUENCY_DAYS[freq])
                base_name = (latest["counterparty"] or latest["description"] or key).strip()[:60]

                if is_multi_contract and not is_expired:
                    others = [
                        vc["items"]
                        for i, vc in enumerate(merged_clusters)
                        if i != cl_idx and (today - vc["max_date"]).days <= MAX_OVERDUE_DAYS[vc["freq"]]
                    ]
                    dist = extract_distinguishing_label(cl, others)
                    display_name = f"{base_name} ({dist})" if dist else f"{base_name} (~{med_amt:.0f} €)"
                    match_pattern = f"{key}::{med_amt:.2f}"
                else:
                    display_name = base_name
                    match_pattern = f"{key}::{med_amt:.2f}" if len(merged_clusters) > 1 else key

                sugg_cat_id = suggest_recurring_category(
                    latest["counterparty"] or "",
                    latest["description"] or "",
                    [it["category_id"] for it in cl],
                    uncat_id,
                    cat_name_to_id,
                    categorizer,
                )
                cat_info = cat_by_id.get(sugg_cat_id) or {"id": uncat_id, "name": "Non catégorisé", "color": "#64748b"}
                confidence = "high" if (interval_score >= 0.8 and len(cl) >= 3) else "medium"
                monthly_eq = compute_monthly_equivalent(med_amt, freq)

                prop_dict = {
                    "name": display_name,
                    "match_pattern": match_pattern,
                    "frequency": freq,
                    "expected_amount": med_amt,
                    "monthly_equivalent": monthly_eq,
                    "occurrences": len(cl),
                    "last_date": last_d_obj.isoformat(),
                    "next_expected_date": next_d_obj.isoformat(),
                    "days_since_last": days_since_last,
                    "is_expired": is_expired,
                    "price_change_note": cl_obj["price_change_note"],
                    "confidence": confidence,
                    "suggested_category_id": cat_info["id"],
                    "suggested_category_name": cat_info["name"],
                    "suggested_category_color": cat_info["color"],
                    "tx_ids": [it["id"] for it in cl],
                    "transactions": [
                        {
                            "id": it["id"],
                            "booking_date": it["booking_date"],
                            "amount": it["amount"],
                            "counterparty": it["counterparty"],
                            "description": it["description"],
                            "account_name": it.get("account_name", ""),
                        }
                        for it in reversed(cl[-24:])
                    ],
                }
                if is_expired:
                    expired_proposals.append(prop_dict)
                else:
                    proposals.append(prop_dict)

        proposals.sort(key=lambda p: (p["confidence"] != "high", -p["monthly_equivalent"]))
        expired_proposals.sort(key=lambda p: p["last_date"], reverse=True)

        monthly_total = round(sum(float(c["monthly_equivalent"] or 0.0) for c in confirmed if c.get("is_active", 1)), 2)
        yearly_total = round(monthly_total * 12.0, 2)

        return {
            "confirmed": confirmed,
            "archived": archived,
            "proposals": proposals[:50],
            "expired_proposals": expired_proposals[:30],
            "ignored": ignored,
            "summary": {
                "confirmed_count": len(confirmed),
                "proposals_count": len(proposals),
                "expired_count": len(expired_proposals) + len(archived),
                "monthly_total": monthly_total,
                "yearly_total": yearly_total,
                "lookback_months": lookback_months,
            },
        }

    def set_active(self, item_id: int, is_active: bool) -> bool:
        with self.db.session() as conn:
            cur = conn.execute(
                "UPDATE recurring_items SET is_active = ? WHERE id = ?",
                (1 if is_active else 0, item_id),
            )
            return cur.rowcount > 0

    def reset_all(self) -> int:
        with self.db.session() as conn:
            cur = conn.execute("DELETE FROM recurring_items")
            return int(cur.rowcount)

    def get_active_monthly_threshold(self) -> float:
        with self.db.session() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(monthly_equivalent), 0) AS total "
                "FROM recurring_items WHERE status = 'confirmed' AND is_active = 1"
            ).fetchone()
        return round(float(row["total"] or 0.0), 2)

    def classify_fixed_transactions(self, tx_rows: list[dict[str, Any]]) -> dict[int, str]:
        """Map transaction IDs -> fixed contract/income label.

        - Debits (< 0): matched against confirmed recurring_items (active or archived),
          with normalized merchant keys and tariff-increase tolerance when no sibling
          contract shares the same merchant.
        - Credits (> 0): matched as fixed income using DB-wide recurring income history
          (>= 2 distinct months with consistent amount, or regular salary/benefit keywords),
          excluding internal transfers and merchant refunds/returns.
        """
        fixed_map: dict[int, str] = {}
        with self.db.session() as conn:
            confirmed_items = [
                dict(r)
                for r in conn.execute(
                    "SELECT name, match_pattern, expected_amount, category_id FROM recurring_items WHERE status = 'confirmed'"
                ).fetchall()
            ]
            # Compute recurring income keys across full DB so single-month filters stay accurate
            all_pos_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT t.id, t.booking_date, t.amount, t.counterparty, t.description,
                           COALESCE(c.kind, 'expense') AS cat_kind,
                           COALESCE(c.name, '') AS cat_name
                    FROM transactions t
                    LEFT JOIN categories c ON t.category_id = c.id
                    WHERE t.amount > 0
                      AND COALESCE(c.kind, 'expense') != 'transfer'
                    """
                ).fetchall()
            ]

        parsed_items: list[tuple[str, str, str, float | None, int | None]] = []
        base_counts: Counter[str] = Counter()
        for item in confirmed_items:
            base_pat, target_amt = parse_match_pattern(item["match_pattern"])
            if base_pat:
                norm_pat = normalize_merchant_key(base_pat) or base_pat
                bp_fold = _fold_text(base_pat)
                parsed_items.append((item["name"], bp_fold, norm_pat, target_amt, item.get("category_id")))
                base_counts[norm_pat] += 1

        salary_re = re.compile(
            r"gehalt|lohn|salaire|entgelt|kindergeld|elterngeld|bayerngeld|familienkasse|rente|pension|besoldung",
            re.IGNORECASE,
        )
        refund_cat_re = re.compile(r"remboursement|retour|refund", re.IGNORECASE)

        # Identify recurring positive income keys DB-wide
        income_by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for pr in all_pos_rows:
            if refund_cat_re.search(pr.get("cat_name") or ""):
                continue
            nk = normalize_merchant_key(pr.get("counterparty") or "", pr.get("description") or "")
            if len(nk) >= 3:
                income_by_key[nk].append(pr)

        recurring_income_keys: dict[str, str] = {}
        for key, items in income_by_key.items():
            months = {str(it["booking_date"])[:7] for it in items}
            if len(months) >= 2:
                amts = [float(it["amount"]) for it in items]
                med = statistics.median(amts)
                if med > 0:
                    consistent = sum(1 for a in amts if abs(a - med) / med <= 0.30)
                    if consistent >= 2:
                        sample_cp = (items[-1].get("counterparty") or key)[:30]
                        recurring_income_keys[key] = f"Revenu régulier ({sample_cp})"

        for tx in tx_rows:
            tid = tx["id"]
            amt = float(tx["amount"])
            cp = tx.get("counterparty") or ""
            desc = tx.get("description") or ""
            combined_fold = _fold_text(f"{cp} {desc}")
            norm_key = normalize_merchant_key(cp, desc)
            cat_kind = tx.get("category_kind") or tx.get("cat_kind") or "expense"
            cat_name = tx.get("category_name") or tx.get("cat_name") or ""

            if cat_kind == "transfer":
                continue

            if amt < 0:
                abs_amt = abs(amt)
                tx_cat_id = tx.get("category_id")
                for name, bp_fold, norm_pat, target_amt, item_cat_id in parsed_items:
                    is_match = (
                        norm_pat == norm_key
                        or (len(norm_pat) >= 3 and norm_pat in norm_key)
                        or (len(bp_fold) >= 3 and bp_fold in combined_fold)
                    )
                    if not is_match:
                        continue
                    has_sibling = base_counts[norm_pat] > 1
                    if (
                        target_amt is None
                        or abs(abs_amt - target_amt) <= max(2.0, target_amt * 0.25)
                        or (not has_sibling and item_cat_id is not None and tx_cat_id == item_cat_id)
                    ):
                        fixed_map[tid] = name
                        break
            elif amt > 0:
                if refund_cat_re.search(cat_name):
                    continue
                if salary_re.search(combined_fold):
                    fixed_map[tid] = "Revenu régulier"
                elif norm_key in recurring_income_keys:
                    fixed_map[tid] = recurring_income_keys[norm_key]

        return fixed_map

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
        base_pat, _ = parse_match_pattern(pat)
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

            if apply_category and category_id:
                if tx_ids:
                    for tid in tx_ids:
                        cur = conn.execute(
                            "UPDATE transactions SET category_id = ? WHERE id = ?",
                            (int(category_id), int(tid)),
                        )
                        categorized_tx += cur.rowcount
                else:
                    like = f"%{base_pat}%"
                    cur = conn.execute(
                        "UPDATE transactions SET category_id = ? "
                        "WHERE LOWER(counterparty) LIKE ? OR LOWER(description) LIKE ?",
                        (int(category_id), like, like),
                    )
                    categorized_tx += cur.rowcount

            if create_rule and category_id and len(base_pat) >= 3:
                exists = conn.execute(
                    "SELECT id FROM categorization_rules WHERE LOWER(pattern) = ?",
                    (base_pat,),
                ).fetchone()
                if not exists:
                    conn.execute(
                        """
                        INSERT INTO categorization_rules
                            (name, pattern, match_field, category_id, priority, is_regex, enabled)
                        VALUES (?, ?, 'any', ?, 25, 0, 1)
                        """,
                        (f"Abo: {name.strip()[:45]}", base_pat, int(category_id)),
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

    def update_item(
        self,
        item_id: int,
        name: str | None = None,
        match_pattern: str | None = None,
        frequency: str | None = None,
        expected_amount: float | None = None,
    ) -> dict[str, Any] | None:
        with self.db.session() as conn:
            row = conn.execute("SELECT * FROM recurring_items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                return None
            new_name = (name or row["name"]).strip()
            new_pat = (match_pattern or row["match_pattern"]).strip().lower()
            new_freq = frequency if frequency in FREQUENCY_FACTORS else row["frequency"]
            new_amt = round(abs(float(expected_amount)), 2) if expected_amount is not None else float(row["expected_amount"])
            new_monthly = compute_monthly_equivalent(new_amt, new_freq)
            conn.execute(
                """
                UPDATE recurring_items
                SET name = ?, match_pattern = ?, frequency = ?, expected_amount = ?, monthly_equivalent = ?
                WHERE id = ?
                """,
                (new_name, new_pat, new_freq, new_amt, new_monthly, item_id),
            )
            updated = conn.execute("SELECT * FROM recurring_items WHERE id = ?", (item_id,)).fetchone()
            return dict(updated) if updated else None
