"""Amazon Order History CSV parser and bank transaction reconciler.

Supports:
1. Official Amazon GDPR export (Retail.OrderHistory.1.csv / .2.csv)
2. Amazon Order History Reporter browser extension CSV (Items or Orders)

Reconciles against DKB / PayPal transactions by:
- Tier 1: Exact Amazon Order ID (e.g. 304-1234567-8901234) in bank description
- Tier 2: Order total amount (±0.02 EUR) within [-2, +10] days of order date
- Tier 3: Individual shipment/item total (±0.02 EUR) within [-2, +10] days of order date
"""

from __future__ import annotations

import csv
import io
import json
import re
from collections import defaultdict
from datetime import date, datetime
from typing import Any
from urllib.parse import quote_plus

from app.database import Database, db as default_db, make_hash, utc_now_iso
from app.importers.ing_pdf import parse_german_number
from app.importers.sg_cto import _decode_bytes, _normalize_header
from app.services.categorizer import CategorizerService

AMAZON_ORDER_ID_RE = re.compile(r"\b((?:D\d{2}|\d{3})-\d{7}-\d{7})\b")
AMAZON_ASIN_RE = re.compile(r"\b([A-Z0-9]{10})\b")


def normalize_amazon_website(raw: str | None) -> str:
    s = (raw or "").strip().lower()
    s = re.sub(r"^https?://", "", s).split("/")[0]
    s = re.sub(r"^www\.", "", s)
    if s.startswith("amazon.") and len(s) <= 20:
        return s
    return "amazon.de"


def build_amazon_product_url(product_name: str, asin: str | None = None, website: str | None = None) -> str:
    dom = normalize_amazon_website(website)
    clean_asin = (asin or "").strip().upper()
    if clean_asin and re.fullmatch(r"[A-Z0-9]{10}", clean_asin):
        return f"https://www.{dom}/dp/{clean_asin}"
    return f"https://www.{dom}/s?k={quote_plus((product_name or '').strip()[:120])}"


def build_amazon_order_url(order_id: str | None, website: str | None = None) -> str | None:
    oid = (order_id or "").strip()
    if not oid or oid.startswith("AMZ-"):
        return None
    dom = normalize_amazon_website(website)
    return f"https://www.{dom}/gp/your-account/order-details?orderID={quote_plus(oid)}"

# Product keyword heuristics (DE / FR / EN) -> prioritized candidate HAFinance category names
AMAZON_PRODUCT_CATEGORY_HINTS: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (
        (
            "kaffee", "coffee", "cafe", "tee", "tea", "schokolade", "snack", "müsli", "protein",
            "katzenfutter", "hundefutter", "tierfutter", "nahrung", "lebensmittel", "gewürz",
        ),
        ("Courses & Alimentation",),
    ),
    (
        (
            "shampoo", "duschgel", "duschbalsam", "zahnbürste", "zahnpasta", "seife", "mascara",
            "creme", "crememaske", "deo", "rasier", "parfum", "kosmetik", "pflege", "sonnencreme",
            "pampers", "windel", "couche", "waschmittel", "spülmaschinen", "toilettenpapier", "küchenrolle",
        ),
        ("Drogerie & Hygiène", "Courses & Alimentation"),
    ),
    (
        (
            "vitamin", "magnesium", "pflaster", "verband", "fieberthermometer", "apotheke", "medizin",
            "maske", "blutdruck", "nasenspray", "desinfekt", "salbe", "omega", "nahrungsergänzung",
        ),
        ("Santé & Pharmacie", "Assurances & Santé"),
    ),
    (
        (
            "playmobil", "lego", "kindergeburtstag", "kinderspielzeug", "lernspielzeug", "bastelset",
            "hot wheels", "toniebox", "tonie", "kinderbuch", "vorschul", "schreiblernheft", "brotdose",
            "lunchbox", "trinkflasche kinder", "kinderkamera", "tretroller", "amazon kids",
            "einladungskarten", "tortenaufleger", "kinderzimmer", "schienbeinschützer", "spielset",
        ),
        ("Enfants & Scolarité", "Sport & Loisirs", "Loisirs & Voyages"),
    ),
    (
        (
            "raspberry", "shelly", "zigbee", "hutschiene", "din-rail", "router", "microsd", "micro sd",
            "sd card", "ssd", "festplatte", "usb c", "usb-c", "charging cable", "ladekabel", "adapter",
            "netzteil", "kopfhörer", "headset", "smartphone", "xiaomi", "iphone", "pixel", "handyhülle",
            "screen protector", "sat receiver", "fernbedienung", "monitor", "tastatur", "maus", "smart home",
            "rollotron", "gurtwickler", "drucker", "tinte", "toner", "powerbank",
        ),
        ("Tech, Télécom & Logiciels", "Abonnements & Logiciels", "Shopping & Divers", "Shopping & Maison"),
    ),
    (
        (
            "motoröl", "ölwanne", "wagenheber", "scissor jack", "torque wrench", "drehmomentschlüssel",
            "scheibenwischer", "reifendruck", "kfz", "kindersitz", "dashcam", "key fob", "key shell",
            "ford fiesta", "ford focus", "auto ",
        ),
        ("Auto & Transports", "Carburant & Véhicule", "Transports & Mobilité"),
    ),
    (
        (
            "umzugskarton", "moving box", "luftpolsterfolie",
        ),
        ("Logement & Crédit", "Bricolage, Jardin & Maison"),
    ),
    (
        (
            "hausschuhe", "pantoffel", "sandalen", "turnschuhe", "sneaker", "kinderschuhe", "unterwäsche",
            "unterhosen", "boxershorts", "pullover", "leggings", "t-shirt", "hose", "jacke", "kleid",
            "socken", "schuheinlagen", "einlegesohle", "vest ", "schuh",
        ),
        ("Vêtements & Mode", "Shopping & Divers", "Shopping & Maison"),
    ),
    (
        (
            "rasen", "hochbeet", "kompost", "garten", "rain barrel", "rain collector", "lawnmower",
            "farbroller", "malervlies", "painter", "buntlack", "varnish", "sander", "bohrer", "schrauben",
            "werkzeug", "wago", "teflon tape", "laser rangefinder", "rauchmelder", "smoke detector",
            "ceiling light", "lampe", "leuchte", "pfanne", "topf", "messer", "springform", "brotkasten",
            "weingläser", "müslischale", "bettwäsche", "handtuch", "kissen", "teppich", "tv cabinet",
            "lowboard", "bean bag", "bilderrahmen", "aufbewahrungsbox", "laundry basket", "rubbish bin",
            "staubsauger", "bügeleisen", "ventilator", "grill", "reinigungsmittel", "soap dispenser",
            "aquaclean", "filter", "regal", "möbel",
        ),
        ("Bricolage, Jardin & Maison", "Bricolage & Jardin", "Shopping & Maison", "Shopping & Divers"),
    ),
    (
        (
            "climbing", "kletter", "tennisschläger", "bicycle", "fahrrad", "bike", "metronome", "piano",
            "klavier", "gitarre", "garmin", "buch", "book", "livre", "roman", "kindle", "puzzle",
            "brettspiel", "acrylfarben", "camping", "zelt", "wandern", "fitness", "hantel", "yoga",
            "schwimm", "playstation", "nintendo", "xbox", "kixi", "[omu]", "[dt./ov]",
        ),
        ("Sport & Loisirs", "Loisirs & Voyages"),
    ),
]


def _parse_amazon_date(raw: str) -> str | None:
    s = (raw or "").strip()
    if not s:
        return None
    # Strip ISO timestamp suffix
    iso_part = s[:10]
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(iso_part, fmt).date().isoformat()
        except ValueError:
            continue
    # Handle verbose English/German dates like "2026-10-12T18:24:11Z" or "12 Oct 2026"
    for fmt in ("%d %b %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _parse_amazon_amount(raw: str) -> float:
    s = (raw or "").strip()
    if not s or s.lower() in ("not available", "n/a", "-"):
        return 0.0
    # Amazon GDPR uses standard decimal dot (e.g. "29.99" or "'29.99'")
    s = s.strip("'\"")
    return round(abs(parse_german_number(s)), 2)


def parse_amazon_csv(raw_bytes: bytes) -> list[dict[str, Any]]:
    """Parse either Amazon GDPR Retail.OrderHistory CSV or Order History Reporter CSV."""
    text = _decode_bytes(raw_bytes)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return []

    sample = "\n".join(lines[:10])
    delimiter = ";" if sample.count(";") > sample.count(",") else ","
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delimiter)

    items: list[dict[str, Any]] = []
    for row in reader:
        norm = {_normalize_header(k): (v or "").strip() for k, v in row.items() if k}
        if not any(norm.values()):
            continue

        def pick(*candidates: str, exact_first: bool = True) -> str:
            if exact_first:
                for c in candidates:
                    if c in norm and norm[c]:
                        return norm[c]
            for c in candidates:
                for k, v in norm.items():
                    if c in k and v:
                        return v
            return ""

        status = pick("order_status", "status").lower()
        if any(bad in status for bad in ("cancel", "storniert", "annul")):
            continue

        order_id = pick("order_id", "bestellnummer", "numero_de_commande")
        order_date = _parse_amazon_date(pick("order_date", "date", "bestelldatum"))
        if not order_date:
            continue

        product_name = pick(
            "product_name", "description", "title", "items", "item_name", "artikel", "produit"
        )
        if not product_name or product_name.lower() == "not available":
            continue

        qty_raw = pick("quantity", "menge", "quantite")
        qty = parse_german_number(qty_raw) if qty_raw else 1.0
        if qty <= 0:
            qty = 1.0

        # GDPR: Total Owed (per line), Order History Reporter: item_total or total
        amount_raw = pick("total_owed", "item_total", "shipment_item_subtotal", "total", "unit_price", "price")
        item_total = _parse_amazon_amount(amount_raw)
        currency = (pick("currency", "wahrung", "devise") or "EUR").upper()[:3]
        website = normalize_amazon_website(pick("website", "domain", "marketplace", "site"))

        asin = pick("asin", "product_asin", "item_asin").upper()
        if not asin:
            raw_url = pick("product_url", "item_url", "url", "link")
            m_dp = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", raw_url, re.IGNORECASE)
            if m_dp:
                asin = m_dp.group(1).upper()
        if asin and not re.fullmatch(r"[A-Z0-9]{10}", asin):
            asin = ""

        if not order_id:
            order_id = f"AMZ-{order_date}-{len(items) + 1}"

        items.append(
            {
                "order_id": order_id.strip(),
                "order_date": order_date,
                "product_name": re.sub(r"\s+", " ", product_name).strip()[:220],
                "asin": asin,
                "website": website,
                "quantity": round(qty, 3),
                "item_total": item_total,
                "currency": currency,
            }
        )
    return items


def suggest_amazon_category(
    product_names: list[str],
    available_categories: dict[str, int] | None = None,
) -> str | None:
    haystack = " ".join(product_names).lower()
    for keywords, candidate_names in AMAZON_PRODUCT_CATEGORY_HINTS:
        if any(kw in haystack for kw in keywords):
            if available_categories is not None:
                for cname in candidate_names:
                    if cname in available_categories:
                        return cname
            else:
                return candidate_names[0]
    return None


def import_and_reconcile_amazon_csv(
    raw_bytes: bytes,
    database: Database | None = None,
) -> dict[str, Any]:
    d = database or default_db
    parsed = parse_amazon_csv(raw_bytes)
    now = utc_now_iso()
    imported = 0
    skipped = 0

    with d.session() as conn:
        for item in parsed:
            h = make_hash(
                "amz",
                item["order_id"],
                item["order_date"],
                item["product_name"],
                f"{item['item_total']:.2f}",
                item["quantity"],
            )
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO amazon_orders
                    (order_id, order_date, product_name, asin, website, quantity, item_total, currency, dedup_hash, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item["order_id"],
                    item["order_date"],
                    item["product_name"],
                    item.get("asin", ""),
                    item.get("website", "amazon.de"),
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
                # Enrich existing amazon_orders row in-place with ASIN / website when re-importing CSV
                if item.get("asin") or item.get("website"):
                    conn.execute(
                        """
                        UPDATE amazon_orders
                        SET asin = CASE WHEN COALESCE(asin, '') = '' THEN ? ELSE asin END,
                            website = CASE WHEN COALESCE(website, '') = '' THEN ? ELSE website END
                        WHERE dedup_hash = ?
                        """,
                        (item.get("asin", ""), item.get("website", "amazon.de"), h),
                    )

    rec = reconcile_amazon_orders(d)
    msg = (
        f"{imported} article(s) Amazon importé(s) ({skipped} doublon(s)), "
        f"{rec['matched_transactions']} transaction(s) bancaire(s) enrichie(s) et catégorisée(s)."
    )
    d.log_sync_run(
        source="amazon_csv",
        status="success" if parsed else "warning",
        items_imported=imported,
        items_skipped=skipped,
        message=msg,
        details=rec,
    )
    return {
        "imported": imported,
        "skipped": skipped,
        "parsed_count": len(parsed),
        **rec,
        "message": msg,
    }


def reconcile_amazon_orders(database: Database | None = None) -> dict[str, Any]:
    """Match stored Amazon orders against Amazon-related bank transactions and enrich/categorize them."""
    d = database or default_db
    categorizer = CategorizerService(d)
    matched_tx_count = 0
    categorized_count = 0

    with d.session() as conn:
        cat_name_to_id = {
            r["name"]: r["id"]
            for r in conn.execute("SELECT id, name FROM categories").fetchall()
        }
        uncat_id = cat_name_to_id.get("Non catégorisé")
        shopping_id = cat_name_to_id.get("Shopping & Divers") or cat_name_to_id.get("Shopping & Maison")
        refund_cat_id = cat_name_to_id.get("Remboursements & Retours") or cat_name_to_id.get("Remboursements & Santé")

        # Load ALL stored orders by order_id (needed for positive refund enrichment too!)
        all_orders_by_oid: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in conn.execute("SELECT * FROM amazon_orders ORDER BY order_date DESC").fetchall():
            drow = dict(row)
            all_orders_by_oid[drow["order_id"]].append(drow)

        # Load unmatched Amazon order rows
        order_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM amazon_orders WHERE matched_transaction_id IS NULL ORDER BY order_date DESC"
            ).fetchall()
        ]

        # Group items by order_id
        by_order: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in order_rows:
            by_order[row["order_id"]].append(row)

        # Load candidate Amazon bank transactions (debit transactions mentioning Amazon/AMZN)
        tx_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, booking_date, amount, counterparty, description, category_id, raw_json
                FROM transactions
                WHERE amount < 0
                  AND (
                    LOWER(counterparty) LIKE '%amazon%'
                    OR LOWER(counterparty) LIKE '%amzn%'
                    OR LOWER(description) LIKE '%amazon%'
                    OR LOWER(description) LIKE '%amzn%'
                  )
                ORDER BY booking_date DESC
                """
            ).fetchall()
        ]

        # Exclude transactions already linked to an amazon_order
        already_matched_tx_ids = {
            r["matched_transaction_id"]
            for r in conn.execute(
                "SELECT DISTINCT matched_transaction_id FROM amazon_orders WHERE matched_transaction_id IS NOT NULL"
            ).fetchall()
        }
        available_txs = [t for t in tx_rows if t["id"] not in already_matched_tx_ids]
        used_tx_ids: set[int] = set()

        def apply_match(tx: dict[str, Any], matched_items: list[dict[str, Any]], method: str) -> None:
            nonlocal matched_tx_count, categorized_count
            used_tx_ids.add(tx["id"])
            matched_tx_count += 1

            order_id = matched_items[0]["order_id"]
            names = [it["product_name"] for it in matched_items]
            summary_names = " ; ".join(names[:4])
            if len(names) > 4:
                summary_names += f" (+{len(names) - 4})"
            enriched_desc = f"Amazon [{order_id}] : {summary_names}"

            # Preserve original description inside raw_json
            try:
                raw_obj = json.loads(tx["raw_json"]) if tx["raw_json"] else {}
            except Exception:
                raw_obj = {}
            raw_obj.setdefault("original_description", tx["description"])
            website = normalize_amazon_website(matched_items[0].get("website"))
            raw_obj["amazon_match"] = {
                "order_id": order_id,
                "order_date": matched_items[0].get("order_date"),
                "website": website,
                "method": method,
                "items": names,
                "item_details": [
                    {
                        "name": it["product_name"],
                        "asin": (it.get("asin") or "").strip().upper() or None,
                        "url": build_amazon_product_url(it["product_name"], it.get("asin"), website),
                    }
                    for it in matched_items
                ],
            }

            # Determine best category from enriched product names
            new_cat_id = tx["category_id"]
            if new_cat_id in (None, uncat_id, shopping_id):
                # 1. User's custom rules on product names first
                rule_cat = categorizer.match_category_id("Amazon", summary_names, tx["amount"])
                if rule_cat and rule_cat != uncat_id:
                    new_cat_id = rule_cat
                else:
                    # 2. Built-in FR/DE/EN Amazon product hints (resolved dynamically to user's taxonomy)
                    hint_name = suggest_amazon_category(names, available_categories=cat_name_to_id)
                    if hint_name and hint_name in cat_name_to_id:
                        new_cat_id = cat_name_to_id[hint_name]
                    elif shopping_id:
                        new_cat_id = shopping_id
                if new_cat_id != tx["category_id"]:
                    categorized_count += 1

            conn.execute(
                "UPDATE transactions SET description = ?, category_id = ?, raw_json = ? WHERE id = ?",
                (enriched_desc, new_cat_id, json.dumps(raw_obj, ensure_ascii=False), tx["id"]),
            )
            for it in matched_items:
                conn.execute(
                    "UPDATE amazon_orders SET matched_transaction_id = ? WHERE id = ?",
                    (tx["id"], it["id"]),
                )

        # TIER 1: Exact Order ID inside bank description / raw_json (handles split shipments!)
        used_item_ids: set[int] = set()
        matched_order_ids: set[str] = set()

        def _extract_tx_order_id(tx: dict[str, Any]) -> str | None:
            m = AMAZON_ORDER_ID_RE.search(f"{tx['description']} {tx['counterparty']}")
            if m:
                return m.group(1)
            if tx.get("raw_json"):
                m2 = AMAZON_ORDER_ID_RE.search(str(tx["raw_json"]))
                if m2:
                    return m2.group(1)
            return None

        # Group available transactions that explicitly carry an order_id
        txs_by_oid: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for tx in available_txs:
            oid = _extract_tx_order_id(tx)
            if oid and oid in by_order:
                txs_by_oid[oid].append(tx)

        from itertools import combinations as _combinations

        for oid, oid_txs in txs_by_oid.items():
            rem_items = [it for it in by_order[oid] if it["id"] not in used_item_ids]
            if not rem_items:
                continue

            # Pass 1A: Exact amount matches first (full order total, single item price, or subset sum)
            #          so discounted/coupon items don't get skipped before exact-price siblings are resolved!
            unmatched_oid_txs: list[dict[str, Any]] = []
            for tx in oid_txs:
                if tx["id"] in used_tx_ids:
                    continue
                rem_items = [it for it in by_order[oid] if it["id"] not in used_item_ids]
                if not rem_items:
                    break
                tx_amt = round(abs(float(tx["amount"])), 2)
                rem_total = round(sum(float(it["item_total"] or 0.0) for it in rem_items), 2)

                chosen: list[dict[str, Any]] | None = None
                method = "order_id"

                if rem_total > 0 and abs(rem_total - tx_amt) <= 0.05:
                    chosen = rem_items
                else:
                    single_hit = next(
                        (it for it in rem_items if float(it["item_total"] or 0.0) > 0 and abs(float(it["item_total"]) - tx_amt) <= 0.05),
                        None,
                    )
                    if single_hit is not None:
                        chosen = [single_hit]
                        method = "order_id_item_amount"
                    elif len(rem_items) <= 12:
                        priced = [it for it in rem_items if float(it["item_total"] or 0.0) > 0]
                        for r_len in range(2, min(len(priced), 6) + 1):
                            hit_combo = None
                            for combo in _combinations(priced, r_len):
                                if abs(sum(float(it["item_total"]) for it in combo) - tx_amt) <= 0.05:
                                    hit_combo = list(combo)
                                    break
                            if hit_combo:
                                chosen = hit_combo
                                method = "order_id_subset_amount"
                                break

                if chosen:
                    apply_match(tx, chosen, method)
                    for it in chosen:
                        used_item_ids.add(it["id"])
                else:
                    unmatched_oid_txs.append(tx)

            # Pass 1B: Residual matching for coupon-discounted / shipping-adjusted items on the same order_id!
            rem_items = [it for it in by_order[oid] if it["id"] not in used_item_ids]
            unmatched_oid_txs = [tx for tx in unmatched_oid_txs if tx["id"] not in used_tx_ids]
            if len(unmatched_oid_txs) == 1 and rem_items:
                # Single remaining debit carrying this exact order_id -> gets all remaining unmatched item(s)!
                apply_match(unmatched_oid_txs[0], rem_items, "order_id_residual")
                for it in rem_items:
                    used_item_ids.add(it["id"])
            elif len(unmatched_oid_txs) > 1 and len(unmatched_oid_txs) == len(rem_items):
                # Pair remaining debits & items in sorted amount order (handles multiple discounted shipments!)
                sorted_txs = sorted(unmatched_oid_txs, key=lambda t: abs(float(t["amount"])))
                sorted_its = sorted(rem_items, key=lambda it: float(it["item_total"] or 0.0))
                for tx, it in zip(sorted_txs, sorted_its):
                    apply_match(tx, [it], "order_id_residual_pair")
                    used_item_ids.add(it["id"])

            if all(it["id"] in used_item_ids for it in by_order[oid]):
                matched_order_ids.add(oid)

        def find_tx_by_amount_and_date(target_amount: float, order_date_str: str) -> dict[str, Any] | None:
            if target_amount <= 0:
                return None
            od = date.fromisoformat(order_date_str[:10])
            best_tx = None
            best_delta = 999
            for tx in available_txs:
                if tx["id"] in used_tx_ids:
                    continue
                if abs(abs(float(tx["amount"])) - target_amount) > 0.02:
                    continue
                td = date.fromisoformat(tx["booking_date"][:10])
                delta = (td - od).days
                if -2 <= delta <= 10 and abs(delta) < best_delta:
                    best_delta = abs(delta)
                    best_tx = tx
            return best_tx

        # TIER 2: Full order total + date window
        for oid, items in by_order.items():
            if oid in matched_order_ids:
                continue
            rem_items = [it for it in items if it["id"] not in used_item_ids]
            if not rem_items:
                continue
            order_total = round(sum(float(it["item_total"]) for it in rem_items), 2)
            tx = find_tx_by_amount_and_date(order_total, rem_items[0]["order_date"])
            if tx:
                apply_match(tx, rem_items, "order_amount_date")
                for it in rem_items:
                    used_item_ids.add(it["id"])
                matched_order_ids.add(oid)

        # TIER 3: Split shipment / single item total + date window
        for oid, items in by_order.items():
            if oid in matched_order_ids:
                continue
            for it in items:
                if it["id"] in used_item_ids:
                    continue
                tx = find_tx_by_amount_and_date(float(it["item_total"]), it["order_date"])
                if tx:
                    apply_match(tx, [it], "item_amount_date")
                    used_item_ids.add(it["id"])

        # TIER 4: Enrich positive Amazon REFUNDS (amount > 0) carrying a known Order ID!
        refund_txs = [
            dict(r)
            for r in conn.execute(
                """
                SELECT id, booking_date, amount, counterparty, description, category_id, raw_json
                FROM transactions
                WHERE amount > 0
                  AND (
                    LOWER(counterparty) LIKE '%amazon%'
                    OR LOWER(counterparty) LIKE '%amzn%'
                    OR LOWER(description) LIKE '%amazon%'
                    OR LOWER(description) LIKE '%amzn%'
                  )
                ORDER BY booking_date DESC
                """
            ).fetchall()
        ]
        for rtx in refund_txs:
            try:
                raw_obj = json.loads(rtx["raw_json"]) if rtx["raw_json"] else {}
            except Exception:
                raw_obj = {}
            if raw_obj.get("amazon_match"):
                continue
            oid = _extract_tx_order_id(rtx)
            if not oid or oid not in all_orders_by_oid:
                continue
            items_for_oid = all_orders_by_oid[oid]
            names = [it["product_name"] for it in items_for_oid]
            summary_names = " ; ".join(names[:4])
            if len(names) > 4:
                summary_names += f" (+{len(names) - 4})"
            enriched_desc = f"Remboursement Amazon [{oid}] : {summary_names}"
            raw_obj.setdefault("original_description", rtx["description"])
            website = normalize_amazon_website(items_for_oid[0].get("website"))
            raw_obj["amazon_match"] = {
                "order_id": oid,
                "order_date": items_for_oid[0].get("order_date"),
                "website": website,
                "method": "refund_order_id",
                "items": names,
                "item_details": [
                    {
                        "name": it["product_name"],
                        "asin": (it.get("asin") or "").strip().upper() or None,
                        "url": build_amazon_product_url(it["product_name"], it.get("asin"), website),
                    }
                    for it in items_for_oid
                ],
            }
            new_cat_id = rtx["category_id"]
            if new_cat_id in (None, uncat_id) and refund_cat_id:
                new_cat_id = refund_cat_id
                categorized_count += 1
            conn.execute(
                "UPDATE transactions SET description = ?, category_id = ?, raw_json = ? WHERE id = ?",
                (enriched_desc, new_cat_id, json.dumps(raw_obj, ensure_ascii=False), rtx["id"]),
            )
            matched_tx_count += 1

        unmatched_remaining = conn.execute(
            "SELECT COUNT(*) FROM amazon_orders WHERE matched_transaction_id IS NULL"
        ).fetchone()[0]

    return {
        "matched_transactions": matched_tx_count,
        "categorized": categorized_count,
        "unmatched_items": int(unmatched_remaining),
    }
