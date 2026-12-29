"""Bigger test: check many 1688 products at once through the proxy, and
report how many got through, how fast, and how much data they used."""
import gzip
import json
import os
import statistics
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.getcwd())
from one_six_eight_eight import fetch, parsers  # noqa: E402

raw = os.environ.get("PRODUCTS", "").strip()
if not raw:
    with open("sync/test_ids.txt", encoding="utf-8") as f:
        raw = f.read()
ids = [p.strip() for p in raw.replace("\n", ",").split(",") if p.strip()]
workers = int(os.environ.get("WORKERS", "10") or "10")

lock = threading.Lock()
stats = {"page_loads": 0, "check_pages": 0, "http_blocks": 0, "kb_compressed": 0.0}
original_get_page = fetch._get_page


def counting_get_page(url, label, counted=False):
    """Count every product page load, check page and its compressed size."""
    try:
        text, final, status = original_get_page(url, label, counted)
    except fetch.OneSixEightEightBlocked:
        with lock:
            stats["page_loads"] += 1
            stats["http_blocks"] += 1
        raise
    with lock:
        stats["page_loads"] += 1
        stats["kb_compressed"] += len(gzip.compress((text or "").encode("utf-8"))) / 1024
        if fetch.is_check_page(text):
            stats["check_pages"] += 1
    return text, final, status


fetch._get_page = counting_get_page


def check(pid):
    start = time.time()
    try:
        record = parsers.parse_product(fetch.fetch_product_page(pid), pid) or {}
        skus = record.get("skus") or []
        package_g = (record.get("package") or {}).get("weight_g")
        no_weight = sum(1 for s in skus if not s.get("weight_g"))
        return {"id": pid, "result": "ok", "seconds": time.time() - start, "variants": len(skus),
                "per_variant_price": record.get("is_priced_per_variant"),
                "missing_price": sum(1 for s in skus if s.get("price") is None),
                "variants_without_weight": no_weight, "package_weight_g": package_g,
                "skus": [{k: s.get(k) for k in ("id", "options", "price", "stock", "weight_g")} for s in skus]}
    except fetch.OneSixEightEightNotFound as e:
        return {"id": pid, "result": "not_found", "seconds": time.time() - start, "why": str(e)[:120]}
    except fetch.OneSixEightEightBlocked as e:
        return {"id": pid, "result": "blocked", "seconds": time.time() - start, "why": str(e)[:120]}
    except Exception as e:
        return {"id": pid, "result": "error", "seconds": time.time() - start, "why": repr(e)[:160]}


t0 = time.time()
with ThreadPoolExecutor(max_workers=workers) as pool:
    results = list(pool.map(check, ids))
wall = time.time() - t0

counts = {}
for r in results:
    counts[r["result"]] = counts.get(r["result"], 0) + 1
ok = [r for r in results if r["result"] == "ok"]
secs = [r["seconds"] for r in ok]
loads = max(stats["page_loads"], 1)
kb_per_page = stats["kb_compressed"] / max(loads - stats["http_blocks"], 1)

print(f"Products: {len(ids)} | workers: {workers} | total time: {wall:.0f}s "
      f"| {len(ids) / wall * 60:.0f} products per minute")
print("Results:", json.dumps(counts))
if secs:
    print(f"Time per product (ok): median {statistics.median(secs):.1f}s, max {max(secs):.1f}s")
print(f"Page loads: {stats['page_loads']} (check pages {stats['check_pages']}, "
      f"HTTP blocks {stats['http_blocks']}) | about {kb_per_page:.0f} KB compressed per page")
print(f"Estimate for 30,000 products: {30000 * kb_per_page * loads / len(ids) / 1024 / 1024:.2f} GB "
      f"and {30000 / max(len(ids) / wall, 1e-9) / 60:.0f} minutes at this speed")
print("Variants checked:", sum(r["variants"] for r in ok),
      "| priced by quantity tiers instead of per variant:", sum(1 for r in ok if r["per_variant_price"] is False),
      "| variants with no price:", sum(r["missing_price"] for r in ok))
every_variant = sum(1 for r in ok if r["variants"] and r["variants_without_weight"] == 0)
package_only = sum(1 for r in ok if (r["variants_without_weight"] or not r["variants"]) and r["package_weight_g"])
no_weight = sum(1 for r in ok if (r["variants_without_weight"] or not r["variants"]) and not r["package_weight_g"])
print(f"Weight: every variant has its own weight: {every_variant} | only the product's package weight: "
      f"{package_only} | no weight at all (the importer would skip these): {no_weight}")
print(f"Proxy data: about {stats['kb_compressed'] / max(len(ids), 1):.0f} KB compressed per product tried, "
      f"check pages included")
for r in results:
    if r["result"] != "ok":
        print(f"  {r['id']}: {r['result']} after {r['seconds']:.1f}s - {r.get('why', '')}")

os.makedirs("results", exist_ok=True)
with open("results/bulk.json", "w", encoding="utf-8") as f:
    json.dump(results, f, ensure_ascii=False, indent=1)
