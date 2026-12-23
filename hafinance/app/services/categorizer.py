"""Rule-based, sign-aware & history-learning transaction categorizer."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date
from functools import lru_cache
from typing import Any, Callable

from app.database import Database, db as default_db


def _norm_iban(raw: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (raw or "").strip().upper())


def _extract_ibans_from_raw(
    raw_json: str | dict[str, Any] | None,
    amount: float,
    counterparty_iban: str | None = None,
) -> tuple[str, str]:
    """Return (sender_iban, recipient_iban) extracted from Enable Banking / Finanzguru raw_json."""
    data: dict[str, Any] = {}
    if isinstance(raw_json, dict):
        data = raw_json
    elif isinstance(raw_json, str) and raw_json.strip().startswith("{"):
        try:
            parsed = json.loads(raw_json)
            if isinstance(parsed, dict):
                data = parsed
        except Exception:
            data = {}

    da = data.get("debtor_account")
    ca = data.get("creditor_account")
    debtor_iban = _norm_iban(da.get("iban") if isinstance(da, dict) else "")
    creditor_iban = _norm_iban(ca.get("iban") if isinstance(ca, dict) else "")
    cp_iban = _norm_iban(counterparty_iban or data.get("counterparty_iban"))

    if amount < 0:
        return debtor_iban, (creditor_iban or cp_iban)
    if amount > 0:
        return (debtor_iban or cp_iban), creditor_iban
    return debtor_iban, creditor_iban

@lru_cache(maxsize=512)
def parse_iban_list(raw: str | None) -> frozenset[str]:
    """Parse a rule IBAN condition ('DE12..., DE34...' separated by , ; or newlines) into normalized IBANs."""
    return frozenset(n for n in (_norm_iban(p) for p in re.split(r"[,;\n]+", raw or "")) if n)


def resolve_tx_ibans(
    raw_json: str | dict[str, Any] | None,
    amount: float,
    counterparty_iban: str | None = None,
    own_iban: str | None = None,
) -> tuple[str, str]:
    """Return (debtor_iban, creditor_iban) of a transaction.

    Debit (amount < 0): debtor = own account, creditor = counterparty.
    Credit (amount > 0): debtor = counterparty, creditor = own account.
    Falls back to the booked account IBAN when the bank payload omits the own side.
    """
    debtor, creditor = _extract_ibans_from_raw(raw_json, amount, counterparty_iban=counterparty_iban)
    own = _norm_iban(own_iban)
    if amount < 0:
        debtor = debtor or own
    elif amount > 0:
        creditor = creditor or own
    return debtor, creditor


def rule_has_conditions(rule: dict[str, Any]) -> bool:
    """A rule needs at least a keyword, an amount bound, a tx_type or an IBAN condition to be active."""
    return bool(
        (rule.get("pattern") or "").strip()
        or (rule.get("tx_type") or "").strip()
        or rule.get("amount_min") is not None
        or rule.get("amount_max") is not None
        or parse_iban_list(rule.get("creditor_iban"))
        or parse_iban_list(rule.get("debtor_iban"))
    )


def rule_matches(
    rule: dict[str, Any],
    counterparty: str,
    description: str,
    amount: float,
    iban_resolver: Callable[[], tuple[str, str]],
    tx_type: str = "",
) -> bool:
    """Evaluate ALL conditions of a rule (AND): keyword/regex, tx_type, direction, amount range, IBANs."""
    if not rule_has_conditions(rule):
        return False

    rule_tx_type = (rule.get("tx_type") or "").strip()
    if rule_tx_type and (tx_type or "").strip() != rule_tx_type:
        return False

    pattern = (rule.get("pattern") or "").strip()
    if pattern:
        cp = (counterparty or "").strip()
        desc = (description or "").strip()
        field = rule.get("match_field") or "any"
        haystack = cp if field == "counterparty" else (desc if field == "description" else f"{cp} {desc}".strip())
        if not haystack:
            return False
        if rule.get("is_regex"):
            try:
                if not re.search(pattern, haystack, flags=re.IGNORECASE):
                    return False
            except re.error:
                return False
        elif pattern.lower() not in haystack.lower():
            return False

    amt = float(amount or 0.0)
    direction = rule.get("direction") or "any"
    if direction == "debit" and not amt < 0:
        return False
    if direction == "credit" and not amt > 0:
        return False

    abs_amt = abs(amt)
    amin = rule.get("amount_min")
    amax = rule.get("amount_max")
    if amin is not None and abs_amt < float(amin) - 1e-9:
        return False
    if amax is not None and abs_amt > float(amax) + 1e-9:
        return False

    cred_set = parse_iban_list(rule.get("creditor_iban"))
    deb_set = parse_iban_list(rule.get("debtor_iban"))
    if cred_set or deb_set:
        debtor_iban, creditor_iban = iban_resolver()
        if cred_set and creditor_iban not in cred_set:
            return False
        if deb_set and debtor_iban not in deb_set:
            return False
    return True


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
                "SELECT * FROM categorization_rules WHERE enabled = 1 ORDER BY priority ASC, id ASC"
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
                    "SELECT * FROM categorization_rules WHERE enabled = 1 ORDER BY priority ASC, id ASC"
                ).fetchall()
            ]
            cats = [
                dict(r)
                for r in conn.execute("SELECT id, name, kind FROM categories").fetchall()
            ]
            acc_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, name, account_type, iban FROM accounts WHERE is_active = 1"
                ).fetchall()
            ]
            loan_rows = [
                dict(r)
                for r in conn.execute("SELECT account_id, loan_iban FROM loans").fetchall()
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

        acc_by_id: dict[int, dict[str, Any]] = {}
        cash_iban_to_id: dict[str, int] = {}
        inv_ibans: set[str] = set()
        inv_depot_nums: set[str] = set()
        loan_ibans: set[str] = set()
        for a in acc_rows:
            aid = int(a["id"])
            atype = a.get("account_type") or ""
            niban = _norm_iban(a.get("iban"))
            acc_by_id[aid] = {"id": aid, "account_type": atype, "iban": niban, "name": a.get("name") or ""}
            if atype in ("checking", "savings") and len(niban) >= 12:
                cash_iban_to_id[niban] = aid
            elif atype == "investment" and niban:
                if len(niban) >= 12 and niban[:2].isalpha():
                    inv_ibans.add(niban)
                elif niban.isdigit() and len(niban) >= 7:
                    inv_depot_nums.add(niban)
            elif atype == "loan" and len(niban) >= 12:
                loan_ibans.add(niban)
        for lr in loan_rows:
            liban = _norm_iban(lr.get("loan_iban"))
            if len(liban) >= 12:
                loan_ibans.add(liban)

        transfer_cat_id = (
            cats_by_lower.get("virements internes")
            or next((int(c["id"]) for c in cats if c.get("kind") == "transfer"), None)
        )
        investment_cat_id = (
            cats_by_lower.get("épargne & investissement")
            or cats_by_lower.get("epargne & investissement")
            or next((int(c["id"]) for c in cats if c.get("kind") == "investment"), None)
        )
        loan_cat_id = self._resolve_cat(
            cats_by_lower,
            ("Logement & Crédit", "Crédit immobilier", "Credit immobilier", "Logement"),
        )

        self._ctx = {
            "rules": rules,
            "cats_by_id": cats_by_id,
            "cats_by_lower": cats_by_lower,
            "default_cat_id": default_cat_id,
            "transfer_cat_id": transfer_cat_id,
            "investment_cat_id": investment_cat_id,
            "loan_cat_id": loan_cat_id,
            "acc_by_id": acc_by_id,
            "cash_iban_to_id": cash_iban_to_id,
            "inv_ibans": inv_ibans,
            "inv_depot_nums": inv_depot_nums,
            "loan_ibans": loan_ibans,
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

    def _match_account_transfer(
        self,
        account_id: int | None,
        counterparty: str,
        description: str,
        amount: float,
        raw_json: str | dict[str, Any] | None,
        counterparty_iban: str | None,
        ctx: dict[str, Any],
    ) -> tuple[int | None, str | None]:
        """Detect own-account transfers using registered IBANs / brokerage account numbers.

        Returns (category_id, kind_tag) where kind_tag is 'internal_transfer', 'investment_transfer', or None:
          1. Sender IBAN is a registered checking/savings account AND recipient IBAN is a different
             registered checking/savings account -> 'Virements internes'.
          2. Outgoing debit (amount < 0) from a registered checking/savings account to a registered
             investment account (by IBAN or Depotnummer) -> 'Épargne & Investissement'.
        """
        if account_id is None or amount == 0:
            return None, None
        own_acc = ctx["acc_by_id"].get(int(account_id))
        if not own_acc or own_acc["account_type"] not in ("checking", "savings"):
            return None, None

        own_iban = own_acc["iban"]
        sender_iban, recipient_iban = _extract_ibans_from_raw(raw_json, amount, counterparty_iban=counterparty_iban)
        if amount < 0:
            sender_iban = sender_iban or own_iban
        elif amount > 0:
            recipient_iban = recipient_iban or own_iban

        cash_iban_to_id = ctx["cash_iban_to_id"]
        if (
            sender_iban
            and recipient_iban
            and sender_iban in cash_iban_to_id
            and recipient_iban in cash_iban_to_id
            and cash_iban_to_id[sender_iban] != cash_iban_to_id[recipient_iban]
        ):
            sender_acc = ctx["acc_by_id"].get(cash_iban_to_id[sender_iban])
            recipient_acc = ctx["acc_by_id"].get(cash_iban_to_id[recipient_iban])
            # Outgoing debit from checking -> savings (e.g. DKB -> ING Extra-Konto) => Épargne & Investissement!
            if (
                amount < 0
                and sender_acc
                and recipient_acc
                and sender_acc["account_type"] == "checking"
                and recipient_acc["account_type"] == "savings"
                and ctx["investment_cat_id"] is not None
            ):
                return ctx["investment_cat_id"], "investment_transfer"
            if ctx["transfer_cat_id"] is not None:
                return ctx["transfer_cat_id"], "internal_transfer"

        # Checking/savings -> Investment account transfer (outgoing debit only)
        if amount < 0 and ctx["investment_cat_id"] is not None:
            inv_ibans: set[str] = ctx["inv_ibans"]
            inv_depot_nums: set[str] = ctx["inv_depot_nums"]
            if recipient_iban and (recipient_iban in inv_ibans or recipient_iban in inv_depot_nums):
                return ctx["investment_cat_id"], "investment_transfer"
            if inv_ibans or inv_depot_nums:
                haystack_upper = f"{counterparty or ''} {description or ''}".upper()
                haystack_compact = re.sub(r"[^A-Z0-9]", "", haystack_upper)
                for iban in inv_ibans:
                    if iban in haystack_compact:
                        return ctx["investment_cat_id"], "investment_transfer"
                for dnum in inv_depot_nums:
                    if re.search(rf"(?<!\d){re.escape(dnum)}(?!\d)", haystack_upper):
                        return ctx["investment_cat_id"], "investment_transfer"

        # Checking/savings -> Loan account transfer (outgoing debit to Baufinanzierung / mortgage IBAN)
        if amount < 0 and ctx["loan_cat_id"] is not None:
            loan_ibans: set[str] = ctx["loan_ibans"]
            if recipient_iban and recipient_iban in loan_ibans:
                return ctx["loan_cat_id"], "loan_transfer"
            if loan_ibans:
                haystack_compact = re.sub(r"[^A-Z0-9]", "", f"{counterparty or ''} {description or ''}".upper())
                for liban in loan_ibans:
                    if liban in haystack_compact:
                        return ctx["loan_cat_id"], "loan_transfer"

        return None, None

    def match_account_transfer_only(
        self,
        account_id: int | None,
        counterparty: str,
        description: str,
        amount: float,
        raw_json: str | dict[str, Any] | None = None,
        counterparty_iban: str | None = None,
    ) -> int | None:
        ctx = self._get_context()
        cid, _ = self._match_account_transfer(
            account_id, counterparty, description, amount, raw_json, counterparty_iban, ctx
        )
        return cid

    def match_category_id(
        self,
        counterparty: str,
        description: str,
        amount: float = 0.0,
        rules: list[dict[str, Any]] | None = None,
        account_id: int | None = None,
        raw_json: str | dict[str, Any] | None = None,
        counterparty_iban: str | None = None,
        tx_type: str = "",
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

        # Note: Automatic system `tx_type` (virement_interne / achat_actions / vente_actions /
        # remboursement_credit / achat / entree) is strictly managed by TransactionTypeService
        # and intentionally decoupled from user-customizable categories!

        # 1. Sign- & description-aware structural bank signatures
        struct_cid = self._match_structural(cp_fold, desc_fold, amount, cats_by_lower)
        if struct_cid is not None:
            return struct_cid

        refund_cid = self._resolve_cat(cats_by_lower, ("Remboursements & Retours", "Remboursements & Santé"))

        # 2. Explicit categorization rules: keyword/regex + optional direction, amount range,
        #    creditor IBAN & debtor IBAN conditions (all combined with AND).
        iban_cache: dict[str, tuple[str, str]] = {}

        def _iban_resolver() -> tuple[str, str]:
            if "v" not in iban_cache:
                own_iban = ""
                if account_id is not None:
                    own_iban = (ctx["acc_by_id"].get(int(account_id)) or {}).get("iban", "")
                iban_cache["v"] = resolve_tx_ibans(raw_json, amount, counterparty_iban, own_iban)
            return iban_cache["v"]

        for rule in active_rules:
            if rule_matches(rule, cp, desc, amount, _iban_resolver, tx_type=tx_type):
                rule_cid = int(rule["category_id"])
                # Refund safeguard only when the rule does not explicitly target credits
                if amount > 0 and refund_cid is not None and (rule.get("direction") or "any") == "any":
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
            rule_row = conn.execute(
                "SELECT * FROM categorization_rules WHERE id = ? AND enabled = 1",
                (int(rule_id),),
            ).fetchone()
            if not rule_row:
                return 0
            rule = dict(rule_row)
            if not rule_has_conditions(rule):
                return 0
            if rule.get("is_regex") and (rule.get("pattern") or "").strip():
                try:
                    re.compile(rule["pattern"])
                except re.error:
                    return 0

            rule_cid = int(rule["category_id"])
            if default_cat_id is not None and rule_cid == default_cat_id:
                return 0
            explicit_direction = (rule.get("direction") or "any") != "any"

            base_sql = "SELECT id, account_id, counterparty, description, amount, category_id, tx_type, raw_json FROM transactions"
            if only_uncategorized and default_cat_id is not None:
                rows = conn.execute(
                    f"{base_sql} WHERE category_id IS NULL OR category_id = ?",
                    (default_cat_id,),
                ).fetchall()
            else:
                rows = conn.execute(base_sql).fetchall()

            for row in rows:
                amt = float(row["amount"] or 0.0)
                own_iban = (ctx["acc_by_id"].get(int(row["account_id"])) or {}).get("iban", "")

                def _resolver(r=row, a=amt, o=own_iban) -> tuple[str, str]:
                    return resolve_tx_ibans(r["raw_json"], a, None, o)

                if not rule_matches(
                    rule, row["counterparty"] or "", row["description"] or "", amt, _resolver, tx_type=row["tx_type"] or ""
                ):
                    continue

                target_cid = rule_cid
                if amt > 0 and refund_cid is not None and not explicit_direction:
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

    def preview_rule(self, rule: dict[str, Any], limit: int = 100) -> dict[str, Any]:
        """Dry-run a rule against all transactions and return matching operations without writing to DB."""
        ctx = self._get_context()
        cats_by_id = ctx["cats_by_id"]
        default_cat_id = ctx["default_cat_id"]
        rule_cid = int(rule["category_id"]) if rule.get("category_id") else None
        target_cat_name = (cats_by_id.get(rule_cid) or {}).get("name", "") if rule_cid else ""

        if not rule_has_conditions(rule):
            return {
                "total_matched": 0,
                "uncategorized_matched": 0,
                "would_change": 0,
                "already_target": 0,
                "target_category_name": target_cat_name,
                "items": [],
            }

        with self.db.session() as conn:
            rows = conn.execute(
                """
                SELECT t.id, t.account_id, t.booking_date, t.amount, t.counterparty, t.description,
                       t.category_id, t.tx_type, t.raw_json,
                       a.name AS account_name,
                       COALESCE(c.name, 'Non catégorisé') AS category_name,
                       COALESCE(c.color, '#64748b') AS category_color
                FROM transactions t
                JOIN accounts a ON t.account_id = a.id
                LEFT JOIN categories c ON t.category_id = c.id
                ORDER BY t.booking_date DESC, t.id DESC
                """
            ).fetchall()

        total_matched = 0
        uncat_matched = 0
        would_change = 0
        already_target = 0
        items: list[dict[str, Any]] = []

        for row in rows:
            amt = float(row["amount"] or 0.0)
            own_iban = (ctx["acc_by_id"].get(int(row["account_id"])) or {}).get("iban", "")

            def _resolver(r=row, a=amt, o=own_iban) -> tuple[str, str]:
                return resolve_tx_ibans(r["raw_json"], a, None, o)

            if not rule_matches(
                rule, row["counterparty"] or "", row["description"] or "", amt, _resolver, tx_type=row["tx_type"] or ""
            ):
                continue

            total_matched += 1
            cur_cid = row["category_id"]
            if cur_cid is None or (default_cat_id is not None and cur_cid == default_cat_id):
                uncat_matched += 1
            if rule_cid is not None:
                if cur_cid == rule_cid:
                    already_target += 1
                else:
                    would_change += 1

            if len(items) < limit:
                items.append(
                    {
                        "id": int(row["id"]),
                        "booking_date": row["booking_date"],
                        "account_name": row["account_name"],
                        "counterparty": row["counterparty"] or "",
                        "description": row["description"] or "",
                        "amount": amt,
                        "category_id": cur_cid,
                        "category_name": row["category_name"],
                        "category_color": row["category_color"],
                    }
                )

        return {
            "total_matched": total_matched,
            "uncategorized_matched": uncat_matched,
            "would_change": would_change,
            "already_target": already_target,
            "target_category_name": target_cat_name,
            "items": items,
        }

    def find_matching_rules_for_tx(self, tx: dict[str, Any]) -> list[dict[str, Any]]:
        """Return all enabled categorization rules matching a transaction, ordered by priority."""
        ctx = self._get_context()
        cats_by_id = ctx["cats_by_id"]
        amt = float(tx.get("amount") or 0.0)
        cp = (tx.get("counterparty") or "").strip()
        desc = (tx.get("description") or "").strip()
        acc_id = tx.get("account_id")
        own_iban = (
            tx.get("account_iban")
            or ((ctx["acc_by_id"].get(int(acc_id)) or {}).get("iban", "") if acc_id is not None else "")
        )
        cp_iban = (tx.get("counterparty_account") or {}).get("iban")
        raw_json = tx.get("raw_json") if tx.get("raw_json") is not None else tx.get("raw_data")

        iban_cache: dict[str, tuple[str, str]] = {}

        def _resolver() -> tuple[str, str]:
            if "v" not in iban_cache:
                iban_cache["v"] = resolve_tx_ibans(raw_json, amt, cp_iban, own_iban)
            return iban_cache["v"]

        tx_type_val = (tx.get("tx_type") or "").strip()
        matches: list[dict[str, Any]] = []
        for rule in ctx["rules"]:
            if rule_matches(rule, cp, desc, amt, _resolver, tx_type=tx_type_val):
                cid = int(rule["category_id"])
                cmeta = cats_by_id.get(cid) or {}
                matches.append(
                    {
                        "id": int(rule["id"]),
                        "name": rule["name"],
                        "pattern": rule.get("pattern") or "",
                        "match_field": rule.get("match_field") or "any",
                        "is_regex": bool(rule.get("is_regex")),
                        "direction": rule.get("direction") or "any",
                        "amount_min": rule.get("amount_min"),
                        "amount_max": rule.get("amount_max"),
                        "creditor_iban": rule.get("creditor_iban") or "",
                        "debtor_iban": rule.get("debtor_iban") or "",
                        "tx_type": rule.get("tx_type") or "",
                        "priority": int(rule.get("priority") or 50),
                        "category_id": cid,
                        "category_name": cmeta.get("name") or "",
                    }
                )
        return matches

    def classify_account_transfers(self, only_uncategorized: bool = False) -> dict[str, int]:
        """Classify transfers between registered checking/savings accounts ('Virements internes')
        and transfers from checking/savings to investment accounts ('Épargne & Investissement').

        Uses:
          1. Exact sender & recipient IBANs (or brokerage Depotnummer) on registered accounts.
          2. Mirror-pair fallback (-X / +X within ±3 days between 2 different checking/savings accounts)
             only when no external counterparty IBAN contradicts it.
        """
        self.invalidate_cache()
        ctx = self._get_context()
        default_cat_id = ctx["default_cat_id"]
        transfer_cid = ctx["transfer_cat_id"]
        inv_cid = ctx["investment_cat_id"]
        loan_cid = ctx["loan_cat_id"]
        cash_ids = {aid for aid, a in ctx["acc_by_id"].items() if a["account_type"] in ("checking", "savings")}
        cash_ibans = set(ctx["cash_iban_to_id"].keys())

        if not cash_ids or (transfer_cid is None and inv_cid is None and loan_cid is None):
            return {
                "updated": 0,
                "internal_transfers": 0,
                "internal_transfers_iban": 0,
                "internal_transfers_mirror": 0,
                "investment_transfers": 0,
                "loan_transfers": 0,
            }

        internal_iban = 0
        internal_mirror = 0
        inv_count = 0
        loan_count = 0
        ph = ",".join("?" for _ in cash_ids)

        with self.db.session() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    f"""
                    SELECT id, account_id, booking_date, amount, counterparty, description, category_id, raw_json
                    FROM transactions
                    WHERE account_id IN ({ph}) AND amount != 0
                    ORDER BY booking_date ASC, id ASC
                    """,
                    sorted(cash_ids),
                ).fetchall()
            ]

            updated_ids: set[int] = set()

            # Pass 1: Exact IBAN & brokerage ref matching
            for r in rows:
                if only_uncategorized and default_cat_id is not None and r["category_id"] not in (None, default_cat_id):
                    continue
                target_cid, kind = self._match_account_transfer(
                    r["account_id"],
                    r.get("counterparty") or "",
                    r.get("description") or "",
                    float(r["amount"] or 0.0),
                    r.get("raw_json"),
                    None,
                    ctx,
                )
                if target_cid is not None and target_cid != r["category_id"]:
                    conn.execute(
                        "UPDATE transactions SET category_id = ? WHERE id = ?",
                        (target_cid, r["id"]),
                    )
                    r["category_id"] = target_cid
                    updated_ids.add(int(r["id"]))
                    if kind == "internal_transfer":
                        internal_iban += 1
                    elif kind == "investment_transfer":
                        inv_count += 1
                    elif kind == "loan_transfer":
                        loan_count += 1

            # Pass 2: Mirror-pair fallback (-X / +X within ±3 days on two distinct cash accounts,
            #         strictly skipping rows whose known counterparty IBAN belongs to an external party!)
            if transfer_cid is not None and len(cash_ids) >= 2:
                debits_by_amt: dict[int, list[dict[str, Any]]] = defaultdict(list)
                credits_by_amt: dict[int, list[dict[str, Any]]] = defaultdict(list)

                for r in rows:
                    amt = float(r["amount"] or 0.0)
                    cents = int(round(abs(amt) * 100))
                    if cents <= 0:
                        continue
                    s_iban, r_iban = _extract_ibans_from_raw(r.get("raw_json"), amt)
                    cp_iban = r_iban if amt < 0 else s_iban
                    # Never mirror-pair if we know the counterparty IBAN is an external (non-own-cash) account!
                    if cp_iban and cp_iban not in cash_ibans:
                        continue
                    try:
                        bdate = date.fromisoformat(str(r["booking_date"])[:10])
                    except ValueError:
                        continue
                    entry = {**r, "_bdate": bdate}
                    if amt < 0:
                        debits_by_amt[cents].append(entry)
                    else:
                        credits_by_amt[cents].append(entry)

                used_credit_ids: set[int] = set()
                for cents, debits in debits_by_amt.items():
                    credits = credits_by_amt.get(cents)
                    if not credits:
                        continue
                    for deb in debits:
                        best_cred = None
                        best_gap = 4
                        for cred in credits:
                            if cred["id"] in used_credit_ids:
                                continue
                            if cred["account_id"] == deb["account_id"]:
                                continue
                            gap = abs((cred["_bdate"] - deb["_bdate"]).days)
                            if gap < best_gap:
                                best_gap = gap
                                best_cred = cred
                        if best_cred is None:
                            continue
                        used_credit_ids.add(best_cred["id"])
                        deb_acc = ctx["acc_by_id"].get(int(deb["account_id"]))
                        cred_acc = ctx["acc_by_id"].get(int(best_cred["account_id"]))
                        is_checking_to_savings = bool(
                            deb_acc
                            and cred_acc
                            and deb_acc["account_type"] == "checking"
                            and cred_acc["account_type"] == "savings"
                            and inv_cid is not None
                        )
                        for leg, target_cid_leg, is_inv_leg in (
                            (deb, inv_cid if is_checking_to_savings else transfer_cid, is_checking_to_savings),
                            (best_cred, transfer_cid, False),
                        ):
                            if only_uncategorized and default_cat_id is not None and leg["category_id"] not in (None, default_cat_id):
                                continue
                            if target_cid_leg is not None and leg["category_id"] != target_cid_leg:
                                conn.execute(
                                    "UPDATE transactions SET category_id = ? WHERE id = ?",
                                    (target_cid_leg, leg["id"]),
                                )
                                leg["category_id"] = target_cid_leg
                                updated_ids.add(int(leg["id"]))
                                if is_inv_leg:
                                    inv_count += 1
                                else:
                                    internal_mirror += 1

        return {
            "updated": len(updated_ids),
            "internal_transfers": internal_iban + internal_mirror,
            "internal_transfers_iban": internal_iban,
            "internal_transfers_mirror": internal_mirror,
            "investment_transfers": inv_count,
            "loan_transfers": loan_count,
        }

    def recategorize_all(self, only_uncategorized: bool = True) -> int:
        self.invalidate_cache()
        ctx = self._get_context()
        rules = ctx["rules"]
        default_cat_id = ctx["default_cat_id"]
        updated = 0
        with self.db.session() as conn:
            if only_uncategorized and default_cat_id is not None:
                rows = conn.execute(
                    "SELECT id, account_id, counterparty, description, amount, category_id, tx_type, raw_json FROM transactions "
                    "WHERE category_id IS NULL OR category_id = ?",
                    (default_cat_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, account_id, counterparty, description, amount, category_id, tx_type, raw_json FROM transactions"
                ).fetchall()

            for row in rows:
                new_cat = self.match_category_id(
                    row["counterparty"],
                    row["description"],
                    row["amount"],
                    rules=rules,
                    account_id=row["account_id"],
                    raw_json=row["raw_json"],
                    tx_type=row["tx_type"] or "",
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
