"""Category tagging for imported products.

Same method as the store's original tagging script (tag_products.py):
gpt-4o-mini, temperature 0, the store's category list, and exactly two
English tags back: "<Main category>, <Subcategory>".

Differences from the original:
- Pets is added as a main category (it has its own collection, tag "Pets").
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
    "Baby Clothes": ["Bodysuits", "Sets", "Outerwear", "Rompers & Onesies", "Sleepwear", "Shoes & Accessories"],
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
{categories}"""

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


def categorize(title, description="", client=None):
    """Return the two tags for a product, or [FALLBACK_TAG] if the AI can't
    give an answer that is on the list."""
    client = client or OpenAI(api_key=os.environ["OPENAI_API_KEY"])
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
