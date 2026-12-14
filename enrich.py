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

    name = _name_from_text(data.get("description") or "") or _name_from_text(desc)
    if name:
        data["name"] = name
    return data


def _looks_like_listing_url(u):
    u = u or ""
    return any(tok in u for tok in ("/homedetails/", "/apartments/", "_zpid", "/building/"))


def _street_parts(s):
    """Return (house number, first street word) from an address-ish string."""
    m = re.match(r"\s*(\d{1,6})\s+(.*)", s or "")
    if not m:
        return None, None
    num = m.group(1)
    words = re.findall(r"[A-Za-z]+", m.group(2).lower())
    words = [w for w in words if w not in {"n", "s", "e", "w", "ne", "nw", "se", "sw"}]
    return num, (words[0] if words else None)


def _same_address(req, got):
    rn, rw = _street_parts(req)
    gn, gw = _street_parts(got)
    if not rn or not gn or rn != gn:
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


def enrich(name, address, budget=12.0):
    """Given a name and address, return a dict of enriched fields.

    Resolves the address to a Zillow listing via autocomplete, then reads that
    listing's JSON-LD for price, beds, baths and sqft. Best-effort and
    time-boxed; failures leave fields blank for manual entry.
    """
    result = {}
    if not address:
        return result
    deadline = time.time() + budget
    cands = _autocomplete(address)
    for zpid, display in _rank_candidates(cands, address)[:3]:
        if time.time() > deadline - 1:
            break
        url = f"https://www.zillow.com/homedetails/{zpid}_zpid/"
        code, html, final = _http_get(url, timeout=max(3, min(10, deadline - time.time())))
        if not html or (code is not None and code >= 400):
            continue
        data = _parse_zillow_html(html)
        if not _same_address(address, data.get("street") or display):
            continue
        result["zillow_url"] = _clean_url(final)
        for key in ("beds", "baths", "sqft", "price", "name"):
            if data.get(key) is not None:
                result[key] = data[key]
        if result.get("price") is not None:
            break
    return result

