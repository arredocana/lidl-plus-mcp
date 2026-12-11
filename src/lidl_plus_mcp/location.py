"""Resolve a store by the distance from a postal-code centroid."""
from io import BytesIO, TextIOWrapper
import json
from math import asin, cos, radians, sin, sqrt
from statistics import mean
from zipfile import BadZipFile, ZipFile

from filelock import FileLock
from platformdirs import user_data_path

from .storage import atomic_write

POSTAL_ARCHIVE = "https://download.geonames.org/export/zip/ES.zip"
MAX_POSTAL_BYTES = 16 * 1024 * 1024


def coordinates(latitude, longitude):
    try:
        point = float(latitude), float(longitude)
    except (ValueError, TypeError):
        return None
    if -90 <= point[0] <= 90 and -180 <= point[1] <= 180:
        return point
    return None


def postal_center(client, postal_code):
    # The request is identical for every postal code. The lookup is local.
    with client.stream("GET", POSTAL_ARCHIVE) as response:
        response.raise_for_status()
        archive = bytearray()
        for chunk in response.iter_bytes():
            archive.extend(chunk)
            if len(archive) > MAX_POSTAL_BYTES:
                raise ValueError("Postal data archive is too large.")
    try:
        with ZipFile(BytesIO(archive)) as postal_data:
            entry = postal_data.getinfo("ES.txt")
            if entry.file_size > MAX_POSTAL_BYTES:
                raise ValueError("Postal data is too large.")
            matches = set()
            with postal_data.open(entry) as raw, TextIOWrapper(raw, encoding="utf-8") as lines:
                for line in lines:
                    row = line.split("\t")
                    if len(row) >= 11 and row[1] == postal_code:
                        point = coordinates(row[9], row[10])
                        if point is not None:
                            matches.add(point)
    except (BadZipFile, KeyError) as error:
        raise ValueError("Invalid postal data archive.") from error
    if not matches:
        return None
    latitudes, longitudes = zip(*matches)
    return mean(latitudes), mean(longitudes)


def distance_km(origin, destination):
    lat1, lon1 = map(radians, origin)
    lat2, lon2 = map(radians, destination)
    arc = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 12742 * asin(sqrt(min(1, max(0, arc))))


def store_summary(store, distance=None):
    return {"code": store["storeKey"], "label": store["name"], "address": store.get("address"),
            "province": store.get("province"), "postal_code": store.get("postalCode"),
            "distance_km": round(distance, 2) if distance is not None else None}


def rank_stores(center, stores, limit=5):
    candidates = []
    for store in stores:
        location = store.get("location") or {}
        code = store.get("storeKey")
        point = coordinates(location.get("latitude"), location.get("longitude")) if isinstance(location, dict) else None
        if point is not None and isinstance(code, str) and code:
            candidates.append((distance_km(center, point), code, store))
    candidates.sort(key=lambda match: (match[0], match[1]))
    return [store_summary(store, distance) for distance, _, store in candidates[:limit]]


class TemporaryStore:
    """Keep the demo preference in memory for this server process."""

    def __init__(self):
        self.store = None

    def read(self):
        return self.store

    def save(self, store):
        self.store = store


class PreferredStore:
    """Save only the resolved store, independently of the MCP client."""

    def __init__(self, mode, directory=None):
        directory = directory if directory is not None else user_data_path("lidl-plus-mcp", appauthor=False)
        self.path = directory / f"preferred-store-{mode}.json"
        self.link_offer_path = directory / f"account-link-offered-{mode}"

    def read(self):
        try:
            value = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if not isinstance(value, dict) or not isinstance(value.get("code"), str):
            raise ValueError("Invalid preferred store settings.")
        return value

    def link_offer_pending(self):
        return not self.link_offer_path.exists()

    def claim_link_offer(self):
        with FileLock(self.link_offer_path.with_suffix(".lock"), timeout=30, mode=0o600):
            if not self.link_offer_pending():
                return False
            atomic_write(self.link_offer_path, b"offered")
            return True

    def save(self, store):
        self.path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        saved = {field: store[field] for field in ("code", "label", "address")}
        atomic_write(self.path, json.dumps(saved, ensure_ascii=False).encode("utf-8"))
