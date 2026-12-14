#!/usr/bin/env python3
"""Daily check of favorite roasters' shops for new coffees ("drops").

One request per roaster per day, to the shop's public product feed
(Shopify /products.json, or WooCommerce's Store API for JBC). Keeps the
in-stock coffees in docs/data/drops.json, remembers when each was first
seen (new ones get starred), and flags rare lots (Gesha, auction,
competition, co-ferment...).

A roaster whose fetch fails keeps its previous listings, so one shop being
down never empties the tab.

Usage:  python3 roaster_drops.py
"""
import html
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "data" / "drops.json"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; personal-coffee-watch/1.0; once daily)"}
PAUSE = 5            # seconds between shops
RETRY_AFTER = 65     # one retry on 429, after Shopify's Retry-After window

# North American roasters only (user preference).
ROASTERS = [
    {"name": "JBC", "platform": "woo", "domain": "jbccoffeeroasters.com"},
    {"name": "Black & White", "platform": "shopify", "domain": "blackwhiteroasters.com"},
    {"name": "George Howell", "platform": "shopify", "domain": "georgehowellcoffee.com"},
    {"name": "Heart", "platform": "shopify", "domain": "heartroasters.com"},
    {"name": "Moonwake", "platform": "shopify", "domain": "moonwakecoffeeroasters.com"},
    {"name": "Sey", "platform": "shopify", "domain": "seycoffee.com"},
    {"name": "Hydrangea", "platform": "shopify", "domain": "hydrangea.coffee"},
]

RARE_RE = re.compile(
    r"\bg[ea]i?sha\b|auction|competition|cup of excellence|\bcoe\b|best of panama|co-?ferment"
    r"|cofermented|reserve|micro-?lot|nano-?lot|anaerobic|thermal shock|carbonic"
    r"|sidra|pink bourbon|laurina|eugenioides|wush wush", re.I)
NOT_COFFEE_RE = re.compile(
    r"gift ?card|subscription|subscribe|\bmerch\b|\bmug\b|\bcup\b(?! of excellence)|t-?shirt|\btee\b"
    r"|\bhat\b|beanie|tote|sticker|grinder|kettle|dripper|\bfilters?\b|scale|brewer|chemex|v60"
    r"|aeropress|\bclass\b|workshop|tumbler|bottle|equipment|\bgear\b|apron|candle|chocolate bar"
    r"|hoodie|quarter-?zip|sweatshirt|crewneck|jacket|\bspoon\b|third wave water|\binstant\b", re.I)


def _get(session: requests.Session, url: str) -> requests.Response:
    r = session.get(url, timeout=30)
    if r.status_code == 429:
        time.sleep(RETRY_AFTER)
        r = session.get(url, timeout=30)
    r.raise_for_status()
    return r


def fetch_shopify(session, roaster) -> list[dict]:
    d = roaster["domain"]
    products = _get(session, f"https://{d}/products.json?limit=250").json()["products"]
    out, titles = [], set()
    for p in products:
        # Some shops list a coffee twice (retail + subscription copy): keep the first.
        if p["title"].strip().lower() in titles:
            continue
        titles.add(p["title"].strip().lower())
        kind = f'{p.get("product_type", "")} {" ".join(p.get("tags") or [])}'
        if NOT_COFFEE_RE.search(p["title"]) or NOT_COFFEE_RE.search(p.get("product_type", "")):
            continue
        if p.get("product_type") and "coffee" not in kind.lower() and not RARE_RE.search(p["title"]):
            # Shops label beans "Coffee"/"Single Origin"/"Espresso"; skip other typed products.
            if not re.search(r"single origin|espresso|blend|filter|decaf|bean", kind, re.I):
                continue
        # $0 variants are subscription/sample placeholders, not buyable bags.
        avail = [v for v in p.get("variants", []) if v.get("available") and float(v["price"]) > 0]
        if not avail:
            continue
        price = min(float(v["price"]) for v in avail)
        body = html.unescape(re.sub(r"<[^>]+>", " ", p.get("body_html") or ""))
        out.append({
            "id": f'{d}:{p["id"]}',
            "roaster": roaster["name"],
            "title": html.unescape(p["title"]),
            "url": f'https://{d}/products/{p["handle"]}',
            "image": (p.get("images") or [{}])[0].get("src", ""),
            "price": f"${price:,.2f}",
            "published": (p.get("published_at") or "")[:10],
            "rare": bool(RARE_RE.search(p["title"]) or RARE_RE.search(body[:2000])),
        })
    return out


def fetch_woo(session, roaster) -> list[dict]:
    d = roaster["domain"]
    products = _get(session, f"https://{d}/wp-json/wc/store/v1/products?per_page=100").json()
    out = []
    for p in products:
        cats = [c["name"] for c in p.get("categories", [])]
        if not any("coffee" in c.lower() for c in cats) or NOT_COFFEE_RE.search(p["name"]):
            continue
        if not p.get("is_in_stock"):
            continue
        if not int((p.get("prices") or {}).get("price") or 0):
            continue
        pr = p.get("prices", {})
        price = int(pr.get("price") or 0) / 10 ** int(pr.get("currency_minor_unit") or 2)
        text = f'{p["name"]} {" ".join(cats)} {p.get("short_description", "")}'
        out.append({
            "id": f'{d}:{p["id"]}',
            "roaster": roaster["name"],
            "title": html.unescape(p["name"]),
            "url": p.get("permalink", ""),
            "image": (p.get("images") or [{}])[0].get("src", ""),
            "price": f"${price:,.2f}" if price else "",
            "published": "",
            "rare": bool(RARE_RE.search(text)),   # JBC's "90 Plus" category covers nearly everything
        })
    return out


FETCHERS = {"shopify": fetch_shopify, "woo": fetch_woo}


def main() -> int:
    prior_doc = {}
    if OUT.exists():
        try:
            prior_doc = json.loads(OUT.read_text())
        except json.JSONDecodeError:
            prior_doc = {}
    prior = {i["id"]: i for i in prior_doc.get("items", [])}
    first_run = not prior
    today = date.today().isoformat()

    session = requests.Session()
    session.headers.update(HEADERS)
    items, status = [], {}
    for i, r in enumerate(ROASTERS):
        if i:
            time.sleep(PAUSE)
        try:
            got = FETCHERS[r["platform"]](session, r)
            status[r["name"]] = f"ok ({len(got)})"
        except Exception as exc:  # keep this roaster's previous listings
            got = [it for it in prior.values() if it["roaster"] == r["name"]]
            status[r["name"]] = f"failed: {str(exc)[:80]} (kept {len(got)})"
            items += got
            continue
        # A roaster's first successful check is its baseline: nothing starred.
        had_prior = any(p["roaster"] == r["name"] for p in prior.values())
        for it in got:
            old = prior.get(it["id"])
            it["first_seen"] = old["first_seen"] if old else today
            it["new"] = had_prior and it["first_seen"] == today
        items += got

    if not any(s.startswith("ok") for s in status.values()):
        print("drops: every shop failed; keeping existing data", status)
        return 1
    # Newest first: first seen, then the shop's publish date.
    items.sort(key=lambda i: (i["first_seen"], i.get("published") or ""), reverse=True)
    OUT.write_text(json.dumps({
        "person": "drops",
        "kind": "drops",
        "source_run": f"roaster shops {today}",
        "status": status,
        "count": len(items),
        "items": items,
    }, indent=2))
    new = sum(i["new"] for i in items)
    print(f"drops: {len(items)} coffees in stock ({new} new) · " + "; ".join(f"{k} {v}" for k, v in status.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
