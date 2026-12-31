"""Category tagging for imported products.

Same method as the store's original tagging script (tag_products.py):
gpt-4o-mini, temperature 0, the store's category list, and exactly two
English tags back: "<Main category>, <Subcategory>".

Differences from the original:
- Pets is added as a main category (it has its own collection, tag "Pets").
- "Baby Clothes" is now "Babies" and covers every baby product (feeding,
  diapers, bath, toys, strollers, nursery), not only clothes. Its collection
  picks products by the tag "Babies".
- Two short rules after the list send baby and pet products to Babies and
  Pets instead of Home & Living or Kids' Fashion.
- Every answer is checked against the list. An answer that isn't on it is
  asked again once; if it's still not on it, the product gets the tag
  "needs-category" so it can be sorted by hand.
- The API key comes from the OPENAI_API_KEY environment variable (a GitHub
  secret), never from this file.
"""
import os
import re

from openai import OpenAI

MODEL = "gpt-4o-mini"
FALLBACK_TAG = "needs-category"

# Main category -> subcategories. The main category names match the store's
# collections, which pick their products by these exact tags.
CATEGORIES = {
    "Women's Fashion": ["Dresses", "Tops & Shirts", "Pants & Jeans", "Skirts", "Abayas & Modest",
                        "Jackets & Coats", "Knitwear", "Shorts", "Jumpsuits & Rompers", "Swimwear"],
    "Men's Fashion": ["Shirts", "T-Shirts", "Pants & Jeans", "Jackets & Coats", "Suits", "Knitwear",
                      "Shorts", "Hoodies & Sweatshirts", "Swimwear"],
    "Kids' Fashion": ["Girls", "Boys", "Tops & T-Shirts", "Pants & Shorts", "Dresses & Skirts", "Sets"],
    "Babies": ["Bodysuits", "Sets", "Outerwear", "Rompers & Onesies", "Sleepwear", "Shoes & Accessories",
               "Feeding & Bottles", "Diapers & Changing", "Bath & Care", "Toys & Teethers",
               "Strollers & Carriers", "Nursery & Bedding", "Health & Safety"],
    "Shoes & Bags": ["Sneakers", "Heels", "Sandals", "Boots", "Handbags", "Backpacks", "Flats & Loafers",
                     "Wallets & Purses", "Luggage & Travel"],
    "Jewellery & Accessories": ["Necklaces", "Rings", "Bracelets", "Earrings", "Watches", "Scarves & Hats",
                                "Sunglasses", "Belts", "Hair Accessories"],
    "Underwear & Sleepwear": ["Underwear", "Bras", "Pajamas", "Robes", "Socks & Hosiery", "Shapewear", "Loungewear"],
    "Sports & Outdoor": ["Activewear", "Equipment", "Camping", "Yoga & Pilates", "Cycling", "Gym Accessories"],
    "Home & Living": ["Kitchen", "Decor", "Bedding", "Storage", "Bath", "Furniture", "Lighting", "Rugs"],
    "Mobile Accessories": ["Cases", "Chargers & Cables", "Headphones", "Screen Protectors", "Power Banks",
                           "Stands & Mounts"],
    "Beauty": ["Skincare", "Makeup", "Hair Care", "Bath & Body", "Tools & Brushes", "Men's Grooming"],
    "Perfume": ["Women", "Men", "Unisex", "Gift Sets", "Body Mists", "Oud & Attar"],
    "Stationery": ["Notebooks", "Pens", "School Supplies", "Planners & Calendars", "Art Supplies", "Desk Accessories"],
    "Pets": ["Leashes & Harnesses", "Collars & Tags", "Pet Clothes", "Toys", "Beds & Houses", "Bowls & Feeders",
             "Grooming", "Carriers & Travel", "Health & Safety"],
}

CATEGORIES_MAP = "\n".join(f"    - {main}: {', '.join(subs)}" for main, subs in CATEGORIES.items())

PROMPT = """The product title and description are in Chinese. Understand the product, then categorize it strictly using the options from the list below. Return ONLY the two English tags separated by a comma, nothing else (e.g., Women's Fashion, Dresses).

Product Title: {title}
Product Description: {description}

Categories List:
{categories}

Rules:
- Anything made for babies and infants (about 0-3 years) goes under Babies, not under Home & Living or Kids' Fashion: baby clothes, bottles, baby food bowls and containers, pacifiers, diapers, baby bath items, teethers and rattles, strollers and carriers, cribs and crib storage, baby bedding.
- Anything made for pets goes under Pets."""

RETRY_NOTE = ("\n\nYour previous answer was not on the list. Use exactly one main category "
              "and one of ITS subcategories, spelled exactly as listed.")


def check(answer):
    """'Main, Sub' -> [main, sub] if both are on the list and match, else None."""
    parts = [p.strip().strip(".").strip() for p in re.split(r",", answer or "") if p.strip()]
    if len(parts) != 2:
        return None
    main, sub = parts
    if main in CATEGORIES and sub in CATEGORIES[main]:
        return [main, sub]
    return None


_CLIENT = None


def shared_client():
    """One OpenAI client for the whole run. It waits and retries by itself when
    OpenAI says the account is going too fast (HTTP 429)."""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = OpenAI(api_key=os.environ["OPENAI_API_KEY"], max_retries=8, timeout=60)
    return _CLIENT


def categorize(title, description="", client=None):
    """Return the two tags for a product, or [FALLBACK_TAG] if the AI can't
    give an answer that is on the list."""
    client = client or shared_client()
    prompt = PROMPT.format(title=title, description=(description or "")[:500], categories=CATEGORIES_MAP)
    for attempt in range(2):
        response = client.chat.completions.create(
            model=MODEL,
            messages=[{"role": "user", "content": prompt + (RETRY_NOTE if attempt else "")}],
            temperature=0,
        )
        tags = check(response.choices[0].message.content.strip())
        if tags:
            return tags
    return [FALLBACK_TAG]
