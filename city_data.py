"""Download roads and buildings for a city area from OpenStreetMap and cache them.

Coordinates are converted from lat/lon to local meters (x = east, y = north)
around the area's center, so the rest of the project can work in meters.
"""

import json
import math
import time
from pathlib import Path

import requests

OVERPASS_URLS = [  # public servers, tried in order
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
]
DATA_DIR = Path(__file__).parent / "data"

# Area simulated: Katargam, Surat (a square around this center point)
CITY = "surat_katargam"
CENTER = (21.2290, 72.8290)   # lat, lon
DRIVE_LEFT = True             # India: traffic keeps left

HALF_SIZE_M = 700  # area is 1.4 km x 1.4 km
FORMAT_VERSION = 2  # bump to force re-download of cached cities

# Road tags kept for the driving network
ROAD_TAGS = {"oneway", "lanes", "lanes:forward", "lanes:backward", "maxspeed",
             "junction", "access", "motor_vehicle", "motorcar", "area", "service"}


def _bbox(lat, lon, half):
    dlat = half / 110_540
    dlon = half / (111_320 * math.cos(math.radians(lat)))
    return lat - dlat, lon - dlon, lat + dlat, lon + dlon


def _to_xy(lat, lon, lat0, lon0):
    x = (lon - lon0) * 111_320 * math.cos(math.radians(lat0))
    y = (lat - lat0) * 110_540
    return round(x, 2), round(y, 2)


def _overpass(query):
    """Run an Overpass query, trying each public server (twice) until one answers."""
    for attempt in range(2):
        for url in OVERPASS_URLS:
            try:
                resp = requests.post(url, data={"data": query},
                                     headers={"User-Agent": "city-sim/0.1"}, timeout=60)
                resp.raise_for_status()
                return resp.json()["elements"]
            except (requests.RequestException, ValueError) as e:
                print(f"  {url} failed ({e}), trying next server...", flush=True)
        time.sleep(5)
    raise SystemExit("All Overpass servers failed; try again in a minute.")


def fetch(name, lat, lon, half=HALF_SIZE_M):
    s, w, n, e = _bbox(lat, lon, half)
    query = f"""
    [out:json][timeout:90];
    (
      way["highway"]({s},{w},{n},{e});
      way["building"]({s},{w},{n},{e});
    );
    out geom;
    """
    print(f"Downloading {name} from OpenStreetMap (can take up to a minute)...", flush=True)
    elements = _overpass(query)

    roads, buildings = [], []
    for el in elements:
        geom = el.get("geometry")
        if not geom or len(geom) < 2:
            continue
        pts = [_to_xy(p["lat"], p["lon"], lat, lon) for p in geom]
        tags = el.get("tags", {})
        if "highway" in tags:
            roads.append({
                "id": el["id"],
                "type": tags["highway"],
                "name": tags.get("name", ""),
                "nodes": el.get("nodes", []),  # OSM node ids, shared at intersections
                "tags": {k: v for k, v in tags.items() if k in ROAD_TAGS},
                "pts": pts,
            })
        elif "building" in tags and len(pts) >= 3:
            buildings.append({
                "id": el["id"],
                "name": tags.get("name", ""),
                "levels": tags.get("building:levels"),
                "pts": pts,
            })

    return {
        "version": FORMAT_VERSION,
        "name": name,
        "center": [lat, lon],
        "half_size": half,
        "roads": roads,
        "buildings": buildings,
    }


# ---- important places (crowd attractors) ---------------------------------

# (category, OSM tag, values). "Major" kinds draw bigger and get labels first.
PLACE_RULES = [
    ("health",     "amenity",   {"hospital", "clinic", "doctors"}),
    ("health",     "healthcare", {"hospital", "clinic", "centre"}),
    ("education",  "amenity",   {"school", "college", "university", "kindergarten"}),
    ("government", "amenity",   {"townhall", "courthouse", "police", "fire_station", "post_office"}),
    ("government", "office",    {"government"}),
    ("market",     "amenity",   {"marketplace"}),
    ("market",     "shop",      {"mall", "department_store"}),
    ("transport",  "amenity",   {"bus_station"}),
    ("transport",  "railway",   {"station"}),
    ("transport",  "public_transport", {"station"}),
    ("worship",    "amenity",   {"place_of_worship"}),
    ("leisure",    "amenity",   {"cinema", "theatre", "community_centre"}),
    ("leisure",    "leisure",   {"stadium", "sports_centre"}),
]
MAJOR_KINDS = {"hospital", "university", "college", "townhall", "courthouse", "government",
               "marketplace", "mall", "station", "bus_station", "stadium"}


def _classify(tags):
    for cat, key, values in PLACE_RULES:
        if tags.get(key) in values:
            return cat, tags[key]
    return None, None


def fetch_places(lat, lon, half=HALF_SIZE_M):
    s, w, n, e = _bbox(lat, lon, half)
    bbox = f"({s},{w},{n},{e})"
    filters = {}
    for _, key, values in PLACE_RULES:
        filters.setdefault(key, set()).update(values)
    statements = "\n".join(f'nwr["{k}"~"^({"|".join(sorted(v))})$"]{bbox};'
                            for k, v in filters.items())
    elements = _overpass(f"[out:json][timeout:90];\n({statements});\nout center tags;")

    places = []
    for el in elements:
        tags = el.get("tags", {})
        cat, kind = _classify(tags)
        pos = el.get("center") or ({"lat": el["lat"], "lon": el["lon"]} if "lat" in el else None)
        if not cat or not pos:
            continue
        x, y = _to_xy(pos["lat"], pos["lon"], lat, lon)
        name = tags.get("name:en") or tags.get("name", "")
        # The same place is often mapped twice (a point and an area): keep one.
        if any(p["cat"] == cat and p["name"] == name and math.dist((p["x"], p["y"]), (x, y)) < 150
               for p in places if name):
            continue
        places.append({"id": f"{el['type'][0]}{el['id']}", "cat": cat, "kind": kind,
                       "name": name, "x": x, "y": y, "major": kind in MAJOR_KINDS})
    return places


def load_city(refresh=False):
    """Return Katargam's data, downloading it the first time."""
    name = CITY
    DATA_DIR.mkdir(exist_ok=True)
    path = DATA_DIR / f"{name}.json"
    data = None
    if path.exists() and not refresh:
        data = json.loads(path.read_text())
        if data.get("version") != FORMAT_VERSION:
            print("Cached data is from an older version, re-downloading.", flush=True)
            data = None
    if data is None:
        data = fetch(name, *CENTER)
        path.write_text(json.dumps(data))
        print(f"Saved {len(data['roads'])} roads and {len(data['buildings'])} buildings "
              f"to {path}", flush=True)
    _ensure_places(data, path)
    return data


def _ensure_places(data, path):
    """Add OSM places, then Overture places, to cities saved without them."""
    lat, lon = data["center"]
    half = data["half_size"]
    if "places" not in data:
        print(f"Adding important places from OpenStreetMap...", flush=True)
        data["places"] = fetch_places(lat, lon, half)
        path.write_text(json.dumps(data))
    if not data.get("overture"):
        print("Adding important places from Overture Maps...", flush=True)
        try:
            from overture_places import fetch_overture_places, merge
            s, w, n, e = _bbox(lat, lon, half)
            extra = fetch_overture_places((w, s, e, n), lambda la, lo: _to_xy(la, lo, lat, lon))
        except Exception as err:  # optional source: keep going with OSM places only
            print(f"  Overture download failed ({err}); using OpenStreetMap places only.", flush=True)
            return
        data["places"] = [p for p in data["places"] if p.get("src") != "overture"]
        before = len(data["places"])
        data["places"] = merge(data["places"], extra)
        data["overture"] = True
        path.write_text(json.dumps(data))
        print(f"  {before} places from OpenStreetMap + {len(data['places']) - before} "
              f"from Overture", flush=True)
