#!/usr/bin/env python3
"""Export a hunter's candidates.json into a lean JSON for the web viewer (docs/data/).

Usage:
  python3 export_viewer.py adam    runs/full_2026-06-29c
  python3 export_viewer.py marissa runs/marissa_2026-06-29b
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "docs" / "data"

ACTIONABLE = {"Buy", "Watch", "Need measurements"}

# Adam's non-clothing categories (keep in sync with hunt.FINDS_CATEGORIES;
# not imported so this script runs without the hunter's dependencies).
FINDS = {"blankets", "mahjong", "needlepoint", "audio", "crystals", "postmodern",
         "coffee", "ceramics", "modernism"}

# Shoe brands that don't traditionally label in US sizes. Shown on the card so
# a bare "7" in the title isn't taken at face value. First match wins.
_BRITISH = (r"church'?s|crockett|edward green|tricker'?s|cheaney|grenson|loake|alfred sargent"
            r"|gaziano|cleverley|foster (?:&\s*)?son|sanders|john lobb|barker|herring")
# Each entry: (pattern, note, how a US size maps onto the brand's scale).
# For Adam the note gets his own size spelled out, e.g. "US 7.5 = UK 6.5".
def _fmt(x: float) -> str:
    return f"{x:g}"

_UK = lambda t: f"UK {_fmt(t - 1)}"
_UK_EU = lambda t: f"UK {_fmt(t - 1)} / EU {_fmt(t + 33)}"

SHOE_SIZING_NOTES = [
    (re.compile(r"\btod'?s\b", re.I), "Tod's: own scale, men's tag runs large",
     lambda t: f"Tod's {_fmt(t - 1.5)}"),
    (re.compile(r"\bparaboot\b", re.I), "Paraboot: usually UK sizing, some models EU", _UK_EU),
    (re.compile(r"\bheschung\b", re.I), "Heschung: usually UK sizing", _UK),
    (re.compile(r"\bweston\b", re.I), "J.M. Weston: own French scale, close to UK",
     lambda t: f"≈ Weston {_fmt(t - 1)}"),
    (re.compile(r"\bberluti\b", re.I), "Berluti: EU or UK-style numbers", _UK_EU),
    (re.compile(r"\bcorthay\b", re.I), "Corthay: EU or UK-style numbers", _UK_EU),
    (re.compile(r"\b(?:gucci|prada)\b", re.I), "Italian sizing: men's UK-style, women's EU", _UK_EU),
    (re.compile(rf"\b(?:{_BRITISH})\b", re.I), "British maker: usually UK sizing", _UK),
]


def shoe_sizing_note(category: str, title: str, person: str = "") -> str:
    if (category or "").lower() != "shoes":
        return ""
    for rx, note, scale in SHOE_SIZING_NOTES:
        if rx.search(title or ""):
            if person == "adam":
                import hunt  # Adam's leather/sneaker targets live there
                t = hunt._shoe_target(title)
                eq = scale(t)
                note += f" · US {_fmt(t)} {eq if eq.startswith('≈') else '= ' + eq}"
            return note
    return ""


def export(person: str, run_dir: str, key: str | None = None, keep=None) -> None:
    """Write docs/data/<key>.json from the candidates whose category passes keep()."""
    key = key or person
    src = Path(run_dir)
    if not src.is_absolute():
        src = ROOT / src
    cands = json.loads((src / "candidates.json").read_text())

    # IDs from the snapshot we're about to overwrite. Anything not in here is
    # "new since the last sweep" and gets starred in the viewer. On the first
    # ever export (no prior file / empty), nothing is marked new.
    prior_path = DATA_DIR / f"{key}.json"
    prior_ids: set = set()
    if prior_path.exists():
        try:
            prior = json.loads(prior_path.read_text())
            prior_ids = {i.get("id") for i in prior.get("items", [])}
        except (json.JSONDecodeError, OSError):
            prior_ids = set()

    items = []
    for c in cands:
        if keep and not keep(c.get("category", "")):
            continue
        if c.get("recommendation") not in ACTIONABLE:
            continue
        if not c.get("live_verified", True):
            continue
        # Adam's hunter carries a men's-verification gate; keep only confirmed
        mv = c.get("mens_verification")
        if mv is not None and mv not in ("Men's", "Likely Men's"):
            continue
        imgs = c.get("image_urls") or []
        if isinstance(imgs, str):
            imgs = [x.strip() for x in imgs.split("|") if x.strip()]
        if not imgs:
            continue  # viewer is image-first
        items.append({
            "id": c.get("item_id"),
            "title": c.get("title", ""),
            "url": c.get("url", ""),
            "image": imgs[0],
            "price": c.get("current_price"),
            "bids": c.get("num_bids", c.get("numberOfBids", 0)),
            "end_time": c.get("end_time", ""),
            "category": c.get("category", ""),
            "size": c.get("size", c.get("size_status", "")),
            "rec": c.get("recommendation", ""),
            "score": c.get("total_score", 0),
            "why": c.get("match_reasons", ""),
            "flags": c.get("red_flags", ""),
            "size_note": shoe_sizing_note(c.get("category", ""), c.get("title", ""), person),
            "new": bool(prior_ids) and c.get("item_id") not in prior_ids,
        })

    items.sort(key=lambda x: x["score"], reverse=True)

    # Keep all Buy/Watch. Cap the noisier "Need measurements" tier PER TYPE
    # (Shoes/Clothing, or each kind of Find) so one type can't crowd another out of the viewer.
    def type_of(cat):
        c = (cat or "").lower()
        if c in FINDS:
            return c            # Finds: cap each kind (mahjong, crystals...) separately
        return "Shoes" if c == "shoes" else "Clothing"

    NEED_CAP_PER_TYPE = 60
    FINDS_NEED_CAP = 15     # per kind of Find; the "Maybe" tier is mostly filler
    strong = [i for i in items if i["rec"] in ("Buy", "Watch")]
    need_by_type = {}
    for i in items:
        if i["rec"] != "Need measurements":
            continue
        t = type_of(i["category"])
        need_by_type.setdefault(t, [])
        cap = (NEED_CAP_PER_TYPE if i["category"] == "needlepoint"  # browse them all
               else FINDS_NEED_CAP if i["category"] in FINDS else NEED_CAP_PER_TYPE)
        if len(need_by_type[t]) < cap:
            need_by_type[t].append(i)
    need = [i for lst in need_by_type.values() for i in lst]
    items = sorted(strong + need, key=lambda x: x["score"], reverse=True)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out = {
        "person": person,
        "source_run": src.name,
        "count": len(items),
        "items": items,
    }
    (DATA_DIR / f"{key}.json").write_text(json.dumps(out, indent=2))
    print(f"{key}: {len(items)} items → docs/data/{key}.json")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    person, run_dir = sys.argv[1], sys.argv[2]
    if person == "adam":
        # Clothing/shoes and the non-clothing Finds go to separate viewer sets.
        export(person, run_dir, "adam", keep=lambda cat: cat not in FINDS)
        export(person, run_dir, "adam_finds", keep=lambda cat: cat in FINDS)
    else:
        export(person, run_dir)
