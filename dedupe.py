"""Address normalization and duplicate detection."""
import re
from difflib import SequenceMatcher

_ABBREV = {
    "street": "st", "avenue": "ave", "boulevard": "blvd", "drive": "dr",
    "road": "rd", "lane": "ln", "court": "ct", "way": "way", "place": "pl",
    "terrace": "ter", "parkway": "pkwy", "highway": "hwy", "circle": "cir",
    "square": "sq", "apartment": "apt", "unit": "unit", "suite": "ste",
    "north": "n", "south": "s", "east": "e", "west": "w",
    "northeast": "ne", "northwest": "nw", "southeast": "se", "southwest": "sw",
    "portland": "portland", "oregon": "or",
}


def normalize_address(addr):
    """Return a canonical, comparable form of an address."""
    if not addr:
        return ""
    a = addr.lower()
    a = re.sub(r"[^a-z0-9\s]", " ", a)
    a = re.sub(r"\s+", " ", a).strip()
    return " ".join(_ABBREV.get(p, p) for p in a.split())


def is_duplicate(norm_a, norm_b):
    return bool(norm_a) and norm_a == norm_b


def is_possible_duplicate(norm_a, norm_b, threshold=0.88):
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    return SequenceMatcher(None, norm_a, norm_b).ratio() >= threshold
