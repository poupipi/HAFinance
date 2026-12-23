"""ING Germany (ING-DiBa) FinTS 3.0 read-only connector for HAFinance.

Supports:
  - ING Extra-Konto (Tagesgeld / Verrechnungskonto): live balance & MT940 transactions
  - ING Direkt-Depot (single or multiple depots, e.g. parent + children): live holdings
    via HKWPD / MT535, automatically routing by Depotnummer and recording incremental
    buy/sell delta trades while preserving existing cost basis (PRU).
  - Interactive SCA / TAN support (decoupled ING Banking to go push or TAN code).

Security:
  - Strictly read-only (ING blocks transfers/orders over FinTS anyway).
  - Credentials are stored locally in HAFinance's SQLite app_settings and never logged
    or returned to the frontend.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from app.database import Database, db as default_db, make_hash, utc_now_iso
from app.importers.ing_depot_csv import ETF_KEYWORDS, _find_account_by_depot_number
from app.services.categorizer import CategorizerService
from app.services.market_prices import MarketPriceService
from app.services.tx_types import TransactionTypeService

logger = logging.getLogger(__name__)

DEFAULT_ING_FINTS_URL = "https://fints.ing.de/fints/"
DEFAULT_ING_BLZ = "50010517"
DEFAULT_PRODUCT_ID = "HAFINANCE-SELFHOSTED"

ISIN_RE = re.compile(r"\b([A-Z]{2}[A-Z0-9]{9}[0-9])\b")

# In-memory short-lived pending TAN challenges (never persisted to disk with PIN)
_PENDING_TANS: dict[str, dict[str, Any]] = {}
_TAN_TTL_SECONDS = 300


class IngFinTSError(RuntimeError):
    """Raised when ING FinTS connection, authentication, or sync fails."""


class IngFinTSNeedTAN(Exception):
    """Internal control-flow signal when ING requires decoupled/TAN SCA confirmation."""

    def __init__(self, tan_payload: dict[str, Any]):
        super().__init__(tan_payload.get("challenge") or "Validation TAN requise")
        self.tan_payload = tan_payload


def _to_float(val: Any) -> float:
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, Decimal):
        return float(val)
    if hasattr(val, "amount"):
        return _to_float(getattr(val, "amount"))
    try:
        return float(str(val).replace(",", ".").strip())
    except (ValueError, TypeError):
        return 0.0


def _to_iso_date(val: Any, fallback: str | None = None) -> str:
    if val is None:
        return fallback or date.today().isoformat()
    if isinstance(val, datetime):
        return val.date().isoformat()
    if isinstance(val, date):
        return val.isoformat()
    s = str(val).strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    return fallback or date.today().isoformat()


def _cleanup_expired_tans() -> None:
    now = time.time()
    expired = [k for k, v in _PENDING_TANS.items() if now - v.get("created_ts", 0) > _TAN_TTL_SECONDS]
    for k in expired:
        _PENDING_TANS.pop(k, None)


def normalize_mt940_transaction(account_id: int, tx_obj: Any) -> dict[str, Any] | None:
    """Convert a python-fints / mt940 Transaction object (or dict) into HAFinance transaction format."""
    data = tx_obj.data if hasattr(tx_obj, "data") and isinstance(tx_obj.data, dict) else (
        tx_obj if isinstance(tx_obj, dict) else {}
    )
    if not data:
        return None

    amt_obj = data.get("amount")
    amount = round(_to_float(amt_obj), 2)
    if amount == 0.0:
        return None

    currency = "EUR"
    if hasattr(amt_obj, "currency") and amt_obj.currency:
        currency = str(amt_obj.currency).upper()[:3]
    elif data.get("currency"):
        currency = str(data.get("currency")).upper()[:3]

    booking_date = _to_iso_date(data.get("date") or data.get("entry_date"))
    value_date = _to_iso_date(data.get("entry_date") or data.get("date"), fallback=booking_date)

    counterparty = str(data.get("applicant_name") or "").strip()
    purpose = str(data.get("purpose") or "").strip()
    posting_text = str(data.get("posting_text") or "").strip()
    extra_details = str(data.get("extra_details") or "").strip()

    desc_parts = [p for p in (purpose, posting_text if posting_text and posting_text.lower() not in purpose.lower() else "") if p]
    if not desc_parts and extra_details:
        desc_parts.append(extra_details)
    description = " — ".join(desc_parts).strip()

    if not counterparty:
        counterparty = posting_text or "ING"

    cp_iban = re.sub(r"[^A-Z0-9]", "", str(data.get("applicant_iban") or "").upper())
    cp_bic = re.sub(r"[^A-Z0-9]", "", str(data.get("applicant_bin") or "").upper())
    end_to_end = str(data.get("end_to_end_reference") or data.get("customer_reference") or "").strip()
    creditor_id = str(data.get("applicant_creditor_id") or "").strip()
    mandate_id = str(data.get("mandate_reference") or "").strip()

    raw_payload: dict[str, Any] = {
        "source": "ing_fints",
        "posting_text": posting_text,
        "purpose": purpose,
    }
    if cp_iban:
        raw_payload["counterparty_iban"] = cp_iban
        if amount < 0:
            raw_payload["creditor_account"] = {"iban": cp_iban}
        else:
            raw_payload["debtor_account"] = {"iban": cp_iban}
    if cp_bic:
        raw_payload["counterparty_bic"] = cp_bic
    if end_to_end and end_to_end.upper() != "NONREF":
        raw_payload["end_to_end_id"] = end_to_end
    if creditor_id:
        raw_payload["creditor_id"] = creditor_id
    if mandate_id:
        raw_payload["mandate_id"] = mandate_id

    dedup_hash = make_hash(
        "ing_fints",
        account_id,
        booking_date,
        f"{amount:.2f}",
        counterparty,
        description,
    )

    return {
        "account_id": account_id,
        "dedup_hash": dedup_hash,
        "booking_date": booking_date,
        "value_date": value_date,
        "amount": amount,
        "currency": currency,
        "counterparty": counterparty[:200],
        "description": description[:500],
        "counterparty_iban": cp_iban,
        "raw_json": json.dumps(raw_payload, ensure_ascii=False),
    }


def normalize_fints_holding(h: Any) -> dict[str, Any] | None:
    """Convert a python-fints Holding namedtuple (or dict) into a normalized position dict."""
    if isinstance(h, dict):
        raw_isin = str(h.get("ISIN") or h.get("isin") or "").upper().strip()
        name = str(h.get("name") or "").strip()
        pieces = _to_float(h.get("pieces"))
        mkt_price = _to_float(h.get("market_value"))
        total_val = _to_float(h.get("total_value"))
        acq_price = _to_float(h.get("acquisitionprice"))
        currency = str(h.get("value_symbol") or "EUR").upper()[:3]
        val_date = _to_iso_date(h.get("valuation_date"))
    else:
        raw_isin = str(getattr(h, "ISIN", "") or "").upper().strip()
        name = str(getattr(h, "name", "") or "").strip()
        pieces = _to_float(getattr(h, "pieces", 0.0))
        mkt_price = _to_float(getattr(h, "market_value", 0.0))
        total_val = _to_float(getattr(h, "total_value", 0.0))
        acq_price = _to_float(getattr(h, "acquisitionprice", 0.0))
        currency = str(getattr(h, "value_symbol", "EUR") or "EUR").upper()[:3]
        val_date = _to_iso_date(getattr(h, "valuation_date", None))

    m_isin = ISIN_RE.search(raw_isin)
    if not m_isin or pieces <= 0:
        return None
    isin = m_isin.group(1)
    if not name:
        name = f"Titre {isin}"
    if mkt_price <= 0 and total_val > 0:
        mkt_price = round(total_val / pieces, 6)
    if total_val <= 0 and mkt_price > 0:
        total_val = round(mkt_price * pieces, 2)
    if len(currency) != 3 or not currency.isalpha():
        currency = "EUR"

    asset_class = "ETF" if any(k in name.lower() for k in ETF_KEYWORDS) else "Stock"
    return {
        "isin": isin,
        "security_name": name,
        "asset_class": asset_class,
        "quantity": round(pieces, 6),
        "market_price": round(mkt_price, 6) if mkt_price > 0 else None,
        "market_value": round(total_val, 2) if total_val > 0 else None,
        "acquisition_price": round(acq_price, 6) if acq_price > 0 else None,
        "currency": currency,
        "valuation_date": val_date,
    }


def classify_ing_fints_account(info_acc: dict[str, Any]) -> str:
    """Determine HAFinance account_type ('investment', 'savings', 'checking', or 'loan') from FinTS account info."""
    prod = str(info_acc.get("product_name") or "").lower()
    supported = info_acc.get("supported_operations") or {}

    def _supports(op_name: str) -> bool:
        for k, v in supported.items():
            kname = k.name if hasattr(k, "name") else str(k)
            if kname == op_name and bool(v):
                return True
        return False

    if any(kw in prod for kw in ("baufinanz", "darlehen", "kredit", "hypothek")):
        return "loan"
    if _supports("GET_HOLDINGS") or "depot" in prod or "wertpapier" in prod:
        return "investment"
    if any(kw in prod for kw in ("extra-konto", "extrakonto", "tagesgeld", "sparkonto", "sparen", "zins")):
        return "savings"
    return "checking"


class IngFinTSConnector:
    """Read-only FinTS 3.0 client for ING Germany (Extra-Konto + Direkt-Depot)."""

    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    # ------------------------------------------------------------------
    # Configuration Persistence
    # ------------------------------------------------------------------
    def get_config(self) -> dict[str, Any]:
        url = self.db.get_setting("ing_fints_url", DEFAULT_ING_FINTS_URL).strip() or DEFAULT_ING_FINTS_URL
        blz = re.sub(r"\D", "", self.db.get_setting("ing_fints_blz", DEFAULT_ING_BLZ)) or DEFAULT_ING_BLZ
        user_id = self.db.get_setting("ing_fints_user_id", "").strip()
        pin = self.db.get_setting("ing_fints_pin", "")
        product_id = self.db.get_setting("ing_fints_product_id", "").strip()
        enabled = self.db.get_setting("ing_fints_enabled", "false").lower() == "true"
        last_sync = self.db.get_setting("ing_fints_last_sync", "")
        last_status = self.db.get_setting("ing_fints_last_status", "")
        return {
            "url": url,
            "blz": blz,
            "user_id": user_id,
            "pin_configured": bool(pin),
            "product_id": product_id,
            "enabled": enabled,
            "configured": bool(user_id and pin),
            "last_sync": last_sync or None,
            "last_status": last_status or None,
        }

    def save_config(
        self,
        *,
        user_id: str,
        pin: str | None = None,
        product_id: str | None = None,
        url: str | None = None,
        blz: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        old_user = self.db.get_setting("ing_fints_user_id", "").strip()
        new_user = (user_id or "").strip()
        self.db.set_setting("ing_fints_user_id", new_user)
        if pin is not None and pin != "":
            self.db.set_setting("ing_fints_pin", pin)
        if product_id is not None:
            self.db.set_setting("ing_fints_product_id", product_id.strip())
        if url is not None and url.strip():
            self.db.set_setting("ing_fints_url", url.strip())
        if blz is not None and blz.strip():
            self.db.set_setting("ing_fints_blz", re.sub(r"\D", "", blz) or DEFAULT_ING_BLZ)
        if enabled is not None:
            self.db.set_setting("ing_fints_enabled", "true" if enabled else "false")
        if new_user != old_user:
            self.db.set_setting("ing_fints_client_blob", "")
        return self.get_config()

    def clear_pin(self) -> dict[str, Any]:
        self.db.set_setting("ing_fints_pin", "")
        self.db.set_setting("ing_fints_client_blob", "")
        self.db.set_setting("ing_fints_enabled", "false")
        return self.get_config()

    # ------------------------------------------------------------------
    # Low-Level FinTS Client Factory & TAN Bootstrap
    # ------------------------------------------------------------------
    def _build_client(self, from_data: bytes | None = None):
        try:
            from fints.client import FinTS3PinTanClient, FinTSClientMode
        except ImportError as exc:
            raise IngFinTSError(
                "La librairie Python 'fints' n'est pas installée dans l'environnement."
            ) from exc

        cfg = self.get_config()
        pin = self.db.get_setting("ing_fints_pin", "")
        if not cfg["user_id"] or not pin:
            raise IngFinTSError("Configure d'abord ton identifiant (Benutzername) et ton mot de passe / PIN ING.")

        cached_bytes = from_data
        if cached_bytes is None:
            b64 = self.db.get_setting("ing_fints_client_blob", "").strip()
            if b64:
                try:
                    cached_bytes = base64.b64decode(b64)
                except Exception:
                    cached_bytes = None

        prod_id = cfg["product_id"] or DEFAULT_PRODUCT_ID
        client = FinTS3PinTanClient(
            bank_identifier=cfg["blz"],
            user_id=cfg["user_id"],
            pin=pin,
            server=cfg["url"],
            customer_id=None,
            from_data=cached_bytes,
            product_id=prod_id,
            mode=FinTSClientMode.INTERACTIVE,
        )
        return client

    def _save_client_state(self, client: Any) -> None:
        try:
            blob = client.deconstruct(including_private=False)
            if blob:
                self.db.set_setting("ing_fints_client_blob", base64.b64encode(blob).decode("ascii"))
        except Exception:
            logger.debug("Impossible de mettre en cache l'état FinTS (non bloquant).", exc_info=True)

    def _bootstrap_tan(self, client: Any) -> None:
        """Select a suitable TAN mechanism and medium automatically before opening the dialog."""
        if not client.get_current_tan_mechanism():
            client.fetch_tan_mechanisms()
            mechs = list((client.get_tan_mechanisms() or {}).items())
            if mechs:
                # Prefer ING single-step / decoupled App-TAN / first available
                chosen_code = mechs[0][0]
                for code, mobj in mechs:
                    name_low = str(getattr(mobj, "name", "") or "").lower()
                    if any(k in name_low for k in ("app", "decoupled", "push", "eingabe")) or str(code) in ("900", "940", "944", "999"):
                        chosen_code = code
                        break
                client.set_tan_mechanism(chosen_code)

        if getattr(client, "selected_tan_medium", None) is None and client.is_tan_media_required():
            try:
                media_resp = client.get_tan_media()
                media_list = media_resp[1] if isinstance(media_resp, tuple) and len(media_resp) > 1 else []
                if media_list:
                    client.set_tan_medium(media_list[0])
                else:
                    client.selected_tan_medium = ""
            except Exception:
                client.selected_tan_medium = ""

    def _register_pending_tan(self, client: Any, tan_resp: Any, action: str, days_back: int = 90) -> dict[str, Any]:
        _cleanup_expired_tans()
        tan_id = secrets.token_urlsafe(16)
        _PENDING_TANS[tan_id] = {
            "client_blob": client.deconstruct(including_private=True),
            "challenge_blob": tan_resp.get_data(),
            "action": action,
            "days_back": days_back,
            "decoupled": bool(getattr(tan_resp, "decoupled", False)),
            "created_ts": time.time(),
        }
        challenge_text = str(getattr(tan_resp, "challenge", "") or "").strip()
        if not challenge_text:
            challenge_text = (
                "Confirme la demande dans ton application ING Banking to go, puis clique sur « J'ai validé »."
                if getattr(tan_resp, "decoupled", False)
                else "Saisis le code TAN reçu pour ING."
            )
        return {
            "status": "need_tan",
            "tan_id": tan_id,
            "decoupled": bool(getattr(tan_resp, "decoupled", False)),
            "challenge": challenge_text,
            "action": action,
        }

    def _format_fints_exception(self, exc: Exception) -> str:
        msg = str(exc)
        low = msg.lower()
        if "9050" in msg or "9942" in msg or "pin" in low or "passwort" in low or "anmeldung" in low or "authentif" in low:
            return (
                f"Échec d'authentification ING FinTS : {msg}. "
                "Vérifie ton Benutzername et ton mot de passe ING (attention : FinTS ING n'accepte pas certains caractères spéciaux)."
            )
        if "product" in low or "produkt" in low or "9800" in msg:
            return (
                f"ING FinTS a refusé le Product-ID : {msg}. "
                "Enregistre gratuitement un Product-ID FinTS sur https://www.hbci-zka.de/register/prod_register.htm et renseigne-le dans le champ dédié."
            )
        return f"Erreur ING FinTS : {msg}"

    # ------------------------------------------------------------------
    # Discovery & Test
    # ------------------------------------------------------------------
    def _discover_accounts_from_client(self, client: Any) -> list[dict[str, Any]]:
        """Combine get_information() and get_sepa_accounts() into unified ING account descriptors."""
        from fints.models import SEPAAccount

        info = client.get_information() or {}
        info_accounts = info.get("accounts") or []
        try:
            sepa_list = client.get_sepa_accounts() or []
            if hasattr(sepa_list, "challenge"):
                raise IngFinTSNeedTAN(self._register_pending_tan(client, sepa_list, action="test"))
        except IngFinTSNeedTAN:
            raise
        except Exception:
            sepa_list = []

        sepa_by_iban: dict[str, Any] = {}
        sepa_by_num: dict[str, Any] = {}
        for sa in sepa_list:
            if getattr(sa, "iban", None):
                sepa_by_iban[re.sub(r"[^A-Z0-9]", "", str(sa.iban).upper())] = sa
            if getattr(sa, "accountnumber", None):
                sepa_by_num[re.sub(r"\D", "", str(sa.accountnumber))] = sa

        cfg = self.get_config()
        discovered: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        for ia in info_accounts:
            acc_num = str(ia.get("account_number") or "").strip()
            iban = re.sub(r"[^A-Z0-9]", "", str(ia.get("iban") or "").upper())
            sub = str(ia.get("subaccount_number") or "").strip() or None
            blz_obj = ia.get("bank_identifier")
            blz = str(getattr(blz_obj, "bank_code", "") or cfg["blz"])
            prod_name = str(ia.get("product_name") or "").strip() or "Compte ING"
            owners = ia.get("owner_name") or []
            owner_str = " ".join(str(x).strip() for x in owners if x).strip()
            currency = str(ia.get("currency") or "EUR").upper()[:3]
            acc_type = classify_ing_fints_account(ia)

            sa = sepa_by_iban.get(iban) or sepa_by_num.get(re.sub(r"\D", "", acc_num))
            if sa is None:
                sa = SEPAAccount(
                    iban=iban or None,
                    bic=None,
                    accountnumber=acc_num,
                    subaccount=sub,
                    blz=blz,
                )

            key = iban or acc_num
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)

            discovered.append(
                {
                    "account_number": acc_num,
                    "iban": iban,
                    "product_name": prod_name,
                    "owner_name": owner_str,
                    "currency": currency,
                    "account_type": acc_type,
                    "sepa_account": sa,
                }
            )

        # Fallback if get_information() returned empty accounts but get_sepa_accounts() succeeded
        if not discovered and sepa_list:
            for sa in sepa_list:
                iban = re.sub(r"[^A-Z0-9]", "", str(getattr(sa, "iban", "") or "").upper())
                acc_num = str(getattr(sa, "accountnumber", "") or "").strip()
                key = iban or acc_num
                if not key or key in seen_keys:
                    continue
                seen_keys.add(key)
                discovered.append(
                    {
                        "account_number": acc_num,
                        "iban": iban,
                        "product_name": "Extra-Konto" if iban else "Direkt-Depot",
                        "owner_name": "",
                        "currency": "EUR",
                        "account_type": "savings" if iban else "investment",
                        "sepa_account": sa,
                    }
                )

        return discovered

    def test_connection(self) -> dict[str, Any]:
        """Connect read-only to ING FinTS and list discovered Extra-Konten & Direkt-Depots."""
        from fints.client import NeedTANResponse

        client = self._build_client()
        try:
            self._bootstrap_tan(client)
            with client:
                if isinstance(getattr(client, "init_tan_response", None), NeedTANResponse):
                    return self._register_pending_tan(client, client.init_tan_response, action="test")
                discovered = self._discover_accounts_from_client(client)
            self._save_client_state(client)
        except IngFinTSNeedTAN as sig:
            return sig.tan_payload
        except IngFinTSError:
            raise
        except Exception as exc:
            raise IngFinTSError(self._format_fints_exception(exc)) from exc

        clean_list = [
            {
                "account_number": d["account_number"],
                "iban": d["iban"],
                "product_name": d["product_name"],
                "owner_name": d["owner_name"],
                "account_type": d["account_type"],
            }
            for d in discovered
        ]
        depots = sum(1 for d in clean_list if d["account_type"] == "investment")
        cash = sum(1 for d in clean_list if d["account_type"] in ("savings", "checking"))
        return {
            "status": "ok",
            "ok": True,
            "accounts_count": len(clean_list),
            "cash_accounts_count": cash,
            "depots_count": depots,
            "accounts": clean_list,
            "message": f"Connexion ING FinTS réussie : {cash} compte(s) espèces (Extra-Konto) et {depots} Direkt-Depot(s) détecté(s).",
        }

    # ------------------------------------------------------------------
    # Portfolio Holdings & Cash Sync Helpers (also unit-testable directly)
    # ------------------------------------------------------------------
    def sync_depot_holdings(
        self,
        depot_number: str,
        raw_holdings: list[Any],
        *,
        product_name: str = "Direkt-Depot",
        owner_name: str = "",
        currency: str = "EUR",
    ) -> dict[str, Any]:
        """Reconcile FinTS Direkt-Depot holdings into HAFinance investment_trades without losing PRU."""
        positions = [p for p in (normalize_fints_holding(h) for h in raw_holdings) if p is not None]
        now = utc_now_iso()
        clean_depot = re.sub(r"[^A-Za-z0-9]", "", depot_number or "")

        with self.db.session() as conn:
            matched_acc = _find_account_by_depot_number(conn, clean_depot) if clean_depot else None
            if matched_acc is None and clean_depot:
                ext_id = f"fints:depot:{clean_depot}"
                row = conn.execute("SELECT id, name, iban FROM accounts WHERE external_id = ?", (ext_id,)).fetchone()
                if row:
                    matched_acc = dict(row)

            if matched_acc is not None:
                account_id = int(matched_acc["id"])
                account_name = matched_acc["name"]
            else:
                label_suffix = owner_name.split()[0] if owner_name else (clean_depot[-4:] if clean_depot else "ING")
                account_name = f"ING {product_name} ({label_suffix})"
                cur = conn.execute(
                    """
                    INSERT INTO accounts
                        (external_id, name, institution, account_type, iban, currency, balance, balance_updated_at, is_active, created_at)
                    VALUES (?, ?, 'ING', 'investment', ?, ?, 0.0, ?, 1, ?)
                    """,
                    (
                        f"fints:depot:{clean_depot}" if clean_depot else None,
                        account_name,
                        clean_depot,
                        currency,
                        now,
                        now,
                    ),
                )
                account_id = int(cur.lastrowid)

            buys_added = 0
            sells_added = 0
            prices_updated = 0
            seen_sec_ids: set[int] = set()

            for pos in positions:
                sec = conn.execute("SELECT id, last_price, last_price_date FROM securities WHERE isin = ?", (pos["isin"],)).fetchone()
                if sec:
                    sec_id = int(sec["id"])
                    conn.execute(
                        "UPDATE securities SET name = ?, asset_class = ?, currency = ? WHERE id = ?",
                        (pos["security_name"], pos["asset_class"], pos["currency"], sec_id),
                    )
                else:
                    cur_s = conn.execute(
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
                            pos["valuation_date"],
                        ),
                    )
                    sec_id = int(cur_s.lastrowid)

                seen_sec_ids.add(sec_id)

                if pos["market_price"] and pos["market_price"] > 0:
                    conn.execute(
                        """
                        INSERT INTO price_history (security_id, price_date, close_price, currency)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(security_id, price_date) DO UPDATE SET close_price = excluded.close_price
                        """,
                        (sec_id, pos["valuation_date"], pos["market_price"], pos["currency"]),
                    )
                    if not sec or not sec["last_price_date"] or pos["valuation_date"] >= sec["last_price_date"]:
                        conn.execute(
                            "UPDATE securities SET last_price = ?, last_price_date = ? WHERE id = ?",
                            (pos["market_price"], pos["valuation_date"], sec_id),
                        )
                    prices_updated += 1

                # Compute current DB holdings & invested cost for this (account_id, security_id),
                # including 'transfer_in' rows from prior ING Depotübersicht CSV snapshots!
                agg = conn.execute(
                    """
                    SELECT
                        COALESCE(SUM(CASE
                            WHEN trade_type IN ('buy', 'transfer_in') THEN quantity
                            WHEN trade_type IN ('sell', 'transfer_out') THEN -quantity
                            ELSE 0 END), 0.0) AS qty,
                        COALESCE(SUM(CASE
                            WHEN trade_type IN ('buy', 'transfer_in') THEN total_amount
                            WHEN trade_type IN ('sell', 'transfer_out') THEN -total_amount
                            ELSE 0 END), 0.0) AS cost
                    FROM investment_trades
                    WHERE account_id = ? AND security_id = ?
                    """,
                    (account_id, sec_id),
                ).fetchone()
                cur_qty = round(float(agg["qty"] or 0.0), 6)
                cur_cost = round(float(agg["cost"] or 0.0), 2)
                target_qty = pos["quantity"]
                delta_qty = round(target_qty - cur_qty, 6)

                if abs(delta_qty) <= 0.0001:
                    continue

                if delta_qty > 0:
                    # Estimate exact unit price of the new shares (deduce from new PRU if coherent, else market price)
                    unit_p = pos["market_price"] or pos["acquisition_price"] or 0.0
                    if cur_qty <= 0.0001 and pos["acquisition_price"]:
                        unit_p = pos["acquisition_price"]
                    elif cur_qty > 0.0001 and pos["acquisition_price"]:
                        implied_total = round(pos["acquisition_price"] * target_qty - cur_cost, 2)
                        implied_unit = implied_total / delta_qty if delta_qty > 0 else 0.0
                        ref_p = pos["market_price"] or pos["acquisition_price"]
                        if implied_unit > 0 and (ref_p <= 0 or 0.4 * ref_p <= implied_unit <= 2.5 * ref_p):
                            unit_p = round(implied_unit, 6)

                    tot_amt = round(delta_qty * unit_p, 2)
                    note = (
                        "Position initiale synchronisée via ING FinTS"
                        if cur_qty <= 0.0001
                        else f"Achat / Sparplan détecté via ING FinTS (+{delta_qty:g} part(s))"
                    )
                    h = make_hash(
                        "ing_fints_trade",
                        account_id,
                        pos["isin"],
                        pos["valuation_date"],
                        "buy",
                        f"{cur_qty:.6f}->{target_qty:.6f}",
                    )
                    cur_tr = conn.execute(
                        """
                        INSERT OR IGNORE INTO investment_trades
                            (account_id, security_id, trade_date, trade_type, quantity, unit_price, fees,
                             total_amount, currency, source_file, dedup_hash, notes, created_at)
                        VALUES (?, ?, ?, 'buy', ?, ?, 0.0, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            account_id,
                            sec_id,
                            pos["valuation_date"],
                            delta_qty,
                            round(unit_p, 6),
                            tot_amt,
                            pos["currency"],
                            f"ing_fints:{clean_depot}",
                            h,
                            note,
                            now,
                        ),
                    )
                    if cur_tr.rowcount > 0:
                        buys_added += 1
                else:
                    sell_qty = round(abs(delta_qty), 6)
                    unit_p = pos["market_price"] or pos["acquisition_price"] or 0.0
                    tot_amt = round(sell_qty * unit_p, 2)
                    h = make_hash(
                        "ing_fints_trade",
                        account_id,
                        pos["isin"],
                        pos["valuation_date"],
                        "sell",
                        f"{cur_qty:.6f}->{target_qty:.6f}",
                    )
                    cur_tr = conn.execute(
                        """
                        INSERT OR IGNORE INTO investment_trades
                            (account_id, security_id, trade_date, trade_type, quantity, unit_price, fees,
                             total_amount, currency, source_file, dedup_hash, notes, created_at)
                        VALUES (?, ?, ?, 'sell', ?, ?, 0.0, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            account_id,
                            sec_id,
                            pos["valuation_date"],
                            sell_qty,
                            round(unit_p, 6),
                            tot_amt,
                            pos["currency"],
                            f"ing_fints:{clean_depot}",
                            h,
                            f"Vente détectée via ING FinTS (-{sell_qty:g} part(s))",
                            now,
                        ),
                    )
                    if cur_tr.rowcount > 0:
                        sells_added += 1

            # Handle securities completely sold (present in DB with qty > 0, absent from non-empty FinTS response)
            if positions:
                open_rows = conn.execute(
                    """
                    SELECT it.security_id, s.isin, s.last_price, s.currency,
                           SUM(CASE
                               WHEN it.trade_type IN ('buy', 'transfer_in') THEN it.quantity
                               WHEN it.trade_type IN ('sell', 'transfer_out') THEN -it.quantity
                               ELSE 0 END) AS qty
                    FROM investment_trades it
                    JOIN securities s ON it.security_id = s.id
                    WHERE it.account_id = ?
                    GROUP BY it.security_id
                    HAVING qty > 0.0001
                    """,
                    (account_id,),
                ).fetchall()
                today_iso = date.today().isoformat()
                for orow in open_rows:
                    if int(orow["security_id"]) in seen_sec_ids:
                        continue
                    sell_qty = round(float(orow["qty"]), 6)
                    unit_p = float(orow["last_price"] or 0.0)
                    tot_amt = round(sell_qty * unit_p, 2)
                    h = make_hash("ing_fints_close", account_id, orow["isin"], today_iso, f"{sell_qty:.6f}")
                    cur_tr = conn.execute(
                        """
                        INSERT OR IGNORE INTO investment_trades
                            (account_id, security_id, trade_date, trade_type, quantity, unit_price, fees,
                             total_amount, currency, source_file, dedup_hash, notes, created_at)
                        VALUES (?, ?, ?, 'sell', ?, ?, 0.0, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            account_id,
                            int(orow["security_id"]),
                            today_iso,
                            sell_qty,
                            round(unit_p, 6),
                            tot_amt,
                            orow["currency"] or "EUR",
                            f"ing_fints:{clean_depot}",
                            h,
                            "Position soldée détectée via ING FinTS",
                            now,
                        ),
                    )
                    if cur_tr.rowcount > 0:
                        sells_added += 1

        return {
            "account_id": account_id,
            "account_name": account_name,
            "depot_number": clean_depot,
            "positions_count": len(positions),
            "buys_added": buys_added,
            "sells_added": sells_added,
            "prices_updated": prices_updated,
        }

    def sync_cash_account(
        self,
        *,
        iban: str,
        account_number: str,
        account_type: str,
        product_name: str,
        owner_name: str,
        currency: str,
        balance: float | None,
        raw_transactions: list[Any],
        categorizer: CategorizerService,
    ) -> dict[str, Any]:
        """Upsert an ING Extra-Konto / Girokonto, update balance, and import MT940 transactions."""
        now = utc_now_iso()
        norm_iban = re.sub(r"[^A-Z0-9]", "", (iban or "").upper())
        ext_id = f"fints:cash:{norm_iban or account_number}"

        with self.db.session() as conn:
            matched = None
            if norm_iban:
                rows = conn.execute(
                    "SELECT id, name, iban FROM accounts WHERE account_type IN ('checking', 'savings')"
                ).fetchall()
                for r in rows:
                    if re.sub(r"[^A-Z0-9]", "", (r["iban"] or "").upper()) == norm_iban:
                        matched = dict(r)
                        break
            if matched is None:
                row = conn.execute("SELECT id, name, iban FROM accounts WHERE external_id = ?", (ext_id,)).fetchone()
                if row:
                    matched = dict(row)

            if matched is not None:
                account_id = int(matched["id"])
                account_name = matched["name"]
                if balance is not None:
                    conn.execute(
                        "UPDATE accounts SET balance = ?, balance_updated_at = ?, is_active = 1 WHERE id = ?",
                        (round(balance, 2), now, account_id),
                    )
            else:
                suffix = owner_name.split()[0] if owner_name else (norm_iban[-4:] if norm_iban else account_number[-4:])
                account_name = f"ING {product_name} ({suffix})" if suffix else f"ING {product_name}"
                eff_type = account_type if account_type in ("checking", "savings") else "savings"
                cur = conn.execute(
                    """
                    INSERT INTO accounts
                        (external_id, name, institution, account_type, iban, currency, balance, balance_updated_at, is_active, created_at)
                    VALUES (?, ?, 'ING', ?, ?, ?, ?, ?, 1, ?)
                    """,
                    (
                        ext_id,
                        account_name,
                        eff_type,
                        norm_iban,
                        currency or "EUR",
                        round(balance, 2) if balance is not None else 0.0,
                        now,
                        now,
                    ),
                )
                account_id = int(cur.lastrowid)
                categorizer.invalidate_cache()

            tx_type_svc = TransactionTypeService(self.db)
            imported = 0
            skipped = 0
            for raw_tx in raw_transactions or []:
                norm = normalize_mt940_transaction(account_id, raw_tx)
                if not norm:
                    continue
                tx_type = tx_type_svc.classify_single(
                    account_id=account_id,
                    amount=norm["amount"],
                    counterparty=norm["counterparty"],
                    description=norm["description"],
                    raw_json=norm["raw_json"],
                    counterparty_iban=norm["counterparty_iban"],
                )
                cat_id = categorizer.match_category_id(
                    norm["counterparty"],
                    norm["description"],
                    norm["amount"],
                    account_id=account_id,
                    raw_json=norm["raw_json"],
                    counterparty_iban=norm["counterparty_iban"],
                    tx_type=tx_type,
                )
                cur_tx = conn.execute(
                    """
                    INSERT OR IGNORE INTO transactions
                        (account_id, dedup_hash, booking_date, value_date, amount, currency,
                         counterparty, description, category_id, tx_type, status, raw_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'BOOK', ?, ?)
                    """,
                    (
                        account_id,
                        norm["dedup_hash"],
                        norm["booking_date"],
                        norm["value_date"],
                        norm["amount"],
                        norm["currency"],
                        norm["counterparty"],
                        norm["description"],
                        cat_id,
                        tx_type,
                        norm["raw_json"],
                        now,
                    ),
                )
                if cur_tx.rowcount > 0:
                    imported += 1
                else:
                    skipped += 1

        return {
            "account_id": account_id,
            "account_name": account_name,
            "iban": norm_iban,
            "balance": round(balance, 2) if balance is not None else None,
            "imported": imported,
            "skipped": skipped,
        }

    # ------------------------------------------------------------------
    # Full Sync Orchestration & Interactive TAN Confirmation
    # ------------------------------------------------------------------
    def _execute_sync_with_client(self, client: Any, days_back: int = 90) -> dict[str, Any]:
        from fints.client import NeedTANResponse

        discovered = self._discover_accounts_from_client(client)
        categorizer = CategorizerService(self.db)
        start_d = date.today() - timedelta(days=max(1, min(365, int(days_back))))
        end_d = date.today()

        cash_results: list[dict[str, Any]] = []
        depot_results: list[dict[str, Any]] = []
        errors: list[str] = []

        for acc in discovered:
            atype = acc["account_type"]
            sa = acc["sepa_account"]
            if atype == "loan":
                continue

            if atype == "investment":
                try:
                    raw_h = client.get_holdings(sa)
                    if isinstance(raw_h, NeedTANResponse):
                        raise IngFinTSNeedTAN(self._register_pending_tan(client, raw_h, action="sync", days_back=days_back))
                    res_d = self.sync_depot_holdings(
                        acc["account_number"],
                        raw_h or [],
                        product_name=acc["product_name"],
                        owner_name=acc["owner_name"],
                        currency=acc["currency"],
                    )
                    depot_results.append(res_d)
                except IngFinTSNeedTAN:
                    raise
                except Exception as exc:
                    logger.warning("ING FinTS holdings error (%s): %s", acc["account_number"], exc)
                    errors.append(f"Depot {acc['account_number']}: {exc}")
            else:
                try:
                    bal_val: float | None = None
                    try:
                        bal_obj = client.get_balance(sa)
                        if isinstance(bal_obj, NeedTANResponse):
                            raise IngFinTSNeedTAN(
                                self._register_pending_tan(client, bal_obj, action="sync", days_back=days_back)
                            )
                        if bal_obj is not None and hasattr(bal_obj, "amount"):
                            bal_val = _to_float(bal_obj.amount)
                        elif bal_obj is not None and hasattr(bal_obj, "value"):
                            bal_val = _to_float(bal_obj.value)
                    except IngFinTSNeedTAN:
                        raise
                    except Exception as exc_b:
                        logger.debug("ING FinTS balance error (%s): %s", acc["iban"] or acc["account_number"], exc_b)

                    raw_txs = client.get_transactions(sa, start_date=start_d, end_date=end_d)
                    if isinstance(raw_txs, NeedTANResponse):
                        raise IngFinTSNeedTAN(
                            self._register_pending_tan(client, raw_txs, action="sync", days_back=days_back)
                        )
                    res_c = self.sync_cash_account(
                        iban=acc["iban"],
                        account_number=acc["account_number"],
                        account_type=atype,
                        product_name=acc["product_name"],
                        owner_name=acc["owner_name"],
                        currency=acc["currency"],
                        balance=bal_val,
                        raw_transactions=raw_txs or [],
                        categorizer=categorizer,
                    )
                    cash_results.append(res_c)
                except IngFinTSNeedTAN:
                    raise
                except Exception as exc:
                    logger.warning("ING FinTS cash error (%s): %s", acc["iban"] or acc["account_number"], exc)
                    errors.append(f"{acc['product_name']} ({acc['iban'] or acc['account_number']}): {exc}")

        total_tx_imported = sum(r["imported"] for r in cash_results)
        total_tx_skipped = sum(r["skipped"] for r in cash_results)
        total_trades_added = sum(r["buys_added"] + r["sells_added"] for r in depot_results)

        if total_tx_imported > 0:
            try:
                TransactionTypeService(self.db).recompute_all(only_missing=False)
            except Exception:
                logger.exception("Erreur recalcul tx_type post-ING FinTS")

        if depot_results:
            try:
                MarketPriceService(self.db).recalculate_investment_account_balances()
            except Exception:
                logger.exception("Erreur recalcul soldes bourse post-ING FinTS")

        status = "success" if not errors else ("warning" if (cash_results or depot_results) else "error")
        summary_msg = (
            f"ING FinTS : {len(cash_results)} Extra-Konto(s) ({total_tx_imported} op.), "
            f"{len(depot_results)} Direkt-Depot(s) ({total_trades_added} mouvement(s) titres)"
        )
        if errors:
            summary_msg += f" — {'; '.join(errors[:2])}"

        now = utc_now_iso()
        self.db.set_setting("ing_fints_last_sync", now)
        self.db.set_setting("ing_fints_last_status", summary_msg[:240])
        self.db.log_sync_run(
            source="ing_fints",
            status=status,
            items_imported=total_tx_imported + total_trades_added,
            items_skipped=total_tx_skipped,
            message=summary_msg,
        )

        return {
            "status": status,
            "cash_accounts": cash_results,
            "depots": depot_results,
            "transactions_imported": total_tx_imported,
            "transactions_skipped": total_tx_skipped,
            "trades_added": total_trades_added,
            "errors": errors,
            "message": summary_msg,
        }

    def sync_all(self, days_back: int = 90) -> dict[str, Any]:
        from fints.client import NeedTANResponse

        client = self._build_client()
        try:
            self._bootstrap_tan(client)
            with client:
                if isinstance(getattr(client, "init_tan_response", None), NeedTANResponse):
                    return self._register_pending_tan(client, client.init_tan_response, action="sync", days_back=days_back)
                result = self._execute_sync_with_client(client, days_back=days_back)
            self._save_client_state(client)
            return result
        except IngFinTSNeedTAN as sig:
            return sig.tan_payload
        except IngFinTSError:
            raise
        except Exception as exc:
            err_msg = self._format_fints_exception(exc)
            self.db.set_setting("ing_fints_last_status", err_msg[:240])
            self.db.log_sync_run(source="ing_fints", status="error", message=err_msg)
            raise IngFinTSError(err_msg) from exc

    def confirm_tan(self, tan_id: str, tan: str = "") -> dict[str, Any]:
        """Resume a pending ING FinTS TAN / decoupled app confirmation and finish the requested action."""
        from fints.client import NeedTANResponse

        _cleanup_expired_tans()
        entry = _PENDING_TANS.get(tan_id)
        if not entry:
            raise IngFinTSError("Session TAN expirée ou introuvable. Relance le test ou la synchronisation ING.")

        client = self._build_client(from_data=entry["client_blob"])
        challenge = NeedTANResponse.from_data(entry["challenge_blob"])
        try:
            with client:
                resp = client.send_tan(challenge, (tan or "").strip())
                if isinstance(resp, NeedTANResponse):
                    # Decoupled app push not yet approved by the user
                    entry["client_blob"] = client.deconstruct(including_private=True)
                    entry["challenge_blob"] = resp.get_data()
                    entry["created_ts"] = time.time()
                    return {
                        "status": "need_tan",
                        "tan_id": tan_id,
                        "decoupled": bool(getattr(resp, "decoupled", entry["decoupled"])),
                        "challenge": str(getattr(resp, "challenge", "") or "En attente de validation dans ton app ING Banking to go…"),
                        "action": entry["action"],
                    }

                _PENDING_TANS.pop(tan_id, None)
                if entry["action"] == "test":
                    discovered = self._discover_accounts_from_client(client)
                    self._save_client_state(client)
                    clean_list = [
                        {
                            "account_number": d["account_number"],
                            "iban": d["iban"],
                            "product_name": d["product_name"],
                            "owner_name": d["owner_name"],
                            "account_type": d["account_type"],
                        }
                        for d in discovered
                    ]
                    depots = sum(1 for d in clean_list if d["account_type"] == "investment")
                    cash = sum(1 for d in clean_list if d["account_type"] in ("savings", "checking"))
                    return {
                        "status": "ok",
                        "ok": True,
                        "accounts_count": len(clean_list),
                        "cash_accounts_count": cash,
                        "depots_count": depots,
                        "accounts": clean_list,
                        "message": f"Connexion ING FinTS validée : {cash} Extra-Konto(s) et {depots} Direkt-Depot(s).",
                    }

                result = self._execute_sync_with_client(client, days_back=int(entry.get("days_back") or 90))
            self._save_client_state(client)
            return result
        except IngFinTSNeedTAN as sig:
            _PENDING_TANS.pop(tan_id, None)
            return sig.tan_payload
        except IngFinTSError:
            raise
        except Exception as exc:
            _PENDING_TANS.pop(tan_id, None)
            raise IngFinTSError(self._format_fints_exception(exc)) from exc
