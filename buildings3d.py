"""3D building footprints for Katargam from Overture Maps, with estimated heights.

OpenStreetMap only has ~54 buildings here; Overture combines Microsoft and Google
AI-detected outlines (~2,100). None of them have heights, so heights are
estimated from the footprint size (deterministically, so they never change
between runs). Coordinates are local meters, same frame as roads and cars.
"""

import hashlib
import json

from city_data import CENTER, DATA_DIR, HALF_SIZE_M, _bbox, _to_xy

PATH = DATA_DIR / "katargam_buildings.json"
FLOOR_HEIGHT = 3.2  # m


def _area(pts):
    return abs(sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1]))) / 2


def estimate_floors(building_id, area):
    """Katargam is mostly G+3/G+4 houses and small diamond-unit buildings.

    Very large outlines are usually several row houses merged into one by the
    AI detection (or low industrial sheds), so they are kept lower.
    """
    if area < 60:
        lo, hi = 2, 3
    elif area < 300:
        lo, hi = 3, 5
    elif area < 800:
        lo, hi = 4, 6
    else:
        lo, hi = 3, 4
    h = int(hashlib.md5(building_id.encode()).hexdigest(), 16)
    return lo + h % (hi - lo + 1)


def fetch_buildings():
    from overturemaps.core import record_batch_reader
    from shapely import wkb

    lat0, lon0 = CENTER
    s, w, n, e = _bbox(lat0, lon0, HALF_SIZE_M)
    print("Downloading 3D building outlines from Overture Maps...", flush=True)
    reader = record_batch_reader("building", bbox=(w, s, e, n))
    out = []
    for row in reader.read_all().to_pylist():
        geom = wkb.loads(row["geometry"])
        polys = list(geom.geoms) if geom.geom_type == "MultiPolygon" else [geom]
        for k, poly in enumerate(polys):
            if poly.geom_type != "Polygon":
                continue
            ring = [_to_xy(lat, lon, lat0, lon0) for lon, lat in poly.exterior.coords[:-1]]
            if len(ring) < 3:
                continue
            area = _area(ring)
            if area < 8:          # slivers / detection noise
                continue
            bid = f"{row['id']}-{k}"
            names = row.get("names") or {}
            out.append({"id": bid, "name": names.get("primary") or "",
                        "height": row.get("height"), "floors": row.get("num_floors"),
                        "pts": ring})
    return out


def load_buildings(refresh=False):
    if PATH.exists() and not refresh:
        data = json.loads(PATH.read_text())
    else:
        data = fetch_buildings()
        DATA_DIR.mkdir(exist_ok=True)
        PATH.write_text(json.dumps(data))
        print(f"Saved {len(data)} buildings to {PATH}", flush=True)
    # Heights are (re)computed on every load, so tuning the estimate needs no re-download
    for b in data:
        if b.get("height"):
            b["h"] = round(float(b["height"]), 1)
        else:
            floors = b.get("floors") or estimate_floors(b["id"], _area(b["pts"]))
            b["h"] = round(floors * FLOOR_HEIGHT, 1)
    return data


if __name__ == "__main__":
    b = load_buildings(refresh=True)
    hs = sorted(x["h"] for x in b)
    print(len(b), "buildings, height min/median/max:", hs[0], hs[len(hs) // 2], hs[-1])
