"""Import 1688 products into Shopify as Drafts.

It searches 1688 through the local scraper (python run.py, port 8000) and
keeps only products that:
- can be bought one piece at a time: the search asks for a minimum order of
  1 and the one-piece-dropshipping filter, and each product page is checked
  again (minimum order 1, and a price for 1 piece);
- have a weight: each variant's own weight, or else the product's package
  weight; a variant with neither is left out;
- have at most 3 options and at most MAX_VARIANTS_PER_PRODUCT variants in stock;
- are not in the store yet (no SKU starting with the 1688 product id).

Each product is created the way the Dianxiaomi products are: Chinese title
with an English translation, Chinese option names, SKU
"<1688 id>-<value>-<value>", price = 1-piece CNY price x today's CNY->USD rate
x MARKUP, weight in kg, 1688 stock tracked at the Lebanon location, vendor
FayExpress, the AI tagger's two category tags plus "fx-import", status Draft,
and published to the Online Store so it shows as soon as it's set Active.

Settings (environment):
  KEYWORDS        search words separated by commas; each may be "word|min|max|count"
  PLAN_FILE       or a file in the repo with one "word | min | max | count  # note" per line
  KEEP_FREE       variants to leave free under Shopify's 500,000 line (e.g. 400)
  MIN_ORDERS      skip products with fewer 1688 orders than this (default 30)
  MIN_SUPPLIER_REPEAT  skip suppliers whose repeat-buyer rate is below this % (default 40)
  MIN_WEIGHT_G    a weight below this many grams counts as no weight (default 10)
  PER_KEYWORD     products to create per keyword (default 5)
  MIN_PRICE, MAX_PRICE   price range in CNY (optional)
  SORT            sales (default), relevance, price_asc, price_desc
  MAX_PAGES       search pages to look through per keyword (default 5, 60 products a page)
  MAX_NEW_VARIANTS        stop before the run creates more variants than this (default 9000)
  MAX_VARIANTS_PER_PRODUCT  skip products with more in-stock variants than this (default 100)
  MARKUP          default 1.45
  DRY_RUN         "yes" = check everything but create nothing on Shopify
  WORKERS         product pages fetched at once (default 8)
  SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, OPENAI_API_KEY
"""
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shopify_api import Shopify  # noqa: E402
import tagging  # noqa: E402

SCRAPER = os.environ.get("SCRAPER", "http://localhost:8000")
LOCATION = "gid://shopify/Location/114198216993"           # Lebanon
ONLINE_STORE = "gid://shopify/Publication/310936731937"
VENDOR = "FayExpress"
IMPORT_TAG = "fx-import"


def env_int(name, default):
    value = (os.environ.get(name) or "").strip()
    return int(value) if value else default


def env_float(name, default):
    value = (os.environ.get(name) or "").strip()
    return float(value) if value else default


KEYWORDS = [k.strip() for k in (os.environ.get("KEYWORDS") or "").replace("\n", ",").split(",") if k.strip()]
PER_KEYWORD = env_int("PER_KEYWORD", 5)
MIN_PRICE = (os.environ.get("MIN_PRICE") or "").strip()
MAX_PRICE = (os.environ.get("MAX_PRICE") or "").strip()
SORT = (os.environ.get("SORT") or "sales").strip()
MAX_PAGES = env_int("MAX_PAGES", 5)
MAX_NEW_VARIANTS = env_int("MAX_NEW_VARIANTS", 9000)
MAX_VARIANTS_PER_PRODUCT = env_int("MAX_VARIANTS_PER_PRODUCT", 100)
MARKUP = env_float("MARKUP", 1.45)
DRY_RUN = (os.environ.get("DRY_RUN") or "").strip().lower() in ("yes", "true", "1")
WORKERS = env_int("WORKERS", 8)
PLAN_FILE = (os.environ.get("PLAN_FILE") or "").strip()
KEEP_FREE = env_int("KEEP_FREE", 0)          # variants to leave free under Shopify's 500,000 line
MIN_ORDERS = env_int("MIN_ORDERS", 30)       # 1688 orders a product needs (proven sellers only)
MIN_WEIGHT_G = env_float("MIN_WEIGHT_G", 10)  # lighter is a supplier's placeholder (often 1 g), not a weight
MIN_SUPPLIER_REPEAT = env_float("MIN_SUPPLIER_REPEAT", 40)   # % of the supplier's buyers who come back
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_plan():
    """[(keyword, min_price, max_price, count)] from PLAN_FILE lines
    "keyword | min | max | count  # note", or from KEYWORDS ("keyword|min|max|count", comma separated)."""
    if PLAN_FILE:
        path = PLAN_FILE if os.path.isabs(PLAN_FILE) else os.path.join(ROOT, PLAN_FILE)
        raw = [line.split("#", 1)[0] for line in open(path, encoding="utf-8")]
    else:
        raw = KEYWORDS
    plan = []
    for line in raw:
        parts = [p.strip() for p in line.split("|")]
        if not parts or not parts[0]:
            continue
        get = lambda i: parts[i] if len(parts) > i and parts[i] else None  # noqa: E731
        plan.append((parts[0], get(1) or MIN_PRICE, get(2) or MAX_PRICE, int(get(3) or PER_KEYWORD)))
    return plan


# ---------- helpers ----------

def get_json(url, timeout=60):
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "fx-importer"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.load(e)
        except Exception:
            return e.code, {"error": str(e)}
    except (OSError, http.client.HTTPException, ValueError) as e:   # too slow, cut off, or not JSON
        return 504, {"error": f"{type(e).__name__}: {e}"}


def scraper(path, **params):
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    for attempt in range(3):
        status, data = get_json(f"{SCRAPER}{path}?{query}")
        if status in (502, 503, 504) and attempt < 2:  # blocked, paused or too slow: wait and try again
            time.sleep(5 * (attempt + 1))
            continue
        return status, data
    return status, data


def cny_to_usd():
    """Today's rate, from two free sources; stop rather than guess."""
    sources = [
        ("https://api.frankfurter.app/latest?from=CNY&to=USD", lambda d: d["rates"]["USD"]),
        ("https://open.er-api.com/v6/latest/CNY", lambda d: d["rates"]["USD"]),
    ]
    for url, pick in sources:
        try:
            status, data = get_json(url, timeout=20)
            rate = float(pick(data))
            if 0.05 < rate < 0.5:
                return rate, url.split("/")[2]
        except Exception:
            continue
    raise SystemExit("Could not get today's CNY to USD rate; nothing was imported.")


def money(value):
    return f"{value:.2f}"


# ---------- Shopify ----------

EXISTS_QUERY = "query {{ {parts} }}"


def existing_offers(shop, offer_ids):
    """The 1688 ids that already have a product in the store (by SKU prefix)."""
    found = set()
    ids = list(offer_ids)
    for i in range(0, len(ids), 20):
        chunk = ids[i:i + 20]
        parts = " ".join(f'a{j}: productVariants(first: 1, query: "sku:{oid}*") {{ nodes {{ sku }} }}'
                         for j, oid in enumerate(chunk))
        data = shop.graphql(EXISTS_QUERY.format(parts=parts))
        for j, oid in enumerate(chunk):
            if data[f"a{j}"]["nodes"]:
                found.add(oid)
    return found


PRODUCT_SET = """mutation($input: ProductSetInput!) {
  productSet(synchronous: true, input: $input) {
    product { id variantsCount { count } }
    userErrors { field message code }
  }
}"""

DIGEST = """query($id: ID!) { translatableResource(resourceId: $id) { translatableContent { key digest } } }"""

REGISTER = """mutation($id: ID!, $t: [TranslationInput!]!) {
  translationsRegister(resourceId: $id, translations: $t) { userErrors { field message } }
}"""

PUBLISH = """mutation($id: ID!, $input: [PublicationInput!]!) {
  publishablePublish(id: $id, input: $input) { userErrors { field message } }
}"""


class DailyLimit(Exception):
    pass


def create_on_shopify(shop, spec):
    data = shop.graphql(PRODUCT_SET, {"input": spec["input"]})["productSet"]
    if data["userErrors"]:
        text = "; ".join(e["message"] for e in data["userErrors"])
        if "limit" in text.lower() and "variant" in text.lower():
            raise DailyLimit(text)
        raise RuntimeError(text)
    pid = data["product"]["id"]
    if spec["title_en"]:
        content = shop.graphql(DIGEST, {"id": pid})["translatableResource"]["translatableContent"]
        digest = next((c["digest"] for c in content if c["key"] == "title"), None)
        if digest:
            shop.graphql(REGISTER, {"id": pid, "t": [{"key": "title", "locale": "en", "value": spec["title_en"],
                                                      "translatableContentDigest": digest}]})
    shop.graphql(PUBLISH, {"id": pid, "input": [{"publicationId": ONLINE_STORE}]})
    return pid, data["product"]["variantsCount"]["count"]


# ---------- 1688 product -> Shopify product ----------

def one_piece_price(product):
    """The price of 1 piece for a product priced by quantity, or None."""
    tiers = product.get("price_tiers") or []
    if not tiers:
        return product.get("price")
    first = min(tiers, key=lambda t: t.get("min_quantity") or 1)
    if (first.get("min_quantity") or 1) > 1:
        return None
    return first.get("price")


def real_weight(grams):
    """The weight, or None when it's missing or a placeholder such as 1 g."""
    return grams if grams and grams >= MIN_WEIGHT_G else None


def build(product, title_en, rate):
    """Turn the scraper's product into productSet input, or (None, reason)."""
    offer = str(product["id"])
    moq = product.get("min_order_quantity")
    if moq and moq > 1:
        return None, "minimum order above 1"
    dims = product.get("variants") or []
    if len(dims) > 3:
        return None, "more than 3 options"
    names = [str(d.get("name") or "").strip() for d in dims]
    if any(not n for n in names) or len(set(names)) != len(names):
        return None, "option names missing or repeated"
    for d, n in zip(dims, names):
        d["name"] = n
    per_variant = product.get("is_priced_per_variant")
    tier_price = None if per_variant else one_piece_price(product)
    if not per_variant and tier_price is None:
        return None, "no 1-piece price"
    package_g = (product.get("package") or {}).get("weight_g")

    images_by_value = {}
    for dim in dims:
        for value in dim.get("values") or []:
            if value.get("image"):
                images_by_value.setdefault((dim.get("name"), value.get("name")), value["image"])

    variants, seen, dropped = [], set(), Counter()
    for sku in product.get("skus") or []:
        options = [str(o).strip() for o in (sku.get("options") or [])]
        if len(options) != len(dims) or any(not o for o in options):
            dropped["options don't match"] += 1
            continue
        if not sku.get("stock"):
            dropped["out of stock"] += 1
            continue
        price_cny = sku.get("price") if per_variant else (sku.get("price") or tier_price)
        if not price_cny:
            dropped["no price"] += 1
            continue
        grams = real_weight(sku.get("weight_g")) or real_weight(package_g)
        if not grams:
            dropped["no weight"] += 1
            continue
        key = tuple(options)
        if key in seen:
            continue
        seen.add(key)
        option_values = [{"optionName": dims[i]["name"], "name": options[i]} for i in range(len(dims))]
        code = "-".join([offer] + options)
        if re.search("[,，\n]", code) and sku.get("id"):
            code = f"{offer}-{sku['id']}"      # Dianxiaomi reads a comma as the end of a SKU
        variant = {
            "optionValues": option_values or [{"optionName": "Title", "name": "Default Title"}],
            "sku": code,
            "price": money(price_cny * rate * MARKUP),
            "taxable": False,
            "inventoryPolicy": "DENY",
            "inventoryItem": {"tracked": True, "requiresShipping": True,
                              "measurement": {"weight": {"unit": "KILOGRAMS", "value": round(grams / 1000, 3)}}},
            "inventoryQuantities": [{"locationId": LOCATION, "name": "available", "quantity": int(sku["stock"])}],
        }
        if sku.get("id"):
            variant["metafields"] = [{"namespace": "fx1688", "key": "sku_1688", "type": "single_line_text_field",
                                      "value": str(sku["id"])}]
        image = next((images_by_value.get((dims[i]["name"], options[i])) for i in range(len(dims))
                      if images_by_value.get((dims[i]["name"], options[i]))), None)
        if image:
            variant["file"] = {"originalSource": image, "contentType": "IMAGE"}
        variants.append(variant)

    if not variants:
        return None, "no variant left (" + ", ".join(f"{k}: {v}" for k, v in dropped.items()) + ")"
    if len(variants) > MAX_VARIANTS_PER_PRODUCT:
        return None, f"more than {MAX_VARIANTS_PER_PRODUCT} variants"

    # Options list only the values the kept variants use, in the page's order.
    used = [set(v["optionValues"][i]["name"] for v in variants) for i in range(len(dims))]
    if dims:
        options = [{"name": dims[i]["name"],
                    "values": [{"name": n} for n in dict.fromkeys(
                        [str(val.get("name")).strip() for val in dims[i].get("values") or []] +
                        [v["optionValues"][i]["name"] for v in variants]) if n in used[i]]}
                   for i in range(len(dims))]
    else:
        options = [{"name": "Title", "values": [{"name": "Default Title"}]}]

    urls = []
    for url in (product.get("images") or [])[:8]:
        if url and url not in urls:
            urls.append(url)
    for v in variants:
        url = (v.get("file") or {}).get("originalSource")
        if url and url not in urls:
            urls.append(url)
    urls = urls[:40]
    for v in variants:                       # a variant picture must also be one of the product's files
        if v.get("file") and v["file"]["originalSource"] not in urls:
            del v["file"]
    files = [{"originalSource": u, "contentType": "IMAGE"} for u in urls]

    pictures = product.get("description_images") or []
    description = '<div id="offer-template-0"></div>\n' + "".join(
        f'<img src="{u}" style="max-width: 100.0%;">\n' for u in pictures[:30])

    spec_input = {
        "title": product.get("title") or offer,
        "descriptionHtml": description,
        "vendor": VENDOR,
        "status": "DRAFT",
        "productOptions": options,
        "variants": variants,
        "files": files,
        "metafields": [{"namespace": "fx1688", "key": "offer_1688", "type": "single_line_text_field", "value": offer}],
    }
    return {"input": spec_input, "title_en": title_en, "variants": len(variants), "dropped": dropped}, None


# ---------- main ----------

def details(offer):
    status, zh = scraper("/products/details", product=offer)
    if status != 200:
        return offer, None, None, (zh or {}).get("error") or f"HTTP {status}"
    status, en = scraper("/products/details", product=offer, language="en")
    title_en = (en or {}).get("title") if status == 200 else None
    return offer, zh, title_en, None


def main():
    plan = load_plan()
    if not plan:
        raise SystemExit("No KEYWORDS or PLAN_FILE given.")
    rate, source = cny_to_usd()
    shop = None if DRY_RUN else Shopify()
    probe = shop or Shopify()
    store_variants = probe.graphql("{ productVariantsCount(limit: null) { count } }")["productVariantsCount"]["count"]
    budget = MAX_NEW_VARIANTS
    if store_variants >= 500000:
        budget = min(budget, 10000)
    if KEEP_FREE:
        budget = min(budget, 500000 - KEEP_FREE - store_variants)
    if budget <= 0:
        raise SystemExit(f"No room: the store has {store_variants} variants and {KEEP_FREE} must stay free.")
    print(f"Rate 1 CNY = {rate:.4f} USD ({source}); markup x{MARKUP}; store has {store_variants} variants; "
          f"this run may create up to {budget} variants. {'DRY RUN - nothing is created.' if DRY_RUN else ''}", flush=True)

    report, created_total, variants_total, seen = [], 0, 0, set()
    stop = False
    for keyword, min_price, max_price, per_keyword in plan:
        if stop:
            break
        reasons, made, made_variants = Counter(), [], 0
        candidates = []
        for page in range(1, MAX_PAGES + 1):
            status, answer = scraper("/products/search", query=keyword, page=page, sort=SORT, min_order=1,
                                     dropshipping="true", exclude_ads="true", min_price=min_price, max_price=max_price)
            if status != 200:
                reasons["search page failed"] += 1
                print(f"[{keyword}] search page {page} failed: {str((answer or {}).get('error'))[:200]}", flush=True)
                break
            rows = answer.get("results") or []
            for row in rows:
                oid = str(row.get("id") or "")
                if not oid or oid in seen:
                    continue
                seen.add(oid)
                if (row.get("min_order_quantity") or 1) > 1:
                    reasons["minimum order above 1"] += 1
                    continue
                orders = row.get("orders_count")
                if orders is not None and orders < MIN_ORDERS:
                    reasons["too few orders on 1688"] += 1
                    continue
                repeat = (row.get("supplier") or {}).get("repeat_buyer_rate")
                if repeat is not None and repeat < MIN_SUPPLIER_REPEAT:
                    reasons["supplier's buyers rarely come back"] += 1
                    continue
                candidates.append(oid)
            if len(candidates) >= per_keyword * 3 or not answer.get("next"):
                break
        print(f"[{keyword}] {len(candidates)} candidates from the search", flush=True)
        in_store = existing_offers(probe, candidates) if candidates else set()
        reasons["already in the store"] += len(in_store)
        candidates = [c for c in candidates if c not in in_store]

        for i in range(0, len(candidates), WORKERS * 2):
            if len(made) >= per_keyword or stop:
                break
            batch = candidates[i:i + WORKERS * 2]
            started = time.time()
            with ThreadPoolExecutor(max_workers=WORKERS) as pool:
                fetched = list(pool.map(details, batch))
            print(f"[{keyword}] read {len(batch)} product pages in {time.time() - started:.0f}s", flush=True)
            for offer, product, title_en, error in fetched:
                if len(made) >= per_keyword:
                    break
                if error:
                    reasons["page not read"] += 1
                    print(f"  {offer}: page not read: {str(error)[:150]}", flush=True)
                    continue
                spec, why = build(product, title_en, rate)
                if not spec:
                    reasons[why.split(" (")[0]] += 1
                    print(f"  {offer}: skipped, {why}", flush=True)
                    continue
                if variants_total + spec["variants"] > budget:
                    reasons["would pass the variant limit"] += 1
                    stop = True
                    break
                try:
                    tags = tagging.categorize(product.get("title") or "", (product.get("description_text") or "")[:500])
                except Exception as e:       # the AI didn't answer: import it anyway, to be sorted later
                    print(f"  {offer}: not tagged: {str(e)[:150]}", flush=True)
                    tags = [tagging.FALLBACK_TAG]
                spec["input"]["tags"] = tags + [IMPORT_TAG]
                if DRY_RUN:
                    made.append((offer, None, tags, spec["variants"]))
                    made_variants += spec["variants"]
                    variants_total += spec["variants"]
                    continue
                try:
                    pid, count = create_on_shopify(shop, spec)
                except DailyLimit as e:
                    reasons["Shopify daily variant limit"] += 1
                    print("Stopped:", e)
                    stop = True
                    break
                except Exception as e:
                    reasons["Shopify refused"] += 1
                    print(f"  {offer}: Shopify refused: {str(e)[:200]}")
                    continue
                print(f"  {offer}: created {pid.rsplit('/', 1)[1]} ({count} variants, {' / '.join(tags)})", flush=True)
                made.append((offer, pid, tags, count))
                made_variants += count
                variants_total += count
        created_total += len(made)
        report.append((keyword, made, made_variants, reasons))

    lines = [f"**Import {'(dry run) ' if DRY_RUN else ''}- rate 1 CNY = {rate:.4f} USD, markup x{MARKUP}**", ""]
    for keyword, made, made_variants, reasons in report:
        lines.append(f"**{keyword}**: {len(made)} products, {made_variants} variants created")
        skipped = ", ".join(f"{k} {v}" for k, v in reasons.most_common() if v)
        if skipped:
            lines.append(f"Skipped: {skipped}")
        for offer, pid, tags, count in made:
            where = pid.rsplit("/", 1)[1] if pid else "-"
            lines.append(f"- 1688 {offer} -> Shopify {where} | {' / '.join(tags)} | {count} variants")
        lines.append("")
    lines.append(f"Total: {created_total} products, {variants_total} variants. All created as Draft, tagged {IMPORT_TAG}.")
    text = "\n".join(lines)
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text.replace("\n", "  \n") + "\n")


if __name__ == "__main__":
    main()
