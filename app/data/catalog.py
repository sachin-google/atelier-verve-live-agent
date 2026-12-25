"""Strictly synthetic Atelier Verve apparel catalog and demo loyalty profiles.

All brand names, textile mills, SKUs, prices, stock counts, and demo client
profiles are entirely fictional and created solely for demonstration and
evaluation. No real customer data or third-party luxury brand names are used.
"""

from __future__ import annotations

from typing import Any

SYNTHETIC_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "blazer-01",
        "name": "Sartoria Unstructured Cashmere Blazer",
        "category": "tailoring",
        "color": "Midnight Navy",
        "price_usd": 1280,
        "fabric": "85% Valdora Mill Virgin Wool, 15% Combed Highland Cashmere",
        "fit": "Tailored Slim",
        "seasons": ["autumn", "winter", "spring", "all-season"],
        "occasions": [
            "business",
            "smart-casual",
            "evening dinner",
            "cocktail",
            "travel",
        ],
        "inventory": {"S": 3, "M": 6, "L": 4, "XL": 2},
        "availability_note": "In Stock (Atelier Verve Flagship & Online Vault)",
        "image": "/frontend/assets/product_navy_blazer.jpg",
        "care": "Specialist dry clean only; rest on a wide cedar hanger.",
        "styling_note": (
            "Pairs effortlessly with the Warm Sand Taupe Pleated Trousers and "
            "Alabaster Silk-Cashmere Crewneck for boardroom-to-dinner versatility."
        ),
        "pairs_with": ["knit-02", "trouser-03", "loafer-04", "shirt-07"],
    },
    {
        "id": "knit-02",
        "name": "Alabaster Silk-Cashmere Crewneck & Chrono",
        "category": "knitwear",
        "color": "Warm Ivory Alabaster",
        "price_usd": 640,
        "fabric": "70% Combed Cashmere, 30% Mulberry Silk (18-Gauge, Kestrel Looms)",
        "fit": "Classic Tailored",
        "seasons": ["autumn", "winter", "spring"],
        "occasions": ["smart-casual", "evening dinner", "travel", "weekend"],
        "inventory": {"S": 2, "M": 4, "L": 3, "XL": 1},
        "availability_note": "In Stock (Low stock in XL)",
        "image": "/frontend/assets/product_silk_knit.jpg",
        "care": "Hand wash cold or specialist dry clean; dry flat.",
        "styling_note": (
            "Featherweight breathable layer designed to sit smoothly beneath "
            "unstructured tailoring or the camel overcoat without adding bulk."
        ),
        "pairs_with": ["blazer-01", "trouser-03", "coat-06", "loafer-04"],
    },
    {
        "id": "trouser-03",
        "name": "Single-Pleat Wool-Linen Sartorial Trousers",
        "category": "trousers",
        "color": "Warm Sand Taupe",
        "price_usd": 490,
        "fabric": "60% Super 130s Tropical Wool, 40% River-Retted Linen (Lanificio Orso)",
        "fit": "High-Rise Tapered",
        "seasons": ["spring", "summer", "autumn", "all-season"],
        "occasions": [
            "business",
            "smart-casual",
            "evening dinner",
            "resort",
            "travel",
        ],
        "inventory": {"30": 3, "32": 7, "34": 5, "36": 2},
        "availability_note": "In Stock (Complimentary hemming included)",
        "image": "/frontend/assets/product_tailored_trousers.jpg",
        "care": "Dry clean; steam lightly between wears.",
        "styling_note": (
            "High-rise single-pleat drape with natural crease recovery. "
            "Anchors navy, olive, ivory, and camel palettes cleanly."
        ),
        "pairs_with": ["blazer-01", "knit-02", "shirt-05", "shirt-07", "loafer-04"],
    },
    {
        "id": "loafer-04",
        "name": "Hand-Welted Espresso Suede Loafers & Weekender",
        "category": "footwear",
        "color": "Espresso & Cognac",
        "price_usd": 860,
        "fabric": "Water-Repellent Calf Suede & Full-Grain Vegetable-Tanned Leather",
        "fit": "True to Size (EU)",
        "seasons": ["spring", "summer", "autumn", "all-season"],
        "occasions": ["smart-casual", "travel", "resort", "evening dinner", "business"],
        "inventory": {"41": 2, "42": 5, "43": 4, "44": 0},
        "availability_note": "In Stock (EU 44 currently on backorder)",
        "image": "/frontend/assets/product_suede_loafers.jpg",
        "care": "Brush with a soft crepe suede brush; store with cedar shoe trees.",
        "styling_note": (
            "Unlined flex-welted construction for zero break-in comfort, paired "
            "with a matching cabin-sized leather weekender for effortless departures."
        ),
        "pairs_with": ["blazer-01", "trouser-03", "shirt-05", "accessory-10"],
    },
    {
        "id": "shirt-05",
        "name": "Coastal Olive Linen Safari Overshirt",
        "category": "casual",
        "color": "Muted Olive Sage",
        "price_usd": 420,
        "fabric": "100% Organic Heavyweight Linen (Tessitura Bellini), Natural Horn Buttons",
        "fit": "Relaxed Architectural",
        "seasons": ["spring", "summer"],
        "occasions": ["resort", "weekend", "travel", "smart-casual"],
        "inventory": {"S": 4, "M": 6, "L": 5, "XL": 3},
        "availability_note": "In Stock",
        "image": "/frontend/assets/product_linen_overshirt.jpg",
        "care": "Gentle cool wash or dry clean; press while slightly damp.",
        "styling_note": (
            "Relaxed architectural silhouette ideal for warm coastal evenings, "
            "layered over a crisp white shirt or worn solo with sand taupe trousers."
        ),
        "pairs_with": ["trouser-03", "loafer-04", "shirt-07", "accessory-10"],
    },
    {
        "id": "coat-06",
        "name": "Double-Faced Camel Cashmere Overcoat",
        "category": "outerwear",
        "color": "Warm Camel",
        "price_usd": 2150,
        "fabric": "100% Double-Faced Pure Cashmere (Valdora Mill) with Silk Pocket Square",
        "fit": "Structured Over-Tailoring",
        "seasons": ["autumn", "winter"],
        "occasions": ["winter formal", "business", "evening dinner", "travel", "gala"],
        "inventory": {"S": 1, "M": 3, "L": 2, "XL": 1},
        "availability_note": "Limited Atelier Edition",
        "image": "/frontend/assets/product_cashmere_overcoat.jpg",
        "care": "Specialist cashmere dry clean; store in breathable cotton garment bag.",
        "styling_note": (
            "Hand-finished pick stitching with a removable belted waist, cut to "
            "glide cleanly over a blazer, dinner jacket, or fine-gauge crewneck."
        ),
        "pairs_with": ["knit-02", "blazer-01", "boot-09", "accessory-10"],
    },
    {
        "id": "shirt-07",
        "name": "Two-Ply Cotton Poplin Spread-Collar Shirt",
        "category": "shirting",
        "color": "Optic White",
        "price_usd": 320,
        "fabric": "100% Long-Staple 120/2 Cotton Poplin (Tessitura Bellini), Mother-of-Pearl Buttons",
        "fit": "Tailored Slim",
        "seasons": ["spring", "summer", "autumn", "winter", "all-season"],
        "occasions": [
            "business",
            "black-tie",
            "gala",
            "wedding",
            "evening dinner",
            "smart-casual",
        ],
        "inventory": {"S": 5, "M": 8, "L": 6, "XL": 4},
        "availability_note": "In Stock",
        "image": "/frontend/assets/product_poplin_shirt.jpg",
        "care": "Cold machine wash gentle or launder; warm iron.",
        "styling_note": (
            "A foundational wardrobe anchor with a crisp single-needle finish; "
            "frames both the Midnight Navy Blazer and the Obsidian Dinner Jacket."
        ),
        "pairs_with": ["blazer-01", "tuxedo-08", "trouser-03", "shirt-05"],
    },
    {
        "id": "tuxedo-08",
        "name": "Peak-Lapel Barathea Evening Dinner Jacket",
        "category": "evening",
        "color": "Obsidian Black",
        "price_usd": 1680,
        "fabric": "100% Super 150s Wool Barathea (Lanificio Orso) with Satin-Silk Peak Lapels",
        "fit": "Sculpted Tailored",
        "seasons": ["autumn", "winter", "spring", "all-season"],
        "occasions": ["black-tie", "gala", "wedding", "cocktail", "evening dinner"],
        "inventory": {"S": 2, "M": 4, "L": 3, "XL": 0},
        "availability_note": "In Stock (XL sold out; made-to-order upon inquiry)",
        "image": "/frontend/assets/product_dinner_jacket.jpg",
        "care": "Specialist dry clean only; avoid direct pressing on satin lapels.",
        "styling_note": (
            "Sharp satin-silk peak lapels and a crisp linen pocket square make "
            "this the centerpiece for black-tie galas, formal weddings, and opera nights."
        ),
        "pairs_with": ["shirt-07", "coat-06", "boot-09", "accessory-10"],
    },
    {
        "id": "boot-09",
        "name": "Hand-Welted Calfskin Chelsea Boots",
        "category": "footwear",
        "color": "Dark Chestnut",
        "price_usd": 740,
        "fabric": "Full-Grain Burnished Box Calfskin, Storm-Welted Leather & Rubber Sole",
        "fit": "True to Size (EU)",
        "seasons": ["autumn", "winter", "spring"],
        "occasions": [
            "winter formal",
            "business",
            "evening dinner",
            "smart-casual",
            "travel",
        ],
        "inventory": {"41": 3, "42": 4, "43": 5, "44": 3},
        "availability_note": "In Stock",
        "image": "/frontend/assets/product_chelsea_boots.jpg",
        "care": "Condition periodically with neutral cream polish; use cedar trees.",
        "styling_note": (
            "Sleek almond-toe silhouette with weather-ready welting. Ideal for "
            "cold-weather evenings under the Camel Overcoat or tailored trousers."
        ),
        "pairs_with": ["coat-06", "blazer-01", "trouser-03", "accessory-10"],
    },
    {
        "id": "accessory-10",
        "name": "Brushed Cashmere-Silk Scarf & Woven Belt Set",
        "category": "accessories",
        "color": "Slate Charcoal & Cognac",
        "price_usd": 290,
        "fabric": "75% Cashmere, 25% Silk Scarf (Kestrel Looms) + Woven Calfskin Belt, Brushed Brass",
        "fit": "Adjustable (One Size / Belt 30-38)",
        "seasons": ["autumn", "winter", "spring", "all-season"],
        "occasions": [
            "business",
            "smart-casual",
            "winter formal",
            "travel",
            "gift",
            "evening dinner",
        ],
        "inventory": {"One Size": 9},
        "availability_note": "In Stock",
        "image": "/frontend/assets/product_silk_scarf_set.jpg",
        "care": "Dry clean scarf; wipe leather belt with a dry soft cloth.",
        "styling_note": (
            "Finishing-touch pairing that ties together slate/navy outerwear with "
            "warm cognac and espresso leather footwear."
        ),
        "pairs_with": ["coat-06", "blazer-01", "boot-09", "loafer-04", "trouser-03"],
    },
)

DEMO_CLIENT_PROFILES: dict[str, dict[str, Any]] = {
    "client-alex": {
        "client_id": "client-alex",
        "display_label": "Alex (Demo • Gold VIP)",
        "loyalty_tier": "Gold",
        "points_balance": 4200,
        "standard_promo_code": "VERVE-GOLD15",
        "standard_discount_percent": 15,
        "max_eligible_discount_percent": 25,
        "complimentary_alterations": True,
        "seed_preferences": [
            "Prefers size L in jackets/knitwear, 34 in trousers, and EU 43 in footwear.",
            "Favors quiet-luxury navy, ivory, and charcoal palettes; avoids loud prints.",
        ],
    },
    "client-maya": {
        "client_id": "client-maya",
        "display_label": "Maya (Demo • Atelier Patron)",
        "loyalty_tier": "Patron",
        "points_balance": 9800,
        "standard_promo_code": "VERVE-VIP20",
        "standard_discount_percent": 20,
        "max_eligible_discount_percent": 30,
        "complimentary_alterations": True,
        "seed_preferences": [
            "Shopping for refined travel and coastal resort pieces in size M and EU 42.",
            "Prefers breathable natural fibers like linen, silk, and lightweight wool.",
        ],
    },
}

_CATALOG_BY_ID: dict[str, dict[str, Any]] = {
    item["id"]: item for item in SYNTHETIC_CATALOG
}


def get_seed_garment(product_id: str) -> dict[str, Any] | None:
    """Returns a copy of a synthetic catalog entry by ID, or ``None``."""
    item = _CATALOG_BY_ID.get(product_id)
    if item is None:
        return None
    copy = dict(item)
    copy["inventory"] = dict(item["inventory"])
    return copy


def get_seed_loyalty_profile(client_id: str) -> dict[str, Any]:
    """Returns a synthetic loyalty profile for a demo handle or guest client."""
    if client_id in DEMO_CLIENT_PROFILES:
        profile = dict(DEMO_CLIENT_PROFILES[client_id])
        profile["seed_preferences"] = list(profile["seed_preferences"])
        return profile
    return {
        "client_id": client_id,
        "display_label": f"Guest ({client_id})",
        "loyalty_tier": "Member",
        "points_balance": 500,
        "standard_promo_code": "VERVE-WELCOME10",
        "standard_discount_percent": 10,
        "max_eligible_discount_percent": 20,
        "complimentary_alterations": True,
        "seed_preferences": [],
    }


def build_garment_embedding_text(item: dict[str, Any]) -> str:
    """Builds a rich semantic document string for vector indexing a garment."""
    occasions = ", ".join(item.get("occasions", []))
    seasons = ", ".join(item.get("seasons", []))
    return (
        f"{item['name']} ({item['id']}). "
        f"Category: {item['category']}. Color: {item['color']}. "
        f"Price: ${item['price_usd']} USD. Fit: {item.get('fit', '')}. "
        f"Fabric: {item['fabric']}. "
        f"Occasions: {occasions}. Seasons: {seasons}. "
        f"Styling: {item['styling_note']}"
    )
