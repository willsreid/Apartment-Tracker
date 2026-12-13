"""Best-effort listing enrichment by scraping Zillow.

Zillow has no public API and blocks bots aggressively, so this is intentionally
best-effort: it finds a Zillow listing URL via a web search, fetches the page,
and parses JSON-LD / meta tags / visible text for price, beds, baths and sqft.
Failures return partial or empty data; the app always offers manual editing.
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
    """GET with curl_cffi (TLS impersonation), falling back to httpx."""
    try:
        from curl_cffi import requests as creq

        r = creq.get(
            url, headers=_HEADERS, impersonate="chrome",
            timeout=timeout, allow_redirects=True,
        )
        return r.status_code, r.text or "", str(r.url)
    except Exception:
        pass
    try:
        import httpx

        r = httpx.get(url, headers=_HEADERS, timeout=timeout, follow_redirects=True)
        return r.status_code, r.text or "", str(r.url)
    except Exception:
        return None, "", url


def _clean_url(u):
    u = (u or "").strip()
    u = re.sub(r"[.,;:)]+$", "", u)
    u = re.sub(r"&[a-z]+;$", "", u)
    return u


def _find_zillow_url(name, address, deadline):
    """Search the web for a Zillow listing URL (bounded by ``deadline``)."""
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
        # DuckDuckGo hides the target URL in uddg= redirect params.
        for m in re.finditer(r"uddg=([^&\"]+)", html):
            target = urllib.parse.unquote(m.group(1))
            if "zillow.com" in target:
                return _clean_url(target.split("&")[0])
        # Any direct zillow.com link in the results.
        for m in re.finditer(r"https?://[^\s\"'<>]*zillow\.com[^\s\"'<>]*", html):
            return _clean_url(m.group(0))
    return None


def _num(v):
    try:
        return float(str(v).replace(",", "").replace("$", ""))
    except (ValueError, TypeError):
        return None


def _walk_jsonld(item, depth=0):
    out = {}
    if depth > 8 or not isinstance(item, dict):
        return out
    if "numberOfRooms" in item or "floorSize" in item or (
        "price" in item and "address" in item
    ):
        if item.get("numberOfRooms") is not None:
            out["beds"] = _num(item.get("numberOfRooms"))
        fs = item.get("floorSize")
        if isinstance(fs, dict) and fs.get("value") is not None:
            out["sqft"] = _num(fs.get("value"))
        if item.get("price") is not None:
            out["price"] = _num(item.get("price"))
        addr = item.get("address")
        if isinstance(addr, dict) and addr.get("streetAddress"):
            out["address"] = addr["streetAddress"]
    for v in item.values():
        if isinstance(v, dict):
            out.update(_walk_jsonld(v, depth + 1))
        elif isinstance(v, list):
            for e in v:
                if isinstance(e, dict):
                    out.update(_walk_jsonld(e, depth + 1))
    return out


def _parse_meta(html, prop):
    m = re.search(
        r'<meta[^>]*(?:property|name)=["\']' + re.escape(prop)
        + r'["\'][^>]*content=["\']([^"\']*)',
        html,
        re.I,
    )
    return m.group(1) if m else None

def _parse_zillow_html(html):
    data = {}
    # 1) JSON-LD (SEO structured data) is the most stable source.
    for m in re.finditer(
        r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', html, re.S
    ):
        try:
            obj = json.loads(m.group(1).strip())
        except (json.JSONDecodeError, ValueError):
            continue
        for item in obj if isinstance(obj, list) else [obj]:
            data.update(_walk_jsonld(item))

    # 2) Fall back to regex on visible text for "2 bd 1 ba 850 sqft".
    if "sqft" not in data or "beds" not in data:
        text = re.sub(r"<[^>]+>", " ", html)
        if "sqft" not in data:
            m = re.search(r"([\d,]{2,})\s*(?:sq\.?\s?ft|square\s*feet)", text, re.I)
            if m:
                data["sqft"] = int(m.group(1).replace(",", ""))
        if "beds" not in data or "baths" not in data:
            m = re.search(
                r"\b(\d+)\s*(?:bd|bed|beds)\b[^0-9]{0,20}\b(\d+(?:\.\d+)?)\s*(?:ba|bath)\b",
                text, re.I,
            )
            if m:
                data.setdefault("beds", float(m.group(1)))
                data.setdefault("baths", float(m.group(2)))
        if "price" not in data:
            m = re.search(r"\$\s?([\d,]{3,})(?:\.\d{2})?", text)
            if m:
                data["price"] = int(m.group(1).replace(",", ""))

    # 3) Title/description meta as a last resort for beds/baths.
    desc = _parse_meta(html, "og:description")
    if desc:
        m = re.search(
            r"\b(\d+)\s*(?:bd|bed)\b[^0-9]{0,20}\b(\d+(?:\.\d+)?)\s*(?:ba|bath)\b",
            desc, re.I,
        )
        if m:
            data.setdefault("beds", float(m.group(1)))
            data.setdefault("baths", float(m.group(2)))
        if "sqft" not in data:
            m = re.search(r"([\d,]{2,})\s*(?:sq\.?\s?ft|square\s*feet)", desc, re.I)
            if m:
                data["sqft"] = int(m.group(1).replace(",", ""))
    return data


def _zillow_search_url(address):
    slug = re.sub(r"[^a-z0-9]+", "-", (address or "").lower()).strip("-")
    if slug:
        return f"https://www.zillow.com/homes/{slug}_rb/"
    return "https://www.zillow.com/homes/portland-or_rb/"


def enrich(name, address, budget=12.0):
    """Given a name and address, return a dict of enriched fields.

    Best-effort and time-boxed: the whole lookup (web search + Zillow page)
    is capped at ``budget`` seconds so an upload never stalls on a slow or
    bot-blocked scraper. Missing data simply stays blank.
    """
    result = {}
    deadline = time.time() + budget
    url = _find_zillow_url(name, address, deadline)
    if url:
        result["zillow_url"] = url
        remaining = deadline - time.time()
        if remaining > 1:
            code, html, final = _http_get(url, timeout=min(10, remaining))
            if html:
                result.update(_parse_zillow_html(html))
            if final and "zillow.com" in final:
                result["zillow_url"] = _clean_url(final)
    else:
        result["zillow_url"] = _zillow_search_url(address)
    return result

