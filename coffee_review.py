#!/usr/bin/env python3
"""Daily check of Coffee Review's highest-rated list (North American roasters).

Keeps every coffee scored >= MIN_SCORE in docs/data/coffee.json, remembering
when each was first seen so the viewer can star new ones. Only facts and a
link are stored (score, coffee, roaster, price, review date), never Coffee
Review's tasting notes: the viewer is a public page.

Two page fetches a day, once a day. On any fetch/parse failure the existing
file is left untouched.

Usage:  python3 coffee_review.py
"""
import html
import json
import re
import sys
from datetime import date
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "docs" / "data" / "coffee.json"
LIST_URL = "https://www.coffeereview.com/highest-rated-coffees/{page}?locations=na"
PAGES = 2            # newest first, 20 per page; 2 pages covers well over a day
MIN_SCORE = 95
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; personal-coffee-watch/1.0; once daily)"}


def _text(fragment: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def parse(page_html: str) -> list[dict]:
    out = []
    for block in page_html.split('<div class="review-template')[1:]:
        score = re.search(r'review-template-rating">\s*(\d+)', block)
        title = re.search(r'class="review-title"><a href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        roaster = re.search(r'class="review-roaster"><a [^>]*>(.*?)</a>', block, re.S)
        if not (score and title):
            continue
        rdate = re.search(r"Review Date:</strong>\s*([^<]+)", block)
        price = re.search(r"Price:</strong>\s*([^<]+)", block)
        logo = re.search(r'class="column col-4">.*?<img[^>]*\bsrc="([^"]+)"', block, re.S)
        out.append({
            "id": title.group(1),
            "url": title.group(1),
            "score": int(score.group(1)),
            "title": _text(title.group(2)),
            "roaster": _text(roaster.group(1)) if roaster else "",
            "review_date": _text(rdate.group(1)) if rdate else "",
            "price": _text(price.group(1)) if price else "",
            "image": logo.group(1) if logo else "",
        })
    return out


def main() -> int:
    session = requests.Session()
    session.headers.update(HEADERS)
    found = []
    for n in range(1, PAGES + 1):
        url = LIST_URL.format(page="" if n == 1 else f"page/{n}/")
        try:
            r = session.get(url, timeout=30)
            r.raise_for_status()
        except requests.RequestException as exc:
            print(f"coffee: fetch failed ({exc}); keeping existing data")
            return 1
        found += parse(r.text)
    if not found:
        print("coffee: page parsed to 0 reviews (layout change?); keeping existing data")
        return 1

    prior = {}
    if OUT.exists():
        try:
            prior = {i["id"]: i for i in json.loads(OUT.read_text()).get("items", [])}
        except (json.JSONDecodeError, OSError):
            prior = {}
    today = date.today().isoformat()
    first_run = not prior

    # Same order as the website (newest review first): this fetch's 95+
    # coffees in page order, then older ones that have scrolled off the
    # pages we read, in the order they were already in.
    current = []
    for rev in found:
        if rev["score"] < MIN_SCORE or rev["id"] in {c["id"] for c in current}:
            continue
        old = prior.get(rev["id"])
        rev["first_seen"] = old["first_seen"] if old else today
        current.append(rev)
    seen_now = {c["id"] for c in current}
    ordered = current + [it for it in prior.values() if it["id"] not in seen_now]
    for it in ordered:
        it["new"] = not first_run and it["first_seen"] == today
    OUT.write_text(json.dumps({
        "person": "coffee",
        "source_run": f"coffeereview.com {today}",
        "kind": "reviews",
        "count": len(ordered),
        "items": ordered,
    }, indent=2))
    new = sum(i["new"] for i in ordered)
    print(f"coffee: {len(found)} reviews read, {len(ordered)} at {MIN_SCORE}+ ({new} new) → {OUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
