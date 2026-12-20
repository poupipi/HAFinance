"""Native Finanzguru Excel (.xlsx) export parser.

Handles multi-account Finanzguru PLUS exports:
- Reads Excel dates (datetime/date objects or DD.MM.YYYY / YYYY-MM-DD strings)
- Handles German/English numeric cells and formatted strings
- Extracts Referenzkonto + IBAN Referenzkonto for automatic account routing
- Maps Finanzguru Hauptkategorie / Unterkategorie / Vertrag metadata
"""

from __future__ import annotations

import io
import re
from datetime import date, datetime
from typing import Any

from openpyxl import load_workbook

from app.importers.ing_pdf import parse_german_number
from app.importers.sg_cto import _normalize_header

# Map Finanzguru German Hauptkategorie keywords -> HAFinance French category names
FINANZGURU_CATEGORY_MAP: list[tuple[tuple[str, ...], str]] = [
    (("gehalt", "einkommen", "lohn", "einnahmen", "bonus", "erstattung"), "Salaire & Revenus"),
    (("wohnen", "miete", "immobilie", "baufinanzierung", "kredit", "haus"), "Logement & Crédit"),
    (("lebensmittel", "supermarkt", "drogerie", "einkauf"), "Courses & Alimentation"),
    (("restaurant", "gastronomie", "essen", "café", "cafe", "bar", "lieferdienst"), "Restaurants & Sorties"),
    (("strom", "gas", "energie", "wasser", "heizung"), "Énergie & Charges"),
    (("telekommunikation", "internet", "mobilfunk", "handy", "streaming", "medien", "abo"), "Télécom & Abonnements"),
    (("mobilität", "mobilitaet", "verkehr", "auto", "tanken", "bahn", "öpnv", "transport"), "Transports & Mobilité"),
    (("versicherung", "gesundheit", "arzt", "apotheke", "krankenkasse"), "Assurances & Santé"),
    (("steuer", "finanzamt", "abgaben", "gebühren", "gebuehren"), "Impôts & Taxes"),
    (("shopping", "kleidung", "elektronik", "möbel", "moebel", "haushalt"), "Shopping & Maison"),
    (("freizeit", "urlaub", "reise", "sport", "hobby", "kultur"), "Loisirs & Voyages"),
    (("sparen", "investieren", "geldanlage", "wertpapier", "depot", "etf", "aktien"), "Épargne & Investissement"),
    (("umbuchung", "übertrag", "uebertrag", "eigenüberweisung", "transfer"), "Virements internes"),
]


def map_finanzguru_category(hauptkategorie: str, unterkategorie: str = "") -> str | None:
    combined = f"{hauptkategorie} {unterkategorie}".strip().lower()
    if not combined:
        return None
    for keywords, target in FINANZGURU_CATEGORY_MAP:
        if any(kw in combined for kw in keywords):
            return target
    return None


def _parse_cell_date(val: Any) -> str | None:
    if val is None or val == "":
        return None
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    s = str(val).strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(s[:10], fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_cell_amount(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return round(float(val), 2)
    return round(parse_german_number(str(val)), 2)


_IBAN_VALUE_RE = re.compile(r"^[A-Z]{2}\d{2}[A-Z0-9]{11,30}$")


def _clean_iban(raw: Any) -> str:
    if not raw:
        return ""
    return re.sub(r"\s+", "", str(raw)).upper()


def _looks_like_iban(val: str) -> bool:
    return bool(val and _IBAN_VALUE_RE.match(val))


def parse_finanzguru_xlsx(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Parse a Finanzguru .xlsx workbook and return normalized transaction dicts."""
    wb = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
    try:
        # Prefer sheet named 'Buchungen' if present, else active / first sheet
        sheet_name = wb.sheetnames[0]
        for name in wb.sheetnames:
            if "buchung" in name.lower() or "transact" in name.lower():
                sheet_name = name
                break
        ws = wb[sheet_name]

        rows_iter = ws.iter_rows(values_only=True)
        headers: list[str] = []
        header_found = False

        header_hints = ("buchungstag", "buchungsdatum", "betrag", "verwendungszweck", "referenzkonto", "datum")
        buffered_rows: list[tuple[Any, ...]] = []
        for idx, row in enumerate(rows_iter):
            vals = [("" if c is None else str(c).strip()) for c in row]
            if not any(vals):
                continue
            if not header_found:
                norm_line = " ".join(_normalize_header(v) for v in vals)
                if sum(1 for h in header_hints if h in norm_line) >= 2:
                    headers = [_normalize_header(v) for v in vals]
                    header_found = True
                    continue
                if idx > 20:
                    break
            else:
                buffered_rows.append(row)

        if not header_found:
            raise ValueError(
                "En-têtes Finanzguru introuvables dans ce fichier .xlsx "
                "(colonnes attendues : Buchungstag, Betrag, Referenzkonto, Verwendungszweck...)."
            )

        results: list[dict[str, Any]] = []
        for row in buffered_rows:
            row_map = {
                headers[i]: row[i]
                for i in range(min(len(headers), len(row)))
                if headers[i]
            }

            def pick(*candidates: str, exclude: tuple[str, ...] = ()) -> Any:
                for cand in candidates:
                    for k, v in row_map.items():
                        if cand in k and not any(ex in k for ex in exclude):
                            if v is not None and str(v).strip() != "":
                                return v
                return None

            booking_date = _parse_cell_date(
                pick("buchungstag", "buchungsdatum", "datum", "booking_date", "date")
            )
            if not booking_date:
                continue

            amount = _parse_cell_amount(pick("betrag", "amount", "montant"))
            if amount is None:
                continue

            value_date = _parse_cell_date(pick("wertstellung", "valuta", "value_date")) or booking_date
            currency = str(pick("waehrung", "wahrung", "currency", "devise") or "EUR").strip().upper()[:3]

            # Account identification (Referenzkonto vs Gegenkonto/Begünstigter)
            # In real Finanzguru exports, column 'Referenzkonto' holds the source IBAN (DE...)
            # and 'Name Referenzkonto' holds the human account name!
            account_iban = _clean_iban(
                pick(
                    "iban_referenzkonto",
                    "referenzkonto_iban",
                    "konto_iban",
                    exclude=("beguenstigt", "begunstigt", "auftraggeber", "gegen", "empf", "glaeubiger", "creditor"),
                )
            )
            if not account_iban:
                ref_raw = _clean_iban(row_map.get("referenzkonto"))
                if _looks_like_iban(ref_raw):
                    account_iban = ref_raw

            account_name = str(
                pick("name_referenzkonto", "kontoname", exclude=("iban", "stand", "gegen", "nummer"))
                or ""
            ).strip()
            if not account_name:
                cand_name = str(
                    pick("referenzkonto", "konto", exclude=("iban", "stand", "gegen", "nummer")) or ""
                ).strip()
                if not _looks_like_iban(_clean_iban(cand_name)):
                    account_name = cand_name

            counterparty = str(
                pick(
                    "beguenstigter",
                    "begunstigter",
                    "auftraggeber",
                    "zahlungsempfaenger",
                    "zahlungsempfanger",
                    "empfaenger",
                    "empfanger",
                    "counterparty",
                    "name",
                    exclude=("referenzkonto", "konto", "iban", "bic", "glaeubiger", "creditor"),
                )
                or ""
            ).strip()
            counterparty_iban = _clean_iban(
                pick(
                    "iban_gegenkonto",
                    "gegenkonto_iban",
                    "iban_beguenstigter",
                    "iban_begunstigter",
                    "beguenstigter_auftraggeber_iban",
                    "iban_auftraggeber",
                    "iban_empfaenger",
                    "iban_empfanger",
                    "gegenkonto",
                    exclude=("referenzkonto", "glaeubiger", "creditor"),
                )
            )
            # Fallback 1: any column containing "iban" that is NOT the reference account IBAN
            if not counterparty_iban:
                for k, v in row_map.items():
                    if (
                        "iban" in k
                        and "referenzkonto" not in k
                        and "konto_iban" not in k
                        and "glaeubiger" not in k
                        and "creditor" not in k
                        and v is not None
                    ):
                        cand = _clean_iban(v)
                        if cand and cand != account_iban:
                            counterparty_iban = cand
                            break
            # Fallback 2: any non-reference/non-creditor-id cell whose value is a valid IBAN
            if not counterparty_iban:
                for k, v in row_map.items():
                    if any(
                        skip in k
                        for skip in (
                            "referenzkonto",
                            "verwendungszweck",
                            "buchungstext",
                            "notiz",
                            "glaeubiger",
                            "gl_ubiger",
                            "creditor",
                            "mandat",
                            "e_ref",
                            "buchungs_id",
                            "referenz_original",
                        )
                    ):
                        continue
                    if v is not None:
                        cand = _clean_iban(v)
                        if _looks_like_iban(cand) and cand != account_iban:
                            counterparty_iban = cand
                            break

            # If account_iban was still empty, fall back to a generic "iban" column different from counterparty_iban
            if not account_iban:
                for k, v in row_map.items():
                    if (
                        "iban" in k
                        and not any(ex in k for ex in ("beguenstigt", "begunstigt", "auftraggeber", "gegen", "empf", "glaeubiger", "creditor"))
                        and v is not None
                    ):
                        cand = _clean_iban(v)
                        if cand and cand != counterparty_iban:
                            account_iban = cand
                            break

            counterparty_bic = str(
                pick(
                    "bic_gegenkonto",
                    "gegenkonto_bic",
                    "bic_beguenstigter",
                    "bic_begunstigter",
                    "bic_auftraggeber",
                    "bic",
                    exclude=("referenzkonto",),
                )
                or ""
            ).strip().upper()

            description = str(
                pick("verwendungszweck", "buchungstext", "description", "notiz", "bemerkung") or ""
            ).strip()
            hauptkat = str(pick("analyse_hauptkategorie", "hauptkategorie", "kategorie", "category") or "").strip()
            unterkat = str(pick("analyse_unterkategorie", "unterkategorie") or "").strip()
            vertrag = str(pick("analyse_vertrag", "vertrag") or "").strip()
            mandatsreferenz = str(pick("mandatsreferenz", "mandate_id", "mandat") or "").strip()
            glaeubiger_id = str(pick("glaeubiger_id", "gl_ubiger_id", "creditor_id") or "").strip().upper()
            e_ref = str(pick("e_ref", "end_to_end_id", "end_to_end", "eref") or "").strip()
            buchungs_id = str(pick("buchungs_id", "buchungsid") or "").strip()

            results.append(
                {
                    "booking_date": booking_date,
                    "value_date": value_date,
                    "amount": amount,
                    "currency": currency,
                    "counterparty": re.sub(r"\s+", " ", counterparty),
                    "counterparty_iban": counterparty_iban,
                    "counterparty_bic": counterparty_bic,
                    "description": re.sub(r"\s+", " ", description),
                    "account_iban": account_iban,
                    "account_name": account_name,
                    "hauptkategorie": hauptkat,
                    "unterkategorie": unterkat,
                    "vertrag": vertrag,
                    "mandatsreferenz": mandatsreferenz,
                    "glaeubiger_id": glaeubiger_id,
                    "e_ref": e_ref,
                    "buchungs_id": buchungs_id,
                    "mapped_category": map_finanzguru_category(hauptkat, unterkat),
                }
            )
        return results
    finally:
        wb.close()
