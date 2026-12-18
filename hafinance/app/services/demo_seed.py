"""Optional realistic demo dataset matching DKB x2 + ING ETF + ING Baufinanzierung + SG CTO."""

from __future__ import annotations

from datetime import date, timedelta

from app.database import Database, db as default_db, make_hash, utc_now_iso
from app.services.categorizer import CategorizerService
from app.services.loan_engine import LoanService
from app.services.market_prices import MarketPriceService


def seed_demo_data(database: Database | None = None) -> dict[str, int]:
    d = database or default_db
    now = utc_now_iso()
    today = date.today()

    # Clear previous demo rows first so seeding is idempotent
    clear_demo_data(d)

    with d.session() as conn:
        # 1. Accounts
        accounts_spec = [
            ("demo:dkb_perso", "DKB Girokonto Perso", "DKB", "checking", "DE89370400440532013000", 4820.45),
            ("demo:dkb_commun", "DKB Gemeinschaftskonto", "DKB", "checking", "DE75512108001245126199", 3190.80),
            ("demo:ing_depot", "ING Direkt-Depot (ETF)", "ING", "investment", "DE44500105175407324931", 0.0),
            ("demo:sg_cto", "Société Générale CTO", "Société Générale", "investment", "FR7630003012340005012345678", 0.0),
            ("demo:ing_baufi", "ING Baufinanzierung", "ING", "loan", "ING-BAUFI-001", -245000.0),
        ]
        acc_ids: dict[str, int] = {}
        for ext, name, inst, atype, iban, bal in accounts_spec:
            cur = conn.execute(
                """
                INSERT INTO accounts
                    (external_id, name, institution, account_type, iban, currency, balance, balance_updated_at, is_demo, created_at)
                VALUES (?, ?, ?, ?, ?, 'EUR', ?, ?, 1, ?)
                """,
                (ext, name, inst, atype, iban, bal, now, now),
            )
            acc_ids[ext] = int(cur.lastrowid)

        # 2. 4 months of realistic DKB transactions
        categorizer = CategorizerService(d)
        tx_templates = [
            ("demo:dkb_perso", 28, 4350.00, "Arbeitgeber GmbH", "GEHALT MONATSABRECHNUNG"),
            ("demo:dkb_perso", 2, -1350.00, "ING-DiBa Baufinanzierung", "RATE BAUFINANZIERUNG DARLEHEN"),
            ("demo:dkb_perso", 3, -600.00, "ING Direkt-Depot", "ETF SPARPLAN WERTPAPIER"),
            ("demo:dkb_perso", 5, -54.99, "Telekom Deutschland", "INTERNET GLASFASER + MOBILFUNK"),
            ("demo:dkb_perso", 7, -14.99, "Netflix International", "NETFLIX ABONNEMENT"),
            ("demo:dkb_perso", 10, -49.00, "DB Vertrieb GmbH", "DEUTSCHLANDTICKET"),
            ("demo:dkb_perso", 14, -128.40, "Vattenfall Europe", "ABSCHLAG STROM"),
            ("demo:dkb_commun", 4, -142.30, "REWE Markt", "EINKAUF LEBENSMITTEL"),
            ("demo:dkb_commun", 9, -87.65, "EDEKA Center", "WOCHENEINKAUF"),
            ("demo:dkb_commun", 12, -64.20, "DM-Drogerie Markt", "DROGERIE HAUSHALT"),
            ("demo:dkb_commun", 17, -95.10, "LIDL Dienstleistung", "EINKAUF"),
            ("demo:dkb_commun", 21, -78.50, "Bistro Le Petit Paris", "RESTAURANT DINER"),
            ("demo:dkb_commun", 24, -112.00, "Allianz Versicherung", "HAUSRAT HAFTPFLICHT VERSICHERUNG"),
        ]

        tx_count = 0
        for m_offset in range(4):
            base_month = (today.replace(day=1) - timedelta(days=m_offset * 30)).replace(day=1)
            for ext, day, amt, cp, desc in tx_templates:
                tx_date = base_month.replace(day=min(day, 28))
                if tx_date > today:
                    continue
                acc_id = acc_ids[ext]
                # Small realistic variance for groceries/restaurants
                adj_amt = round(amt * (1.0 + ((m_offset - 1.5) * 0.04 if abs(amt) < 200 and abs(amt) != 49 else 0)), 2)
                cat_id = categorizer.match_category_id(cp, desc, adj_amt)
                h = make_hash("demo_tx", acc_id, tx_date.isoformat(), f"{adj_amt:.2f}", cp)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO transactions
                        (account_id, external_id, dedup_hash, booking_date, value_date, amount, currency,
                         counterparty, description, category_id, status, is_demo, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'EUR', ?, ?, ?, 'BOOK', 1, ?)
                    """,
                    (acc_id, h[:16], h, tx_date.isoformat(), tx_date.isoformat(), adj_amt, cp, desc, cat_id, now),
                )
                tx_count += 1

        # 3. Securities & Investment Trades (ING ETF + SG CTO)
        secs = [
            ("IE00BK5BQT80", "VWCE.DE", "Vanguard FTSE All-World UCITS ETF (Acc)", "ETF", 131.40),
            ("IE00B4L5Y983", "EUNL.DE", "iShares Core MSCI World UCITS ETF", "ETF", 104.85),
            ("FR0000120073", "AI.PA", "Air Liquide S.A.", "Stock", 174.20),
            ("FR0000121014", "MC.PA", "LVMH Moët Hennessy Louis Vuitton", "Stock", 685.50),
            ("FR0000120271", "TTE.PA", "TotalEnergies SE", "Stock", 58.90),
        ]
        sec_ids: dict[str, int] = {}
        for isin, ticker, name, aclass, price in secs:
            conn.execute(
                """
                INSERT INTO securities (isin, ticker, name, asset_class, currency, last_price, last_price_date)
                VALUES (?, ?, ?, ?, 'EUR', ?, ?)
                ON CONFLICT(isin) DO UPDATE SET last_price = excluded.last_price, last_price_date = excluded.last_price_date
                """,
                (isin, ticker, name, aclass, price, today.isoformat()),
            )
            sec_ids[isin] = conn.execute("SELECT id FROM securities WHERE isin = ?", (isin,)).fetchone()["id"]

        trades = [
            ("demo:ing_depot", "IE00BK5BQT80", "2024-06-03", "buy", 180.0, 114.20, 0.0, 0.0, 20556.00, "Sparplan ING"),
            ("demo:ing_depot", "IE00BK5BQT80", "2025-06-03", "buy", 95.0, 122.50, 0.0, 0.0, 11637.50, "Sparplan ING"),
            ("demo:ing_depot", "IE00B4L5Y983", "2025-01-15", "buy", 110.0, 96.40, 0.0, 0.0, 10604.00, "Achat ING"),
            ("demo:sg_cto", "FR0000120073", "2023-09-12", "buy", 45.0, 152.00, 12.50, 0.0, 6852.50, "SG CTO"),
            ("demo:sg_cto", "FR0000121014", "2024-03-20", "buy", 10.0, 725.00, 15.00, 0.0, 7265.00, "SG CTO"),
            ("demo:sg_cto", "FR0000120271", "2024-05-10", "buy", 120.0, 61.80, 12.00, 0.0, 7428.00, "SG CTO"),
            ("demo:sg_cto", "FR0000120271", "2026-04-05", "dividend", 120.0, 0.79, 0.0, 28.44, 94.80, "Dividende SG"),
        ]
        for ext, isin, tdate, ttype, qty, uprice, fees, taxes, total, note in trades:
            h = make_hash("demo_trade", ext, isin, tdate, ttype, qty)
            conn.execute(
                """
                INSERT OR IGNORE INTO investment_trades
                    (account_id, security_id, trade_date, trade_type, quantity, unit_price,
                     fees, taxes, total_amount, currency, dedup_hash, notes, is_demo, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'EUR', ?, ?, 1, ?)
                """,
                (acc_ids[ext], sec_ids[isin], tdate, ttype, qty, uprice, fees, taxes, total, h, note, now),
            )

        # 4. ING Baufinanzierung Loan
        loan_cur = conn.execute(
            """
            INSERT INTO loans
                (account_id, name, institution, initial_principal, annual_interest_rate,
                 monthly_payment, start_date, fixed_rate_end_date, payment_day,
                 linked_checking_account_id, match_keyword, notes, is_demo)
            VALUES (?, 'ING Baufinanzierung', 'ING', 310000.0, 3.45, 1350.0, '2023-03-01', '2033-03-01', 2, ?, 'BAUFINANZIERUNG', 'Taux fixe 10 ans (Sollzinsbindung)', 1)
            """,
            (acc_ids["demo:ing_baufi"], acc_ids["demo:dkb_perso"]),
        )
        loan_id = int(loan_cur.lastrowid)
        conn.execute(
            """
            INSERT INTO loan_events (loan_id, event_date, event_type, amount, notes)
            VALUES (?, '2025-11-15', 'sondertilgung', 5000.0, 'Remboursement anticipé annuel (Sondertilgung)')
            """,
            (loan_id,),
        )

    MarketPriceService(d).recalculate_investment_account_balances()
    LoanService(d).get_all_loans_with_schedule()
    return {"accounts": len(accounts_spec), "transactions": tx_count, "trades": len(trades), "loans": 1}


def clear_demo_data(database: Database | None = None) -> dict[str, int]:
    d = database or default_db
    with d.session() as conn:
        t = conn.execute("DELETE FROM transactions WHERE is_demo = 1").rowcount
        tr = conn.execute("DELETE FROM investment_trades WHERE is_demo = 1").rowcount
        l = conn.execute("DELETE FROM loans WHERE is_demo = 1").rowcount
        a = conn.execute("DELETE FROM accounts WHERE is_demo = 1").rowcount
    return {"accounts_deleted": a, "transactions_deleted": t, "trades_deleted": tr, "loans_deleted": l}
