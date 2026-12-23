"""Enable Banking (PSD2 / DSP2) connector for HAFinance.

Supports RS256 JWT auth, ASPSP discovery, OAuth redirect & manual paste-URL callback,
paginated transaction sync (continuation_key), balance sync, and consent expiry tracking.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
from cryptography.hazmat.primitives import serialization

from app.config import settings
from app.database import Database, db as default_db, make_hash, utc_now_iso

logger = logging.getLogger(__name__)

API_BASE_URL = "https://api.enablebanking.com"


class EnableBankingError(RuntimeError):
    """Raised when an Enable Banking API request or configuration fails."""


class EnableBankingRateLimitError(EnableBankingError):
    """Raised when the bank (ASPSP) enforces its daily PSD2 rate limit (HTTP 429)."""


class EnableBankingConnector:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    # ------------------------------------------------------------------
    # Configuration & Key Management
    # ------------------------------------------------------------------
    def get_app_id(self) -> str:
        return self.db.get_setting("enable_banking_app_id", "") or settings.enable_banking_app_id

    def get_redirect_url(self) -> str:
        return (
            self.db.get_setting("enable_banking_redirect_url", "")
            or settings.enable_banking_redirect_url
        )

    def has_private_key(self) -> bool:
        return settings.private_key_path.exists() and settings.private_key_path.stat().st_size > 0

    def save_config(self, app_id: str | None = None, redirect_url: str | None = None) -> None:
        if app_id is not None:
            self.db.set_setting("enable_banking_app_id", app_id.strip())
        if redirect_url is not None:
            self.db.set_setting("enable_banking_redirect_url", redirect_url.strip())

    def save_private_key(self, pem_bytes: bytes) -> None:
        """Validate RSA private key PEM before storing it locally in /data/keys/."""
        try:
            serialization.load_pem_private_key(pem_bytes, password=None)
        except Exception as exc:
            raise EnableBankingError(f"Clé privée PEM invalide : {exc}") from exc
        settings.keys_dir.mkdir(parents=True, exist_ok=True)
        settings.private_key_path.write_bytes(pem_bytes)
        try:
            settings.private_key_path.chmod(0o600)
        except OSError:
            pass

    def get_status(self) -> dict[str, Any]:
        app_id = self.get_app_id()
        has_key = self.has_private_key()
        return {
            "configured": bool(app_id and has_key),
            "app_id": app_id,
            "has_private_key": has_key,
            "redirect_url": self.get_redirect_url(),
            "key_path": str(settings.private_key_path),
        }

    def _build_jwt(self, ttl_seconds: int = 3600) -> str:
        app_id = self.get_app_id()
        if not app_id:
            raise EnableBankingError("Application ID Enable Banking manquant.")
        if not self.has_private_key():
            raise EnableBankingError("Clé privée .pem Enable Banking manquante.")

        private_key = settings.private_key_path.read_text(encoding="utf-8")
        now = int(time.time())
        payload = {
            "iss": "enablebanking.com",
            "aud": "api.enablebanking.com",
            "iat": now,
            "exp": now + ttl_seconds,
        }
        headers = {"kid": app_id, "typ": "JWT"}
        return jwt.encode(payload, private_key, algorithm="RS256", headers=headers)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._build_jwt()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        url = f"{API_BASE_URL}{path}"
        headers = self._headers()
        if extra_headers:
            headers.update({k: v for k, v in extra_headers.items() if v})
        try:
            with httpx.Client(timeout=30.0) as client:
                resp = client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            raise EnableBankingError(f"Erreur réseau Enable Banking : {exc}") from exc

        if resp.status_code >= 400:
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text
            detail_str = str(detail)
            if resp.status_code == 429 or "ASPSP_RATE_LIMIT_EXCEEDED" in detail_str or "RateLimitException" in detail_str:
                raise EnableBankingRateLimitError(
                    "Quota quotidien DSP2 atteint auprès de la banque (limite bancaire de ~4 accès/jour). "
                    "Tes comptes restent bien connectés — la synchro reprendra automatiquement demain."
                )
            raise EnableBankingError(f"Enable Banking HTTP {resp.status_code} : {detail}")
        return resp.json() if resp.content else {}

    # ------------------------------------------------------------------
    # Bank Discovery & OAuth Flow
    # ------------------------------------------------------------------
    def list_aspsps(self, country: str = "DE", search: str = "") -> list[dict[str, Any]]:
        data = self._request("GET", "/aspsps", params={"country": country.upper()})
        aspsps = data.get("aspsps", [])
        if search:
            needle = search.lower().strip()
            word_re = re.compile(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", re.IGNORECASE)
            prefix_word_re = re.compile(rf"^{re.escape(needle)}(?:$|[\s\-/(.])", re.IGNORECASE)
            scored: list[tuple[int, int, str, dict[str, Any]]] = []
            for a in aspsps:
                name = str(a.get("name", "") or "")
                bic = str(a.get("bic", "") or "")
                nlow = name.lower()
                blow = bic.lower()
                if needle not in nlow and needle not in blow:
                    continue
                if nlow == needle:
                    rank = 0
                elif prefix_word_re.search(name):
                    rank = 1
                elif nlow.startswith(needle) or blow.startswith(needle):
                    rank = 2
                elif word_re.search(name):
                    rank = 3
                else:
                    rank = 4
                scored.append((rank, len(name), nlow, a))
            scored.sort(key=lambda x: (x[0], x[1], x[2]))
            aspsps = [x[3] for x in scored]
        return [
            {
                "name": a.get("name"),
                "country": a.get("country", country.upper()),
                "bic": a.get("bic"),
                "logo": a.get("logo"),
                "maximum_consent_validity": a.get("maximum_consent_validity"),
            }
            for a in aspsps
        ]

    def start_auth(
        self,
        aspsp_name: str,
        aspsp_country: str = "DE",
        valid_days: int = 90,
        redirect_url: str | None = None,
    ) -> dict[str, Any]:
        target_redirect = (redirect_url or self.get_redirect_url()).strip()
        if not target_redirect.startswith("https://"):
            raise EnableBankingError(
                "Enable Banking exige une redirect_url en https:// en production "
                "(ex: https://localhost:8099/api/enablebanking/callback en mode copier-coller)."
            )

        state = secrets.token_urlsafe(24)
        valid_until = (
            datetime.now(timezone.utc) + timedelta(days=max(1, min(valid_days, 180)))
        ).replace(microsecond=0).isoformat().replace("+00:00", "Z")

        body = {
            "access": {
                "valid_until": valid_until,
                "balances": True,
                "transactions": True,
            },
            "aspsp": {
                "name": aspsp_name,
                "country": aspsp_country.upper(),
            },
            "state": state,
            "redirect_url": target_redirect,
            "psu_type": "personal",
        }
        result = self._request("POST", "/auth", json_body=body)
        auth_url = result.get("url")
        if not auth_url:
            raise EnableBankingError(f"Réponse /auth inattendue : {result}")

        # Remember pending state for UX clarity
        self.db.set_setting(
            "enable_banking_pending_auth",
            json.dumps(
                {
                    "state": state,
                    "aspsp_name": aspsp_name,
                    "aspsp_country": aspsp_country.upper(),
                    "valid_until": valid_until,
                    "created_at": utc_now_iso(),
                }
            ),
        )
        return {
            "auth_url": auth_url,
            "state": state,
            "valid_until": valid_until,
            "redirect_url": target_redirect,
        }

    @staticmethod
    def extract_code(code_or_url: str) -> str:
        raw = code_or_url.strip()
        if raw.startswith("http://") or raw.startswith("https://") or "code=" in raw:
            parsed = urlparse(raw if "://" in raw else f"https://dummy.local/?{raw.lstrip('?')}")
            qs = parse_qs(parsed.query)
            if "error" in qs:
                desc = qs.get("error_description", qs["error"])[0]
                raise EnableBankingError(f"Autorisation refusée par la banque : {desc}")
            codes = qs.get("code")
            if not codes or not codes[0]:
                raise EnableBankingError("Aucun paramètre 'code=' trouvé dans l'URL collée.")
            return codes[0].strip()
        if not raw:
            raise EnableBankingError("Code d'autorisation vide.")
        return raw

    def complete_session(self, code_or_url: str) -> dict[str, Any]:
        code = self.extract_code(code_or_url)
        session_data = self._request("POST", "/sessions", json_body={"code": code})

        session_id = session_data.get("session_id")
        if not session_id:
            raise EnableBankingError(f"session_id absent de la réponse /sessions : {session_data}")

        aspsp_info = session_data.get("aspsp") or {}
        pending_raw = self.db.get_setting("enable_banking_pending_auth", "")
        pending = json.loads(pending_raw) if pending_raw else {}

        aspsp_name = aspsp_info.get("name") or pending.get("aspsp_name") or "Banque Enable Banking"
        aspsp_country = aspsp_info.get("country") or pending.get("aspsp_country") or "DE"
        valid_until = (
            (session_data.get("access") or {}).get("valid_until")
            or pending.get("valid_until")
            or ""
        )
        now = utc_now_iso()

        with self.db.session() as conn:
            cur = conn.execute(
                """
                INSERT INTO bank_connections
                    (provider, aspsp_name, aspsp_country, session_id, valid_until, status, raw_json, created_at, updated_at)
                VALUES ('enable_banking', ?, ?, ?, ?, 'active', ?, ?, ?)
                """,
                (
                    aspsp_name,
                    aspsp_country,
                    session_id,
                    valid_until,
                    json.dumps(session_data, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            connection_id = int(cur.lastrowid)

            linked_accounts = []
            for acc in session_data.get("accounts", []):
                uid = acc.get("uid") or acc.get("account_id", {}).get("iban")
                if not uid:
                    continue
                iban = (acc.get("account_id") or {}).get("iban") or acc.get("iban") or ""
                acc_name = (
                    acc.get("name")
                    or acc.get("product")
                    or (f"{aspsp_name} ({iban[-4:]})" if iban else aspsp_name)
                )
                currency = acc.get("currency") or "EUR"
                external_id = f"eb:{uid}"

                existing = conn.execute(
                    "SELECT id FROM accounts WHERE external_id = ?", (external_id,)
                ).fetchone()
                if existing:
                    conn.execute(
                        """
                        UPDATE accounts
                        SET connection_id = ?, name = COALESCE(NULLIF(TRIM(name), ''), ?), institution = ?, iban = ?, currency = ?, is_active = 1
                        WHERE id = ?
                        """,
                        (connection_id, acc_name, aspsp_name, iban, currency, existing["id"]),
                    )
                    account_db_id = existing["id"]
                else:
                    cash_type = str(acc.get("cash_account_type") or "").upper()
                    prod_low = f"{acc_name} {acc.get('product') or ''} {acc.get('details') or ''}".lower()
                    is_savings = cash_type in ("SVGS", "SAVINGS") or any(
                        kw in prod_low for kw in ("extra-konto", "extrakonto", "tagesgeld", "sparkonto", "livret", "epargne", "épargne")
                    )
                    acc_type = "savings" if is_savings else "checking"
                    c2 = conn.execute(
                        """
                        INSERT INTO accounts
                            (connection_id, external_id, name, institution, account_type, iban, currency, balance, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, ?)
                        """,
                        (connection_id, external_id, acc_name, aspsp_name, acc_type, iban, currency, now),
                    )
                    account_db_id = int(c2.lastrowid)
                linked_accounts.append(
                    {"id": account_db_id, "uid": uid, "name": acc_name, "iban": iban}
                )

        return {
            "connection_id": connection_id,
            "session_id": session_id,
            "aspsp_name": aspsp_name,
            "valid_until": valid_until,
            "accounts": linked_accounts,
        }

    # ------------------------------------------------------------------
    # Data Synchronization (Balances + Paginated Transactions)
    # ------------------------------------------------------------------
    @staticmethod
    def parse_amount(tx: dict[str, Any]) -> tuple[float, str]:
        amount_obj = tx.get("transaction_amount") or {}
        raw_amount = amount_obj.get("amount", "0")
        currency = amount_obj.get("currency") or "EUR"
        value = float(str(raw_amount).replace(",", "."))
        indicator = str(tx.get("credit_debit_indicator", "")).upper()
        if indicator == "DBIT" and value > 0:
            value = -value
        elif indicator == "CRDT" and value < 0:
            value = abs(value)
        return round(value, 2), currency

    @staticmethod
    def normalize_transaction(account_id: int, tx: dict[str, Any]) -> dict[str, Any]:
        amount, currency = EnableBankingConnector.parse_amount(tx)
        booking_date = (
            tx.get("booking_date")
            or tx.get("value_date")
            or tx.get("transaction_date")
            or datetime.now(timezone.utc).date().isoformat()
        )
        value_date = tx.get("value_date") or booking_date

        creditor = (tx.get("creditor") or {}).get("name") or ""
        debtor = (tx.get("debtor") or {}).get("name") or ""
        counterparty = creditor if amount < 0 else debtor
        if not counterparty:
            counterparty = creditor or debtor or ""

        remittance = tx.get("remittance_information") or []
        if isinstance(remittance, list):
            description = " | ".join(str(x).strip() for x in remittance if x)
        else:
            description = str(remittance)
        if not description:
            description = tx.get("note") or tx.get("bank_transaction_code", {}).get("description") or ""

        ext_id = tx.get("entry_reference") or tx.get("transaction_id") or ""
        if ext_id:
            dedup_hash = make_hash("eb", account_id, ext_id)
        else:
            dedup_hash = make_hash("eb_fallback", account_id, booking_date, f"{amount:.2f}", counterparty, description)

        return {
            "account_id": account_id,
            "external_id": ext_id or None,
            "dedup_hash": dedup_hash,
            "booking_date": str(booking_date)[:10],
            "value_date": str(value_date)[:10],
            "amount": amount,
            "currency": currency,
            "counterparty": counterparty.strip(),
            "description": description.strip(),
            "status": str(tx.get("status") or "BOOK").upper(),
            "raw_json": json.dumps(tx, ensure_ascii=False),
        }

    @staticmethod
    def pick_best_balance(balances: list[dict[str, Any]]) -> float | None:
        if not balances:
            return None
        priority = ["CLBD", "ITBD", "XPCD", "CLAV", "ITAV"]
        by_type = {str(b.get("balance_type", "")).upper(): b for b in balances}
        chosen = None
        for p in priority:
            if p in by_type:
                chosen = by_type[p]
                break
        if chosen is None:
            chosen = balances[0]
        amt_obj = chosen.get("balance_amount") or {}
        if "amount" not in amt_obj:
            return None
        return round(float(str(amt_obj["amount"]).replace(",", ".")), 2)

    def fetch_account_transactions(
        self,
        account_uid: str,
        date_from: str,
        date_to: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        all_txs: list[dict[str, Any]] = []
        continuation_key: str | None = None
        pages = 0
        while pages < 100:
            params: dict[str, Any] = {"date_from": date_from}
            if date_to:
                params["date_to"] = date_to
            if continuation_key:
                params["continuation_key"] = continuation_key

            resp = self._request(
                "GET",
                f"/accounts/{account_uid}/transactions",
                params=params,
                extra_headers=extra_headers,
            )
            batch = resp.get("transactions", [])
            all_txs.extend(batch)
            continuation_key = resp.get("continuation_key")
            pages += 1
            if not continuation_key:
                break
        return all_txs

    def _compute_account_date_from(self, account_id: int, fallback_date_from: str, force_full: bool = False) -> str:
        """Use incremental lookback (latest EB tx - 7 days) when already synced to minimize PSD2 calls."""
        if force_full:
            return fallback_date_from
        with self.db.session() as conn:
            row = conn.execute(
                """
                SELECT MAX(booking_date) AS max_dt
                FROM transactions
                WHERE account_id = ?
                  AND external_id IS NOT NULL
                  AND TRIM(external_id) != ''
                """,
                (account_id,),
            ).fetchone()
        max_dt = (row["max_dt"] if row else None) or ""
        if len(max_dt) >= 10:
            try:
                inc_dt = (datetime.strptime(max_dt[:10], "%Y-%m-%d").date() - timedelta(days=7)).isoformat()
                return max(fallback_date_from, inc_dt)
            except ValueError:
                pass
        return fallback_date_from

    def sync_all(
        self,
        days_back: int = 90,
        force_full: bool = False,
        psu_ip: str | None = None,
        psu_user_agent: str | None = None,
    ) -> dict[str, Any]:
        from app.services.categorizer import CategorizerService
        from app.services.tx_types import TransactionTypeService

        started_at = utc_now_iso()
        categorizer = CategorizerService(self.db)
        tx_type_svc = TransactionTypeService(self.db)
        fallback_date_from = (datetime.now(timezone.utc) - timedelta(days=days_back)).date().isoformat()
        psu_headers: dict[str, str] = {}
        if psu_ip:
            psu_headers["Psu-Ip-Address"] = psu_ip
        if psu_user_agent:
            psu_headers["Psu-User-Agent"] = psu_user_agent[:250]

        with self.db.session() as conn:
            accounts = conn.execute(
                """
                SELECT a.id, a.external_id, a.name, a.connection_id, c.aspsp_name, c.status AS conn_status
                FROM accounts a
                JOIN bank_connections c ON a.connection_id = c.id
                WHERE c.provider = 'enable_banking' AND c.status = 'active' AND a.is_active = 1
                """
            ).fetchall()

        if not accounts:
            return {
                "status": "skipped",
                "message": "Aucun compte Enable Banking actif connecté.",
                "accounts_synced": 0,
                "imported": 0,
                "skipped": 0,
            }

        total_imported = 0
        total_skipped = 0
        errors: list[str] = []
        rate_limited_connections: set[int] = set()

        for acc in accounts:
            ext_id = acc["external_id"] or ""
            uid = ext_id[3:] if ext_id.startswith("eb:") else ext_id
            if not uid:
                continue
            conn_id = int(acc["connection_id"])
            if conn_id in rate_limited_connections:
                continue

            try:
                acc_date_from = self._compute_account_date_from(int(acc["id"]), fallback_date_from, force_full=force_full)
                bal_resp = self._request("GET", f"/accounts/{uid}/balances", extra_headers=psu_headers or None)
                balance = self.pick_best_balance(bal_resp.get("balances", []))
                if balance is not None:
                    with self.db.session() as conn:
                        conn.execute(
                            "UPDATE accounts SET balance = ?, balance_updated_at = ? WHERE id = ?",
                            (balance, utc_now_iso(), acc["id"]),
                        )

                raw_txs = self.fetch_account_transactions(
                    uid, date_from=acc_date_from, extra_headers=psu_headers or None
                )
                now = utc_now_iso()
                with self.db.session() as conn:
                    for raw_tx in raw_txs:
                        norm = self.normalize_transaction(acc["id"], raw_tx)
                        tx_type = tx_type_svc.classify_single(
                            account_id=norm["account_id"],
                            amount=norm["amount"],
                            counterparty=norm["counterparty"],
                            description=norm["description"],
                            raw_json=norm["raw_json"],
                        )
                        cat_id = categorizer.match_category_id(
                            norm["counterparty"],
                            norm["description"],
                            norm["amount"],
                            account_id=norm["account_id"],
                            raw_json=norm["raw_json"],
                            tx_type=tx_type,
                        )
                        cur = conn.execute(
                            """
                            INSERT OR IGNORE INTO transactions
                                (account_id, external_id, dedup_hash, booking_date, value_date,
                                 amount, currency, counterparty, description, category_id, tx_type, status, raw_json, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                norm["account_id"],
                                norm["external_id"],
                                norm["dedup_hash"],
                                norm["booking_date"],
                                norm["value_date"],
                                norm["amount"],
                                norm["currency"],
                                norm["counterparty"],
                                norm["description"],
                                cat_id,
                                tx_type,
                                norm["status"],
                                norm["raw_json"],
                                now,
                            ),
                        )
                        if cur.rowcount > 0:
                            total_imported += 1
                        else:
                            total_skipped += 1
            except EnableBankingRateLimitError as exc:
                rate_limited_connections.add(conn_id)
                logger.warning("Quota DSP2 atteint pour %s (connection %s): %s", acc["aspsp_name"], conn_id, exc)
                errors.append(f"{acc['aspsp_name']} : {exc}")
            except Exception as exc:
                logger.exception("Erreur synchro Enable Banking compte %s", acc["name"])
                errors.append(f"{acc['name']}: {exc}")

        if total_imported > 0:
            try:
                tx_type_svc.recompute_all(only_missing=False)
            except Exception:
                logger.exception("Erreur recalcul tx_type post-synchro")

        if not errors:
            status = "success"
        elif total_imported > 0:
            status = "partial"
        elif rate_limited_connections:
            status = "warning"
        else:
            status = "error"
        msg = (
            f"{len(accounts)} compte(s) synchronisé(s), {total_imported} nouvelle(s) opération(s)."
            if not errors
            else " ; ".join(errors)
        )
        self.db.log_sync_run(
            source="enable_banking",
            status=status,
            items_imported=total_imported,
            items_skipped=total_skipped,
            message=msg,
            details={"errors": errors, "accounts": len(accounts)},
            started_at=started_at,
        )
        return {
            "status": status,
            "message": msg,
            "accounts_synced": len(accounts),
            "imported": total_imported,
            "skipped": total_skipped,
            "errors": errors,
        }

    def get_expiring_connections(self, within_days: int = 7) -> list[dict[str, Any]]:
        now = datetime.now(timezone.utc)
        threshold = now + timedelta(days=within_days)
        expiring: list[dict[str, Any]] = []
        with self.db.session() as conn:
            rows = conn.execute(
                "SELECT id, aspsp_name, valid_until FROM bank_connections WHERE provider = 'enable_banking' AND status = 'active'"
            ).fetchall()
        for row in rows:
            if not row["valid_until"]:
                continue
            try:
                vu = datetime.fromisoformat(row["valid_until"].replace("Z", "+00:00"))
                if vu <= threshold:
                    days_left = max(0, (vu - now).days)
                    expiring.append(
                        {
                            "connection_id": row["id"],
                            "aspsp_name": row["aspsp_name"],
                            "valid_until": row["valid_until"],
                            "days_left": days_left,
                        }
                    )
            except ValueError:
                continue
        return expiring
