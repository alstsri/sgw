#!/usr/bin/env python3
"""ShopGoodwill menswear hunter — full search library, live API."""
import argparse
import csv
import html
import json
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import requests

API_ROOT = "https://buyerapi.shopgoodwill.com/api"
ITEM_ROOT = "https://shopgoodwill.com/item"
# SGW started returning 403 to bare-UA requests (2026-08-10). The API now
# requires browser-like headers (modern UA + Origin/Referer). Send them on every
# session.
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36")
API_HEADERS = {
    "User-Agent": USER_AGENT,
    "Origin": "https://shopgoodwill.com",
    "Referer": "https://shopgoodwill.com/",
    "Accept": "application/json, text/plain, */*",
    "Content-Type": "application/json",
}

# ---------------------------------------------------------------------------
# BUYER PROFILE — edit this block to configure for a different buyer.
# All sizing filters and scoring logic read from here; search strings in
# SEARCH_GROUPS below should be updated to match when you change sizes.
# ---------------------------------------------------------------------------
BUYER_PROFILE = {
    # --- Shoes ---
    # US sizes. Leather shoes/boots run a half size smaller than sneakers.
    # UK/EU/Tod's numbers are converted to US before grading; a size half a
    # step off is surfaced as "near" rather than a full fit.
    "shoe_size_leather": 7.5,
    "shoe_size_sneaker": 8,

    # --- Jackets / Tailoring / Outerwear ---
    # US suit/jacket sizes accepted (exact label matches)
    "jacket_sizes_us": ["34S", "34R", "34", "32R", "32"],
    # Italian jacket sizes accepted (IT label on garment)
    "jacket_sizes_it": ["42", "44"],
    # Hard-reject US jacket sizes at or above this number
    "jacket_reject_us_above": 35,
    # Hard-reject Italian jacket sizes at or above this number
    "jacket_reject_it_above": 46,

    # --- Shirts ---
    # Primary neck size (inches). Most shirts must be at or near this.
    "shirt_neck": "15",
    # Neck size accepted ONLY for the exceptional makers listed below.
    "shirt_neck_exception": "15.5",

    # --- Pants ---
    # Waist size in inches. Only pants at this waist are accepted.
    "pants_waist": "28",

    # --- Unstructured / Knitwear / Workwear body size ---
    # Used for pieces without structured sizing (sweaters, chore coats, etc.)
    "body_size": "small",   # "small" | "medium" | "large"
}

# ---------------------------------------------------------------------------
# Patterns derived from BUYER_PROFILE — computed once, used in filters/scoring.
# These update automatically when BUYER_PROFILE changes.
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Shoe sizing. Listings mix US, UK and EU numbers, often with no label, so
# every size found is converted to a US equivalent and graded against the
# buyer's target for that kind of shoe (leather vs sneaker).
#   UK men's ≈ US − 1   (UK 6.5 = US 7.5)
#   EU       ≈ US + 33  (EU 40.5 = US 7.5)
# A bare number is read as US, except for brands that label in UK sizes
# (read as UK when a UK width fitting E/F/G/H confirms it, otherwise flagged
# as ambiguous) and Tod's (own tag numbering, see below).
# ---------------------------------------------------------------------------
_shoe_target_leather = float(BUYER_PROFILE["shoe_size_leather"])
_shoe_target_sneaker = float(BUYER_PROFILE["shoe_size_sneaker"])

_SNEAKER_RE = re.compile(
    r"\b(?:sneakers?|trainers?|running shoes?|tennis shoes?|plimsolls?|low[- ]tops?|high[- ]tops?)\b", re.I)

# British makers label tags in UK sizes.
_UK_SIZED_RE = re.compile(
    r"\b(?:church'?s|crockett|edward green|tricker'?s|cheaney|grenson|loake|alfred sargent"
    r"|gaziano|cleverley|foster (?:&\s*)?son|sanders|john lobb|barker|joseph cheaney|herring|paraboot|heschung|weston|berluti|corthay|gucci|prada)\b", re.I)

# Tod's doesn't label its size tag US/UK/EU — it just prints a bare number —
# and runs large on top of that. Confirmed against a buyer-owned pair: tag
# "7.5" fit like a US 9, so a bare Tod's number ≈ US (number + 1.5).
_TODS_RE = re.compile(r"\btod'?s\b", re.I)
_TODS_OFFSET = 1.5

# Boot SHAFT HEIGHT and eyelet counts, not sizes: "8-inch", '8"', "6-in",
# "6-eye". Stripped before any size read or a size-13 "8-Inch boot" reads as 8.
_SHOE_HEIGHT_RE = re.compile(
    r'\b\d{1,2}(?:\.\d)?\s*-?\s*inch(?:es)?\b'
    r'|\b\d{1,2}(?:\.\d)?\s*"'
    r'|\b\d{1,2}(?:\.\d)?\s*-\s*in\b'
    r'|\b\d{1,2}\s*-?\s*eye(?:let)?s?\b',
    re.I,
)

_HALF = r'(?:[.,_]5|\s+1/2|\s*½)'
_SYS = r'(us\s*/\s*uk|uk\s*/\s*us|us|uk|eu|eur)'
# "UK 6.5", "US size 7 1/2", "EU 40,5", "UK Shoe Size: 6.5", and postfix
# "6.5 UK". Postfix only when the label isn't itself followed by a number
# ("size 7.5 EU Shoe Size: 40" — that EU labels the 40, not the 7.5).
_LABELED_SIZE_RE = re.compile(
    rf'\b{_SYS}\.?\s*(?:shoe\s*)?(?:size|sz)?\.?:?\s*(\d{{1,2}})({_HALF})?(?![\d.])'
    rf'|(?<![\d.])(\d{{1,2}})({_HALF})?\s*{_SYS}\b(?!\.?\s*(?:shoe\s*)?(?:size|sz)?\.?:?\s*\d)',
    re.I,
)
# Descriptions are full of prose ("contact us 7 days a week"), so there a
# label only counts when the word size/sz sits between it and the number.
_LABELED_SIZE_STRICT_RE = re.compile(
    rf'\b{_SYS}\.?\s*(?:shoe\s*)?(?:size|sz)\.?:?\s*(\d{{1,2}})({_HALF})?(?![\d.])',
    re.I,
)
# Bare size token with optional width/fitting letters ("7.5", "8 D", "6½ F").
# The trailing [a-z]{0,3} is captured to read UK fittings.
_BARE_SIZE_RE = re.compile(rf'(?<![\d.$/#])(\d{{1,2}})({_HALF})?\s*([a-z]{{1,3}})?(?![\d.a-z])', re.I)
# Bare number counted as a size only when anchored: after "size"/"sz", or
# with a width letter, or at the very end of a title. Unanchored stray numbers
# ("Lot of 6") must not reject a listing.
_SIZE_ANCHOR_RE = re.compile(r'(?:size|sz\.?)\s*$', re.I)
_UK_FITTINGS = {"f", "g", "h"}   # E overlaps US widths, so it proves nothing
_US_WIDTHS = {"b", "c", "d", "e", "ee", "eee", "m", "n", "w", "ww"}

_GRADE_RANK = {"fit": 4, "near": 3, "check_tag": 2, "wrong": 1, "unknown": 0}


def _strip_shoe_noise(text: str) -> str:
    return _SHOE_HEIGHT_RE.sub(" ", text)


def _shoe_target(text: str) -> float:
    return _shoe_target_sneaker if _SNEAKER_RE.search(text) else _shoe_target_leather


def _grade(us: float, target: float) -> str:
    if us == target:
        return "fit"
    if abs(us - target) == 0.5:
        return "near"
    return "wrong"


def _to_us(n: float, system: str) -> float:
    system = system.lower()
    if system == "uk":
        return n + 1
    if system in ("eu", "eur"):
        return n - 33
    return n


def _labeled_sizes(text: str, strict: bool = False) -> dict[str, list[float]]:
    """US-equivalent sizes from explicitly labeled numbers, grouped by system.
    A combined "US/UK" field (a common seller template) is read as US."""
    by_system: dict[str, list[float]] = {"us": [], "uk": [], "eu": []}
    for m in (_LABELED_SIZE_STRICT_RE if strict else _LABELED_SIZE_RE).finditer(text):
        if m.group(1):
            system, n, half = m.group(1), m.group(2), m.group(3)
        else:
            n, half, system = m.group(4), m.group(5), m.group(6)
        system = re.sub(r"\s", "", system.lower())
        system = "us" if "/" in system else "eu" if system == "eur" else system
        val = int(n) + (0.5 if half else 0)
        if system == "eu" and not 35 <= val <= 50:
            continue
        if system in ("us", "uk") and not 4 <= val <= 15:
            continue
        by_system[system].append(_to_us(val, system))
    return by_system


def _trusted_labeled(*groups: dict[str, list[float]]) -> list[float]:
    """Sizes from the most trusted system present: US, else UK, else EU.
    Makers' conversion charts disagree (Red Wing prints "8 D (UK 7, EUR
    40.5)"), so mixing systems would let the loosest conversion win."""
    for system in ("us", "uk", "eu"):
        vals = [v for g in groups for v in g[system]]
        if vals:
            return vals
    return []


def _bare_sizes(text: str) -> list[tuple[float, str, bool]]:
    """(number, width letters, anchored) for unlabeled size-like numbers."""
    stripped = _LABELED_SIZE_RE.sub(" ", text)
    out = []
    for m in _BARE_SIZE_RE.finditer(stripped):
        val = int(m.group(1)) + (0.5 if m.group(2) else 0)
        width = (m.group(3) or "").lower()
        if width and width not in _UK_FITTINGS | _US_WIDTHS:
            width = ""   # a following word, not a width
            if not 4 <= val <= 50:
                continue
        anchored = bool(
            _SIZE_ANCHOR_RE.search(stripped[:m.start()])
            or (m.group(3) and (m.group(3).lower() in _UK_FITTINGS | _US_WIDTHS))
            or not stripped[m.end():].strip()
        )
        out.append((val, width, anchored))
    return out


def shoe_size_grade(size_text: str, full_text: str = "") -> tuple[str, str]:
    """Grade a listing's shoe size against the buyer's feet.

    Returns (grade, reason): grade is "fit", "near" (half a size off),
    "check_tag" (a UK-sized brand with an unlabeled number that is a fit under
    one reading), "wrong", or "unknown" (no size found). Labeled sizes are read
    from size_text plus full_text (descriptions often name the tag size); bare
    numbers only from size_text, since descriptions are full of other numbers.
    """
    size_text = _strip_shoe_noise(size_text.lower())
    full_text = _strip_shoe_noise(full_text.lower())
    both = f"{size_text} {full_text}"
    target = _shoe_target(both)
    kind = "sneaker" if target == _shoe_target_sneaker else "leather"

    def fmt(x: float) -> str:
        return f"{x:g}"

    labeled = _trusted_labeled(_labeled_sizes(size_text), _labeled_sizes(full_text, strict=True))
    if labeled:
        best = max(labeled, key=lambda us: _GRADE_RANK[_grade(us, target)])
        g = _grade(best, target)
        return g, f"labeled size ≈ US {fmt(best)} (your {kind} size {fmt(target)})"

    grades: list[tuple[str, str]] = []
    # EU numbers are unambiguous by magnitude (US/UK men's sizes stop ~15).
    for val, width, anchored in _bare_sizes(size_text):
        if 35 <= val <= 50:
            us = val - 33
            grades.append((_grade(us, target), f"EU {fmt(val)} ≈ US {fmt(us)}"))
            continue
        if not 4 <= val <= 15:
            continue
        if _TODS_RE.search(both):
            us = val + _TODS_OFFSET
            grades.append((_grade(us, target), f"Tod's tag {fmt(val)} ≈ US {fmt(us)}"))
        elif _UK_SIZED_RE.search(both):
            if width in _UK_FITTINGS:
                us = val + 1
                grades.append((_grade(us, target), f"UK {fmt(val)} {width.upper()} fitting ≈ US {fmt(us)}"))
            else:
                as_uk, as_us = _grade(val + 1, target), _grade(val, target)
                if as_uk == "wrong" and as_us == "wrong":
                    if anchored:
                        grades.append(("wrong", f"{fmt(val)} is off target read as UK or US"))
                elif as_uk == as_us:
                    grades.append((as_uk, f"{fmt(val)} fits read as UK or US"))
                else:
                    grades.append(("check_tag", f"UK-sized brand, unlabeled {fmt(val)}: "
                                   f"US {fmt(val + 1)} if UK, US {fmt(val)} if US — check tag photo"))
        else:
            g = _grade(val, target)
            # Unanchored stray numbers only count when they look like a fit
            # or are big enough that they can only be a too-large size.
            if g == "wrong" and not anchored and val < target:
                continue
            grades.append((g, f"US {fmt(val)}"))

    if not grades:
        return "unknown", "no shoe size found"
    g, why = max(grades, key=lambda x: _GRADE_RANK[x[0]])
    return g, f"{why} (your {kind} size {fmt(target)})"


_jacket_accept_re = re.compile(
    r'\b(?:'
    + '|'.join(re.escape(s) for s in BUYER_PROFILE["jacket_sizes_us"] + BUYER_PROFILE["jacket_sizes_it"])
    + r'|' + re.escape(BUYER_PROFILE["body_size"])
    + r')\b',
    re.I,
)
_jacket_reject_us_above = BUYER_PROFILE["jacket_reject_us_above"]
_jacket_reject_it_above = BUYER_PROFILE["jacket_reject_it_above"]

# Free-standing oversize tokens appearing ANYWHERE in a title, not only after
# "size"/"sz" or as a trailing token — e.g. "Brooks Brothers Large Oxford",
# "Ralph Lauren L Pique". (Free-standing XL is already caught per-category by
# the \bxx?l\b checks.) Bare "L" is guarded against long-sleeve "L/S" and
# initials like "L.L."; the word boundaries already exclude long/large/ltd.
_freestanding_large_re = re.compile(r'\b(?:x-large|large)\b')
_freestanding_l_re = re.compile(r'\bl\b(?![/.])')

_pants_waist = BUYER_PROFILE["pants_waist"]
_shirt_neck = BUYER_PROFILE["shirt_neck"]
_shirt_neck_exception = BUYER_PROFILE["shirt_neck_exception"]
_body_size = BUYER_PROFILE["body_size"]

# ---------------------------------------------------------------------------
# Brand / fabric intelligence
# ---------------------------------------------------------------------------

QUALITY_BRANDS = {
    # shoes — American/Italian
    "alden", "allen edmonds", "red wing", "white's", "wesco", "viberg",
    "carmina", "carlos santos", "meermin", "santoni", "testoni", "bontoni",
    "magnanni", "tod's", "bally", "ferragamo", "stefano bemer", "silvano lattanzi",
    "marsell", "marsèll", "guidi", "officine creative",
    "russell moccasin", "rancourt", "yuketen", "danner",
    "bruno magli", "fratelli rossetti", "oak street", "grant stone",
    "nicks boots", "tlb mallorca", "sutor mantellassi", "enzo bonafe",
    "yanko", "truman boot",
    # shoes — English
    "crockett", "tricker", "edward green", "john lobb", "gaziano", "church",
    "cheaney", "joseph cheaney", "grenson", "loake", "alfred sargent",
    "george cleverley", "foster & son",
    # shoes — French
    "weston", "paraboot", "berluti", "heschung", "corthay", "aubercy",
    "bowen paris", "septieme largeur", "septième largeur", "jacques demeter",
    # tailoring — Italian
    "loro piana", "brunello", "zegna", "ermenegildo", "canali", "corneliani",
    "brioni", "kiton", "isaia", "belvest", "sartorio", "boglioli", "caruso",
    "ring jacket", "attolini", "cesare attolini", "cantarelli",
    "eleventy", "lubiam",
    # tailoring — English / Savile Row
    "anderson & sheppard", "anderson sheppard", "henry poole", "huntsman",
    "gieves", "norton & sons", "norton sons", "davies & son", "dege & skinner",
    "richard james", "timothy everest", "ozwald boateng", "chittleborough",
    "margaret howell", "hackett", "cordings", "daks", "aquascutum", "crombie",
    "private white", "belstaff", "barbour", "grenfell", "mackintosh",
    # tailoring — French
    "arnys", "cifonelli", "camps de luca", "smalto", "husbands paris",
    "de bonne facture", "officine generale", "lemaire", "le mont saint michel",
    "hermes", "hermès", "sandro",
    # tailoring — American
    "oxxford", "hickey freeman", "golden fleece", "j. press", "j press",
    "southwick", "samuelsohn", "jack victor", "paul stuart", "phineas cole",
    "ralph lauren", "purple label", "rrl", "pendleton", "harris tweed",
    "schott", "o'connell",
    # trousers
    "incotex", "zanella", "pt01", "pt torino", "berwich", "rota",
    "marco pescarolo", "bill's khakis", "hertling", "epaulet",
    # shirts
    "turnbull", "asser", "charvet", "eton", "barba", "finamore", "borrelli",
    "fray", "lorenzini", "gitman", "individualized", "mercer", "drake",
    "kamakura", "hilditch", "harvie", "new & lingwood", "emma willis",
    "budd", "figaret", "courtot", "stenstrom", "stenströms",
    # loungewear / underwear / base-layer / premium basics
    "hanro", "zimmerli", "derek rose", "calida", "schiesser", "mey",
    "falke", "majestic filatures", "cdlp", "hamilton and hare",
    "luca faloni", "tekla", "dagsmejan", "merz b. schwanen",
    "lady white co", "the white briefs", "lunya", "james perse",
    "patrick assaraf",
    # knitwear
    "saint james", "armor lux", "sunspel", "drumohr", "inis meain",
    "william lockie", "johnstons of elgin", "johnstons", "n.peal",
    "john smedley", "smedley", "ballantyne", "pringle", "malo",
    "inverallan", "howlin", "fedeli",
    # workwear / heritage outerwear
    "vetra", "le laboureur", "filson", "pointer brand",
    # outerwear — leather / luxury
    "georg roth",
    # Japanese
    "kapital", "engineered garments", "needles", "45rpm", "orSlow", "orslow",
    "monitaly", "blue blue japan", "visvim", "comoli", "camoshita",
    "scye", "beams plus", "nonnative", "sage de cret",
    # accessories
    "e. marinella", "marinella", "charvet",
    # blankets
    "faribault", "woolrich", "avoca", "begg & co", "begg",
    # shoes additions
    "vass", "sanders", "quoddy", "esquivel",
    # avant-garde / archive designer
    "yohji yamamoto", "comme des garcons", "comme des garçons",
    "issey miyake", "maison margiela", "margiela", "raf simons",
    "helmut lang", "dries van noten",
    # leather goods
    "il bisonte", "il bussetto", "frank clegg", "tanner goods",
    "billykirk", "ghurka",
    # denim
    "evisu", "studio d'artisan", "the flat head", "iron heart",
    "warehouse co",
    # eyewear
    "moscot", "persol",
}

FABRIC_TERMS = {
    "cashmere", "camel hair", "camelhair", "wool", "harris tweed", "tweed",
    "houndstooth", "hopsack", "flannel", "fresco", "alpaca", "mohair",
    "linen", "silk", "horn button", "shell cordovan", "cordovan", "calfskin",
    "goodyear", "made in england", "made in italy", "made in usa",
    "made in scotland", "made in ireland", "made in japan", "made in france",
    "merino", "moleskin", "moleskin", "sea island", "donegal",
}

MALL_BRANDS = {
    "zara", "h&m", "shein", "forever 21", "puma", "true religion",
    "calvin klein", "cole haan", "banana republic", "express",
}

# Hard-reject brands — never fetched or scored regardless of search string
REJECT_BRANDS = {
    # mid-market / mass shoes
    "clarks", "bass", "g.h. bass", "florsheim", "nunn bush", "rockport",
    "skechers", "steve madden", "aldo", "bostonian", "naturalizer",
    "johnston & murphy", "dexter", "born", "børn",
    # fast fashion / mall apparel
    "stafford", "lands' end", "land's end", "van heusen", "geoffrey beane",
    "arrow", "alfani", "club room", "tasso elba", "dockers", "izod",
    "jos. a. bank", "jos a bank", "express",
    # denim brands that flood size-34 tailoring results
    "wrangler", "brooklyn jeans", "topman",
    # department-store house brands
    "john henry", "croft & barrow", "st. john's bay",
    # women's brand that leaks via "cashmere" fabric searches (blanket-hoodie sets).
    # Bare "cupcakes" catches every separator variant: "and" / "&" / "at Home".
    "cupcakes",
}

# ---------------------------------------------------------------------------
# Search library — complete buyer brief, verbatim
# ---------------------------------------------------------------------------

SEARCH_GROUPS: dict[str, dict[str, Any]] = {
    "shoes": {
        "category_id": 161,
        "category_level": 3,
        "strings": [
            "Allen Edmonds 8",
            "Allen Edmonds 8D",
            "Allen Edmonds 7.5",
            "Alden 8",
            "Alden 8D",
            "Alden 7.5",
            "Red Wing 8",
            "Red Wing 7.5",
            "White's boots 8",
            "White's boots 7.5",
            "Wesco 8",
            "Wesco 7.5",
            "Viberg 8",
            "Viberg 7.5",
            "Carmina",
            "Carlos Santos",
            "Meermin",
            "Santoni",
            "Testoni",
            "Bontoni",
            "Magnanni",
            "Tod's",
            "Tod's 6",
            "Tod's 6.5",
            "Bally",
            "James Perse 8",
            "James Perse 7.5",
            "Ferragamo",
            "Stefano Bemer",
            "Silvano Lattanzi",
            "Caporicci",
            "Stefano Ricci",
            "Tom Ford",
            "Brioni",
            "Crockett Jones",
            "Tricker's",
            "Trickers",
            "Edward Green",
            "John Lobb",
            "Gaziano Girling",
            "Church's",
            "Cheaney",
            "Grenson",
            "Loake 1880",
            "Alfred Sargent",
            "George Cleverley",
            "Foster Son",
            "JM Weston",
            "J.M. Weston",
            "Weston Paris",
            "Paraboot",
            "Berluti",
            "Heschung",
            "Corthay",
            "Aubercy",
            "Lanvin",
            "Saint Crispin",
            "Baudoin Lange",
            "Septieme Largeur",
            "Septième Largeur",
            "Vass",
            "Sanders",
            "Quoddy 8",
            "Quoddy 7.5",
            "Visvim 8",
            "Visvim 7.5",
            "Esquivel 8",
            "Esquivel 7.5",
            "Marsell",
            "Marsèll",
            "Guidi",
            "Officine Creative",
            "Russell Moccasin 8",
            "Russell Moccasin 7.5",
            "Rancourt 8",
            "Rancourt 7.5",
            "Yuketen 8",
            "Yuketen 7.5",
            "Danner Mountain Light 8",
            "Danner Mountain Light 7.5",
            "Danner Bull Run 8",
            "Danner Bull Run 7.5",
            "Danner Stumptown 8",
            "Danner Sharptail 8",
            "Bruno Magli",
            "Fratelli Rossetti",
            "Oak Street Bootmakers 7.5",
            "Grant Stone 7.5",
            "Nicks Boots 7.5",
            "TLB Mallorca",
            "Sutor Mantellassi",
            "Enzo Bonafe",
            "Yanko",
            "Truman Boot 7.5",
        ],
    },
    "tailoring_outerwear": {
        "category_id": 28,
        "category_level": 2,
        "strings": [
            "Canali",
            "Corneliani",
            "Zegna",
            "Giorgio Armani",
            "Armani Collezioni",
            "Loro Piana",
            "Brunello Cucinelli",
            "Brioni",
            "Kiton",
            "Isaia",
            "Stefano Ricci",
            "Tom Ford",
            "Belvest",
            "Sartorio",
            "Boglioli",
            "Caruso",
            "Attolini",
            "Cantarelli",
            "Ring Jacket",
            "Rubinacci", "Liverano",
            "Eleventy", "Eleventy 34",
            "Lubiam", "Lubiam 34",
            "Anderson Sheppard 34",
            "Henry Poole 34",
            "Huntsman 34",
            "Gieves Hawkes 34",
            "Norton Sons 34",
            "Davies Son 34",
            "Dege Skinner 34",
            "Richard James 34",
            "Timothy Everest 34",
            "Ozwald Boateng 34",
            "Chittleborough Morgan 34",
            "Margaret Howell",
            "Hackett 34",
            "Hackett London",
            "Cordings",
            "Dunhill", "Chester Barrie",
            "Daks 34",
            "Aquascutum 34",
            "Burberry vintage 34",
            "Burberry trench",
            "Mackintosh",
            "Grenfell jacket",
            "Crombie coat",
            "Private White VC",
            "Belstaff 34",
            "Barbour 34",
            "Drake's London",
            "Harris Tweed 34",
            "Arnys",
            "Lanvin",
            "Cifonelli 44",
            "Cifonelli Paris",
            "Camps de Luca",
            "Smalto 34",
            "Francesco Smalto",
            "Husbands Paris",
            "De Bonne Facture",
            "Officine Generale",
            "APC",
            "A.P.C.",
            "Agnes b",
            "Agnès b. homme",
            "Lemaire",
            "Le Mont Saint Michel",
            "The Kooples",
            "Georg Roth",
            "Old England Paris",
            "Hermes",
            "Oxxford 34",
            "Hickey Freeman 34",
            "Brooks Brothers Golden Fleece 34",
            "J Press 34",
            "J. Press 34",
            "Southwick 34",
            "Samuelsohn 34",
            "Jack Victor 34",
            "Paul Stuart 34",
            "Phineas Cole 34",
            "Ralph Lauren Purple Label 34",
            "Polo Ralph Lauren 34",
            "RRL 34",
            "Pendleton 34",
            "Schott 34",
            "O'Connell's",
            "cashmere coat 34",
            "overcoat 34",
            "topcoat 34",
            "cashmere blazer",
            "cashmere sport coat",
            "cashmere suit",
            "cashmere jacket",
            "cashmere overcoat",
            "camel hair",
            "alpaca coat",
            "mohair suit",
            "mohair blazer",
            "vicuna",
            "vicuña",
            "guanaco",
            "car coat 34",
            "polo coat 34",
            "trench coat 34",
            # Shearling is scarce and rarely listed with a jacket size, so search
            # unsized and let the size filter pick fits. "B-3 jacket 34" was
            # tokenized by SGW into junk matches.
            "shearling coat",
            "sheepskin coat",
            "shearling jacket",
            "shearling aviator",
            "aviator jacket 34",
            "houndstooth 34",
            "tweed sport coat 34",
            "flannel suit 34",
            "fresco suit 34",
            "hopsack blazer 34",
            "Donegal tweed 34",
            "Shetland sport coat 34",
            "Beams Plus 44",
            "Comoli 44",
            "Scye 44",
            "Camoshita 44",
            "Gloverall 34",
            "Filson wool vest 34",
            "Filson cruiser 34",
        ],
    },
    "workwear": {
        "category_id": 28,
        "category_level": 2,
        "strings": [
            "French chore jacket", "French workwear",
            "moleskin chore coat", "bleu de travail",
            "French worker jacket", "indigo chore coat", "French work coat",
            "Vetra", "Le Laboureur",
            "Filson Mackinaw", "Filson wool vest 34", "Filson cruiser 34",
            "Pointer Brand chore coat", "Lee 91-J",
            "Big Mac chore jacket", "Pendleton wool shirt",
            # Japanese workwear / heritage
            "Kapital small", "Engineered Garments small", "Needles small",
            "45rpm small", "orSlow small", "Monitaly small",
            "Blue Blue Japan small", "Nonnative small",
            # American military heritage
            "CPO jacket small", "N-1 deck jacket small", "M-65 field jacket small",
        ],
    },
    "knitwear": {
        "category_id": 28,
        "category_level": 2,
        "strings": [
            "Saint James wool", "Armor Lux wool", "Sunspel men",
            "Drumohr", "Inis Meain", "William Lockie",
            "Johnstons of Elgin", "N.Peal cashmere",
            "Loro Piana sweater", "Brunello Cucinelli sweater",
            # Additions
            "John Smedley small", "Ballantyne cashmere",
            "Pringle Scotland", "Malo cashmere", "Inverallan small",
            "Coogi small", "Fedeli", "Fedeli cashmere",
            # Generic cashmere knits. Category 28 already scopes to Men's
            # Clothing and the title filter drops L/XL/Large, so no gender or
            # size token is needed (and a size token like "small" only shrinks
            # recall — the search AND-matches every word).
            "cashmere sweater", "cashmere cardigan", "cashmere turtleneck",
            "alpaca sweater", "mohair sweater", "qiviut",
            # Brand-level sweep: French label, under-known in the US (good
            # arbitrage). Category 28 scopes to Men's Clothing; downstream
            # size/mens/fabric filters cull the rest.
            "Sandro",
        ],
    },
    "accessories": {
        "category_id": 28,
        "category_level": 2,
        "strings": [
            # Pocket squares (ties removed per user request)
            "Drake's pocket square", "Charvet pocket square",
        ],
    },
    "shirts": {
        "category_id": 28,
        "category_level": 2,
        "strings": [
            "Brioni shirt 15",
            "Kiton shirt 15",
            "Isaia shirt 15",
            "Stefano Ricci shirt 15",
            "Tom Ford shirt 15",
            "Zegna shirt 15",
            "Canali shirt 15",
            "Corneliani shirt 15",
            "Barba Napoli",
            "Finamore",
            "Borrelli",
            "Fray shirt 15",
            "Lorenzini",
            "Truzzi",
            "Charvet",
            "Hermes shirt 15",
            "Figaret",
            "Courtot",
            "Turnbull Asser",
            "Hilditch Key",
            "Harvie Hudson",
            "New Lingwood",
            "Emma Willis",
            "Budd Shirtmakers",
            "Thomas Pink shirt 15",
            "TM Lewin shirt 15",
            "Jermyn Street shirt 15",
            "Drake's shirt 15",
            "Eton shirt 15",
            "Stenströms shirt 15", "Stenstrom shirt 15",
            "Gitman",
            "Individualized Shirts",
            "Mercer Sons",
            "Kamakura",
            "Ascot Chang",
            "Barba shirt 15",
            "Sea Island cotton shirt 15",
            "oxford cloth shirt 15",
            "OCBD shirt 15",
            "broadcloth shirt 15",
            "poplin shirt 15",
            "pinpoint shirt 15",
            "linen shirt 15",
            "flannel shirt 15",
            "made in England shirt 15",
            "made in Italy shirt 15",
            "made in USA shirt 15",
            "made in France shirt 15",
        ],
    },
    "loungewear_basics": {
        # Low-frequency premium underwear / loungewear / base-layer / tee makers.
        # Plain brand searches in Men's Clothing; buyer screens hits manually.
        "category_id": 28,
        "category_level": 2,
        "strings": [
            "Hanro",
            "Zimmerli",
            "Sunspel",
            "Derek Rose",
            "Calida Switzerland",
            "Schiesser",
            "Mey",
            "Falke",
            "Majestic Filatures",
            "CDLP",
            "Hamilton and Hare",
            "Luca Faloni",
            "Patrick Assaraf",
            "Tekla",
            "Dagsmejan",
            "Merz b. Schwanen",
            "Lady White Co",
            "The White Briefs",
            "Lunya",
            "Turnbull Asser",
            "James Perse",
            "vintage padres",
            "silk robe",
            "men's silk robe",
        ],
    },
    "pants": {
        "category_id": 28,
        "category_level": 2,
        "strings": [
            # Italian (28 waist)
            "Zegna 28 trousers", "Canali 28 trousers",
            "Corneliani 28 trousers", "Giorgio Armani 28 trousers",
            "Armani Collezioni 28", "Incotex 28", "Zanella 28",
            "PT01 28", "PT Torino 28", "Berwich 28",
            "Rota 28", "Marco Pescarolo 28",
            # American
            "Ralph Lauren 28 pants", "Ralph Lauren 28 trousers",
            "Polo Ralph Lauren 28", "RRL 28",
            "Brooks Brothers 28 pants", "J Press 28", "J. Press 28",
            "Bill's Khakis 28", "Hertling 28", "Epaulet 28",
            "O'Connell's 28", "Southwick 28",
            # Fabric & origin
            "corduroy 28", "wool trousers 28",
            "flannel trousers 28", "pleated trousers 28",
            "made in Italy trousers 28", "made in USA trousers 28",
            "made in England trousers 28", "made in France trousers 28",
            "made in Japan trousers 28",
        ],
    },
    "avant_garde": {
        # Archive/avant-garde designer menswear. Thrift staff rarely recognize
        # these labels, so pieces land in regular listings instead of the
        # vetted/researched auction tier — the best sleeper bet in the brief.
        "category_id": 28,
        "category_level": 2,
        "strings": [
            "Yohji Yamamoto",
            "Comme des Garcons Homme Plus",
            "Comme des Garçons Homme Plus",
            "Issey Miyake Homme",
            "Issey Miyake Pleats Please",
            "Maison Margiela",
            "Margiela",
            "Raf Simons",
            "Helmut Lang",
            "Dries Van Noten",
        ],
    },
    "leather_goods": {
        "category_id": 28,
        "category_level": 2,
        "strings": [
            "Il Bisonte", "Il Bussetto", "Frank Clegg",
            "Tanner Goods", "Billykirk", "Ghurka",
        ],
    },
    "denim": {
        "category_id": 28,
        "category_level": 2,
        "strings": [
            "Evisu 28", "Studio D'Artisan 28", "The Flat Head 28",
            "Iron Heart 28", "Warehouse Co 28",
            "selvedge denim 28", "raw denim 28",
        ],
    },
    "eyewear": {
        # General/unscoped search — eyewear doesn't live under Men's Clothing.
        "category_id": 0,
        "category_level": 1,
        "strings": [
            "Moscot",
            "Persol",
        ],
    },
    "blankets": {
        "category_id": 0,
        "category_level": 1,
        "strings": [
            "cashmere throw",
            "cashmere blanket",
            "merino wool throw",
            "merino blanket",
            "alpaca throw",
            "alpaca blanket",
            "mohair throw",
            "mohair blanket",
            "Begg Co cashmere",
            "Johnstons of Elgin cashmere",
        ],
    },
    # ---- Finds: non-clothing searches, shown in their own viewer set ----------
    # Scored by assess_find() using FIND_RULES below, not the apparel rubric.
    "mahjong": {
        "category_id": 0,
        "category_level": 1,
        "strings": ["mahjong", "mah jongg", "mah-jongg", "bakelite mahjong", "antique mahjong"],
    },
    "needlepoint": {
        "category_id": 0,
        "category_level": 1,
        # Framed pictures are the target; subject matter is judged by eye.
        "strings": ["needlepoint", "vintage needlepoint", "framed needlepoint",
                    "needlepoint wall hanging", "needlepoint picture", "petit point"],
    },
    "audio": {
        "category_id": 0,
        "category_level": 1,
        "strings": ["Philips N2401", "N2401", "Philips N-2401", "phono cartridge", "Nakamichi",
                    "Luxman", "Thorens", "Tandberg", "Revox", "Stax headphones", "Stax earspeaker"],
    },
    "coffee": {
        "category_id": 0,
        "category_level": 1,
        "strings": ["siphon coffee", "Silex", "vacuum coffee", "Zassenhaus", "Cona coffee", "Cona"],
    },
    "ceramics": {
        "category_id": 0,
        "category_level": 1,
        "strings": ["Arabia Finland", "Bitossi", "Heath ceramics", "Eva Zeisel", "Russel Wright",
                    "Bennington Potters", "Rosenthal Studio", "Gustavsberg"],
    },
    "modernism": {
        "category_id": 0,
        "category_level": 1,
        "strings": ["Quistgaard", "Kosta Boda", "Holmegaard", "Wirkkala", "Sarpaneva", "Iittala",
                    "Cathrineholm", "Stelton", "Brionvega", "Videosphere", "Panton", "space age"],
    },
    "crystals": {
        "category_id": 0,
        "category_level": 1,
        "strings": ["crystal specimen", "mineral specimen", "quartz cluster", "amethyst geode",
                    "fluorite specimen"],
    },
    "postmodern": {
        "category_id": 0,
        "category_level": 1,
        "strings": ["postmodern", "post modern", "memphis milano", "memphis design", "sottsass",
                    "swid powell", "peter shire", "de lucchi", "matteo thun"],
    },
}

# Per-category rules for the Finds searches. SGW search matches substrings
# ("catalin" -> "Catalina"), so every title must contain `require`.
#   reject:    title patterns that are never wanted (pre-fetch skip)
#   boosts:    signals of a good example (each one raises the score)
#   penalties: signals of a weak example (lots, kits, modern plastic, ...)
_JEWELRY = r"rings?|earrings?|pendant|necklace|bracelet|brooch|jewelry|cuff|bolo|beads?|beaded"
FIND_RULES: dict[str, dict[str, Any]] = {
    "mahjong": {
        "require": r"mah[\s-]?j(?:on)?ongg?|mahjong",
        "reject": r"\b(?:pc|cd-?rom|dvd|video ?games?|windows|nintendo|wii|xbox|playstation|software"
                  r"|solitaire|book|playing cards|dominoe?s?|monopoly|risk|scrabble)\b",
        "boosts": [r"vintage", r"antique", r"bakelite", r"catalin", r"crisloid", r"\bbone\b", r"bamboo",
                   r"19[1-5]0s", r"wood(?:en)? (?:case|box)|drawers?", r"butterscotch", r"brass",
                   r"complete"],
        "penalties": [r"plastic", r"acrylic", r"melamine", r"\btravel\b", r"\bsealed\b", r"\bmini\b",
                      r"\blot\b"],
    },
    "needlepoint": {
        # Framed pictures only. Subject matter is deliberately NOT scored: a fun
        # subject (cats, holidays, oddities) is the point and needs a human eye.
        "require": r"needlepoint|petit[\s-]?point",
        "reject": rf"\b(?:{_JEWELRY}|turquoise|sterling|inlay|handbags?|bags?|totes?|wallets?|purses?|coach|belts?"
                  r"|loafers?|slippers?|shoes?|book|magazine|pattern|stand|yarn|floss"
                  r"|pillows?|cushions?|footstool|stool|chairs?|ottoman|bench|hairbrush|brush|mirror"
                  r"|compact|stockings?|ornaments?|coasters?|eyeglass|case|rug)\b",
        "boosts": [r"fram(?:ed|e)|shadow box|wall (?:art|hanging)|picture", r"vintage", r"antique",
                   r"\bwool\b", r"hand[\s-]?(?:stitched|made|worked)", r"finished", r"tapestry",
                   r"petit[\s-]?point", r"victorian|19th c|19[2-6]0s", r"bargello", r"folk art"],
        "penalties": [r"\bkits?\b", r"unfinished", r"\blot\b", r"printed|plastic canvas", r"canvas only"],
    },
    "audio": {
        # Small, shippable, bona fide hi-fi. Short names collide ("Stax" ->
        # Instax), so the maker must be a word in the title.
        "require": r"n\s*-?\s*2401|phono(?:graph)? cartridge|\bnakamichi\b|\bluxman\b|\bthorens\b"
                   r"|\btandberg\b|\brevox\b|\bstax\b",
        # Thorens also made music-box movements; "Stax" is also a soul label.
        "reject": r"instax|\bheadshell only\b|\bremote(?: control)? only\b|music ?box|musical|cuckoo"
                  r"|\bstein\b|figurine|movement|\brecords?\b|vinyl|\blp\b|45 ?rpm|blocks|building"
                  r"|surround|home theater|av receiver|audio video|soundbar|soundspace",
        "boosts": [r"working|tested|powers on|serviced", r"original (?:box|case)", r"manual", r"stylus",
                   r"vintage", r"japan|switzerland|norway|germany"],
        "penalties": [r"for parts|not working|untested|as[\s-]is|repair"],
    },
    "coffee": {
        # Vacuum/siphon brewers and good hand grinders. Proctor-Silex makes
        # ordinary drip machines; the vintage vacuum pots are "The Silex Co".
        "require": r"siphon|syphon|\bsilex\b|vacuum (?:coffee|brewer|pot)|zassenhaus|\bcona\b",
        "reject": r"proctor|airpot|dispenser|thermal|flask|dallah|\bdrip\b|keurig|tumbler|travel mug",
        "boosts": [r"vintage", r"glass|pyrex", r"complete|filter rod|stand|burner", r"burr", r"\bwood",
                   r"germany|england"],
        "penalties": [r"parts|broken|crack|(?:lid|top|bowl|bottom|pot) only"],
    },
    "ceramics": {
        "require": r"arabia|bitossi|heath ceramics|edith heath|zeisel|russel wright|bennington"
                   r"|rosenthal studio|studio[\s-]lin(?:e|ie)|gustavsberg",
        "reject": rf"\b(?:{_JEWELRY}|print|poster|book|catalog)\b",
        "boosts": [r"vintage", r"mid[\s-]?century|mcm|modernist|1950s|1960s|1970s",
                   r"aldo londi|kaj franck|ulla procop|birger kaipiainen|raija uosikkinen|stig lindberg"
                   r"|lisa larson|david gil|tapio wirkkala|bjorn wiinblad|hallcraft|iroquois|american modern",
                   r"signed", r"pitcher|vase|teapot|bowl|platter|tureen|figurine", r"set of|service for"],
        "penalties": [r"chip|crack|repair", r"\blot\b|grab bag",
                      r"\b24h\b|dishwasher safe"],  # Arabia's current everyday line
    },
    "modernism": {
        "require": r"quistgaard|kosta|holmegaard|wirkkala|sarpaneva|iittala|cathrineholm|catherineholm"
                   r"|stelton|brionvega|videosphere|\bpanton\b|space[\s-]age",
        "reject": rf"pantone|\b(?:{_JEWELRY}|sneakers?|shoes?|shirt|t-?shirt|dress|jacket|poster|book"
                  r"|toy|lego|costume|vinyl|lp|records?|cd|dvd)\b",
        "boosts": [r"vintage", r"mid[\s-]?century|mcm|1960s|1970s|\b60s\b|\b70s\b",
                   r"jens quistgaard|bertil vallien|jacob bang|tapio wirkkala|timo sarpaneva|kaj franck"
                   r"|grete prytz|verner panton|arne jacobsen|erik magnussen|per l[uü]tken",
                   r"\bteak\b|enamel|lotus|art glass", r"signed", r"lamp|radio|television|\btv\b|clock"],
        "penalties": [r"\blot\b|grab bag", r"chip|crack|dent|rust"],
    },
    "crystals": {
        "require": r"specimen|cluster|geode|matrix|mineral|fluorite|calcite|pyrite|tourmaline"
                   r"|smoky quartz|amethyst|quartz crystal",
        "reject": rf"\b(?:{_JEWELRY}|resin|faux|swarovski|waterford|lead crystal|stemware|glasses|vase"
                  r"|chandelier|figurine|crystal ball|wands?|10k|14k|18k|sterling)\b",
        "boosts": [r"on matrix|matrix", r"\blarge\b|\bhuge\b", r"\d+(?:\.\d+)?\s*(?:lbs?|pounds?|kg)",
                   r"brazil|arkansas|herkimer|madagascar|uruguay|morocco|mexico|namibia|pakistan"
                   r"|illinois|china|peru",
                   r"fluorite|tourmaline|aquamarine|smoky quartz|morion|pyrite|calcite|rhodochrosite"
                   r"|azurite|malachite|vanadinite|wulfenite|stibnite|celestite|apophyllite|stilbite",
                   r"museum|collector|display stand"],
        "penalties": [r"\blot\b", r"bundle", r"mixed", r"assorted", r"tumbled", r"dyed", r"\bbulk\b",
                      r"set of", r"chips?", r"kids|educational|science", r"polished stones"],
    },
    "postmodern": {
        "require": r"post[\s-]?modern|memphis|sottsass|swid powell|peter shire|de lucchi|matteo thun"
                   r"|du pasquier",
        "reject": r"memphis (?:tn|tennessee|grizzlies|tigers|belle|blues)|university of memphis|elvis"
                  rf"|graceland|\b(?:{_JEWELRY}|sweatshirt|t-?shirt|shirt|jacket|dress|pants|sneakers?|shoes?|poster"
                  r"|book)\b",
        "boosts": [r"\blamps?\b|lighting|sconce", r"vase|vessel", r"ceramic|pottery|porcelain",
                   r"glass(?:ware)?", r"1980s|\b80s\b", r"marble|terrazzo", r"sculpture|sculptural",
                   r"italy|italian", r"sottsass|swid powell|shire|de lucchi|thun|memphis milano|alessi",
                   r"geometric", r"halogen|neon"],
        "penalties": [r"reproduction|replica|inspired", r"\blot\b"],
    },
}

# Everything shown in Adam's separate "Finds" viewer set (blankets moved here).
FINDS_CATEGORIES = {"blankets", *FIND_RULES}

# ---------------------------------------------------------------------------
# Exceptional-maker rule: size 15.5 only accepted for these makers
# ---------------------------------------------------------------------------
EXCEPTIONAL_MAKERS_15_5 = {
    "charvet", "hermes", "hermès", "turnbull", "asser", "brioni", "kiton",
    "borrelli", "finamore", "barba", "fray",
}

# Brands always sold in EU / Japanese numeric sizing — a bare "44" in the title
# is a reliable IT/EU 44 (≈ US 34), so the jacket filter reads their numbers as
# IT even without an explicit "IT"/"EU" marker.
EU_SIZED_BRANDS = {
    "beams", "comoli", "scye", "camoshita", "cifonelli",
}

# Italian luxury brands where "44" in title means IT44 (≈ US 34–36) — acceptable
ITALIAN_LUXURY = {
    "canali", "corneliani", "zegna", "armani", "brioni", "kiton", "isaia",
    "boglioli", "sartorio", "caruso", "loro piana", "brunello", "cucinelli",
    "belvest", "attolini", "cantarelli",
}


# ---------------------------------------------------------------------------
# Pre-fetch title filter — runs before get_detail(), saves API calls
# ---------------------------------------------------------------------------

def _reject_alpha_size(t: str, prefix: str = ""):
    """Reject men's tops alpha-sizes above Small (L / XL / XXL / Large / Medium /
    M) appearing anywhere in a lowercased title. Buyer wears Small, so S / XS /
    Small / XXS are never rejected. Returns (True, reason) or None.

    Shared by shirts, knitwear, the tailoring dress-shirt branch, and loungewear
    so every apparel-top category rejects big sizes identically."""
    if re.search(r'\b(?:size\s+|sz\.?\s+)?(?:xx?l|2xl|3xl|x-large|xx-large|'
                 r'2x-large|2x\b|3x\b)\b', t):
        return True, f"{prefix}size XL/XXL — too large"
    if re.search(r'\b(?:size\s+|sz\.?\s+)(?:large|medium)\b', t):
        return True, f"{prefix}size Large/Medium — too large"
    if re.search(r'\b(?:size\s+|sz\.?\s+)l\b(?!ong|arge|t\.?d)', t):
        return True, f"{prefix}size L — too large"
    if re.search(r'[-–|]\s*(?:size\s+)?(?:large|l)\s*$', t):
        return True, f"{prefix}size L/Large — too large"
    if re.search(r"\bmen'?s\s+(?:size\s+)?(?:l|large|medium|m)\b(?!ong|arge)", t):
        return True, f"{prefix}Men's size L/Large/M/Medium — too large"
    if re.search(r'\b(?:size\s+|sz\.?\s+)m\b(?!\s*\d)', t):
        return True, f"{prefix}size M — too large"
    if re.search(r'\b(?:xl|xxl|large|l)\s*$', t):
        return True, f"{prefix}trailing size L/XL/Large — too large"
    if re.search(r'\bm\s*$', t):
        return True, f"{prefix}trailing size M — too large"
    if _freestanding_large_re.search(t):
        return True, f"{prefix}free-standing Large — too large"
    if _freestanding_l_re.search(t):
        return True, f"{prefix}free-standing L — too large"
    return None


def _reject_shirt_neck(t: str, prefix: str = ""):
    """Reject dress shirts with a US neck of 16 inches or larger. Buyer wears neck
    15 (15.5 for exceptional makers, resolved later in assess()). A 15 / 15.5
    anywhere in the title clears the reject. Returns (True, reason) or None."""
    if re.search(r'\b1[6-8](?:\.5)?\b', t) and not re.search(r'\b15(?:\.5)?\b', t):
        return True, f'{prefix}dress shirt neck 16"+ — too large'
    return None


# Bottoms vs jackets, for the category-agnostic waist reject below. "shorts"
# plural only (so "short sleeve" isn't a bottom); jacket terms exempt a piece so
# "34" stays a chest size for tailoring.
_bottom_garment_re = re.compile(
    r'\b(?:trousers?|pants?|chinos?|slacks?|jeans|shorts|joggers?|sweatpants?|cargos?)\b', re.I)
_jacket_garment_re = re.compile(
    r'\b(?:blazer|sport\s*coat|sportcoat|suit(?:\s+jacket)?|overcoat|topcoat|'
    r'peacoat|chesterfield|trench(?:\s*coat)?|jacket)\b', re.I)


def _reject_bottom_waist(t: str) -> tuple[bool, str] | None:
    """Reject any trouser/short whose waist isn't the buyer's 28 — regardless of
    which search group surfaced it (pants, loungewear_basics, tailoring, ...).
    Ranges span 30-69 to cover EU/IT designer sizing. Jackets are exempt."""
    if not _bottom_garment_re.search(t) or _jacket_garment_re.search(t):
        return None
    # Explicit waist formats first (so "34x28" is caught before the 28 keep-guard)
    if re.search(r'\b(?:[3-6][0-9])x\d{2}\b', t):
        return True, "trouser waist too large (30+)"
    if re.search(r'\bw(?:[3-6][0-9])\b', t):
        return True, "trouser waist too large (W30+)"
    if re.search(r'\bsize\s+(?:[3-6][0-9])\s*[x×]', t):
        return True, "trouser waist too large"
    # Buyer's 28 present as a real waist -> keep (guards the bare-number rule)
    if re.search(r'\b28\b|\bw28\b|\b28x\d{2}\b', t):
        return None
    if re.search(r'\b(?:size\s+|sz\.?\s+)(?:[3-6][0-9])\b', t):
        return True, "trouser waist likely too large (30+)"
    if re.search(r'\b(?:[3-6][0-9])[sr]\b', t):
        return True, "trouser waist size code too large (30R+)"
    if re.search(r'(?<!\d)(?:3[02-9]|[4-6][0-9])(?!\d)', t):
        return True, "trouser waist too large (30+)"
    return None


def pre_fetch_reject(category: str, title: str) -> tuple[bool, str]:
    """Return (should_skip, reason) based on title alone before fetching detail."""
    t = title.lower()

    # Finds: must actually mention the thing; skip known junk. None of the
    # apparel size rules below apply.
    rules = FIND_RULES.get(category)
    if rules:
        if not re.search(rules["require"], t):
            return True, f"{category}: title doesn't mention it"
        m = re.search(rules["reject"], t)
        if m:
            return True, f"{category}: not wanted ({m.group(0)})"
        return False, ""

    # Eyewear (checked before the brand reject: "Silver Arrow" hinges are not
    # Arrow shirts). SGW matches "persol" inside "SuperSole" (Red Wing boots); also
    # skip cases sold without glasses.
    if category == "eyewear":
        if not re.search(r"\b(?:persol|moscot)\b", t):
            return True, "eyewear: brand not in title"
        if re.search(r"\bcase\b", t) and not re.search(r"sunglass|glasses|frames?|eyewear\b(?! case)", t):
            return True, "eyewear: case only"
        return False, ""

    # Hard brand reject — applies to all categories
    for brand in REJECT_BRANDS:
        if brand in t:
            return True, f"reject brand: {brand}"

    # Fake shearling (mall-brand "faux shearling/sheepskin" jackets)
    if re.search(r"\bfaux\b", t) and re.search(r"shearling|sheepskin", t):
        return True, "faux shearling"

    # Bottoms waist reject — category-agnostic (any group can surface a trouser)
    r = _reject_bottom_waist(t)
    if r:
        return r

    # ---- BLANKETS -------------------------------------------------------------
    if category == "blankets" and re.search(r"\bpillow\b", t):
        return True, "pillow, not a blanket/throw"

    # ---- SHOES ---------------------------------------------------------------
    if category == "shoes":
        grade, why = shoe_size_grade(t)
        if grade == "wrong":
            return True, f"shoe size outside target: {why}"

    # ---- SHIRTS & KNITWEAR ---------------------------------------------------
    if category in ("shirts", "knitwear"):
        # Reject alpha sizes above Small (L/XL/XXL/Large/Medium/M); S/XS pass.
        r = _reject_alpha_size(t)
        if r:
            return r
        # Dress shirts also reject US neck 16"+ (knitwear has no neck size).
        if category == "shirts":
            r = _reject_shirt_neck(t)
            if r:
                return r

    # ---- LOUNGEWEAR / BASICS -------------------------------------------------
    # Polos, tees, henleys, sweaters, robes, undershirts — alpha-sized tops.
    if category == "loungewear_basics":
        # James Perse uses its own numeric sizing 0-5 (0=XS, 1=S, 2=M, 3=L,
        # 4=XL, 5=XXL). Buyer is a 0, so keep 0/1 and reject an explicit size
        # 2-5. Require a "size"/"sz" prefix so model numbers like "MKQ3970"
        # aren't read as a size.
        if "james perse" in t and re.search(r'\b(?:size\s+|sz\.?\s+)[2-5]\b', t):
            return True, "James Perse size 2-5 (M/L/XL/XXL) — too large"
        r = _reject_alpha_size(t)
        if r:
            return r

    # ---- WORKWEAR ------------------------------------------------------------
    if category == "workwear":
        if re.search(
            r'\b(?:xx?l|2xl|3xl|x-large|xx-large|2x-large|2x\b|3x\b)\b', t
        ):
            return True, "workwear size XL/XXL — too large"
        if re.search(r'\b(?:size\s+|sz\.?\s+)(?:xl|large)\b', t):
            return True, "workwear size XL/Large — too large"
        if re.search(r'[-–,\s]xl\s*$', t):
            return True, "workwear size XL — too large"
        if re.search(r'\b(?:size\s+|sz\.?\s+)(?:large|medium)\b', t):
            return True, "workwear size Large/Medium — too large"
        if re.search(r'\b(?:size\s+|sz\.?\s+)(?:l|m)\b(?!\s*\d)', t):
            return True, "workwear size L/M — too large"
        if re.search(r'[-–|]\s*(?:size\s+)?(?:large|l)\s*$', t):
            return True, "workwear size L/Large — too large"
        if re.search(r"\bmen'?s\s+(?:size\s+)?(?:large|medium|xl|xxl|l|m)\b(?!ong|arge|\s*\d)", t):
            return True, "workwear Men's L/M/Large/XL — too large"
        # Free-standing "Large"/"L" anywhere in the title (not just "size L"
        # or trailing), e.g. "Carhartt Large Duck Jacket", "Dickies L Coverall".
        if _freestanding_large_re.search(t):
            return True, "workwear free-standing Large — too large"
        if _freestanding_l_re.search(t):
            return True, "workwear free-standing L — too large"

    # ---- PANTS ---------------------------------------------------------------
    if category == "pants":
        # Explicit waist × inseam format: 30x32, 32x30, 34x32, 36x32 …
        if re.search(r'\b(?:3[0-9]|4[0-9])x\d{2}\b', t):
            return True, "pants waist too large (30+)"
        # W30, W32, W34 … format
        if re.search(r'\bw(?:3[0-9]|4[0-9])\b', t):
            return True, "pants waist too large (W30+)"
        # "Size 36x", "34 x 32" style
        if re.search(r'\bsize\s+(?:3[0-9]|4[0-9])\s*[x×]', t):
            return True, "pants waist too large"

    # ---- TAILORING / OUTERWEAR -----------------------------------------------
    if category == "tailoring_outerwear":
        # Only hard-reject when we can confirm it's a jacket/coat (not a pants or tie)
        is_jacket = bool(re.search(
            r'\b(?:blazer|sport\s*coat|suit(?:\s+jacket)?|overcoat|topcoat|'
            r'peacoat|chesterfield|trench(?:\s*coat)?|jacket)\b', t
        ))
        # Bottoms: 34 is the buyer's JACKET (chest) size, never a pants waist
        # (buyer waist = 28). Include shorts/jeans/joggers/cargos so a bottom
        # pulled in by a tailoring query can't have its waist read as a jacket
        # size. "and not is_jacket" keeps genuine jackets (e.g. "jean jacket")
        # on the jacket path.
        # NB: "shorts" plural only — "shorts?" would match "short" in
        # "short sleeve shirt" and misroute tops into the trouser branch.
        is_trouser = bool(re.search(
            r'\b(?:trousers?|pants?|chinos?|slacks?|jeans|shorts|joggers?|sweatpants?|cargos?)\b', t
        )) and not is_jacket
        if is_jacket and not is_trouser:
            # Strip pants waist×inseam dimensions before jacket size checks
            # so "42S 34x28" doesn't count "34" as a valid jacket size.
            tj = re.sub(r'\b\d{2}x\d{2}\b', ' ', t)
            # Alpha size on a jacket ("Blazer Size L") means Large → too big.
            # A bare standalone "L" is Long (e.g. "34 L"), so reject only
            # explicit alpha sizes here, never a lone "L".
            if re.search(r'\b(?:2xl|3xl|xx-large|2x-large|xxl)\b', tj):
                return True, "jacket size 2XL+ — too large"
            # Reject only L/XL/XXL/Large. XS / S / M are kept — soft & knit
            # jackets run S/M/L and a US 34 chest sits in that S–M range.
            if (re.search(r'\b(?:size\s+|sz\.?\s+)(?:xl|xxl|large|l)\b(?!\s*\d)', tj)
                    or re.search(r'\b(?:xl|xxl|x-large|large)\b', tj)):
                return True, "jacket alpha size L/XL/Large — too large"
            # Numbered sizing. Buyer is US 34 = IT/EU 44 (IT/EU number = US + 10).
            # Keep US 33-35 and EXPLICITLY IT/EU-marked 43-45; reject the rest.
            # A bare "42"/"44" with no IT/EU marker is read as US (too big).
            it_eu = (re.search(r'\b(?:it|ital(?:y|ian)?|eu|euro(?:pean)?)\s*-?\s*(\d{2})\b', tj)
                     or re.search(r'\b(\d{2})\s*(?:it\b|ital|eu\b|euro)', tj))
            eu_brand = any(b in tj for b in EU_SIZED_BRANDS)
            # Allow a single trailing cut-code letter so sizes like "50C"
            # (Italian corto/short) or "42R"/"44L" still parse as the number.
            nums = [int(x) for x in re.findall(r'\b(\d{2})(?=[a-z]?\b)', tj)]
            if it_eu:
                n = int(it_eu.group(1))
                if not (43 <= n <= 45):
                    return True, f"IT/EU jacket {n} (buyer IT 44) — wrong size"
            elif eu_brand:
                # Always EU/JP-numbered brand: read its number as IT/EU (44 ok).
                # Upper bound 80 so oversized labels like "68R" aren't skipped.
                sizes = [n for n in nums if 36 <= n <= 80]
                if sizes and not any(43 <= n <= 45 for n in sizes):
                    return True, f"EU-sized brand jacket {sizes[0]} (buyer IT 44) — wrong size"
            else:
                # Bare or R/S/L-suffixed numbers, read as US drop sizing.
                # Upper bound 80 so a "68R" (which exceeded the old 60 cap and
                # slipped through as an in-range 'Buy') is caught.
                jacket_nums = [n for n in nums if 30 <= n <= 80]
                if jacket_nums and not any(33 <= n <= 35 for n in jacket_nums):
                    return True, "jacket size outside US 33-35 (no IT/EU marker) — wrong size"
        # Any non-jacket, non-trouser top here — dress shirt, polo, or a knit
        # (e.g. an alpaca/cashmere sweater a seller filed under tailoring) —
        # gets the tops alpha-size filter: reject L/XL/Large/M, keep S/XS.
        if not is_jacket and not is_trouser:
            r = _reject_alpha_size(t)
            if r:
                return r
        # Dress shirts pulled in by Italian brand searches (e.g. "Zegna 42"):
        # "42" here is a EUROPEAN COLLAR size (42cm ≈ neck 16.5"), not a jacket.
        # Buyer wears neck 15 (≈38cm); reject collar 41cm+ unless neck 15/15.5 present.
        is_shirt = bool(re.search(r'\b(?:dress\s*shirt|button[\s-]?up|button[\s-]?down|sport\s*shirt|shirt)\b', t)) and not is_jacket
        if is_shirt:
            r = _reject_shirt_neck(t)
            if r:
                return r
            if re.search(r'\b(?:4[1-9]|5[0-2])\b', t) and not re.search(r'\b(?:15|15\.5|38|39|40)\b', t):
                return True, "dress shirt EU collar 41cm+ — neck too large"
        if is_trouser:
            # Ranges span 30-69 so EU/IT-sized designer trousers (Zegna 52,
            # Canali 62, Armani 58 …) are rejected too — buyer waist is US 28
            # (≈ IT 44), so any 30+ waist number is too large regardless of
            # US-vs-EU sizing convention.
            if re.search(r'\b(?:[3-6][0-9])x\d{2}\b', t):
                return True, "trouser waist too large (30+)"
            # "Size 36", "Size 52", "Size 62" = waist, reject if not 28
            if re.search(r'\bsize\s+(?:[3-6][0-9])\b', t) and not re.search(r'\bsize\s+28\b|\b28x\b|\bw28\b', t):
                return True, "trouser waist likely too large (30+)"
            # "36R", "58R" style waist/length size code on trouser = reject
            if re.search(r'\b(?:[3-6][0-9])[sr]\b', t) and not re.search(r'\b28[sr]?\b', t):
                return True, "trouser waist size code too large (30R+)"
            # bare number 30-69 anywhere in a trouser title = waist size, reject
            if re.search(r'(?<!\d)(?:3[02-9]|[4-6][0-9])(?!\d)', t) and not re.search(r'(?<!\d)28(?!\d)', t):
                return True, "trouser waist too large (30+)"

    return False, ""


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Candidate:
    item_id: int
    category: str
    query: str
    search_url: str
    title: str
    url: str
    sgw_category: str
    mens_verification: str
    listing_mode: str
    current_price: Any
    buy_now_price: Any
    shipping_price: Any
    handling_price: Any
    end_time: str
    remaining_time: str
    size: str
    measurements: str
    material: str
    condition_notes: str
    pickup_status: str
    location: str
    image_urls: list[str]
    description_text: str
    live_verified: bool
    match_reasons: list[str] = field(default_factory=list)
    red_flags: list[str] = field(default_factory=list)
    scores: dict[str, int] = field(default_factory=dict)
    total_score: float = 0.0
    recommendation: str = "Skip"


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def clean_text(value: Any) -> str:
    if not value:
        return ""
    if not isinstance(value, str):
        value = json.dumps(value)
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.I)
    value = re.sub(r"</p>|</li>|</div>", "\n", value, flags=re.I)
    value = re.sub(r"<[^>]+>", " ", value)
    value = html.unescape(value)
    return re.sub(r"\s+", " ", value).strip()


def normalize_image_url(image_server: str, path: str) -> str:
    path = path.replace("\\", "/").strip()
    if not path:
        return ""
    if path.startswith("http"):
        return path
    return image_server.rstrip("/") + "/" + path.lstrip("/")


def search_url(search_text: str, category_id: int) -> str:
    cat = f"&c={category_id}&catIds={category_id}" if category_id else ""
    return (
        f"https://shopgoodwill.com/categories/listing"
        f"?st={quote_plus(search_text)}{cat}&p=1&ps=40&layout=grid"
    )


def default_query(
    search_text: str,
    page: int,
    page_size: int,
    category_id: int = 0,
    category_level: int = 1,
) -> dict[str, Any]:
    return {
        "isSize": False,
        "isWeddingCatagory": "false",
        "isMultipleCategoryIds": False,
        "isFromHeaderMenuTab": False,
        "layout": "grid",
        "searchText": search_text.replace('"', ""),
        "selectedGroup": "",
        "selectedCategoryIds": str(category_id) if category_id else "",
        "selectedSellerIds": "",
        "lowPrice": "0",
        "highPrice": "999999",
        "searchBuyNowOnly": "",
        "searchPickupOnly": "false",
        "searchNoPickupOnly": "false",
        "searchOneCentShippingOnly": "false",
        "searchDescriptions": "false",
        "searchClosedAuctions": "false",
        "closedAuctionEndingDate": datetime.now().strftime("%-m/%-d/%Y"),
        "closedAuctionDaysBack": "7",
        "searchCanadaShipping": "false",
        "searchInternationalShippingOnly": "false",
        "sortColumn": "1",
        "sortDescending": "false",
        "savedSearchId": 0,
        "useBuyerPrefs": "true",
        "searchUSOnlyShipping": "false",
        "categoryLevelNo": str(category_level),
        "categoryLevel": category_level,
        "categoryId": category_id,
        "partNumber": "",
        "catIds": str(category_id) if category_id else "",
        "page": page,
        "pageSize": page_size,
    }


def has_any(text: str, terms: set[str]) -> list[str]:
    lower = text.lower()
    found: set[str] = set()
    for term in terms:
        escaped = re.escape(term.lower()).replace(r"\ ", r"\s+")
        if re.search(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])", lower):
            found.add(term)
    return sorted(found)


# ---------------------------------------------------------------------------
# API calls
# ---------------------------------------------------------------------------

def search_items(
    session: requests.Session,
    query: str,
    page_size: int,
    pages: int,
    category_id: int,
    category_level: int,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for page in range(1, pages + 1):
        resp = _request_with_backoff(
            session, "POST", f"{API_ROOT}/Search/ItemListing",
            json=default_query(query, page, page_size, category_id, category_level),
        )
        data = resp.json()
        page_items = data.get("searchResults", {}).get("items", []) or []
        items.extend(page_items)
        if len(page_items) < page_size:
            break
        time.sleep(0.1)
    return items


def get_detail(session: requests.Session, item_id: int) -> dict[str, Any]:
    resp = _request_with_backoff(
        session, "GET", f"{API_ROOT}/itemDetail/GetItemDetailModelByItemId/{item_id}",
    )
    return resp.json()


# SGW rate-limits bursts with 403s and has brief outages (5xx, dropped
# connections). Pressing on keeps a block alive, so pause and retry once before
# giving up on the request. If the pause stops helping (a hard block or long
# outage), stop pausing so the run fails fast instead of taking hours.
BACKOFF_SECONDS = 60
RETRY_STATUSES = {403, 500, 502, 503, 504}
MAX_FAILED_BACKOFFS = 5
_failed_backoffs = 0


def _send(session: requests.Session, method: str, url: str,
          **kwargs: Any) -> requests.Response | Exception:
    try:
        return session.request(method, url, timeout=30, **kwargs)
    except (requests.ConnectionError, requests.Timeout) as exc:
        return exc


def _retryable(result: requests.Response | Exception) -> bool:
    return isinstance(result, Exception) or result.status_code in RETRY_STATUSES


def _request_with_backoff(session: requests.Session, method: str, url: str,
                          **kwargs: Any) -> requests.Response:
    global _failed_backoffs
    result = _send(session, method, url, **kwargs)
    if _retryable(result) and _failed_backoffs < MAX_FAILED_BACKOFFS:
        why = type(result).__name__ if isinstance(result, Exception) else result.status_code
        print(f"  {why} from SGW; pausing {BACKOFF_SECONDS}s before retry", flush=True)
        time.sleep(BACKOFF_SECONDS)
        result = _send(session, method, url, **kwargs)
        if _retryable(result):
            _failed_backoffs += 1
        else:
            _failed_backoffs = 0
    if isinstance(result, Exception):
        raise result
    result.raise_for_status()
    return result


def fetch_item_html(session: requests.Session, item_id: int) -> str:
    resp = session.get(f"{ITEM_ROOT}/{item_id}", timeout=30)
    resp.raise_for_status()
    return resp.text


# ---------------------------------------------------------------------------
# Field extraction
# ---------------------------------------------------------------------------

def extract_matches(patterns: list[str], text: str) -> str:
    found: list[str] = []
    for pattern in patterns:
        for match in re.findall(pattern, text, flags=re.I):
            value = " ".join(match) if isinstance(match, tuple) else match
            value = re.sub(r"\s+", " ", value).strip(" :;-")
            if value and value.lower() not in {x.lower() for x in found}:
                found.append(value)
    return "; ".join(found[:10])


def extract_fields(detail: dict[str, Any]) -> tuple[str, str, str, str]:
    text = clean_text(detail.get("description"))
    combined = text + " " + (detail.get("title") or "")
    size = extract_matches([
        r"\b(?:US Size|Size|Tagged Size|Neck|Waist|W)\s*:?\s*([0-9]{1,2}(?:\.[05])?(?:\s?[A-Z])?)",
        r"\b(36S|36R|36|Italian 44|EU 44|44R|Small|size small|15\.5|15|28x30|28x32|W28|28 waist)\b",
    ], combined)
    measurements = extract_matches([
        r"\b(pit(?: to pit)?|p2p|chest|shoulder|sleeve|length|waist|inseam|rise)\s*:?\s*([0-9]{1,2}(?:\.[0-9])?(?:\s?(?:in|inch|\"))?)",
        r"\b([0-9]{1,2}(?:\.[0-9])?)\s?(?:in|inch|\")\s+(pit|chest|shoulder|sleeve|length|waist|inseam)",
    ], text)
    material = extract_matches([
        r"\b(?:Material|Upper Material|Fabric|Shell|Composition)\s*:?\s*([A-Za-z /%.-]{3,80})",
        r"\b(cashmere|camel hair|camelhair|harris tweed|tweed|wool|linen|silk|alpaca|mohair|merino|corduroy|shell cordovan|calfskin|leather|cotton|moleskin)\b",
    ], text)
    condition = extract_matches([
        r"\b(?:Condition)\s*:?\s*([A-Za-z /%.,'-]{3,120})",
        r"\b(stain(?:s|ing)?|hole(?:s)?|moth|odor(?:s)?|yellowing|wear|scuff(?:s|ing)?|tear(?:s)?|damage|missing button(?:s)?|pre-owned|used)\b",
    ], text)
    return size, measurements, material, condition


# ---------------------------------------------------------------------------
# Men's verification
# ---------------------------------------------------------------------------

def mens_status(
    category: str,
    detail: dict[str, Any],
    size: str,
    measurements: str,
) -> tuple[str, list[str]]:
    if category in FINDS_CATEGORIES:
        return "Men's", ["not gendered apparel"]
    if category == "eyewear":
        t = (detail.get("title") or "").lower()
        if re.search(r"\b(?:women'?s|ladies)\b", t):
            return "Likely Women's", ["women's in title"]
        return "Men's", ["eyewear is unisex unless the title says otherwise"]

    cat_text = (
        clean_text(detail.get("categoryParentList"))
        + " "
        + clean_text(detail.get("categoryBreadCrumbs"))
    )
    text = " ".join([
        detail.get("title") or "",
        clean_text(detail.get("description")),
        cat_text,
        size,
        measurements,
    ]).lower()

    evidence: list[str] = []
    likely_women = False
    uncertain = False

    if re.search(r"\bmen'?s\b|\bmens\b", text):
        evidence.append("men's term in title/category/description")
    if "men's clothing" in text or "shoes men's" in text or "men's shoes" in text:
        evidence.append("ShopGoodwill men's category confirmed")
    if re.search(r"\bwomen'?s\b|\bwomens\b|\blad(y|ies)\b|\bgirl\b|\byouth\b", text):
        evidence.append("women's/youth term found")
        likely_women = True
    if re.search(
        r"\b(pump|pumps|heels|high heel|kitten heel|block heel|chunky heel|"
        r"wedge heel|stiletto heel|stiletto|skirt|gown|blouse|petite)\b", text
    ):
        evidence.append("women-coded garment term found")
        likely_women = True
    if category == "shoes" and re.search(r"\b8\s?(aaaa|aaa|aa|b)\b|\bsize 38\b", text):
        evidence.append("size format commonly women's")
        uncertain = True
    if category in {"shirts", "tailoring_outerwear", "pants", "workwear", "knitwear"} \
            and "women" not in text \
            and not re.search(r"\bmen'?s\b|\bmens\b|men's clothing", text):
        evidence.append("men's wording not explicit")
        uncertain = True
    if category == "pants" \
            and re.search(r"\binseam\s*:?\s*28\b", text) \
            and not re.search(r"\b(w28|28 waist|waist\s*:?\s*28|28x\d{2})\b", text):
        evidence.append("28 may be inseam not waist")
        uncertain = True

    if likely_women:
        return "Likely Women's", evidence
    if uncertain:
        return "Uncertain", evidence
    if evidence:
        return "Men's", evidence
    return "Likely Men's", ["no women's signals; fit/category signals compatible with menswear"]


def listing_mode(detail: dict[str, Any]) -> str:
    if detail.get("isStock"):
        return "Stock / Buy Now"
    if detail.get("buyNowPrice") or detail.get("discountedBuyNowPrice"):
        return "Auction with Buy Now"
    if detail.get("isAuction"):
        return "Auction"
    return "not verified"


# ---------------------------------------------------------------------------
# Scoring / assessment
# ---------------------------------------------------------------------------

def assess(
    category: str,
    title: str,
    query: str,
    detail: dict[str, Any],
    size: str,
    measurements: str,
    material: str,
    condition: str,
    verified_mens_status: str,
) -> tuple[list[str], list[str], dict[str, int], str]:
    text = " ".join([
        title,
        clean_text(detail.get("description")),
        clean_text(detail.get("categoryParentList")),
        clean_text(detail.get("categoryBreadCrumbs")),
        size, measurements, material, condition,
    ]).lower()
    if category in FIND_RULES:
        return assess_find(category, title, text, detail)

    reasons: list[str] = []
    red_flags: list[str] = []
    brands = has_any(text, QUALITY_BRANDS)
    fabrics = has_any(text, FABRIC_TERMS)
    mall = has_any(text, MALL_BRANDS)

    if brands:
        reasons.append("maker match: " + ", ".join(brands[:5]))
    if fabrics:
        reasons.append("fabric match: " + ", ".join(fabrics[:5]))

    # --- fit ---
    fit = 3
    size_text = " ".join([title, size, measurements]).lower()
    shoe_grade, shoe_why = shoe_size_grade(size_text, text) if category == "shoes" else ("unknown", "")
    # Strip waist×inseam pants dimensions (e.g. "34x28", "34x30") before checking
    # jacket sizes — otherwise pants dimensions masquerade as jacket size matches.
    jacket_text = re.sub(r'\b\d{2}x\d{2}\b', ' ', text)
    if category == "shoes" and shoe_grade == "fit":
        fit = 8
        reasons.append(f"shoe size in target: {shoe_why}")
    elif category == "shoes" and shoe_grade in ("near", "check_tag"):
        fit = 7
    elif category in {"tailoring_outerwear", "workwear"} and _jacket_accept_re.search(jacket_text):
        fit = 8
        reasons.append(
            "tailoring size in target range ("
            + "/".join(BUYER_PROFILE["jacket_sizes_us"])
            + " / IT" + "/".join(BUYER_PROFILE["jacket_sizes_it"]) + ")"
        )
    elif category == "pants" and re.search(
        rf'\b({re.escape(_pants_waist)} waist|w{re.escape(_pants_waist)}|'
        rf'{re.escape(_pants_waist)}x\d\d|\b{re.escape(_pants_waist)}\b)\b', text
    ):
        fit = 8
        reasons.append(f"waist in target range ({_pants_waist}\")")
    elif category in {"shirts", "knitwear"} and re.search(
        rf'\b({re.escape(_shirt_neck)}|{re.escape(_body_size)})\b', text
    ):
        # Neck exception size only accepted for exceptional makers
        if re.search(rf'\b{re.escape(_shirt_neck_exception)}\b', text):
            if any(m in text for m in EXCEPTIONAL_MAKERS_15_5):
                fit = 8
                reasons.append(f"exceptional maker at {_shirt_neck_exception} neck — valid exception")
            else:
                fit = 2
                red_flags.append("15.5 neck — not an exceptional maker (size out of primary range)")
        else:
            fit = 8
            reasons.append("shirt/knit size in target range (15 neck)")
    elif category == "blankets":
        fit = 7
        reasons.append("blanket sizing is not body-fit dependent")
    elif category == "eyewear":
        fit = 7
        reasons.append("eyewear: no body size to match")

    # --- price ---
    current_price = detail.get("currentPrice") or 0
    buy_now = detail.get("discountedBuyNowPrice") or detail.get("buyNowPrice") or 0
    visible_price = buy_now if buy_now else current_price
    if visible_price and visible_price <= 30:
        price_value = 8
    elif visible_price and visible_price <= 75:
        price_value = 6
    elif visible_price and visible_price > 150:
        price_value = 3
    else:
        price_value = 5

    quality = min(10, 3 + min(len(brands), 3) * 2 + min(len(fabrics), 3))
    rarity = min(10, 3 + len(brands) + len(fabrics))
    taste = min(10, 4 + len(fabrics) + (2 if brands else 0))
    risk = 7

    # --- penalise ---
    if mall:
        red_flags.append("low-upside brand: " + ", ".join(mall))
        quality = min(quality, 4)
    if verified_mens_status in {"Uncertain", "Likely Women's"}:
        red_flags.append(f"men's verification: {verified_mens_status}")
        fit = min(fit, 3 if verified_mens_status == "Uncertain" else 1)
    if re.search(r"\b(women|womens|women's|ladies|lady|girl|youth)\b", text) and category not in {"blankets", "eyewear"}:
        red_flags.append("possible women's listing")
        fit = min(fit, 2)
    if category == "shoes":
        if re.search(r"\b(shoe tree|wallet|handbag|purse|heel|pump)\b", title.lower()):
            red_flags.append("non-shoe result in shoe search")
            fit = min(fit, 2)
        if not re.search(r"\b(shoe|shoes|loafer|oxford|derby|boot|brogue|monk|moc|sneaker|dress)\b", text):
            red_flags.append("shoe type not confirmed in detail")
            fit = min(fit, 2)
        if shoe_grade == "near":
            red_flags.append(f"half size off: {shoe_why}")
        elif shoe_grade == "check_tag":
            red_flags.append(f"check tag: {shoe_why}")
        elif shoe_grade == "wrong":
            red_flags.append(f"shoe size appears outside target: {shoe_why}")
            fit = min(fit, 2)
        elif shoe_grade == "unknown":
            red_flags.append("target shoe size not confirmed")
            fit = min(fit, 3)
    if detail.get("pickupOnly") or detail.get("storePickupOnly"):
        red_flags.append("pickup-only")
        risk -= 3
    if re.search(r"\b(stain|hole|moth|odor|yellowing|damage|tear)\b", text):
        red_flags.append("condition issue mentioned")
        risk -= 2
    if not size and category not in {"blankets", "eyewear"}:
        red_flags.append("size not confirmed in detail text")
        fit = min(fit, 4)
    if not material and category in {"tailoring_outerwear", "workwear", "pants", "shirts", "blankets", "knitwear"}:
        red_flags.append("fabric/material not confirmed")

    maker_quality = min(10, 2 + min(len(brands), 4) * 2)
    fabric_quality = min(10, 2 + min(len(fabrics), 5) * 2)
    scores = {
        "fit_likelihood": max(1, min(10, fit)),
        "fabric_quality": max(1, min(10, fabric_quality)),
        "maker_quality": max(1, min(10, maker_quality)),
        "condition": max(1, min(10, risk)),
        "value": max(1, min(10, price_value)),
        "rarity_upside": max(1, min(10, rarity)),
        "quiet_taste_fit": max(1, min(10, taste)),
    }

    avg = sum(scores.values()) / len(scores)
    severe = any(
        marker in flag
        for flag in red_flags
        for marker in ["women", "youth", "non-shoe", "Uncertain", "pickup-only"]
    )
    if severe:
        recommendation = "Skip"
    elif avg >= 7.3:
        recommendation = "Buy"
    elif avg >= 5.8:
        recommendation = "Watch"
    elif avg >= 4.8:
        recommendation = "Need measurements"
    else:
        recommendation = "Skip"
    # A half-size-off or check-the-tag shoe is ranked below a sure fit but
    # never hidden: if it would have listed as a full fit, keep it visible.
    if (recommendation == "Skip" and not severe and category == "shoes"
            and shoe_grade in ("near", "check_tag")
            and avg + (8 - scores["fit_likelihood"]) / len(scores) >= 4.8):
        recommendation = "Need measurements"

    if not reasons:
        reasons.append("keyword match only; detail page has limited supporting evidence")
    return reasons, red_flags, scores, recommendation


def _price_value(detail: dict[str, Any]) -> int:
    current_price = detail.get("currentPrice") or 0
    buy_now = detail.get("discountedBuyNowPrice") or detail.get("buyNowPrice") or 0
    p = buy_now if buy_now else current_price
    if p and p <= 30:
        return 8
    if p and p <= 75:
        return 6
    if p and p > 150:
        return 3
    return 5


def _find_value(detail: dict[str, Any]) -> int:
    # A great mahjong set is worth $300; price shouldn't swamp the signals.
    p = detail.get("discountedBuyNowPrice") or detail.get("buyNowPrice") or detail.get("currentPrice") or 0
    return 6 if p <= 75 else 5 if p <= 300 else 4


def assess_find(
    category: str, title: str, text: str, detail: dict[str, Any],
) -> tuple[list[str], list[str], dict[str, int], str]:
    """Score a non-clothing Find on its category's boosts/penalties.

    Same score keys and thresholds as assess(), so totals sort together.
    A relevant listing with no signals either way lands at ~5.0 (Maybe);
    each boost lifts it, each penalty (lot, kit, plastic...) sinks it.
    """
    rules = FIND_RULES[category]
    t = title.lower()
    # Signals come from the title only: descriptions are long and full of
    # boilerplate ("vintage", "wool" turn up in almost every one).
    boosts = [m.group(0) for rx in rules["boosts"] if (m := re.search(rx, t))]
    penalties = [m.group(0) for rx in rules["penalties"] if (m := re.search(rx, t))]
    reasons = [f"{category} match"]
    red_flags: list[str] = []
    if boosts:
        reasons.append("good signs: " + ", ".join(boosts[:6]))
    if penalties:
        red_flags.append("weak signs: " + ", ".join(penalties[:4]))

    condition = 7
    if re.search(r"\b(?:chip(?:ped|s)?|crack(?:ed|s)?|missing|broken|damage[d]?|repair(?:ed)?)\b", text):
        red_flags.append("condition issue mentioned")
        condition -= 2
    if detail.get("pickupOnly") or detail.get("storePickupOnly"):
        red_flags.append("pickup-only")
        condition -= 3

    nb, np_ = len(boosts), len(penalties)
    scores = {
        "fit_likelihood": 8,                                   # matched the search
        "fabric_quality": max(1, min(10, 3 + 2 * min(nb, 3) - 2 * np_)),
        "maker_quality": max(1, min(10, 3 + 2 * min(nb, 3))),
        "condition": max(1, min(10, condition)),
        "value": _find_value(detail),
        "rarity_upside": max(1, min(10, 3 + nb - 2 * np_)),
        "quiet_taste_fit": max(1, min(10, 6 - 3 * np_)),
    }
    avg = sum(scores.values()) / len(scores)
    if "pickup-only" in red_flags:
        rec = "Skip"
    elif avg >= 7.3:
        rec = "Buy"
    elif avg >= 5.8:
        rec = "Watch"
    elif avg >= 4.8:
        rec = "Need measurements"   # shown as "Maybe" in the Finds view
    else:
        rec = "Skip"
    return reasons, red_flags, scores, rec


# ---------------------------------------------------------------------------
# Candidate builder
# ---------------------------------------------------------------------------

def build_candidate(
    category: str,
    query: str,
    item: dict[str, Any],
    detail: dict[str, Any],
) -> Candidate:
    item_id = int(detail.get("itemId") or item.get("itemId"))
    title = detail.get("title") or item.get("title") or ""
    size, measurements, material, condition = extract_fields(detail)
    verified_mens_status, mens_evidence = mens_status(category, detail, size, measurements)
    image_server = detail.get("imageServer") or ""
    image_paths = (detail.get("imageUrlString") or item.get("imageURL") or "").split(";")
    image_urls = [
        normalize_image_url(image_server, p)
        for p in image_paths
        if normalize_image_url(image_server, p)
    ]
    pickup_bits = []
    if detail.get("pickupOnly") or detail.get("storePickupOnly"):
        pickup_bits.append("pickup only")
    elif detail.get("sellerAllowPickup"):
        pickup_bits.append("pickup available")
    if detail.get("noInternationalShippingMessage"):
        pickup_bits.append(detail["noInternationalShippingMessage"])
    location = ", ".join(
        x for x in [detail.get("pickupCity"), detail.get("pickupState"), detail.get("pickupZip")] if x
    )
    reasons, red_flags, scores, recommendation = assess(
        category, title, query, detail, size, measurements, material, condition, verified_mens_status
    )
    reasons.extend(f"men's check: {e}" for e in mens_evidence[:2])
    total_score = round(sum(scores.values()) / len(scores), 2)
    live_verified = (
        not bool(detail.get("isItemEndTimeExpire"))
        or bool(detail.get("buyNowPrice") or detail.get("discountedBuyNowPrice"))
    )
    return Candidate(
        item_id=item_id,
        category=category,
        query=query,
        search_url=search_url(query, SEARCH_GROUPS[category]["category_id"]),
        title=title,
        url=f"{ITEM_ROOT}/{item_id}",
        sgw_category=(
            clean_text(detail.get("categoryParentList"))
            or clean_text(detail.get("categoryBreadCrumbs"))
            or item.get("catFullName")
            or "not verified"
        ),
        mens_verification=verified_mens_status,
        listing_mode=listing_mode(detail),
        current_price=detail.get("currentPrice"),
        buy_now_price=detail.get("discountedBuyNowPrice") or detail.get("buyNowPrice"),
        shipping_price=detail.get("shippingPrice") or "not verified",
        handling_price=detail.get("handlingPrice") or "not verified",
        end_time=detail.get("endTime") or item.get("endTime") or "",
        remaining_time=detail.get("remainingTime") or item.get("remainingTime") or "",
        size=size or "not verified",
        measurements=measurements or "not verified",
        material=material or "not verified",
        condition_notes=condition or "not verified",
        pickup_status="; ".join(pickup_bits) or "not verified",
        location=location or "not verified",
        image_urls=image_urls,
        description_text=clean_text(detail.get("description")),
        live_verified=live_verified,
        match_reasons=reasons,
        red_flags=red_flags,
        scores=scores,
        total_score=total_score,
        recommendation=recommendation if live_verified else "Skip",
    )


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def candidate_row(c: Candidate) -> dict[str, Any]:
    row = c.__dict__.copy()
    row["image_urls"] = " | ".join(c.image_urls)
    row["match_reasons"] = " | ".join(c.match_reasons)
    row["red_flags"] = " | ".join(c.red_flags)
    for k, v in c.scores.items():
        row[f"score_{k}"] = v
    row.pop("scores")
    return row


def write_report(
    candidates: list[Candidate],
    output_dir: Path,
    search_log: list[dict[str, Any]],
) -> None:
    top = sorted(
        [c for c in candidates if c.live_verified and c.recommendation in {"Buy", "Watch"} and c.mens_verification in {"Men's", "Likely Men's"}],
        key=lambda c: c.total_score, reverse=True,
    )[:20]
    maybe = sorted(
        [c for c in candidates if c.live_verified and c.recommendation == "Need measurements" and c.mens_verification in {"Men's", "Likely Men's"}],
        key=lambda c: c.total_score, reverse=True,
    )[:25]
    rejected = sorted(
        [c for c in candidates if c not in top and c not in maybe],
        key=lambda c: c.total_score, reverse=True,
    )[:40]

    lines = [
        "# ShopGoodwill Menswear Hunt",
        "",
        f"Generated: {datetime.now().isoformat(timespec='seconds')}",
        f"Verified item-detail pages: {len(candidates)}",
        f"Atomic search strings run: {len(search_log)}",
        f"Strings with live results: {sum(1 for e in search_log if e.get('count', 0) > 0)}",
        "",
        "## Top Picks",
    ]
    if not top:
        lines.append("No verified Buy/Watch picks met the scoring threshold.")
    for i, c in enumerate(top, 1):
        lines += [
            f"### {i}. [{c.title}]({c.url})",
            f"- **Item ID:** {c.item_id}",
            f"- **Search string:** `{c.query}`",
            f"- **Category:** {c.category}; {c.sgw_category}",
            f"- **Men's verification:** {c.mens_verification}",
            f"- **Score:** {c.total_score}/10 — **{c.recommendation}**",
            f"- **Listing:** {c.listing_mode}",
            f"- **Price:** current ${c.current_price} / Buy Now ${c.buy_now_price or 0} / shipping {c.shipping_price} / handling {c.handling_price}",
            f"- **Ends:** {c.end_time} PT — remaining {c.remaining_time or 'not verified'}",
            f"- **Size:** {c.size}",
            f"- **Measurements:** {c.measurements}",
            f"- **Material:** {c.material}",
            f"- **Condition:** {c.condition_notes}",
            f"- **Location:** {c.location}; {c.pickup_status}",
            f"- **Why it matches:** {'; '.join(c.match_reasons)}",
            f"- **Red flags:** {'; '.join(c.red_flags) if c.red_flags else 'none'}",
            f"- **Images:** {'; '.join(c.image_urls[:3]) if c.image_urls else 'none'}",
            "",
        ]

    lines.append("## Maybe / Need Measurements")
    for c in maybe:
        lines.append(
            f"- [{c.title}]({c.url}) — {c.total_score}/10, {c.mens_verification}, "
            f"`{c.query}`, size: {c.size}, material: {c.material}; "
            f"flags: {'; '.join(c.red_flags) or 'none'}"
        )

    lines += ["", "## Rejected But Notable"]
    for c in rejected:
        lines.append(
            f"- [{c.title}]({c.url}) — {c.total_score}/10, {c.mens_verification}, "
            f"`{c.query}`; {'; '.join(c.red_flags) or 'lower score'}"
        )

    (output_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# Categories that get their own separate CSV (non-clothing / home goods)
NON_CLOTHING_CATEGORIES = set(FINDS_CATEGORIES)


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


def save_outputs(
    candidates: list[Candidate],
    output_dir: Path,
    search_log: list[dict[str, Any]],
) -> None:
    all_rows = [candidate_row(c) for c in candidates]
    (output_dir / "candidates.json").write_text(json.dumps(all_rows, indent=2), encoding="utf-8")

    clothing_rows = [r for r in all_rows if r["category"] not in NON_CLOTHING_CATEGORIES]
    write_csv(clothing_rows, output_dir / "candidates.csv")

    # Separate CSV per non-clothing category
    for cat in NON_CLOTHING_CATEGORIES:
        cat_rows = [r for r in all_rows if r["category"] == cat]
        if cat_rows:
            write_csv(cat_rows, output_dir / f"{cat}.csv")
        try:
            import openpyxl
            from openpyxl.styles import Font, PatternFill, Alignment

            colors = {"Buy": "C6EFCE", "Watch": "FFEB9C", "Need measurements": "DDEBF7"}

            def make_sheet(wb_obj: Any, title: str, sheet_rows: list[dict[str, Any]]) -> None:
                ws = wb_obj.create_sheet(title=title)
                if not sheet_rows:
                    return
                headers = list(sheet_rows[0].keys())
                for col, h in enumerate(headers, 1):
                    cell = ws.cell(row=1, column=col, value=h)
                    cell.fill = PatternFill("solid", fgColor="1F4E79")
                    cell.font = Font(bold=True, color="FFFFFF")
                    cell.alignment = Alignment(wrap_text=False)
                for row_idx, row in enumerate(sheet_rows, 2):
                    fill_color = colors.get(row.get("recommendation", ""))
                    for col, h in enumerate(headers, 1):
                        cell = ws.cell(row=row_idx, column=col, value=row[h])
                        if fill_color:
                            cell.fill = PatternFill("solid", fgColor=fill_color)
                for col in ws.columns:
                    max_len = max((len(str(c.value or "")) for c in col), default=0)
                    ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 60)

            # Clothing workbook
            wb = openpyxl.Workbook()
            wb.remove(wb.active)
            make_sheet(wb, "Clothing", clothing_rows)
            wb.save(output_dir / "candidates.xlsx")

            # Non-clothing workbook (one sheet per category)
            non_clothing = [r for r in all_rows if r["category"] in NON_CLOTHING_CATEGORIES]
            if non_clothing:
                wb2 = openpyxl.Workbook()
                wb2.remove(wb2.active)
                for cat in NON_CLOTHING_CATEGORIES:
                    cat_rows = [r for r in non_clothing if r["category"] == cat]
                    if cat_rows:
                        make_sheet(wb2, cat.capitalize(), cat_rows)
                wb2.save(output_dir / "blankets_home.xlsx")
        except ImportError:
            pass  # openpyxl not installed; CSV is the fallback
    write_report(candidates, output_dir, search_log)


def save_evidence(
    session: requests.Session,
    candidates: list[Candidate],
    output_dir: Path,
    limit: int,
) -> None:
    evidence_dir = output_dir / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    top = [
        c for c in sorted(candidates, key=lambda c: c.total_score, reverse=True)
        if c.recommendation in {"Buy", "Watch"} and c.live_verified
    ][:limit]
    by_id = {c.item_id: c for c in candidates}
    for c in top:
        try:
            html_text = fetch_item_html(session, c.item_id)
            (evidence_dir / f"{c.item_id}.html").write_text(html_text, encoding="utf-8")
        except Exception:
            pass  # item may have ended or returned an error; skip silently
        (evidence_dir / f"{c.item_id}.txt").write_text(
            json.dumps(candidate_row(by_id[c.item_id]), indent=2), encoding="utf-8"
        )
        time.sleep(0.2)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="ShopGoodwill menswear hunter.")
    parser.add_argument("--output", default="runs/latest")
    parser.add_argument("--per-query", type=int, default=10)
    parser.add_argument("--pages-per-query", type=int, default=1)
    parser.add_argument("--max-detail", type=int, default=2000)
    parser.add_argument("--evidence-limit", type=int, default=20)
    args = parser.parse_args()

    script_dir = Path(__file__).resolve().parent
    output_dir = Path(args.output)
    if not output_dir.is_absolute():
        output_dir = script_dir / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    session = requests.Session()
    session.headers.update(API_HEADERS)

    seen: set[int] = set()
    candidates: list[Candidate] = []
    search_log: list[dict[str, Any]] = []
    total_strings = sum(len(g["strings"]) for g in SEARCH_GROUPS.values())
    done = 0

    for category, group in SEARCH_GROUPS.items():
        cat_id = int(group["category_id"])
        cat_level = int(group["category_level"])
        for query in group["strings"]:
            done += 1
            try:
                items = search_items(session, query, args.per_query, args.pages_per_query, cat_id, cat_level)
                search_log.append({
                    "category": category,
                    "query": query,
                    "search_url": search_url(query, cat_id),
                    "count": len(items),
                })
                if items:
                    print(f"[{done}/{total_strings}] {category}: '{query}' → {len(items)} results")
            except Exception as exc:
                search_log.append({"category": category, "query": query, "error": str(exc)})
                print(f"[{done}/{total_strings}] {category}: '{query}' → ERROR: {exc}")
                continue
            for item in items:
                item_id = int(item.get("itemId") or 0)
                if not item_id or item_id in seen:
                    continue
                seen.add(item_id)
                if len(candidates) >= args.max_detail:
                    break
                title = item.get("title") or ""
                skip, skip_reason = pre_fetch_reject(category, title)
                if skip:
                    search_log.append({
                        "category": category, "query": query,
                        "item_id": item_id, "pre_fetch_skip": skip_reason, "title": title,
                    })
                    continue
                try:
                    detail = get_detail(session, item_id)
                    # Post-detail reject: re-run the title-level size rules against
                    # title + the STRUCTURED size field (not measurements, whose
                    # numbers collide with sizes). Catches oversized items whose
                    # size lives only in the detail, e.g. a suit "56"/"38R" with a
                    # size-free title.
                    d_size, _d_meas, _dm, _dc = extract_fields(detail)
                    post_skip, post_reason = pre_fetch_reject(category, f"{title} {d_size}")
                    if post_skip:
                        search_log.append({
                            "category": category, "query": query,
                            "item_id": item_id, "post_fetch_skip": post_reason, "title": title,
                        })
                        time.sleep(0.15)
                        continue
                    candidate = build_candidate(category, query, item, detail)
                    candidates.append(candidate)
                except Exception as exc:
                    search_log.append({
                        "category": category, "query": query,
                        "item_id": item_id, "detail_error": str(exc),
                    })
                time.sleep(0.15)
            if len(candidates) >= args.max_detail:
                break
        if len(candidates) >= args.max_detail:
            break

    candidates.sort(key=lambda c: c.total_score, reverse=True)
    save_outputs(candidates, output_dir, search_log)
    save_evidence(session, candidates, output_dir, args.evidence_limit)
    (output_dir / "search_log.json").write_text(json.dumps(search_log, indent=2), encoding="utf-8")
    print(f"\nDone. {len(candidates)} candidates → {output_dir}")


if __name__ == "__main__":
    main()
