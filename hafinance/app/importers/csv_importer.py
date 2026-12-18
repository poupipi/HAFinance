"""Generic bank transaction CSV importer (Finanzguru, DKB, French/German banks)."""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from typing import Any

from app.importers.ing_pdf import parse_german_number
from app.importers.sg_cto import _decode_bytes, _normalize_header


def _parse_any_date(raw: str) -> str | None:
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return None


def parse_bank_csv(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Auto-detect DKB, Finanzguru, or standard bank CSV exports."""
    text = _decode_bytes(raw_bytes)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return []

    # Locate the actual CSV header row (DKB CSVs have metadata lines at top!)
    header_idx = 0
    header_keywords = ("buchungsdatum", "buchungstag", "betrag", "verwendungszweck", "date", "amount", "montant", "datum")
    for i, line in enumerate(lines[:20]):
        norm = _normalize_header(line)
        hits = sum(1 for kw in header_keywords if kw in norm)
        if hits >= 2:
            header_idx = i
            break

    sample = "\n".join(lines[header_idx : header_idx + 10])
    delimiter = ";" if sample.count(";") >= sample.count(",") else ","
    reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])), delimiter=delimiter)

    txs: list[dict[str, Any]] = []
    for row in reader:
        norm_row = {_normalize_header(k): (v or "").strip() for k, v in row.items() if k}
        if not any(norm_row.values()):
            continue

        def pick(*candidates: str) -> str:
            for c in candidates:
                for k, v in norm_row.items():
                    if c in k and v:
                        return v
            return ""

        booking_date = _parse_any_date(
            pick("buchungsdatum", "buchungstag", "datum", "booking_date", "date_operation", "date")
        )
        if not booking_date:
            continue
        value_date = _parse_any_date(pick("wertstellung", "valuta", "value_date", "date_valeur")) or booking_date

        # Amount can be single column or Debit/Credit columns
        raw_amount = pick("betrag", "amount", "montant")
        if raw_amount:
            amount = parse_german_number(raw_amount)
        else:
            debit = parse_german_number(pick("debit", "soll", "ausgabe"))
            credit = parse_german_number(pick("credit", "haben", "einnahme"))
            amount = credit - abs(debit)

        counterparty = pick(
            "zahlungsempfanger",
            "zahlungspflichtiger",
            "begunstigter",
            "auftraggeber",
            "empfanger",
            "gegenkonto",
            "counterparty",
            "name",
            "tiers",
            "payee",
        )
        # DKB new CSV has both Zahlungspflichtige*r and Zahlungsempfänger*in
        if not counterparty:
            cp_out = pick("zahlungsempfanger")
            cp_in = pick("zahlungspflichtige")
            counterparty = cp_out if amount < 0 else cp_in

        description = pick(
            "verwendungszweck",
            "buchungstext",
            "description",
            "libelle",
            "motif",
            "note",
            "umsatztyp",
        )
        currency = (pick("wahrung", "currency", "devise") or "EUR").upper()[:3]
        category_hint = pick("kategorie", "category", "categorie")

        txs.append(
            {
                "booking_date": booking_date,
                "value_date": value_date,
                "amount": round(amount, 2),
                "currency": currency,
                "counterparty": re.sub(r"\s+", " ", counterparty).strip(),
                "description": re.sub(r"\s+", " ", description).strip(),
                "category_hint": category_hint,
            }
        )
    return txs
