"""Turn OCR'd text into structured listing fields.

Best-effort regex/line parsers. The screenshot is expected to contain at least
an address and an apartment name; anything else is a bonus.
"""
import re

STREET_TYPES = (
    r"(?:St|Street|Ave|Avenue|Blvd|Boulevard|Dr|Drive|Rd|Road|Ln|Lane|Ct|Court|"
    r"Way|Pl|Place|Ter|Terrace|Pkwy|Parkway|Hwy|Highway|Cir|Circle|Sq|Square|"
    r"Loop|Trail|Walk|Row|Glen|Heights|Point|Aly|Alley)"
)

# A street address must sit on a *single* OCR line: only spaces/tabs may
# separate its parts, never newlines. Otherwise a match that begins on the
# clock ("2:44") swallows several lines down to the real address, which then
# wins simply because it is longer.
_ADDRESS_RE = re.compile(
    r"(?<![\d:/])"
    r"(?P<num>\d{1,6})[ \t]+"
    r"(?:(?P<quad>N|S|E|W|NE|NW|SE|SW)\.?[ \t]+)?"
    r"(?P<street>[A-Za-z0-9][A-Za-z0-9'.\-]*(?:[ \t]+[A-Za-z0-9][A-Za-z0-9'.\-]*){0,4}?)"
    r"[ \t]+(?P<type>" + STREET_TYPES + r")\b\.?"
    r"(?:[ \t]*,?[ \t]*(?:Unit|Apt|Ste|Suite|#)[ \t]*[A-Za-z0-9-]+)?",
    re.I,
)

# "Portland, OR 97217" — city optional, zip optional. Used to complete an
# address from the end of its own line or from the line just below it.
_CITY_STATE_ZIP = re.compile(
    r"(?P<city>[A-Za-z][A-Za-z.'-]*(?:[ \t]+[A-Za-z][A-Za-z.'-]*)*)[ \t]*,?[ \t]*"
    r"(?P<state>[A-Za-z]{2})\b[ \t]*"
    r"(?P<zip>\d{5}(?:-\d{4})?)?"
)

_US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS",
    "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK",
    "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV",
    "WI", "WY", "DC",
}


def _ordinal_fix(word):
    """'16Th' -> '16th' (keep ordinal suffixes lowercase)."""
    return re.sub(r"(\d)(Th|St|Nd|Rd)\b", lambda m: m.group(1) + m.group(2).lower(), word)


def _city_state_zip(fragment):
    """Return {'city','state','zip'} parsed from a 'City, ST ZIP' fragment."""
    if not fragment:
        return None
    for m in _CITY_STATE_ZIP.finditer(fragment):
        d = m.groupdict()
        state = (d["state"] or "").upper()
        if state in _US_STATES:
            city = (d["city"] or "").strip().strip(",")
            return {"city": city, "state": state, "zip": (d["zip"] or "")}
    # Fall back to a bare ZIP if the state got misread by OCR.
    mz = re.search(r"\b(\d{5})(?:-\d{4})?\b", fragment)
    if mz:
        return {"city": "", "state": "", "zip": mz.group(1)}
    return None


def extract_address(text):
    """Extract the most likely street address from an OCR dump.

    Parsed line by line so a stray number (a clock, a map scale) can't swallow
    neighbouring lines. City/state/zip are completed from the same line, or
    from the line immediately below when Zillow wraps them onto their own line.
    """
    if not text:
        return ""
    lines = [ln.strip() for ln in text.splitlines()]

    best = None
    best_score = -1
    for i, line in enumerate(lines):
        if not line:
            continue
        for m in _ADDRESS_RE.finditer(line):
            d = m.groupdict()
            street = (d["street"] or "").strip()
            if not re.search(r"[A-Za-z]", street):
                continue
            if street.lower() in {"view", "maps", "map", "legal", "street"}:
                continue

            csz = _city_state_zip(line[m.end():])
            if not csz and i + 1 < len(lines):
                csz = _city_state_zip(lines[i + 1])

            score = min(len(street), 24)
            if csz:
                score += 100 if csz["zip"] else 0
                score += 20 if csz["state"] else 0
                score += 10 if csz["city"] else 0
            if d["quad"]:
                score += 1
            if score <= best_score:
                continue

            base = " ".join(
                p for p in [
                    d["num"],
                    (d["quad"] or "").upper(),
                    _ordinal_fix(street.title()),
                    d["type"].title(),
                ] if p
            )
            suffix = ""
            if csz:
                if csz["city"]:
                    suffix += ", " + csz["city"].title()
                if csz["state"]:
                    suffix += ", " + csz["state"].upper()
                if csz["zip"]:
                    suffix += " " + csz["zip"]
            best = base + suffix
            best_score = score
    return best or ""


def extract_price(text):
    """Return monthly price as an int, or None."""
    if not text:
        return None
    m = re.search(r"\$\s?([\d,]{3,})(?:\.\d{2})?", text)
    if not m:
        m = re.search(r"\b([\d,]{3,})\s*(?:/mo|/month|per\s*month)\b", text, re.I)
    if m:
        return int(m.group(1).replace(",", ""))
    return None


def extract_beds_baths(text):
    """Return (beds, baths) floats; each may be None."""
    if not text:
        return None, None
    beds = baths = None
    m = re.search(
        r"\b(\d+(?:\.\d+)?)\s*(?:bd|bed|beds|br)\b[^0-9]{0,20}?\b(\d+(?:\.\d+)?)\s*(?:ba|bath|baths)\b",
        text,
        re.I,
    )
    if m:
        return float(m.group(1)), float(m.group(2))
    mb = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:bd|bed|beds|br)\b", text, re.I)
    if mb:
        beds = float(mb.group(1))
    mt = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:ba|bath|baths)\b", text, re.I)
    if mt:
        baths = float(mt.group(1))
    return beds, baths


def extract_sqft(text):
    """Return square footage as an int, or None."""
    if not text:
        return None
    m = re.search(
        r"([\d,]{2,})\s*(?:sq\.?\s?ft|sqft|square\s*feet|ft\s*²|ft²)", text, re.I
    )
    if not m:
        # Tolerate OCR misreads of "sqft" (e.g. "sąft") — any s..ft token.
        m = re.search(r"([\d,]{2,})\s*[sS].{0,2}?ft\b", text)
    if m:
        return int(m.group(1).replace(",", ""))
    return None


def extract_url(text):
    """Return a Zillow URL if one is visible in the text (e.g. browser bar)."""
    if not text:
        return ""
    m = re.search(r"https?://(?:www\.)?zillow\.com/[^\s\"'<>]+", text, re.I)
    if m:
        return m.group(0).rstrip(".,;:)")
    return ""


# Map chrome, buttons, and Zillow UI text that must never be mistaken for a
# building name ("Tour", "Legal" from "Maps Legal", "ST. JOHNS", etc.).
_NAME_JUNK = re.compile(
    r"(street view|\bmaps\b|\blegal\b|zillow|\$|/mo|/month|sq\.?\s?ft|sqft|"
    r"\bhttp\b|square feet|\btour\b|request a tour|\bmessage\b|\bapply\b|"
    r"apply now|special offer|accepts zillow|price may not|this building|"
    r"\bfavorite\b|\bshare\b|\bsave\b|\bfor rent\b|"
    r"forest park|macleay park|ridge trail|willamette|washington park)",
    re.I,
)

# Common OCR misspellings of "Apartment(s)" in Zillow building names.
_NAME_FIXES = (
    ("Aparments", "Apartments"),
    ("Aparment", "Apartment"),
    ("Aptments", "Apartments"),
    ("Aptment", "Apartment"),
)


def clean_name(line):
    s = (line or "").strip()
    # Drop anything that isn't a letter/digit/space or common name punctuation,
    # which removes OCR crud like the verified tick reading as "©", "ⓘ", "✓".
    s = re.sub(r"[^\w\s&'.\-]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    # A lone trailing letter left over from an icon ("The Savona J").
    s = re.sub(r"\s+[A-Za-z]$", "", s).strip()
    s = s.strip(" -.,;:")
    for bad, good in _NAME_FIXES:
        s = s.replace(bad, good)
    return s


_clean_name = clean_name  # backwards-compatible alias



# Names that are really map chrome or Zillow buttons — safe to clear on re-parse.
_JUNK_NAMES = {
    "legal", "tour", "message", "apply", "apply now", "save", "share",
    "street view", "maps", "special offer", "apartment for rent",
    "st. johns", "st johns", "washington park", "willamette river",
    "forest park", "macleay park", "ridge trail",
}


def is_junk_name(s):
    """True if a stored name is obviously map chrome / a button, not a building."""
    t = (s or "").strip().strip("•·|").strip()
    if not t:
        return True
    if t.lower() in _JUNK_NAMES:
        return True
    alpha = re.sub(r"[^A-Za-z]", "", t)
    if alpha and alpha.isupper() and len(t.split()) <= 3:
        return True
    return False


def _plausible_name(line, address):
    """True if a single OCR line looks like a building name, not map chrome."""
    s = line.strip()
    if not (3 <= len(s) <= 60):
        return False
    if _NAME_JUNK.search(s):
        return False
    if re.search(r"\d", s):
        return False
    if any(ch in s for ch in "•·|"):
        return False
    letters = sum(1 for c in s if c.isalpha())
    if letters < 3 or letters / len(s) < 0.6:
        return False
    if address and s.lower() in address.lower():
        return False
    words = s.split()
    if len(words) < 2:
        return False
    # ALL-CAPS short labels are usually neighborhoods / map text ("ST. JOHNS").
    alpha = re.sub(r"[^A-Za-z]", "", s)
    if alpha and alpha.isupper() and len(words) <= 3:
        return False
    return True


def _address_anchor(address):
    """Return (leading number, street word) used to locate the address line."""
    if not address:
        return "", ""
    base = address.split(",")[0].strip()
    num_m = re.match(r"\d+", base)
    num = num_m.group(0) if num_m else ""
    toks = base.split()
    key = toks[-2] if len(toks) >= 2 else ""
    return num, key


def extract_name(text, address=None):
    """Best-effort apartment/building name from an OCR dump.

    Zillow shows the building name directly above the address, so prefer that
    line (walking up a few lines past map chrome). Falls back to the best
    plausible line elsewhere, or "" when the screenshot shows only a map.
    """
    all_lines = [ln.strip() for ln in (text or "").splitlines()]
    lines = [(i, ln) for i, ln in enumerate(all_lines) if ln]
    if not lines:
        return ""

    num, key = _address_anchor(address)
    addr_pos = None
    if key:
        key_low = key.lower()
        for idx, ln in lines:
            if key_low in ln.lower() and (not num or num in ln):
                addr_pos = idx
                break
        if addr_pos is None:
            for idx, ln in lines:
                if key_low in ln.lower():
                    addr_pos = idx
                    break

    if addr_pos is not None:
        seen = 0
        for idx, ln in reversed(lines):
            if idx >= addr_pos:
                continue
            seen += 1
            if _plausible_name(ln, address):
                return _clean_name(ln)
            if seen >= 4:
                break
        # Nothing name-like near the address — don't guess from map chrome.
        return ""

    # No address anchor: fall back to the best plausible line anywhere.
    candidates = [ln for _, ln in lines if _plausible_name(ln, address)]
    if not candidates:
        return ""
    candidates.sort(key=lambda s: (len(s.split()), len(s)), reverse=True)
    return _clean_name(candidates[0])


def extract_fields(text):
    """Parse everything we can from an OCR dump."""
    address = extract_address(text)
    price = extract_price(text)
    beds, baths = extract_beds_baths(text)
    sqft = extract_sqft(text)
    url = extract_url(text)
    name = extract_name(text, address)
    return {
        "address": address or "",
        "name": name,
        "price": price,
        "beds": beds,
        "baths": baths,
        "sqft": sqft,
        "zillow_url": url or "",
    }
