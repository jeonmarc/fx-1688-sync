"""Test: look up a few 1688 products through the local scraper and print
their variant prices and stock, so they can be checked against 1688."""
import json
import os
import time
import urllib.error
import urllib.request

BASE = "http://localhost:8000/products/details?product="
ids = [p.strip() for p in os.environ.get("PRODUCTS", "").split(",") if p.strip()]
os.makedirs("results", exist_ok=True)

for pid in ids:
    start = time.time()
    try:
        with urllib.request.urlopen(BASE + pid, timeout=300) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:400]
        print(f"== {pid}: HTTP {e.code} after {time.time() - start:.1f}s")
        print("   " + body.replace("\n", " "))
        continue
    except Exception as e:
        print(f"== {pid}: failed after {time.time() - start:.1f}s: {e!r}")
        continue

    if "skus" not in data and isinstance(data.get("data"), dict):
        data = data["data"]
    skus = data.get("skus") or []
    title = str(data.get("title") or "")[:50]
    print(f"== {pid}: OK in {time.time() - start:.1f}s | {title} | {len(skus)} variants"
          f" | priced per variant: {data.get('is_priced_per_variant')} | total stock: {data.get('stock')}")
    if data.get("price_tiers"):
        print("   price tiers:", json.dumps(data.get("price_tiers"), ensure_ascii=False))
    for s in skus[:12]:
        opts = " / ".join(str(o.get("value") if isinstance(o, dict) else o) for o in (s.get("options") or []))
        print(f"   sku {s.get('id')} | {opts} | price {s.get('price')} | stock {s.get('stock')}")
    with open(f"results/{pid}.json", "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
