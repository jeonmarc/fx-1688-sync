"""One-time job for the December drafts (tag fx-new-batch) and the Tupperware tag.

  1. Tupperware loses the "Authentic Brands" tag (Home & Living / Kitchen stay).
  2. Drafts on the HOLD list get the tag check-authentic and stay Draft for now.
  3. The other drafts get estimated weights where there's none (tag weight-estimated)
     and a few corrected departments. translate_options.py gives them English.
  4. publish() sets them Active on the Online Store, only when all their text is in English.
"""
import re

ONLINE_STORE = "gid://shopify/Publication/310936731937"
BATCH = "fx-new-batch"
CHINESE = re.compile("[\u3400-\u9fff]")
P = "gid://shopify/Product/10851"
HOLD = {P + x for x in (
    "863265569 863429409 863757089 863789857 864052001 864510753 864674593 864772897 865985313 866083617 867197729 867558177 "
    "869065505 870572833 872735521 872866593 872997665 873128737 873259809 873358113 873685793 874111777 874373921 874734369").split()}
# product: (tags to add, tags to remove)
RETAG = {P + "865428257": (["Perfume", "Women"], ["needs-category"]),
         P + "865133345": (["Home & Living", "Bedding"], ["Kids' Fashion", "Sets"]),
         P + "865887009": (["Home & Living", "Bedding"], ["Kids' Fashion", "Sets"])}

LIST = """query($q: String!, $after: String) {
  products(first: 12, query: $q, after: $after, sortKey: ID) {
    pageInfo { hasNextPage endCursor }
    nodes { id title tags translations(locale: "en") { key value }
      options { name translations(locale: "en") { value } optionValues { name translations(locale: "en") { value } } }
      variants(first: 100) { nodes { id title inventoryItem { measurement { weight { value } } } } } } } }"""
WEIGHTS = """mutation($id: ID!, $v: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $id, variants: $v) { userErrors { message } } }"""
ADD = "mutation($id: ID!, $t: [String!]!) { tagsAdd(id: $id, tags: $t) { userErrors { message } } }"
REMOVE = "mutation($id: ID!, $t: [String!]!) { tagsRemove(id: $id, tags: $t) { userErrors { message } } }"
PUBLISH = """mutation($id: ID!, $i: [PublicationInput!]!) { publishablePublish(id: $id, input: $i) { userErrors { message } } }"""
ACTIVE = """mutation($id: ID!) { productUpdate(product: {id: $id, status: ACTIVE}) { userErrors { message } } }"""


def everything(shop, query):
    nodes, after = [], None
    while True:
        page = shop.graphql(LIST, {"q": query, "after": after})["products"]
        nodes += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            return nodes
        after = page["pageInfo"]["endCursor"]


def run(shop, query, variables):
    """True when Shopify accepted the change."""
    errors = next(iter(shop.graphql(query, variables).values()))["userErrors"]
    if errors:
        print("  not saved:", variables["id"], errors[0]["message"], flush=True)
    return not errors


def grams(title, variant):
    """Estimated weight with packaging, from size and kind of product."""
    size = re.search(r"(\d{2,3})\s*(?:cm)?\s*[*x\u00d7X]\s*(\d{2,3})", variant)
    area = int(size.group(1)) * int(size.group(2)) / 10000 if size else None
    if "\u6bef" in title and "\u6302\u6bef" not in title:             # flannel blankets, some with 24 pens
        return (area or 1.5) * 240 + 50 + (150 if "\u753b\u7b14" in variant else 0)
    if "\u6302\u6bef" in title:                                       # wall tapestry
        return (area or 2) * 110 + 80
    if "\u6795" in title:                                             # latex pillow, weight in its name
        g = re.search(r"(\d{3,4})\s*g", variant)
        return (int(g.group(1)) if g else 850) * (2 if "\u4e00\u5bf9" in variant else 1) + 200
    if "\u53a8\u623f" in title:                                       # two kitchen towels
        return 130
    if "\u5dfe" in title:                                             # towels
        return (area or 0.3) * (400 if "400GSM" in title or "\u7eaf\u68c9" in title else 260) + 40
    if "\u9999" in title:                                             # perfume and body mist in glass
        ml = re.search(r"(\d+)\s*ml", variant, re.I)
        return (int(ml.group(1)) if ml else 50) * 2.2 + 110
    if "\u9b54\u672f\u8d34\u4eff\u7ed2" in title:                     # velcro patches
        return 20
    if "\u80cc\u5305" in title and "\u5916\u51fa\u5305" in title:     # pet carrier bag
        return 600
    if "\u6218\u672f\u80cc\u5305" in title:                           # dog backpack
        return 300
    if re.search("\u96e8\u8863|\u72d7\u8863|\u72d7\u72d7\u8863\u670d|\u5ba0\u7269\u8863\u670d|\u5ba0\u7269\u670d\u88c5", title):
        return 280
    if re.search("\u9632\u6652|\u5916\u5957", title):                 # kids' sun jackets
        return 200
    if re.search("\u7761\u88d9|\u7761\u88e4|\u88e4", title):
        return 280
    if re.search("\u9879\u5708|\u8116\u5708|\u9888\u5708", title):
        return 200 if re.search("\u7275\u5f15\u7ef3|\u6218\u672f", variant + title) else 80
    if re.search("\u7275\u5f15|\u80f8\u80cc", title):                 # harness and lead
        return 250 if re.search("\u5927\u72d7|\u5927\u578b|\u5957\u88c5", title) else 150
    return None


def prepare(shop):
    cups = [p for p in everything(shop, "tag:'Authentic Brands'") if "\u7279\u767e\u60e0" in p["title"]]
    done = sum(run(shop, REMOVE, {"id": p["id"], "t": ["Authentic Brands"]}) for p in cups)
    print(f"Tupperware: Authentic Brands tag removed from {done}", flush=True)
    weighed = 0
    for p in everything(shop, f"tag:{BATCH} status:draft"):
        if p["id"] in HOLD:
            run(shop, ADD, {"id": p["id"], "t": ["check-authentic"]})
            continue
        add, remove = RETAG.get(p["id"], ([], []))
        if add:
            run(shop, ADD, {"id": p["id"], "t": add})
            run(shop, REMOVE, {"id": p["id"], "t": remove})
        rows, missing = [], False
        for v in p["variants"]["nodes"]:
            if (v["inventoryItem"]["measurement"]["weight"]["value"] or 0) >= 0.02:
                continue
            g = grams(p["title"], v["title"])
            if not g:
                missing = True
                continue
            rows.append({"id": v["id"], "inventoryItem": {"measurement": {"weight": {
                "unit": "KILOGRAMS", "value": max(0.02, round(g / 10) / 100)}}}})
        if missing:
            print("  no weight estimate:", p["id"], p["title"], flush=True)
            run(shop, ADD, {"id": p["id"], "t": ["needs-weight"]})
        if rows and run(shop, WEIGHTS, {"id": p["id"], "v": rows}):
            run(shop, ADD, {"id": p["id"], "t": ["weight-estimated"]})
            weighed += 1
    print(f"Weights estimated on {weighed} products", flush=True)


def in_english(p):
    if CHINESE.search(p["title"]) and not any(t["key"] == "title" for t in p["translations"]):
        return False
    return all(x["translations"] or not CHINESE.search(x["name"]) for o in p["options"] for x in [o] + o["optionValues"])


def publish(shop):
    live, waiting = 0, []
    for p in everything(shop, f"tag:{BATCH} status:draft"):
        if p["id"] in HOLD or "check-authentic" in p["tags"] or "needs-weight" in p["tags"]:
            continue
        if not in_english(p):
            waiting.append(p["id"])
            continue
        if run(shop, PUBLISH, {"id": p["id"], "i": [{"publicationId": ONLINE_STORE}]}) and run(shop, ACTIVE, {"id": p["id"]}):
            live += 1
    print(f"Published {live}; still not fully in English: {waiting}", flush=True)
