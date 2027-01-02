"""Give the imported products (tag fx-import) good English on the storefront.

The importer saves an English title from 1688 but leaves colours and sizes in
Chinese. This job adds English translations for option names and option values,
and rewrites the English title (1688's own English runs words together).
It only writes English translations: the Chinese originals, SKUs, prices and
statuses stay as they are, so the Dianxiaomi links aren't affected.

Settings (environment):
  MODE     check = translate a few and print them, change nothing; translate = save them
  TITLES   yes (default) = also rewrite the English titles this job hasn't rewritten yet
  TAG      products to look at (default fx-import)
  SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET, OPENAI_API_KEY
"""
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shopify_api import Shopify  # noqa: E402
import tagging  # noqa: E402
import old_batch  # noqa: E402

MODE = (os.environ.get("MODE") or "check").strip()
TITLES = (os.environ.get("TITLES") or "yes").strip().lower() == "yes"
TAG = (os.environ.get("TAG") or "fx-import").strip()
CHINESE = re.compile("[\u3400-\u9fff]")
DONE_NS, DONE_KEY = "fx1688", "english_title"      # marks a title this job already rewrote

PRODUCTS = """query($q: String!, $after: String) {
  products(first: 15, query: $q, after: $after, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes { id title metafield(namespace: "fx1688", key: "english_title") { value }
      options { id name translations(locale: "en") { key }
        optionValues { id name translations(locale: "en") { key } } } }
  } }"""
DIGESTS = """query($ids: [ID!]!) { translatableResourcesByIds(resourceIds: $ids, first: 100) {
  nodes { resourceId translatableContent { key digest } } } }"""
MARK = """mutation($m: [MetafieldsSetInput!]!) { metafieldsSet(metafields: $m) { userErrors { field message } } }"""

RULES = {
    "option": "These are option names and option values (colours, sizes, styles) of clothing and baby products in an online "
              "store. Translate each into short, natural shop English. Keep numbers, units and model codes. Write sizes "
              "like '110 cm', 'L (57-62 kg)'. 斤 is half a kilogram: convert it to kg. 码 after a number is the size. "
              "均码 is One Size. 适合身高 is Height. Leave out supplier notes such as 现货, 批发, 预售.",
    "title": "These are Chinese product titles from a wholesale site. Write one clear English product title for each, at most "
             "70 characters, in Title Case, saying what it is, who it's for and its main feature. Leave out years, 跨境, 批发, "
             "厂家, 新款, 爆款 and other seller words. Don't use brand names, and don't add anything that isn't in the title. "
             "Materials: 皮衣, 皮夹克 and PU皮 are Faux Leather (Leather only for 真皮); 羊羔毛 and 羊羔绒 are Sherpa Fleece; "
             "fur such as 貂, 狐狸毛 and 皮草 is Faux Fur. Keep down, wool or cashmere only if the title says it. Keep set sizes "
             "(两件套 is 2-Piece Set).",
}


def ask(kind, texts):
    """{chinese: english} for a small batch. Anything missing or still Chinese is left out."""
    numbered = {str(i): t for i, t in enumerate(texts)}
    try:
        answer = tagging.shared_client().chat.completions.create(
            model=tagging.MODEL, temperature=0, response_format={"type": "json_object"},
            messages=[{"role": "system", "content": RULES[kind] + " Answer with a JSON object that has the same keys."},
                      {"role": "user", "content": json.dumps(numbered, ensure_ascii=False)}])
        data = json.loads(answer.choices[0].message.content)
    except Exception as e:
        print("  a batch wasn't translated:", str(e)[:150], flush=True)
        return {}
    out = {}
    for key, text in numbered.items():
        english = data.get(key)
        if isinstance(english, str) and english.strip() and not CHINESE.search(english):
            out[text] = english.strip()[:250]
    return out


def translate(kind, texts, cache):
    todo = [t for t in dict.fromkeys(texts) if t not in cache]
    size = 40 if kind == "option" else 15
    batches = [todo[i:i + size] for i in range(0, len(todo), size)]
    with ThreadPoolExecutor(max_workers=6) as pool:
        for result in pool.map(lambda b: ask(kind, b), batches):
            cache.update(result)


def save(shop, wanted):
    """wanted: [(resource id, key, english)]. Returns the ids that were saved."""
    saved = set()
    for i in range(0, len(wanted), 25):
        part = wanted[i:i + 25]
        nodes = shop.graphql(DIGESTS, {"ids": [w[0] for w in part]})["translatableResourcesByIds"]["nodes"]
        digest = {(n["resourceId"], c["key"]): c["digest"] for n in nodes for c in n["translatableContent"]}
        names, fields, variables = [], [], {}
        for j, (rid, key, english) in enumerate(part):
            if (rid, key) not in digest:
                continue
            names.append(f"$i{j}: ID!, $t{j}: [TranslationInput!]!")
            fields.append(f"m{j}: translationsRegister(resourceId: $i{j}, translations: $t{j}) {{ userErrors {{ message }} }}")
            variables[f"i{j}"] = rid
            variables[f"t{j}"] = [{"locale": "en", "key": key, "value": english,
                                   "translatableContentDigest": digest[(rid, key)]}]
        if not fields:
            continue
        data = shop.graphql("mutation(" + ", ".join(names) + ") { " + " ".join(fields) + " }", variables)
        for j, (rid, key, _) in enumerate(part):
            result = data.get(f"m{j}")
            if result and not result["userErrors"]:
                saved.add(rid)
            elif result:
                print("  not saved:", rid, result["userErrors"][0]["message"][:120], flush=True)
    return saved


# ---------- Tupperware from Tmall (published through Dianxiaomi) ----------

BRAND_QUERY = "created_at:>='2027-01-01T12:50:00Z' NOT tag:fx-import NOT tag:weight-estimated NOT tag:needs-weight"
BRAND_PRODUCTS = """query($q: String!, $after: String) {
  products(first: 8, query: $q, after: $after, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes { id title
      options { id name optionValues { id name } }
      variants(first: 60) { nodes { id title inventoryItem { measurement { weight { value } } } } } } } }"""
WEIGHTS = """mutation($id: ID!, $v: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $id, variants: $v) { userErrors { message } } }"""
ADD_TAGS = """mutation($id: ID!, $t: [String!]!) { tagsAdd(id: $id, tags: $t) { userErrors { message } } }"""
RULES["brand_title"] = (
    "These are Chinese titles of Tupperware (\u7279\u767e\u60e0) products: bottles, thermal cups, lunch boxes and food containers. Write one clear "
    "English product title for each, at most 70 characters, in Title Case, starting with 'Tupperware', with what it is, its "
    "size (ml or L) and main feature. \u4fdd\u6e29\u676f is Insulated Bottle, \u4fdd\u9c9c\u76d2 is Food Container, \u996d\u76d2 is Lunch Box. Leave out years, seasons, "
    "student, office, sale and gift words. Don't add anything that isn't in the title.")
RULES["brand_option"] = (
    "These are option names and values (colours, sizes, sets) of Tupperware bottles, lunch boxes and food containers. Translate each "
    "into short, natural shop English, such as 'Sky Blue 550 ml' or '2-Piece Set (800 ml x 2)'. Keep every number, size and set "
    "count. \u6709\u5438\u7ba1 is With Straw, \u65e0\u5438\u7ba1 is No Straw, \u6709\u5206\u683c is With Divider, \u65e0\u5206\u683c is No Divider, \u989c\u8272\u968f\u673a is Random Color, \u676f\u8d34 is Cup Sticker, "
    "\u65e0\u5305\u88c5\u76d2 is No Gift Box, \u65e0\u9632\u4f2a\u7801 is No Security Code. Leave out the word \u7279\u767e\u60e0.")

SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(ml|\u6beb\u5347|\u4eb3\u5347|l(?![a-z])|\u5347|m(?![a-z]))\s*(?:[*x\u00d7]\s*(\d+))?", re.I)
COUNT = re.compile(r"([\d\u4e24])\s*(?:\u4e2a\u88c5|\u4ef6\u5957|\u4e2a\u3011)")


def estimate_grams(title, variant):
    """Tmall gives no weight. Estimate it from capacity, material and number of pieces, packaging included."""
    steel = bool(re.search("\u4fdd\u6e29|\u4e0d\u9508\u94a2|\u7eaf\u949b|316|304", title))
    box = bool(re.search("\u76d2|\u7897|\u50a8\u85cf", title)) and not steel

    def pieces(text):
        text = re.sub(r"(316|304)\s*L?", "", text)
        out = []
        for m in SIZE.finditer(text):
            ml = float(m.group(1)) * (1000 if m.group(2).lower() in ("l", "\u5347") else 1)
            if 50 <= ml <= 12000:
                out += [ml] * int(m.group(3) or 1)
        return out

    found = pieces(variant)
    big_set = re.search(r"(\d+)\u4ef6\u5957", variant)
    if big_set and int(big_set.group(1)) >= 4 and len(found) < 2:      # a large set without its sizes
        return int(big_set.group(1)) * 200
    if not found:
        found = pieces(title)[:1]
    count = COUNT.search(variant) or (COUNT.search(title) if "\u4ef6\u5957" in title and len(found) < 2 else None)
    if count and len(found) == 1:
        n = 2 if count.group(1) == "\u4e24" else int(count.group(1))
        found = found * max(1, n)
    if not found:
        found = [1000 if box else 450]
    if steel:
        grams = sum(ml * 0.35 + 120 for ml in found) + 60
    elif box:
        grams = sum(ml * 0.15 + 50 for ml in found) + 40
    else:
        grams = sum(ml * 0.17 + 40 for ml in found) + 30
    return int(round(grams / 10.0) * 10)


def brand_setup(shop):
    cache_t, cache_o, after, done = {}, {}, None, 0
    while True:
        page = shop.graphql(BRAND_PRODUCTS, {"q": BRAND_QUERY, "after": after})["products"]
        nodes = [p for p in page["nodes"] if "\u7279\u767e\u60e0" in p["title"]]
        values = [(x["id"], x["name"]) for p in nodes for o in p["options"] for x in [o] + o["optionValues"] if CHINESE.search(x["name"])]
        for cache, kind, texts, size in ((cache_t, "brand_title", [p["title"] for p in nodes], 8),
                                         (cache_o, "brand_option", [t for _, t in values], 30)):
            todo = [t for t in dict.fromkeys(texts) if t not in cache]
            with ThreadPoolExecutor(max_workers=6) as pool:
                for r in pool.map(lambda b: ask(kind, b), [todo[i:i + size] for i in range(0, len(todo), size)]):
                    cache.update(r)
        save(shop, [(i, "name", cache_o[t]) for i, t in values if t in cache_o] +
             [(p["id"], "title", cache_t[p["title"]]) for p in nodes if p["title"] in cache_t])
        for p in nodes:
            if "\u51c0\u6c34" in p["title"]:         # water purifier: no way to estimate, set by hand
                shop.graphql(ADD_TAGS, {"id": p["id"], "t": ["Home & Living", "Kitchen", "needs-weight"]})
                print("  needs a weight by hand:", p["id"], flush=True)
                continue
            rows = [{"id": v["id"], "inventoryItem": {"measurement": {"weight": {
                "unit": "KILOGRAMS", "value": estimate_grams(p["title"], v["title"]) / 1000}}}}
                for v in p["variants"]["nodes"] if not v["inventoryItem"]["measurement"]["weight"]["value"]]
            if rows:
                errors = shop.graphql(WEIGHTS, {"id": p["id"], "v": rows})["productVariantsBulkUpdate"]["userErrors"]
                if errors:
                    print("  weight not saved:", p["id"], errors[0]["message"], flush=True)
                    continue
            shop.graphql(ADD_TAGS, {"id": p["id"], "t": ["Home & Living", "Kitchen", "weight-estimated"]})
            done += 1
            print(f"  {cache_t.get(p['title'])} ({len(rows)} weights)", flush=True)
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    print(f"Tupperware: {done} products set up", flush=True)


COMMA_SKUS = """query($q: String!, $after: String) {
  products(first: 25, query: $q, after: $after, sortKey: CREATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes { id offer: metafield(namespace: "fx1688", key: "offer_1688") { value }
      variants(first: 100) { nodes { id sku metafield(namespace: "fx1688", key: "sku_1688") { value } } } }
  } }"""
SET_SKUS = """mutation($id: ID!, $v: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $id, variants: $v) { userErrors { field message } } }"""


def comma_skus(shop):
    """Dianxiaomi reads a comma as the end of a SKU, so those variants can't be linked there.
    Give them the SKU their Dianxiaomi goods already have: <1688 offer>-<1688 sku id>."""
    after, changed, products = None, 0, 0
    while True:
        page = shop.graphql(COMMA_SKUS, {"q": f"tag:{TAG}", "after": after})["products"]
        for p in page["nodes"]:
            offer = (p["offer"] or {}).get("value")
            rows = [{"id": v["id"], "inventoryItem": {"sku": f"{offer}-{v['metafield']['value']}"}}
                    for v in p["variants"]["nodes"]
                    if offer and v["metafield"] and re.search("[,，\n]", v["sku"] or "")]
            if not rows:
                continue
            errors = shop.graphql(SET_SKUS, {"id": p["id"], "v": rows})["productVariantsBulkUpdate"]["userErrors"]
            if errors:
                print("  SKUs not changed on", p["id"], errors[:2], flush=True)
                continue
            changed += len(rows)
            products += 1
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    print(f"SKUs with commas: {changed} changed on {products} products", flush=True)


def translate_tag(shop, tag):
    caches = {"option": {}, "title": {}}
    after, products, total = None, 0, {"options": 0, "titles": 0, "missed": 0}
    while True:
        page = shop.graphql(PRODUCTS, {"q": f"tag:{tag}", "after": after})["products"]
        options, titles = [], []
        for p in page["nodes"]:
            products += 1
            for o in p["options"]:
                for x in [o] + o["optionValues"]:
                    if CHINESE.search(x["name"]) and not x["translations"]:
                        options.append((x["id"], x["name"]))
            if TITLES and CHINESE.search(p["title"]) and not p["metafield"]:
                titles.append((p["id"], p["title"]))
        translate("option", [t for _, t in options], caches["option"])
        translate("title", [t for _, t in titles], caches["title"])
        if MODE != "translate":
            for kind, rows in (("title", titles), ("option", options)):
                for _, t in rows[:40]:
                    print(f"  {t}  ->  {caches[kind].get(t)}")
            print("CHECK ONLY - nothing was changed.")
            return
        wanted = [(i, "name", caches["option"][t]) for i, t in options if t in caches["option"]]
        wanted_titles = [(i, "title", caches["title"][t]) for i, t in titles if t in caches["title"]]
        saved = save(shop, wanted + wanted_titles)
        marks = [{"ownerId": i, "namespace": DONE_NS, "key": DONE_KEY, "type": "single_line_text_field", "value": "yes"}
                 for i, _, _ in wanted_titles if i in saved]
        if marks:
            shop.graphql(MARK, {"m": marks})
        total["titles"] += len(marks)
        total["options"] += sum(1 for w in wanted if w[0] in saved)
        total["missed"] += len(options) + len(titles) - len(saved)
        print(f"{products} products looked at; {total}", flush=True)
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    print(f"Done: {products} products; {total['options']} colours/sizes and {total['titles']} titles in English, "
          f"{total['missed']} left in Chinese (run it again to retry).")


def main():
    shop = Shopify()
    if MODE == "translate":
        comma_skus(shop)
        brand_setup(shop)
        old_batch.prepare(shop)
    translate_tag(shop, TAG)
    if MODE == "translate":
        translate_tag(shop, old_batch.BATCH)
        old_batch.publish(shop)


if __name__ == "__main__":
    main()
