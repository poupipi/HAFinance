"""Automatic, system-managed transaction type classifier (orthogonal to user categories).

Every transaction receives an immutable-by-user `tx_type` computed strictly from
registered account IBANs / Depotnummers, bank metadata (`posting_text`), and flow direction:

  - virement_interne     : Checking/Savings <-> Checking/Savings (different registered accounts)
                           or mirror-pair fallback (-X / +X within ±3d without external IBAN)
  - achat_actions        : Outgoing debit for securities purchase (posting_text 'Wertpapierkauf',
                           Sparplan/ISIN, or destination IBAN / Depotnummer of registered investment account)
  - vente_actions        : Incoming credit from securities sale (posting_text 'Wertpapiergutschrift',
                           'Wertpapierverkauf', or sender IBAN of registered investment account)
                           — excludes dividends & interest which remain 'entree'
  - remboursement_credit : Outgoing debit to a registered loan account IBAN (Baufinanzierung)
                           or mortgage Zinsen+Tilgung / Sondertilgung signature
  - achat                : Any other outgoing debit to an external party (everyday spending)
  - entree               : Any other incoming credit from an external party (salary, spouse contribution,
                           dividends, interest, refunds...)

`tx_type` NEVER overwrites or modifies `category_id` (categories remain 100% user-customizable).
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import date
from typing import Any

from app.database import Database, db as default_db

TX_TYPE_VALUES = (
    "virement_interne",
    "achat_actions",
    "vente_actions",
    "remboursement_credit",
    "achat",
    "entree",
)

_DIVIDEND_OR_INTEREST_RE = re.compile(
    r"dividende|ertragsgutschrift|ertragsabrechnung|zinsabrechnung|zinsgutschrift|"
    r"habenzinsen|aussch[uü]ttung|kupon|coupon",
    re.IGNORECASE,
)


def norm_iban(raw: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (raw or "").strip().upper())


def parse_raw_meta(
    raw_json: str | dict[str, Any] | None,
    amount: float,
    counterparty_iban: str | None = None,
) -> tuple[str, str, str]:
    """Return (sender_iban, recipient_iban, posting_text) from Enable Banking / FinTS / Finanzguru raw_json."""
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
    debtor_iban = norm_iban(da.get("iban") if isinstance(da, dict) else "")
    creditor_iban = norm_iban(ca.get("iban") if isinstance(ca, dict) else "")
    cp_iban = norm_iban(counterparty_iban or data.get("counterparty_iban"))
    posting_text = str(data.get("posting_text") or "").strip()

    if amount < 0:
        return debtor_iban, (creditor_iban or cp_iban), posting_text
    if amount > 0:
        return (debtor_iban or cp_iban), creditor_iban, posting_text
    return debtor_iban, creditor_iban, posting_text


class TransactionTypeService:
    """Computes and persists automatic `tx_type` for transactions without touching categories."""

    def __init__(self, database: Database | None = None):
        self.db = database or default_db
        self._ctx: dict[str, Any] | None = None

    def invalidate_cache(self) -> None:
        self._ctx = None

    def _get_context(self) -> dict[str, Any]:
        if self._ctx is not None:
            return self._ctx

        with self.db.session() as conn:
            acc_rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, name, account_type, iban FROM accounts WHERE is_active = 1"
                ).fetchall()
            ]
            loan_rows = [
                dict(r)
                for r in conn.execute("SELECT account_id, loan_iban, match_keyword FROM loans").fetchall()
            ]

        acc_by_id: dict[int, dict[str, Any]] = {}
        cash_iban_to_id: dict[str, int] = {}
        inv_ibans: set[str] = set()
        inv_depot_nums: set[str] = set()
        loan_ibans: set[str] = set()
        loan_contracts: set[str] = set()

        for a in acc_rows:
            aid = int(a["id"])
            atype = a.get("account_type") or ""
            niban = norm_iban(a.get("iban"))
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
            liban = norm_iban(lr.get("loan_iban"))
            if len(liban) >= 12:
                loan_ibans.add(liban)
            kw = re.sub(r"\D", "", str(lr.get("match_keyword") or ""))
            if len(kw) >= 8:
                loan_contracts.add(kw)

        self._ctx = {
            "acc_by_id": acc_by_id,
            "cash_iban_to_id": cash_iban_to_id,
            "inv_ibans": inv_ibans,
            "inv_depot_nums": inv_depot_nums,
            "loan_ibans": loan_ibans,
            "loan_contracts": loan_contracts,
        }
        return self._ctx

    def classify_single(
        self,
        *,
        account_id: int | None,
        amount: float,
        counterparty: str = "",
        description: str = "",
        raw_json: str | dict[str, Any] | None = None,
        counterparty_iban: str | None = None,
    ) -> str:
        """Compute canonical `tx_type` for a single transaction."""
        ctx = self._get_context()
        own_acc = ctx["acc_by_id"].get(int(account_id)) if account_id is not None else None
        own_iban = own_acc["iban"] if own_acc else ""

        sender_iban, recipient_iban, posting_text = parse_raw_meta(
            raw_json, amount, counterparty_iban=counterparty_iban
        )
        if amount < 0:
            sender_iban = sender_iban or own_iban
        elif amount > 0:
            recipient_iban = recipient_iban or own_iban

        cp = (counterparty or "").strip()
        desc = (description or "").strip()
        combined_low = f"{cp} {desc} {posting_text}".lower()
        posting_low = posting_text.lower()
        haystack_upper = f"{cp} {desc}".upper()
        haystack_compact = re.sub(r"[^A-Z0-9]", "", haystack_upper)

        # 1. Internal transfer between two distinct registered cash (checking/savings) accounts
        cash_iban_to_id: dict[str, int] = ctx["cash_iban_to_id"]
        if (
            sender_iban
            and recipient_iban
            and sender_iban in cash_iban_to_id
            and recipient_iban in cash_iban_to_id
            and cash_iban_to_id[sender_iban] != cash_iban_to_id[recipient_iban]
        ):
            return "virement_interne"

        # 2. Outgoing debits (amount < 0)
        if amount < 0:
            # 2a. Credit / mortgage repayment (checking/savings -> registered loan account IBAN or mortgage signature)
            loan_ibans: set[str] = ctx["loan_ibans"]
            if recipient_iban and recipient_iban in loan_ibans:
                return "remboursement_credit"
            for liban in loan_ibans:
                if liban in haystack_compact:
                    return "remboursement_credit"
            for lnum in ctx["loan_contracts"]:
                if re.search(rf"(?<!\d){re.escape(lnum)}(?!\d)", haystack_upper):
                    return "remboursement_credit"
            if ("ing-diba" in combined_low and any(k in combined_low for k in ("zinsen", "tilgung", "darlehen", "baufinanzierung", "sondertilgung"))) or (
                "zinsen" in combined_low and "tilgung" in combined_low
            ):
                return "remboursement_credit"

            # 2b. Securities / ETF purchase ('Wertpapierkauf', Sparplan/ISIN, or destination brokerage IBAN / Depotnummer)
            if "wertpapierkauf" in posting_low or "wertpapierkauf" in combined_low:
                return "achat_actions"
            inv_ibans: set[str] = ctx["inv_ibans"]
            inv_depot_nums: set[str] = ctx["inv_depot_nums"]
            if recipient_iban and (recipient_iban in inv_ibans or recipient_iban in inv_depot_nums):
                return "achat_actions"
            for iiban in inv_ibans:
                if iiban in haystack_compact:
                    return "achat_actions"
            for dnum in inv_depot_nums:
                if re.search(rf"(?<!\d){re.escape(dnum)}(?!\d)", haystack_upper):
                    return "achat_actions"
            if ("sparplan" in combined_low and "isin" in combined_low) or "direkt-depot" in combined_low:
                return "achat_actions"

            # 2c. Credit card internal settlement (DKB Kreditkartenabrechnung)
            if "kreditkartenabrechnung" in desc.lower():
                return "virement_interne"

            return "achat"

        # 3. Incoming credits (amount > 0)
        if amount > 0:
            # 3a. Dividends & interest ALWAYS stay 'entree' (never 'vente_actions')
            if _DIVIDEND_OR_INTEREST_RE.search(combined_low):
                return "entree"

            # 3b. Securities sale credit ('Wertpapiergutschrift' / 'Wertpapierverkauf' / brokerage IBAN sender)
            if any(k in posting_low for k in ("wertpapiergutschrift", "wertpapierverkauf")) or any(
                k in combined_low for k in ("wertpapiergutschrift", "wertpapierverkauf")
            ):
                return "vente_actions"
            if sender_iban and (sender_iban in ctx["inv_ibans"] or sender_iban in ctx["inv_depot_nums"]):
                return "vente_actions"

            return "entree"

        return "achat"

    def recompute_all(self, only_missing: bool = False) -> dict[str, Any]:
        """Recompute `tx_type` for all transactions (Pass 1: IBAN/metadata, Pass 2: mirror-pair fallback).

        Strictly read-only with respect to `category_id` — user categories are NEVER modified.
        """
        self.invalidate_cache()
        ctx = self._get_context()
        cash_ids = {aid for aid, a in ctx["acc_by_id"].items() if a["account_type"] in ("checking", "savings")}
        cash_ibans = set(ctx["cash_iban_to_id"].keys())

        updated = 0
        counts: Counter[str] = Counter()

        with self.db.session() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, account_id, booking_date, amount, counterparty, description, tx_type, raw_json
                    FROM transactions
                    ORDER BY booking_date ASC, id ASC
                    """
                ).fetchall()
            ]

            # Pass 1: Direct classification from IBANs, Depotnummers, posting_text & direction
            for r in rows:
                cur_type = (r.get("tx_type") or "").strip()
                if only_missing and cur_type in TX_TYPE_VALUES:
                    continue
                new_type = self.classify_single(
                    account_id=r["account_id"],
                    amount=float(r["amount"] or 0.0),
                    counterparty=r.get("counterparty") or "",
                    description=r.get("description") or "",
                    raw_json=r.get("raw_json"),
                )
                if new_type != cur_type:
                    conn.execute("UPDATE transactions SET tx_type = ? WHERE id = ?", (new_type, r["id"]))
                    r["tx_type"] = new_type
                    updated += 1

            # Pass 2: Mirror-pair fallback for legacy rows without counterparty IBAN (-X / +X within ±3d
            #         between 2 distinct checking/savings accounts, skipping rows with known external IBAN)
            if len(cash_ids) >= 2:
                debits_by_amt: dict[int, list[dict[str, Any]]] = defaultdict(list)
                credits_by_amt: dict[int, list[dict[str, Any]]] = defaultdict(list)

                for r in rows:
                    if int(r["account_id"]) not in cash_ids:
                        continue
                    if r.get("tx_type") in ("achat_actions", "vente_actions", "remboursement_credit"):
                        continue
                    amt = float(r["amount"] or 0.0)
                    cents = int(round(abs(amt) * 100))
                    if cents <= 0:
                        continue
                    s_iban, r_iban, _ = parse_raw_meta(r.get("raw_json"), amt)
                    cp_iban = r_iban if amt < 0 else s_iban
                    # Never pair if counterparty IBAN is known and belongs to an external party!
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
                        for leg in (deb, best_cred):
                            if leg.get("tx_type") != "virement_interne":
                                conn.execute(
                                    "UPDATE transactions SET tx_type = 'virement_interne' WHERE id = ?",
                                    (leg["id"],),
                                )
                                leg["tx_type"] = "virement_interne"
                                updated += 1

            for r in conn.execute("SELECT tx_type, COUNT(*) AS cnt FROM transactions GROUP BY tx_type").fetchall():
                counts[r["tx_type"] or ""] = int(r["cnt"])

        return {
            "updated": updated,
            "counts": {t: counts.get(t, 0) for t in TX_TYPE_VALUES},
        }
