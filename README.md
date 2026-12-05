# City Sim — Katargam, Surat

Top-down 2D traffic simulation on the real road network of Katargam, Surat
(a 1.4 km x 1.4 km area), built from OpenStreetMap and Overture Maps data.
Base for a cooperative car system where cars talk to nearby cars.

## Run

```bash
uv run main.py               # 40 cars
uv run main.py --cars 80     # choose the number of cars
uv run main.py --refresh     # re-download the map data
```

Press **H** in the window for all keys and the place legend. Main ones:
F follow the blue car, Tab next car, K jump to the latest crash,
Space pause, `[` `]` simulation speed (x1 to x16), N road-network overlay.

### 3D view (browser)

```bash
uv run main.py --3d          # opens http://localhost:8765
uv run main.py --3d --no-browser
```

Google-Maps-style 3D: satellite ground (Esri World Imagery) under a hazy sky,
~2,100 extruded buildings with sun shadows, and to-scale 3D cars (headlights,
brake lights, hazard lights when crashed) driving live. Click a car for a
chase camera with a speedometer card; the toolbar at the bottom has pause,
speed (1-16x), next car, overview, latest crash, places and help. Keys: H help,
Tab next car, O overview, K latest crash, Space pause, `[` `]` speed,
I places, R road outlines. Needs internet for the map tiles and the two JS
libraries (MapLibre GL 5.24.0, deck.gl 9.4.0 from unpkg).

How it works: `server.py` (aiohttp) runs the same `TrafficWorld` and streams
car positions ~20 times a second over a WebSocket; `web/app.js` only draws
them, smoothing motion between frames. Buildings come from `buildings3d.py`:
Overture Maps outlines (Microsoft + Google AI-detected) with **estimated**
heights, 2-7 floors by footprint size, since the data has no heights.

## What's simulated

- **Cars** (`car.py`): 3.9 m x 1.75 m (Maruti Swift size), drawn to scale,
  keeping left. They drive the fastest route to important places, never exceed
  the speed limit, plan braking for corners and stops, and park 3 s at each
  destination. For now they are blind to each other: no following distance,
  no giving way at junctions. This is the baseline to beat.
- **Collisions** (`traffic.py`): exact overlap test of the cars' rotated
  rectangles every physics step (spatial grid for speed). Classified by the
  angle between the cars: rear-end, side (junctions) or head-on.
  - Both cars stop for 60 s (`CRASH_WAIT`), with hazard lights.
  - A car can't drive into a car in front that it is touching, so pile-ups
    clear from the front. If it is still boxed in 30 s after its own wait
    (`CLEAR_AFTER`), the scene counts as cleared and it drives off.
  - Parked cars are assumed to pull over and can't be hit.
- **Statistics** (top-right panel): total collisions by type, collisions per
  minute and per 100 km, trips, distance, average speed, latest crashes.
  Crash sites stay marked for 2 minutes.

## Map data

- Roads and buildings: OpenStreetMap (`city_data.py`), cached in
  `data/surat_katargam.json`. Private society lanes are drawn grey and not
  used by traffic.
- Important places (hospitals, schools/coaching classes, government/police,
  malls, worship, cinemas): OpenStreetMap plus Overture Maps
  (`overture_places.py`, confidence >= 0.6, duplicates removed).
- Road network (`network.py`): directed graph of drivable roads, one-way
  streets and roundabouts, speed limits (map or default per road type), the
  largest strongly connected part, and A* fastest-route search.

## Files

- `main.py` — entry point
- `city_data.py` — download and cache map data
- `overture_places.py` — extra places from Overture Maps
- `network.py` — road graph, connectivity and routing
- `car.py` — car physics, lane keeping, trips, crash state
- `traffic.py` — many cars, collision detection, statistics
- `viewer.py` — pygame renderer and controls
