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

import calendar
import json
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


def _add_months_cal(d: date, months: int) -> date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    last = calendar.monthrange(y, m)[1]
    return date(y, m, min(d.day, last))


def infer_frequency_from_dates(dates: list[date]) -> tuple[str | None, str]:
    """Infer cadence strictly from selected transaction dates (±4 days for monthly/quarterly/yearly, ±2 days for weekly)."""
    if len(dates) < 2:
        return None, "Une seule opération sélectionnée : précise la fréquence manuellement."
    ordered = sorted(dates)
    pairs = list(zip(ordered, ordered[1:]))

    if all(abs((d2 - d1).days - 7) <= 2 for d1, d2 in pairs):
        return "weekly", "Fréquence hebdomadaire détectée automatiquement (±2 jours)."
    if all(abs((d2 - _add_months_cal(d1, 1)).days) <= 4 for d1, d2 in pairs):
        return "monthly", "Fréquence mensuelle détectée automatiquement (±4 jours)."
    if all(abs((d2 - _add_months_cal(d1, 3)).days) <= 4 for d1, d2 in pairs):
        return "quarterly", "Fréquence trimestrielle détectée automatiquement (±4 jours)."
    if all(abs((d2 - _add_months_cal(d1, 12)).days) <= 4 for d1, d2 in pairs):
        return "yearly", "Fréquence annuelle détectée automatiquement (±4 jours)."

    gaps = [f"{(d2 - d1).days} j" for d1, d2 in pairs[:4]]
    return (
        None,
        f"Périodicité non reconnue automatiquement (écarts : {', '.join(gaps)} ; tolérance ±4 j) : précise la fréquence manuellement.",
    )


def _extract_tx_mandate_id(raw_json_str: str | None, description: str = "") -> str:
    if raw_json_str:
        try:
            obj = json.loads(raw_json_str)
            if isinstance(obj, dict):
                m = str(obj.get("mandate_id") or obj.get("mandatsreferenz") or "").strip()
                if m:
                    return m
        except Exception:
            pass
    if description:
        m_re = re.search(r"(?:MREF\+|Mandatsreferenz\s*[:=]?\s*)([A-Za-z0-9./:+_-]{3,50})", description, re.IGNORECASE)
        if m_re:
            return m_re.group(1).strip()
    return ""


def _normalize_recipient_strict(counterparty: str) -> str:
    """Normalize recipient/counterparty for strict same-counterparty check."""
    s = _fold_text(counterparty or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _word_boundary_match(needle: str, haystack: str) -> bool:
    """Match needle in haystack only on alphanumeric word boundaries (avoids 'ing' matching 'versicherung'/'booking')."""
    if not needle or not haystack:
        return False
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack))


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


def _amount_matches_recurring(abs_amt: float, ref_amt: float, direction: str = "expense") -> bool:
    """Match a transaction amount against a recurring item's reference amount.

    - Expenses: strict symmetric ±25% (min ±2€) so separate contracts at the same merchant never collide.
    - Incomes: asymmetric tolerance — keeps the -25% floor (ignores tiny refunds/expense claims)
      while allowing upward spikes up to 5x base (bonuses, 13th month, annual incentives).
    """
    if ref_amt <= 0:
        return True
    if direction == "income":
        low = min(ref_amt - 2.0, ref_amt * 0.75)
        high = max(ref_amt + 2.0, ref_amt * 5.0)
        return low <= abs_amt <= high
    return abs(abs_amt - ref_amt) <= max(2.0, ref_amt * 0.25)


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
            SELECT t.id, t.account_id, t.booking_date, t.amount, t.counterparty, t.description, t.raw_json,
                   t.category_id, COALESCE(c.kind, 'expense') AS cat_kind,
                   a.name AS account_name
            FROM transactions t
            JOIN accounts a ON t.account_id = a.id
            LEFT JOIN categories c ON t.category_id = c.id
            WHERE t.amount < 0
              AND NOT (t.tx_type = 'virement_interne' OR (COALESCE(t.tx_type, '') = '' AND COALESCE(c.kind, 'expense') = 'transfer'))
        """
        params: list[Any] = []
        if since_date:
            query += " AND t.booking_date >= ?"
            params.append(since_date)
        query += " ORDER BY t.booking_date ASC"
        with self.db.session() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def _load_credit_transactions(self, since_date: str | None = None) -> list[dict[str, Any]]:
        query = """
            SELECT t.id, t.account_id, t.booking_date, t.amount, t.counterparty, t.description, t.raw_json,
                   t.category_id, COALESCE(c.kind, 'income') AS cat_kind,
                   a.name AS account_name
            FROM transactions t
            JOIN accounts a ON t.account_id = a.id
            LEFT JOIN categories c ON t.category_id = c.id
            WHERE t.amount > 0
              AND NOT (t.tx_type = 'virement_interne' OR (COALESCE(t.tx_type, '') = '' AND COALESCE(c.kind, 'income') = 'transfer'))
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

        # Refresh live stats on confirmed items (using full debit & credit history)
        all_debit_txs = self._load_debit_transactions(since_date=None) if yearly_cutoff_str else txs
        all_credit_txs = self._load_credit_transactions(since_date=None)
        grouped_all_debit: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for tx in all_debit_txs:
            k_all = normalize_merchant_key(tx["counterparty"], tx["description"])
            if len(k_all) >= 3:
                grouped_all_debit[k_all].append(tx)
        grouped_all_credit: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for tx in all_credit_txs:
            k_all = normalize_merchant_key(tx["counterparty"], tx["description"])
            if len(k_all) >= 3:
                grouped_all_credit[k_all].append(tx)

        confirmed_base_counts: Counter[tuple[str, str]] = Counter()
        for it in saved_rows:
            if it["status"] == "confirmed":
                bp, _ = parse_match_pattern(it["match_pattern"])
                if bp:
                    d_dir = it.get("direction") or "expense"
                    confirmed_base_counts[(d_dir, normalize_merchant_key(bp) or bp)] += 1

        confirmed: list[dict[str, Any]] = []
        confirmed_incomes: list[dict[str, Any]] = []
        archived: list[dict[str, Any]] = []
        ignored: list[dict[str, Any]] = []
        for item in saved_rows:
            if item["status"] == "ignored":
                ignored.append(item)
                continue
            item_dir = item.get("direction") or "expense"
            item["direction"] = item_dir
            pool_txs = all_credit_txs if item_dir == "income" else all_debit_txs
            pool_grouped = grouped_all_credit if item_dir == "income" else grouped_all_debit

            base_pat, target_amt = parse_match_pattern(item["match_pattern"])
            norm_pat = normalize_merchant_key(base_pat) or base_pat
            ref_amt = target_amt if target_amt is not None else abs(float(item.get("expected_amount") or 0.0))

            # Optional mandate-based pattern: "mref:<mandate_id>"
            if base_pat.startswith("mref:"):
                mref_target = base_pat[5:].strip().lower()
                candidates = [
                    t for t in pool_txs
                    if _extract_tx_mandate_id(t.get("raw_json"), t.get("description") or "").lower() == mref_target
                ]
            else:
                candidates = list(pool_grouped.get(norm_pat, []))
                if not candidates:
                    bp_fold = _fold_text(base_pat)
                    candidates = [
                        t for t in pool_txs
                        if _word_boundary_match(bp_fold, _fold_text(f"{t['counterparty']} {t['description']}"))
                    ]
            if ref_amt > 0:
                matched = [
                    t for t in candidates
                    if _amount_matches_recurring(abs(float(t["amount"])), ref_amt, item_dir)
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
                item["account_id"] = matched[-1].get("account_id")
                item["account_name"] = matched[-1].get("account_name", "")
                item["transactions"] = [
                    {
                        "id": t["id"],
                        "account_id": t.get("account_id"),
                        "booking_date": t["booking_date"],
                        "amount": t["amount"],
                        "counterparty": t["counterparty"],
                        "description": t["description"],
                        "account_name": t.get("account_name", ""),
                    }
                    for t in reversed(matched[-24:])
                ]
            else:
                item["account_id"] = None
                item["account_name"] = ""
                item["transactions"] = []
                item["is_overdue"] = False
            if item.get("is_active", 1):
                if item_dir == "income":
                    confirmed_incomes.append(item)
                else:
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
        income_monthly_total = round(sum(float(c["monthly_equivalent"] or 0.0) for c in confirmed_incomes if c.get("is_active", 1)), 2)
        income_yearly_total = round(income_monthly_total * 12.0, 2)

        return {
            "confirmed": confirmed,
            "confirmed_incomes": confirmed_incomes,
            "archived": archived,
            "proposals": proposals[:50],
            "expired_proposals": expired_proposals[:30],
            "ignored": ignored,
            "summary": {
                "confirmed_count": len(confirmed),
                "income_confirmed_count": len(confirmed_incomes),
                "proposals_count": len(proposals),
                "expired_count": len(expired_proposals) + len(archived),
                "monthly_total": monthly_total,
                "yearly_total": yearly_total,
                "income_monthly_total": income_monthly_total,
                "income_yearly_total": income_yearly_total,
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
                "FROM recurring_items WHERE status = 'confirmed' AND is_active = 1 AND COALESCE(direction, 'expense') = 'expense'"
            ).fetchone()
        return round(float(row["total"] or 0.0), 2)

    def classify_fixed_transactions(
        self,
        tx_rows: list[dict[str, Any]],
        include_heuristic_income: bool = True,
        active_only: bool = False,
    ) -> dict[int, str]:
        """Map transaction IDs -> fixed contract/income label.

        - Debits (< 0): matched against confirmed recurring_items using normalized
          merchant keys (word-boundary safe), optional SEPA mandate_id (mref:), and
          amount proximity (±25% or ±2€ around target_amt / expected_amount) so two
          distinct contracts or one-off purchases at the same counterparty never collide.
        - Credits (> 0): matched against confirmed income recurring_items; when
          include_heuristic_income=True, also falls back to DB-wide recurring income
          history (>= 2 distinct months with consistent amount, or regular salary/benefit
          keywords), excluding internal transfers and merchant refunds/returns.
        """
        fixed_map: dict[int, str] = {}
        if not tx_rows:
            return fixed_map

        active_sql = " AND is_active = 1" if active_only else ""
        with self.db.session() as conn:
            confirmed_items = [
                dict(r)
                for r in conn.execute(
                    "SELECT name, match_pattern, expected_amount, category_id, COALESCE(direction, 'expense') AS direction "
                    f"FROM recurring_items WHERE status = 'confirmed'{active_sql}"
                ).fetchall()
            ]
            all_pos_rows: list[dict[str, Any]] = []
            if include_heuristic_income:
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
                          AND NOT (t.tx_type = 'virement_interne' OR (COALESCE(t.tx_type, '') = '' AND COALESCE(c.kind, 'expense') = 'transfer'))
                        """
                    ).fetchall()
                ]

            parsed_items: list[tuple[str, str, str, str, float]] = []
            has_mref_pattern = False
            for item in confirmed_items:
                base_pat, target_amt = parse_match_pattern(item["match_pattern"])
                if base_pat:
                    d_dir = item.get("direction") or "expense"
                    if base_pat.startswith("mref:"):
                        norm_pat = base_pat
                        has_mref_pattern = True
                    else:
                        norm_pat = normalize_merchant_key(base_pat) or base_pat
                    bp_fold = _fold_text(base_pat)
                    ref_amt = target_amt if target_amt is not None else abs(float(item.get("expected_amount") or 0.0))
                    parsed_items.append((d_dir, item["name"], bp_fold, norm_pat, ref_amt))

            raw_json_by_id: dict[int, str] = {}
            if has_mref_pattern:
                missing_ids = [int(tx["id"]) for tx in tx_rows if "raw_json" not in tx and tx.get("id") is not None]
                for i in range(0, len(missing_ids), 400):
                    chunk = missing_ids[i : i + 400]
                    ph = ",".join("?" for _ in chunk)
                    for r in conn.execute(
                        f"SELECT id, raw_json FROM transactions WHERE id IN ({ph})",
                        chunk,
                    ).fetchall():
                        raw_json_by_id[int(r["id"])] = r["raw_json"] or ""

        salary_re = re.compile(
            r"gehalt|lohn|salaire|entgelt|kindergeld|elterngeld|bayerngeld|familienkasse|rente|pension|besoldung",
            re.IGNORECASE,
        )
        refund_cat_re = re.compile(r"remboursement|retour|refund", re.IGNORECASE)

        recurring_income_keys: dict[str, str] = {}
        if include_heuristic_income and all_pos_rows:
            income_by_key: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for pr in all_pos_rows:
                if refund_cat_re.search(pr.get("cat_name") or ""):
                    continue
                nk = normalize_merchant_key(pr.get("counterparty") or "", pr.get("description") or "")
                if len(nk) >= 3:
                    income_by_key[nk].append(pr)

            for key, items in income_by_key.items():
                months = {str(it["booking_date"])[:7] for it in items}
                if len(months) >= 2:
                    amts = sorted(float(it["amount"]) for it in items)
                    base_idx = min(len(amts) - 1, max(0, (len(amts) - 1) // 3))
                    base_ref = amts[base_idx] if len(amts) >= 3 else amts[0]
                    if base_ref > 0:
                        consistent = sum(
                            1 for a in amts if _amount_matches_recurring(a, base_ref, "income")
                        )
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

            if tx.get("tx_type") == "virement_interne" or (not tx.get("tx_type") and cat_kind == "transfer"):
                continue

            raw_json_val = tx["raw_json"] if "raw_json" in tx else raw_json_by_id.get(int(tid), "")

            def _matches_saved_item(item_dir: str) -> str | None:
                abs_amt = abs(amt)
                tx_mref = _extract_tx_mandate_id(raw_json_val, desc).lower() if has_mref_pattern else ""
                for d_dir, name, bp_fold, norm_pat, ref_amt in parsed_items:
                    if d_dir != item_dir:
                        continue
                    if norm_pat.startswith("mref:"):
                        is_match = bool(tx_mref and tx_mref == norm_pat[5:].strip().lower())
                    else:
                        is_match = (
                            norm_pat == norm_key
                            or (len(norm_pat) >= 3 and _word_boundary_match(norm_pat, norm_key))
                            or (len(bp_fold) >= 3 and _word_boundary_match(bp_fold, combined_fold))
                        )
                    if not is_match:
                        continue
                    if _amount_matches_recurring(abs_amt, ref_amt, item_dir):
                        return name
                return None

            if amt < 0:
                hit = _matches_saved_item("expense")
                if hit:
                    fixed_map[tid] = hit
            elif amt > 0:
                hit = _matches_saved_item("income")
                if hit:
                    fixed_map[tid] = hit
                elif include_heuristic_income and not refund_cat_re.search(cat_name):
                    if salary_re.search(combined_fold):
                        fixed_map[tid] = "Revenu régulier"
                    elif norm_key in recurring_income_keys:
                        fixed_map[tid] = recurring_income_keys[norm_key]

        return fixed_map

    def analyze_transactions_for_recurring(self, tx_ids: list[int]) -> dict[str, Any]:
        """Validate a set of transactions for manual recurring item creation & infer cadence."""
        unique_ids: list[int] = []
        seen_ids: set[int] = set()
        for raw_id in tx_ids or []:
            try:
                tid = int(raw_id)
            except (TypeError, ValueError):
                continue
            if tid > 0 and tid not in seen_ids:
                seen_ids.add(tid)
                unique_ids.append(tid)

        if not unique_ids:
            return {
                "valid": False,
                "error": "Sélectionne au moins une transaction.",
                "tx_ids": [],
                "transactions": [],
            }

        ph = ",".join("?" for _ in unique_ids)
        with self.db.session() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT
                        t.id, t.account_id, t.booking_date, t.amount,
                        t.counterparty, t.description, t.category_id, t.raw_json,
                        a.name AS account_name,
                        COALESCE(c.name, 'Non catégorisé') AS category_name,
                        COALESCE(c.kind, 'expense') AS category_kind
                    FROM transactions t
                    JOIN accounts a ON t.account_id = a.id
                    LEFT JOIN categories c ON t.category_id = c.id
                    WHERE t.id IN ({ph})
                    ORDER BY t.booking_date ASC, t.id ASC
                    """,
                    unique_ids,
                ).fetchall()
            ]
            cat_rows = [dict(r) for r in conn.execute("SELECT id, name, kind, color FROM categories").fetchall()]

        if len(rows) != len(unique_ids):
            return {
                "valid": False,
                "error": "Une ou plusieurs transactions sélectionnées sont introuvables.",
                "tx_ids": unique_ids,
                "transactions": [],
            }

        tx_summaries = [
            {
                "id": r["id"],
                "booking_date": r["booking_date"],
                "amount": float(r["amount"]),
                "counterparty": r.get("counterparty") or "",
                "description": r.get("description") or "",
                "account_name": r.get("account_name") or "",
                "category_id": r.get("category_id"),
                "category_name": r.get("category_name") or "Non catégorisé",
            }
            for r in rows
        ]

        # 1. Must NOT already belong to an active confirmed recurring item
        confirmed_map = self.classify_fixed_transactions(rows, include_heuristic_income=False, active_only=True)
        already_linked = sorted({confirmed_map[r["id"]] for r in rows if r["id"] in confirmed_map})
        if already_linked:
            return {
                "valid": False,
                "error": f"Au moins une transaction fait déjà partie d'un abonnement existant ({', '.join(already_linked[:3])}).",
                "tx_ids": unique_ids,
                "transactions": tx_summaries,
            }

        # 2. Same direction (all expenses or all incomes, non-zero)
        amts = [float(r["amount"]) for r in rows]
        if any(a == 0 for a in amts):
            return {
                "valid": False,
                "error": "Impossible de créer un abonnement avec une transaction de montant nul.",
                "tx_ids": unique_ids,
                "transactions": tx_summaries,
            }
        has_neg = any(a < 0 for a in amts)
        has_pos = any(a > 0 for a in amts)
        if has_neg and has_pos:
            return {
                "valid": False,
                "error": "Toutes les transactions sélectionnées doivent être dans le même sens (toutes dépenses ou tous revenus).",
                "tx_ids": unique_ids,
                "transactions": tx_summaries,
            }
        direction = "expense" if has_neg else "income"

        # 3. Same recipient / counterparty (strict check)
        norm_cps = [_normalize_recipient_strict(r.get("counterparty") or "") for r in rows]
        if any(not cp for cp in norm_cps):
            return {
                "valid": False,
                "error": "Le destinataire / émetteur est vide sur au moins une transaction sélectionnée.",
                "direction": direction,
                "tx_ids": unique_ids,
                "transactions": tx_summaries,
            }
        if len(set(norm_cps)) > 1:
            distinct_raw: list[str] = []
            seen_cp: set[str] = set()
            for r in rows:
                nc = _normalize_recipient_strict(r.get("counterparty") or "")
                if nc not in seen_cp:
                    seen_cp.add(nc)
                    distinct_raw.append((r.get("counterparty") or "").strip())
            return {
                "valid": False,
                "error": f"Le destinataire doit être identique pour chaque transaction (trouvés : {', '.join(distinct_raw[:3])}).",
                "direction": direction,
                "tx_ids": unique_ids,
                "transactions": tx_summaries,
            }

        # 4. Consistent amounts: strict ±10% for expenses; asymmetric bonus-friendly tolerance for incomes (up to 5x base)
        abs_amts = [abs(a) for a in amts]
        med_amt = round(float(statistics.median(abs_amts)), 2)
        bonus_warning: str | None = None
        if len(abs_amts) == 2:
            avg_amt = (abs_amts[0] + abs_amts[1]) / 2.0
            rel_diff = abs(abs_amts[0] - abs_amts[1]) / avg_amt if avg_amt > 0 else 1.0
            amt_ok = rel_diff <= 0.10 + 1e-6
            max_dev_pct = round(rel_diff * 100.0, 1)
        else:
            deviations = [abs(a - med_amt) / med_amt for a in abs_amts] if med_amt > 0 else [1.0]
            max_dev = max(deviations)
            amt_ok = max_dev <= 0.10 + 1e-6
            max_dev_pct = round(max_dev * 100.0, 1)

        if not amt_ok and direction == "income":
            min_a = min(abs_amts)
            max_a = max(abs_amts)
            if min_a > 0 and (max_a / min_a) <= 5.0 + 1e-6:
                # Conservative base salary (median of lower non-bonus cluster)
                base_cluster = [a for a in abs_amts if a <= min_a * 1.15]
                med_amt = round(float(statistics.median(base_cluster)), 2)
                amt_ok = True
                bonus_warning = (
                    f"Variations détectées ({min_a:.2f} € → {max_a:.2f} €, ex. prime / 13e mois) : "
                    f"le montant de base retenu pour les prévisions est {med_amt:.2f} € (hors pics), "
                    f"et les mois de bonus resteront automatiquement rattachés."
                )
            else:
                return {
                    "valid": False,
                    "error": (
                        f"L'écart entre les montants est trop élevé "
                        f"(min : {min_a:.2f} €, max : {max_a:.2f} €). "
                        f"Vérifie qu'un petit remboursement ponctuel n'est pas mélangé avec ton salaire."
                    ),
                    "direction": direction,
                    "counterparty": (rows[-1].get("counterparty") or "").strip(),
                    "expected_amount": med_amt,
                    "tx_ids": unique_ids,
                    "transactions": tx_summaries,
                }

        if not amt_ok:
            return {
                "valid": False,
                "error": (
                    f"Les montants doivent être similaires à ±10 % près "
                    f"(min : {min(abs_amts):.2f} €, max : {max(abs_amts):.2f} €, écart : {max_dev_pct:.1f} %)."
                ),
                "direction": direction,
                "counterparty": (rows[-1].get("counterparty") or "").strip(),
                "expected_amount": med_amt,
                "tx_ids": unique_ids,
                "transactions": tx_summaries,
            }

        # 5. Infer frequency from dates (±4 days for monthly/quarterly/yearly, ±2 days for weekly)
        tx_dates = [date.fromisoformat(str(r["booking_date"])[:10]) for r in rows]
        detected_freq, freq_msg = infer_frequency_from_dates(tx_dates)

        # 6. Build match pattern (prefer Mandatsreferenz if present and identical across all selected rows)
        mandates = [_extract_tx_mandate_id(r.get("raw_json"), r.get("description") or "") for r in rows]
        common_mref = mandates[0] if (mandates[0] and all(m == mandates[0] for m in mandates)) else ""
        latest = rows[-1]
        latest_cp = (latest.get("counterparty") or "").strip()
        latest_desc = (latest.get("description") or "").strip()
        if common_mref:
            match_pattern = f"mref:{common_mref.lower()}::{med_amt:.2f}"
        else:
            mkey = normalize_merchant_key(latest_cp, latest_desc) or norm_cps[0]
            match_pattern = f"{mkey}::{med_amt:.2f}"

        # 7. Suggest category
        uncat_id = next((c["id"] for c in cat_rows if c["name"] == "Non catégorisé"), None)
        cat_name_to_id = {c["name"]: c["id"] for c in cat_rows}
        non_uncat = [r["category_id"] for r in rows if r.get("category_id") and r["category_id"] != uncat_id]
        if non_uncat:
            sugg_cat_id = Counter(non_uncat).most_common(1)[0][0]
        elif direction == "income":
            sugg_cat_id = (
                cat_name_to_id.get("Salaire & Revenus")
                or cat_name_to_id.get("Revenus & Salaires")
                or next((c["id"] for c in cat_rows if c.get("kind") == "income"), uncat_id)
            )
        else:
            sugg_cat_id = suggest_recurring_category(
                latest_cp,
                latest_desc,
                [r.get("category_id") for r in rows],
                uncat_id,
                cat_name_to_id,
                CategorizerService(self.db),
            )

        return {
            "valid": True,
            "error": None,
            "direction": direction,
            "counterparty": latest_cp,
            "suggested_name": latest_cp[:60],
            "match_pattern": match_pattern,
            "mandate_id": common_mref or None,
            "expected_amount": med_amt,
            "bonus_warning": bonus_warning,
            "detected_frequency": detected_freq,
            "frequency_auto": detected_freq is not None,
            "frequency_message": freq_msg,
            "suggested_category_id": sugg_cat_id,
            "last_date": max(tx_dates).isoformat(),
            "occurrences": len(rows),
            "tx_ids": [r["id"] for r in rows],
            "transactions": list(reversed(tx_summaries)),
        }

    def create_from_transactions(
        self,
        tx_ids: list[int],
        name: str | None = None,
        frequency: str | None = None,
        category_id: int | None = None,
        create_rule: bool = True,
        apply_category: bool = True,
        notes: str = "",
    ) -> dict[str, Any]:
        """Create a confirmed recurring expense or income from selected transactions."""
        analysis = self.analyze_transactions_for_recurring(tx_ids)
        if not analysis.get("valid"):
            raise ValueError(analysis.get("error") or "Sélection invalide pour créer un abonnement.")

        eff_freq = (frequency or analysis.get("detected_frequency") or "").strip().lower()
        if eff_freq not in FREQUENCY_FACTORS:
            raise ValueError(
                analysis.get("frequency_message")
                or "Impossible de déterminer la fréquence automatiquement : précise-la manuellement."
            )

        eff_name = (name or analysis.get("suggested_name") or "").strip()
        if not eff_name:
            raise ValueError("Le nom de l'abonnement est requis.")

        eff_cat_id = category_id if category_id is not None else analysis.get("suggested_category_id")
        return self.confirm_item(
            name=eff_name,
            match_pattern=analysis["match_pattern"],
            frequency=eff_freq,
            expected_amount=float(analysis["expected_amount"]),
            category_id=eff_cat_id,
            last_date=analysis.get("last_date"),
            occurrences=int(analysis.get("occurrences") or len(analysis["tx_ids"])),
            tx_ids=analysis["tx_ids"],
            apply_category=apply_category,
            create_rule=create_rule,
            notes=notes,
            direction=analysis["direction"],
        )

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
        direction: str = "expense",
    ) -> dict[str, Any]:
        pat = match_pattern.strip().lower()
        base_pat, _ = parse_match_pattern(pat)
        item_dir = direction if direction in ("expense", "income") else "expense"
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
                    (name, match_pattern, direction, frequency, expected_amount, monthly_equivalent,
                     category_id, status, last_date, next_expected_date, occurrences, is_active, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'confirmed', ?, ?, ?, 1, ?, ?)
                ON CONFLICT(match_pattern) DO UPDATE SET
                    name = excluded.name,
                    direction = excluded.direction,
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
                    item_dir,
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

            if create_rule and category_id and len(base_pat) >= 3 and not base_pat.startswith("mref:"):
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
