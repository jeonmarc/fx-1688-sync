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


def main():
    shop = Shopify()
    caches = {"option": {}, "title": {}}
    after, products, total = None, 0, {"options": 0, "titles": 0, "missed": 0}
    while True:
        page = shop.graphql(PRODUCTS, {"q": f"tag:{TAG}", "after": after})["products"]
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


if __name__ == "__main__":
    main()
