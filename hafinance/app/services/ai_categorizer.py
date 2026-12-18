"""Privacy-first Gemini AI transaction categorizer.

Strictly anonymizes all PII (IBANs, card/account numbers, reference IDs, emails,
dates, exact amounts) locally BEFORE sending grouped unique merchants to Gemini.
Supports human-in-the-loop preview + optional automatic rule creation.
"""

from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from typing import Any

import httpx

from app.database import Database, db as default_db

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEPRECATED_MODELS = {"gemini-2.5-flash", "gemini-2.0-flash"}

# Regex patterns stripped locally before any external API call
_RE_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]){11,30}\b", re.IGNORECASE)
_RE_EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_RE_AMZ_ORDER = re.compile(r"\b\d{3}-\d{7}-\d{7}\b")
_RE_DATE = re.compile(r"\b(?:\d{4}-\d{2}-\d{2}|\d{2}[./-]\d{2}[./-]\d{2,4})\b")
_RE_LONG_NUM = re.compile(r"\b\d{5,}\b")
_RE_REF_CODE = re.compile(r"\b(?:EREF|MREF|CRED|KREF|SVWZ|ABWA|MANDAT|KUNDENNR)[+:\s]*[^\s|]+", re.IGNORECASE)
_RE_AMOUNT = re.compile(r"\b\d+[.,]\d{2}\s?(?:EUR|€|USD|\$)\b", re.IGNORECASE)

GENERIC_NO_RULE_MERCHANTS = {
    "amazon", "amzn", "paypal", "barzahlung", "bargeld", "atm", "geldautomat",
    "uberweisung", "ueberweisung", "virement", "lastschrift", "kartenzahlung",
}


class AICategorizerError(RuntimeError):
    """Raised when Gemini configuration or API invocation fails."""


def anonymize_text(text: str) -> str:
    """Remove sensitive personal/banking identifiers while preserving merchant & product clues."""
    if not text:
        return ""
    s = str(text)
    s = _RE_IBAN.sub("[IBAN]", s)
    s = _RE_EMAIL.sub("[EMAIL]", s)
    s = _RE_AMZ_ORDER.sub("[ORDER]", s)
    s = _RE_REF_CODE.sub("", s)
    s = _RE_DATE.sub("", s)
    s = _RE_AMOUNT.sub("", s)
    s = _RE_LONG_NUM.sub("[NUM]", s)
    s = re.sub(r"\s+", " ", s).strip(" |-:,;")
    return s[:160]


class GeminiCategorizerService:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def get_api_key(self) -> str:
        return self.db.get_setting("gemini_api_key", "").strip()

    def get_model(self) -> str:
        saved = self.db.get_setting("gemini_model", "").strip()
        if not saved or saved in DEPRECATED_MODELS:
            return DEFAULT_GEMINI_MODEL
        return saved

    def list_available_models(self) -> list[str]:
        api_key = self.get_api_key()
        if not api_key:
            raise AICategorizerError("Clé API Gemini non configurée.")
        try:
            with httpx.Client(timeout=20.0) as client:
                resp = client.get(GEMINI_API_BASE, params={"key": api_key})
        except httpx.HTTPError as exc:
            raise AICategorizerError(f"Erreur réseau Gemini : {exc}") from exc
        if resp.status_code >= 400:
            raise AICategorizerError(f"Gemini HTTP {resp.status_code} : {resp.text}")
        models = []
        for m in resp.json().get("models", []):
            methods = m.get("supportedGenerationMethods") or []
            name = str(m.get("name") or "")
            if "generateContent" in methods and "gemini" in name.lower():
                models.append(name.replace("models/", ""))
        return sorted(set(models), reverse=True)

    def save_config(self, api_key: str | None = None, model: str | None = None) -> None:
        if api_key is not None and api_key.strip():
            self.db.set_setting("gemini_api_key", api_key.strip())
        if model is not None and model.strip():
            self.db.set_setting("gemini_model", model.strip())

    def clear_api_key(self) -> None:
        self.db.set_setting("gemini_api_key", "")

    def get_status(self) -> dict[str, Any]:
        key = self.get_api_key()
        masked = f"{key[:6]}...{key[-4:]}" if len(key) >= 12 else ("***" if key else "")
        with self.db.session() as conn:
            uncat_row = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()
            uncat_id = uncat_row["id"] if uncat_row else -1
            uncat_count = conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE category_id IS NULL OR category_id = ?",
                (uncat_id,),
            ).fetchone()[0]
        return {
            "configured": bool(key),
            "key_masked": masked,
            "model": self.get_model(),
            "uncategorized_count": int(uncat_count),
        }

    def _collect_uncategorized_groups(self, max_groups: int = 35) -> list[dict[str, Any]]:
        with self.db.session() as conn:
            uncat_row = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()
            uncat_id = uncat_row["id"] if uncat_row else -1
            rows = conn.execute(
                """
                SELECT id, booking_date, amount, counterparty, description
                FROM transactions
                WHERE category_id IS NULL OR category_id = ?
                ORDER BY booking_date DESC
                LIMIT 2000
                """,
                (uncat_id,),
            ).fetchall()

        groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in rows:
            direction = "income" if float(r["amount"]) >= 0 else "expense"
            anon_cp = anonymize_text(r["counterparty"] or "")
            anon_desc = anonymize_text(r["description"] or "")

            # Group by merchant unless generic (Amazon/PayPal -> group by description too so each product is classified!)
            cp_low = anon_cp.lower()
            is_generic = not anon_cp or any(g in cp_low for g in GENERIC_NO_RULE_MERCHANTS)
            group_key = (
                anon_cp.lower(),
                anon_desc.lower()[:80] if is_generic else "",
                direction,
            )

            if group_key not in groups:
                groups[group_key] = {
                    "anon_counterparty": anon_cp,
                    "anon_description": anon_desc,
                    "direction": direction,
                    "tx_ids": [],
                    "sample_date": r["booking_date"],
                    "is_generic": is_generic,
                }
            groups[group_key]["tx_ids"].append(r["id"])

        ordered = sorted(groups.values(), key=lambda g: len(g["tx_ids"]), reverse=True)
        return ordered[:max_groups]

    def _call_gemini(self, prompt: str) -> list[dict[str, Any]]:
        api_key = self.get_api_key()
        if not api_key:
            raise AICategorizerError("Clé API Gemini non configurée.")
        model = self.get_model()
        url = f"{GEMINI_API_BASE}/{model}:generateContent"

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
            },
        }
        try:
            with httpx.Client(timeout=45.0) as client:
                resp = client.post(url, params={"key": api_key}, json=payload)
        except httpx.HTTPError as exc:
            raise AICategorizerError(f"Erreur réseau Gemini : {exc}") from exc

        if resp.status_code >= 400:
            try:
                err_msg = resp.json().get("error", {}).get("message", resp.text)
            except Exception:
                err_msg = resp.text
            raise AICategorizerError(f"Gemini HTTP {resp.status_code} : {err_msg}")

        data = resp.json()
        try:
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(text)
            if isinstance(parsed, dict) and "items" in parsed:
                parsed = parsed["items"]
            if not isinstance(parsed, list):
                raise ValueError("JSON retourné n'est pas une liste.")
            return parsed
        except Exception as exc:
            raise AICategorizerError(f"Réponse Gemini illisible : {exc}") from exc

    def preview_categorization(self, max_groups: int = 35) -> dict[str, Any]:
        groups = self._collect_uncategorized_groups(max_groups=max_groups)
        if not groups:
            return {"proposals": [], "sent_items_count": 0, "message": "Toutes tes transactions sont déjà catégorisées !"}

        with self.db.session() as conn:
            categories = [dict(r) for r in conn.execute("SELECT id, name, kind FROM categories ORDER BY name").fetchall()]

        cat_by_name = {c["name"]: c for c in categories}
        cat_list_str = "\n".join(f"- {c['name']} ({c['kind']})" for c in categories)

        # Strictly anonymized payload sent to Gemini (NO dates, NO exact amounts, NO IBANs)
        anon_payload = [
            {
                "id": idx,
                "merchant": g["anon_counterparty"],
                "description": g["anon_description"],
                "direction": g["direction"],
            }
            for idx, g in enumerate(groups)
        ]

        prompt = (
            "Tu es un assistant comptable personnel franco-allemand (banques DKB, ING, PayPal, Amazon).\n"
            "Classe chaque élément dans UNE SEULE catégorie exacte de la liste suivante :\n"
            f"{cat_list_str}\n\n"
            "Règles :\n"
            "1. Utilise EXACTEMENT un nom de catégorie de la liste ci-dessus.\n"
            "2. Pour 'rule_pattern', propose un mot-clé court réutilisable (ex: 'ROSSMANN', 'DECATHLON') "
            "UNIQUEMENT si le marchand correspond toujours à la même catégorie. "
            "Laisse 'rule_pattern' vide ('') pour les marchands génériques (Amazon, PayPal, virements entre particuliers).\n"
            "3. Renvoie uniquement un tableau JSON de la forme :\n"
            '[{"id": 0, "category": "Courses & Alimentation", "confidence": "high", "rule_pattern": "ROSSMANN"}]\n\n'
            f"Éléments anonymisés à classer :\n{json.dumps(anon_payload, ensure_ascii=False)}"
        )

        raw_results = self._call_gemini(prompt)
        by_idx = {int(item["id"]): item for item in raw_results if "id" in item}

        proposals: list[dict[str, Any]] = []
        for idx, g in enumerate(groups):
            res = by_idx.get(idx, {})
            cat_name = str(res.get("category") or "Non catégorisé").strip()
            cat_obj = cat_by_name.get(cat_name) or cat_by_name.get("Non catégorisé")
            rule_pat = str(res.get("rule_pattern") or "").strip()
            if g["is_generic"] or any(gen in rule_pat.lower() for gen in GENERIC_NO_RULE_MERCHANTS):
                rule_pat = ""

            proposals.append(
                {
                    "id": idx,
                    "anon_counterparty": g["anon_counterparty"],
                    "anon_description": g["anon_description"],
                    "direction": g["direction"],
                    "tx_count": len(g["tx_ids"]),
                    "tx_ids": g["tx_ids"],
                    "sample_date": g["sample_date"],
                    "suggested_category_id": cat_obj["id"] if cat_obj else None,
                    "suggested_category_name": cat_obj["name"] if cat_obj else "Non catégorisé",
                    "confidence": str(res.get("confidence") or "medium").lower(),
                    "rule_pattern": rule_pat,
                }
            )

        return {
            "proposals": proposals,
            "sent_items_count": len(anon_payload),
            "model": self.get_model(),
            "message": f"{len(proposals)} groupe(s) analysé(s) par {self.get_model()} (données anonymisées).",
        }

    def apply_proposals(self, items: list[dict[str, Any]]) -> dict[str, int]:
        updated_tx = 0
        created_rules = 0
        with self.db.session() as conn:
            for item in items:
                cat_id = item.get("category_id")
                tx_ids = item.get("tx_ids") or []
                if not cat_id or not tx_ids:
                    continue
                for tid in tx_ids:
                    cur = conn.execute(
                        "UPDATE transactions SET category_id = ? WHERE id = ?",
                        (int(cat_id), int(tid)),
                    )
                    updated_tx += cur.rowcount

                rule_pattern = str(item.get("rule_pattern") or "").strip()
                if item.get("create_rule") and rule_pattern and len(rule_pattern) >= 3:
                    exists = conn.execute(
                        "SELECT id FROM categorization_rules WHERE LOWER(pattern) = ?",
                        (rule_pattern.lower(),),
                    ).fetchone()
                    if not exists:
                        rule_name = str(item.get("rule_name") or f"IA: {rule_pattern}")[:60]
                        conn.execute(
                            """
                            INSERT INTO categorization_rules
                                (name, pattern, match_field, category_id, priority, is_regex, enabled)
                            VALUES (?, ?, 'any', ?, 60, 0, 1)
                            """,
                            (rule_name, rule_pattern, int(cat_id)),
                        )
                        created_rules += 1

        self.db.log_sync_run(
            source="gemini_ai",
            status="success",
            items_imported=updated_tx,
            items_skipped=0,
            message=f"{updated_tx} opération(s) catégorisée(s) par Gemini, {created_rules} règle(s) locale(s) créée(s).",
        )
        return {"updated_transactions": updated_tx, "created_rules": created_rules}
