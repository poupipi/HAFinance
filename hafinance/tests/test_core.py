"""Automated tests for HAFinance core modules and FastAPI endpoints."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from app.connectors.enable_banking import EnableBankingConnector
from app.database import Database
from app.importers.csv_importer import parse_bank_csv
from app.importers.finanzguru_xlsx import parse_finanzguru_xlsx
from app.importers.ing_pdf import parse_german_number, parse_ing_text
from app.importers.sg_cto import parse_sg_cto_csv
from app.services.loan_engine import compute_amortization_schedule


def test_parse_german_number():
    assert parse_german_number("1.234,56") == 1234.56
    assert parse_german_number("-49,00 EUR") == -49.0
    assert parse_german_number("0,1234") == 0.1234


def test_parse_ing_pdf_text_sparplan():
    sample_text = """
    ING-DiBa AG
    Wertpapierabrechnung
    Kauf (Sparplan)
    ISIN (WKN) IE00BK5BQT80 (A2PKXG)
    Wertpapierbezeichnung Vanguard FTSE All-World U.ETF Registered Shares USD Acc.oN
    Nominale Stück 4,5678
    Ausführungstag / -zeit 03.11.2026 um 09:04:12 Uhr
    Kurs EUR 131,35
    Kurswert EUR 600,00
    Provision EUR 0,00
    Endbetrag zu Ihren Lasten EUR 600,00
    """
    trade = parse_ing_text(sample_text, source_file="ing_sparplan.pdf")
    assert trade.trade_type == "buy"
    assert trade.isin == "IE00BK5BQT80"
    assert trade.trade_date == "2026-11-03"
    assert trade.quantity == pytest.approx(4.5678, rel=1e-4)
    assert trade.unit_price == pytest.approx(131.35, rel=1e-4)
    assert trade.total_amount == pytest.approx(600.0, rel=1e-4)
    assert "Sparplan" in trade.notes


def test_parse_ing_pdf_text_dividend():
    sample_text = """
    Ertragsabrechnung
    ISIN (WKN) IE00B3RBWM25 (A1JX52)
    Wertpapierbezeichnung Vanguard FTSE All-World UCITS ETF (Dist)
    Nominale Stück 50,00
    Zahltag 25.09.2026
    Brutto EUR 32,50
    Kapitalertragsteuer EUR 5,97
    Solidaritätszuschlag EUR 0,32
    Endbetrag zu Ihren Gunsten EUR 26,21
    """
    trade = parse_ing_text(sample_text)
    assert trade.trade_type == "dividend"
    assert trade.isin == "IE00B3RBWM25"
    assert trade.trade_date == "2026-09-25"
    assert trade.taxes == pytest.approx(6.29, rel=1e-3)
    assert trade.total_amount == pytest.approx(26.21, rel=1e-3)


def test_parse_sg_cto_csv():
    csv_data = (
        "Date opération;Code ISIN;Libellé;Sens;Quantité;Cours;Frais;Montant Net;Devise\n"
        "12/03/2026;FR0000120073;AIR LIQUIDE;Achat;10;170,50;8,50;1713,50;EUR\n"
        "05/05/2026;FR0000120271;TOTALENERGIES;Dividende;100;0,79;0,00;79,00;EUR\n"
    ).encode("utf-8")
    trades = parse_sg_cto_csv(csv_data, filename="sg.csv")
    assert len(trades) == 2
    assert trades[0]["isin"] == "FR0000120073"
    assert trades[0]["trade_type"] == "buy"
    assert trades[0]["total_amount"] == pytest.approx(1713.50)
    assert trades[1]["trade_type"] == "dividend"


def test_parse_dkb_bank_csv():
    csv_data = (
        '"Girokonto";"DE89370400440532013000"\n'
        '"Kontostand";"4.820,45 EUR"\n'
        '"Buchungsdatum";"Wertstellung";"Zahlungsempfänger*in";"Verwendungszweck";"Betrag (€)"\n'
        '"15.11.2026";"15.11.2026";"REWE Markt";"Einkauf Berlin";"-64,80"\n'
        '"28.11.2026";"28.11.2026";"Arbeitgeber GmbH";"Gehalt November";"4.350,00"\n'
    ).encode("utf-8")
    txs = parse_bank_csv(csv_data)
    assert len(txs) == 2
    assert txs[0]["booking_date"] == "2026-11-15"
    assert txs[0]["amount"] == -64.80
    assert txs[1]["amount"] == 4350.00


def test_enable_banking_helpers():
    assert EnableBankingConnector.extract_code(
        "https://localhost:8099/api/enablebanking/callback?code=ABC123XYZ&state=foo"
    ) == "ABC123XYZ"
    assert EnableBankingConnector.extract_code("RAW_CODE_99") == "RAW_CODE_99"

    tx_dbit = {
        "entry_reference": "ref-1",
        "booking_date": "2026-12-01",
        "credit_debit_indicator": "DBIT",
        "transaction_amount": {"amount": "42.50", "currency": "EUR"},
        "creditor": {"name": "REWE"},
        "remittance_information": ["Einkauf"],
    }
    norm = EnableBankingConnector.normalize_transaction(1, tx_dbit)
    assert norm["amount"] == -42.50
    assert norm["counterparty"] == "REWE"

    bal = EnableBankingConnector.pick_best_balance(
        [
            {"balance_type": "ITAV", "balance_amount": {"amount": "100.00"}},
            {"balance_type": "CLBD", "balance_amount": {"amount": "250.55"}},
        ]
    )
    assert bal == 250.55


def test_loan_amortization_with_sondertilgung():
    sched_base = compute_amortization_schedule(
        initial_principal=300000.0,
        annual_interest_rate=3.5,
        monthly_payment=1400.0,
        start_date_str="2023-01-01",
        as_of=date(2026, 12, 1),
    )
    sched_extra = compute_amortization_schedule(
        initial_principal=300000.0,
        annual_interest_rate=3.5,
        monthly_payment=1400.0,
        start_date_str="2023-01-01",
        events=[{"event_date": "2025-01-15", "event_type": "sondertilgung", "amount": 10000.0}],
        as_of=date(2026, 12, 1),
    )
    assert sched_extra["current_balance"] < sched_base["current_balance"] - 10000.0
    assert sched_extra["total_interest"] < sched_base["total_interest"]
    assert sched_extra["payoff_date"] < sched_base["payoff_date"]


def test_api_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.main as main_mod
    from app.config import settings

    test_db = Database(tmp_path / "test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(settings, "keys_dir", tmp_path / "keys")
    monkeypatch.setattr(settings, "imports_dir", tmp_path / "imports")
    (tmp_path / "keys").mkdir()
    (tmp_path / "imports").mkdir()

    with TestClient(main_mod.app) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/").status_code == 200

        # Seed demo data & verify dashboard + portfolio + loans
        seed_res = client.post("/api/demo/seed")
        assert seed_res.status_code == 200
        dash = client.get("/api/dashboard").json()
        assert dash["has_demo_data"] is True
        assert dash["summary"]["cash_total"] > 0
        assert dash["summary"]["investments_total"] > 0
        assert dash["summary"]["loans_total"] > 0

        port = client.get("/api/investments/portfolio").json()
        assert len(port["holdings"]) == 5

        loans = client.get("/api/loans").json()
        assert len(loans) == 1
        assert loans[0]["computed"]["current_balance"] < 310000.0

        # Test PEM key validation via upload endpoint
        priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        pem = priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        r_key = client.post("/api/enablebanking/key", files={"file": ("eb.pem", pem, "application/x-pem-file")})
        assert r_key.status_code == 200
        assert r_key.json()["has_private_key"] is True

        # Clear demo data cleanly
        client.post("/api/demo/clear")
        dash2 = client.get("/api/dashboard").json()
        assert dash2["has_demo_data"] is False
        assert len(dash2["accounts"]) == 0


def test_finanzguru_xlsx_parser_and_api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import io
    from openpyxl import Workbook
    import app.main as main_mod
    from app.config import settings

    wb = Workbook()
    ws = wb.active
    ws.title = "Buchungen"
    ws.append([
        "Buchungstag", "Name Referenzkonto", "IBAN Referenzkonto", "Betrag", "Waehrung",
        "Beguenstigter/Auftraggeber", "Verwendungszweck", "Analyse-Hauptkategorie",
        "Analyse-Unterkategorie", "Analyse-Vertrag",
    ])
    ws.append([
        date(2026, 10, 15), "DKB Perso", "DE89 3704 0044 0532 0130 00", -64.80, "EUR",
        "REWE Markt", "Einkauf Berlin", "Lebensmittel", "Supermarkt", "",
    ])
    ws.append([
        date(2026, 10, 28), "DKB Perso", "DE89 3704 0044 0532 0130 00", 4200.00, "EUR",
        "Arbeitgeber GmbH", "Gehalt Oktober", "Gehalt", "Lohn", "",
    ])
    ws.append([
        date(2026, 10, 5), "DKB Commun", "DE75 5121 0800 1245 1261 99", -125.00, "EUR",
        "Vattenfall", "Abschlag Strom", "Energie", "Strom", "Vattenfall Strom",
    ])
    buf = io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()

    parsed = parse_finanzguru_xlsx(xlsx_bytes)
    assert len(parsed) == 3
    assert parsed[0]["account_iban"] == "DE89370400440532013000"
    assert parsed[0]["mapped_category"] == "Courses & Alimentation"
    assert parsed[1]["mapped_category"] == "Salaire & Revenus"
    assert "Vertrag: Vattenfall Strom" in parsed[2]["description"]

    test_db = Database(tmp_path / "fg_test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(settings, "imports_dir", tmp_path / "imports")
    (tmp_path / "imports").mkdir()

    # Pre-create one DKB account with an Enable Banking synced tx on 2026-10-15 (-64.80) to test overlap dedup
    with test_db.session() as conn:
        c = conn.execute(
            "INSERT INTO accounts (external_id, name, institution, account_type, iban, currency, balance, created_at) "
            "VALUES ('eb:acc1', 'DKB Giro 1', 'DKB', 'checking', 'DE89370400440532013000', 'EUR', 1000, '2026-12-01T00:00:00Z')"
        )
        acc1_id = c.lastrowid
        conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, created_at) "
            "VALUES (?, 'eb_ref_999', 'eb_hash_999', '2026-10-15', -64.80, 'EUR', 'REWE', 'Einkauf', 'BOOK', '2026-12-01T00:00:00Z')",
            (acc1_id,),
        )

    with TestClient(main_mod.app) as client:
        resp = client.post(
            "/api/imports/finanzguru-xlsx",
            files={"file": ("finanzguru_export.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert resp.status_code == 200
        body = resp.json()
        # 1 skipped due to Enable Banking overlap, 2 imported across 2 accounts (1 existing + 1 auto-created)
        assert body["imported"] == 2
        assert body["skipped"] == 1
        assert body["accounts_created"] == 1

        # Also test chunked upload flow (split in 3 pieces -> bypasses Nginx 413 limits)
        init_res = client.post("/api/uploads/init")
        assert init_res.status_code == 200
        uid = init_res.json()["upload_id"]
        step = max(1, len(xlsx_bytes) // 3)
        for i in range(0, len(xlsx_bytes), step):
            r_c = client.post(
                f"/api/uploads/{uid}/chunk",
                content=xlsx_bytes[i : i + step],
                headers={"Content-Type": "application/octet-stream"},
            )
            assert r_c.status_code == 200
        fin_res = client.post(
            f"/api/uploads/{uid}/finalize",
            json={"target": "finanzguru_xlsx", "filename": "finanzguru_chunked.xlsx"},
        )
        assert fin_res.status_code == 200
        assert fin_res.json()["imported"] == 0
        assert fin_res.json()["skipped"] == 3

