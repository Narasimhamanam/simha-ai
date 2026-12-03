"""Campaign locations shared with the frontend (checked for parity in CI)."""

import json
import unicodedata
from pathlib import Path

MAX_CITIES = 5
CITIES = json.loads(Path(__file__).with_name("indian_cities.json").read_text(encoding="utf-8"))
_CANONICAL = {unicodedata.normalize("NFKC", city).casefold(): city for city in CITIES}


def normalize_locations(values: list[str]) -> list[str]:
    if not 1 <= len(values) <= MAX_CITIES:
        raise ValueError(f"Select 1 to {MAX_CITIES} Indian cities.")
    result = []
    for value in values:
        city = _CANONICAL.get(unicodedata.normalize("NFKC", value).strip().casefold())
        if not city:
            raise ValueError("Choose locations from the Indian cities list.")
        if city not in result:
            result.append(city)
    return result
