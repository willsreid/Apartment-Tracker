"""Geocoding via OpenStreetMap Nominatim (free, no API key).

Includes a simple in-memory cache and a 1s throttle to respect Nominatim's
usage policy (1 request/second).
"""
import time

from geopy.exc import GeocoderServiceError, GeocoderTimedOut
from geopy.geocoders import Nominatim

from config import Config

_geocoder = None
_cache = {}
_last_call = 0.0


def _get_geocoder():
    global _geocoder
    if _geocoder is None:
        _geocoder = Nominatim(user_agent=Config.GEOCODER_USER_AGENT, timeout=10)
    return _geocoder


def _throttle():
    global _last_call
    elapsed = time.time() - _last_call
    if elapsed < 1.0:
        time.sleep(1.0 - elapsed)
    _last_call = time.time()


def geocode(address, city="Portland", state="OR"):
    """Geocode an address. Returns dict(lat, lng, neighborhood, display) or None.

    Uses the address as-is when it already contains the city (our extracted
    addresses end in ", Portland, OR 97217"), otherwise appends city/state.
    Falls back to a shorter query so a stray suite number rarely blocks it.
    """
    if not address:
        return None
    address = address.strip()
    if city and city.lower() in address.lower():
        variants = [address]
    else:
        variants = [f"{address}, {city}, {state}", f"{address}, {city}"]

    for query in variants:
        key = query.lower()
        if key in _cache:
            cached = _cache[key]
            if cached:
                return cached
            continue

        _throttle()
        try:
            loc = _get_geocoder().geocode(query, addressdetails=True)
        except (GeocoderServiceError, GeocoderTimedOut) as exc:
            print(f"[geocode] error for {query!r}: {exc}")
            continue
        if not loc:
            _cache[key] = None
            continue

        raw_addr = loc.raw.get("address", {})
        neighborhood = (
            raw_addr.get("suburb")
            or raw_addr.get("neighbourhood")
            or raw_addr.get("quarter")
            or raw_addr.get("city")
            or ""
        )
        result = {
            "lat": loc.latitude,
            "lng": loc.longitude,
            "neighborhood": neighborhood,
            "display": loc.address,
        }
        _cache[key] = result
        return result
    return None
