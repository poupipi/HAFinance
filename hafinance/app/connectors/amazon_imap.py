"""Read-only IMAP connector to automatically fetch Amazon order confirmations (DE / FR / EN)
and enrich bank transactions (Enable Banking / DKB / PayPal) with exact product names & ASIN links.

Uses only Python's standard library (`imaplib`, `email`, `html.parser`) with zero extra dependencies.
Always opens the mailbox with `readonly=True` so no email is ever marked read, moved, or deleted.
"""

from __future__ import annotations

import email
import html
import imaplib
import logging
import re
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import unquote

from app.database import Database, db as default_db, make_hash, utc_now_iso
from app.importers.amazon_csv import (
    normalize_amazon_website,
    reconcile_amazon_orders,
)
from app.importers.ing_pdf import parse_german_number

logger = logging.getLogger("hafinance.amazon_imap")

ORDER_ID_RE = re.compile(r"\b((?:D\d{2}|\d{3})-\d{7}-\d{7})\b")
ASIN_URL_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d|exec/obidos/asin)/([A-Z0-9]{10})(?:[/?&#]|$)", re.IGNORECASE)
ASIN_PARAM_RE = re.compile(r"(?:[?&]|%3F|%26)asin(?:=|%3D)([A-Z0-9]{10})\b", re.IGNORECASE)

ORDER_TOTAL_RE = re.compile(
    r"(?:Gesamtsumme|Endbetrag|Bestellsumme|Gesamtbetrag|Gesamtpreis|Summe\s+der\s+Bestellung|"
    r"Total\s+de\s+la\s+commande|Montant\s+total|Total\s+TTC|Total\s+g[ée]n[ée]ral|"
    r"Order\s+Total|Grand\s+Total|Total\s+for\s+this\s+order|^\s*(?:Total|Summe)\b)"
    r"[^\d\n]{0,25}?(?:\r?\n\s*)?(?:EUR|€|GBP|£|USD|\$)?\s*(\d{1,5}(?:[.,]\d{3})*[.,]\d{2})\s*(?:EUR|€|GBP|£|USD|\$)?",
    re.IGNORECASE | re.MULTILINE,
)

PRICE_TOKEN_RE = re.compile(
    r"(?:(?:EUR|€)\s*(\d{1,5}(?:[.,]\d{3})*[.,]\d{2})|(\d{1,5}(?:[.,]\d{3})*[.,]\d{2})\s*(?:EUR|€))",
    re.IGNORECASE,
)

SKIP_SUBJECT_RE = re.compile(
    r"verifizierung|verification\s+code|einmalpasswort|one-time\s+password|otp|"
    r"passwort|password|sicherheitswarnung|security\s+alert|"
    r"bewerten|rezension|wie\s+war|review\s+your|rate\s+your|évaluez|donnez\s+votre\s+avis|"
    r"empfehlungen|angebote\s+für|deals\s+for|newsletter|storniert|cancelled|annul[ée]e|"
    r"r[üu]ckfrage\s+zur\s+lieferung|"
    r"^\s*(?:delivered|out\s+for\s+delivery|zugestellt|in\s+zustellung|livr[ée]|en\s+cours\s+de\s+livraison)\s*:",
    re.IGNORECASE,
)

BOILERPLATE_LINK_RE = re.compile(
    r"^(?:amazon(?:\.[a-z.]+)?|bestellung\s+ansehen|bestelldetails|bestellung\s+verfolgen|"
    r"lieferung\s+verfolgen|sendung\s+verfolgen|paket\s+verfolgen|mein\s+konto|"
    r"view\s+or\s+manage\s+order|view\s+order|order\s+details|track\s+package|track\s+your\s+package|"
    r"afficher\s+la\s+commande|g[ée]rer\s+la\s+commande|suivre\s+votre\s+colis|suivre\s+le\s+colis|"
    r"votre\s+compte|kundenservice|hilfe|help|impressum|datenschutz|widerruf|"
    r"artikel\s+bewerten|jetzt\s+kaufen|mehr\s+erfahren|hier\s+klicken|click\s+here|"
    r"stornieren|zur[üu]cksenden|rücksendung|retourner|buy\s+it\s+again|nochmal\s+kaufen|"
    r"prime|audible|kindle|music|video|alexa)$",
    re.IGNORECASE,
)

IMAP_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class AmazonImapError(Exception):
    pass


def _decode_mime_header(raw: str | None) -> str:
    if not raw:
        return ""
    parts: list[str] = []
    for chunk, enc in decode_header(raw):
        if isinstance(chunk, bytes):
            try:
                parts.append(chunk.decode(enc or "utf-8", errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def _extract_asin_from_url(href: str) -> str:
    if not href:
        return ""
    decoded = href
    for _ in range(3):
        nxt = unquote(decoded)
        if nxt == decoded:
            break
        decoded = nxt
    m = ASIN_URL_RE.search(decoded)
    if m:
        return m.group(1).upper()
    m2 = ASIN_PARAM_RE.search(decoded)
    if m2:
        return m2.group(1).upper()
    return ""


def _clean_product_title(raw: str) -> str:
    s = html.unescape(raw or "")
    s = re.sub(r"\s+", " ", s).strip(" \t\r\n-*•·|:")
    s = re.sub(r"\.{3,}$", "", s).strip()
    if len(s) < 4:
        return ""
    if BOILERPLATE_LINK_RE.match(s):
        return ""
    low = s.lower()
    if any(
        bad in low
        for bad in (
            "bestellung ansehen",
            "lieferung verfolgen",
            "sendung verfolgen",
            "track package",
            "view order",
            "afficher la commande",
            "suivre votre colis",
            "mein konto",
            "amazon.de",
            "amazon.fr",
            "amazon.com",
            "http://",
            "https://",
        )
    ):
        return ""
    return s[:220]


class _AmazonHtmlExtractor(HTMLParser):
    """Extract product (asin, title) pairs and clean text from an Amazon confirmation HTML email."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._in_a = False
        self._cur_asin = ""
        self._cur_text: list[str] = []
        self._cur_alts: list[str] = []
        self._skip_depth = 0
        self.products_by_asin: dict[str, str] = {}
        self.product_order: list[str] = []
        self.text_chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in ("script", "style"):
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "a":
            asin = _extract_asin_from_url(attr_map.get("href", ""))
            if asin:
                self._in_a = True
                self._cur_asin = asin
                self._cur_text = []
                self._cur_alts = []
        elif t == "img" and self._in_a:
            alt = attr_map.get("alt") or attr_map.get("title") or ""
            if alt:
                self._cur_alts.append(alt)
        elif t in ("br", "p", "div", "tr", "li", "h1", "h2", "h3", "h4"):
            self.text_chunks.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style") and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if t == "a" and self._in_a:
            text_cand = _clean_product_title(" ".join(self._cur_text))
            alt_cand = ""
            for a in self._cur_alts:
                cleaned = _clean_product_title(a)
                if len(cleaned) > len(alt_cand):
                    alt_cand = cleaned
            best = text_cand if len(text_cand) >= len(alt_cand) else alt_cand
            if best:
                prev = self.products_by_asin.get(self._cur_asin, "")
                if self._cur_asin not in self.products_by_asin:
                    self.product_order.append(self._cur_asin)
                if len(best) > len(prev):
                    self.products_by_asin[self._cur_asin] = best
            self._in_a = False
            self._cur_asin = ""
            self._cur_text = []
            self._cur_alts = []
        elif t in ("p", "div", "tr", "li"):
            self.text_chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_a:
            self._cur_text.append(data)
        self.text_chunks.append(data)

    def get_plain_text(self) -> str:
        raw = "".join(self.text_chunks)
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        return "\n".join(ln for ln in lines if ln)


def _extract_plain_text_products(plain_text: str) -> list[tuple[str, float, float]]:
    """Extract (product_name, quantity, item_total) from Amazon DE/FR/EN plain-text confirmation emails.

    Handles both modern 2025/2026 bullet format:
        * Product Name
          Quantity: 1
          12.99 EUR
    and classic 'Verkauft von / Sold by / Vendu par' format.
    """
    items: list[tuple[str, float, float]] = []
    seen: set[str] = set()
    lines = [ln.strip() for ln in (plain_text or "").splitlines() if ln.strip()]

    marker_re = re.compile(
        r"^(?:verkauft\s+von|sold\s+by|vendu\s+par|menge\s*:|qty\s*:|quantity\s*:|quantit[ée]\s*:)",
        re.IGNORECASE,
    )
    qty_line_re = re.compile(r"^(?:quantity|qty|menge|quantit[ée])\s*:\s*(\d+)", re.IGNORECASE)
    qty_prefix_re = re.compile(r"^(?:\*\s*)?(\d+)\s*x\s+(.+)$", re.IGNORECASE)
    bullet_re = re.compile(r"^\*\s+(.+)$")

    for idx, ln in enumerate(lines):
        # Pattern 0: Modern Amazon bullet item followed within 3 lines by Quantity/Menge and/or Price
        m_bul = bullet_re.match(ln)
        if m_bul:
            cand = _clean_product_title(m_bul.group(1))
            if cand and cand.lower() not in seen and not ORDER_ID_RE.search(cand):
                qty = 1.0
                price = 0.0
                has_item_meta = False
                for look in lines[idx + 1 : min(len(lines), idx + 5)]:
                    if look.startswith("*") or ORDER_TOTAL_RE.match(look):
                        break
                    mq = qty_line_re.match(look)
                    if mq:
                        qty = max(1.0, float(int(mq.group(1))))
                        has_item_meta = True
                        continue
                    mp = PRICE_TOKEN_RE.search(look)
                    if mp and price <= 0:
                        price = round(abs(parse_german_number(mp.group(1) or mp.group(2))), 2)
                        has_item_meta = True
                if has_item_meta:
                    seen.add(cand.lower())
                    items.append((cand, qty, price))
                    continue

        m_qty = qty_prefix_re.match(ln)
        if m_qty:
            qty = max(1.0, float(int(m_qty.group(1))))
            cand = _clean_product_title(m_qty.group(2))
            if cand and cand.lower() not in seen:
                price = 0.0
                for look in lines[idx : min(len(lines), idx + 4)]:
                    if ORDER_TOTAL_RE.match(look):
                        break
                    mp = PRICE_TOKEN_RE.search(look)
                    if mp:
                        price = round(abs(parse_german_number(mp.group(1) or mp.group(2))), 2)
                        break
                seen.add(cand.lower())
                items.append((cand, qty, price))
            continue

        if marker_re.match(ln) and idx > 0:
            prev = lines[idx - 1]
            if marker_re.match(prev) and idx > 1:
                prev = lines[idx - 2]
            cand = _clean_product_title(prev)
            if cand and cand.lower() not in seen and not ORDER_ID_RE.search(cand):
                qty = 1.0
                mq = qty_line_re.match(ln)
                if mq:
                    qty = max(1.0, float(int(mq.group(1))))
                price = 0.0
                for look in lines[idx : min(len(lines), idx + 4)]:
                    if ORDER_TOTAL_RE.match(look):
                        break
                    mp = PRICE_TOKEN_RE.search(look)
                    if mp:
                        price = round(abs(parse_german_number(mp.group(1) or mp.group(2))), 2)
                        break
                seen.add(cand.lower())
                items.append((cand, qty, price))
    return items


def _detect_amazon_website(from_header: str, body: str) -> str:
    m_from = re.search(r"@(?:[a-z0-9-]+\.)*(amazon\.[a-z.]{2,8})\b", from_header or "", re.IGNORECASE)
    if m_from:
        return normalize_amazon_website(m_from.group(1))
    m_body = re.search(r"https?://(?:www\.)?(amazon\.[a-z.]{2,8})/", body or "", re.IGNORECASE)
    if m_body:
        return normalize_amazon_website(m_body.group(1))
    return "amazon.de"


def parse_amazon_email_message(msg: Message) -> list[dict[str, Any]]:
    """Parse a single email.message.Message into 0..N amazon_orders dicts."""
    from_hdr = _decode_mime_header(msg.get("From"))
    subject = _decode_mime_header(msg.get("Subject"))
    if "amazon" not in from_hdr.lower():
        return []
    if SKIP_SUBJECT_RE.search(subject):
        return []

    html_parts: list[str] = []
    text_parts: list[str] = []

    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get("Content-Disposition") or "").lower()
            if "attachment" in disp:
                continue
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if ctype == "text/html":
                html_parts.append(decoded)
            elif ctype == "text/plain":
                text_parts.append(decoded)
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            try:
                decoded = payload.decode(charset, errors="replace")
            except LookupError:
                decoded = payload.decode("utf-8", errors="replace")
            if (msg.get_content_type() or "").lower() == "text/html":
                html_parts.append(decoded)
            else:
                text_parts.append(decoded)

    html_body = "\n".join(html_parts)
    plain_body = "\n".join(text_parts)

    html_extractor = _AmazonHtmlExtractor()
    if html_body:
        try:
            html_extractor.feed(html_body)
        except Exception:
            pass
    html_plain = html_extractor.get_plain_text() if html_body else ""
    combined_text = "\n".join(p for p in (subject, plain_body, html_plain) if p)

    # Must contain at least one valid Amazon Order ID (filters out newsletters & marketing emails)
    all_oids_raw = ORDER_ID_RE.findall(combined_text)
    if not all_oids_raw:
        return []
    unique_oids: list[str] = []
    for o in all_oids_raw:
        if o not in unique_oids:
            unique_oids.append(o)

    # Parse email Date header -> YYYY-MM-DD
    order_date = date.today().isoformat()
    raw_date = msg.get("Date")
    if raw_date:
        try:
            dt = parsedate_to_datetime(raw_date)
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc)
            order_date = dt.date().isoformat()
        except Exception:
            pass

    website = _detect_amazon_website(from_hdr, html_body or plain_body)

    # Special case: Amazon refund / return confirmation ("Gutschriftbestätigung", "Rückgabe", "Refund confirmation")
    # Format: "Artikel: <Name> ... ASIN: <B0...> ... Erstattung von 1,59 €" (or falls through to HTML/bullet parser if absent)
    if re.search(r"gutschrift|erstattung|r[üu]ckgabe|refund|remboursement|return|retour", f"{subject} {from_hdr}", re.IGNORECASE):
        refund_items: list[dict[str, Any]] = []
        primary_oid = unique_oids[0]
        for m_art in re.finditer(
            r"(?:Artikel|Item|Article)\s*:\s*(.+?)(?=\s+(?:Menge|Qty|Quantity|Quantit[ée]|ASIN|Grund|Reason)\s*:|\r?\n|$)",
            plain_body or html_plain,
            re.IGNORECASE,
        ):
            raw_art = re.sub(r"^(?:Artikel|Item|Article)\s*:\s*", "", m_art.group(1).strip(), flags=re.IGNORECASE)
            title = _clean_product_title(raw_art)
            if not title:
                continue
            after = (plain_body or html_plain)[m_art.end() : m_art.end() + 260]
            m_asin = re.search(r"\bASIN\s*:\s*([A-Z0-9]{10})\b", after, re.IGNORECASE)
            asin = m_asin.group(1).upper() if m_asin else ""
            refund_items.append(
                {
                    "order_id": primary_oid,
                    "order_date": order_date,
                    "product_name": title,
                    "asin": asin,
                    "website": website,
                    "quantity": 1.0,
                    "item_total": 0.0,
                    "currency": "EUR",
                }
            )
        if refund_items:
            return refund_items

    html_asins = list(html_extractor.product_order)
    used_asins: set[str] = set()

    def _pair_asin(title: str, fallback_idx: int, total_items_count: int) -> str:
        if total_items_count == len(html_asins) and fallback_idx < len(html_asins):
            a = html_asins[fallback_idx]
            used_asins.add(a)
            return a
        t_words = {w for w in re.findall(r"[a-z0-9]{4,}", title.lower())}
        best_score = 0
        matched_asin = ""
        for cand_asin in html_asins:
            if cand_asin in used_asins:
                continue
            ht = html_extractor.products_by_asin.get(cand_asin, "")
            h_words = {w for w in re.findall(r"[a-z0-9]{4,}", ht.lower())}
            score = len(t_words & h_words)
            if score > best_score:
                best_score = score
                matched_asin = cand_asin
        if not matched_asin and fallback_idx < len(html_asins) and html_asins[fallback_idx] not in used_asins:
            matched_asin = html_asins[fallback_idx]
        if matched_asin:
            used_asins.add(matched_asin)
        return matched_asin

    # Strategy 1 (MULTI-ORDER AWARE!): Split plain text by Order ID sections when an email bundles
    # multiple orders (e.g. Bestellt email with Bestellnr. 028-4999177-2307550 AND 028-3556378-0336302)
    src_text = plain_body or html_plain
    oid_matches = list(ORDER_ID_RE.finditer(src_text))
    section_results: list[dict[str, Any]] = []

    if oid_matches:
        # Merge contiguous spans belonging to the same order_id when separated by URLs/headers
        # Each order section runs from an order_id occurrence until the next DIFFERENT order_id occurrence
        spans: list[tuple[str, int, int]] = []
        for m in oid_matches:
            oid = m.group(1)
            if spans and spans[-1][0] == oid:
                continue
            if spans:
                prev_oid, prev_start, _ = spans[-1]
                spans[-1] = (prev_oid, prev_start, m.start())
            spans.append((oid, m.start(), len(src_text)))

        all_sec_items: list[tuple[str, str, float, float, float]] = []
        for sec_oid, s_start, s_end in spans:
            chunk = src_text[s_start:s_end]
            p_items = _extract_plain_text_products(chunk)
            if not p_items:
                continue
            m_sec_tot = ORDER_TOTAL_RE.search(chunk)
            sec_total = round(abs(parse_german_number(m_sec_tot.group(1))), 2) if m_sec_tot else 0.0
            # If single-item section has Summe/Total (captures both shipping fees AND coupon/promo discounts,
            # e.g. 4.29 + 4.29 shipping = 8.58 OR 45.99 - 20% coupon = 36.79), use sec_total as item_total!
            if len(p_items) == 1 and sec_total > 0:
                title, qty, _ = p_items[0]
                all_sec_items.append((sec_oid, title, qty, sec_total, sec_total))
            else:
                for title, qty, price in p_items:
                    all_sec_items.append((sec_oid, title, qty, price, sec_total))

        if all_sec_items:
            total_n = len(all_sec_items)
            for idx, (sec_oid, title, qty, price, _) in enumerate(all_sec_items):
                section_results.append(
                    {
                        "order_id": sec_oid,
                        "order_date": order_date,
                        "product_name": title,
                        "asin": _pair_asin(title, idx, total_n),
                        "website": website,
                        "quantity": round(float(qty), 3),
                        "item_total": round(float(price), 2),
                        "currency": "EUR",
                    }
                )
            return section_results

    # Strategy 2: HTML links with ASIN (fallback when plain text had no structured bullets)
    primary_oid = unique_oids[0]
    order_total = 0.0
    m_tot = ORDER_TOTAL_RE.search(combined_text)
    if m_tot:
        order_total = round(abs(parse_german_number(m_tot.group(1))), 2)

    extracted_items: list[dict[str, Any]] = []
    if html_asins:
        for asin in html_asins:
            title = html_extractor.products_by_asin.get(asin, "")
            if title:
                extracted_items.append({"product_name": title, "asin": asin, "quantity": 1.0, "item_total": 0.0})

    # Strategy 3: Subject fallback for single-item mails ("Ordered: 'Product...'")
    if not extracted_items:
        m_sub = re.search(r'[„"«‘\']([^”"»’\']{5,120})[”"»’\']', subject)
        if m_sub:
            cand = _clean_product_title(m_sub.group(1))
            if cand:
                extracted_items.append({"product_name": cand, "asin": "", "quantity": 1.0, "item_total": order_total})

    if not extracted_items:
        return []

    existing_sum = round(sum(float(it["item_total"]) for it in extracted_items), 2)
    if order_total > 0 and existing_sum <= 0:
        if len(extracted_items) == 1:
            extracted_items[0]["item_total"] = order_total
        else:
            for it in extracted_items:
                snippet_pos = combined_text.lower().find(it["product_name"][:28].lower())
                if snippet_pos >= 0:
                    window = combined_text[snippet_pos : snippet_pos + 260]
                    if not ORDER_TOTAL_RE.search(window[:80]):
                        mp = PRICE_TOKEN_RE.search(window)
                        if mp:
                            it["item_total"] = round(abs(parse_german_number(mp.group(1) or mp.group(2))), 2)
            priced_sum = round(sum(float(it["item_total"]) for it in extracted_items), 2)
            if abs(priced_sum - order_total) > 0.05:
                for i, it in enumerate(extracted_items):
                    it["item_total"] = order_total if i == 0 else 0.0

    return [
        {
            "order_id": primary_oid,
            "order_date": order_date,
            "product_name": it["product_name"],
            "asin": it["asin"],
            "website": website,
            "quantity": round(float(it.get("quantity") or 1.0), 3),
            "item_total": round(float(it["item_total"]), 2),
            "currency": "EUR",
        }
        for it in extracted_items
    ]


class AmazonImapConnector:
    def __init__(self, database: Database | None = None):
        self.db = database or default_db

    def get_config_raw(self) -> dict[str, Any]:
        return {
            "enabled": (self.db.get_setting("amazon_imap_enabled", "false") or "false").lower() == "true",
            "host": (self.db.get_setting("amazon_imap_host", "") or "").strip(),
            "port": int(self.db.get_setting("amazon_imap_port", "993") or "993"),
            "username": (self.db.get_setting("amazon_imap_username", "") or "").strip(),
            "password": self.db.get_setting("amazon_imap_password", "") or "",
            "folder": (self.db.get_setting("amazon_imap_folder", "INBOX") or "INBOX").strip() or "INBOX",
            "last_sync": self.db.get_setting("amazon_imap_last_sync", "") or "",
            "last_status": self.db.get_setting("amazon_imap_last_status", "") or "",
        }

    def get_status(self) -> dict[str, Any]:
        cfg = self.get_config_raw()
        configured = bool(cfg["host"] and cfg["username"] and cfg["password"])
        with self.db.session() as conn:
            total_orders = conn.execute("SELECT COUNT(*) FROM amazon_orders").fetchone()[0]
            matched_orders = conn.execute(
                "SELECT COUNT(*) FROM amazon_orders WHERE matched_transaction_id IS NOT NULL"
            ).fetchone()[0]
        return {
            "enabled": cfg["enabled"] and configured,
            "configured": configured,
            "host": cfg["host"],
            "port": cfg["port"],
            "username": cfg["username"],
            "password_configured": bool(cfg["password"]),
            "folder": cfg["folder"],
            "last_sync": cfg["last_sync"] or None,
            "last_status": cfg["last_status"] or None,
            "total_orders": int(total_orders),
            "matched_orders": int(matched_orders),
            "unmatched_orders": int(total_orders - matched_orders),
        }

    def save_config(
        self,
        *,
        enabled: bool | None = None,
        host: str | None = None,
        port: int | None = None,
        username: str | None = None,
        password: str | None = None,
        folder: str | None = None,
    ) -> dict[str, Any]:
        if enabled is not None:
            self.db.set_setting("amazon_imap_enabled", "true" if enabled else "false")
        if host is not None:
            self.db.set_setting("amazon_imap_host", host.strip())
        if port is not None:
            self.db.set_setting("amazon_imap_port", str(max(1, min(65535, int(port)))))
        if username is not None:
            self.db.set_setting("amazon_imap_username", username.strip())
        if password is not None and password != "":
            self.db.set_setting("amazon_imap_password", password)
        if folder is not None:
            self.db.set_setting("amazon_imap_folder", folder.strip() or "INBOX")
        return self.get_status()

    def clear_password(self) -> dict[str, Any]:
        self.db.set_setting("amazon_imap_password", "")
        self.db.set_setting("amazon_imap_enabled", "false")
        return self.get_status()

    @staticmethod
    def _quote_folder(folder: str) -> str:
        f = folder.strip() or "INBOX"
        if f.startswith('"') and f.endswith('"'):
            return f
        if any(ch in f for ch in (" ", "[", "]", "/", "&")):
            return '"' + f.replace('"', '\\"') + '"'
        return f

    def _open_imap(self, cfg: dict[str, Any]) -> imaplib.IMAP4_SSL:
        if not cfg["host"] or not cfg["username"] or not cfg["password"]:
            raise AmazonImapError("Configuration IMAP incomplète (serveur, e-mail et mot de passe d'application requis).")
        try:
            conn = imaplib.IMAP4_SSL(cfg["host"], int(cfg["port"]), timeout=25)
        except Exception as exc:
            raise AmazonImapError(f"Impossible de joindre {cfg['host']}:{cfg['port']} ({exc})") from exc

        try:
            conn.login(cfg["username"], cfg["password"])
        except imaplib.IMAP4.error as exc:
            try:
                conn.logout()
            except Exception:
                pass
            raise AmazonImapError(
                "Échec d'authentification IMAP. Vérifie l'adresse e-mail et utilise un « Mot de passe d'application » "
                f"(Gmail / iCloud / GMX) : {exc}"
            ) from exc

        folder_arg = self._quote_folder(cfg["folder"])
        typ, data = conn.select(folder_arg, readonly=True)
        if typ != "OK":
            try:
                conn.logout()
            except Exception:
                pass
            raise AmazonImapError(f"Dossier IMAP introuvable : {cfg['folder']}")
        return conn

    def test_connection(self) -> dict[str, Any]:
        cfg = self.get_config_raw()
        conn = self._open_imap(cfg)
        try:
            typ, data = conn.status(self._quote_folder(cfg["folder"]), "(MESSAGES)")
            msg_count = None
            if typ == "OK" and data and data[0]:
                m = re.search(r"MESSAGES\s+(\d+)", data[0].decode("utf-8", errors="ignore"))
                if m:
                    msg_count = int(m.group(1))
        finally:
            try:
                conn.close()
                conn.logout()
            except Exception:
                pass
        return {
            "ok": True,
            "host": cfg["host"],
            "folder": cfg["folder"],
            "messages_count": msg_count,
            "message": f"Connexion IMAP réussie ({cfg['host']} / {cfg['folder']}"
            + (f" — {msg_count} e-mails" if msg_count is not None else "")
            + ").",
        }

    def sync_orders(self, days_back: int = 90, max_emails: int | None = None) -> dict[str, Any]:
        cfg = self.get_config_raw()
        conn = self._open_imap(cfg)

        eff_days = max(1, int(days_back))
        eff_max = max_emails if max_emails is not None else (1500 if eff_days >= 365 else 600)
        since_dt = date.today() - timedelta(days=eff_days)
        since_imap = f"{since_dt.day:02d}-{IMAP_MONTHS[since_dt.month - 1]}-{since_dt.year}"

        emails_scanned = 0
        orders_found_ids: set[str] = set()
        parsed_items: list[dict[str, Any]] = []

        try:
            # Target order & refund confirmation senders directly on the IMAP server so multi-year
            # syncs skip thousands of Delivered / Out-for-delivery / tracking / promo emails!
            targeted_senders = (
                '"bestellbestaetigung@amazon"',
                '"auto-confirm@amazon"',
                '"commande@amazon"',
                '"payments-messages@amazon"',
                '"rueckgabe@amazon"',
                '"return@amazon"',
                '"retour@amazon"',
                '"digital-no-reply@amazon"',
                '"order-confirm@amazon"',
            )
            uid_seen: set[bytes] = set()
            all_uids: list[bytes] = []
            for sender_q in targeted_senders:
                try:
                    typ_s, data_s = conn.search(None, "SINCE", since_imap, "FROM", sender_q)
                    if typ_s == "OK" and data_s and data_s[0]:
                        for u in data_s[0].split():
                            if u not in uid_seen:
                                uid_seen.add(u)
                                all_uids.append(u)
                except Exception:
                    continue

            # Fallback to broad FROM "amazon" search if targeted searches returned nothing
            if not all_uids:
                typ, data = conn.search(None, "SINCE", since_imap, "FROM", '"amazon"')
                if typ != "OK":
                    typ, data = conn.search(None, "FROM", '"amazon"')
                all_uids = data[0].split() if (typ == "OK" and data and data[0]) else []

            # Sort newest first (numeric sequence numbers descending)
            all_uids.sort(key=lambda u: int(u) if u.isdigit() else 0, reverse=True)

            # Phase 1: Lightweight header pre-filter to skip Delivered / Out-for-delivery / promos
            #          and prioritize order confirmations (bestellbestaetigung / auto-confirm / commande) first!
            priority_uids: list[bytes] = []
            secondary_uids: list[bytes] = []
            order_sender_re = re.compile(
                r"bestellbestaetigung|auto-confirm|commande|digital-no-reply|order-confirm|payments-messages|rueckgabe|return|retour",
                re.IGNORECASE,
            )
            skip_sender_re = re.compile(r"shipment-tracking|store-news|marketing|no-reply@amazon", re.IGNORECASE)

            for i in range(0, len(all_uids), 120):
                batch = all_uids[i : i + 120]
                seq_set = b",".join(batch).decode("ascii")
                try:
                    typ_h, hdr_data = conn.fetch(seq_set, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
                except Exception:
                    typ_h, hdr_data = "NO", []
                if typ_h != "OK" or not hdr_data:
                    secondary_uids.extend(batch)
                    continue
                fetched_map: dict[bytes, bytes] = {}
                for part in hdr_data:
                    if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                        m_num = re.match(rb"^(\d+)\b", part[0])
                        if m_num:
                            fetched_map[m_num.group(1)] = bytes(part[1])
                for uid in batch:
                    raw_hdr = fetched_map.get(uid)
                    if not raw_hdr:
                        secondary_uids.append(uid)
                        continue
                    h_msg = email.message_from_bytes(raw_hdr)
                    f_hdr = _decode_mime_header(h_msg.get("From"))
                    s_hdr = _decode_mime_header(h_msg.get("Subject"))
                    if SKIP_SUBJECT_RE.search(s_hdr) or skip_sender_re.search(f_hdr):
                        continue
                    if order_sender_re.search(f_hdr) or re.match(r"^\s*(?:ordered|bestellt|bestellbest|votre\s+commande|ihre\s+amazon|gutschrift)", s_hdr, re.IGNORECASE):
                        priority_uids.append(uid)
                    else:
                        secondary_uids.append(uid)

            selected_uids = (priority_uids + secondary_uids)[:eff_max]

            # Phase 2: Download full RFC822 only for real order & dispatch confirmations
            for msg_num in selected_uids:
                typ_f, msg_data = conn.fetch(msg_num, "(RFC822)")
                if typ_f != "OK" or not msg_data:
                    continue
                raw_bytes = None
                for part in msg_data:
                    if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                        raw_bytes = bytes(part[1])
                        break
                if not raw_bytes:
                    continue
                emails_scanned += 1
                try:
                    em = email.message_from_bytes(raw_bytes)
                    items = parse_amazon_email_message(em)
                    for it in items:
                        orders_found_ids.add(it["order_id"])
                        parsed_items.append(it)
                except Exception as exc:
                    logger.debug("Erreur parsing mail Amazon %s: %s", msg_num, exc)
        finally:
            try:
                conn.close()
                conn.logout()
            except Exception:
                pass

        # Upsert into amazon_orders (deduped cleanly; enriches missing item_total / asin / title if already present)
        now = utc_now_iso()
        imported = 0
        skipped = 0
        repriced_order_ids: set[str] = set()

        with self.db.session() as db_conn:
            for item in parsed_items:
                existing = None
                if item["asin"]:
                    existing = db_conn.execute(
                        "SELECT id, product_name, asin, item_total, matched_transaction_id FROM amazon_orders WHERE order_id = ? AND UPPER(COALESCE(asin, '')) = ?",
                        (item["order_id"], item["asin"].upper()),
                    ).fetchone()
                if not existing:
                    existing = db_conn.execute(
                        "SELECT id, product_name, asin, item_total, matched_transaction_id FROM amazon_orders WHERE order_id = ? AND LOWER(product_name) = ?",
                        (item["order_id"], item["product_name"].lower()),
                    ).fetchone()

                if existing:
                    skipped += 1
                    new_asin = existing["asin"] or item["asin"]
                    old_amt = float(existing["item_total"] or 0.0)
                    new_amt = item["item_total"] if (old_amt <= 0 and item["item_total"] > 0) else old_amt
                    if new_asin != existing["asin"] or new_amt != old_amt:
                        db_conn.execute(
                            "UPDATE amazon_orders SET asin = ?, item_total = ?, website = COALESCE(NULLIF(website, ''), ?) WHERE id = ?",
                            (new_asin, new_amt, item["website"], existing["id"]),
                        )
                        if old_amt <= 0 and new_amt > 0:
                            repriced_order_ids.add(item["order_id"])
                    continue

                h = make_hash(
                    "amz_imap",
                    item["order_id"],
                    item["asin"] or item["product_name"].lower()[:60],
                )
                cur = db_conn.execute(
                    """
                    INSERT OR IGNORE INTO amazon_orders
                        (order_id, order_date, product_name, asin, website, quantity, item_total, currency, dedup_hash, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["order_id"],
                        item["order_date"],
                        item["product_name"],
                        item["asin"],
                        item["website"],
                        item["quantity"],
                        item["item_total"],
                        item["currency"],
                        h,
                        now,
                    ),
                )
                if cur.rowcount > 0:
                    imported += 1
                else:
                    skipped += 1

            # Self-heal previously lumped split-shipment matches once per-item prices are populated
            if repriced_order_ids:
                import json as _json

                for oid in repriced_order_ids:
                    linked_txs = db_conn.execute(
                        """
                        SELECT matched_transaction_id AS tx_id, COUNT(*) AS cnt, SUM(item_total) AS sum_tot
                        FROM amazon_orders
                        WHERE order_id = ? AND matched_transaction_id IS NOT NULL
                        GROUP BY matched_transaction_id
                        """,
                        (oid,),
                    ).fetchall()
                    for lt in linked_txs:
                        if int(lt["cnt"] or 0) <= 1:
                            continue
                        tx_row = db_conn.execute(
                            "SELECT id, amount, raw_json FROM transactions WHERE id = ?",
                            (lt["tx_id"],),
                        ).fetchone()
                        if not tx_row:
                            continue
                        if abs(abs(float(tx_row["amount"])) - float(lt["sum_tot"] or 0.0)) > 0.05:
                            db_conn.execute(
                                "UPDATE amazon_orders SET matched_transaction_id = NULL WHERE order_id = ? AND matched_transaction_id = ?",
                                (oid, lt["tx_id"]),
                            )
                            try:
                                raw_obj = _json.loads(tx_row["raw_json"]) if tx_row["raw_json"] else {}
                            except Exception:
                                raw_obj = {}
                            orig_desc = raw_obj.get("original_description")
                            raw_obj.pop("amazon_match", None)
                            if orig_desc:
                                db_conn.execute(
                                    "UPDATE transactions SET description = ?, raw_json = ? WHERE id = ?",
                                    (orig_desc, _json.dumps(raw_obj, ensure_ascii=False), lt["tx_id"]),
                                )

        rec = reconcile_amazon_orders(self.db)
        msg_summary = (
            f"{emails_scanned} e-mail(s) analysé(s), {len(orders_found_ids)} commande(s), "
            f"{imported} article(s) ajouté(s), {rec['matched_transactions']} transaction(s) enrichie(s)."
        )
        self.db.set_setting("amazon_imap_last_sync", now)
        self.db.set_setting("amazon_imap_last_status", msg_summary)
        self.db.log_sync_run(
            source="amazon_imap",
            status="success",
            items_imported=imported,
            items_skipped=skipped,
            message=msg_summary,
            details={"emails_scanned": emails_scanned, "orders_found": len(orders_found_ids), **rec},
        )
        return {
            "emails_scanned": emails_scanned,
            "orders_found": len(orders_found_ids),
            "imported": imported,
            "skipped": skipped,
            "message": msg_summary,
            **rec,
        }
