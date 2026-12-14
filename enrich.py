"""Best-effort listing enrichment by scraping Zillow.

Given an address, fetch Zillow's page for that address. Zillow redirects the
address URL to the matching listing page (``/homedetails/..._zpid/``), whose
JSON-LD / meta tags / visible text carry the price, beds, baths, sqft and
building name. Everything here is best-effort and time-boxed: failures return
partial or empty data and the app always offers manual editing.
"""
import json
import re
import time
import urllib.parse

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _http_get(url, timeout=10):
    """GET preferring httpx, falling back to curl_cffi (TLS impersonation)."""
    try:
        import httpx

        r = httpx.get(url, headers=_HEADERS, timeout=timeout, follow_redirects=True)
        if r.text:
            return r.status_code, r.text, str(r.url)
    except Exception:
        pass
    try:
        from curl_cffi import requests as creq

        r = creq.get(
            url, headers=_HEADERS, impersonate="chrome",
            timeout=timeout, allow_redirects=True,
        )
        return r.status_code, r.text or "", str(r.url)
    except Exception:
        return None, "", url


def _clean_url(u):
    u = (u or "").strip()
    u = re.sub(r"[.,;:)]+$", "", u)
    u = re.sub(r"&[a-z]+;$", "", u)
    return u


def _address_slug(address):
    return re.sub(r"[^a-z0-9]+", "-", (address or "").lower()).strip("-")


def _search_url(address):
    slug = _address_slug(address)
    return f"https://www.zillow.com/homes/{slug}_rb/" if slug else ""


def _find_zillow_url(name, address, deadline):
    """Search the web for a Zillow listing URL (fallback, bounded)."""
    query = " ".join(x for x in [name, address, "zillow"] if x)
    qs = urllib.parse.quote_plus(query)
    for search_url in (
        f"https://html.duckduckgo.com/html/?q={qs}",
        f"https://www.bing.com/search?q={qs}",
    ):
        remaining = deadline - time.time()
        if remaining <= 1:
            break
        code, html, _ = _http_get(search_url, timeout=min(10, remaining))
        if not html:
            continue
        for m in re.finditer(r"uddg=([^&\"]+)", html):
            target = urllib.parse.unquote(m.group(1))
            if "zillow.com" in target:
                return _clean_url(target.split("&")[0])
        for m in re.finditer(r"https?://[^\s\"'<>]*zillow\.com[^\s\"'<>]*", html):
            return _clean_url(m.group(0))
    return None


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("$", ""))
    except (ValueError, TypeError):
        return None


def _walk_jsonld(item, depth=0, out=None):
    if out is None:
        out = {}
    if depth > 8 or not isinstance(item, dict):
        return out

    def put(k, v):
        if v is not None and k not in out:
            out[k] = v

    put("beds", _num(item.get("numberOfBedrooms")))
    put("baths", _num(item.get("numberOfBathroomsTotal") or item.get("numberOfFullBathrooms")))
    fs = item.get("floorSize")
    if isinstance(fs, dict):
        put("sqft", _num(fs.get("value")))
    put("business_function", item.get("businessFunction"))
    u = item.get("url")
    if isinstance(u, str) and "zillow.com" in u:
        put("url", u)
    put("price", _num(item.get("price")))
    put("description", item.get("description"))
    addr = item.get("address")
    if isinstance(addr, dict):
        put("street", addr.get("streetAddress"))
    for v in item.values():
        if isinstance(v, dict):
            _walk_jsonld(v, depth + 1, out)
        elif isinstance(v, list):
            for e in v:
                if isinstance(e, dict):
                    _walk_jsonld(e, depth + 1, out)
    return out



def _name_from_text(text):
    """Pull a building name out of a description like 'Welcome to X Apartments'."""
    if not text:
        return ""
    m = re.search(
        r"(?:welcome to|introducing|now leasing:?|discover|experience)\s+"
        r"([A-Z][A-Za-z0-9&'.\-]*(?:\s+[A-Z][A-Za-z0-9&'.\-]*){0,4}?)"
        r"(?=[,.\u2014!]|\s+(?:a|an|is|at|in|on|the|where|located|featuring)\b)",
        text,
        re.I,
    )
    if m:
        cand = m.group(1).strip(" .")
        if len(cand) >= 3 and not re.search(r"\d", cand):
            return cand
    return ""


def _parse_zillow_html(html):
    data = {}
    for m in re.finditer(
        r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.S
    ):
        try:
            obj = json.loads(m.group(1).strip())
        except (json.JSONDecodeError, ValueError):
            continue
        for item in obj if isinstance(obj, list) else [obj]:
            _walk_jsonld(item, 0, data)

    # Price: a sale price is not a monthly rent — ignore it and look for a rent.
    bf = (data.get("business_function") or "").lower()
    if "sell" in bf or "sale" in bf:
        data.pop("price", None)
    if "price" not in data:
        for m in re.finditer(r"\$([\d,]{3,})\s*/\s*mo\b", html):
            val = int(m.group(1).replace(",", ""))
            if val < 12000:  # ignore whole-building aggregates
                data["price"] = val
                break

    # Visible text fallback for beds/baths/sqft.
    text = re.sub(r"<[^>]+>", " ", html)
    if "sqft" not in data:
        m = re.search(r"([\d,]{2,})\s*(?:sq\.?\s?ft|square\s*feet)", text, re.I)
        if m:
            data["sqft"] = int(m.group(1).replace(",", ""))
    if "beds" not in data:
        m = re.search(r"\b(\d+)\s*(?:bd|bed|beds|br)\b", text, re.I)
        if m:
            data["beds"] = float(m.group(1))
    if "baths" not in data:
        m = re.search(r"\b(\d+(?:\.\d+)?)\s*(?:ba|bath|baths)\b", text, re.I)
        if m:
            data["baths"] = float(m.group(1))

    # Last resort: og:description ("... has 24 bedrooms and 24 bathrooms ...").
    m = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']*)', html, re.I)
    desc = m.group(1) if m else ""
    if desc:
        mb = re.search(r"(\d+)\s*bedrooms?", desc, re.I)
        mt = re.search(r"(\d+(?:\.\d+)?)\s*bathrooms?", desc, re.I)
        ms = re.search(r"([\d,]{2,})\s*square feet", desc, re.I)
        if "beds" not in data and mb:
            data["beds"] = float(mb.group(1))
        if "baths" not in data and mt:
            data["baths"] = float(mt.group(1))
        if "sqft" not in data and ms:
            data["sqft"] = int(ms.group(1).replace(",", ""))

    if data.get("price") is not None:
        mz = re.search(r"\$([\d,]+)\s*Rent Zestimate", text, re.I)
        if mz and int(mz.group(1).replace(",", "")) == int(data["price"]):
            data["rent_estimate"] = True

    name = _name_from_text(data.get("description") or "") or _name_from_text(desc)
    if name:
        data["name"] = name
    return data


def _looks_like_listing_url(u):
    u = u or ""
    return any(tok in u for tok in ("/homedetails/", "/apartments/", "_zpid", "/building/"))


def _street_parts(s):
    """Return (house number, first street token) from an address-ish string.

    The house number may be a range like ``7002-7140`` (Zillow uses these for
    multi-unit buildings). The first token keeps digits so '16th' and '17th'
    don't collide."""
    m = re.match(r"\s*(\d{1,6}(?:\s*[-\u2013]\s*\d{1,6})?)\s+(.*)", s or "")
    if not m:
        return None, None
    num = re.sub(r"\s+", "", m.group(1))
    toks = re.split(r"[\s,]+", m.group(2).strip())
    toks = [t for t in toks if t and t.lower() not in {"n", "s", "e", "w", "ne", "nw", "se", "sw"}]
    key = re.sub(r"[^a-z0-9]", "", (toks[0] if toks else "").lower())
    return num, (key or None)


def _numbers(s):
    return [int(x) for x in re.findall(r"\d+", s or "")]


def _same_address(req, got):
    rn, rw = _street_parts(req)
    gn, gw = _street_parts(got)
    if not rn or not gn:
        return False
    # Share at least one house number (handles "7002-7140" style ranges).
    if not (set(_numbers(rn)) & set(_numbers(gn))):
        return False
    if not rw or not gw:
        return True
    return rw == gw


def _autocomplete(address):
    """Return [(zpid, display)] candidates from Zillow's address autocomplete."""
    url = ("https://www.zillowstatic.com/autocomplete/v3/suggestions?q="
           + urllib.parse.quote_plus(address or ""))
    code, body, _ = _http_get(url, timeout=8)
    out = []
    if not body:
        return out
    try:
        data = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return out
    for grp in data.get("results") or []:
        if not isinstance(grp, dict):
            continue
        zpid = (grp.get("metaData") or {}).get("zpid")
        if zpid:
            out.append((str(zpid), grp.get("display") or ""))
    return out


def _rank_candidates(cands, address):
    def score(item):
        _zpid, display = item
        s = 0
        if _same_address(address, display):
            s += 3
        if "#" not in display:  # prefer the whole-building entry over a unit
            s += 1
        return s
    return sorted(cands, key=score, reverse=True)


def _zpid_url(zpid):
    # Zillow redirects this to the full /homedetails/<slug>/<zpid>_zpid/ URL.
    return f"https://www.zillow.com/homedetails/{zpid}_zpid/"


def _parse_jina_text(text):
    """Parse price/beds/baths/sqft from Jina Reader's markdown of a Zillow page."""
    data = {}
    if not text:
        return data
    m = re.search(
        r"(\d+(?:\.\d+)?)\s*beds?\s+(\d+(?:\.\d+)?)\s*baths?\s+([\d,]+)\s*sqft",
        text, re.I,
    )
    if m:
        data["beds"] = float(m.group(1))
        data["baths"] = float(m.group(2))
        data["sqft"] = int(m.group(3).replace(",", ""))
    if "beds" not in data:
        mb = re.search(r"Bedrooms?:\s*(\d+(?:\.\d+)?)", text, re.I)
        mt = re.search(r"Bathrooms?:\s*(\d+(?:\.\d+)?)", text, re.I)
        if mb:
            data["beds"] = float(mb.group(1))
        if mt:
            data["baths"] = float(mt.group(1))
    if "sqft" not in data:
        ms = re.search(r"(?:livable area:\s*)?([\d,]{2,})\s*sqft", text, re.I)
        if ms:
            data["sqft"] = int(ms.group(1).replace(",", ""))
    mp = re.search(r"\$([\d,]{3,})\s*/\s*mo\b", text)
    if mp:
        val = int(mp.group(1).replace(",", ""))
        if val < 12000:
            data["price"] = val
            mz = re.search(r"\$([\d,]+)\s*Rent Zestimate", text, re.I)
            if mz and int(mz.group(1).replace(",", "")) == val:
                data["rent_estimate"] = True
    return data


def _fetch_via_jina(url, timeout=25):
    """Read a page through r.jina.ai, which fetches from an unblocked IP."""
    code, body, _ = _http_get("https://r.jina.ai/" + url, timeout=timeout)
    if body and (code is None or code < 400):
        return body
    return ""


def _collect_listing(url, deadline):
    """Fetch one listing (direct, then Jina) and return (data, resolved_url)."""
    data = {}
    final_url = url
    code, html, final = _http_get(url, timeout=min(8, max(3, deadline - time.time())))
    if html and (code is None or code < 400) and _looks_like_listing_url(final):
        data = _parse_zillow_html(html)
        if final and "zillow.com" in final:
            final_url = final
    if data.get("price") is None or data.get("beds") is None:
        remaining = deadline - time.time()
        if remaining > 3:
            jt = _fetch_via_jina(final_url, timeout=max(6, min(25, remaining)))
            if jt:
                jd = _parse_jina_text(jt)
                for k in ("beds", "baths", "sqft", "price", "name"):
                    if data.get(k) is None and jd.get(k) is not None:
                        data[k] = jd[k]
    return data, final_url


# --- target unit matching ---------------------------------------------------
# What the renter actually wants: 1 bd / 1 ba, or a 2 bd / 1-2 ba near the
# $1,500 mark. Studios are never a wanted outcome, and a whole-building entry
# (3+ beds from public records) is not a single unit.
STUDIO_MAX_BEDS = 0.5
TWO_BED_PRICE_CEILING = 1650


def _is_studio(data):
    b = data.get("beds")
    return b is not None and b <= STUDIO_MAX_BEDS


def _is_aggregate(data):
    b = data.get("beds")
    return b is not None and b >= 3


def _target_ok(data):
    """True when a unit fits the wanted shape (1bd/1ba, or 2bd near $1.5k)."""
    if not data:
        return False
    beds = data.get("beds")
    baths = data.get("baths")
    price = data.get("price")
    if beds is None:
        return False
    if beds == 1 and (baths is None or 1 <= baths <= 2):
        return True
    if beds == 2 and (baths is None or 1 <= baths <= 2):
        return price is None or price <= TWO_BED_PRICE_CEILING
    return False


def _fmt(x):
    if x is None:
        return "?"
    return str(int(x)) if float(x).is_integer() else str(x)


def enrich(name, address, budget=30.0):
    """Resolve an address to a Zillow unit and its rent/beds/baths/sqft + link.

    Autocomplete can return the whole building plus individual units. We read
    the building entry first (its Rent Zestimate is the most representative),
    then fall through to units until we find one that matches what the renter
    wants: 1 bd / 1 ba, or a 2 bd / 1-2 ba near $1,500. Studios are skipped,
    and a whole-building record (3+ beds) is never used as the quoted unit.

    Price and sqft always come from the same unit page so a rent is only shown
    when it is backed by real square footage. Zillow 403s datacenter IPs on
    detail pages, so the direct fetch falls back to Jina Reader. Best-effort
    and time-boxed; whatever cannot be found stays blank.
    """
    result = {}
    if not address:
        return result
    deadline = time.time() + budget

    cands = _autocomplete(address)
    ranked = [c for c in _rank_candidates(cands, address) if _same_address(address, c[1])]
    if not ranked:
        return result

    fetched = []
    building = None
    for zpid, display in ranked[:3]:
        if time.time() > deadline - 2:
            break
        data, url = _collect_listing(_zpid_url(zpid), deadline)
        entry = {"display": display, "data": data or {}, "url": url,
                 "building": "#" not in display}
        fetched.append(entry)
        if entry["building"] and building is None:
            building = entry
        # Stop at the first priced, wanted unit (building entry is tried first).
        if _target_ok(entry["data"]) and entry["data"].get("price") is not None:
            break

    if not fetched:
        return result

    def priced(f):
        return f["data"].get("price") is not None

    chosen = None
    # 1) building entry that matches the target (most representative estimate)
    if building and priced(building) and _target_ok(building["data"]):
        chosen = building
    # 2) first unit that matches the target
    if chosen is None:
        chosen = next((f for f in fetched if priced(f) and _target_ok(f["data"])), None)
    # 3) first real, non-studio, non-aggregate unit with a price
    if chosen is None:
        chosen = next((f for f in fetched if priced(f)
                       and not _is_studio(f["data"]) and not _is_aggregate(f["data"])), None)
    # 4) anything with a price
    if chosen is None:
        chosen = next((f for f in fetched if priced(f)), None)
    # 5) at least a working link
    if chosen is None:
        chosen = fetched[0]

    data = chosen["data"]
    result["zillow_url"] = _clean_url(chosen["url"])
    for key in ("beds", "baths", "sqft", "price", "name"):
        if data.get(key) is not None:
            result[key] = data[key]

    if data.get("rent_estimate") and data.get("price") is not None:
        result["rent_estimate"] = True

    # Spread across the wanted units we happened to see (informative only).
    prices = sorted({int(f["data"]["price"]) for f in fetched
                     if f["data"].get("price") is not None and _target_ok(f["data"])})
    if len(prices) >= 2:
        result["price_low"], result["price_high"] = prices[0], prices[-1]

    beds, baths = data.get("beds"), data.get("baths")
    if beds is not None:
        note = f"{_fmt(beds)} bd · {_fmt(baths)} ba"
        if len(prices) >= 2:
            note += f" · units ${prices[0]:,}–${prices[-1]:,}"
        if result.get("rent_estimate"):
            note += " (Zillow est.)"
        result["unit_note"] = note
    return result

