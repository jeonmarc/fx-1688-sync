"""Give every product that has no department tag its two category tags.

Uses the same AI tagger as the importer (sync/tagging.py): gpt-4o-mini reads
the Chinese title (and any description text) and answers
"<Department>, <Subcategory>" from the store's list; both are added as tags,
so the product shows up in that department's collection. Existing tags are
kept. An answer that isn't on the list twice gets the tag "needs-category".

MODE=check (default): tags the first 30 products in memory and prints what it
would add. Nothing changes on Shopify.
MODE=tag: tags all of them.

Settings: SHOPIFY_SHOP, SHOPIFY_CLIENT_ID, SHOPIFY_CLIENT_SECRET,
OPENAI_API_KEY, WORKERS (AI calls at once, default 3), LIMIT (optional cap).
"""
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shopify_api import Shopify  # noqa: E402
import tagging  # noqa: E402

MODE = (os.environ.get("MODE") or "check").strip().lower()
WORKERS = int((os.environ.get("WORKERS") or "3").strip())
LIMIT = int((os.environ.get("LIMIT") or "0").strip() or 0)

DEPARTMENTS = list(tagging.CATEGORIES) + ["Authentic Brands", "Baby Clothes"]
SEARCH = " ".join("-tag:'" + d.replace("'", "\\'") + "'" for d in DEPARTMENTS)

LIST = """query($q: String!, $after: String) {
  products(first: 250, after: $after, query: $q) {
    nodes { id title description(truncateAt: 500) }
    pageInfo { hasNextPage endCursor }
  }
}"""


def summary(lines):
    text = "\n".join(lines)
    print(text, flush=True)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text.replace("\n", "  \n") + "\n")


def openai_limits():
    """Print the account's OpenAI speed limits, so a slow account is obvious."""
    try:
        raw = tagging.shared_client().chat.completions.with_raw_response.create(
            model=tagging.MODEL, messages=[{"role": "user", "content": "Say OK"}], max_tokens=2)
        h = raw.headers
        rpm, tpm = h.get("x-ratelimit-limit-requests"), h.get("x-ratelimit-limit-tokens")
        print(f"OpenAI limits: {rpm} requests/min, {tpm} tokens/min", flush=True)
        return int(rpm) if rpm and str(rpm).isdigit() else None
    except Exception as e:
        print(f"Could not read OpenAI limits: {str(e)[:200]}", flush=True)
        return None


def tag_one(product):
    try:
        return product, tagging.categorize(product["title"] or "", product.get("description") or ""), None
    except Exception as e:
        return product, None, str(e)[:150]


def main():
    shop = Shopify()
    products, after = [], None
    while True:
        page = shop.graphql(LIST, {"q": SEARCH, "after": after})["products"]
        products += page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        after = page["pageInfo"]["endCursor"]
    print(f"Products with no department tag: {len(products)}", flush=True)
    if LIMIT:
        products = products[:LIMIT]

    rpm = openai_limits()
    workers = WORKERS
    if rpm is not None and rpm < 60:
        workers = 1
    if MODE != "tag":
        sample = products[:30]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(tag_one, sample))
        lines = [f"**Check: {len(products)} products have no department tag.** Sample of what would be added:"]
        for product, tags, error in results:
            lines.append(f"- {product['title'][:45]} -> {' / '.join(tags) if tags else 'error: ' + error}")
        lines.append("Nothing was changed (check mode).")
        summary(lines)
        return

    counts, errors, written = Counter(), 0, 0
    started = time.time()
    for i in range(0, len(products), 100):
        chunk = products[i:i + 100]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(tag_one, chunk))
        done = [(p, t) for p, t, e in results if t]
        errors += sum(1 for _, t, _ in results if not t)
        for j in range(0, len(done), 25):
            part = done[j:j + 25]
            decl = ", ".join(f"$i{k}: ID!, $t{k}: [String!]!" for k in range(len(part)))
            body = " ".join(f"a{k}: tagsAdd(id: $i{k}, tags: $t{k}) {{ userErrors {{ message }} }}"
                            for k in range(len(part)))
            variables = {}
            for k, (p, t) in enumerate(part):
                variables[f"i{k}"], variables[f"t{k}"] = p["id"], t
            data = shop.graphql(f"mutation({decl}) {{ {body} }}", variables)
            for k, (p, t) in enumerate(part):
                if data[f"a{k}"]["userErrors"]:
                    errors += 1
                else:
                    written += 1
                    counts[t[0]] += 1
        minutes = (time.time() - started) / 60
        print(f"... {i + len(chunk)} of {len(products)} done, {written} tagged, {errors} errors, "
              f"{minutes:.1f} min", flush=True)

    lines = [f"**Tagged {written} of {len(products)} products** ({errors} errors)"]
    lines += [f"- {dept}: {n}" for dept, n in counts.most_common()]
    summary(lines)


if __name__ == "__main__":
    main()
