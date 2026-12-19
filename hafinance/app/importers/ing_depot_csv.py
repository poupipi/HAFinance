"""Importer for ING (ING-DiBa Germany) Depotübersicht CSV portfolio snapshots.

Expected ING CSV structure:
  Depotübersicht vom 19.12.2026 12:18
  Kunde;...
  Depotnummer;...

  ISIN;Wertpapiername;Stück/Nominale;Einheitskennzeichen;Einstandskurs;Währung;
  Einstandswert;Währung;Bewertungskurs;Währung;Zeit;Handelsplatz;Kurswert;Währung;
  Gewinn/Verlust;Währung;Gewinn/Verlust (%)

Note: Because 'Währung' appears 5 times as a duplicate header, positional csv.reader
indexing is used rather than csv.DictReader.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from typing import Any

from app.database import Database, db as default_db, make_hash, utc_now_iso
from app.importers.ing_pdf import parse_german_date, parse_german_number
from app.importers.sg_cto import _decode_bytes

ISIN_RE = re.compile(r"\b([A-Z]{2}[A-Z0-9]{9}[0-9])\b")
SNAPSHOT_DATE_RE = re.compile(r"(\d{2}\.\d{2}\.\d{4})")
ETF_KEYWORDS = (
    "etf", "msci", "ftse", "s&p", "stoxx", "dax", "nasdaq", "ishares",
    "vanguard", "amundi", "xtrackers", "lyxor", "spdr", "invesco", "ucits",
)


def _norm_col(h: str) -> str:
    s = (h or "").strip().lower()
    for a, b in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss")):
        s = s.replace(a, b)
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")


def parse_ing_depot_csv(raw_bytes: bytes, filename: str = "") -> dict[str, Any]:
    """Parse an ING Depotübersicht CSV into normalized holdings + snapshot date."""
    text = _decode_bytes(raw_bytes)
    lines = text.splitlines()
    if not lines:
        return {"snapshot_date": datetime.now(timezone.utc).date().isoformat(), "positions": []}

    # Extract snapshot date & Depotnummer from metadata header lines
    snapshot_date = datetime.now(timezone.utc).date().isoformat()
    depot_number = ""
    header_idx = -1
    for i, line in enumerate(lines[:30]):
        stripped = line.strip()
        if not stripped:
            continue
        low = stripped.lower()
        if "depot" in low and "vom" in low:
            m_dt = SNAPSHOT_DATE_RE.search(stripped)
            if m_dt:
                snapshot_date = parse_german_date(m_dt.group(1))
        if low.startswith("depotnummer") or low.startswith('"depotnummer"'):
            parts = re.split(r"[;,\t]", stripped, maxsplit=1)
            if len(parts) == 2:
                depot_number = re.sub(r"[^A-Za-z0-9]", "", parts[1]).strip()
        if low.startswith("isin;") or low.startswith('"isin";') or low.startswith("isin,"):
            header_idx = i
            break

    if header_idx < 0:
        raise ValueError("En-tête 'ISIN;Wertpapiername;...' introuvable dans ce CSV ING.")

    table_lines = [l for l in lines[header_idx:] if l.strip()]
    delimiter = ";" if table_lines[0].count(";") >= table_lines[0].count(",") else ","
    rows = list(csv.reader(io.StringIO("\n".join(table_lines)), delimiter=delimiter))
    if len(rows) < 2:
        return {"snapshot_date": snapshot_date, "depot_number": depot_number, "positions": []}

    raw_headers = rows[0]
    norm_headers = [_norm_col(h) for h in raw_headers]

    def find_col(*candidates: str) -> int | None:
        for cand in candidates:
            for idx, nh in enumerate(norm_headers):
                if nh == cand or cand in nh:
                    return idx
        return None

    col_isin = find_col("isin")
    col_name = find_col("wertpapiername", "bezeichnung", "name")
    col_qty = find_col("stueck_nominale", "stueck", "nominale", "bestand")
    col_cost_price = find_col("einstandskurs", "kaufkurs")
    col_cost_val = find_col("einstandswert", "einstand")
    col_mkt_price = find_col("bewertungskurs", "aktueller_kurs", "kurs")
    col_mkt_val = find_col("kurswert", "marktwert", "wert")
    col_zeit = find_col("zeit", "datum")

    if col_isin is None or col_qty is None:
        raise ValueError("Colonnes ISIN ou Stück/Nominale manquantes dans le CSV ING.")

    def cell(r: list[str], idx: int | None) -> str:
        if idx is None or idx >= len(r):
            return ""
        return (r[idx] or "").strip()

    def currency_after(r: list[str], idx: int | None) -> str:
        if idx is not None and idx + 1 < len(norm_headers) and "waehrung" in norm_headers[idx + 1]:
            c = cell(r, idx + 1).upper()
            if len(c) == 3 and c.isalpha():
                return c
        return "EUR"

    positions: list[dict[str, Any]] = []
    for r in rows[1:]:
        if not r or not any(x.strip() for x in r):
            continue
        m_isin = ISIN_RE.search(cell(r, col_isin).upper())
        if not m_isin:
            continue  # Skip totals/footer lines (e.g. Gesamtsumme)
        isin = m_isin.group(1)
        name = cell(r, col_name) or f"Titre {isin}"
        qty = abs(parse_german_number(cell(r, col_qty)))
        if qty <= 0:
            continue

        cost_unit = abs(parse_german_number(cell(r, col_cost_price)))
        cost_total = abs(parse_german_number(cell(r, col_cost_val)))
        mkt_unit = abs(parse_german_number(cell(r, col_mkt_price)))
        mkt_total = abs(parse_german_number(cell(r, col_mkt_val)))
        currency = currency_after(r, col_mkt_price) or currency_after(r, col_cost_price) or "EUR"

        if cost_unit == 0.0 and cost_total > 0.0:
            cost_unit = round(cost_total / qty, 6)
        if cost_total == 0.0 and cost_unit > 0.0:
            cost_total = round(cost_unit * qty, 2)
        if mkt_unit == 0.0 and mkt_total > 0.0:
            mkt_unit = round(mkt_total / qty, 6)
        if cost_unit == 0.0 and mkt_unit > 0.0:
            cost_unit = mkt_unit
            cost_total = round(cost_unit * qty, 2)

        price_date = snapshot_date
        zeit_raw = cell(r, col_zeit)
        m_z = SNAPSHOT_DATE_RE.search(zeit_raw)
        if m_z:
            price_date = parse_german_date(m_z.group(1))

        asset_class = "ETF" if any(k in name.lower() for k in ETF_KEYWORDS) else "Stock"
        positions.append(
            {
                "isin": isin,
                "security_name": name,
                "asset_class": asset_class,
                "quantity": round(qty, 6),
                "unit_price": round(cost_unit, 6),
                "total_amount": round(cost_total, 2),
                "market_price": round(mkt_unit, 6) if mkt_unit > 0 else None,
                "market_value": round(mkt_total, 2) if mkt_total > 0 else None,
                "currency": currency,
                "trade_date": snapshot_date,
                "price_date": price_date,
                "source_file": f"ing_depot_csv:{filename}",
            }
        )

    return {"snapshot_date": snapshot_date, "depot_number": depot_number, "positions": positions}


def _find_account_by_depot_number(conn, depot_number: str) -> dict[str, Any] | None:
    if not depot_number or len(depot_number) < 5:
        return None
    target = re.sub(r"[^A-Za-z0-9]", "", depot_number).lower()
    rows = conn.execute(
        "SELECT id, name, iban, account_type FROM accounts WHERE account_type = 'investment' ORDER BY id ASC"
    ).fetchall()
    # 1. Exact match on iban/ref (normalized)
    for r in rows:
        norm_iban = re.sub(r"[^A-Za-z0-9]", "", r["iban"] or "").lower()
        if norm_iban and norm_iban == target:
            return dict(r)
    # 2. Substring match on iban/ref or account name (e.g. IBAN containing depot number)
    for r in rows:
        norm_iban = re.sub(r"[^A-Za-z0-9]", "", r["iban"] or "").lower()
        norm_name = re.sub(r"[^A-Za-z0-9]", "", r["name"] or "").lower()
        if (norm_iban and target in norm_iban) or (norm_name and target in norm_name):
            return dict(r)
    return None


def import_ing_depot_csv(
    account_id: int | None,
    raw_bytes: bytes,
    filename: str = "ing_depot.csv",
    database: Database | None = None,
) -> dict[str, Any]:
    """Replace ING Depot CSV snapshot positions for the matched account and seed latest prices.

    If `account_id` is None (Auto mode) or if the CSV's Depotnummer matches an investment account's
    IBAN/Réf field, routes automatically to that exact account.
    """
    d = database or default_db
    parsed = parse_ing_depot_csv(raw_bytes, filename=filename)
    positions = parsed["positions"]
    snapshot_date = parsed["snapshot_date"]
    depot_number = parsed.get("depot_number") or ""
    now = utc_now_iso()

    if not positions:
        raise ValueError("Aucune position ETF/titre valide trouvée dans ce CSV ING.")

    with d.session() as conn:
        matched_acc = _find_account_by_depot_number(conn, depot_number) if depot_number else None
        if matched_acc is not None:
            resolved_account_id = int(matched_acc["id"])
            resolved_account_name = matched_acc["name"]
        elif account_id is not None:
            acc_row = conn.execute("SELECT id, name FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if not acc_row:
                raise ValueError(f"Compte cible introuvable (id={account_id}).")
            resolved_account_id = int(acc_row["id"])
            resolved_account_name = acc_row["name"]
        else:
            raise ValueError(
                f"Aucun compte Bourse ne correspond au Depotnummer '{depot_number or 'inconnu'}'. "
                "Renseigne ce numéro dans le champ IBAN/Réf du compte ou sélectionne le compte cible."
            )

        # Cleanly replace any prior ING Depot CSV snapshot on this account so re-imports never double shares
        del_cur = conn.execute(
            "DELETE FROM investment_trades WHERE account_id = ? AND source_file LIKE 'ing_depot_csv:%'",
            (resolved_account_id,),
        )
        replaced = int(del_cur.rowcount)

        imported = 0
        for pos in positions:
            sec = conn.execute("SELECT id, last_price_date FROM securities WHERE isin = ?", (pos["isin"],)).fetchone()
            if sec:
                sec_id = int(sec["id"])
                conn.execute(
                    "UPDATE securities SET name = ?, asset_class = ?, currency = ? WHERE id = ?",
                    (pos["security_name"], pos["asset_class"], pos["currency"], sec_id),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO securities (isin, name, asset_class, currency, last_price, last_price_date, provider)
                    VALUES (?, ?, ?, ?, ?, ?, 'yahoo')
                    """,
                    (
                        pos["isin"],
                        pos["security_name"],
                        pos["asset_class"],
                        pos["currency"],
                        pos["market_price"],
                        pos["price_date"] if pos["market_price"] else None,
                    ),
                )
                sec_id = int(cur.lastrowid)

            if pos["market_price"] and pos["market_price"] > 0:
                conn.execute(
                    """
                    INSERT INTO price_history (security_id, price_date, close_price, currency)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(security_id, price_date) DO UPDATE SET close_price = excluded.close_price
                    """,
                    (sec_id, pos["price_date"], pos["market_price"], pos["currency"]),
                )
                existing_date = (sec["last_price_date"] if sec else None) or ""
                if pos["price_date"] >= existing_date:
                    conn.execute(
                        "UPDATE securities SET last_price = ?, last_price_date = ? WHERE id = ?",
                        (pos["market_price"], pos["price_date"], sec_id),
                    )

            h = make_hash(
                "ing_depot_csv",
                resolved_account_id,
                pos["isin"],
                snapshot_date,
                f"{pos['quantity']:.6f}",
                f"{pos['total_amount']:.2f}",
            )
            cur_t = conn.execute(
                """
                INSERT OR IGNORE INTO investment_trades
                    (account_id, security_id, trade_date, trade_type, quantity, unit_price,
                     fees, taxes, total_amount, currency, source_file, dedup_hash, notes, created_at)
                VALUES (?, ?, ?, 'transfer_in', ?, ?, 0.0, 0.0, ?, ?, ?, ?, ?, ?)
                """,
                (
                    resolved_account_id,
                    sec_id,
                    snapshot_date,
                    pos["quantity"],
                    pos["unit_price"],
                    pos["total_amount"],
                    pos["currency"],
                    pos["source_file"],
                    h,
                    f"ING Depotübersicht ({snapshot_date})",
                    now,
                ),
            )
            if cur_t.rowcount > 0:
                imported += 1

    return {
        "imported": imported,
        "replaced": replaced,
        "snapshot_date": snapshot_date,
        "depot_number": depot_number,
        "account_id": resolved_account_id,
        "account_name": resolved_account_name,
        "positions": positions,
    }
