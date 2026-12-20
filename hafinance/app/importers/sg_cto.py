"""Flexible CSV importer for Société Générale Compte-Titres (CTO).

Supports both:
- Transaction history CSVs (Date, ISIN, Libellé, Sens/Opération, Quantité, Cours, Frais, Montant)
- Portfolio position snapshots CSVs (ISIN, Libellé, Quantité, PRU/Cours) -> imported as 'transfer_in'
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from typing import Any

from app.importers.ing_pdf import parse_german_number


def _decode_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def _normalize_header(h: str) -> str:
    s = h.strip().lower()
    replacements = {
        "é": "e", "è": "e", "ê": "e", "à": "a", "â": "a", "ô": "o", "û": "u", "î": "i", "ç": "c",
        "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
    }
    for k, v in replacements.items():
        s = s.replace(k, v)
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


def _parse_date(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return datetime.utcnow().date().isoformat()
    for fmt in ("%d/%m/%Y", "%d.%m.%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return datetime.utcnow().date().isoformat()


def _detect_trade_type(raw: str, qty: float) -> str:
    s = (raw or "").strip().lower()
    if any(k in s for k in ("dividende", "coupon", "distribution", "detachement")):
        return "dividend"
    if any(k in s for k in ("vente", "cession", "sell", "verkauf")):
        return "sell"
    if any(k in s for k in ("frais", "droit de garde", "commission", "fee")):
        return "fee"
    if any(k in s for k in ("achat", "souscription", "buy", "kauf")):
        return "buy"
    if qty < 0:
        return "sell"
    return "transfer_in"


def parse_sg_cto_csv(raw_bytes: bytes, filename: str = "") -> list[dict[str, Any]]:
    text = _decode_bytes(raw_bytes)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return []

    # Find header line (first line containing ISIN or Libellé/Valeur)
    header_idx = 0
    for i, line in enumerate(lines[:15]):
        low = _normalize_header(line)
        if "isin" in low or ("libelle" in low and ("quantite" in low or "montant" in low)):
            header_idx = i
            break

    sample = "\n".join(lines[header_idx : header_idx + 10])
    delimiter = ";" if sample.count(";") >= sample.count(",") else ","
    reader = csv.DictReader(io.StringIO("\n".join(lines[header_idx:])), delimiter=delimiter)

    results: list[dict[str, Any]] = []
    today = datetime.utcnow().date().isoformat()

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

        isin = pick("isin", "code_isin", "code_valeur").upper()
        # Extract valid ISIN if embedded
        m_isin = re.search(r"\b([A-Z]{2}[A-Z0-9]{9}[0-9])\b", isin)
        if m_isin:
            isin = m_isin.group(1)
        if not isin:
            # Skip summary/footer rows without ISIN
            continue

        name = pick("libelle", "valeur", "nom", "titre", "designation", "security") or f"Titre {isin}"
        raw_date = pick("date_operation", "date_execution", "date_valeur", "date")
        trade_date = _parse_date(raw_date) if raw_date else today
        raw_op = pick("sens", "operation", "type", "nature", "mouvement")
        qty = parse_german_number(pick("quantite", "qte", "nombre", "parts", "quantity"))
        unit_price = parse_german_number(pick("pru", "prix_de_revient", "cours", "prix_unitaire", "prix", "price"))
        fees = abs(parse_german_number(pick("frais", "commission", "courtage", "fees")))
        taxes = abs(parse_german_number(pick("taxe", "impot", "ttf", "prelevement")))
        total = abs(parse_german_number(pick("montant_net", "montant", "valorisation", "total")))
        currency = (pick("devise", "currency") or "EUR").upper()[:3]

        trade_type = _detect_trade_type(raw_op, qty) if raw_op else "transfer_in"
        qty = abs(qty)
        if total == 0.0 and qty > 0 and unit_price > 0:
            total = round(qty * unit_price + fees, 2)
        if unit_price == 0.0 and qty > 0 and total > 0 and trade_type != "dividend":
            unit_price = round(total / qty, 6)

        results.append(
            {
                "trade_date": trade_date,
                "trade_type": trade_type,
                "isin": isin,
                "security_name": name,
                "quantity": round(qty, 6),
                "unit_price": round(unit_price, 6),
                "fees": round(fees, 2),
                "taxes": round(taxes, 2),
                "total_amount": round(total, 2),
                "currency": currency,
                "source_file": filename,
                "notes": f"Import CSV SG ({raw_op or 'position'})",
            }
        )
    return results
