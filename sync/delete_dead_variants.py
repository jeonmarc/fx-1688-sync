"""Delete the dead variants listed in data/dead_variants.jsonl from Shopify.

A dead variant is one whose 1688 option no longer exists, so Dianxiaomi
can't link it and an order for it couldn't be placed. The list comes from
the Dianxiaomi check of 29 Dec 2026: 780 products, 7,455 variants.

MODE=check (the default) looks every variant up and reports what would be
deleted, changing nothing. MODE=delete deletes them.

Safety rules:
- a variant that no longer exists is skipped;
- a variant that now sits on a product not listed for it is skipped;
- a product is never left without variants: if all of its variants are on
  the list, that product is skipped and reported.
Only counts are printed, so the run log shows no product details.
"""
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from shopify_api import Shopify  # noqa: E402

LIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "dead_variants.jsonl")
MODE = os.environ.get("MODE", "check").strip().lower()
GID_V = "gid://shopify/ProductVariant/"
GID_P = "gid://shopify/Product/"

LOOKUP = """query($ids: [ID!]!) {
  nodes(ids: $ids) { ... on ProductVariant { id product { id variantsCount { count } } } }
}"""


def summary(lines):
    text = "\n".join(lines)
    print(text)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text.replace("\n", "  \n") + "\n")


def main():
    entries = [json.loads(line) for line in open(LIST, encoding="utf-8") if line.strip()]
    allowed = {}
    for e in entries:
        for v in e["dead"]:
            allowed[v] = set(e["products"])
    shop = Shopify()
    print(f"Mode: {MODE}. Listed: {len(entries)} products, {len(allowed)} variants.")

    found, counts = defaultdict(list), {}
    missing = wrong_product = 0
    ids = list(allowed)
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        nodes = shop.graphql(LOOKUP, {"ids": [GID_V + v for v in chunk]})["nodes"]
        for vid, node in zip(chunk, nodes):
            if not node or not node.get("product"):
                missing += 1
                continue
            pid = node["product"]["id"].rsplit("/", 1)[1]
            if pid not in allowed[vid]:
                wrong_product += 1
                continue
            found[pid].append(vid)
            counts[pid] = node["product"]["variantsCount"]["count"]
    whole = [p for p, vs in found.items() if len(vs) >= counts[p]]
    for p in whole:
        del found[p]
    planned = sum(len(vs) for vs in found.values())

    report = [
        f"**Dead variants ({MODE})**",
        f"Still on Shopify and ready to delete: {planned} variants on {len(found)} products",
        f"Already gone: {missing}",
        f"Skipped, now on another product: {wrong_product}",
        f"Skipped, would empty the product: {len(whole)} products",
    ]
    if MODE != "delete":
        summary(report + ["Nothing was changed (check mode)."])
        return

    deleted, failed = 0, []
    items = list(found.items())
    for i in range(0, len(items), 10):
        batch = items[i:i + 10]
        decl, parts, variables = [], [], {}
        for j, (pid, vs) in enumerate(batch):
            decl.append(f"$p{j}: ID!, $v{j}: [ID!]!")
            parts.append(f"d{j}: productVariantsBulkDelete(productId: $p{j}, variantsIds: $v{j}) "
                         "{ product { id } userErrors { field message } }")
            variables[f"p{j}"] = GID_P + pid
            variables[f"v{j}"] = [GID_V + v for v in vs]
        query = "mutation(" + ", ".join(decl) + ") { " + " ".join(parts) + " }"
        try:
            data = shop.graphql(query, variables)
        except Exception as e:  # keep going; the run reports what failed
            failed += [(pid, str(e)[:120]) for pid, _ in batch]
            continue
        for j, (pid, vs) in enumerate(batch):
            errors = data[f"d{j}"]["userErrors"]
            if errors:
                failed.append((pid, errors[0]["message"]))
            else:
                deleted += len(vs)
        if (i // 10) % 10 == 9:
            print(f"... {i + len(batch)} of {len(items)} products done, {deleted} variants deleted")

    report += [f"Deleted: {deleted} variants", f"Products with an error: {len(failed)}"]
    report += [f"- {pid}: {msg}" for pid, msg in failed[:20]]
    summary(report)
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
