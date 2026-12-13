"""Geocoding via OpenStreetMap Nominatim (free, no API key).

Includes a simple in-memory cache and a 1s throttle to respect Nominatim's
usage policy (1 request/second).
"""
import json
import time
import urllib.parse
import urllib.request

from config import Config

_cache = {}
_last_call = 0.0


def _throttle():
    global _last_call
    elapsed = time.time() - _last_call
    if elapsed < 1.0:
        time.sleep(1.0 - elapsed)
    _last_call = time.time()


def geocode(address):
    """Geocode an address as-is (works for any city/state/country).

    Returns dict(lat, lng, neighborhood, display) or None.
    """
    if not address:
        return None
    query = address.strip()
    key = query.lower()
    if key in _cache:
        return _cache[key] or None

    _throttle()
    params = urllib.parse.urlencode({
        "q": query,
        "format": "json",
        "limit": 1,
        "addressdetails": 1,
    })
    url = "https://nominatim.openstreetmap.org/search?" + params
    req = urllib.request.Request(url, headers={
        "User-Agent": Config.GEOCODER_USER_AGENT,
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[geocode] error for {query!r}: {exc}", flush=True)
        return None
    if not data:
        _cache[key] = None
        return None

    raw = data[0].get("address", {})
    neighborhood = (
        raw.get("suburb") or raw.get("neighbourhood")
        or raw.get("quarter") or raw.get("city") or ""
    )
    result = {
        "lat": float(data[0]["lat"]),
        "lng": float(data[0]["lon"]),
        "neighborhood": neighborhood,
        "display": data[0].get("display_name", ""),
    }
    _cache[key] = result
    return result
