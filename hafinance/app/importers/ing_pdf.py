"""Parser for ING (ING-DiBa Germany) investment PDF documents.

Handles:
- Wertpapierabrechnung Kauf / Sparplan
- Wertpapierabrechnung Verkauf
- Ertragsabrechnung / Dividendengutschrift / Ausschüttung
"""

from __future__ import annotations

import io
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

import pdfplumber


@dataclass
class ParsedIngTrade:
    trade_date: str
    trade_type: str  # buy, sell, dividend
    isin: str
    security_name: str
    quantity: float
    unit_price: float
    fees: float
    taxes: float
    total_amount: float
    currency: str = "EUR"
    source_file: str = ""
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_german_number(raw: str | None) -> float:
    if not raw:
        return 0.0
    cleaned = raw.strip().replace("\u00a0", "").replace(" ", "")
    cleaned = re.sub(r"[^\d,.\-+]", "", cleaned)
    if not cleaned:
        return 0.0
    if "," in cleaned and "." in cleaned:
        # 1.234,56 -> 1234.56
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    return float(cleaned)


def parse_german_date(raw: str | None) -> str:
    if not raw:
        return datetime.utcnow().date().isoformat()
    raw = raw.strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    return raw


def parse_ing_text(text: str, source_file: str = "") -> ParsedIngTrade:
    """Parse extracted text of an ING-DiBa Wertpapierabrechnung or Ertragsabrechnung."""
    normalized = text.replace("\r\n", "\n")
    lower = normalized.lower()

    # 1. Detect document / trade type
    if any(k in lower for k in ("ertragsabrechnung", "dividendengutschrift", "ausschüttung", "zinsgutschrift")):
        trade_type = "dividend"
    elif re.search(r"wertpapierabrechnung\s+verkauf|\bverkauf\b", lower):
        trade_type = "sell"
    else:
        trade_type = "buy"

    # 2. ISIN (standard 12-char format)
    isin_match = re.search(r"ISIN\s*(?:\(WKN\))?\s*[:\-]?\s*([A-Z]{2}[A-Z0-9]{9}[0-9])", normalized)
    if not isin_match:
        isin_match = re.search(r"\b([A-Z]{2}[A-Z0-9]{9}[0-9])\b", normalized)
    if not isin_match:
        raise ValueError("Impossible de trouver l'ISIN dans ce PDF ING.")
    isin = isin_match.group(1).strip()

    # 3. Security name
    name_match = re.search(r"Wertpapierbezeichnung\s+(.+)", normalized)
    security_name = name_match.group(1).strip() if name_match else f"Titre {isin}"
    security_name = re.sub(r"\s{2,}", " ", security_name)

    # 4. Trade date (Ausführungstag / Zahltag / Valuta / Datum)
    date_patterns = [
        r"Ausführungstag(?:\s*/\s*-zeit)?\s+(\d{2}\.\d{2}\.\d{4})",
        r"Zahltag\s+(\d{2}\.\d{2}\.\d{4})",
        r"Valuta\s+(\d{2}\.\d{2}\.\d{4})",
        r"Datum\s*[:\-]?\s*(\d{2}\.\d{2}\.\d{4})",
    ]
    trade_date = ""
    for pat in date_patterns:
        m = re.search(pat, normalized)
        if m:
            trade_date = parse_german_date(m.group(1))
            break
    if not trade_date:
        any_date = re.search(r"\b(\d{2}\.\d{2}\.\d{4})\b", normalized)
        trade_date = parse_german_date(any_date.group(1) if any_date else None)

    # 5. Quantity (Nominale / Stück)
    qty = 0.0
    qty_patterns = [
        r"Nominale\s+(?:Stück\s+)?([\d.,]+)",
        r"Stück\s+([\d.,]+)",
        r"([\d.,]+)\s+Stück",
    ]
    for pat in qty_patterns:
        m = re.search(pat, normalized)
        if m:
            qty = parse_german_number(m.group(1))
            break

    # 6. Unit price (Kurs)
    unit_price = 0.0
    currency = "EUR"
    kurs_match = re.search(r"Kurs\s+([A-Z]{3})?\s*([\d.,]+)", normalized)
    if kurs_match:
        if kurs_match.group(1):
            currency = kurs_match.group(1)
        unit_price = parse_german_number(kurs_match.group(2))

    # 7. Fees (Provision / Handelsplatzgebühr / Eigene Spesen)
    fees = 0.0
    for fee_pat in (
        r"Provision\s+(?:[A-Z]{3}\s+)?([\d.,]+)",
        r"Handelsplatzgebühr\s+(?:[A-Z]{3}\s+)?([\d.,]+)",
        r"Eigene Spesen\s+(?:[A-Z]{3}\s+)?([\d.,]+)",
    ):
        for m in re.finditer(fee_pat, normalized):
            fees += parse_german_number(m.group(1))

    # 8. Taxes (Kapitalertragsteuer + Solidaritätszuschlag + Kirchensteuer)
    taxes = 0.0
    for tax_pat in (
        r"Kapitalertragsteuer[^0-9\n]*([\d.,]+)",
        r"Solidaritätszuschlag[^0-9\n]*([\d.,]+)",
        r"Kirchensteuer[^0-9\n]*([\d.,]+)",
        r"Quellensteuer[^0-9\n]*([\d.,]+)",
    ):
        for m in re.finditer(tax_pat, normalized):
            taxes += parse_german_number(m.group(1))

    # 9. Total amount (Endbetrag / Gesamtbetrag)
    total_amount = 0.0
    total_patterns = [
        r"Endbetrag\s+(?:zu Ihren (?:Lasten|Gunsten)\s+)?(?:[A-Z]{3}\s+)?([\d.,]+)",
        r"Gesamtbetrag\s+(?:zu Ihren (?:Lasten|Gunsten)\s+)?(?:[A-Z]{3}\s+)?([\d.,]+)",
        r"Kurswert\s+(?:[A-Z]{3}\s+)?([\d.,]+)",
        r"Brutto\s+(?:[A-Z]{3}\s+)?([\d.,]+)",
    ]
    for pat in total_patterns:
        m = re.search(pat, normalized)
        if m:
            total_amount = parse_german_number(m.group(1))
            break

    if total_amount == 0.0 and qty > 0 and unit_price > 0:
        total_amount = round(qty * unit_price + fees, 2)
    if unit_price == 0.0 and qty > 0 and total_amount > 0 and trade_type != "dividend":
        unit_price = round((total_amount - fees) / qty, 6)

    notes = "Sparplan ING" if "sparplan" in lower else "Import PDF ING"

    return ParsedIngTrade(
        trade_date=trade_date,
        trade_type=trade_type,
        isin=isin,
        security_name=security_name,
        quantity=round(qty, 6),
        unit_price=round(unit_price, 6),
        fees=round(fees, 2),
        taxes=round(taxes, 2),
        total_amount=round(total_amount, 2),
        currency=currency,
        source_file=source_file,
        notes=notes,
    )


def parse_ing_pdf_bytes(pdf_bytes: bytes, filename: str = "") -> ParsedIngTrade:
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        pages_text = [page.extract_text() or "" for page in pdf.pages]
    full_text = "\n".join(pages_text).strip()
    if not full_text:
        raise ValueError(
            "Aucun texte lisible dans ce PDF (s'agit-il d'un scan image ? Utilise le PDF natif ING)."
        )
    return parse_ing_text(full_text, source_file=filename)
