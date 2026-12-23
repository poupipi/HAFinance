"""SQLite persistence layer for HAFinance."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.config import settings


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def make_hash(*parts: Any) -> str:
    raw = "|".join("" if p is None else str(p).strip() for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bank_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    aspsp_name TEXT NOT NULL,
    aspsp_country TEXT NOT NULL DEFAULT 'DE',
    session_id TEXT,
    valid_until TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    raw_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connection_id INTEGER REFERENCES bank_connections(id) ON DELETE SET NULL,
    external_id TEXT UNIQUE,
    name TEXT NOT NULL,
    institution TEXT NOT NULL,
    account_type TEXT NOT NULL CHECK(account_type IN ('checking', 'savings', 'investment', 'loan')),
    iban TEXT,
    currency TEXT NOT NULL DEFAULT 'EUR',
    balance REAL NOT NULL DEFAULT 0.0,
    balance_updated_at TEXT,
    is_active INTEGER NOT NULL DEFAULT 1,
    is_demo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'expense' CHECK(kind IN ('expense', 'income', 'transfer', 'investment')),
    color TEXT NOT NULL DEFAULT '#64748b',
    icon TEXT NOT NULL DEFAULT 'tag'
);

CREATE TABLE IF NOT EXISTS categorization_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    pattern TEXT NOT NULL,
    match_field TEXT NOT NULL DEFAULT 'any' CHECK(match_field IN ('any', 'counterparty', 'description')),
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    priority INTEGER NOT NULL DEFAULT 100,
    is_regex INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    direction TEXT NOT NULL DEFAULT 'any',
    amount_min REAL,
    amount_max REAL,
    creditor_iban TEXT NOT NULL DEFAULT '',
    debtor_iban TEXT NOT NULL DEFAULT '',
    tx_type TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    external_id TEXT,
    dedup_hash TEXT NOT NULL UNIQUE,
    booking_date TEXT NOT NULL,
    value_date TEXT,
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'EUR',
    counterparty TEXT DEFAULT '',
    description TEXT DEFAULT '',
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    tx_type TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'BOOK',
    notes TEXT DEFAULT '',
    is_demo INTEGER NOT NULL DEFAULT 0,
    raw_json TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tx_account_date ON transactions(account_id, booking_date DESC);
CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(booking_date DESC);
CREATE INDEX IF NOT EXISTS idx_tx_category ON transactions(category_id);

CREATE TABLE IF NOT EXISTS securities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    isin TEXT NOT NULL UNIQUE,
    ticker TEXT,
    name TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'ETF',
    currency TEXT NOT NULL DEFAULT 'EUR',
    last_price REAL,
    last_price_date TEXT,
    provider TEXT DEFAULT 'yahoo'
);

CREATE TABLE IF NOT EXISTS investment_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    security_id INTEGER NOT NULL REFERENCES securities(id) ON DELETE CASCADE,
    trade_date TEXT NOT NULL,
    trade_type TEXT NOT NULL CHECK(trade_type IN ('buy', 'sell', 'dividend', 'fee', 'transfer_in')),
    quantity REAL NOT NULL DEFAULT 0.0,
    unit_price REAL NOT NULL DEFAULT 0.0,
    fees REAL NOT NULL DEFAULT 0.0,
    taxes REAL NOT NULL DEFAULT 0.0,
    total_amount REAL NOT NULL DEFAULT 0.0,
    currency TEXT NOT NULL DEFAULT 'EUR',
    source_file TEXT,
    dedup_hash TEXT NOT NULL UNIQUE,
    notes TEXT DEFAULT '',
    is_demo INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trades_account_date ON investment_trades(account_id, trade_date DESC);

CREATE TABLE IF NOT EXISTS price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    security_id INTEGER NOT NULL REFERENCES securities(id) ON DELETE CASCADE,
    price_date TEXT NOT NULL,
    close_price REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'EUR',
    UNIQUE(security_id, price_date)
);

CREATE TABLE IF NOT EXISTS loans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER UNIQUE REFERENCES accounts(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    institution TEXT NOT NULL,
    initial_principal REAL NOT NULL,
    annual_interest_rate REAL NOT NULL,
    monthly_payment REAL NOT NULL,
    start_date TEXT NOT NULL,
    fixed_rate_end_date TEXT,
    payment_day INTEGER NOT NULL DEFAULT 1,
    linked_checking_account_id INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
    loan_iban TEXT DEFAULT '',
    match_keyword TEXT DEFAULT 'ING',
    notes TEXT DEFAULT '',
    is_demo INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS loan_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    loan_id INTEGER NOT NULL REFERENCES loans(id) ON DELETE CASCADE,
    event_date TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK(event_type IN ('sondertilgung', 'rate_change', 'payment_change')),
    amount REAL NOT NULL DEFAULT 0.0,
    new_value REAL,
    notes TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS loan_scenarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    loan_id INTEGER NOT NULL REFERENCES loans(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    color TEXT NOT NULL DEFAULT '#10b981',
    annual_sondertilgung REAL NOT NULL DEFAULT 0.0,
    annual_sondertilgung_month INTEGER NOT NULL DEFAULT 6,
    max_annual_sondertilgung REAL,
    one_time_sondertilgung REAL NOT NULL DEFAULT 0.0,
    new_monthly_payment REAL,
    post_fixed_rate REAL,
    is_visible INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    items_imported INTEGER NOT NULL DEFAULT 0,
    items_skipped INTEGER NOT NULL DEFAULT 0,
    message TEXT DEFAULT '',
    details_json TEXT
);

CREATE TABLE IF NOT EXISTS net_worth_snapshots (
    snapshot_date TEXT PRIMARY KEY,
    cash_total REAL NOT NULL DEFAULT 0.0,
    investments_total REAL NOT NULL DEFAULT 0.0,
    real_estate_total REAL NOT NULL DEFAULT 0.0,
    loans_total REAL NOT NULL DEFAULT 0.0,
    net_worth REAL NOT NULL DEFAULT 0.0,
    details_json TEXT
);

CREATE TABLE IF NOT EXISTS amazon_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL,
    order_date TEXT NOT NULL,
    product_name TEXT NOT NULL,
    asin TEXT DEFAULT '',
    website TEXT DEFAULT 'amazon.de',
    quantity REAL NOT NULL DEFAULT 1.0,
    item_total REAL NOT NULL DEFAULT 0.0,
    currency TEXT NOT NULL DEFAULT 'EUR',
    matched_transaction_id INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    dedup_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_amazon_order_id ON amazon_orders(order_id);
CREATE INDEX IF NOT EXISTS idx_amazon_date ON amazon_orders(order_date DESC);

CREATE TABLE IF NOT EXISTS recurring_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    match_pattern TEXT NOT NULL UNIQUE,
    direction TEXT NOT NULL DEFAULT 'expense' CHECK(direction IN ('expense', 'income')),
    frequency TEXT NOT NULL CHECK(frequency IN ('weekly', 'monthly', 'quarterly', 'yearly')),
    expected_amount REAL NOT NULL DEFAULT 0.0,
    monthly_equivalent REAL NOT NULL DEFAULT 0.0,
    category_id INTEGER REFERENCES categories(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'confirmed' CHECK(status IN ('confirmed', 'ignored')),
    last_date TEXT,
    next_expected_date TEXT,
    occurrences INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ignored_duplicate_groups (
    group_key TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS real_estate_assets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    purchase_price REAL NOT NULL DEFAULT 0.0,
    estimated_value REAL NOT NULL DEFAULT 0.0,
    purchase_date TEXT,
    valuation_date TEXT,
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

DEFAULT_CATEGORIES = [
    ("Salaire & Revenus", "income", "#10b981", "wallet"),
    ("Logement & Crédit", "expense", "#ef4444", "home"),
    ("Courses & Alimentation", "expense", "#f59e0b", "shopping-cart"),
    ("Restaurants & Sorties", "expense", "#ec4899", "utensils"),
    ("Énergie & Charges", "expense", "#f97316", "zap"),
    ("Télécom & Abonnements", "expense", "#8b5cf6", "wifi"),
    ("Transports & Mobilité", "expense", "#06b6d4", "train"),
    ("Assurances & Santé", "expense", "#3b82f6", "shield"),
    ("Impôts & Taxes", "expense", "#64748b", "landmark"),
    ("Shopping & Maison", "expense", "#a855f7", "bag"),
    ("Loisirs & Voyages", "expense", "#14b8a6", "plane"),
    ("Épargne & Investissement", "investment", "#22c55e", "trending-up"),
    ("Virements internes", "transfer", "#94a3b8", "repeat"),
    ("Non catégorisé", "expense", "#475569", "help-circle"),
]

DEFAULT_RULES = [
    ("Supermarchés DE/FR", "REWE|EDEKA|LIDL|ALDI|KAUFLAND|PENNY|DM-DROGERIE|ROSSMANN|CARREFOUR|AUCHAN|LECLERC|MONOPRIX", "any", "Courses & Alimentation", 10, 1),
    ("Transports DB / BVG / SNCF", "DB VERTRIEB|DEUTSCHE BAHN|BVG|MVG|SNCF|UBER|TANKSTELLE|ARAL|SHELL", "any", "Transports & Mobilité", 20, 1),
    ("Télécom & Streaming", "TELEKOM|VODAFONE|O2|1&1|NETFLIX|SPOTIFY|DISNEY|AMAZON PRIME|APPLE.COM", "any", "Télécom & Abonnements", 30, 1),
    ("Énergie & Eau", "VATTENFALL|E.ON|ENBW|STADTWERKE|EDF|ENGIE|STROM|GAS", "any", "Énergie & Charges", 40, 1),
    ("Crédit Immo ING", "BAUFINANZIERUNG|DARLEHEN|HYPOTHEK|ING-DIBA.*KREDIT", "any", "Logement & Crédit", 15, 1),
    ("Loyer / Charges", "MIETE|HAUSGELD|NEBENKOSTEN|WEG", "any", "Logement & Crédit", 25, 1),
    ("Assurances", "ALLIANZ|HUK|AXA|ERGO|TECHNIKER KRANKENKASSE|AOK|BARMER|VERSICHERUNG", "any", "Assurances & Santé", 35, 1),
    ("Investissement / Sparplan", "WERTPAPIER|SPARPLAN|DIREKT-DEPOT|SOCIETE GENERALE", "any", "Épargne & Investissement", 20, 1),
    ("Salaire", "GEHALT|LOHN|SALAIRE|ENTGELTABRECHNUNG", "any", "Salaire & Revenus", 10, 1),
]


class Database:
    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or settings.db_path

    def connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    @contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_db(self) -> None:
        with self.session() as conn:
            conn.executescript(SCHEMA_SQL)
            # Safe idempotent migrations for existing databases
            loan_cols = {r["name"] for r in conn.execute("PRAGMA table_info(loans)").fetchall()}
            if "loan_iban" not in loan_cols:
                conn.execute("ALTER TABLE loans ADD COLUMN loan_iban TEXT DEFAULT ''")
            snap_cols = {r["name"] for r in conn.execute("PRAGMA table_info(net_worth_snapshots)").fetchall()}
            if "real_estate_total" not in snap_cols:
                conn.execute("ALTER TABLE net_worth_snapshots ADD COLUMN real_estate_total REAL NOT NULL DEFAULT 0.0")
            tx_cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)").fetchall()}
            if "notes" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN notes TEXT DEFAULT ''")
            if "tx_type" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN tx_type TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tx_type ON transactions(tx_type)")
            amz_cols = {r["name"] for r in conn.execute("PRAGMA table_info(amazon_orders)").fetchall()}
            if "asin" not in amz_cols:
                conn.execute("ALTER TABLE amazon_orders ADD COLUMN asin TEXT DEFAULT ''")
            if "website" not in amz_cols:
                conn.execute("ALTER TABLE amazon_orders ADD COLUMN website TEXT DEFAULT 'amazon.de'")
            rule_cols = {r["name"] for r in conn.execute("PRAGMA table_info(categorization_rules)").fetchall()}
            if "direction" not in rule_cols:
                conn.execute("ALTER TABLE categorization_rules ADD COLUMN direction TEXT NOT NULL DEFAULT 'any'")
            if "amount_min" not in rule_cols:
                conn.execute("ALTER TABLE categorization_rules ADD COLUMN amount_min REAL")
            if "amount_max" not in rule_cols:
                conn.execute("ALTER TABLE categorization_rules ADD COLUMN amount_max REAL")
            if "creditor_iban" not in rule_cols:
                conn.execute("ALTER TABLE categorization_rules ADD COLUMN creditor_iban TEXT NOT NULL DEFAULT ''")
            if "debtor_iban" not in rule_cols:
                conn.execute("ALTER TABLE categorization_rules ADD COLUMN debtor_iban TEXT NOT NULL DEFAULT ''")
            if "tx_type" not in rule_cols:
                conn.execute("ALTER TABLE categorization_rules ADD COLUMN tx_type TEXT NOT NULL DEFAULT ''")
            rec_cols = {r["name"] for r in conn.execute("PRAGMA table_info(recurring_items)").fetchall()}
            if "direction" not in rec_cols:
                conn.execute("ALTER TABLE recurring_items ADD COLUMN direction TEXT NOT NULL DEFAULT 'expense'")
            # Keep loan accounts' IBAN synced with loans.loan_iban for consistent display & auto-classification
            conn.execute(
                """
                UPDATE accounts
                SET iban = (
                    SELECT UPPER(REPLACE(l.loan_iban, ' ', ''))
                    FROM loans l
                    WHERE l.account_id = accounts.id
                      AND l.loan_iban IS NOT NULL
                      AND TRIM(l.loan_iban) != ''
                    LIMIT 1
                )
                WHERE account_type = 'loan'
                  AND (iban IS NULL OR TRIM(iban) = '')
                  AND EXISTS (
                      SELECT 1 FROM loans l
                      WHERE l.account_id = accounts.id
                        AND l.loan_iban IS NOT NULL
                        AND TRIM(l.loan_iban) != ''
                  )
                """
            )
            for name, kind, color, icon in DEFAULT_CATEGORIES:
                conn.execute(
                    "INSERT OR IGNORE INTO categories (name, kind, color, icon) VALUES (?, ?, ?, ?)",
                    (name, kind, color, icon),
                )
            existing_rules = conn.execute("SELECT COUNT(*) FROM categorization_rules").fetchone()[0]
            if existing_rules == 0:
                cat_map = {
                    row["name"]: row["id"]
                    for row in conn.execute("SELECT id, name FROM categories").fetchall()
                }
                for name, pattern, field, cat_name, prio, is_regex in DEFAULT_RULES:
                    cat_id = cat_map.get(cat_name)
                    if cat_id:
                        conn.execute(
                            """
                            INSERT INTO categorization_rules
                                (name, pattern, match_field, category_id, priority, is_regex, enabled)
                            VALUES (?, ?, ?, ?, ?, ?, 1)
                            """,
                            (name, pattern, field, cat_id, prio, is_regex),
                        )

    def get_setting(self, key: str, default: str = "") -> str:
        with self.session() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self.session() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, utc_now_iso()),
            )

    def log_sync_run(
        self,
        source: str,
        status: str,
        items_imported: int = 0,
        items_skipped: int = 0,
        message: str = "",
        details: dict[str, Any] | None = None,
        started_at: str | None = None,
    ) -> int:
        now = utc_now_iso()
        with self.session() as conn:
            cur = conn.execute(
                """
                INSERT INTO sync_runs
                    (source, status, started_at, finished_at, items_imported, items_skipped, message, details_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source,
                    status,
                    started_at or now,
                    now,
                    items_imported,
                    items_skipped,
                    message,
                    json.dumps(details or {}, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)


db = Database()
