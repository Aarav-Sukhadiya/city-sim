"""Important places from Overture Maps (open data built from Meta, Microsoft and
other business listings). Fills gaps where OpenStreetMap has few places mapped,
e.g. schools, coaching classes, malls and police stations in Indian cities.
"""

import math

MIN_CONFIDENCE = 0.6   # Overture's own score; lower ones are often stale or duplicates

MAJOR_KINDS = {
    "hospital", "college_university", "shopping_mall",
    "department_store", "marketplace", "farmers_market", "police_station",
    "government_office", "courthouse", "town_hall", "train_station", "bus_station",
    "stadium_arena", "movie_theater",
}


def classify(basic, hierarchy):
    """Map an Overture category to our categories, or None if it isn't a crowd place."""
    top = hierarchy[0] if hierarchy else ""
    if not basic:
        return None
    if "place_of_worship" in basic or basic in ("religious_organization", "temple", "mosque", "church"):
        return "worship"
    if basic == "hospital" or "clinic" in basic or basic in (
            "health_care", "diagnostics_imaging_or_lab_service", "emergency_room"):
        return "health"
    if top == "education":
        return "education"
    if basic in ("police_station", "government_office", "post_office", "courthouse", "town_hall",
                 "fire_station", "community_and_government", "public_service_and_government"):
        return "government"
    # (warehouse_club_store is skipped: in India it is mostly wholesale traders, not crowds)
    if basic in ("shopping_mall", "department_store", "supermarket",
                 "hypermarket") or "market" in basic and basic != "supermarket_service":
        return "market"
    if "station" in basic or basic in ("bus_terminal", "transit_station", "airport"):
        return "transport"
    if basic in ("movie_theater", "stadium_arena", "cinema", "theater", "auditorium",
                 "community_center", "amusement_park", "sports_complex"):
        return "leisure"
    return None


def fetch_overture_places(bbox_wsen, to_xy):
    """bbox as (west, south, east, north); to_xy converts (lat, lon) -> local meters."""
    from overturemaps.core import record_batch_reader
    from shapely import wkb

    reader = record_batch_reader("place", bbox=bbox_wsen)
    if reader is None:
        return []
    places = []
    for row in reader.read_all().to_pylist():
        if (row.get("confidence") or 0) < MIN_CONFIDENCE:
            continue
        basic = row.get("basic_category")
        hierarchy = (row.get("taxonomy") or {}).get("hierarchy") or []
        cat = classify(basic, hierarchy)
        if cat is None:
            continue
        pt = wkb.loads(row["geometry"])
        x, y = to_xy(pt.y, pt.x)
        name = ((row.get("names") or {}).get("primary") or "").strip()
        places.append({"id": f"o{row['id']}", "cat": cat, "kind": basic, "name": name,
                       "x": x, "y": y, "major": basic in MAJOR_KINDS, "src": "overture"})
    return places


def merge(osm_places, overture_places):
    """Add Overture places that aren't already in the OSM list (same type nearby)."""
    merged = list(osm_places)
    for p in overture_places:
        dup = any(q["cat"] == p["cat"] and (
                    math.dist((q["x"], q["y"]), (p["x"], p["y"])) < 30
                    or (p["name"] and q["name"].lower() == p["name"].lower()
                        and math.dist((q["x"], q["y"]), (p["x"], p["y"])) < 200))
                  for q in merged)
        if not dup:
            merged.append(p)
    return merged
