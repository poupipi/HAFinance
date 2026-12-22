"""Privacy-first Gemini AI transaction categorizer & taxonomy advisor.

Features:
- Strictly anonymizes all PII (IBANs, card/account numbers, reference IDs, emails,
  dates, exact amounts) locally BEFORE sending grouped unique merchants to Gemini.
- Automatic retry with backoff + fallback model selection on HTTP 503/429 spikes.
- Taxonomy advisor: inspects ALL anonymized transactions to propose tailored new categories.
- Full-history batch classification (scope='all' or 'uncategorized') with pagination
  so large histories never hit Home Assistant Ingress 60s timeouts.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from app.database import Database, db as default_db

logger = logging.getLogger(__name__)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEPRECATED_MODELS = {"gemini-2.5-flash", "gemini-2.0-flash"}
FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3-flash-preview",
    "gemini-2.5-flash-lite",
]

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
    return s[:240]


def amount_bucket(amount: float) -> str:
    """Privacy-preserving coarse amount range (never sends exact amount)."""
    a = abs(float(amount))
    if a < 15:
        return "<15€"
    if a < 50:
        return "15-50€"
    if a < 200:
        return "50-200€"
    if a < 800:
        return "200-800€"
    return ">800€"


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

    def is_auto_categorize_enabled(self) -> bool:
        return self.db.get_setting("gemini_auto_categorize_new", "0") == "1"

    def save_config(
        self,
        api_key: str | None = None,
        model: str | None = None,
        auto_categorize_new: bool | None = None,
    ) -> None:
        if api_key is not None and api_key.strip():
            self.db.set_setting("gemini_api_key", api_key.strip())
        if model is not None and model.strip():
            self.db.set_setting("gemini_model", model.strip())
        if auto_categorize_new is not None:
            self.db.set_setting("gemini_auto_categorize_new", "1" if auto_categorize_new else "0")

    def get_max_transaction_id(self) -> int:
        with self.db.session() as conn:
            row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM transactions").fetchone()
            return int(row["max_id"] or 0) if row else 0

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
            total_count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            amazon_count = conn.execute(
                "SELECT COUNT(*) FROM transactions "
                "WHERE LOWER(counterparty) LIKE '%amazon%' OR LOWER(counterparty) LIKE '%amzn%' "
                "   OR LOWER(description) LIKE '%amazon%' OR LOWER(description) LIKE '%amzn%'"
            ).fetchone()[0]
            amazon_enriched = conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE raw_json LIKE '%\"amazon_match\"%'"
            ).fetchone()[0]
            years = [
                {"period": r["y"], "count": int(r["cnt"])}
                for r in conn.execute(
                    "SELECT substr(booking_date, 1, 4) AS y, COUNT(*) AS cnt "
                    "FROM transactions GROUP BY y ORDER BY y DESC"
                ).fetchall()
                if r["y"]
            ]
            months = [
                {"period": r["m"], "count": int(r["cnt"])}
                for r in conn.execute(
                    "SELECT substr(booking_date, 1, 7) AS m, COUNT(*) AS cnt "
                    "FROM transactions GROUP BY m ORDER BY m DESC LIMIT 36"
                ).fetchall()
                if r["m"]
            ]
            last_auto = conn.execute(
                "SELECT finished_at, status, message FROM sync_runs "
                "WHERE source = 'gemini_ai_auto' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return {
            "configured": bool(key),
            "key_masked": masked,
            "model": self.get_model(),
            "auto_categorize_new": self.is_auto_categorize_enabled(),
            "last_auto_sync": last_auto["finished_at"] if last_auto else None,
            "last_auto_status": last_auto["message"] if last_auto else "",
            "uncategorized_count": int(uncat_count),
            "total_transactions": int(total_count),
            "amazon_count": int(amazon_count),
            "amazon_enriched_count": int(amazon_enriched),
            "available_years": years,
            "available_months": months,
        }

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

    def _collect_groups(
        self,
        scope: str = "uncategorized",
        offset: int = 0,
        max_groups: int = 35,
        period: str = "",
        since_tx_id: int | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        period = (period or "").strip()
        clauses = ["1=1"]
        params: list[Any] = []

        if since_tx_id is not None:
            clauses.append("t.id > ?")
            params.append(int(since_tx_id))
            clauses.append("t.is_demo = 0")

        if len(period) == 4 and period.isdigit():
            clauses.append("substr(t.booking_date, 1, 4) = ?")
            params.append(period)
        elif len(period) == 7 and period[4] == "-":
            clauses.append("substr(t.booking_date, 1, 7) = ?")
            params.append(period)

        with self.db.session() as conn:
            if scope == "amazon":
                clauses.append(
                    "(LOWER(t.counterparty) LIKE '%amazon%' OR LOWER(t.counterparty) LIKE '%amzn%' "
                    "OR LOWER(t.description) LIKE '%amazon%' OR LOWER(t.description) LIKE '%amzn%' "
                    "OR t.raw_json LIKE '%\"amazon_match\"%')"
                )
            elif scope != "all":
                uncat_row = conn.execute("SELECT id FROM categories WHERE name = 'Non catégorisé'").fetchone()
                uncat_id = uncat_row["id"] if uncat_row else -1
                clauses.append("(t.category_id IS NULL OR t.category_id = ?)")
                params.append(uncat_id)

            where_sql = " AND ".join(clauses)
            rows = conn.execute(
                f"""
                SELECT t.id, t.booking_date, t.amount, t.counterparty, t.description,
                       t.raw_json,
                       a.name AS account_name,
                       COALESCE(c.name, 'Non catégorisé') AS current_category
                FROM transactions t
                JOIN accounts a ON t.account_id = a.id
                LEFT JOIN categories c ON t.category_id = c.id
                WHERE {where_sql}
                ORDER BY t.booking_date DESC
                LIMIT 10000
                """,
                params,
            ).fetchall()

        groups: dict[tuple[str, str, str], dict[str, Any]] = {}
        for r in rows:
            direction = "income" if float(r["amount"]) >= 0 else "expense"
            anon_cp = anonymize_text(r["counterparty"] or "")

            # For enriched Amazon orders, extract the exact matched product names from raw_json!
            desc_source = r["description"] or ""
            if r["raw_json"] and '"amazon_match"' in str(r["raw_json"]):
                try:
                    robj = json.loads(r["raw_json"])
                    amz_items = (robj.get("amazon_match") or {}).get("items") or []
                    if amz_items:
                        desc_source = "Produits Amazon : " + " ; ".join(str(x) for x in amz_items[:5])
                except Exception:
                    pass
            anon_desc = anonymize_text(desc_source)

            cp_low = anon_cp.lower()
            is_generic = (
                scope == "amazon"
                or not anon_cp
                or any(g in cp_low for g in GENERIC_NO_RULE_MERCHANTS)
            )
            group_key = (
                anon_cp.lower(),
                anon_desc.lower()[:110] if is_generic else "",
                direction,
            )

            if group_key not in groups:
                groups[group_key] = {
                    "anon_counterparty": anon_cp,
                    "anon_description": anon_desc,
                    "direction": direction,
                    "amounts": [],
                    "tx_ids": [],
                    "transactions": [],
                    "sample_date": r["booking_date"],
                    "current_category": r["current_category"],
                    "is_generic": is_generic,
                }
            groups[group_key]["amounts"].append(abs(float(r["amount"])))
            groups[group_key]["tx_ids"].append(r["id"])
            if len(groups[group_key]["transactions"]) < 15:
                groups[group_key]["transactions"].append(
                    {
                        "id": r["id"],
                        "booking_date": r["booking_date"],
                        "amount": r["amount"],
                        "counterparty": r["counterparty"],
                        "description": r["description"],
                        "account_name": r["account_name"],
                    }
                )

        for g in groups.values():
            avg_a = sum(g["amounts"]) / len(g["amounts"]) if g["amounts"] else 0.0
            g["amount_range"] = amount_bucket(avg_a)

        ordered = sorted(groups.values(), key=lambda g: (len(g["tx_ids"]), g["sample_date"]), reverse=True)
        total_groups = len(ordered)
        return ordered[offset : offset + max_groups], total_groups

    def _build_few_shot_examples(self) -> str:
        """Collect up to 2 anonymized examples per already-used category to teach Gemini user style."""
        with self.db.session() as conn:
            rows = conn.execute(
                """
                SELECT c.name AS cat_name, t.counterparty, COUNT(*) AS cnt
                FROM transactions t
                JOIN categories c ON t.category_id = c.id
                WHERE c.name != 'Non catégorisé' AND t.counterparty != ''
                GROUP BY c.name, t.counterparty
                ORDER BY cnt DESC
                LIMIT 200
                """
            ).fetchall()
        by_cat: dict[str, list[str]] = {}
        for r in rows:
            cn = r["cat_name"]
            if len(by_cat.get(cn, [])) >= 3:
                continue
            cleaned = anonymize_text(r["counterparty"])
            if cleaned and cleaned not in by_cat.get(cn, []):
                by_cat.setdefault(cn, []).append(cleaned)
        if not by_cat:
            return ""
        lines = [f"- {cat}: {', '.join(ex)}" for cat, ex in sorted(by_cat.items())]
        return "Exemples anonymisés des catégories déjà utilisées par cet utilisateur :\n" + "\n".join(lines) + "\n\n"

    def _call_gemini_json(self, prompt: str) -> tuple[Any, str]:
        """Call Gemini REST API with automatic retry and fallback models on 503/429/404."""
        api_key = self.get_api_key()
        if not api_key:
            raise AICategorizerError("Clé API Gemini non configurée.")

        primary = self.get_model()
        candidates = [primary] + [m for m in FALLBACK_MODELS if m != primary]
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.15,
                "responseMimeType": "application/json",
            },
        }

        last_err = ""
        for model in candidates:
            url = f"{GEMINI_API_BASE}/{model}:generateContent"
            for attempt in range(2):
                try:
                    with httpx.Client(timeout=40.0) as client:
                        resp = client.post(url, params={"key": api_key}, json=payload)
                except httpx.HTTPError as exc:
                    last_err = f"Erreur réseau ({model}) : {exc}"
                    time.sleep(1.0)
                    continue

                if resp.status_code == 200:
                    data = resp.json()
                    try:
                        text = data["candidates"][0]["content"]["parts"][0]["text"]
                        return json.loads(text), model
                    except Exception as exc:
                        raise AICategorizerError(f"Réponse Gemini illisible ({model}) : {exc}") from exc

                try:
                    err_msg = resp.json().get("error", {}).get("message", resp.text)
                except Exception:
                    err_msg = resp.text
                last_err = f"Gemini HTTP {resp.status_code} ({model}) : {err_msg}"

                if resp.status_code in (503, 429):
                    logger.warning("%s — retry/fallback", last_err)
                    if attempt == 0:
                        time.sleep(1.5)
                        continue
                    break  # move to next fallback model
                if resp.status_code == 404:
                    logger.warning("%s — trying fallback model", last_err)
                    break  # model unavailable, try next candidate
                raise AICategorizerError(last_err)

        raise AICategorizerError(last_err or "Aucun modèle Gemini disponible pour le moment (503/429).")

    def _call_gemini(self, prompt: str) -> list[dict[str, Any]]:
        parsed, _ = self._call_gemini_json(prompt)
        if isinstance(parsed, dict) and "items" in parsed:
            parsed = parsed["items"]
        if not isinstance(parsed, list):
            raise AICategorizerError("JSON retourné par Gemini n'est pas une liste.")
        return parsed

    # ------------------------------------------------------------------
    # Phase A: Analyze ALL transactions & propose new tailored categories
    # ------------------------------------------------------------------
    def propose_taxonomy(self, max_sample_groups: int = 120, period: str = "") -> dict[str, Any]:
        groups, total_groups = self._collect_groups(
            scope="all", offset=0, max_groups=max_sample_groups, period=period
        )
        if not groups:
            return {
                "summary": "Aucune transaction à analyser pour le moment.",
                "suggested_categories": [],
                "analyzed_groups": 0,
                "total_groups": 0,
            }

        with self.db.session() as conn:
            categories = [dict(r) for r in conn.execute("SELECT id, name, kind, color FROM categories ORDER BY name").fetchall()]

        existing_names_lower = {c["name"].lower() for c in categories}
        cat_list_str = "\n".join(f"- {c['name']} ({c['kind']})" for c in categories)

        sample_payload = [
            {
                "merchant": g["anon_counterparty"],
                "description": g["anon_description"][:90],
                "direction": g["direction"],
                "count": len(g["tx_ids"]),
            }
            for g in groups
        ]

        prompt = (
            "Tu es un conseiller financier personnel franco-allemand.\n"
            "Voici les catégories existantes de l'utilisateur :\n"
            f"{cat_list_str}\n\n"
            "Voici un échantillon anonymisé de ses marchands et libellés (sans montants, sans dates, sans IBAN) :\n"
            f"{json.dumps(sample_payload, ensure_ascii=False)}\n\n"
            "Analyse ses habitudes de dépenses/revenus et propose entre 0 et 8 NOUVELLES catégories pertinentes en français "
            "qui manquent vraiment (ex: Enfants & Crèche, Santé & Pharmacie, Bricolage & Jardin, Cadeaux, Animaux, Frais bancaires, etc.), "
            "sans faire doublon avec les catégories existantes.\n"
            "Renvoie uniquement un objet JSON de la forme :\n"
            "{\n"
            '  "summary": "Court diagnostic en 2 phrases de son profil de transactions",\n'
            '  "suggested_categories": [\n'
            '    {"name": "Enfants & Scolarité", "kind": "expense", "color": "#f43f5e", "reason": "Plusieurs achats crèche / fournitures détectés"}\n'
            "  ]\n"
            "}\n"
            "Valeurs autorisées pour kind : expense, income, transfer, investment."
        )

        parsed, used_model = self._call_gemini_json(prompt)
        if not isinstance(parsed, dict):
            raise AICategorizerError("Format inattendu pour la proposition de catégories.")

        suggestions = []
        valid_kinds = {"expense", "income", "transfer", "investment"}
        for s in parsed.get("suggested_categories") or []:
            name = str(s.get("name") or "").strip()[:60]
            if not name or name.lower() in existing_names_lower:
                continue
            kind = str(s.get("kind") or "expense").strip().lower()
            if kind not in valid_kinds:
                kind = "expense"
            color = str(s.get("color") or "#3b82f6").strip()
            if not re.match(r"^#[0-9a-fA-F]{6}$", color):
                color = "#3b82f6"
            suggestions.append(
                {
                    "name": name,
                    "kind": kind,
                    "color": color,
                    "reason": str(s.get("reason") or "").strip(),
                }
            )

        return {
            "summary": str(parsed.get("summary") or "").strip(),
            "suggested_categories": suggestions,
            "analyzed_groups": len(groups),
            "total_groups": total_groups,
            "model": used_model,
        }

    # ------------------------------------------------------------------
    # Phase B: Classify a batch of groups (all or uncategorized)
    # ------------------------------------------------------------------
    def preview_categorization(
        self,
        max_groups: int = 35,
        scope: str = "uncategorized",
        offset: int = 0,
        period: str = "",
        since_tx_id: int | None = None,
    ) -> dict[str, Any]:
        groups, total_groups = self._collect_groups(
            scope=scope, offset=offset, max_groups=max_groups, period=period, since_tx_id=since_tx_id
        )
        if not groups:
            return {
                "proposals": [],
                "sent_items_count": 0,
                "offset": offset,
                "total_groups": total_groups,
                "has_more": False,
                "message": "Aucune transaction à analyser dans ce lot.",
            }

        with self.db.session() as conn:
            categories = [dict(r) for r in conn.execute("SELECT id, name, kind FROM categories ORDER BY name").fetchall()]

        cat_by_name = {c["name"]: c for c in categories}
        cat_list_str = "\n".join(f"- {c['name']} ({c['kind']})" for c in categories)

        anon_payload = [
            {
                "id": idx,
                "merchant": g["anon_counterparty"],
                "description": g["anon_description"],
                "direction": g["direction"],
                "amount_range": g.get("amount_range", ""),
            }
            for idx, g in enumerate(groups)
        ]

        few_shot = self._build_few_shot_examples()
        amazon_instruction = (
            "IMPORTANT : ce sont des commandes Amazon — classe chaque commande selon les PRODUITS achetés indiqués dans 'description' (ex: couches/café -> Courses, livres/jouets/LEGO -> Loisirs, câbles/maison -> Shopping & Maison, etc.).\n"
            if scope == "amazon"
            else "Si 'description' liste des produits Amazon, classe selon la nature des produits achetés.\n"
        )

        prompt = (
            "Tu es un assistant comptable personnel franco-allemand (banques DKB, ING, PayPal, Amazon).\n"
            "Classe chaque élément dans UNE SEULE catégorie exacte de la liste suivante :\n"
            f"{cat_list_str}\n\n"
            f"{few_shot}"
            "Règles :\n"
            "1. Utilise EXACTEMENT un nom de catégorie de la liste ci-dessus.\n"
            f"2. {amazon_instruction}"
            "3. Utilise 'amount_range' (tranche approximative anonyme) pour distinguer petits achats courants, abonnements et grosses charges.\n"
            "4. Pour 'rule_pattern', propose un mot-clé court réutilisable (ex: 'ROSSMANN', 'DECATHLON') "
            "UNIQUEMENT si le marchand correspond toujours à la même catégorie. "
            "Laisse 'rule_pattern' vide ('') pour les marchands génériques (Amazon, PayPal, virements entre particuliers).\n"
            "5. Renvoie uniquement un tableau JSON de la forme :\n"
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
                    "id": offset + idx,
                    "anon_counterparty": g["anon_counterparty"],
                    "anon_description": g["anon_description"],
                    "direction": g["direction"],
                    "tx_count": len(g["tx_ids"]),
                    "tx_ids": g["tx_ids"],
                    "transactions": g["transactions"],
                    "sample_date": g["sample_date"],
                    "current_category": g["current_category"],
                    "suggested_category_id": cat_obj["id"] if cat_obj else None,
                    "suggested_category_name": cat_obj["name"] if cat_obj else "Non catégorisé",
                    "changed": (cat_obj["name"] if cat_obj else "Non catégorisé") != g["current_category"],
                    "confidence": str(res.get("confidence") or "medium").lower(),
                    "rule_pattern": rule_pat,
                }
            )

        next_offset = offset + len(groups)
        return {
            "proposals": proposals,
            "sent_items_count": len(anon_payload),
            "offset": offset,
            "next_offset": next_offset,
            "total_groups": total_groups,
            "has_more": next_offset < total_groups,
            "model": self.get_model(),
            "message": f"Lot {offset + 1}–{next_offset} / {total_groups} groupes analysé (données anonymisées).",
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

    def auto_categorize_new_transactions(
        self,
        since_tx_id: int,
        batch_size: int = 45,
        max_batches: int = 3,
    ) -> dict[str, Any]:
        """Automatically categorize ONLY newly imported transactions (id > since_tx_id)
        that remained 'Non catégorisé' after local rules & history matching.

        Never touches historical transactions and never creates silent local rules.
        """
        if not self.is_auto_categorize_enabled() or not self.get_api_key():
            return {"enabled": False, "considered": 0, "categorized": 0, "skipped": 0}

        considered = 0
        categorized = 0
        offset = 0

        try:
            for _ in range(max_batches):
                preview = self.preview_categorization(
                    max_groups=batch_size,
                    scope="uncategorized",
                    offset=offset,
                    since_tx_id=int(since_tx_id),
                )
                proposals = preview.get("proposals") or []
                if not proposals:
                    break

                to_apply: list[dict[str, Any]] = []
                for p in proposals:
                    tx_ids = p.get("tx_ids") or []
                    considered += len(tx_ids)
                    cat_id = p.get("suggested_category_id")
                    cat_name = str(p.get("suggested_category_name") or "").strip()
                    if cat_id and cat_name and cat_name != "Non catégorisé":
                        to_apply.append(
                            {
                                "tx_ids": tx_ids,
                                "category_id": int(cat_id),
                                "create_rule": False,
                            }
                        )

                if to_apply:
                    with self.db.session() as conn:
                        for item in to_apply:
                            for tid in item["tx_ids"]:
                                cur = conn.execute(
                                    "UPDATE transactions SET category_id = ? WHERE id = ?",
                                    (int(item["category_id"]), int(tid)),
                                )
                                categorized += cur.rowcount

                if not preview.get("has_more"):
                    break
                offset += max(0, len(proposals) - len(to_apply))
        except Exception as exc:
            logger.warning("Erreur auto-catégorisation IA Gemini : %s", exc)
            self.db.log_sync_run(
                source="gemini_ai_auto",
                status="error",
                items_imported=categorized,
                items_skipped=max(0, considered - categorized),
                message=f"Erreur auto-catégorisation IA : {exc}",
            )
            return {
                "enabled": True,
                "considered": considered,
                "categorized": categorized,
                "skipped": max(0, considered - categorized),
                "error": str(exc),
            }

        skipped = max(0, considered - categorized)
        if considered > 0:
            self.db.log_sync_run(
                source="gemini_ai_auto",
                status="success",
                items_imported=categorized,
                items_skipped=skipped,
                message=(
                    f"{categorized} nouvelle(s) opération(s) non classée(s) catégorisée(s) par Gemini "
                    f"(sur {considered} examinée(s), 0 règle créée)."
                ),
            )
        return {
            "enabled": True,
            "considered": considered,
            "categorized": categorized,
            "skipped": skipped,
        }
