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
from app.importers.amazon_csv import parse_amazon_csv
from app.importers.csv_importer import parse_bank_csv
from app.importers.finanzguru_xlsx import parse_finanzguru_xlsx
from app.importers.ing_pdf import parse_german_number, parse_ing_text
from app.importers.sg_cto import parse_sg_cto_csv
from app.services.ai_categorizer import GeminiCategorizerService, anonymize_text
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

    # ASPSP search prioritizes exact/prefix/word matches (e.g. 'ING' before 'Sparkasse Göttingen')
    eb = EnableBankingConnector()
    eb._request = lambda method, path, params=None, **kw: {  # type: ignore[method-assign]
        "aspsps": [
            {"name": "BNP Paribas Wealth Management - Private Banking", "country": "DE", "bic": "BNPADEFF"},
            {"name": "Sparkasse Göttingen", "country": "DE", "bic": "NOLADE21GOE"},
            {"name": "ING-DiBa", "country": "DE", "bic": "INGDDEFF"},
            {"name": "ING", "country": "DE", "bic": "INGDDEFFXXX"},
        ]
    }
    res = eb.list_aspsps(country="DE", search="ING")
    assert [r["name"] for r in res[:2]] == ["ING", "ING-DiBa"]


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

        # Verify Analytics stacked bar endpoint on demo data
        an = client.get("/api/analytics?period=12m").json()
        assert len(an["months"]) >= 1
        assert an["summary"]["total_income"] > 0
        assert an["summary"]["total_expenses"] > 0
        assert len(an["expenses"]["categories"]) > 0
        assert len(an["expenses"]["bars"]) == len(an["months"])

        # Verify Fixed vs Variable analytics mode + fixed_filter on transactions
        an_fv = client.get("/api/analytics?period=12m&mode=fixed_vs_variable").json()
        assert "fixed_expenses_pct" in an_fv["summary"]
        assert "fixed_monthly_threshold" in an_fv["summary"]
        tx_fix = client.get("/api/transactions?fixed_filter=fixed").json()
        assert all(t["is_fixed"] for t in tx_fix["items"])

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
    assert parsed[2]["vertrag"] == "Vattenfall Strom"
    assert "Vertrag:" not in parsed[2]["description"]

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


def test_amazon_csv_parser_and_reconciliation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.main as main_mod
    from app.config import settings

    gdpr_csv = (
        "Website,Order ID,Order Date,Purchase Order Number,Currency,Unit Price,Unit Price Tax,"
        "Shipping Charge,Total Discounts,Total Owed,Shipment Item Subtotal,Quantity,Order Status,ASIN,Product Name\n"
        "Amazon.de,304-1111111-2222222,2026-11-10T10:15:00Z,,EUR,18.99,0,0,0,18.99,18.99,1,Closed,B001LAVAZZ,Lavazza Kaffee Bohnen 1kg\n"
        "Amazon.de,304-1111111-2222222,2026-11-10T10:15:00Z,,EUR,11.01,0,0,0,11.01,11.01,1,Closed,,Pampers Baby-Dry Windeln\n"
        "Amazon.de,304-3333333-4444444,2026-11-14T14:00:00Z,,EUR,49.90,0,0,0,49.90,49.90,1,Closed,B09LEGOTEC,LEGO Technic Rennwagen\n"
        "Amazon.de,304-5555555-6666666,2026-11-16T09:00:00Z,,EUR,15.00,0,0,0,15.00,15.00,1,Cancelled,B00CANCEL1,Canceled Item\n"
    ).encode("utf-8")

    parsed = parse_amazon_csv(gdpr_csv)
    assert len(parsed) == 3  # Cancelled order skipped
    assert parsed[0]["asin"] == "B001LAVAZZ"
    assert parsed[0]["website"] == "amazon.de"

    test_db = Database(tmp_path / "amz_test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(settings, "imports_dir", tmp_path / "imports")
    (tmp_path / "imports").mkdir()

    with test_db.session() as conn:
        uncat_id = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()["id"]
        c = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB Perso', 'DKB', 'checking', 'EUR', 2000, '2026-12-01T00:00:00Z')"
        )
        acc_id = c.lastrowid
        # Tx 1 matches Tier 1 (exact Order ID in bank description)
        conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'h1', '2026-11-12', -30.00, 'EUR', 'AMAZON EU S.A.R.L.', 'AMZN Mktp DE 304-1111111-2222222', ?, 'BOOK', '2026-12-01T00:00:00Z')",
            (acc_id, uncat_id),
        )
        # Tx 2 matches Tier 2 (amount + date window, no Order ID in description)
        conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'h2', '2026-11-16', -49.90, 'EUR', 'Amazon Payments Europe', 'Einkauf Amazon', ?, 'BOOK', '2026-12-01T00:00:00Z')",
            (acc_id, uncat_id),
        )

    with TestClient(main_mod.app) as client:
        resp = client.post(
            "/api/imports/amazon-csv",
            files={"file": ("Retail.OrderHistory.1.csv", gdpr_csv, "text/csv")},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["imported"] == 3
        assert body["matched_transactions"] == 2
        assert body["categorized"] == 2

        txs = client.get("/api/transactions").json()["items"]
        by_amt = {t["amount"]: t for t in txs}
        assert "Lavazza Kaffee" in by_amt[-30.0]["description"]
        assert by_amt[-30.0]["category_name"] == "Courses & Alimentation"
        assert "LEGO Technic" in by_amt[-49.9]["description"]
        assert by_amt[-49.9]["category_name"] == "Loisirs & Voyages"

        # Transaction detail exposes clickable Amazon order URL & product URLs (/dp/<ASIN> or search fallback)
        det30 = client.get(f"/api/transactions/{by_amt[-30.0]['id']}").json()
        amz30 = det30["amazon_match"]
        assert amz30["order_url"] == "https://www.amazon.de/gp/your-account/order-details?orderID=304-1111111-2222222"
        assert len(amz30["item_links"]) == 2
        assert amz30["item_links"][0]["url"] == "https://www.amazon.de/dp/B001LAVAZZ"
        assert amz30["item_links"][0]["is_direct"] is True
        assert amz30["item_links"][1]["url"].startswith("https://www.amazon.de/s?k=")
        assert amz30["item_links"][1]["is_direct"] is False

        # Test amazon_filter on /api/transactions (amazon, amazon_matched, amazon_unmatched, non_amazon)
        with test_db.session() as conn:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, created_at) "
                "VALUES (?, 'amz_unm', '2026-11-20', -19.99, 'EUR', 'AMZN Mktp DE', 'Paiement carte', 'BOOK', '2026-12-01T00:00:00Z')",
                (acc_id,),
            )
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, created_at) "
                "VALUES (?, 'non_amz', '2026-11-21', -42.00, 'EUR', 'REWE', 'Courses', 'BOOK', '2026-12-01T00:00:00Z')",
                (acc_id,),
            )
        assert client.get("/api/transactions?amazon_filter=amazon").json()["total"] == 3
        assert client.get("/api/transactions?amazon_filter=amazon_matched").json()["total"] == 2
        assert client.get("/api/transactions?amazon_filter=amazon_unmatched").json()["total"] == 1
        assert client.get("/api/transactions?amazon_filter=non_amazon").json()["total"] == 1
        with test_db.session() as conn:
            conn.execute("DELETE FROM transactions WHERE dedup_hash IN ('amz_unm', 'non_amz')")

        # Test account merge & delete
        acc2 = client.post("/api/accounts", json={"name": "DKB Doublon", "institution": "DKB", "account_type": "checking"}).json()
        assert acc2["id"] != acc_id
        merge_res = client.post(f"/api/accounts/{acc_id}/merge", json={"target_account_id": acc2["id"]})
        assert merge_res.status_code == 200
        assert merge_res.json()["moved_transactions"] == 2
        remaining_accs = client.get("/api/accounts").json()
        assert len(remaining_accs) == 1
        assert remaining_accs[0]["tx_count"] == 2


def test_ai_anonymization_and_gemini_flow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.main as main_mod

    cleaned = anonymize_text(
        "SEPA Lastschrift DE89 3704 0044 0532 0130 00 EREF+987654321 MREF+12345 "
        "15.11.2026 49,90 EUR test@example.com 304-1111111-2222222 ROSSMANN Filiale 123456"
    )
    assert "DE89" not in cleaned
    assert "test@example.com" not in cleaned
    assert "304-1111111-2222222" not in cleaned
    assert "15.11.2026" not in cleaned
    assert "49,90" not in cleaned
    assert "ROSSMANN" in cleaned

    test_db = Database(tmp_path / "ai_test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        uncat_id = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()["id"]
        c = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 1000, '2026-12-01T00:00:00Z')"
        )
        acc_id = c.lastrowid
        conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'ai1', '2026-11-10', -24.50, 'EUR', 'DECATHLON DEUTSCHLAND', 'Kartenzahlung 10.11.2026', ?, 'BOOK', '2026-12-01T00:00:00Z')",
            (acc_id, uncat_id),
        )

    def fake_call_gemini(self, prompt: str):
        assert "10.11.2026" not in prompt
        assert "24.50" not in prompt
        assert "DECATHLON" in prompt
        return [{"id": 0, "category": "Loisirs & Voyages", "confidence": "high", "rule_pattern": "DECATHLON"}]

    monkeypatch.setattr(GeminiCategorizerService, "_call_gemini", fake_call_gemini)

    with TestClient(main_mod.app) as client:
        cfg = client.post("/api/ai/config", json={"api_key": "AIzaSyFakeTestKey123456", "model": "gemini-2.5-flash"}).json()
        assert cfg["configured"] is True
        assert "AIzaSy" in cfg["key_masked"]

        prev = client.post("/api/ai/categorize/preview").json()
        assert len(prev["proposals"]) == 1
        p0 = prev["proposals"][0]
        assert p0["suggested_category_name"] == "Loisirs & Voyages"
        assert p0["rule_pattern"] == "DECATHLON"
        assert len(p0["transactions"]) == 1
        assert p0["transactions"][0]["amount"] == -24.50

        applied = client.post(
            "/api/ai/categorize/apply",
            json={
                "items": [
                    {
                        "tx_ids": p0["tx_ids"],
                        "category_id": p0["suggested_category_id"],
                        "create_rule": True,
                        "rule_pattern": "DECATHLON",
                        "rule_name": "IA: DECATHLON",
                    }
                ]
            },
        ).json()
        assert applied["updated_transactions"] == 1
        assert applied["created_rules"] == 1
        assert client.get("/api/ai/status").json()["uncategorized_count"] == 0

        # Test taxonomy proposal + bulk category creation + scope=all
        def fake_call_gemini_json(self, prompt: str):
            return (
                {
                    "summary": "Profil familial avec achats sport et crèche.",
                    "suggested_categories": [
                        {"name": "Enfants & Crèche", "kind": "expense", "color": "#f43f5e", "reason": "Frais détectés"}
                    ],
                },
                "gemini-3.5-flash-lite",
            )

        monkeypatch.setattr(GeminiCategorizerService, "_call_gemini_json", fake_call_gemini_json)
        tax = client.post("/api/ai/propose-taxonomy").json()
        assert len(tax["suggested_categories"]) == 1
        assert tax["suggested_categories"][0]["name"] == "Enfants & Crèche"

        bulk = client.post("/api/categories/bulk", json={"categories": tax["suggested_categories"]}).json()
        assert bulk["created"] == 1

        # Test manual category create, rename, merge & delete
        c_new = client.post("/api/categories", json={"name": "Cadeaux", "kind": "expense", "color": "#ec4899"}).json()
        assert c_new["name"] == "Cadeaux"
        c_ren = client.patch(f"/api/categories/{c_new['id']}", json={"name": "Cadeaux & Fêtes"}).json()
        assert c_ren["name"] == "Cadeaux & Fêtes"
        c_dup = client.post("/api/categories", json={"name": "Presents", "kind": "expense", "color": "#f43f5e"}).json()
        m_res = client.post(f"/api/categories/{c_dup['id']}/merge", json={"target_category_id": c_new["id"]}).json()
        assert m_res["merged"] is True
        assert client.delete(f"/api/categories/{c_new['id']}").status_code == 200

        # Test CSV export + category reimport round-trip (verifying distinct auto-color)
        csv_resp = client.get("/api/transactions/export.csv")
        assert csv_resp.status_code == 200
        assert "DECATHLON" in csv_resp.text
        edited_csv = csv_resp.text.replace("Loisirs & Voyages", "Sport Perso")
        reimp = client.post(
            "/api/transactions/import-categories-csv",
            files={"file": ("edited.csv", edited_csv.encode("utf-8"), "text/csv")},
        ).json()
        assert reimp["updated"] == 1
        assert reimp["created_categories"] == 1
        cats_after = {c["name"]: c for c in client.get("/api/categories").json()}
        assert cats_after["Sport Perso"]["color"] != "#3b82f6"

        # Harmonize colors & cleanup empty categories
        harm = client.post("/api/categories/harmonize-colors").json()
        assert "updated" in harm
        cleanup = client.post("/api/categories/cleanup-empty").json()
        assert cleanup["deleted"] >= 1
        cats_clean = {c["name"]: c for c in client.get("/api/categories").json()}
        assert "Sport Perso" in cats_clean
        assert "Non catégorisé" in cats_clean
        assert "Enfants & Crèche" not in cats_clean

        # Learn rules from history (needs >=2 consistent tx; skips Amazon/PayPal)
        with test_db.session() as conn:
            sp_id = cats_clean["Sport Perso"]["id"]
            conn.execute(
                """
                INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at)
                VALUES (?, 'ai-dec2', '2026-11-12', -30.0, 'EUR', 'DECATHLON DEUTSCHLAND', 'ACHAT', ?, 'BOOK', '2026-12-01T00:00:00Z'),
                       (?, 'ai-amz1', '2026-11-13', -12.0, 'EUR', 'Amazon', 'ORDER 1', ?, 'BOOK', '2026-12-01T00:00:00Z'),
                       (?, 'ai-amz2', '2026-11-14', -18.0, 'EUR', 'Amazon', 'ORDER 2', ?, 'BOOK', '2026-12-01T00:00:00Z')
                """,
                (acc_id, sp_id, acc_id, sp_id, acc_id, sp_id),
            )
        learned = client.post("/api/rules/learn-from-history").json()
        assert learned["created"] == 1
        assert learned["merchants_learned"] == 1  # DECATHLON learned, Amazon skipped
        rules_list = client.get("/api/rules").json()
        auto_rules = [r for r in rules_list if r["name"] == "Auto : Sport Perso"]
        assert len(auto_rules) == 1
        assert auto_rules[0]["priority"] == 5
        assert "DECATHLON" in auto_rules[0]["pattern"]
        assert "Amazon" not in auto_rules[0]["pattern"]

        # Test anonymized CSV export strips dates and exact amounts while keeping merchant & bucket
        anon_resp = client.get("/api/transactions/export-anonymized.csv")
        assert anon_resp.status_code == 200
        assert "DECATHLON" in anon_resp.text
        assert "15-50€" in anon_resp.text
        assert "2026-11-10" not in anon_resp.text
        assert "24,50" not in anon_resp.text
        assert "24.50" not in anon_resp.text

        prev_all = client.post("/api/ai/categorize/preview?scope=all&offset=0&max_groups=10&period=2026-11").json()
        assert prev_all["total_groups"] >= 1
        assert prev_all["has_more"] is False

        prev_empty_year = client.post("/api/ai/categorize/preview?scope=all&period=2024").json()
        assert prev_empty_year["total_groups"] == 0


def test_recurring_weekly_monthly_yearly_and_confirm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.main as main_mod
    from datetime import date, timedelta

    test_db = Database(tmp_path / "rec_test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    today = date.today()
    days_ago = lambda d: (today - timedelta(days=d)).isoformat()

    with test_db.session() as conn:
        uncat_id = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()["id"]
        c = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 3000, '2026-12-01T00:00:00Z')"
        )
        acc_id = c.lastrowid

        rows = [
            # Weekly (4 consecutive weeks)
            ("w1", days_ago(24), -12.00, "Bäckerei Schmidt", "Brötchen Abo"),
            ("w2", days_ago(17), -12.00, "Bäckerei Schmidt", "Brötchen Abo"),
            ("w3", days_ago(10), -12.00, "Bäckerei Schmidt", "Brötchen Abo"),
            ("w4", days_ago(3), -12.00, "Bäckerei Schmidt", "Brötchen Abo"),
            # Monthly (3 consecutive months)
            ("m1", days_ago(70), -17.99, "Netflix International", "Abo Streaming"),
            ("m2", days_ago(40), -17.99, "Netflix International", "Abo Streaming"),
            ("m3", days_ago(10), -17.99, "Netflix International", "Abo Streaming"),
            # Yearly (2 consecutive years)
            ("y1", days_ago(405), -120.00, "ADAC Mitgliedschaft", "Jahresbeitrag ADAC"),
            ("y2", days_ago(40), -120.00, "ADAC Mitgliedschaft", "Jahresbeitrag ADAC"),
        ]
        for h, dt, amt, cp, desc in rows:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, ?, ?, 'BOOK', '2026-12-01T00:00:00Z')",
                (acc_id, h, dt, amt, cp, desc, uncat_id),
            )

    with TestClient(main_mod.app) as client:
        ov = client.get("/api/recurring").json()
        by_freq = {p["frequency"]: p for p in ov["proposals"]}
        assert "weekly" in by_freq
        assert "monthly" in by_freq
        assert "yearly" in by_freq
        assert by_freq["monthly"]["suggested_category_name"] == "Télécom & Abonnements"
        assert by_freq["yearly"]["suggested_category_name"] == "Assurances & Santé"

        # Confirm the yearly item -> should classify its 2 transactions + create a rule
        y_prop = by_freq["yearly"]
        conf = client.post(
            "/api/recurring/confirm",
            json={
                "name": y_prop["name"],
                "match_pattern": y_prop["match_pattern"],
                "frequency": "yearly",
                "expected_amount": y_prop["expected_amount"],
                "category_id": y_prop["suggested_category_id"],
                "last_date": y_prop["last_date"],
                "occurrences": y_prop["occurrences"],
                "tx_ids": y_prop["tx_ids"],
                "apply_category": True,
                "create_rule": True,
            },
        ).json()
        assert conf["categorized_transactions"] == 2
        assert conf["rule_created"] is True

        # Ignore the weekly item -> should disappear from proposals
        w_prop = by_freq["weekly"]
        client.post(
            "/api/recurring/ignore",
            json={"name": w_prop["name"], "match_pattern": w_prop["match_pattern"], "frequency": "weekly"},
        )

        ov2 = client.get("/api/recurring").json()
        assert len(ov2["confirmed"]) == 1
        assert ov2["summary"]["monthly_total"] == pytest.approx(10.0, rel=1e-2)  # 120 / 12
        assert len(ov2["ignored"]) == 1
        assert len(ov2["proposals"]) == 1  # only monthly left


def test_recurring_splits_same_merchant_multi_contracts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """E.ON Electricity (100€) and E.ON Gas (143€) must be detected as 2 separate monthly contracts, not 121.50€."""
    import app.main as main_mod

    test_db = Database(tmp_path / "eon_test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        uncat_id = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()["id"]
        c = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 3000, '2026-12-01T00:00:00Z')"
        )
        acc_id = c.lastrowid
        rows = [
            ("e1", "2026-09-02", -100.00, "E.ON Energie Deutschland", "Abschlag Strom Vertrag 111"),
            ("e2", "2026-10-02", -100.00, "E.ON Energie Deutschland", "Abschlag Strom Vertrag 111"),
            ("e3", "2026-11-02", -100.00, "E.ON Energie Deutschland", "Abschlag Strom Vertrag 111"),
            ("g1", "2026-09-02", -143.00, "E.ON Energie Deutschland", "Abschlag Gas Vertrag 222"),
            ("g2", "2026-10-02", -143.00, "E.ON Energie Deutschland", "Abschlag Gas Vertrag 222"),
            ("g3", "2026-11-02", -143.00, "E.ON Energie Deutschland", "Abschlag Gas Vertrag 222"),
        ]
        for h, dt, amt, cp, desc in rows:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, ?, ?, 'BOOK', '2026-12-01T00:00:00Z')",
                (acc_id, h, dt, amt, cp, desc, uncat_id),
            )

    with TestClient(main_mod.app) as client:
        ov = client.get("/api/recurring").json()
        assert len(ov["proposals"]) == 2
        amounts = sorted(p["expected_amount"] for p in ov["proposals"])
        assert amounts == [100.0, 143.0]
        names = " ".join(p["name"] for p in ov["proposals"])
        assert "Strom" in names and "Gas" in names
        assert all(p["suggested_category_name"] == "Énergie & Charges" for p in ov["proposals"])
        assert all(len(p["transactions"]) == 3 for p in ov["proposals"])


def test_recurring_12_month_window_ignores_old_cancelled_but_keeps_active_yearly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import app.main as main_mod

    test_db = Database(tmp_path / "window_test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        uncat_id = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()["id"]
        c = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 3000, '2026-12-01T00:00:00Z')"
        )
        acc_id = c.lastrowid
        rows = [
            # Old cancelled gym from 2024 (must NOT appear in 12-month active window!)
            ("old1", "2024-01-05", -39.90, "McFit Old Gym", "Beitrag"),
            ("old2", "2024-02-05", -39.90, "McFit Old Gym", "Beitrag"),
            ("old3", "2024-03-05", -39.90, "McFit Old Gym", "Beitrag"),
            # Active yearly insurance (paid in 2025 & 2026 -> MUST appear!)
            ("yr1", "2025-04-10", -180.00, "Allianz Hausrat", "Jahresbeitrag"),
            ("yr2", "2026-04-10", -180.00, "Allianz Hausrat", "Jahresbeitrag"),
        ]
        for h, dt, amt, cp, desc in rows:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, ?, ?, 'BOOK', '2026-12-01T00:00:00Z')",
                (acc_id, h, dt, amt, cp, desc, uncat_id),
            )

    with TestClient(main_mod.app) as client:
        ov12 = client.get("/api/recurring?months=12").json()
        names12 = [p["name"] for p in ov12["proposals"]]
        assert any("Allianz" in n for n in names12)
        assert not any("McFit" in n for n in names12)

        # Full history (months=0) includes both
        ov_all = client.get("/api/recurring?months=0").json()
        names_all = [p["name"] for p in ov_all["proposals"]] + [p["name"] for p in ov_all["expired_proposals"]]
        assert any("McFit" in n for n in names_all)


def test_recurring_tariff_increase_and_expired_rent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Test sequential credit payment increase (merged into 1 active contract) + expired rent (moved to expired)."""
    import app.main as main_mod

    test_db = Database(tmp_path / "tariff_test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        uncat_id = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()["id"]
        c = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 3000, '2026-12-01T00:00:00Z')"
        )
        acc_id = c.lastrowid
        rows = [
            # Mortgage increased from 1100€ (Jun-Aug) -> 1350€ (Sep-Dec) -> MUST be 1 single active contract at 1350€!
            ("c1", "2026-06-02", -1100.00, "ING Baufinanzierung", "Rate Darlehen"),
            ("c2", "2026-07-02", -1100.00, "ING Baufinanzierung", "Rate Darlehen"),
            ("c3", "2026-08-02", -1100.00, "ING Baufinanzierung", "Rate Darlehen"),
            ("c4", "2026-09-02", -1350.00, "ING Baufinanzierung", "Rate Darlehen"),
            ("c5", "2026-10-02", -1350.00, "ING Baufinanzierung", "Rate Darlehen"),
            ("c6", "2026-11-02", -1350.00, "ING Baufinanzierung", "Rate Darlehen"),
            ("c7", "2026-12-02", -1350.00, "ING Baufinanzierung", "Rate Darlehen"),
            # Old rent paid until July 2026 (stopped 5 months ago -> MUST be in expired_proposals, NOT active!)
            ("r1", "2026-04-01", -950.00, "Vermieter Müller", "Miete Wohnung"),
            ("r2", "2026-05-01", -950.00, "Vermieter Müller", "Miete Wohnung"),
            ("r3", "2026-06-01", -950.00, "Vermieter Müller", "Miete Wohnung"),
            ("r4", "2026-07-01", -950.00, "Vermieter Müller", "Miete Wohnung"),
        ]
        for h, dt, amt, cp, desc in rows:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, ?, ?, 'BOOK', '2026-12-01T00:00:00Z')",
                (acc_id, h, dt, amt, cp, desc, uncat_id),
            )

    with TestClient(main_mod.app) as client:
        ov = client.get("/api/recurring?months=12").json()
        # Only 1 active proposal: ING Baufinanzierung at 1350€ with price change note!
        assert len(ov["proposals"]) == 1
        assert ov["proposals"][0]["expected_amount"] == 1350.0
        assert "1100.00" in ov["proposals"][0]["price_change_note"]
        assert "1350.00" in ov["proposals"][0]["price_change_note"]
        # Old rent automatically classified as expired!
        assert len(ov["expired_proposals"]) == 1
        assert "Müller" in ov["expired_proposals"][0]["name"]

        # Test fine transaction filtering (direction, amount range, sort, by_category)
        tx_big = client.get("/api/transactions?direction=expense&min_amount=1000&sort=amount_desc").json()
        assert tx_big["total"] == 7  # 3x1100 + 4x1350 (excludes 950€ rent)
        assert tx_big["items"][0]["amount"] == -1350.0
        assert len(tx_big["by_category"]) == 1
        assert tx_big["summary"]["total_expenses"] == pytest.approx(3 * 1100 + 4 * 1350)

        tx_inc = client.get("/api/transactions?direction=income").json()
        assert tx_inc["total"] == 0


def test_duplicate_detection_prefers_enable_banking_and_preserves_category(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import json
    import app.main as main_mod

    test_db = Database(tmp_path / "dup_test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        uncat_id = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()["id"]
        food_id = conn.execute("SELECT id FROM categories WHERE name = 'Courses & Alimentation'").fetchone()["id"]
        c = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 1000, '2026-12-01T00:00:00Z')"
        )
        acc_id = c.lastrowid

        # Pair 1: Enable Banking (uncategorized) + Finanzguru (categorized as Food) -> suggest deleting Finanzguru & transfer category!
        eb_id = conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'eb_123', 'h_eb', '2026-11-20', -45.60, 'EUR', 'REWE Markt GmbH', 'SEPA', ?, 'BOOK', '2026-12-01T00:00:00Z')",
            (acc_id, uncat_id),
        ).lastrowid
        fg_id = conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, raw_json, created_at) "
            "VALUES (?, NULL, 'h_fg', '2026-11-20', -45.60, 'EUR', 'REWE', 'Einkauf', ?, 'BOOK', ?, '2026-12-01T00:00:00Z')",
            (acc_id, food_id, json.dumps({"source": "finanzguru_xlsx"})),
        ).lastrowid

        # Pair 2: Two genuinely different merchants with same amount on same day -> review only, NOT pre-selected!
        conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'eb_a', 'h_a', '2026-11-22', -10.00, 'EUR', 'Bäckerei A', 'Brot', ?, 'BOOK', '2026-12-01T00:00:00Z')",
            (acc_id, food_id),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'eb_b', 'h_b', '2026-11-22', -10.00, 'EUR', 'Apotheke B', 'Medikament', ?, 'BOOK', '2026-12-01T00:00:00Z')",
            (acc_id, uncat_id),
        )

    with TestClient(main_mod.app) as client:
        # By default (cross-source only), same-source EB pair is NOT flagged as duplicate!
        dups = client.get("/api/transactions/duplicates").json()
        assert dups["summary"]["total_groups"] == 1
        assert dups["summary"]["eb_vs_fg_groups"] == 1
        assert dups["summary"]["suggested_deletions"] == 1

        g0 = dups["groups"][0]
        assert g0["kind"] == "eb_vs_finanzguru"
        assert g0["keep_id"] == eb_id
        assert g0["suggested_delete_ids"] == [fg_id]

        # Delete suggested Finanzguru duplicate and verify category was preserved onto EB row
        del_res = client.post(
            "/api/transactions/duplicates/delete",
            json={"delete_ids": [fg_id], "preserve_pairs": [{"from_id": fg_id, "to_id": eb_id}]},
        ).json()
        assert del_res["deleted_count"] == 1
        assert del_res["categories_preserved"] == 1

        txs = client.get("/api/transactions").json()["items"]
        kept = next(t for t in txs if t["id"] == eb_id)
        assert kept["category_name"] == "Courses & Alimentation"

        # Default cross-source view is now 0 duplicates; include_same_source=true shows the same-source pair for optional dismiss
        assert client.get("/api/transactions/duplicates").json()["summary"]["total_groups"] == 0
        dups_after = client.get("/api/transactions/duplicates?include_same_source=true").json()
        assert dups_after["summary"]["total_groups"] == 1
        assert dups_after["groups"][0]["kind"] == "same_amount_review"
        client.post("/api/transactions/duplicates/dismiss", json={"group_keys": [dups_after["groups"][0]["group_key"]]})
        dups_clean = client.get("/api/transactions/duplicates?include_same_source=true").json()
        assert dups_clean["summary"]["total_groups"] == 0
        assert dups_clean["summary"]["ignored_groups"] == 1

        # Test clean reset preserves settings, categories & rules while wiping transactions
        client.post("/api/ai/config", json={"api_key": "AIzaSyKeepMe12345"})
        reset_res = client.post("/api/admin/reset-data", json={"keep_eb_connections": True}).json()
        assert reset_res["reset"] is True
        assert reset_res["deleted"]["transactions"] == 3
        assert client.get("/api/transactions").json()["total"] == 0
        assert client.get("/api/ai/status").json()["configured"] is True
        assert len(client.get("/api/categories").json()) > 0
        assert len(client.get("/api/rules").json()) > 0


def test_recurring_mortgage_cross_source_and_fixed_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.main as main_mod
    from datetime import date, timedelta

    test_db = Database(tmp_path / "mortgage_fixed.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    today = date.today()
    months_ago = lambda n: (today.replace(day=15) - timedelta(days=30 * n)).isoformat()

    with test_db.session() as conn:
        c = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 3000, '2026-01-01T00:00:00Z')"
        )
        acc_id = c.lastrowid
        log_id = conn.execute("SELECT id FROM categories WHERE name = 'Logement & Crédit'").fetchone()["id"]
        inv_id = conn.execute("SELECT id FROM categories WHERE name = 'Épargne & Investissement'").fetchone()["id"]
        gro_id = conn.execute("SELECT id FROM categories WHERE name = 'Courses & Alimentation'").fetchone()["id"]
        sal_id = conn.execute("SELECT id FROM categories WHERE name = 'Salaire & Revenus'").fetchone()["id"]

        rows = [
            # Old Finanzguru mortgage installment at lower tariff (counterparty='ING')
            ("m1", months_ago(5), -2030.63, "ING", "Ing-diba Ag 1111222233 Zinsen 1321,63 Tilgung 709,00", log_id),
            ("m2", months_ago(4), -2030.63, "ING", "Ing-diba Ag 1111222233 Zinsen 1319,63 Tilgung 711,00", log_id),
            # Tariff increase still under Finanzguru
            ("m3", months_ago(3), -2525.42, "ING", "Ing-diba Ag 1111222233 Zinsen 1316,24 Tilgung 1209,18", log_id),
            # Recent Enable Banking installments under account-holder name instead of 'ING'
            ("m4", months_ago(2), -2525.42, "Max Mustermann", "ING-DIBA AG 1111222233 ZINSEN 1312,83 TILGUNG 1212,59", log_id),
            ("m5", months_ago(1), -2525.42, "Max Mustermann", "ING-DIBA AG 1111222233 ZINSEN 1309,41 TILGUNG 1216,01", log_id),
            # Separate ING ETF Sparplan (must NOT merge into mortgage!)
            ("e1", months_ago(2), -300.00, "ING", "Sparplan ISIN IE00B4L5Y983", inv_id),
            ("e2", months_ago(1), -300.00, "ING", "Sparplan ISIN IE00B4L5Y983", inv_id),
            # Variable grocery purchase in last month
            ("g1", months_ago(1), -45.20, "Kaufland", "VISA Debit", gro_id),
            # Recurring income across 2 months
            ("s1", months_ago(2), 3500.00, "Employer GmbH", "Lohn/Gehalt", sal_id),
            ("s2", months_ago(1), 3500.00, "Employer GmbH", "Lohn/Gehalt", sal_id),
        ]
        for h, dt, amt, cp, desc, cid in rows:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, ?, ?, 'BOOK', '2026-01-01T00:00:00Z')",
                (acc_id, h, dt, amt, cp, desc, cid),
            )

    with TestClient(main_mod.app) as client:
        ov = client.get("/api/recurring?months=12").json()
        mortgage_props = [p for p in ov["proposals"] if p["match_pattern"] == "ing-diba darlehen"]
        assert len(mortgage_props) == 1
        mp = mortgage_props[0]
        assert mp["occurrences"] == 5
        assert mp["expected_amount"] == 2525.42

        # Confirm the mortgage
        conf = client.post(
            "/api/recurring/confirm",
            json={
                "name": "Crédit maison ING",
                "match_pattern": mp["match_pattern"],
                "frequency": "monthly",
                "expected_amount": mp["expected_amount"],
                "category_id": mp["suggested_category_id"],
                "last_date": mp["last_date"],
                "occurrences": mp["occurrences"],
            },
        ).json()
        rec_id = conf["item"]["id"]

        # Verify ALL 5 mortgage installments (old tariff + new tariff + both counterparties) are marked fixed!
        tx_fixed = client.get("/api/transactions?fixed_filter=fixed&direction=expense").json()
        assert tx_fixed["total"] == 5
        assert all("1111222233" in t["description"] for t in tx_fixed["items"])

        # Verify single-month filter still detects fixed income + fixed mortgage, while variable shows Kaufland + unconfirmed ETF
        last_month = months_ago(1)[:7]
        m_fixed = client.get(f"/api/transactions?period={last_month}&fixed_filter=fixed").json()
        assert m_fixed["total"] == 2  # 1 mortgage + 1 salary
        m_var = client.get(f"/api/transactions?period={last_month}&fixed_filter=variable").json()
        assert m_var["total"] == 2  # Kaufland + unconfirmed ETF

        # Verify PATCH /api/recurring/{id} lets user customize match_pattern (e.g. by contract number)
        patched = client.patch(f"/api/recurring/{rec_id}", json={"match_pattern": "1111222233"}).json()
        assert patched["match_pattern"] == "1111222233"
        tx_fixed_after = client.get("/api/transactions?fixed_filter=fixed&direction=expense").json()
        assert tx_fixed_after["total"] == 5

        # Verify GET /api/transactions/{tx_id} returns full details + fixed info + 404 on unknown
        sample_id = tx_fixed_after["items"][0]["id"]
        detail = client.get(f"/api/transactions/{sample_id}").json()
        assert detail["id"] == sample_id
        assert detail["is_fixed"] is True
        assert detail["recurring_name"] == "Crédit maison ING"
        assert "1111222233" in detail["description"]
        assert detail["account_name"] == "DKB"
        assert "dedup_hash" in detail
        assert client.get("/api/transactions/999999").status_code == 404

        # Verify /api/analytics computes per-bar fixed_total for both income & expenses and orders fixed segments first
        an = client.get("/api/analytics?period=12m&mode=category").json()
        last_exp_bar = next(b for b in an["expenses"]["bars"] if b["month"] == last_month)
        last_inc_bar = next(b for b in an["income"]["bars"] if b["month"] == last_month)
        assert last_exp_bar["fixed_total"] == 2525.42
        assert last_exp_bar["segments"][0]["is_fixed"] is True
        assert last_inc_bar["fixed_total"] == 3500.0
        assert last_inc_bar["segments"][0]["is_fixed"] is True


def test_smart_future_categorization_sign_history_and_amazon(tmp_path: Path):
    from app.importers.amazon_csv import suggest_amazon_category
    from app.services.categorizer import CategorizerService

    test_db = Database(tmp_path / "smart_cat.db")
    test_db.init_db()

    with test_db.session() as conn:
        # Add clean custom taxonomy categories
        extra_cats = [
            ("Drogerie & Hygiène", "expense", "#ec4899"),
            ("Enfants & Scolarité", "expense", "#0ea5e9"),
            ("Tech, Télécom & Logiciels", "expense", "#3b82f6"),
            ("Bricolage, Jardin & Maison", "expense", "#a855f7"),
            ("Auto & Transports", "expense", "#eab308"),
            ("Vêtements & Mode", "expense", "#d946ef"),
            ("Restaurants & Sorties", "expense", "#fb7185"),
            ("Shopping & Divers", "expense", "#fb923c"),
            ("Salaire", "income", "#10b981"),
            ("Allocations & Famille", "income", "#34d399"),
            ("Dividendes & Intérêts", "income", "#84cc16"),
            ("Remboursements & Retours", "income", "#38bdf8"),
        ]
        for name, kind, color in extra_cats:
            conn.execute(
                "INSERT OR IGNORE INTO categories (name, kind, color, icon) VALUES (?, ?, ?, 'tag')",
                (name, kind, color),
            )
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        c = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 1000, '2026-01-01T00:00:00Z')"
        )
        acc_id = c.lastrowid

        # Seed categorized history: 1 manual restaurant, 2 DM drogerie, 2 Zalando expenses
        seed_txs = [
            ("h1", -28.0, "Bistro Soleil", "VISA Debit", cats["Restaurants & Sorties"]),
            ("h2", -19.5, "DM.DROGERIE.SAGT.DANKE/Augsburg", "VISA Debit", cats["Drogerie & Hygiène"]),
            ("h3", -24.0, "DM.DROGERIE.SAGT.DANKE/Augsburg", "VISA Debit", cats["Drogerie & Hygiène"]),
            ("h4", -75.0, "Zalando", "VISA Debit", cats["Vêtements & Mode"]),
            ("h5", -42.0, "Amazon", "ORDER", cats["Enfants & Scolarité"]),
        ]
        for dh, amt, cp, desc, cid in seed_txs:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, '2026-11-01', ?, 'EUR', ?, ?, ?, 'BOOK', '2026-11-01T00:00:00Z')",
                (acc_id, dh, amt, cp, desc, cid),
            )
        # Add an explicit expense rule for Zalando
        conn.execute(
            "INSERT INTO categorization_rules (name, pattern, match_field, category_id, priority, is_regex, enabled) "
            "VALUES ('Mode Zalando', 'Zalando', 'counterparty', ?, 5, 0, 1)",
            (cats["Vêtements & Mode"],),
        )

    cat_svc = CategorizerService(test_db)

    # 1. Sign-aware structural signatures
    assert cat_svc.match_category_id("Max Mustermann", "ING-DIBA AG 999 ZINSEN 1200 TILGUNG 1300", -2500.0) == cats["Logement & Crédit"]
    assert cat_svc.match_category_id("ING", "Sparplan ISIN IE00BM67HT60", -300.0) == cats["Épargne & Investissement"]
    assert cat_svc.match_category_id("Employer", "Lohn/Gehalt 12/2026", 4200.0) == cats["Salaire"]
    assert cat_svc.match_category_id("Bundesagentur fuer Arbeit", "Kindergeld", 500.0) == cats["Allocations & Famille"]
    assert cat_svc.match_category_id("Societe Generale", "Paiement de dividende", 320.0) == cats["Dividendes & Intérêts"]

    # 2. Sign-aware refund safeguard: positive Zalando credit -> Remboursements & Retours (NOT Vêtements & Mode!)
    assert cat_svc.match_category_id("Zalando", "Zalando Payments DE", -60.0) == cats["Vêtements & Mode"]
    assert cat_svc.match_category_id("Zalando", "Zalando Payments DE", +60.0) == cats["Remboursements & Retours"]

    # 3. Continuous 1-shot manual learning & cross-city brand normalization
    assert cat_svc.match_category_id("Bistro Soleil", "VISA Debit", -34.0) == cats["Restaurants & Sorties"]
    assert cat_svc.match_category_id("DM.DROGERIE.SAGT.DANKE/Muenchen", "VISA Debit", -16.0) == cats["Drogerie & Hygiène"]
    # Generic aggregator Amazon must NOT auto-learn Enfants from 1 past order
    assert cat_svc.match_category_id("Amazon", "AMZN Mktp DE", -20.0) == cats["Non catégorisé"]

    # 4. Dynamic Amazon product hints resolve to new taxonomy
    assert suggest_amazon_category(["RasTech Raspberry Pi 5 Starter Kit"], cats) == "Tech, Télécom & Logiciels"
    assert suggest_amazon_category(["PLAYMOBIL My Life Fussball"], cats) == "Enfants & Scolarité"
    assert suggest_amazon_category(["Castrol MAGNATEC 0W-30 Motoröl"], cats) == "Auto & Transports"
    assert suggest_amazon_category(["COMPO Rasendünger 12 kg"], cats) == "Bricolage, Jardin & Maison"
    assert suggest_amazon_category(["Clinique High Impact Mascara"], cats) == "Drogerie & Hygiène"

    # 5. SAFETY: recategorize_all(only_uncategorized=False) MUST NEVER decategorize an already-categorized tx (like Amazon)!
    #    And apply_single_rule MUST ONLY touch transactions matching that single rule!
    with test_db.session() as conn:
        c_pf = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'pf1', '2026-11-10', -45.0, 'EUR', 'PLAYMOBIL FunPark', 'Tickets', ?, 'BOOK', '2026-11-10T00:00:00Z')",
            (acc_id, cats["Non catégorisé"]),
        )
        pf_id = c_pf.lastrowid
        r_cur = conn.execute(
            "INSERT INTO categorization_rules (name, pattern, match_field, category_id, priority, is_regex, enabled) "
            "VALUES ('Auto: PLAYMOBIL FunPark', 'PLAYMOBIL FunPark', 'counterparty', ?, 15, 0, 1)",
            (cats["Restaurants & Sorties"],),
        )
        pf_rule_id = r_cur.lastrowid

    # Apply ONLY the single rule -> only PLAYMOBIL FunPark changes, Amazon stays Enfants & Scolarité!
    changed_single = cat_svc.apply_single_rule(pf_rule_id)
    assert changed_single == 1
    assert cat_svc.recategorize_all(only_uncategorized=False) == 0
    with test_db.session() as conn:
        amz_cat = conn.execute("SELECT category_id FROM transactions WHERE dedup_hash = 'h5'").fetchone()["category_id"]
        pf_cat = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (pf_id,)).fetchone()["category_id"]
    assert amz_cat == cats["Enfants & Scolarité"]
    assert pf_cat == cats["Restaurants & Sorties"]


def test_ing_depot_csv_importer_and_reimport(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.main as main_mod
    from app.config import settings

    sample_csv = (
        "Depotübersicht vom 19.12.2026 12:18\n"
        "Kunde;Max Mustermann\n"
        "\n"
        "Depotnummer;1234567890\n"
        "\n"
        "ISIN;Wertpapiername;Stück/Nominale;Einheitskennzeichen;Einstandskurs;Währung;"
        "Einstandswert;Währung;Bewertungskurs;Währung;Zeit;Handelsplatz;Kurswert;Währung;"
        "Gewinn/Verlust;Währung;Gewinn/Verlust (%)\n"
        "IE00B4L5Y983;iShares Core MSCI World UCITS ETF;100,5;Stück;80,00;EUR;8.040,00;EUR;100,00;EUR;19.12.2026 11:00;Xetra;10.050,00;EUR;2.010,00;EUR;25,00\n"
        "IE00BM67HT60;Xtrackers MSCI World Info Tech;20,25;Stück;50,00;EUR;1.012,50;EUR;60,00;EUR;19.12.2026 11:00;Xetra;1.215,00;EUR;202,50;EUR;20,00\n"
        ";Gesamtsumme;;;;;;;;;;;11.265,00;EUR;2.212,50;EUR;\n"
    ).encode("cp1252")

    test_db = Database(tmp_path / "ing_depot.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(settings, "imports_dir", tmp_path / "imports")
    (tmp_path / "imports").mkdir()

    with TestClient(main_mod.app) as client:
        acc = client.post(
            "/api/accounts",
            json={"name": "ING Direkt-Depot", "institution": "ING", "account_type": "investment"},
        ).json()
        acc_id = acc["id"]

        r1 = client.post(
            "/api/imports/ing-depot-csv",
            data={"account_id": str(acc_id)},
            files={"file": ("Depotuebersicht.csv", sample_csv, "text/csv")},
        )
        assert r1.status_code == 200
        body = r1.json()
        assert body["imported"] == 2
        assert body["snapshot_date"] == "2026-12-19"

        port = client.get("/api/investments/portfolio").json()
        assert port["total_cost"] == 9052.5
        assert port["total_value"] == 11265.0
        assert port["total_pnl"] == 2212.5
        assert len(port["holdings"]) == 2

        # Re-importing an updated snapshot replaces prior snapshot cleanly (no doubled shares!)
        updated_csv = sample_csv.decode("cp1252").replace("100,5;Stück;80,00;EUR;8.040,00", "110,5;Stück;82,00;EUR;9.061,00").encode("cp1252")
        r2 = client.post(
            "/api/imports/ing-depot-csv",
            data={"account_id": str(acc_id)},
            files={"file": ("Depotuebersicht_new.csv", updated_csv, "text/csv")},
        )
        assert r2.status_code == 200
        assert r2.json()["replaced"] == 2
        assert r2.json()["imported"] == 2
        port2 = client.get("/api/investments/portfolio").json()
        msci = next(h for h in port2["holdings"] if h["isin"] == "IE00B4L5Y983")
        assert msci["quantity"] == 110.5
        assert msci["market_value"] == 11050.0

        # Auto-routing by Depotnummer stored in account's iban field (without passing account_id)
        child_acc = client.post(
            "/api/accounts",
            json={"name": "ING Enfant", "institution": "ING", "account_type": "investment", "iban": "9876543210"},
        ).json()
        child_csv = (
            "Depotübersicht vom 19.12.2026 12:20\n"
            "Kunde;Junior Mustermann\n"
            "Depotnummer;9876543210\n\n"
            "ISIN;Wertpapiername;Stück/Nominale;Einheitskennzeichen;Einstandskurs;Währung;"
            "Einstandswert;Währung;Bewertungskurs;Währung;Zeit;Handelsplatz;Kurswert;Währung;"
            "Gewinn/Verlust;Währung;Gewinn/Verlust (%)\n"
            "IE00BK5BQT80;Vanguard FTSE All-World UCITS ETF;15;Stück;100,00;EUR;1.500,00;EUR;120,00;EUR;19.12.2026 11:00;Xetra;1.800,00;EUR;300,00;EUR;20,00\n"
        ).encode("utf-8")
        r_auto = client.post(
            "/api/imports/ing-depot-csv",
            files={"file": ("Depot_enfant.csv", child_csv, "text/csv")},
        )
        assert r_auto.status_code == 200
        assert r_auto.json()["account_id"] == child_acc["id"]
        assert r_auto.json()["account_name"] == "ING Enfant"
        child_port = client.get(f"/api/investments/portfolio?account_id={child_acc['id']}").json()
        assert child_port["total_value"] == 1800.0

        # Test price history backfill & /api/investments/history endpoint
        from app.services.market_prices import MarketPriceService
        from datetime import date, timedelta

        today = date.today()
        fake_hist = [
            ((today - timedelta(days=90)).isoformat(), 90.0),
            ((today - timedelta(days=45)).isoformat(), 105.0),
            (today.isoformat(), 120.0),
        ]
        monkeypatch.setattr(MarketPriceService, "resolve_ticker_from_isin", lambda self, isin: f"{isin}.DE")
        monkeypatch.setattr(MarketPriceService, "fetch_price_history", lambda self, ticker, range_str="5y", interval="1d": (fake_hist, "EUR"))

        ref = client.post("/api/investments/prices/refresh?full_history=true").json()
        assert ref["status"] == "success"
        assert ref["history_points"] >= 6

        hist_child = client.get(f"/api/investments/history?period=1y&account_id={child_acc['id']}").json()
        assert len(hist_child["series"]) == 1
        s0 = hist_child["series"][0]
        assert s0["isin"] == "IE00BK5BQT80"
        assert s0["avg_cost"] == 100.0
        assert s0["cost_basis"] == 1500.0
        assert s0["start_value"] == 1350.0
        assert s0["end_value"] == 1800.0
        assert len(s0["points"]) >= 3
        assert s0["period_return_pct"] == 33.33
        pw_child = hist_child["portfolio_weighted"]
        assert pw_child["total_cost_basis"] == 1500.0
        assert pw_child["start_value"] == 1350.0
        assert pw_child["end_value"] == 1800.0
        assert pw_child["period_diff_eur"] == 450.0
        assert pw_child["period_return_pct"] == 33.33

        # Full portfolio across all 3 holdings: verify weighted sum equals sum(qty * price)
        hist_all = client.get("/api/investments/history?period=1y").json()
        assert len(hist_all["series"]) == 3
        pw_all = hist_all["portfolio_weighted"]
        # 110.5 + 20.25 + 15 = 145.75 total shares, all at 120€ on last day -> 17490.0€
        assert pw_all["end_value"] == pytest.approx(145.75 * 120.0, rel=1e-4)
        assert pw_all["total_cost_basis"] == pytest.approx(9061.0 + 1012.5 + 1500.0, rel=1e-4)
        last_pt = pw_all["points"][-1]
        assert sum(last_pt["values"].values()) == pytest.approx(last_pt["total_value"], rel=1e-4)


def test_enable_banking_incremental_sync_and_rate_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.connectors.enable_banking import EnableBankingConnector, EnableBankingRateLimitError

    test_db = Database(tmp_path / "eb_rl.db")
    test_db.init_db()
    with test_db.session() as conn:
        c = conn.execute(
            "INSERT INTO bank_connections (provider, aspsp_name, aspsp_country, session_id, status, created_at, updated_at) "
            "VALUES ('enable_banking', 'DKB', 'DE', 'sess1', 'active', '2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
        )
        conn_id = c.lastrowid
        a1 = conn.execute(
            "INSERT INTO accounts (connection_id, external_id, name, institution, account_type, currency, balance, created_at) "
            "VALUES (?, 'eb:uid1', 'DKB Perso', 'DKB', 'checking', 'EUR', 100, '2026-12-01T00:00:00Z')",
            (conn_id,),
        ).lastrowid
        conn.execute(
            "INSERT INTO accounts (connection_id, external_id, name, institution, account_type, currency, balance, created_at) "
            "VALUES (?, 'eb:uid2', 'DKB Commun', 'DKB', 'checking', 'EUR', 200, '2026-12-01T00:00:00Z')",
            (conn_id,),
        )
        conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, created_at) "
            "VALUES (?, 'eb-ext-1', 'h-eb-1', '2026-12-15', -10.0, 'EUR', 'Edeka', 'POS', 'BOOK', '2026-12-15T10:00:00Z')",
            (a1,),
        )

    eb = EnableBankingConnector(test_db)
    # 1. Incremental date_from uses latest EB tx - 7 days instead of full 90-day fallback
    assert eb._compute_account_date_from(a1, "2026-09-20") == "2026-12-08"
    assert eb._compute_account_date_from(a1, "2026-09-20", force_full=True) == "2026-09-20"

    # 2. HTTP 429 on first account skips sibling account under the same consent and returns clean warning
    called_paths: list[str] = []

    def fake_request(self, method, path, params=None, json_body=None, extra_headers=None):
        called_paths.append(path)
        assert extra_headers and extra_headers.get("Psu-Ip-Address") == "203.0.113.5"
        raise EnableBankingRateLimitError("Quota quotidien DSP2 atteint auprès de la banque.")

    monkeypatch.setattr(EnableBankingConnector, "_request", fake_request)
    res = eb.sync_all(psu_ip="203.0.113.5", psu_user_agent="Mozilla/5.0")
    assert res["status"] == "warning"
    assert len(called_paths) == 1  # Stopped after uid1; didn't waste calls on uid2
    assert "Quota quotidien DSP2" in res["message"]


def test_market_prices_gbp_subunit_fx_and_auto_heal_ticker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from app.services.market_prices import MarketPriceService, _normalize_subunit_currency

    assert _normalize_subunit_currency("GBp") == ("GBP", 100.0)
    assert _normalize_subunit_currency("GBX") == ("GBP", 100.0)
    assert _normalize_subunit_currency("GBP") == ("GBP", 1.0)
    assert _normalize_subunit_currency("EUR") == ("EUR", 1.0)

    # FX conversion helper
    converted = MarketPriceService._apply_fx_to_points(
        [("2026-01-02", 90.0), ("2026-01-05", 92.0)],
        [("2026-01-01", 1.18), ("2026-01-04", 1.20)],
    )
    assert converted == [("2026-01-02", 106.2), ("2026-01-05", 110.4)]

    # Auto-healing stale .L ticker + corrupted GBp price_history (>10x scale anomaly)
    test_db = Database(tmp_path / "heal_prices.db")
    test_db.init_db()
    with test_db.session() as conn:
        sid = conn.execute(
            "INSERT INTO securities (isin, ticker, name, asset_class, currency, last_price, last_price_date) "
            "VALUES ('IE00B6R52259', 'SSAC.L', 'iShares MSCI ACWI', 'ETF', 'EUR', 108.66, '2026-12-19')"
        ).lastrowid
        conn.executemany(
            "INSERT INTO price_history (security_id, price_date, close_price, currency) VALUES (?, ?, ?, ?)",
            [
                (sid, "2026-12-16", 8950.0, "GBP"),
                (sid, "2026-12-17", 9010.0, "GBP"),
                (sid, "2026-12-18", 9067.0, "GBP"),
                (sid, "2026-12-19", 108.66, "EUR"),
            ],
        )

    svc = MarketPriceService(test_db)
    monkeypatch.setattr(MarketPriceService, "resolve_ticker_from_isin", lambda self, isin: "IUSQ.DE")
    monkeypatch.setattr(
        MarketPriceService,
        "fetch_price_history",
        lambda self, ticker, range_str="5y", interval="1d": (
            [("2026-12-16", 106.5), ("2026-12-17", 107.4), ("2026-12-18", 108.48)],
            "EUR",
        ),
    )

    res = svc.refresh_all_prices(full_history=False)
    assert res["status"] == "success"
    with test_db.session() as conn:
        sec = conn.execute("SELECT ticker, last_price, currency FROM securities WHERE id = ?", (sid,)).fetchone()
        assert sec["ticker"] == "IUSQ.DE"
        assert sec["currency"] == "EUR"
        assert sec["last_price"] == 108.48
        rows = conn.execute(
            "SELECT price_date, close_price, currency FROM price_history WHERE security_id = ? ORDER BY price_date",
            (sid,),
        ).fetchall()
        assert len(rows) == 3
        assert all(r["currency"] == "EUR" and r["close_price"] < 200 for r in rows)


def test_real_estate_assets_and_net_worth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.main as main_mod

    test_db = Database(tmp_path / "re_test.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with TestClient(main_mod.app) as client:
        # Create a real estate property and verify dashboard net_worth includes it
        created = client.post(
            "/api/real-estate",
            json={
                "name": "Maison principale",
                "purchase_price": 500000,
                "estimated_value": 520000,
                "purchase_date": "2026-01-15",
                "notes": "Estimation initiale",
            },
        )
        assert created.status_code == 200
        prop = created.json()
        assert prop["estimated_value"] == 520000.0
        assert prop["purchase_price"] == 500000.0

        # Add a mortgage loan so net_worth = real_estate - remaining_loan
        loan = client.post(
            "/api/loans",
            json={
                "name": "Prêt Immo",
                "institution": "ING",
                "initial_principal": 400000,
                "annual_interest_rate": 3.5,
                "monthly_payment": 2000,
                "start_date": "2026-12-01",
            },
        )
        assert loan.status_code == 200

        dash = client.get("/api/dashboard").json()
        assert dash["summary"]["real_estate_total"] == 520000.0
        assert dash["summary"]["loans_total"] == 400000.0
        assert dash["summary"]["net_worth"] == 120000.0
        assert len(dash["real_estate"]) == 1
        assert "cash_forecast" in dash
        assert "projected_month_end_cash" in dash["cash_forecast"]
        assert dash["snapshots"][-1]["real_estate_total"] == 520000.0

        # Re-evaluate property upward
        patched = client.patch(
            f"/api/real-estate/{prop['id']}",
            json={"estimated_value": 540000, "notes": "ImmoScout24"},
        ).json()
        assert patched["estimated_value"] == 540000.0
        assert patched["notes"] == "ImmoScout24"
        dash2 = client.get("/api/dashboard").json()
        assert dash2["summary"]["net_worth"] == 140000.0

        # Delete property
        assert client.delete(f"/api/real-estate/{prop['id']}").status_code == 200
        assert client.get("/api/real-estate").json() == []


def test_loan_simulation_and_ecb_interest_rates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.main as main_mod
    from app.services.interest_rates import InterestRateService, _parse_ecb_csv

    test_db = Database(tmp_path / "sim_rates.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    # 1. Verify ECB CSV parsing (monthly & daily aggregated to monthly)
    sample_ecb = (
        "KEY,TIME_PERIOD,OBS_VALUE\n"
        "MIR.M.DE,2026-05,3.70\n"
        "MIR.M.DE,2026-06,3.85\n"
        "MIR.M.DE,2026-10,4.03\n"
    )
    parsed = _parse_ecb_csv(sample_ecb)
    assert parsed == [
        {"month": "2026-05", "value": 3.7},
        {"month": "2026-06", "value": 3.85},
        {"month": "2026-10", "value": 4.03},
    ]

    with TestClient(main_mod.app) as client:
        loan = client.post(
            "/api/loans",
            json={
                "name": "Test Baufinanzierung",
                "institution": "ING",
                "initial_principal": 475000,
                "annual_interest_rate": 3.38,
                "monthly_payment": 2525.42,
                "start_date": "2026-02-28",
                "fixed_rate_end_date": "2035-12-30",
            },
        ).json()

        # 2. Annual Sondertilgung with cap enforcement (request 30k, capped at 21k)
        sim = client.post(
            f"/api/loans/{loan['id']}/simulate",
            json={
                "annual_sondertilgung": 30000,
                "max_annual_sondertilgung": 21000,
                "one_time_sondertilgung": 5000,
                "post_fixed_rate": 4.5,
            },
        ).json()
        assert sim["params"]["was_capped"] is True
        assert sim["params"]["annual_sondertilgung"] == 21000.0
        assert sim["comparison"]["interest_saved"] > 50000
        assert sim["comparison"]["months_saved"] > 60
        assert sim["comparison"]["equivalent_gross_savings_pct"] == 4.59
        assert sim["comparison"]["refinance_rate_impact_eur"] > 0
        assert sim["baseline"]["balance_at_fixed_end"] > sim["simulated"]["balance_at_fixed_end"]

        # 3. Mock ECB fetch and verify caching via /api/market-rates/refresh and /api/market-rates
        monkeypatch.setattr(
            InterestRateService,
            "_fetch_one",
            lambda self, key, url, agg=False: (key, [{"month": "2026-04", "value": 3.7}, {"month": "2026-10", "value": 4.03}]),
        )
        ref = client.post("/api/market-rates/refresh").json()
        assert ref["updated_series_count"] == 3
        assert len(ref["series"]) == 3
        cached = client.get("/api/market-rates").json()
        assert cached["series"][0]["latest"] == 4.03
        assert cached["series"][0]["direction"] == "rising"


def test_transaction_detail_sender_and_recipient_accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import json as _json
    import app.main as main_mod

    test_db = Database(tmp_path / "tx_cp_acc.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        a1 = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, created_at) "
            "VALUES ('DKB Perso', 'DKB', 'checking', 'DE89370400440532013000', 'EUR', 1000, '2026-12-01T00:00:00Z')"
        ).lastrowid
        a2 = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, created_at) "
            "VALUES ('DKB Commun', 'DKB', 'checking', 'DE44500105175407324931', 'EUR', 2000, '2026-12-01T00:00:00Z')"
        ).lastrowid

        # 1. Expense via Enable Banking with creditor_account IBAN & BIC
        tx_exp = conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, raw_json, created_at) "
            "VALUES (?, 'eb1', 'h1', '2026-12-10', -150.0, 'EUR', 'E.ON Energie', 'Strom', 'BOOK', ?, '2026-12-10T00:00:00Z')",
            (
                a1,
                _json.dumps({
                    "creditor": {"name": "E.ON Energie"},
                    "creditor_account": {"iban": "DE12500105170648489890"},
                    "creditor_agent": {"bic_fi": "BYLADEM1001"},
                }),
            ),
        ).lastrowid

        # 2. Income via Enable Banking from own sibling account (matched by IBAN)
        tx_inc = conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, raw_json, created_at) "
            "VALUES (?, 'eb2', 'h2', '2026-12-11', 500.0, 'EUR', 'DKB Commun', 'Virement', 'BOOK', ?, '2026-12-11T00:00:00Z')",
            (
                a1,
                _json.dumps({
                    "debtor": {"name": "Max Mustermann"},
                    "debtor_account": {"iban": "DE44500105175407324931"},
                }),
            ),
        ).lastrowid

        # 3. Internal transfer without IBAN in raw_json -> matched via opposite amount on sibling account
        tx_out = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, raw_json, created_at) "
            "VALUES (?, 'h3', '2026-12-12', -800.0, 'EUR', 'Umbuchung', 'Hausgeld', 'BOOK', '{\"source\":\"finanzguru_xlsx\"}', '2026-12-12T00:00:00Z')",
            (a1,),
        ).lastrowid
        conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, raw_json, created_at) "
            "VALUES (?, 'h4', '2026-12-12', 800.0, 'EUR', 'Umbuchung', 'Hausgeld', 'BOOK', '{\"source\":\"finanzguru_xlsx\"}', '2026-12-12T00:00:00Z')",
            (a2,),
        )

    with TestClient(main_mod.app) as client:
        d1 = client.get(f"/api/transactions/{tx_exp}").json()
        assert d1["counterparty_account"]["role"] == "recipient"
        assert d1["counterparty_account"]["iban"] == "DE12500105170648489890"
        assert d1["counterparty_account"]["bic"] == "BYLADEM1001"

        d2 = client.get(f"/api/transactions/{tx_inc}").json()
        assert d2["counterparty_account"]["role"] == "sender"
        assert d2["counterparty_account"]["matched_account_name"] == "DKB Commun"
        assert d2["counterparty_account"]["iban"] == "DE44500105175407324931"

        d3 = client.get(f"/api/transactions/{tx_out}").json()
        assert d3["counterparty_account"]["role"] == "recipient"
        assert d3["counterparty_account"]["matched_account_name"] == "DKB Commun"
        assert d3["counterparty_account"]["iban"] == "DE44500105175407324931"


def test_loan_bank_transaction_detection_and_reconciliation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import json as _json
    import app.main as main_mod

    test_db = Database(tmp_path / "loan_detect.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        dkb_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, created_at) "
            "VALUES ('DKB Commun', 'DKB', 'checking', 'DE89370400440532013000', 'EUR', 3000, '2026-01-01T00:00:00Z')"
        ).lastrowid

        # Realistic mix: older Finanzguru rows (no IBAN) + recent Enable Banking row (with creditor_account IBAN) + ETF noise
        txs = [
            # Intercalary interest only (no Tilgung)
            ("t0", "2026-02-27", -1070.33, "ING", "ING-DIBA AG 1111222233 27.02.2026 ZINSEN 1.070,33", None),
            # 5 monthly installments at 2030.63 (Finanzguru, no IBAN)
            ("t1", "2026-03-30", -2030.63, "ING", "ING-DIBA AG 1111222233 30.03.2026 ZINSEN 1.337,92 TILGUNG 692,71", None),
            ("t2", "2026-04-30", -2030.63, "ING", "ING-DIBA AG 1111222233 30.04.2026 ZINSEN 1.335,97 TILGUNG 694,66", None),
            ("t3", "2026-05-29", -2030.63, "ING", "ING-DIBA AG 1111222233 29.05.2026 ZINSEN 1.334,01 TILGUNG 696,62", None),
            # Sondertilgung 3000€
            ("t4", "2026-06-08", -3000.00, "ING", "ING-DIBA AG 1111222233 Sondertilgung", None),
            ("t5", "2026-06-30", -2030.63, "ING", "ING-DIBA AG 1111222233 30.06.2026 ZINSEN 1.332,05 TILGUNG 698,58", None),
            ("t6", "2026-07-30", -2030.63, "ING", "ING-DIBA AG 1111222233 30.07.2026 ZINSEN 1.321,63 TILGUNG 709,00", None),
            # Rate increase to 2525.42 (recent EB row with loan IBAN -> auto-discovers 1111222233!)
            (
                "t7",
                "2026-08-28",
                -2525.42,
                "Max Mustermann",
                "ING-DIBA AG 1111222233 28.08.2026 ZINSEN 1.319,63 TILGUNG 1.205,79",
                _json.dumps({"creditor_account": {"iban": "DE44500105175407324931"}}),
            ),
            # Unrelated ING ETF Sparplan (must be ignored!)
            ("t_etf", "2026-08-01", -300.00, "ING", "Sparplan ISIN IE00B4L5Y983 Direkt-Depot", None),
        ]
        for h, dt, amt, cp, desc, raw in txs:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, raw_json, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, ?, 'BOOK', ?, '2026-01-01T00:00:00Z')",
                (dkb_id, h, dt, amt, cp, desc, raw),
            )

    with TestClient(main_mod.app) as client:
        loan = client.post(
            "/api/loans",
            json={
                "name": "ING Baufinanzierung",
                "institution": "ING",
                "initial_principal": 475000,
                "annual_interest_rate": 3.38,
                "monthly_payment": 2030.63,
                "start_date": "2026-02-28",
                "fixed_rate_end_date": "2035-12-30",
                "loan_iban": "DE44500105175407324931",
                "match_keyword": "",
            },
        ).json()

        # Bank-first loan engine: computed KPIs MUST immediately match bank transactions with ZERO diff and ZERO manual events!
        assert loan["computed"]["source"] == "bank"
        assert loan["computed"]["current_balance"] == pytest.approx(467302.64, rel=1e-5)
        assert loan["computed"]["principal_paid_to_date"] == pytest.approx(7697.36, rel=1e-5)
        assert loan["computed"]["sondertilgung_to_date"] == pytest.approx(3000.0, rel=1e-5)
        assert loan["computed"]["monthly_payment"] == pytest.approx(2525.42, rel=1e-5)

        det = client.get(f"/api/loans/{loan['id']}/detect-transactions").json()
        assert det["discovered_contracts"] == ["1111222233"]
        rec = det["reconciliation"]
        assert rec["matched_count"] == 8  # All 8 loan rows, 0 ETF Sparplan!
        assert rec["interest_only_count"] == 1
        assert rec["installments_count"] == 6
        assert rec["sondertilgungen_count"] == 1
        assert rec["real_principal_paid"] == pytest.approx(7697.36, rel=1e-5)
        assert rec["real_remaining_balance"] == pytest.approx(467302.64, rel=1e-5)
        assert rec["computed_remaining_balance"] == pytest.approx(467302.64, rel=1e-5)
        assert rec["diff_eur"] == 0.0
        assert det["proposed_events"] == []

        # Running remaining_balance per executed transaction for interactive chart plotting
        mt = det["matched_transactions"]
        assert mt[0]["remaining_balance"] == pytest.approx(475000.0, rel=1e-5)
        assert mt[1]["remaining_balance"] == pytest.approx(474307.29, rel=1e-5)
        assert mt[-1]["remaining_balance"] == pytest.approx(467302.64, rel=1e-5)

        # Simulation endpoint starts from exact bank balance
        sim = client.post(f"/api/loans/{loan['id']}/simulate", json={"annual_sondertilgung": 5000}).json()
        assert sim["baseline"]["current_balance"] == pytest.approx(467302.64, rel=1e-5)
        assert "past_payments" in sim["baseline"]
        assert isinstance(sim["baseline"]["past_payments"], list)

        # Adding a new bank Sondertilgung transaction MUST immediately reduce top KPI & linked account balance
        with test_db.session() as conn:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, raw_json, created_at) "
                "VALUES (?, 't8_st', '2026-12-18', -5000.00, 'EUR', 'ING', 'ING-DIBA AG 1111222233 Sondertilgung', 'BOOK', ?, '2026-12-18T00:00:00Z')",
                (dkb_id, _json.dumps({"creditor_account": {"iban": "DE44500105175407324931"}})),
            )

        loans_after = client.get("/api/loans").json()
        la = next(l for l in loans_after if l["id"] == loan["id"])
        assert la["computed"]["current_balance"] == pytest.approx(462302.64, rel=1e-5)
        assert la["matched_transactions"][-1]["remaining_balance"] == pytest.approx(462302.64, rel=1e-5)
        assert la["computed"]["sondertilgung_to_date"] == pytest.approx(8000.0, rel=1e-5)
        accs = client.get("/api/accounts").json()
        loan_acc = next(a for a in accs if a["id"] == la["account_id"])
        assert loan_acc["balance"] == pytest.approx(-462302.64, rel=1e-5)

        # Saved multi-scenarios: grey baseline (no future ST, constant monthly payment) + persisted curves
        sc0 = client.get(f"/api/loans/{loan['id']}/scenarios").json()
        assert sc0["baseline"]["current_balance"] == pytest.approx(462302.64, rel=1e-5)
        assert sc0["current_monthly_payment"] == pytest.approx(2525.42, rel=1e-5)
        assert sc0["scenarios"] == []

        # Create Scenario 1: annual Sondertilgung 5000€/an
        sc1_res = client.post(
            f"/api/loans/{loan['id']}/scenarios",
            json={"name": "ST 5 000 €/an", "annual_sondertilgung": 5000, "color": "#10b981"},
        )
        assert sc1_res.status_code == 200
        sc1_body = sc1_res.json()
        assert len(sc1_body["scenarios"]) == 1
        s1 = sc1_body["scenarios"][0]
        assert s1["name"] == "ST 5 000 €/an"
        assert s1["comparison"]["interest_saved"] > 10000
        assert s1["comparison"]["months_saved"] > 24

        # Create Scenario 2: higher monthly payment from next installment + annual ST 10 000€/an
        sc2_res = client.post(
            f"/api/loans/{loan['id']}/scenarios",
            json={"name": "Boost 3 000 € + ST 10k", "annual_sondertilgung": 10000, "new_monthly_payment": 3000.0},
        )
        assert sc2_res.status_code == 200
        sc2_body = sc2_res.json()
        assert len(sc2_body["scenarios"]) == 2
        s2 = sc2_body["scenarios"][1]
        assert s2["color"] != s1["color"]  # Distinct auto-assigned palette color
        # Next installment immediately reflects 3000€ payment!
        assert s2["simulated"]["next_payments"][0]["payment"] == pytest.approx(3000.0, abs=0.01)
        assert s2["comparison"]["interest_saved"] > s1["comparison"]["interest_saved"]
        assert s2["comparison"]["months_saved"] > s1["comparison"]["months_saved"]

        # Verify persistence across GET, visibility toggle & update via PATCH, and deletion via DELETE
        reloaded = client.get(f"/api/loans/{loan['id']}/scenarios").json()
        assert len(reloaded["scenarios"]) == 2

        patched = client.patch(
            f"/api/loans/scenarios/{s1['id']}",
            json={"is_visible": False, "annual_sondertilgung": 7500},
        ).json()
        p_s1 = next(x for x in patched["scenarios"] if x["id"] == s1["id"])
        assert p_s1["is_visible"] is False
        assert p_s1["params"]["annual_sondertilgung"] == 7500.0

        deleted = client.delete(f"/api/loans/scenarios/{s1['id']}").json()
        assert len(deleted["scenarios"]) == 1
        assert deleted["scenarios"][0]["id"] == s2["id"]


def test_transactions_date_range_and_multi_category_filter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import app.main as main_mod

    test_db = Database(tmp_path / "tx_filters.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 1000, '2026-01-01T00:00:00Z')"
        ).lastrowid
        rows = [
            ("f1", "2026-09-15", -50.0, "Rewe", cats["Courses & Alimentation"]),
            ("f2", "2026-10-05", -35.0, "Bistro", cats["Restaurants & Sorties"]),
            ("f3", "2026-10-20", -80.0, "DB", cats["Transports & Mobilité"]),
            ("f4", "2026-11-10", -60.0, "Edeka", cats["Courses & Alimentation"]),
        ]
        for h, dt, amt, cp, cid in rows:
            conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, 'Test', ?, 'BOOK', '2026-01-01T00:00:00Z')",
                (acc_id, h, dt, amt, cp, cid),
            )

    with TestClient(main_mod.app) as client:
        # Date range filter (Oct 1 -> Oct 31)
        r_dates = client.get("/api/transactions?date_from=2026-10-01&date_to=2026-10-31").json()
        assert r_dates["total"] == 2
        assert {it["counterparty"] for it in r_dates["items"]} == {"Bistro", "DB"}

        # Multi-category filter (Courses + Restaurants)
        c1 = cats["Courses & Alimentation"]
        c2 = cats["Restaurants & Sorties"]
        r_cats = client.get(f"/api/transactions?category_ids={c1},{c2}").json()
        assert r_cats["total"] == 3
        assert {it["counterparty"] for it in r_cats["items"]} == {"Rewe", "Bistro", "Edeka"}

        # Combined date range + multi-category filter
        r_both = client.get(f"/api/transactions?date_from=2026-10-01&date_to=2026-11-30&category_ids={c1},{c2}").json()
        assert r_both["total"] == 2
        assert {it["counterparty"] for it in r_both["items"]} == {"Bistro", "Edeka"}

        # CSV export also respects date_from/date_to & category_ids
        csv_resp = client.get(f"/api/transactions/export.csv?date_from=2026-10-01&date_to=2026-11-30&category_ids={c1},{c2}")
        assert csv_resp.status_code == 200
        assert "Bistro" in csv_resp.text and "Edeka" in csv_resp.text and "Rewe" not in csv_resp.text

        # Analytics endpoint also respects fine date_from/date_to range, 3m preset, and returns history bounds
        an_range = client.get("/api/analytics?date_from=2026-10-01&date_to=2026-10-31&mode=fixed_vs_variable").json()
        assert an_range["months"] == ["2026-10"]
        assert an_range["expenses"]["total"] == 115.0  # Bistro 35 + DB 80
        assert len(an_range["expenses_by_category"]["categories"]) == 2
        assert an_range["bounds"]["min_date"] == "2026-09-15"
        assert an_range["bounds"]["max_date"] == "2026-11-10"

        an_3m = client.get("/api/analytics?period=3m").json()
        assert an_3m["months"] == ["2026-09", "2026-10", "2026-11"]
        assert an_3m["bounds"]["min_date"] == "2026-09-15"
        assert an_3m["bounds"]["max_date"] == "2026-11-10"

        # Hot SQLite backup download returns a valid SQLite3 database with all rows intact
        import sqlite3 as _sqlite3

        bk_resp = client.get("/api/admin/backup.db")
        assert bk_resp.status_code == 200
        assert bk_resp.content.startswith(b"SQLite format 3\x00")
        bk_path = tmp_path / "downloaded_backup.db"
        bk_path.write_bytes(bk_resp.content)
        conn_bk = _sqlite3.connect(str(bk_path))
        try:
            cnt = conn_bk.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            assert cnt == 4
        finally:
            conn_bk.close()


def test_transaction_notes_search_and_bulk_category(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Personal notes persist, are searchable, exported in CSV, and bulk category edit updates multiple rows."""
    import app.main as main_mod

    test_db = Database(tmp_path / "bulk_notes.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 2000, '2026-01-01T00:00:00Z')"
        ).lastrowid
        tx_ids = []
        for idx, cp in enumerate(["Boulangerie A", "Boulangerie B", "Librairie C"], start=1):
            c = conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, 'Achat', ?, 'BOOK', '2026-01-01T00:00:00Z')",
                (acc_id, f"bn{idx}", f"2026-10-0{idx}", -15.0 * idx, cp, cats["Non catégorisé"]),
            )
            tx_ids.append(c.lastrowid)

    with TestClient(main_mod.app) as client:
        # 1. Save a personal note on tx 1 without touching category
        r_note = client.patch(f"/api/transactions/{tx_ids[0]}", json={"notes": "Remboursé note de frais client"})
        assert r_note.status_code == 200
        assert r_note.json()["notes"] == "Remboursé note de frais client"

        # 2. Detail endpoint returns the note
        det = client.get(f"/api/transactions/{tx_ids[0]}").json()
        assert det["notes"] == "Remboursé note de frais client"

        # 3. Search finds the transaction by note text
        r_search = client.get("/api/transactions?search=note+de+frais").json()
        assert r_search["total"] == 1
        assert r_search["items"][0]["id"] == tx_ids[0]
        assert r_search["items"][0]["notes"] == "Remboursé note de frais client"

        # 4. CSV export includes the note
        csv_resp = client.get("/api/transactions/export.csv")
        assert csv_resp.status_code == 200
        assert "Remboursé note de frais client" in csv_resp.text

        # 5. Bulk category update moves tx 1 & tx 2 into Courses & Alimentation
        target_cat = cats["Courses & Alimentation"]
        r_bulk = client.post(
            "/api/transactions/bulk-category",
            json={"tx_ids": [tx_ids[0], tx_ids[1]], "category_id": target_cat},
        )
        assert r_bulk.status_code == 200
        assert r_bulk.json()["updated"] == 2

        r_check = client.get(f"/api/transactions?category_ids={target_cat}").json()
        assert r_check["total"] == 2
        assert {it["id"] for it in r_check["items"]} == {tx_ids[0], tx_ids[1]}


def test_patch_investment_trade_updates_holdings_and_balance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """PATCH /api/investments/trades/{id} updates qty/price/notes and recalculates portfolio & account balance."""
    import app.main as main_mod

    test_db = Database(tmp_path / "inv_patch.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('CTO Test', 'SG', 'investment', 'EUR', 0, '2026-01-01T00:00:00Z')"
        ).lastrowid

    with TestClient(main_mod.app) as client:
        # 1. Create initial manual trade
        r_create = client.post(
            "/api/investments/trades",
            json={
                "account_id": acc_id,
                "isin": "FR0000000001",
                "security_name": "Action Test",
                "trade_date": "2026-03-01",
                "trade_type": "buy",
                "quantity": 50,
                "unit_price": 100.0,
                "fees": 0.0,
            },
        )
        assert r_create.status_code == 200
        trades = client.get("/api/investments/trades").json()
        assert len(trades) == 1
        tr_id = trades[0]["id"]
        assert trades[0]["total_amount"] == pytest.approx(5000.0)

        # 2. Patch quantity, unit_price, and notes -> total_amount auto-recalculated
        r_patch = client.patch(
            f"/api/investments/trades/{tr_id}",
            json={
                "quantity": 79,
                "unit_price": 76.8608,
                "notes": "Plan actions salariés corrigé",
            },
        )
        assert r_patch.status_code == 200
        patched = r_patch.json()
        assert patched["quantity"] == pytest.approx(79.0)
        assert patched["total_amount"] == pytest.approx(6072.0, abs=0.05)
        assert patched["notes"] == "Plan actions salariés corrigé"

        # 3. Portfolio reflects updated quantity & cost basis
        pf = client.get(f"/api/investments/portfolio?account_id={acc_id}").json()
        assert len(pf["holdings"]) == 1
        assert pf["holdings"][0]["quantity"] == pytest.approx(79.0)
        assert pf["total_cost"] == pytest.approx(6072.0, abs=0.05)

        # 4. Non-existent trade returns 404
        r_missing = client.patch("/api/investments/trades/99999", json={"quantity": 10})
        assert r_missing.status_code == 404


def test_finanzguru_enrich_iban_and_clean_vertrag_in_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Enriching from Finanzguru .xlsx extracts umlaut IBAN column, strips '| Vertrag: Nein',
    preserves categories/notes/amazon_match, and creates 0 duplicates."""
    import io as _io
    import json as _json
    from openpyxl import Workbook
    import app.main as main_mod
    from app.config import settings

    wb = Workbook()
    ws = wb.active
    ws.title = "Buchungen"
    ws.append([
        "Buchungstag", "Referenzkonto", "IBAN Referenzkonto",
        "Betrag", "Waehrung", "Begünstigter/Auftraggeber",
        "IBAN Begünstigter/Auftraggeber", "BIC Begünstigter/Auftraggeber",
        "Verwendungszweck", "Analyse-Hauptkategorie", "Analyse-Vertrag",
    ])
    ws.append([
        "15.10.2026", "DKB Giro 1", "DE89 3704 0044 0532 0130 00",
        -120.50, "EUR", "Stadtwerke Muster",
        "DE12 5001 0517 0648 4898 90", "INGDDEFFXXX",
        "Abschlag Strom Oktober", "Energie", "Nein",
    ])
    ws.append([
        "18.10.2026", "DKB Giro 1", "DE89 3704 0044 0532 0130 00",
        -45.00, "EUR", "Amazon EU",
        "DE44 5001 0517 5407 3249 31", "INGDDEFFXXX",
        "AMZN Mktp DE", "Shopping", "Nein",
    ])
    buf = _io.BytesIO()
    wb.save(buf)
    xlsx_bytes = buf.getvalue()

    # Parser test: umlaut header IBAN Begünstigter/Auftraggeber extracted + no "| Vertrag: Nein" in description
    parsed = parse_finanzguru_xlsx(xlsx_bytes)
    assert len(parsed) == 2
    assert parsed[0]["counterparty_iban"] == "DE12500105170648489890"
    assert parsed[0]["counterparty_bic"] == "INGDDEFFXXX"
    assert parsed[0]["description"] == "Abschlag Strom Oktober"
    assert "Vertrag" not in parsed[0]["description"]

    test_db = Database(tmp_path / "fg_enrich.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(settings, "imports_dir", tmp_path / "imports")
    (tmp_path / "imports").mkdir()

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, created_at) "
            "VALUES ('DKB Giro 1', 'DKB', 'checking', 'DE89370400440532013000', 'EUR', 1000, '2026-12-01T00:00:00Z')"
        ).lastrowid
        # Simulate legacy Finanzguru transactions already in DB with "| Vertrag: Nein", no IBAN, custom category & note
        tx1_id = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, notes, status, raw_json, created_at) "
            "VALUES (?, 'legacy_h1', '2026-10-15', -120.50, 'EUR', 'Stadtwerke Muster', 'Abschlag Strom Oktober | Vertrag: Nein', ?, 'Ma note perso', 'BOOK', ?, '2026-12-01T00:00:00Z')",
            (acc_id, cats["Loisirs & Voyages"], _json.dumps({"source": "finanzguru_xlsx", "vertrag": "Nein"})),
        ).lastrowid
        tx2_id = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, notes, status, raw_json, created_at) "
            "VALUES (?, 'legacy_h2', '2026-10-18', -45.00, 'EUR', 'Amazon EU', '[Amazon] Clavier mécanique', ?, '', 'BOOK', ?, '2026-12-01T00:00:00Z')",
            (acc_id, cats["Shopping & Maison"], _json.dumps({"source": "finanzguru_xlsx", "amazon_match": {"order_id": "304-123"}})),
        ).lastrowid

    with TestClient(main_mod.app) as client:
        r = client.post(
            "/api/imports/finanzguru-xlsx/enrich",
            files={"file": ("fg.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["enriched_iban"] == 2
        assert body["cleaned_descriptions"] == 1

        # 0 duplicates created
        txs_all = client.get("/api/transactions").json()
        assert txs_all["total"] == 2

        # tx1: IBAN & BIC populated in detail, "| Vertrag: Nein" stripped, custom category & note untouched!
        d1 = client.get(f"/api/transactions/{tx1_id}").json()
        assert d1["description"] == "Abschlag Strom Oktober"
        assert d1["counterparty_account"]["iban"] == "DE12500105170648489890"
        assert d1["counterparty_account"]["bic"] == "INGDDEFFXXX"
        assert d1["category_id"] == cats["Loisirs & Voyages"]
        assert d1["notes"] == "Ma note perso"

        # tx2: IBAN populated, [Amazon] description & amazon_match preserved!
        d2 = client.get(f"/api/transactions/{tx2_id}").json()
        assert d2["description"] == "[Amazon] Clavier mécanique"
        assert d2["counterparty_account"]["iban"] == "DE44500105175407324931"
        assert d2["amazon_match"]["order_id"] == "304-123"
        assert d2["category_id"] == cats["Shopping & Maison"]

        # Also test cross-account fallback when DB account was renamed and has no IBAN
        with test_db.session() as conn:
            conn.execute("UPDATE accounts SET name = 'Mon Compte Perso', iban = '' WHERE id = ?", (acc_id,))
            conn.execute("UPDATE transactions SET raw_json = '{\"source\":\"finanzguru_xlsx\"}' WHERE id = ?", (tx1_id,))

        r2 = client.post(
            "/api/imports/finanzguru-xlsx/enrich",
            files={"file": ("fg.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert r2.status_code == 200
        assert r2.json()["enriched_iban"] == 1
        assert r2.json()["rows_with_iban_in_file"] == 2
        d1_again = client.get(f"/api/transactions/{tx1_id}").json()
        assert d1_again["counterparty_account"]["iban"] == "DE12500105170648489890"

    # Also test exact 30-column Finanzguru schema: Referenzkonto = source IBAN, Name Referenzkonto = name,
    # Glaeubiger-ID must NOT be mistaken for counterparty_iban when IBAN Beguenstigter/Auftraggeber is empty,
    # and ±3 days date tolerance works on enrichment.
    wb30 = Workbook()
    ws30 = wb30.active
    ws30.title = "20261218_Export_Alle_Buchungen"
    ws30.append([
        "Buchungstag", "Referenzkonto", "Name Referenzkonto", "Betrag", "Kontostand", "Waehrung",
        "Beguenstigter/Auftraggeber", "IBAN Beguenstigter/Auftraggeber", "Verwendungszweck",
        "E-Ref", "Mandatsreferenz", "Glaeubiger-ID", "Analyse-Hauptkategorie", "Analyse-Unterkategorie",
        "Analyse-Vertrag", "Analyse-Vertragsturnus", "Analyse-Vertrags-ID", "Analyse-Umbuchung",
        "Analyse-Vom frei verfuegbaren Einkommen ausgeschlossen", "Analyse-Umsatzart", "Analyse-Betrag",
        "Analyse-Woche", "Analyse-Monat", "Analyse-Quartal", "Analyse-Jahr", "Buchungs-ID",
        "Referenz-Original-ID", "Split-Typ", "Tags", "Notiz",
    ])
    ws30.append([
        "01.10.2026", "DE89370400440532013000", "Compte Commun", -2525.42, 1635.40, "EUR",
        "ING", "DE12500105170648489890", "Ing-diba Ag 1111222233 30.09.2026 Zinsen 1.316,24 Tilgung 1.209,18",
        "", "ref1", "DE65TEST00000011894", "Finanzen", "Kredit", "nein", "", "", "nein", "nein",
        "SEPA-Lastschrift", "Ausgaben", "2026-40", "2026-10", "2026-Q4", "2026", "bid1", "", "", "", "",
    ])
    ws30.append([
        "02.10.2026", "DE89370400440532013000", "Compte Commun", -32.10, 1603.30, "EUR",
        "Supermarkt Card", "", "Kartenzahlung",
        "", "ref2", "DE65TEST00000099999", "Lebensmittel", "", "nein", "", "", "nein", "nein",
        "Kartenzahlung", "Ausgaben", "2026-40", "2026-10", "2026-Q4", "2026", "bid2", "", "", "", "",
    ])
    b30 = _io.BytesIO()
    wb30.save(b30)
    p30 = parse_finanzguru_xlsx(b30.getvalue())
    assert len(p30) == 2
    assert p30[0]["account_iban"] == "DE89370400440532013000"
    assert p30[0]["account_name"] == "Compte Commun"
    assert p30[0]["counterparty_iban"] == "DE12500105170648489890"
    assert p30[1]["counterparty_iban"] == ""  # Glaeubiger-ID must NOT be treated as counterparty IBAN!

    # Date shift (±1 day): DB has 2026-09-30 while Finanzguru has 01.10.2026 -> still enriched!
    with test_db.session() as conn:
        conn.execute("UPDATE accounts SET iban = 'DE89370400440532013000' WHERE id = ?", (acc_id,))
        tx3_id = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, raw_json, created_at) "
            "VALUES (?, 'shift_h3', '2026-09-30', -2525.42, 'EUR', 'ING', 'Credit', ?, 'BOOK', '{\"source\":\"finanzguru_xlsx\"}', '2026-12-01T00:00:00Z')",
            (acc_id, cats["Logement & Crédit"]),
        ).lastrowid

    with TestClient(main_mod.app) as client:
        r3 = client.post(
            "/api/imports/finanzguru-xlsx/enrich",
            files={"file": ("fg30.xlsx", b30.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        )
        assert r3.status_code == 200
        assert r3.json()["enriched_iban"] == 1
        assert r3.json()["enriched_sepa"] == 1
        d3 = client.get(f"/api/transactions/{tx3_id}").json()
        assert d3["counterparty_account"]["iban"] == "DE12500105170648489890"
        assert d3["sepa_references"]["mandate_id"] == "ref1"
        assert d3["sepa_references"]["creditor_id"] == "DE65TEST00000011894"
        assert d3["sepa_references"]["fg_buchungs_id"] == "bid1"

        # Search by Mandatsreferenz & Gläubiger-ID & counterparty IBAN directly in /api/transactions
        assert client.get("/api/transactions?search=ref1").json()["total"] == 1
        assert client.get("/api/transactions?search=DE65TEST00000011894").json()["total"] == 1
        assert client.get("/api/transactions?search=DE12500105170648489890").json()["total"] == 2

        # Enable Banking SEPA extraction from remittance MREF+/CRED+/EREF+
        with test_db.session() as conn:
            tx_eb_id = conn.execute(
                "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, status, raw_json, created_at) "
                "VALUES (?, 'eb_ref_sepa', 'eb_h_sepa', '2026-11-01', -100.0, 'EUR', 'E.ON', 'EREF+EON-2026-11 MREF+MND-EON-999 CRED+DE98ZZZ00000012345 Abschlag Strom', 'BOOK', ?, '2026-12-01T00:00:00Z')",
                (acc_id, _json.dumps({"remittance_information": ["EREF+EON-2026-11 MREF+MND-EON-999 CRED+DE98ZZZ00000012345 Abschlag Strom"]})),
            ).lastrowid
        d_eb = client.get(f"/api/transactions/{tx_eb_id}").json()
        assert d_eb["sepa_references"]["mandate_id"] == "MND-EON-999"
        assert d_eb["sepa_references"]["creditor_id"] == "DE98ZZZ00000012345"
        assert d_eb["sepa_references"]["end_to_end_id"] == "EON-2026-11"

        # Dedicated mobile interface routes (/m -> 307 m/, /m/ -> mobile HTML)
        r_m_redir = client.get("/m", follow_redirects=False)
        assert r_m_redir.status_code == 307
        r_m = client.get("/m/")
        assert r_m.status_code == 200
        assert "HAFinance Mobile" in r_m.text
        assert client.get("/static/mobile/mobile.js").status_code == 200


def test_ha_notifier_publishes_per_account_and_forecast_sensors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """HomeAssistantNotifier publishes global totals, projected month-end cash, and one sensor per active account."""
    import app.services.ha_notifier as hn_mod
    from app.config import settings

    assert hn_mod.slugify_ha_entity("Compte Commun (DKB)") == "compte_commun_dkb"
    assert hn_mod.slugify_ha_entity("Rücklagen & Épargne") == "ruecklagen_epargne"

    test_db = Database(tmp_path / "ha_sensors.db")
    test_db.init_db()
    with test_db.session() as conn:
        conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, balance_updated_at, is_active, created_at) "
            "VALUES ('Compte Commun', 'DKB', 'checking', 'DE89370400440532013000', 'EUR', 1420.50, '2026-12-20T10:00:00Z', 1, '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, balance_updated_at, is_active, created_at) "
            "VALUES ('ING Direkt-Depot', 'ING', 'investment', '8020000001', 'EUR', 32500.00, '2026-12-20T10:00:00Z', 1, '2026-01-01T00:00:00Z')"
        )

    posted: dict[str, dict] = {}

    class DummyResp:
        status_code = 200

    class DummyClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, json=None, headers=None):
            entity_id = url.rsplit("/states/", 1)[-1]
            posted[entity_id] = json
            return DummyResp()

    monkeypatch.setattr(settings, "supervisor_token", "fake_token")
    monkeypatch.setattr(settings, "ha_publish_sensors", True)
    monkeypatch.setattr(hn_mod.httpx, "Client", DummyClient)

    ok = hn_mod.HomeAssistantNotifier().publish_all_from_db(
        test_db,
        {
            "cash_total": 1420.50,
            "investments_total": 32500.00,
            "real_estate_total": 0.0,
            "loans_total": 0.0,
            "net_worth": 33920.50,
        },
    )
    assert ok is True
    assert "sensor.hafinance_net_worth" in posted
    assert "sensor.hafinance_projected_month_end_cash" in posted
    assert "sensor.hafinance_account_compte_commun" in posted
    assert posted["sensor.hafinance_account_compte_commun"]["state"] == 1420.5
    assert posted["sensor.hafinance_account_compte_commun"]["attributes"]["iban_last4"] == "3000"
    assert posted["sensor.hafinance_account_compte_commun"]["attributes"]["institution"] == "DKB"
    assert "sensor.hafinance_account_ing_direkt_depot" in posted
    assert posted["sensor.hafinance_account_ing_direkt_depot"]["state"] == 32500.0


def test_manual_recurring_from_transactions_validation_and_incomes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import json
    import app.main as main_mod
    import app.routers as routers_mod
    from app.services.recurring import infer_frequency_from_dates
    from datetime import date

    # Unit check on date cadence inference (±4 days monthly/quarterly/yearly, ±2 days weekly)
    assert infer_frequency_from_dates([date(2026, 2, 28), date(2026, 3, 30)])[0] == "monthly"
    assert infer_frequency_from_dates([date(2026, 1, 15), date(2026, 2, 18)])[0] == "monthly"
    assert infer_frequency_from_dates([date(2026, 1, 15), date(2026, 2, 22)])[0] is None
    assert infer_frequency_from_dates([date(2026, 1, 10), date(2026, 4, 12)])[0] == "quarterly"
    assert infer_frequency_from_dates([date(2025, 6, 1), date(2026, 6, 4)])[0] == "yearly"
    assert infer_frequency_from_dates([date(2026, 5, 1), date(2026, 5, 8)])[0] == "weekly"
    assert infer_frequency_from_dates([date(2026, 5, 1)])[0] is None

    test_db = Database(tmp_path / "manual_rec.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(routers_mod, "_db_override", test_db, raising=False)

    with test_db.session() as conn:
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 2500.0, '2026-01-01T00:00:00Z')"
        ).lastrowid
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        uncat_id = cats["Non catégorisé"]

        def add_tx(dh: str, dt: str, amt: float, cp: str, desc: str, raw: dict | None = None) -> int:
            return conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, raw_json, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, ?, ?, ?, 'BOOK', '2026-01-01T00:00:00Z')",
                (acc_id, dh, dt, amt, cp, desc, uncat_id, json.dumps(raw) if raw else None),
            ).lastrowid

        # 2 monthly expense transactions (±4 days, ±10% amount: 100€ and 108€, same Mandatsreferenz)
        m1 = add_tx("m1", "2026-09-15", -100.0, "Allianz Versicherung", "Police Auto", {"mandate_id": "MREF-AUTO-01"})
        m2 = add_tx("m2", "2026-10-17", -108.0, "Allianz Versicherung", "Police Auto", {"mandate_id": "MREF-AUTO-01"})

        # Different recipient
        other_cp = add_tx("o1", "2026-11-15", -100.0, "HUK Coburg", "Police Auto")

        # Same recipient but amount deviation > 10% (100€ vs 125€)
        big_dev = add_tx("b1", "2026-11-15", -125.0, "Allianz Versicherung", "Police Habitation", {"mandate_id": "MREF-HAB-02"})

        # Irregular dates (45 days apart) with same counterparty & amount -> requires manual frequency
        ir1 = add_tx("ir1", "2026-07-01", -39.90, "Fitness Studio", "Cotisation")
        ir2 = add_tx("ir2", "2026-08-15", -39.90, "Fitness Studio", "Cotisation")

        # Single transaction -> requires manual frequency
        single_tx = add_tx("s1", "2026-10-05", -14.99, "Cloud Storage", "Abonnement annuel")

        # 2 quarterly income transactions (+250€)
        inc1 = add_tx("inc1", "2026-07-10", 250.0, "Familienkasse", "Kindergeld Q3")
        inc2 = add_tx("inc2", "2026-10-12", 250.0, "Familienkasse", "Kindergeld Q4")

    with TestClient(main_mod.app) as client:
        # 1. Invalid: different counterparties
        r_cp = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [m1, other_cp]})
        assert r_cp.status_code == 200
        assert r_cp.json()["valid"] is False
        assert "destinataire" in r_cp.json()["error"].lower()
        assert client.post("/api/recurring/from-transactions", json={"tx_ids": [m1, other_cp], "frequency": "monthly"}).status_code == 400

        # 2. Invalid: amount deviation > 10%
        r_amt = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [m1, big_dev]})
        assert r_amt.status_code == 200
        assert r_amt.json()["valid"] is False
        assert "10 %" in r_amt.json()["error"]
        assert client.post("/api/recurring/from-transactions", json={"tx_ids": [m1, big_dev], "frequency": "monthly"}).status_code == 400

        # 3. Invalid: mixed direction (expense + income)
        r_mix = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [m1, inc1]})
        assert r_mix.json()["valid"] is False

        # 4. Valid monthly expense with ±4d & ±10% + Mandatsreferenz auto-detection
        p_ok = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [m1, m2]}).json()
        assert p_ok["valid"] is True
        assert p_ok["direction"] == "expense"
        assert p_ok["detected_frequency"] == "monthly"
        assert p_ok["frequency_auto"] is True
        assert p_ok["mandate_id"] == "MREF-AUTO-01"
        assert p_ok["match_pattern"].startswith("mref:mref-auto-01::")

        c_ok = client.post("/api/recurring/from-transactions", json={"tx_ids": [m1, m2], "name": "Allianz Auto"})
        assert c_ok.status_code == 200
        assert c_ok.json()["item"]["frequency"] == "monthly"
        assert c_ok.json()["item"]["direction"] == "expense"

        # 5. Re-selecting an already-linked transaction MUST fail validation!
        p_dup = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [m1]}).json()
        assert p_dup["valid"] is False
        assert "déjà" in p_dup["error"].lower()
        assert client.post("/api/recurring/from-transactions", json={"tx_ids": [m1], "frequency": "monthly"}).status_code == 400

        # Verify /api/transactions exposes is_recurring_item=True for m1/m2 and False for big_dev (different mandate!)
        tx_list = client.get("/api/transactions?limit=50").json()["items"]
        tx_by_id = {t["id"]: t for t in tx_list}
        assert tx_by_id[m1]["is_recurring_item"] is True
        assert tx_by_id[m2]["is_recurring_item"] is True
        assert tx_by_id[big_dev]["is_recurring_item"] is False

        # 6. Irregular dates -> detected_frequency is None -> 400 without manual frequency, 200 with manual frequency
        p_ir = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [ir1, ir2]}).json()
        assert p_ir["valid"] is True
        assert p_ir["detected_frequency"] is None
        assert p_ir["frequency_auto"] is False
        assert client.post("/api/recurring/from-transactions", json={"tx_ids": [ir1, ir2]}).status_code == 400
        c_ir = client.post("/api/recurring/from-transactions", json={"tx_ids": [ir1, ir2], "frequency": "monthly"})
        assert c_ir.status_code == 200
        assert c_ir.json()["item"]["frequency"] == "monthly"

        # 7. Single transaction -> requires manual frequency, succeeds when provided
        p_s = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [single_tx]}).json()
        assert p_s["valid"] is True
        assert p_s["detected_frequency"] is None
        assert client.post("/api/recurring/from-transactions", json={"tx_ids": [single_tx]}).status_code == 400
        c_s = client.post("/api/recurring/from-transactions", json={"tx_ids": [single_tx], "frequency": "yearly"})
        assert c_s.status_code == 200
        assert c_s.json()["item"]["frequency"] == "yearly"

        # 8. Quarterly recurring INCOME -> auto-detects quarterly, appears in confirmed_incomes & summary
        p_inc = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [inc1, inc2]}).json()
        assert p_inc["valid"] is True
        assert p_inc["direction"] == "income"
        assert p_inc["detected_frequency"] == "quarterly"
        c_inc = client.post("/api/recurring/from-transactions", json={"tx_ids": [inc1, inc2], "name": "Kindergeld"})
        assert c_inc.status_code == 200
        assert c_inc.json()["item"]["direction"] == "income"

        ov = client.get("/api/recurring?months=12").json()
        assert len(ov["confirmed_incomes"]) == 1
        assert ov["confirmed_incomes"][0]["name"] == "Kindergeld"
        assert ov["confirmed_incomes"][0]["frequency"] == "quarterly"
        assert ov["summary"]["income_confirmed_count"] == 1
        assert ov["summary"]["income_monthly_total"] == pytest.approx(250.0 / 3.0, abs=0.02)
        # Confirmed expenses remain strictly expenses (Allianz Auto, Fitness Studio, Cloud Storage)
        assert ov["summary"]["confirmed_count"] == 3
        # Now inc1/inc2 are marked as formal recurring items and cannot be re-added
        tx_list2 = client.get("/api/transactions?limit=50").json()["items"]
        tx_by_id2 = {t["id"]: t for t in tx_list2}
        assert tx_by_id2[inc1]["is_recurring_item"] is True
        assert client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [inc1]}).json()["valid"] is False

        # 9. Same counterparty with DIFFERENT amount (even same category and no ::amount in pattern)
        #    MUST NOT be falsely marked as already subscribed, and short pattern 'ing' MUST NOT match 'Booking' / 'Versicherung'!
        with test_db.session() as conn:
            ins_cat = conn.execute("SELECT id FROM categories WHERE name = 'Assurances & Santé'").fetchone()["id"]
            ap1 = add_tx("ap1", "2026-09-05", -2.99, "Apple", "iCloud+ 200GB")
            ap2 = add_tx("ap2", "2026-10-05", -2.99, "Apple", "iCloud+ 200GB")
            ap_big = add_tx("ap3", "2026-10-12", -19.95, "Apple", "Apple One")
            ing_tx = add_tx("ing1", "2026-10-01", -50.0, "ING", "Sparplan ETF")
            booking_tx = add_tx("bk1", "2026-10-10", -50.0, "Booking.com", "Hotel stay")
            conn.execute("UPDATE transactions SET category_id = ? WHERE id IN (?, ?, ?)", (ins_cat, ap1, ap2, ap_big))

        # Confirm legacy pattern WITHOUT ::amount on 'apple' (expected_amount=2.99) and short pattern 'ing' (expected_amount=50)
        assert client.post(
            "/api/recurring/confirm",
            json={"name": "Apple iCloud", "match_pattern": "apple", "frequency": "monthly", "expected_amount": 2.99, "category_id": ins_cat},
        ).status_code == 200
        assert client.post(
            "/api/recurring/confirm",
            json={"name": "ING Sparplan", "match_pattern": "ing", "frequency": "monthly", "expected_amount": 50.0},
        ).status_code == 200

        tx_list3 = client.get("/api/transactions?limit=50").json()["items"]
        tx_by_id3 = {t["id"]: t for t in tx_list3}
        assert tx_by_id3[ap1]["is_recurring_item"] is True
        assert tx_by_id3[ap2]["is_recurring_item"] is True
        assert tx_by_id3[ap_big]["is_recurring_item"] is False  # Different amount -> selectable!
        assert tx_by_id3[ing_tx]["is_recurring_item"] is True
        assert tx_by_id3[booking_tx]["is_recurring_item"] is False  # 'ing' must NOT match 'Booking.com'!

        p_ap_big = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [ap_big]}).json()
        assert p_ap_big["valid"] is True
        c_ap_big = client.post("/api/recurring/from-transactions", json={"tx_ids": [ap_big], "name": "Apple One", "frequency": "monthly"})
        assert c_ap_big.status_code == 200


def test_amazon_imap_email_parser_and_enable_banking_enrichment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from email.message import EmailMessage
    import app.connectors.amazon_imap as imap_mod
    import app.main as main_mod
    import app.routers as routers_mod

    # 1. German Amazon.de HTML confirmation with encoded /gp/r.html redirect links + Gesamtsumme
    de_msg = EmailMessage()
    de_msg["From"] = '"Amazon.de" <auto-confirm@amazon.de>'
    de_msg["Subject"] = "Ihre Amazon.de-Bestellung 303-1234567-7654321"
    de_msg["Date"] = "Fri, 18 Dec 2026 10:15:00 +0100"
    de_msg.set_content("Bestellnummer: 303-1234567-7654321\nGesamtsumme: EUR 84,98")
    de_msg.add_alternative(
        """
        <html><body>
          <p>Vielen Dank für Ihre Bestellung 303-1234567-7654321.</p>
          <a href="https://www.amazon.de/gp/r.html?U=https%3A%2F%2Fwww.amazon.de%2Fdp%2FB0CX123456%2Fref%3Dpe_123">
            RasTech Raspberry Pi 5 Starter Kit 4GB RAM
          </a>
          <a href="https://www.amazon.de/gp/your-account/order-details?orderID=303-1234567-7654321">Bestellung ansehen</a>
          <p>Gesamtsumme: EUR 84,98</p>
        </body></html>
        """,
        subtype="html",
    )
    de_items = imap_mod.parse_amazon_email_message(de_msg)
    assert len(de_items) == 1
    assert de_items[0]["order_id"] == "303-1234567-7654321"
    assert de_items[0]["asin"] == "B0CX123456"
    assert "Raspberry Pi 5" in de_items[0]["product_name"]
    assert de_items[0]["item_total"] == pytest.approx(84.98, abs=0.01)
    assert de_items[0]["website"] == "amazon.de"
    assert de_items[0]["order_date"] == "2026-12-18"

    # 2. French Amazon.fr plain-text confirmation
    fr_msg = EmailMessage()
    fr_msg["From"] = "Amazon.fr <commande@amazon.fr>"
    fr_msg["Subject"] = "Votre commande Amazon.fr 405-9876543-1122334"
    fr_msg["Date"] = "Sat, 19 Dec 2026 09:00:00 +0100"
    fr_msg.set_content(
        "Numéro de commande : 405-9876543-1122334\n"
        "Clementoni Galileo Robotics Mon Robot\n"
        "Vendu par : Amazon EU S.a.r.l.\n"
        "Montant total : 29,99 €\n"
    )
    fr_items = imap_mod.parse_amazon_email_message(fr_msg)
    assert len(fr_items) == 1
    assert fr_items[0]["order_id"] == "405-9876543-1122334"
    assert "Clementoni" in fr_items[0]["product_name"]
    assert fr_items[0]["item_total"] == pytest.approx(29.99, abs=0.01)
    assert fr_items[0]["website"] == "amazon.fr"

    # 3. Promotional newsletter without order ID MUST be ignored
    promo_msg = EmailMessage()
    promo_msg["From"] = "Amazon.de <store-news@amazon.de>"
    promo_msg["Subject"] = "Neue Angebote für Sie bei Amazon.de"
    promo_msg.set_content("Entdecken Sie unsere Deals des Tages!")
    assert imap_mod.parse_amazon_email_message(promo_msg) == []

    # 4. Modern Amazon 2026 multi-item bullet format + split shipments sharing the SAME Order ID
    split_msg = EmailMessage()
    split_msg["From"] = '"Amazon.de" <bestellbestaetigung@amazon.de>'
    split_msg["Subject"] = "Ordered: ‘Funny Socks...’ and 2 more items"
    split_msg["Date"] = "Fri, 9 Oct 2026 12:03:51 +0000"
    split_msg.set_content(
        "Order #\n028-1111111-2222222\n\n"
        "* Funny Colourful Socks 5 Pairs\n  Quantity: 1\n  12.99 EUR\n\n"
        "* LED Pumpkin Lantern Garden\n  Quantity: 1\n  12.34 EUR\n\n"
        "* Pack of 2 Candy Bags\n  Quantity: 1\n  8.99 EUR\n\n"
        "Total\n34.32 EUR\n"
    )
    split_msg.add_alternative(
        """
        <html><body>
          <a href="https://www.amazon.de/dp/B0AAAAAAAA">Funny Colourful Socks</a>
          <a href="https://www.amazon.de/dp/B0BBBBBBBB">LED Pumpkin Lantern</a>
          <a href="https://www.amazon.de/dp/B0CCCCCCCC">Pack of 2 Candy Bags</a>
          <p>Total €34.32</p>
        </body></html>
        """,
        subtype="html",
    )
    split_items = imap_mod.parse_amazon_email_message(split_msg)
    assert len(split_items) == 3
    assert [(it["asin"], it["item_total"]) for it in split_items] == [
        ("B0AAAAAAAA", 12.99),
        ("B0BBBBBBBB", 12.34),
        ("B0CCCCCCCC", 8.99),
    ]

    # Delivered / Out for delivery emails MUST be skipped
    deliv_msg = EmailMessage()
    deliv_msg["From"] = '"Amazon.de" <order-update@amazon.de>'
    deliv_msg["Subject"] = "Delivered: ‘LED Pumpkin Lantern...’"
    deliv_msg.set_content("Order # 028-1111111-2222222")
    assert imap_mod.parse_amazon_email_message(deliv_msg) == []

    # 5. End-to-end API flow with mocked IMAP4_SSL reconciling against Enable Banking transactions (incl. split order!)
    test_db = Database(tmp_path / "amz_imap.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(routers_mod, "_db_override", test_db, raising=False)

    with test_db.session() as conn:
        uncat_id = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()["id"]
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 1200, '2026-12-01T00:00:00Z')"
        ).lastrowid
        # Generic Enable Banking transaction (NO product name, NO order ID in bank description!)
        eb_tx_id = conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'eb_amz_1', 'h_eb_amz_1', '2026-12-19', -84.98, 'EUR', 'AMZN Mktp DE', 'AMZN Mktp DE*9A8B7C6D VISA Debit', ?, 'BOOK', '2026-12-19T12:00:00Z')",
            (acc_id, uncat_id),
        ).lastrowid
        # 3 split-shipment Enable Banking transactions all carrying the SAME order_id 028-1111111-2222222!
        sp_tx1 = conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'eb_sp_1', 'h_eb_sp_1', '2026-10-13', -12.99, 'EUR', 'AMAZON PAYMENTS EUROPE S.C.A.', '028-1111111-2222222 AMZN Mktp DE AAA', ?, 'BOOK', '2026-10-13T12:00:00Z')",
            (acc_id, uncat_id),
        ).lastrowid
        sp_tx2 = conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'eb_sp_2', 'h_eb_sp_2', '2026-10-12', -12.34, 'EUR', 'AMAZON PAYMENTS EUROPE S.C.A.', '028-1111111-2222222 AMZN Mktp DE BBB', ?, 'BOOK', '2026-10-12T12:00:00Z')",
            (acc_id, uncat_id),
        ).lastrowid
        sp_tx3 = conn.execute(
            "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'eb_sp_3', 'h_eb_sp_3', '2026-10-10', -8.99, 'EUR', 'AMAZON PAYMENTS EUROPE S.C.A.', '028-1111111-2222222 AMZN Mktp DE CCC', ?, 'BOOK', '2026-10-10T12:00:00Z')",
            (acc_id, uncat_id),
        ).lastrowid

    raw_emails = {
        b"1": de_msg.as_bytes(),
        b"2": promo_msg.as_bytes(),
        b"3": fr_msg.as_bytes(),
        b"4": split_msg.as_bytes(),
        b"5": deliv_msg.as_bytes(),
    }

    class FakeImap:
        def __init__(self, host, port, timeout=25):
            self.host = host
            self.port = port
            self.selected_readonly = False

        def login(self, user, pwd):
            if pwd != "app-secret-pass":
                raise imap_mod.imaplib.IMAP4.error("bad password")
            return ("OK", [b"Logged in"])

        def select(self, folder, readonly=False):
            self.selected_readonly = readonly
            return ("OK", [b"5"])

        def status(self, folder, req):
            return ("OK", [b'"INBOX" (MESSAGES 5)'])

        def search(self, charset, *criteria):
            return ("OK", [b"1 2 3 4 5"])

        def fetch(self, msg_num, spec):
            if "HEADER" in str(spec):
                ids = [x.encode() for x in str(msg_num).split(",")]
                out = []
                for uid in ids:
                    hdr = raw_emails[uid].split(b"\r\n\r\n", 1)[0].split(b"\n\n", 1)[0]
                    out.append((uid + b" (BODY[HEADER.FIELDS (FROM SUBJECT)])", hdr))
                return ("OK", out)
            key = msg_num if isinstance(msg_num, bytes) else str(msg_num).encode()
            return ("OK", [(key + b" (RFC822)", raw_emails[key])])

        def close(self):
            return ("OK", [])

        def logout(self):
            return ("BYE", [])

    monkeypatch.setattr(imap_mod.imaplib, "IMAP4_SSL", FakeImap)

    with TestClient(main_mod.app) as client:
        # Save config & ensure password is never exposed in status
        st = client.post(
            "/api/amazon/imap/config",
            json={
                "enabled": True,
                "host": "imap.gmail.com",
                "port": 993,
                "username": "user@example.com",
                "password": "app-secret-pass",
                "folder": "INBOX",
            },
        ).json()
        assert st["configured"] is True
        assert st["enabled"] is True
        assert st["password_configured"] is True
        assert "password" not in st

        # Test connection
        tst = client.post("/api/amazon/imap/test").json()
        assert tst["ok"] is True
        assert tst["messages_count"] == 5

        # Sync emails -> skips promo & Delivered in header phase, parses 3 orders (5 items), enriches ALL 4 Enable Banking txs!
        sync_res = client.post("/api/amazon/imap/sync?days_back=90").json()
        assert sync_res["emails_scanned"] == 3
        assert sync_res["orders_found"] == 3
        assert sync_res["imported"] == 5
        assert sync_res["matched_transactions"] == 4

        # Verify Enable Banking tx description now contains product name AND is directly searchable!
        search_res = client.get("/api/transactions?search=Raspberry").json()
        assert search_res["total"] == 1
        assert search_res["items"][0]["id"] == eb_tx_id
        assert "RasTech Raspberry Pi 5 Starter Kit" in search_res["items"][0]["description"]

        # Verify each of the 3 split-shipment transactions got its EXACT individual product!
        d1 = client.get(f"/api/transactions/{sp_tx1}").json()
        d2 = client.get(f"/api/transactions/{sp_tx2}").json()
        d3 = client.get(f"/api/transactions/{sp_tx3}").json()
        assert "Funny Colourful Socks" in d1["description"]
        assert "LED Pumpkin Lantern" in d2["description"]
        assert "Pack of 2 Candy Bags" in d3["description"]
        assert d1["amazon_match"]["item_links"][0]["url"] == "https://www.amazon.de/dp/B0AAAAAAAA"

        # Detail endpoint also includes direct ASIN product link!
        det = client.get(f"/api/transactions/{eb_tx_id}").json()
        assert det["amazon_match"]["order_id"] == "303-1234567-7654321"
        assert det["amazon_match"]["item_links"][0]["url"] == "https://www.amazon.de/dp/B0CX123456"

        # 6. Multi-order email (2 distinct Order IDs + shipping total) + positive Amazon refund enrichment!
        multi_ord_msg = EmailMessage()
        multi_ord_msg["From"] = '"Amazon.de" <bestellbestaetigung@amazon.de>'
        multi_ord_msg["Subject"] = "Bestellt: „Acryl Buntlack...“ und 1 mehr Artikel"
        multi_ord_msg["Date"] = "Fri, 27 Mar 2026 13:25:57 +0000"
        multi_ord_msg.set_content(
            "Bestellnr.\n028-4444444-5555555\n"
            "* Buntlack Pink 125ml\n  Menge: 1\n  4.29 EUR\nSumme\n8.58 EUR\n\n"
            "Bestellnr.\n028-6666666-7777777\n"
            "* Acryl Buntlack Weiss 750ml\n  Menge: 1\n  13.45 EUR\nSumme\n13.45 EUR\n"
        )
        multi_ord_msg.add_alternative(
            '<html><body><a href="https://www.amazon.de/dp/B0DDDDDDDD">Buntlack Pink</a>'
            '<a href="https://www.amazon.de/dp/B0EEEEEEEE">Acryl Buntlack Weiss</a></body></html>',
            subtype="html",
        )
        mo_items = imap_mod.parse_amazon_email_message(multi_ord_msg)
        assert len(mo_items) == 2
        assert (mo_items[0]["order_id"], mo_items[0]["asin"], mo_items[0]["item_total"]) == ("028-4444444-5555555", "B0DDDDDDDD", 8.58)
        assert (mo_items[1]["order_id"], mo_items[1]["asin"], mo_items[1]["item_total"]) == ("028-6666666-7777777", "B0EEEEEEEE", 13.45)

        # Insert purchase (-8.58€) and partial refund (+1.59€) for 028-4444444-5555555
        with test_db.session() as conn:
            buy_tx = conn.execute(
                "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, 'eb_mo_1', 'h_eb_mo_1', '2026-03-30', -8.58, 'EUR', 'AMAZON PAYMENTS EUROPE S.C.A.', '028-4444444-5555555 AMZN Mktp DE', ?, 'BOOK', '2026-03-30T10:00:00Z')",
                (acc_id, uncat_id),
            ).lastrowid
            ref_tx = conn.execute(
                "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, 'eb_mo_ref', 'h_eb_mo_ref', '2026-04-03', 1.59, 'EUR', 'AMAZON PAYMENTS EUROPE S.C.A.', '028-4444444-5555555 AMZN Mktp DE Erstattung', ?, 'BOOK', '2026-04-03T10:00:00Z')",
                (acc_id, uncat_id),
            ).lastrowid
            for it in mo_items:
                conn.execute(
                    "INSERT INTO amazon_orders (order_id, order_date, product_name, asin, website, quantity, item_total, currency, dedup_hash, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '2026-03-27T13:25:57Z')",
                    (it["order_id"], it["order_date"], it["product_name"], it["asin"], it["website"], it["quantity"], it["item_total"], it["currency"], f"h_{it['order_id']}"),
                )

        rec_res = client.post("/api/amazon/reconcile").json()
        assert rec_res["matched_transactions"] == 2
        d_buy = client.get(f"/api/transactions/{buy_tx}").json()
        d_ref = client.get(f"/api/transactions/{ref_tx}").json()
        assert "Buntlack Pink 125ml" in d_buy["description"]
        assert "Remboursement Amazon [028-4444444-5555555]" in d_ref["description"]
        assert "Buntlack Pink 125ml" in d_ref["description"]
        assert d_ref["amazon_match"]["item_links"][0]["url"] == "https://www.amazon.de/dp/B0DDDDDDDD"

        # 7. Coupon-discounted item in a multi-item split order (45.99€ list price -> 36.79€ bank debit
        #    arriving BEFORE exact-price sibling!) MUST match via Pass 1B residual!
        with test_db.session() as conn:
            # Newest tx is the discounted 36.79€ item (processed FIRST in booking_date DESC order!)
            disc_tx = conn.execute(
                "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, 'eb_disc_1', 'h_eb_disc_1', '2026-12-06', -36.79, 'EUR', 'AMAZON PAYMENTS EUROPE S.C.A.', '028-9999999-8888888 AMZN Mktp DE', ?, 'BOOK', '2026-12-06T10:00:00Z')",
                (acc_id, uncat_id),
            ).lastrowid
            sib_tx = conn.execute(
                "INSERT INTO transactions (account_id, external_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, 'eb_disc_2', 'h_eb_disc_2', '2026-12-04', -24.99, 'EUR', 'AMAZON PAYMENTS EUROPE S.C.A.', '028-9999999-8888888 AMZN Mktp DE', ?, 'BOOK', '2026-12-04T10:00:00Z')",
                (acc_id, uncat_id),
            ).lastrowid
            conn.execute(
                "INSERT INTO amazon_orders (order_id, order_date, product_name, asin, website, quantity, item_total, currency, dedup_hash, created_at) "
                "VALUES ('028-9999999-8888888', '2026-12-02', 'Kids Instant Camera Violet', 'B0FFFFFFFF', 'amazon.de', 1, 45.99, 'EUR', 'h_disc_cam', '2026-12-02T08:00:00Z')"
            )
            conn.execute(
                "INSERT INTO amazon_orders (order_id, order_date, product_name, asin, website, quantity, item_total, currency, dedup_hash, created_at) "
                "VALUES ('028-9999999-8888888', '2026-12-02', 'Monster Truck Toy', 'B0GGGGGGGG', 'amazon.de', 1, 24.99, 'EUR', 'h_disc_toy', '2026-12-02T08:00:00Z')"
            )

        rec_disc = client.post("/api/amazon/reconcile").json()
        assert rec_disc["matched_transactions"] == 2
        assert "Kids Instant Camera Violet" in client.get(f"/api/transactions/{disc_tx}").json()["description"]
        assert "Monster Truck Toy" in client.get(f"/api/transactions/{sib_tx}").json()["description"]


def test_cashflow_forecast_per_account_30_60_90_and_threshold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """30/60/90-day cashflow forecast projects per-account balances, quarterly bills, auto-incomes,
    standing transfers, alert thresholds, and enriches HA account sensors."""
    from datetime import date, timedelta
    import app.main as main_mod
    import app.routers as routers_mod
    import app.services.ha_notifier as hn_mod
    from app.config import settings
    from app.services.cashflow_forecast import project_occurrences

    today = date.today()

    # Unit check: project_occurrences never double-counts an event booked today
    occ_today = project_occurrences(today.isoformat(), "monthly", today, today + timedelta(days=40))
    assert len(occ_today) == 1
    assert occ_today[0] > today
    occ_weekly = project_occurrences((today - timedelta(days=3)).isoformat(), "weekly", today, today + timedelta(days=20))
    assert len(occ_weekly) == 3

    test_db = Database(tmp_path / "cashflow_fc.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(routers_mod, "_db_override", test_db, raising=False)

    # Helper to subtract exact calendar months cleanly
    def _months_ago(d: date, m: int, offset_days: int = 0) -> str:
        y = d.year
        mo = d.month - m
        while mo <= 0:
            mo += 12
            y -= 1
        import calendar
        day = min(d.day, calendar.monthrange(y, mo)[1])
        return (date(y, mo, day) + timedelta(days=offset_days)).isoformat()

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        logement_cat = cats["Logement & Crédit"]
        assur_cat = cats["Assurances & Santé"]
        revenus_cat = cats["Salaire & Revenus"]
        transfer_cat = cats["Virements internes"]

        acc_commun = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('Compte Commun', 'DKB', 'checking', 'DE89370400440532013000', 'EUR', 1200.0, 1, '2026-01-01T00:00:00Z')"
        ).lastrowid
        acc_perso = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('Compte Perso', 'DKB', 'checking', 'DE44500105175407324931', 'EUR', 2500.0, 1, '2026-01-01T00:00:00Z')"
        ).lastrowid

        def add_tx(acc: int, dh: str, dt: str, amt: float, cp: str, desc: str, cid: int) -> int:
            return conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, ?, ?, 'BOOK', '2026-01-01T00:00:00Z')",
                (acc, dh, dt, amt, cp, desc, cid),
            ).lastrowid

        # 1. Monthly mortgage (-900€) on Compte Commun: booked 1 month ago + 10 days -> next due in +10 days!
        add_tx(acc_commun, "m_old", _months_ago(today, 2, 10), -900.0, "Banque Immo", "Echeance credit", logement_cat)
        add_tx(acc_commun, "m_last", _months_ago(today, 1, 10), -900.0, "Banque Immo", "Echeance credit", logement_cat)

        # 2. Quarterly insurance (-250€) on Compte Commun: booked 3 months ago + 40 days -> next due in +40 days (outside 30d, inside 60d/90d!)
        add_tx(acc_commun, "q_old", _months_ago(today, 6, 40), -250.0, "Assurance Trim", "Cotisation", assur_cat)
        add_tx(acc_commun, "q_last", _months_ago(today, 3, 40), -250.0, "Assurance Trim", "Cotisation", assur_cat)

        # 3. Unregistered auto-detected monthly salary (+3000€) on Compte Perso: next due in +14 days
        add_tx(acc_perso, "sal_1", _months_ago(today, 2, 14), 3000.0, "Employeur SA", "Salaire mensuel", revenus_cat)
        add_tx(acc_perso, "sal_2", _months_ago(today, 1, 14), 3000.0, "Employeur SA", "Salaire mensuel", revenus_cat)

        # 4. Monthly standing internal transfer (Perso -> Commun, 1500€): next due in +18 days (AFTER the -900€ dip!)
        add_tx(acc_perso, "tr_out_1", _months_ago(today, 2, 18), -1500.0, "Compte Commun", "Alimentation commun", transfer_cat)
        add_tx(acc_perso, "tr_out_2", _months_ago(today, 1, 18), -1500.0, "Compte Commun", "Alimentation commun", transfer_cat)
        add_tx(acc_commun, "tr_in_1", _months_ago(today, 2, 18), 1500.0, "Compte Perso", "Alimentation commun", transfer_cat)
        add_tx(acc_commun, "tr_in_2", _months_ago(today, 1, 18), 1500.0, "Compte Perso", "Alimentation commun", transfer_cat)

        # Confirm the 2 recurring expenses in recurring_items
        conn.execute(
            "INSERT INTO recurring_items (name, match_pattern, direction, frequency, expected_amount, category_id, next_expected_date, is_active, created_at) "
            "VALUES ('Banque Immo', 'banque immo', 'expense', 'monthly', 900.0, ?, ?, 1, '2026-01-01T00:00:00Z')",
            (logement_cat, (today + timedelta(days=10)).isoformat()),
        )
        conn.execute(
            "INSERT INTO recurring_items (name, match_pattern, direction, frequency, expected_amount, category_id, next_expected_date, is_active, created_at) "
            "VALUES ('Assurance Trim', 'assurance trim', 'expense', 'quarterly', 250.0, ?, ?, 1, '2026-01-01T00:00:00Z')",
            (assur_cat, (today + timedelta(days=40)).isoformat()),
        )

    with TestClient(main_mod.app) as client:
        # 1. 30-day forecast on Compte Commun
        fc30 = client.get(f"/api/cashflow/forecast?days=30&account_id={acc_commun}").json()
        assert fc30["days"] == 30
        assert fc30["selected_account_id"] == acc_commun
        assert fc30["summary"]["starting_balance"] == pytest.approx(1200.0)
        assert fc30["summary"]["min_balance"] == pytest.approx(300.0)  # 1200 - 900 dip before +1500 transfer
        assert fc30["summary"]["ending_balance"] == pytest.approx(1800.0)  # 1200 - 900 + 1500
        ev_names_30 = [e["name"] for e in fc30["events"]]
        assert "Banque Immo" in ev_names_30
        assert any("Compte Perso" in n for n in ev_names_30)  # Standing transfer inflow detected for single-account view
        assert "Assurance Trim" not in ev_names_30  # Due at +40d, outside 30d
        assert "Employeur SA" not in ev_names_30  # On Compte Perso, not Compte Commun

        # 2. 60-day forecast on Compte Commun includes the quarterly insurance at +40d
        fc60 = client.get(f"/api/cashflow/forecast?days=60&account_id={acc_commun}").json()
        ev_names_60 = [e["name"] for e in fc60["events"]]
        assert "Assurance Trim" in ev_names_60

        # 3. 90-day global forecast (all accounts): cancels internal standing transfers, includes auto-detected salary
        fc90_all = client.get("/api/cashflow/forecast?days=90&include_detected_incomes=true").json()
        assert fc90_all["selected_account_id"] is None
        assert fc90_all["summary"]["starting_balance"] == pytest.approx(3700.0)
        assert any(e["name"] == "Employeur SA" and e["source_kind"] == "detected_income" for e in fc90_all["events"])
        assert not any(e["source_kind"] == "detected_transfer" for e in fc90_all["events"])

        fc90_no_auto = client.get("/api/cashflow/forecast?days=90&include_detected_incomes=false").json()
        assert not any(e["source_kind"] == "detected_income" for e in fc90_no_auto["events"])

        # 4. Persist alert threshold (500€) on Compte Commun -> triggers below_threshold on the 300€ dip
        r_thr = client.post("/api/cashflow/threshold", json={"account_id": acc_commun, "threshold": 500.0})
        assert r_thr.status_code == 200
        assert r_thr.json()["threshold"] == pytest.approx(500.0)

        fc30_alert = client.get(f"/api/cashflow/forecast?days=30&account_id={acc_commun}").json()
        assert fc30_alert["threshold"] == pytest.approx(500.0)
        assert fc30_alert["summary"]["below_threshold"] is True
        assert fc30_alert["summary"]["first_breach_date"] == fc30_alert["summary"]["min_balance_date"]

        # 5. HA notifier enriches per-account sensors with 30d forecast & alert threshold attributes
        posted: dict[str, dict] = {}

        class DummyResp:
            status_code = 200

        class DummyClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, json=None, headers=None):
                posted[url.rsplit("/states/", 1)[-1]] = json
                return DummyResp()

        monkeypatch.setattr(settings, "supervisor_token", "fake_token")
        monkeypatch.setattr(settings, "ha_publish_sensors", True)
        monkeypatch.setattr(hn_mod.httpx, "Client", DummyClient)

        ok = hn_mod.HomeAssistantNotifier().publish_all_from_db(
            test_db,
            {"cash_total": 3700.0, "investments_total": 0.0, "real_estate_total": 0.0, "loans_total": 0.0, "net_worth": 3700.0},
        )
        assert ok is True
        cc_attrs = posted["sensor.hafinance_account_compte_commun"]["attributes"]
        assert cc_attrs["projected_30d_balance"] == pytest.approx(1800.0)
        assert cc_attrs["projected_min_30d_balance"] == pytest.approx(300.0)
        assert cc_attrs["alert_threshold"] == pytest.approx(500.0)
        assert cc_attrs["below_threshold_30d"] is True

        # 6. Clearing threshold works cleanly
        r_clr = client.post("/api/cashflow/threshold", json={"account_id": acc_commun, "threshold": None})
        assert r_clr.status_code == 200
        assert r_clr.json()["threshold"] is None


def test_recurring_income_bonus_asymmetric_tolerance(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Salaries with occasional large bonuses (>30% above base) stay linked to recurring income,
    never go overdue, reject tiny expense reimbursements mixed in, and project conservatively at base salary."""
    import calendar
    from datetime import date, timedelta
    import app.main as main_mod
    import app.routers as routers_mod

    today = date.today()

    def _months_ago(d: date, m: int, offset_days: int = 0) -> str:
        y = d.year
        mo = d.month - m
        while mo <= 0:
            mo += 12
            y -= 1
        day = min(d.day, calendar.monthrange(y, mo)[1])
        return (date(y, mo, day) + timedelta(days=offset_days)).isoformat()

    test_db = Database(tmp_path / "bonus_inc.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(routers_mod, "_db_override", test_db, raising=False)

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        sal_cat = cats["Salaire & Revenus"]
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, is_active, created_at) "
            "VALUES ('Compte Perso', 'DKB', 'checking', 'EUR', 3000.0, 1, '2026-01-01T00:00:00Z')"
        ).lastrowid

        def add_tx(dh: str, dt: str, amt: float, desc: str) -> int:
            return conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', 'AeroGroup GmbH', ?, ?, 'BOOK', '2026-01-01T00:00:00Z')",
                (acc_id, dh, dt, amt, desc, sal_cat),
            ).lastrowid

        # 3 normal base salaries (4500€) + 1 large bonus month (+60% = 7200€, most recent!) + 1 tiny 45€ expense reimbursement
        s1 = add_tx("s1", _months_ago(today, 4, 12), 4500.0, "Gehalt normal 1")
        s2 = add_tx("s2", _months_ago(today, 3, 12), 4520.0, "Gehalt normal 2")
        s3 = add_tx("s3", _months_ago(today, 2, 12), 4500.0, "Gehalt normal 3")
        s_bonus = add_tx("s4", _months_ago(today, 1, 12), 7200.0, "Gehalt + Bonus annuel")
        tiny_refund = add_tx("s_ref", _months_ago(today, 1, 5), 45.0, "Note de frais train")

    with TestClient(main_mod.app) as client:
        # 1. Auto-detected cashflow forecast includes the bonus month for last_date, yet projects conservative base (~4500€)!
        fc_auto = client.get(f"/api/cashflow/forecast?days=30&account_id={acc_id}&include_detected_incomes=true").json()
        sal_evs = [e for e in fc_auto["events"] if "AeroGroup" in e["name"]]
        assert len(sal_evs) == 1
        assert sal_evs[0]["amount"] == pytest.approx(4500.0, abs=25.0)  # Conservative base, NOT 7200€!

        # 2. Mixing a tiny 45€ expense claim with a 4500€ salary MUST still be rejected (>5x ratio)
        bad = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [s1, tiny_refund]}).json()
        assert bad["valid"] is False

        # 3. Selecting normal salary + bonus month (+60%) is ALLOWED for incomes, with conservative base & bonus_warning!
        prev = client.post("/api/recurring/from-transactions/preview", json={"tx_ids": [s1, s2, s_bonus]}).json()
        assert prev["valid"] is True
        assert prev["direction"] == "income"
        assert prev["expected_amount"] == pytest.approx(4510.0)
        assert prev["bonus_warning"] is not None

        # 4. Confirm the recurring salary -> overview attaches ALL 4 salary months (including 7200€ bonus),
        #    excludes the 45€ tiny reimbursement, and keeps is_overdue=False!
        created = client.post(
            "/api/recurring/from-transactions",
            json={"tx_ids": [s1, s2, s_bonus], "name": "Salaire AeroGroup", "frequency": "monthly"},
        )
        assert created.status_code == 200

        ov = client.get("/api/recurring?months=12").json()
        sal_item = next(i for i in ov["confirmed_incomes"] if i["name"] == "Salaire AeroGroup")
        assert sal_item["occurrences"] == 4
        assert sal_item["is_overdue"] is False
        matched_amts = sorted(float(t["amount"]) for t in sal_item["transactions"])
        assert matched_amts == [4500.0, 4500.0, 4520.0, 7200.0]  # Bonus included, 45€ excluded!

        # 5. Forecast uses the confirmed conservative base (4510€) at next month's date
        fc_conf = client.get(f"/api/cashflow/forecast?days=30&account_id={acc_id}").json()
        conf_evs = [e for e in fc_conf["events"] if e["name"] == "Salaire AeroGroup"]
        assert len(conf_evs) == 1
        assert conf_evs[0]["amount"] == pytest.approx(4510.0)


def test_auto_classify_internal_and_brokerage_account_transfers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Automatic system `tx_type` classifies all 6 transaction types strictly from account IBANs / metadata
    without EVER overwriting user-customizable categories, supports filtering via /api/transactions?tx_types=...,
    and drives Analytics transfer/investment exclusion independently of categories."""
    import json as _json
    import app.main as main_mod
    import app.routers as routers_mod
    from app.services.tx_types import TransactionTypeService

    test_db = Database(tmp_path / "auto_transfers.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(routers_mod, "_db_override", test_db, raising=False)

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        inc_cid = cats["Salaire & Revenus"]
        uncat_cid = cats["Non catégorisé"]

        # Two checking + 1 savings (ING Extra-Konto) + 2 investment (IBAN & Depotnummer) + 1 loan account
        acc_perso = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('Compte Perso', 'DKB', 'checking', 'DE89370400440532013000', 'EUR', 2000, 1, '2026-01-01T00:00:00Z')"
        ).lastrowid
        acc_commun = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('Compte Commun', 'DKB', 'checking', 'DE44500105175407324931', 'EUR', 4000, 1, '2026-01-01T00:00:00Z')"
        ).lastrowid
        acc_extra = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('ING Extra-Konto', 'ING', 'savings', 'DE55500105175555111122', 'EUR', 1000, 1, '2026-01-01T00:00:00Z')"
        ).lastrowid
        conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('CTO Bourse', 'SG', 'investment', 'FR7630003012340001234567890', 'EUR', 15000, 1, '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('ING Direkt-Depot', 'ING', 'investment', '8020999888', 'EUR', 25000, 1, '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('ING Credit', 'ING', 'loan', 'DE12500105170648489890', 'EUR', -300000, 1, '2026-01-01T00:00:00Z')"
        )

    # 1. Instant TransactionTypeService.classify_single checks
    tt_svc = TransactionTypeService(test_db)
    # Checking <-> Checking => virement_interne
    assert (
        tt_svc.classify_single(
            account_id=acc_perso,
            amount=-175.0,
            counterparty="Compte Commun",
            description="PMNT ponctuel",
            raw_json=_json.dumps({"debtor_account": {"iban": "DE89370400440532013000"}, "creditor_account": {"iban": "DE44500105175407324931"}}),
        )
        == "virement_interne"
    )
    # Checking -> Savings (Extra-Konto) & Savings -> Checking => virement_interne
    assert (
        tt_svc.classify_single(
            account_id=acc_perso,
            amount=-500.0,
            counterparty="ING Extra-Konto",
            raw_json=_json.dumps({"creditor_account": {"iban": "DE55500105175555111122"}}),
        )
        == "virement_interne"
    )
    assert (
        tt_svc.classify_single(
            account_id=acc_extra,
            amount=-200.0,
            counterparty="DKB Perso",
            raw_json=_json.dumps({"creditor_account": {"iban": "DE89370400440532013000"}}),
        )
        == "virement_interne"
    )
    # Extra-Konto -> Wertpapierkauf (posting_text!) => achat_actions
    assert (
        tt_svc.classify_single(
            account_id=acc_extra,
            amount=-300.0,
            counterparty="ING",
            description="ISIN IE00B4L5Y983",
            raw_json=_json.dumps({"source": "ing_fints", "posting_text": "Wertpapierkauf"}),
        )
        == "achat_actions"
    )
    # Wertpapiergutschrift -> Extra-Konto => vente_actions
    assert (
        tt_svc.classify_single(
            account_id=acc_extra,
            amount=1200.0,
            counterparty="ING",
            description="Verkauf ETF",
            raw_json=_json.dumps({"source": "ing_fints", "posting_text": "Wertpapiergutschrift"}),
        )
        == "vente_actions"
    )
    # Dividends / interest on Extra-Konto => entree (NOT vente_actions!)
    assert (
        tt_svc.classify_single(
            account_id=acc_extra,
            amount=18.50,
            counterparty="ING",
            description="Zinsabrechnung Q4",
            raw_json=_json.dumps({"source": "ing_fints", "posting_text": "Zinsgutschrift"}),
        )
        == "entree"
    )
    # Checking -> Loan IBAN => remboursement_credit
    assert (
        tt_svc.classify_single(
            account_id=acc_commun,
            amount=-2525.42,
            counterparty="ING",
            description="Virement mensuel",
            raw_json=_json.dumps({"creditor_account": {"iban": "DE12500105170648489890"}}),
        )
        == "remboursement_credit"
    )
    # External debit => achat; external credit => entree
    assert tt_svc.classify_single(account_id=acc_commun, amount=-45.0, counterparty="REWE", description="Courses") == "achat"
    assert (
        tt_svc.classify_single(
            account_id=acc_commun,
            amount=1200.0,
            counterparty="Conjoint",
            raw_json=_json.dumps({"debtor_account": {"iban": "DE99500105170000111222"}}),
        )
        == "entree"
    )

    with test_db.session() as conn:
        def add_tx(acc: int, dh: str, dt: str, amt: float, cp: str, desc: str, cid: int, raw: dict | None = None) -> int:
            return conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, raw_json, status, created_at) "
                "VALUES (?, ?, ?, ?, 'EUR', ?, ?, ?, ?, 'BOOK', '2026-01-01T00:00:00Z')",
                (acc, dh, dt, amt, cp, desc, cid, _json.dumps(raw) if raw else None),
            ).lastrowid

        # +3900€ on Commun has custom income category (inc_cid) -> tx_type MUST be virement_interne, category MUST STAY inc_cid!
        tx_int_in = add_tx(
            acc_commun, "i1", "2026-11-30", 3900.0, "Perso", "PMNT", inc_cid,
            {"debtor_account": {"iban": "DE89370400440532013000"}, "creditor_account": {"iban": "DE44500105175407324931"}},
        )
        tx_int_out = add_tx(
            acc_perso, "i2", "2026-11-30", -3900.0, "Commun", "PMNT", uncat_cid,
            {"debtor_account": {"iban": "DE89370400440532013000"}, "creditor_account": {"iban": "DE44500105175407324931"}},
        )
        # Legacy one-off transfer without IBAN -> mirror-pair fallback sets tx_type=virement_interne without altering category!
        tx_mir_out = add_tx(acc_perso, "m1", "2026-10-12", -240.0, "Umbuchung", "Remboursement", uncat_cid)
        tx_mir_in = add_tx(acc_commun, "m2", "2026-10-13", 240.0, "Perso", "Remboursement", inc_cid)
        # Securities purchase & sale on Extra-Konto
        tx_buy_etf = add_tx(
            acc_extra, "b1", "2026-11-05", -600.0, "ING", "ETF World", uncat_cid,
            {"source": "ing_fints", "posting_text": "Wertpapierkauf"},
        )
        tx_sell_etf = add_tx(
            acc_extra, "b2", "2026-11-10", 800.0, "ING", "ETF World", uncat_cid,
            {"source": "ing_fints", "posting_text": "Wertpapiergutschrift"},
        )
        # External spouse contribution (entree) + external supermarket purchase (achat) + loan repayment
        tx_ext = add_tx(
            acc_commun, "e1", "2026-11-28", 1200.0, "Conjoint", "Participation foyer", inc_cid,
            {"debtor_account": {"iban": "DE99500105170000111222"}},
        )
        tx_shop = add_tx(acc_commun, "s1", "2026-11-15", -95.0, "REWE", "Courses", uncat_cid)
        tx_loan = add_tx(
            acc_commun, "l1", "2026-11-30", -2525.42, "ING", "Virement mensuel", uncat_cid,
            {"creditor_account": {"iban": "DE12500105170648489890"}},
        )

    with TestClient(main_mod.app) as client:
        # PATCH /api/accounts/{id} updates IBAN cleanly (and syncs linked loan_iban for loan accounts)
        loan_created = client.post(
            "/api/loans",
            json={
                "name": "Baufinanzierung 2",
                "institution": "ING",
                "initial_principal": 100000,
                "annual_interest_rate": 3.5,
                "monthly_payment": 800,
                "start_date": "2026-01-01",
                "loan_iban": "DE77 5001 0517 0000 9999 88",
            },
        ).json()
        accs_now = client.get("/api/accounts").json()
        loan2_acc = next(a for a in accs_now if a["id"] == loan_created["account_id"])
        assert loan2_acc["iban"] == "DE77500105170000999988"

        patched_acc = client.patch(
            f"/api/accounts/{loan2_acc['id']}",
            json={"iban": "DE77 5001 0517 0000 1111 22"},
        )
        assert patched_acc.status_code == 200
        assert patched_acc.json()["iban"] == "DE77500105170000111122"
        loans_now = client.get("/api/loans").json()
        loan2_reloaded = next(l for l in loans_now if l["id"] == loan_created["id"])
        assert loan2_reloaded["loan_iban"] == "DE77500105170000111122"

        # Recompute types -> sets tx_type on all 9 rows, NEVER overwrites custom categories!
        res = client.post("/api/transactions/recompute-types")
        assert res.status_code == 200
        counts = res.json()["counts"]
        assert counts["virement_interne"] == 4
        assert counts["achat_actions"] == 1
        assert counts["vente_actions"] == 1
        assert counts["remboursement_credit"] == 1
        assert counts["achat"] == 1
        assert counts["entree"] == 1

        d_int_in = client.get(f"/api/transactions/{tx_int_in}").json()
        assert d_int_in["tx_type"] == "virement_interne"
        assert d_int_in["category_id"] == inc_cid  # Custom category 100% preserved!
        assert client.get(f"/api/transactions/{tx_int_out}").json()["tx_type"] == "virement_interne"
        assert client.get(f"/api/transactions/{tx_mir_out}").json()["tx_type"] == "virement_interne"
        assert client.get(f"/api/transactions/{tx_mir_in}").json()["tx_type"] == "virement_interne"
        assert client.get(f"/api/transactions/{tx_buy_etf}").json()["tx_type"] == "achat_actions"
        assert client.get(f"/api/transactions/{tx_sell_etf}").json()["tx_type"] == "vente_actions"
        assert client.get(f"/api/transactions/{tx_loan}").json()["tx_type"] == "remboursement_credit"
        assert client.get(f"/api/transactions/{tx_shop}").json()["tx_type"] == "achat"
        assert client.get(f"/api/transactions/{tx_ext}").json()["tx_type"] == "entree"

        # Multi-type filter on GET /api/transactions?tx_types=...
        r_flt = client.get("/api/transactions?tx_types=achat_actions,vente_actions").json()
        assert r_flt["total"] == 2
        assert {it["id"] for it in r_flt["items"]} == {tx_buy_etf, tx_sell_etf}

        # Analytics excludes virement_interne by tx_type EVEN THOUGH tx_int_in has custom category inc_cid!
        an_all = client.get("/api/analytics?period=all&exclude_transfers=true&exclude_investments=true").json()
        assert an_all["summary"]["total_income"] == pytest.approx(1200.0)  # Only tx_ext (0 double counting of 3900€ or 800€ sale!)
        assert an_all["summary"]["total_expenses"] == pytest.approx(2525.42 + 95.0)  # Only loan + REWE (0 internal or ETF buy!)


def test_ing_fints_extra_konto_and_direkt_depot_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """ING FinTS connector syncs Extra-Konto (balance + MT940 transactions with internal/investment auto-cat)
    and Direkt-Depot holdings (routing by Depotnummer, incremental Sparplan buy delta preserving PRU, 0 dupes)."""
    from datetime import date
    from decimal import Decimal
    from types import SimpleNamespace
    import app.main as main_mod
    import app.routers as routers_mod
    from app.connectors.ing_fints import IngFinTSConnector, classify_ing_fints_account

    test_db = Database(tmp_path / "ing_fints.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(routers_mod, "_db_override", test_db, raising=False)

    # Account type classification checks
    assert classify_ing_fints_account({"product_name": "Extra-Konto"}) == "savings"
    assert classify_ing_fints_account({"product_name": "Direkt-Depot"}) == "investment"
    assert classify_ing_fints_account({"product_name": "Baufinanzierung"}) == "loan"

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        transfer_cid = cats["Virements internes"]
        inv_cid = cats["Épargne & Investissement"]

        # Pre-existing DKB checking account + ING Direkt-Depot (matched by Depotnummer 8020111222!)
        conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('DKB Perso', 'DKB', 'checking', 'DE89370400440532013000', 'EUR', 3000.0, 1, '2026-01-01T00:00:00Z')"
        )
        depot_acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, is_active, created_at) "
            "VALUES ('Mon Direkt-Depot', 'ING', 'investment', '8020111222', 'EUR', 0.0, 1, '2026-01-01T00:00:00Z')"
        ).lastrowid

    # Build a realistic mock FinTS3PinTanClient
    sync_round = {"n": 1}

    class FakeFinTSClient:
        init_tan_response = None
        selected_tan_medium = ""

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_current_tan_mechanism(self):
            return "900"

        def is_tan_media_required(self):
            return False

        def deconstruct(self, including_private=False):
            return b"cached-state"

        def get_information(self):
            return {
                "bank": {"name": "ING"},
                "accounts": [
                    {
                        "account_number": "5555111122",
                        "iban": "DE55500105175555111122",
                        "product_name": "Extra-Konto",
                        "owner_name": ["Max Mustermann"],
                        "currency": "EUR",
                        "supported_operations": {},
                    },
                    {
                        "account_number": "8020111222",
                        "iban": "",
                        "product_name": "Direkt-Depot",
                        "owner_name": ["Max Mustermann"],
                        "currency": "EUR",
                        "supported_operations": {},
                    },
                    {
                        "account_number": "2012000099",
                        "iban": "DE12500105170648489890",
                        "product_name": "Baufinanzierung",
                        "owner_name": ["Max Mustermann"],
                        "currency": "EUR",
                        "supported_operations": {},
                    },
                ],
            }

        def get_sepa_accounts(self):
            return []

        def get_balance(self, sa):
            return SimpleNamespace(amount=SimpleNamespace(amount=Decimal("850.00"), currency="EUR"))

        def get_transactions(self, sa, start_date=None, end_date=None):
            return [
                SimpleNamespace(
                    data={
                        "date": date(2026, 12, 1),
                        "entry_date": date(2026, 12, 1),
                        "amount": SimpleNamespace(amount=Decimal("500.00"), currency="EUR"),
                        "applicant_name": "Max Mustermann",
                        "applicant_iban": "DE89370400440532013000",
                        "purpose": "Alimentation Extra-Konto",
                        "posting_text": "Gutschrift",
                    }
                ),
                SimpleNamespace(
                    data={
                        "date": date(2026, 12, 2),
                        "entry_date": date(2026, 12, 2),
                        "amount": SimpleNamespace(amount=Decimal("-300.00"), currency="EUR"),
                        "applicant_name": "ING-DiBa",
                        "purpose": "Wertpapierkauf Sparplan ISIN IE00B4L5Y983 Depot 8020111222",
                        "posting_text": "Wertpapierabrechnung",
                    }
                ),
            ]

        def get_holdings(self, sa):
            if sync_round["n"] == 1:
                return [
                    SimpleNamespace(
                        ISIN="IE00B4L5Y983",
                        name="iShares Core MSCI World UCITS ETF",
                        pieces=Decimal("10.0"),
                        market_value=Decimal("100.00"),
                        total_value=Decimal("1000.00"),
                        acquisitionprice=Decimal("80.00"),
                        value_symbol="EUR",
                        valuation_date=date(2026, 12, 10),
                    )
                ]
            # Round 2: Sparplan executed -> +3 shares bought at 105€ (new weighted PRU = (800 + 315) / 13 = 85.769231€)
            return [
                SimpleNamespace(
                    ISIN="IE00B4L5Y983",
                    name="iShares Core MSCI World UCITS ETF",
                    pieces=Decimal("13.0"),
                    market_value=Decimal("105.00"),
                    total_value=Decimal("1365.00"),
                    acquisitionprice=Decimal("85.769231"),
                    value_symbol="EUR",
                    valuation_date=date(2026, 12, 15),
                )
            ]

    monkeypatch.setattr(IngFinTSConnector, "_build_client", lambda self, from_data=None: FakeFinTSClient())

    with TestClient(main_mod.app) as client:
        # 1. Config persistence (PIN never leaked)
        r_cfg = client.post(
            "/api/ing-fints/config",
            json={"user_id": "max_ing", "pin": "secret123", "product_id": "TEST-PROD", "enabled": True},
        )
        assert r_cfg.status_code == 200
        cfg = r_cfg.json()
        assert cfg["configured"] is True
        assert cfg["pin_configured"] is True
        assert "secret123" not in str(cfg)

        # 2. Test connection discovers Extra-Konto + Direkt-Depot (and ignores Baufinanzierung during sync)
        r_test = client.post("/api/ing-fints/test")
        assert r_test.status_code == 200
        tb = r_test.json()
        assert tb["ok"] is True
        assert tb["cash_accounts_count"] == 1
        assert tb["depots_count"] == 1

        # 3. Sync Round 1: creates Extra-Konto (savings, 850€), imports 2 tx (auto-cat!), and populates existing Direkt-Depot
        r_s1 = client.post("/api/ing-fints/sync?days_back=90").json()
        assert r_s1["status"] == "success"
        assert r_s1["transactions_imported"] == 2
        assert r_s1["trades_added"] == 1
        assert r_s1["depots"][0]["account_id"] == depot_acc_id  # Routed to existing account by Depotnummer!

        # Verify Extra-Konto transactions get exact automatic tx_type:
        # DKB->Extra-Konto = virement_interne, Wertpapierkauf = achat_actions!
        extra_id = r_s1["cash_accounts"][0]["account_id"]
        extra_txs = client.get(f"/api/transactions?account_id={extra_id}").json()["items"]
        tx_in = next(t for t in extra_txs if t["amount"] > 0)
        tx_buy = next(t for t in extra_txs if t["amount"] < 0)
        assert tx_in["tx_type"] == "virement_interne"
        assert tx_buy["tx_type"] == "achat_actions"

        # Outgoing checking (DKB) -> savings (ING Extra-Konto) debit is tx_type='virement_interne'
        # (categories remain user-customizable and untouched by recompute-types!)
        with test_db.session() as conn:
            dkb_id = conn.execute("SELECT id FROM accounts WHERE name = 'DKB Perso'").fetchone()["id"]
            uncat_cid = cats["Non catégorisé"]
            dkb_to_extra_tx = conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, raw_json, status, created_at) "
                "VALUES (?, 'dkb_extra_1', '2026-12-01', -500.0, 'EUR', 'ING Extra-Konto', 'Epargne mensuelle', ?, ?, 'BOOK', '2026-12-01T00:00:00Z')",
                (dkb_id, uncat_cid, '{"creditor_account":{"iban":"DE55500105175555111122"}}'),
            ).lastrowid

        det_tr = client.post("/api/transactions/recompute-types").json()
        assert det_tr["counts"]["virement_interne"] == 2
        assert det_tr["counts"]["achat_actions"] == 1
        d_dkb_ex = client.get(f"/api/transactions/{dkb_to_extra_tx}").json()
        assert d_dkb_ex["tx_type"] == "virement_interne"
        assert d_dkb_ex["category_id"] == uncat_cid  # User category never overwritten!

        pf1 = client.get(f"/api/investments/portfolio?account_id={depot_acc_id}").json()
        assert len(pf1["holdings"]) == 1
        assert pf1["holdings"][0]["quantity"] == pytest.approx(10.0)
        assert pf1["total_cost"] == pytest.approx(800.0)
        assert pf1["total_value"] == pytest.approx(1000.0)

        # 4. Sync Round 2 (Sparplan +3 shares): adds ONLY the +3 share buy trade, preserving initial PRU!
        sync_round["n"] = 2
        r_s2 = client.post("/api/ing-fints/sync?days_back=90").json()
        assert r_s2["transactions_imported"] == 0  # 0 duplicate Extra-Konto transactions!
        assert r_s2["trades_added"] == 1  # Incremental +3 share buy!

        pf2 = client.get(f"/api/investments/portfolio?account_id={depot_acc_id}").json()
        assert pf2["holdings"][0]["quantity"] == pytest.approx(13.0)
        assert pf2["total_cost"] == pytest.approx(1115.0, abs=0.2)  # 800 + 3*105!
        assert pf2["total_value"] == pytest.approx(1365.0)

        # 5. Re-running Round 2 is strictly idempotent (0 new trades, 0 new transactions!)
        r_s3 = client.post("/api/ing-fints/sync?days_back=90").json()
        assert r_s3["transactions_imported"] == 0
        assert r_s3["trades_added"] == 0

        # 6. Clear PIN resets configured & enabled cleanly
        r_clr = client.delete("/api/ing-fints/pin").json()
        assert r_clr["pin_configured"] is False
        assert r_clr["configured"] is False
        assert r_clr["enabled"] is False


def test_init_db_migrates_legacy_transactions_table_without_tx_type(tmp_path: Path):
    """Existing pre-1.8.0 databases lacking `transactions.tx_type` must migrate cleanly on startup."""
    import sqlite3 as _sqlite3

    db_file = tmp_path / "legacy_pre_180.db"
    raw_conn = _sqlite3.connect(str(db_file))
    raw_conn.executescript(
        """
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            institution TEXT NOT NULL,
            account_type TEXT NOT NULL,
            iban TEXT,
            currency TEXT NOT NULL DEFAULT 'EUR',
            balance REAL NOT NULL DEFAULT 0.0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        CREATE TABLE transactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL,
            dedup_hash TEXT NOT NULL UNIQUE,
            booking_date TEXT NOT NULL,
            amount REAL NOT NULL,
            currency TEXT NOT NULL DEFAULT 'EUR',
            counterparty TEXT DEFAULT '',
            description TEXT DEFAULT '',
            category_id INTEGER,
            status TEXT NOT NULL DEFAULT 'BOOK',
            raw_json TEXT,
            created_at TEXT NOT NULL
        );
        """
    )
    raw_conn.commit()
    raw_conn.close()

    migrated = Database(db_file)
    migrated.init_db()
    with migrated.session() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
        assert "tx_type" in cols
        assert "notes" in cols
        idxs = {r["name"] for r in conn.execute("PRAGMA index_list(transactions)").fetchall()}
        assert "idx_tx_type" in idxs


def test_ai_auto_categorize_only_new_uncategorized_after_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Auto-AI sync categorizes ONLY newly imported uncategorized rows (id > before_max_id),
    skipping both old uncategorized history and new rows already matched by local rules."""
    import app.main as main_mod
    from app.services.ai_categorizer import GeminiCategorizerService

    test_db = Database(tmp_path / "ai_auto_new.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 2500, '2026-01-01T00:00:00Z')"
        ).lastrowid
        # 1. Pre-existing historical uncategorized tx (MUST NEVER be sent to Gemini!)
        old_tx_id = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'old-uncat', '2026-01-10', -42.0, 'EUR', 'OLD UNKNOWN SHOP', 'Old purchase', ?, 'BOOK', '2026-01-10T00:00:00Z')",
            (acc_id, cats["Non catégorisé"]),
        ).lastrowid

    svc = GeminiCategorizerService(test_db)
    svc.save_config(api_key="AIzaSyTestAutoNewKey12345", model="gemini-3.5-flash-lite", auto_categorize_new=False)

    before_max_id = svc.get_max_transaction_id()
    assert before_max_id == old_tx_id

    # Simulate new sync importing 2 rows: 1 already categorized by local rule, 1 still uncategorized
    with test_db.session() as conn:
        ruled_tx_id = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'new-ruled', '2026-12-20', -35.0, 'EUR', 'REWE MARKT', 'Einkauf', ?, 'BOOK', '2026-12-20T00:00:00Z')",
            (acc_id, cats["Courses & Alimentation"]),
        ).lastrowid
        new_uncat_tx_id = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'new-uncat', '2026-12-21', -19.90, 'EUR', 'LIBRAIRIE NOUVELLE', 'Roman poche', ?, 'BOOK', '2026-12-21T00:00:00Z')",
            (acc_id, cats["Non catégorisé"]),
        ).lastrowid

    called_prompts: list[str] = []

    def fake_call_gemini(prompt: str):
        called_prompts.append(prompt)
        return [{"id": 0, "category": "Loisirs & Voyages", "confidence": "high", "rule_pattern": "LIBRAIRIE"}]

    monkeypatch.setattr(svc, "_call_gemini", fake_call_gemini)

    # Disabled by default -> 0 calls to Gemini
    res_off = svc.auto_categorize_new_transactions(since_tx_id=before_max_id)
    assert res_off["enabled"] is False
    assert res_off["categorized"] == 0
    assert len(called_prompts) == 0

    # Enable via API endpoint and verify status reflects it
    with TestClient(main_mod.app) as client:
        r_cfg = client.post("/api/ai/config", json={"auto_categorize_new": True})
        assert r_cfg.status_code == 200
        assert r_cfg.json()["auto_categorize_new"] is True

    rules_before = 0
    with test_db.session() as conn:
        rules_before = conn.execute("SELECT COUNT(*) FROM categorization_rules").fetchone()[0]

    # Run auto-categorization for newly synced rows only
    res_on = svc.auto_categorize_new_transactions(since_tx_id=before_max_id)
    assert res_on["enabled"] is True
    assert res_on["considered"] == 1
    assert res_on["categorized"] == 1
    assert len(called_prompts) == 1
    payload_section = called_prompts[0].split("Éléments anonymisés à classer :\n", 1)[1]
    assert "LIBRAIRIE NOUVELLE" in payload_section
    assert "OLD UNKNOWN SHOP" not in payload_section
    assert "REWE MARKT" not in payload_section

    with test_db.session() as conn:
        old_cat = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (old_tx_id,)).fetchone()[0]
        ruled_cat = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (ruled_tx_id,)).fetchone()[0]
        new_cat = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (new_uncat_tx_id,)).fetchone()[0]
        rules_after = conn.execute("SELECT COUNT(*) FROM categorization_rules").fetchone()[0]
        run_row = conn.execute("SELECT * FROM sync_runs WHERE source = 'gemini_ai_auto' ORDER BY id DESC LIMIT 1").fetchone()

    assert old_cat == cats["Non catégorisé"]  # untouched
    assert ruled_cat == cats["Courses & Alimentation"]  # untouched
    assert new_cat == cats["Loisirs & Voyages"]  # categorized by AI!
    assert rules_after == rules_before  # no silent rules created
    assert run_row is not None and run_row["items_imported"] == 1


def test_patch_categorization_rule_updates_and_validates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """PATCH /api/rules/{id} edits name, pattern, category_id, and is_regex with validation."""
    import app.main as main_mod

    test_db = Database(tmp_path / "patch_rule.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, currency, balance, created_at) "
            "VALUES ('DKB', 'DKB', 'checking', 'EUR', 1000, '2026-01-01T00:00:00Z')"
        ).lastrowid
        tx_id = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, created_at) "
            "VALUES (?, 'r-tx1', '2026-12-10', -12.5, 'EUR', 'BOULANGERIE PAUL', 'Croissants', ?, 'BOOK', '2026-12-10T00:00:00Z')",
            (acc_id, cats["Non catégorisé"]),
        ).lastrowid

    with TestClient(main_mod.app) as client:
        r_new = client.post(
            "/api/rules",
            json={"name": "Boulangerie", "pattern": "BAECKEREI", "category_id": cats["Courses & Alimentation"]},
        )
        assert r_new.status_code == 200
        rule_id = r_new.json()["id"]

        # Invalid short pattern & invalid regex rejected
        assert client.patch(f"/api/rules/{rule_id}", json={"pattern": "X"}).status_code == 400
        assert client.patch(f"/api/rules/{rule_id}", json={"pattern": "[unclosed", "is_regex": True}).status_code == 400
        assert client.patch("/api/rules/999999", json={"name": "Ghost"}).status_code == 404

        # Valid edit: update name, regex pattern, and category
        r_upd = client.patch(
            f"/api/rules/{rule_id}",
            json={
                "name": "Boulangeries FR/DE",
                "pattern": "BAECKEREI|PAUL",
                "category_id": cats["Restaurants & Sorties"],
                "is_regex": True,
            },
        )
        assert r_upd.status_code == 200
        upd = r_upd.json()
        assert upd["name"] == "Boulangeries FR/DE"
        assert upd["pattern"] == "BAECKEREI|PAUL"
        assert upd["is_regex"] == 1
        assert upd["category_name"] == "Restaurants & Sorties"

        # Applying the edited rule matches BOULANGERIE PAUL
        r_apply = client.post(f"/api/rules/{rule_id}/apply?only_uncategorized=true")
        assert r_apply.status_code == 200
        assert r_apply.json()["updated"] == 1

    with test_db.session() as conn:
        tx_cat = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_id,)).fetchone()[0]
    assert tx_cat == cats["Restaurants & Sorties"]


def test_rules_with_iban_direction_and_amount_conditions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Rules support creditor_iban, debtor_iban, direction, amount_min/amount_max (with or without keyword)."""
    import json
    import app.main as main_mod

    test_db = Database(tmp_path / "rules_adv.db")
    test_db.init_db()
    monkeypatch.setattr(main_mod, "db", test_db)

    own_iban = "DE11120300001000000001"
    landlord_iban = "DE22500105175407324931"
    partner_iban = "DE33500105175407324999"

    with test_db.session() as conn:
        cats = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories").fetchall()}
        acc_id = conn.execute(
            "INSERT INTO accounts (name, institution, account_type, iban, currency, balance, created_at) "
            "VALUES ('Compte Commun', 'DKB', 'checking', ?, 'EUR', 4000, '2026-01-01T00:00:00Z')",
            (own_iban,),
        ).lastrowid

        # Tx 1: Debit to landlord IBAN (no keyword needed, debtor falls back to own_iban)
        raw_rent = json.dumps({"creditor_account": {"iban": landlord_iban}})
        tx_rent = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, raw_json, created_at) "
            "VALUES (?, 'adv-rent', '2026-12-01', -1450.0, 'EUR', 'M. Bailleur', 'Virement mensuel', ?, 'BOOK', ?, '2026-12-01T00:00:00Z')",
            (acc_id, cats["Non catégorisé"], raw_rent),
        ).lastrowid

        # Tx 2: Credit of 3900 EUR from partner IBAN (creditor falls back to own_iban)
        raw_contrib = json.dumps({"debtor_account": {"iban": partner_iban}})
        tx_contrib = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, raw_json, created_at) "
            "VALUES (?, 'adv-contrib', '2026-12-02', 3900.0, 'EUR', 'Conjoint', 'Virement', ?, 'BOOK', ?, '2026-12-02T00:00:00Z')",
            (acc_id, cats["Non catégorisé"], raw_contrib),
        ).lastrowid

        # Tx 3: Small 50 EUR credit from same partner IBAN (must NOT match amount_min=3500 rule)
        tx_small = conn.execute(
            "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, status, raw_json, created_at) "
            "VALUES (?, 'adv-small', '2026-12-03', 50.0, 'EUR', 'Conjoint', 'Remboursement resto', ?, 'BOOK', ?, '2026-12-03T00:00:00Z')",
            (acc_id, cats["Non catégorisé"], raw_contrib),
        ).lastrowid

    with TestClient(main_mod.app) as client:
        # Validation checks
        assert client.post("/api/rules", json={"name": "Empty", "category_id": cats["Logement & Crédit"]}).status_code == 400
        assert (
            client.post(
                "/api/rules",
                json={"name": "BadRange", "category_id": cats["Logement & Crédit"], "amount_min": 500, "amount_max": 100},
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/rules",
                json={"name": "BadIban", "category_id": cats["Logement & Crédit"], "creditor_iban": "DE1"},
            ).status_code
            == 400
        )

        # Rule 1: Pure creditor_iban + debtor_iban (own account) + debit, NO keyword
        r1 = client.post(
            "/api/rules",
            json={
                "name": "Loyer par IBAN",
                "pattern": "",
                "category_id": cats["Logement & Crédit"],
                "direction": "debit",
                "creditor_iban": "DE22 5001 0517 5407 3249 31",
                "debtor_iban": own_iban,
            },
        )
        assert r1.status_code == 200
        r1_data = r1.json()
        assert r1_data["creditor_iban"] == landlord_iban
        assert r1_data["debtor_iban"] == own_iban

        # Rule 2: debtor_iban + credit + amount range [3500, 4200]
        r2 = client.post(
            "/api/rules",
            json={
                "name": "Participation foyer",
                "pattern": "",
                "category_id": cats["Salaire & Revenus"],
                "direction": "credit",
                "debtor_iban": partner_iban,
                "amount_min": 3500.0,
                "amount_max": 4200.0,
            },
        )
        assert r2.status_code == 200
        r2_id = r2.json()["id"]

        # Apply all rules
        r_apply = client.post("/api/rules/apply?only_uncategorized=true")
        assert r_apply.status_code == 200
        assert r_apply.json()["updated"] == 2

        with test_db.session() as conn:
            c_rent = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_rent,)).fetchone()[0]
            c_contrib = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_contrib,)).fetchone()[0]
            c_small = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_small,)).fetchone()[0]
        assert c_rent == cats["Logement & Crédit"]
        assert c_contrib == cats["Salaire & Revenus"]
        assert c_small == cats["Non catégorisé"]  # 50 EUR outside [3500, 4200]

        # Patch Rule 2: clear amount_min & amount_max -> now matches tx_small too via applySingleRule
        r_patch = client.patch(
            f"/api/rules/{r2_id}",
            json={"amount_min": None, "amount_max": None},
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["amount_min"] is None
        assert r_patch.json()["amount_max"] is None

        r_single = client.post(f"/api/rules/{r2_id}/apply?only_uncategorized=true")
        assert r_single.status_code == 200
        assert r_single.json()["updated"] == 1

        with test_db.session() as conn:
            c_small_after = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_small,)).fetchone()[0]
        assert c_small_after == cats["Salaire & Revenus"]

        # Preview endpoint dry-runs without modifying any transaction
        r_prev = client.post(
            "/api/rules/preview",
            json={
                "pattern": "",
                "category_id": cats["Courses & Alimentation"],
                "direction": "credit",
                "debtor_iban": partner_iban,
                "amount_min": 1000.0,
            },
        )
        assert r_prev.status_code == 200
        prev = r_prev.json()
        assert prev["total_matched"] == 1
        assert prev["would_change"] == 1
        assert prev["items"][0]["id"] == tx_contrib
        assert prev["items"][0]["amount"] == 3900.0

        # DB untouched by preview
        with test_db.session() as conn:
            still_sal = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_contrib,)).fetchone()[0]
        assert still_sal == cats["Salaire & Revenus"]

        # Transaction detail exposes the active matching_rule so UI never creates duplicate rules
        det_rent = client.get(f"/api/transactions/{tx_rent}").json()
        assert det_rent["matching_rule"] is not None
        assert det_rent["matching_rule"]["name"] == "Loyer par IBAN"
        assert det_rent["matching_rule"]["category_name"] == "Logement & Crédit"
        assert len(det_rent["matching_rules"]) >= 1

        # Rule filtered by system tx_type (e.g. achat_actions) + validation
        assert client.post("/api/rules", json={"name": "BadType", "category_id": cats["Logement & Crédit"], "tx_type": "invalid_type"}).status_code == 400
        with test_db.session() as conn:
            tx_etf = conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, tx_type, status, created_at) "
                "VALUES (?, 'adv-etf', '2026-12-04', -500.0, 'EUR', 'ING Depot', 'Sparplan ETF', ?, 'achat_actions', 'BOOK', '2026-12-04T00:00:00Z')",
                (acc_id, cats["Non catégorisé"]),
            ).lastrowid
        r_type = client.post(
            "/api/rules",
            json={
                "name": "Achats actions auto",
                "pattern": "",
                "tx_type": "achat_actions",
                "category_id": cats["Épargne & Investissement"],
            },
        )
        assert r_type.status_code == 200
        r_type_id = r_type.json()["id"]
        assert client.post("/api/rules/preview", json={"tx_type": "achat_actions"}).json()["total_matched"] == 1
        assert client.post(f"/api/rules/{r_type_id}/apply?only_uncategorized=true").json()["updated"] == 1
        with test_db.session() as conn:
            c_etf = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_etf,)).fetchone()[0]
        assert c_etf == cats["Épargne & Investissement"]

        # Explicit apply_single_rule with overwrite=True MUST overwrite a positive credit
        # currently in "Remboursements & Retours" to the rule's target expense category (e.g. E.ON Guthaben)
        with test_db.session() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO categories (name, kind, color, icon) VALUES ('Remboursements & Retours', 'income', '#38bdf8', 'tag')"
            )
            refund_id = conn.execute("SELECT id FROM categories WHERE name = 'Remboursements & Retours'").fetchone()[0]
            tx_eon_credit = conn.execute(
                "INSERT INTO transactions (account_id, dedup_hash, booking_date, amount, currency, counterparty, description, category_id, tx_type, status, created_at) "
                "VALUES (?, 'adv-eon-credit', '2026-12-05', 145.0, 'EUR', 'E.ON Energie Deutschland', 'Guthaben Gas', ?, 'entree', 'BOOK', '2026-12-05T00:00:00Z')",
                (acc_id, refund_id),
            ).lastrowid
        r_eon = client.post(
            "/api/rules",
            json={"name": "E.ON gaz", "pattern": "E.ON", "category_id": cats["Logement & Crédit"]},
        )
        assert r_eon.status_code == 200
        r_eon_id = r_eon.json()["id"]
        assert client.post(f"/api/rules/{r_eon_id}/apply?only_uncategorized=false").json()["updated"] == 1
        with test_db.session() as conn:
            c_eon = conn.execute("SELECT category_id FROM transactions WHERE id = ?", (tx_eon_credit,)).fetchone()[0]
        assert c_eon == cats["Logement & Crédit"]
















