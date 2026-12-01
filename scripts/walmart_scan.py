#!/usr/bin/env python3
"""Refresh Walmart records in deals.json. Publix records are never touched.

Uses Playwright (real Chromium) to load Walmart savings pages and read the
Next.js __NEXT_DATA__ hydration blob. Exits non-zero (and writes nothing)
if the scrape looks broken or blocked.
"""
import json, re, sys, time
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
DEALS = ROOT / "deals.json"
MIN_DEALS = 100  # below this, assume Walmart changed layout or blocked us

PAGES = [  # (url, category, max_pages)
    ("https://www.walmart.com/shop/savings/food", "Grocery", 3),
    ("https://www.walmart.com/shop/savings/household-essentials", "Household", 3),
    ("https://www.walmart.com/shop/savings/wellness-and-personal-care", "Health & Wellness", 3),
    ("https://www.walmart.com/shop/savings/beauty-and-personal-care", "Beauty & Personal Care", 3),
    ("https://www.walmart.com/shop/savings/pets", "Pets", 3),
    ("https://www.walmart.com/shop/savings/baby", "Baby", 3),
    ("https://www.walmart.com/shop/deals/flash-deals", "Flash Deals", 1),
]

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


def find_products(node):
    """Flash Deals: walk contentLayout.modules for configs.productsConfig.products."""
    if isinstance(node, dict):
        pc = node.get("productsConfig")
        if isinstance(pc, dict) and isinstance(pc.get("products"), list):
            yield from pc["products"]
        for v in node.values():
            yield from find_products(v)
    elif isinstance(node, list):
        for v in node:
            yield from find_products(v)


def items_from(data, category):
    pp = data["props"]["pageProps"]["initialData"]
    if category == "Flash Deals":
        return list(find_products(pp.get("contentLayout", {}).get("modules", [])))
    stacks = pp.get("searchResult", {}).get("itemStacks", [])
    return stacks[0].get("items", []) if stacks else []


def deal_type(item):
    pi = item.get("priceInfo") or {}
    text = " ".join([
        str(pi.get("priceType") or ""),
        json.dumps(item.get("badges") or ""),
    ]).lower()
    if "flash" in text: return "Flash Deal"
    if "clearance" in text: return "Clearance"
    if "rollback" in text: return "Rollback"
    return "Reduced price"


def to_record(item, category):
    pi = item.get("priceInfo") or {}
    try:
        sv = float(pi.get("savingsAmt") or 0)   # moved here in Oct 2026
    except (TypeError, ValueError):
        return None
    name = item.get("name")
    if sv <= 0 or not name:
        return None
    uid = item.get("usItemId") or item.get("id") or re.sub(r"\W+", "-", name.lower())[:40]
    cur = (pi.get("currentPrice") or {}).get("price")
    return {
        "id": f"walmart-{uid}",
        "store": "Walmart",
        "category": category,
        "name": name,
        "deal": "Flash Deal" if category == "Flash Deals" else deal_type(item),
        "details": pi.get("linePrice") or (f"${cur}" if cur is not None else ""),
        "savings": f"Save ${sv:.2f}",
        "valid": "Rolling",
    }


def scrape():
    seen, out = set(), []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(user_agent=UA, locale="en-US",
                                  viewport={"width": 1366, "height": 900})
        page = ctx.new_page()
        for url, cat, max_pages in PAGES:
            for n in range(1, max_pages + 1):
                u = url if n == 1 else f"{url}?page={n}"
                try:
                    page.goto(u, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_selector("script#__NEXT_DATA__", state="attached", timeout=15000)
                    raw = page.eval_on_selector("script#__NEXT_DATA__", "e => e.textContent")
                    items = items_from(json.loads(raw), cat)
                except Exception as exc:
                    print(f"[warn] {cat} p{n}: {type(exc).__name__}: {str(exc)[:120]}", file=sys.stderr)
                    break
                added = 0
                for it in items:
                    rec = to_record(it, cat)
                    if rec and rec["id"] not in seen:
                        seen.add(rec["id"]); out.append(rec); added += 1
                print(f"{cat} p{n}: {len(items)} items, {added} new deals")
                if not items:
                    break
                time.sleep(2)
        browser.close()
    return out


def main():
    fresh = scrape()
    if len(fresh) < MIN_DEALS:
        print(f"[fail] only {len(fresh)} Walmart deals (<{MIN_DEALS}); blocked or layout changed. "
              "Not modifying deals.json.", file=sys.stderr)
        sys.exit(1)
    data = json.loads(DEALS.read_text(encoding="utf-8"))
    kept = [d for d in data["deals"] if d.get("store") != "Walmart"]
    data["deals"] = kept + fresh
    stores = data["stores"]
    entry = next((s for s in stores if s["name"] == "Walmart"), None)
    if entry is None:
        entry = {"name": "Walmart", "weekOf": "Rolling — updated continuously"}
        stores.append(entry)
    entry["dealCount"] = len(fresh)
    data["totalDeals"] = len(data["deals"])
    data["lastUpdated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    DEALS.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    counts = {}
    for r in fresh:
        counts[r["deal"]] = counts.get(r["deal"], 0) + 1
    print(f"Walmart deals: {len(fresh)}  {counts}")


if __name__ == "__main__":
    main()
