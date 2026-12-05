/* 3D view of the Katargam traffic simulation.
 * The Python server runs the simulation; this page only draws it.
 * Positions arrive in local meters (x east, y north) around the map center and are
 * converted to lon/lat with the exact inverse of city_data._to_xy.
 */
/* global maplibregl, deck */

// Fetched through the 'retry' protocol below, so a failed tile is retried on its own
const SAT_TILES = 'retry://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}';
const FRAME_MS = 50;              // server sends a frame every 50 ms
const CRASH_MARK_S = 120;         // crash sites stay marked for 2 minutes (sim time)

// Sun: late morning, from the south-east. One vector drives both the lighting and the
// shadows so they always agree. SUN points from the ground towards the sun (x east, y north, z up).
const SUN_AZIMUTH = 125 * Math.PI / 180, SUN_ELEVATION = 52 * Math.PI / 180;
const SUN = [Math.sin(SUN_AZIMUTH) * Math.cos(SUN_ELEVATION),
             Math.cos(SUN_AZIMUTH) * Math.cos(SUN_ELEVATION), Math.sin(SUN_ELEVATION)];
const SHADOW = [-SUN[0] / SUN[2], -SUN[1] / SUN[2]];   // ground offset per meter of height

// Realistic, muted car paints (Indian streets: mostly white / silver / grey)
const PAINTS = [[238, 238, 236], [206, 209, 213], [160, 165, 171], [98, 102, 110],
                [40, 42, 47], [46, 74, 128], [128, 30, 36], [214, 208, 192]];
const CRASH_RED = [215, 40, 40];
const FOLLOW_BLUE = [60, 150, 255];
const GLASS = [30, 40, 54];
const TRIM = [28, 29, 32];
const HEADLIGHT = [255, 246, 214];
const TAIL_OFF = [120, 18, 18], TAIL_BRAKE = [255, 40, 30];
const WALL_TONES = [[222, 213, 196], [210, 201, 186], [228, 222, 210], [204, 196, 181],
                    [219, 205, 192], [201, 206, 208], [222, 212, 186], [196, 188, 176],
                    [232, 226, 214], [214, 196, 186]];
const ROOF_TONES = [[236, 234, 228], [224, 222, 216], [214, 210, 202], [196, 194, 190]];
const PLACE_COLORS = {
  health: [225, 50, 60], education: [50, 120, 220], government: [130, 70, 180],
  market: [240, 130, 0], transport: [0, 150, 150], worship: [160, 110, 55], leisure: [215, 70, 155],
};
const PLACE_NAMES = {
  health: 'Hospitals & clinics', education: 'Schools & colleges', government: 'Government & police',
  market: 'Markets & malls', transport: 'Stations', worship: 'Places of worship', leisure: 'Cinemas & stadiums',
};

// ---- coordinates ------------------------------------------------------------
let lon0, lat0, kx, ky;
const toLngLat = (x, y, z = 0) => [lon0 + x / kx, lat0 + y / ky, z];

// ---- state ------------------------------------------------------------------
let scene = null;
let prev = null, curr = null;     // last two frames {recv, data}
let crashes = [];
let focus = null, routeStart = null, lastDest = null;
let followId = 0, following = true;
let showPlaces = true, showRoads = false;
let camBearing = null, camTarget = null;
let ws = null, map, overlay;
const S = {};                     // static layers / meshes

// ---- geometry helpers ---------------------------------------------------------
function convexHull(points) {     // monotone chain, points [[x, y], ...]
  const p = points.slice().sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  if (p.length < 3) return p;
  const cross = (o, a, b) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lower = [], upper = [];
  for (const q of p) { while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], q) <= 0) lower.pop(); lower.push(q); }
  for (let i = p.length - 1; i >= 0; i--) { const q = p[i]; while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], q) <= 0) upper.pop(); upper.push(q); }
  return lower.slice(0, -1).concat(upper.slice(0, -1));
}
// Shadow of a vertical prism (footprint, height) on flat ground
const shadowOf = (pts, h) => convexHull(pts.concat(pts.map(([x, y]) => [x + SHADOW[0] * h, y + SHADOW[1] * h])));
const hash = s => { let h = 2166136261; for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619); return h >>> 0; };

// ---- car meshes (meters: x forward, y left, z up; car centered at origin) --------
function buildMesh(solids) {
  const pos = [], nor = [];
  const quad = (a, b, c, d) => {
    const u = [b[0] - a[0], b[1] - a[1], b[2] - a[2]], v = [c[0] - a[0], c[1] - a[1], c[2] - a[2]];
    let n = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
    const L = Math.hypot(...n) || 1; n = n.map(k => k / L);
    for (const p of [a, b, c, a, c, d]) { pos.push(...p); nor.push(...n); }
  };
  for (const [[p0, p1, p2, p3], [p4, p5, p6, p7]] of solids) {   // bottom + top, CCW from above
    quad(p3, p2, p1, p0); quad(p4, p5, p6, p7);
    quad(p0, p1, p5, p4); quad(p1, p2, p6, p5); quad(p2, p3, p7, p6); quad(p3, p0, p4, p7);
  }
  return {
    topology: 'triangle-list',
    attributes: {
      positions: {value: new Float32Array(pos), size: 3},
      normals: {value: new Float32Array(nor), size: 3},
      texCoords: {value: new Float32Array(pos.length / 3 * 2), size: 2},
    },
  };
}
// A box whose top can slope front-to-back (zr at the rear x0, zf at the front x1)
const solid = (x0, x1, y0, y1, z0, zr, zf = zr, insetTop = [0, 0, 0]) => {
  const [ir, ifr, iy] = insetTop;
  return [[[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0]],
          [[x0 + ir, y0 + iy, zr], [x1 - ifr, y0 + iy, zf], [x1 - ifr, y1 - iy, zf], [x0 + ir, y1 - iy, zr]]];
};

function carMeshes(L, W, H) {
  const hl = L / 2, hw = W / 2;
  return {
    // painted body: lower body with a sloping bonnet, plus the roof
    body: buildMesh([
      solid(-hl, hl * 0.42, -hw, hw, 0.32, 0.86, 0.84),
      solid(hl * 0.42, hl, -hw, hw, 0.32, 0.84, 0.70, [0, 0.08, 0.04]),
      solid(-hl * 0.70, hl * 0.10, -hw * 0.80, hw * 0.80, H - 0.07, H),
    ]),
    // tinted glass cabin: wide at the belt line, narrower and shorter at the roof
    glass: buildMesh([solid(-hl * 0.84, hl * 0.42, -hw * 0.93, hw * 0.93, 0.84, H - 0.07, H - 0.07, [hl * 0.14, hl * 0.32, hw * 0.13])]),
    // black trim: tyres and bumpers
    trim: buildMesh([
      solid(hl * 0.52, hl * 0.76, hw * 0.62, hw * 1.0, 0.0, 0.64), solid(hl * 0.52, hl * 0.76, -hw * 1.0, -hw * 0.62, 0.0, 0.64),
      solid(-hl * 0.76, -hl * 0.52, hw * 0.62, hw * 1.0, 0.0, 0.64), solid(-hl * 0.76, -hl * 0.52, -hw * 1.0, -hw * 0.62, 0.0, 0.64),
      solid(hl - 0.06, hl + 0.04, -hw * 0.96, hw * 0.96, 0.24, 0.46), solid(-hl - 0.04, -hl + 0.06, -hw * 0.96, hw * 0.96, 0.24, 0.48),
    ]),
    head: buildMesh([solid(hl - 0.03, hl + 0.02, hw * 0.48, hw * 0.88, 0.58, 0.69), solid(hl - 0.03, hl + 0.02, -hw * 0.88, -hw * 0.48, 0.58, 0.69)]),
    tail: buildMesh([solid(-hl - 0.02, -hl + 0.03, hw * 0.55, hw * 0.92, 0.66, 0.80), solid(-hl - 0.02, -hl + 0.03, -hw * 0.92, -hw * 0.55, 0.66, 0.80)]),
  };
}

// ---- data ---------------------------------------------------------------------
async function loadScene() {
  scene = await (await fetch('/scene.json')).json();
  [lon0, lat0] = scene.center;
  kx = 111320 * Math.cos(lat0 * Math.PI / 180);
  ky = 110540;
  for (const b of scene.buildings) {
    const k = hash(b.pts.length + ':' + b.pts[0].join(','));
    b.ll = b.pts.map(([x, y]) => toLngLat(x, y));
    b.wall = WALL_TONES[k % WALL_TONES.length];
    b.roof = ROOF_TONES[(k >>> 8) % ROOF_TONES.length];
    b.roofLL = b.pts.map(([x, y]) => toLngLat(x, y, b.h + 0.05));
    b.shadow = shadowOf(b.pts, b.h).map(([x, y]) => toLngLat(x, y, 0.03));
  }
  for (const r of scene.roads) r.ll = r.pts.map(([x, y]) => toLngLat(x, y, 0.05));
  for (const p of scene.places) p.ll = toLngLat(p.x, p.y, 0);
  document.getElementById('legend').innerHTML = Object.entries(PLACE_NAMES)
    .filter(([c]) => scene.places.some(p => p.cat === c))
    .map(([c, n]) => `<span style="--dot: rgb(${PLACE_COLORS[c]})">${n} (${scene.places.filter(p => p.cat === c).length})</span>`)
    .join('');
}

function connect() {
  ws = new WebSocket(`ws://${location.host}/ws`);
  ws.onopen = () => sendFollow();
  ws.onmessage = ev => {
    const data = JSON.parse(ev.data);
    prev = curr;
    curr = {recv: performance.now(), data};
    for (const c of data.crashes) { crashes.push(c); if (prev) toast(c); }
    focus = data.focus || null;
    updateHud(data);
  };
  ws.onclose = () => {
    $('summary').innerHTML = '<span style="color:#ff9a9a">Disconnected. Is <code>uv run main.py --3d</code> running? Retrying…</span>';
    setTimeout(connect, 2000);
  };
}
const send = msg => ws && ws.readyState === 1 && ws.send(JSON.stringify(msg));
const sendFollow = () => send({cmd: 'follow', id: following ? followId : null});

// Car states interpolated between the last two frames for smooth motion
function carStates(now) {
  if (!curr) return [];
  const a = prev ? Math.min(1, (now - curr.recv) / FRAME_MS) : 1;
  const before = new Map(prev ? prev.data.cars.map(c => [c[0], c]) : []);
  return curr.data.cars.map(c => {
    const p = before.get(c[0]) || c;
    let dh = c[3] - p[3];
    dh = Math.atan2(Math.sin(dh), Math.cos(dh));
    return {id: c[0], x: p[1] + (c[1] - p[1]) * a, y: p[2] + (c[2] - p[2]) * a, h: p[3] + dh * a,
            v: c[4], state: c[5], braking: c[5] === 0 && p[4] - c[4] > 0.04};
  });
}

// ---- layers ---------------------------------------------------------------------
function makeStaticLayers() {
  S.mesh = carMeshes(scene.car.length, scene.car.width, scene.car.height);
  S.shadows = new deck.SolidPolygonLayer({
    id: 'building-shadows', data: scene.buildings,
    getPolygon: b => b.shadow, getFillColor: [16, 22, 30, 105],
  });
  S.buildings = new deck.SolidPolygonLayer({
    id: 'buildings', data: scene.buildings, extruded: true,
    getPolygon: b => b.ll, getElevation: b => b.h, getFillColor: b => b.wall,
    material: {ambient: 0.42, diffuse: 0.68, shininess: 6, specularColor: [18, 18, 18]},
  });
  S.roofs = new deck.SolidPolygonLayer({   // lighter, slightly separate roofs read much better from above
    id: 'roofs', data: scene.buildings,
    getPolygon: b => b.roofLL, getFillColor: b => b.roof,
  });
  S.edges = new deck.PathLayer({            // crisp roof outlines
    id: 'roof-edges', data: scene.buildings,
    getPath: b => [...b.roofLL, b.roofLL[0]], getColor: [90, 84, 76, 110],
    getWidth: 1, widthUnits: 'pixels',
  });
  S.roads = new deck.PathLayer({
    id: 'roads', data: scene.roads, getPath: r => r.ll, getWidth: r => r.w, widthUnits: 'meters',
    getColor: r => r.private ? [200, 195, 190, 70] : [255, 255, 255, 80], capRounded: true, jointRounded: true,
  });
}

// Important places as HTML markers: crisp at any tilt, and Gujarati names render properly
const markers = [];
function makePlaceMarkers() {
  for (const p of scene.places) {
    const el = document.createElement('div');
    el.className = 'place' + (p.major ? ' major' : '');
    el.innerHTML = `<span class="pdot" style="background: rgb(${PLACE_COLORS[p.cat]})"></span>` +
                   (p.name ? `<span class="plabel"></span>` : '');
    if (p.name) el.querySelector('.plabel').textContent = p.name;
    el.title = `${p.name || ''} (${PLACE_NAMES[p.cat]})`;
    const m = new maplibregl.Marker({element: el, anchor: 'bottom'}).setLngLat(p.ll.slice(0, 2)).addTo(map);
    markers.push({p, el, m, shown: true, label: true});
  }
  markers.sort((a, b) => b.p.major - a.p.major);
}
function updatePlaceMarkers() {
  const zoom = map.getZoom(), pitch = map.getPitch();
  const c = map.getCenter();
  const cx = (c.lng - lon0) * kx, cy = (c.lat - lat0) * ky;
  const reach = pitch > 55 ? (zoom >= 19.5 ? 170 : zoom >= 18.5 ? 300 : 700) : 3000;   // hide far-off markers at steep tilt
  const horizonY = map.getCanvas().clientHeight * 0.2;               // labels near the horizon bunch up
  const taken = [];                                                    // screen boxes of placed labels
  const overlaps = r => taken.some(t => r.x0 < t.x1 && r.x1 > t.x0 && r.y0 < t.y1 && r.y1 > t.y0);
  for (const k of markers) {      // markers are sorted major-first, so they win label space
    const d = Math.hypot(k.p.x - cx, k.p.y - cy);
    const shown = showPlaces && d < reach;
    let label = shown && k.p.name && (k.p.major ? zoom > 15.8 : zoom > 17.6) && d < reach * 0.7;
    if (label) {                  // skip labels that would overlap one already placed
      const pt = map.project(k.p.ll.slice(0, 2));
      const w = Math.min(220, k.p.name.length * 6.6 + 16);
      const r = {x0: pt.x - w / 2, x1: pt.x + w / 2, y0: pt.y - 34, y1: pt.y - 12};
      if (pt.y < horizonY || overlaps(r)) label = false; else taken.push(r);
    }
    if (shown !== k.shown) { k.el.style.display = shown ? '' : 'none'; k.shown = shown; }
    if (label !== k.label) { k.el.classList.toggle('nolabel', !label); k.label = label; }
  }
}

function buildLayers(now) {
  const cars = carStates(now);
  const t = curr ? curr.data.t : 0;
  const blink = Math.floor(now / 420) % 2 === 0;
  const paint = c => c.state === 2 ? CRASH_RED : PAINTS[c.id % PAINTS.length];
  const orient = c => [0, c.h * 180 / Math.PI, 0];
  const pos = c => toLngLat(c.x, c.y, 0);
  const mesh = (id, m, getColor, material, extra = {}) => new deck.SimpleMeshLayer({
    id, data: cars, mesh: m, getPosition: pos, getOrientation: orient, getColor,
    material, pickable: true, onClick: info => info.object && followCar(info.object.id), ...extra,
  });

  const layers = [S.shadows];
  // car shadows (same sun as the buildings)
  const hl = scene.car.length / 2, hw = scene.car.width / 2, H = scene.car.height;
  layers.push(new deck.SolidPolygonLayer({
    id: 'car-shadows', data: cars, getFillColor: [8, 12, 18, 120],
    getPolygon: c => {
      const fx = Math.cos(c.h), fy = Math.sin(c.h);
      const rect = [[hl, hw], [hl, -hw], [-hl, -hw], [-hl, hw]].map(([a, b]) => [c.x + fx * a - fy * b, c.y + fy * a + fx * b]);
      return shadowOf(rect, H * 0.8).map(([x, y]) => toLngLat(x, y, 0.04));
    },
  }));
  if (showRoads) layers.push(S.roads);
  layers.push(S.buildings, S.roofs, S.edges);

  // followed car: route + ring
  const followed = following ? cars.find(c => c.id === followId) : null;
  if (followed && focus && focus.route) {
    layers.push(new deck.PathLayer({
      id: 'route', data: [focus.route.map(([x, y]) => toLngLat(x, y, 0.12))],
      getPath: d => d, getWidth: 0.9, widthUnits: 'meters', widthMinPixels: 2,
      getColor: [...FOLLOW_BLUE, 150], capRounded: true, jointRounded: true,
    }));
  }
  if (followed) {
    layers.push(new deck.ScatterplotLayer({
      id: 'follow-ring', data: [followed], getPosition: c => toLngLat(c.x, c.y, 0.08),
      getRadius: 3.2, filled: true, getFillColor: [...FOLLOW_BLUE, 40], stroked: true,
      getLineColor: [...FOLLOW_BLUE, 230], lineWidthUnits: 'pixels', getLineWidth: 2,
    }));
  }
  // recent crash sites: soft red discs
  const recent = crashes.filter(c => t - c.t < CRASH_MARK_S);
  layers.push(new deck.ScatterplotLayer({
    id: 'crash-sites', data: recent, getPosition: c => toLngLat(c.x, c.y, 0.06),
    getRadius: 5, radiusMinPixels: 4, getFillColor: c => [255, 50, 50, Math.max(25, 90 - (t - c.t))],
    stroked: true, getLineColor: [255, 70, 70, 200], lineWidthUnits: 'pixels', getLineWidth: 1.5,
    updateTriggers: {data: recent.length, getFillColor: Math.floor(t)},
  }));

  // cars, to scale
  layers.push(mesh('car-body', S.mesh.body, paint, {ambient: 0.45, diffuse: 0.65, shininess: 80, specularColor: [110, 110, 110]}));
  layers.push(mesh('car-glass', S.mesh.glass, GLASS, {ambient: 0.35, diffuse: 0.4, shininess: 140, specularColor: [190, 200, 220]}));
  layers.push(mesh('car-trim', S.mesh.trim, TRIM, {ambient: 0.5, diffuse: 0.4, shininess: 10, specularColor: [20, 20, 20]}));
  layers.push(mesh('car-head', S.mesh.head, HEADLIGHT, {ambient: 1.0, diffuse: 0.2, shininess: 1, specularColor: [0, 0, 0]}));
  layers.push(mesh('car-tail', S.mesh.tail, c => (c.braking || c.state === 2 && blink) ? TAIL_BRAKE : TAIL_OFF,
                   {ambient: 1.0, diffuse: 0.2, shininess: 1, specularColor: [0, 0, 0]},
                   {updateTriggers: {getColor: [blink, cars.filter(c => c.braking).length]}}));
  // hazard lights blink on crashed cars
  if (blink) {
    const lights = [];
    const lx = hl - 0.05, ly = hw - 0.12;
    for (const c of cars) {
      if (c.state !== 2) continue;
      const fx = Math.cos(c.h), fy = Math.sin(c.h);
      for (const [a, b] of [[lx, ly], [lx, -ly], [-lx, ly], [-lx, -ly]]) {
        lights.push(toLngLat(c.x + fx * a - fy * b, c.y + fy * a + fx * b, 0.75));
      }
    }
    layers.push(new deck.ScatterplotLayer({
      id: 'hazards', data: lights, getPosition: d => d, getRadius: 0.28, radiusMinPixels: 2,
      getFillColor: [255, 165, 0], billboard: true, updateTriggers: {data: lights.length},
    }));
  }
  return {layers, followed};
}

// ---- camera -------------------------------------------------------------------
function followCar(id) {
  followId = id;
  following = true;
  camBearing = null;
  sendFollow();
  camTarget = {zoom: 20.3, pitch: 70};
}

function stopFollowing() {
  following = false;
  sendFollow();
  map.easeTo({padding: {top: 0, bottom: 0, left: 0, right: 0}, duration: 400});
}

function updateCamera(followed) {
  if (!following || !followed) return;
  const target = 90 - followed.h * 180 / Math.PI;      // math angle -> compass bearing
  if (camBearing === null) camBearing = target;
  camBearing += (((target - camBearing + 540) % 360) - 180) * 0.05;   // smooth turning
  const view = {center: toLngLat(followed.x, followed.y).slice(0, 2), bearing: camBearing,
                padding: {top: map.getCanvas().clientHeight * 0.32, bottom: 0, left: 0, right: 0}};
  if (camTarget) {    // ease in; afterwards the user's own zoom / tilt is kept
    const z = map.getZoom(), p = map.getPitch();
    view.zoom = z + (camTarget.zoom - z) * 0.08;
    view.pitch = p + (camTarget.pitch - p) * 0.08;
    if (Math.abs(camTarget.zoom - z) < 0.02 && Math.abs(camTarget.pitch - p) < 0.3) camTarget = null;
  }
  map.jumpTo(view);
}

function overview() {
  following = false;
  sendFollow();
  map.easeTo({center: [lon0, lat0], zoom: 16.3, pitch: 52, bearing: -18, duration: 1400,
              padding: {top: 0, bottom: 0, left: 0, right: 0}});
}

function flyToCrash() {
  const c = crashes[crashes.length - 1];
  if (!c) return;
  following = false;
  sendFollow();
  map.easeTo({center: toLngLat(c.x, c.y).slice(0, 2), zoom: 19.6, pitch: 62, duration: 1200,
              padding: {top: 0, bottom: 0, left: 0, right: 0}});
}

// ---- HUD ----------------------------------------------------------------------
const $ = id => document.getElementById(id);
const fmtTime = t => `${Math.floor(t / 3600)}:${String(Math.floor(t / 60) % 60).padStart(2, '0')}:${String(Math.floor(t) % 60).padStart(2, '0')}`;

function toast(c) {
  const el = document.createElement('div');
  el.className = 'toast';
  el.textContent = `💥 ${c.kind[0].toUpperCase() + c.kind.slice(1)} collision on ${c.road}`;
  $('toasts').prepend(el);
  while ($('toasts').children.length > 3) $('toasts').lastChild.remove();
  setTimeout(() => el.remove(), 3300);
}

function updateHud(d) {
  const s = d.stats;
  $('summary').textContent = `${s.cars} cars · ${fmtTime(d.t)} · ${d.speed}×${d.paused ? ' · paused' : ''}`;
  $('s-coll').textContent = s.collisions;
  $('s-rate').textContent = s.per_min.toFixed(1);
  $('s-crashed').textContent = s.crashed;
  const tot = Math.max(1, s.collisions);
  $('b-rear').style.width = `${100 * s['rear-end'] / tot}%`;
  $('b-side').style.width = `${100 * s.side / tot}%`;
  $('b-head').style.width = `${100 * s['head-on'] / tot}%`;
  $('s-rear').textContent = s['rear-end'];
  $('s-side').textContent = s.side;
  $('s-head').textContent = s['head-on'];
  $('s-100km').textContent = s.per_100km.toFixed(0);
  $('s-trips').textContent = s.trips;
  $('s-km').textContent = `${s.km.toFixed(1)} km`;
  $('s-speed').textContent = `${s.avg_kmh.toFixed(0)} km/h`;
  $('s-recent').innerHTML = crashes.slice(-3).reverse().map(c =>
    `<div>${c.kind} · ${c.road} · ${Math.round(d.t - c.t)}s ago</div>`).join('');

  // pause / speed buttons
  $('t-pause').textContent = d.paused ? '▶' : '⏸';
  for (const b of $('t-speeds').children) b.classList.toggle('active', +b.dataset.speed === d.speed);

  // followed-car card
  const f = d.focus;
  $('carcard').classList.toggle('hidden', !(following && f));
  if (following && f) {
    $('c-name').textContent = `Car ${f.id + 1}`;
    $('c-swatch').style.background = `rgb(${PAINTS[f.id % PAINTS.length]})`;
    const st = $('c-state');
    st.className = 'pill ' + f.state;
    st.textContent = f.state === 'crashed' ? `crashed · ${Math.ceil(f.wait)}s` : f.state;
    $('c-speed').textContent = (f.v * 3.6).toFixed(0);
    if (f.state === 'driving') {
      $('c-limit').textContent = (f.limit * 3.6).toFixed(0);
      if (f.dest !== lastDest) { lastDest = f.dest; routeStart = f.remaining; }
      routeStart = Math.max(routeStart || 0, f.remaining);
      $('c-dest').textContent = `→ ${f.dest}`;
      $('c-progress').style.width = `${100 * (1 - f.remaining / routeStart)}%`;
      $('c-meta').textContent = `${(f.remaining / 1000).toFixed(2)} km left · trips ${f.trips} · crashes ${f.crashes}`;
    } else {
      $('c-dest').textContent = f.state === 'parked' ? 'Parked, choosing the next trip' : 'Stopped at the crash scene';
      $('c-meta').textContent = `trips ${f.trips} · crashes ${f.crashes}`;
    }
  }
}

// ---- input --------------------------------------------------------------------
function setSpeed(v) { send({cmd: 'speed', value: v}); }
function nextCar() { if (curr) followCar(following ? (followId + 1) % curr.data.cars.length : followId); }
function togglePlaces() { showPlaces = !showPlaces; $('t-places').classList.toggle('on', showPlaces); updatePlaceMarkers(); }

function onKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  const speed = curr ? curr.data.speed : 1;
  switch (e.key) {
    case 'h': case 'H': $('help').classList.toggle('hidden'); break;
    case 'f': case 'F': following ? stopFollowing() : followCar(followId); break;
    case 'Tab': e.preventDefault(); nextCar(); break;
    case 'o': case 'O': overview(); break;
    case 'k': case 'K': flyToCrash(); break;
    case ' ': e.preventDefault(); send({cmd: 'pause'}); break;
    case ']': setSpeed(Math.min(16, speed * 2)); break;
    case '[': setSpeed(Math.max(1, Math.floor(speed / 2))); break;
    case 'i': case 'I': togglePlaces(); break;
    case 'r': case 'R': showRoads = !showRoads; break;
    case 'Escape': $('help').classList.add('hidden'); break;
  }
}

function wireToolbar() {
  $('t-pause').onclick = () => send({cmd: 'pause'});
  for (const b of $('t-speeds').children) b.onclick = () => setSpeed(+b.dataset.speed);
  $('t-follow').onclick = nextCar;
  $('t-overview').onclick = overview;
  $('t-crash').onclick = flyToCrash;
  $('t-places').onclick = togglePlaces;
  $('t-help').onclick = () => $('help').classList.toggle('hidden');
  for (const b of document.querySelectorAll('#toolbar button')) b.addEventListener('mouseup', () => b.blur());
}

// ---- main ---------------------------------------------------------------------
// Satellite tiles: retry each failed download (flaky network / server throttling) up to 3 times.
// Doing it per tile avoids reloading the whole source, which can break MapLibre mid-render.
maplibregl.addProtocol('retry', async (params, abortController) => {
  const url = params.url.replace('retry://', 'https://');
  for (let attempt = 0; attempt < 3; attempt++) {
    try {
      const res = await fetch(url, {signal: abortController.signal});
      if (res.ok) return {data: await res.arrayBuffer()};
    } catch (err) {
      if (abortController.signal.aborted) throw err;     // tile no longer needed
    }
    await new Promise(r => setTimeout(r, 700 * (attempt + 1)));
  }
  throw new Error('satellite tile failed: ' + url);
});

async function main() {
  await loadScene();
  const pad = 0.02;
  map = new maplibregl.Map({
    container: 'map',
    style: {
      version: 8,
      sources: {
        sat: {type: 'raster', tiles: [SAT_TILES], tileSize: 256, maxzoom: 19,
              attribution: 'Imagery © Esri, Maxar, Earthstar Geographics · Buildings © Overture Maps (Microsoft, Google) · Roads © OpenStreetMap'},
      },
      sky: {   // blue sky with a hazy horizon; fog softens distant ground
        'sky-color': '#86b6e3', 'horizon-color': '#dfe9f0', 'fog-color': '#d8e2e8',
        'sky-horizon-blend': 0.6, 'horizon-fog-blend': 0.8, 'fog-ground-blend': 0.55, 'atmosphere-blend': 0,
      },
      layers: [
        {id: 'bg', type: 'background', paint: {'background-color': '#9c968a'}},   // earth tone behind missing tiles
        {id: 'sat', type: 'raster', source: 'sat',
         paint: {'raster-saturation': -0.2, 'raster-contrast': 0.08, 'raster-brightness-max': 0.92, 'raster-fade-duration': 200}},
      ],
    },
    center: [lon0, lat0], zoom: 16.3, pitch: 52, bearing: -18,
    minZoom: 14.5, maxZoom: 20.4, maxPitch: 78,
    maxBounds: [[lon0 - pad * 1.6, lat0 - pad], [lon0 + pad * 1.6, lat0 + pad]],
    canvasContextAttributes: {antialias: true},
    attributionControl: {compact: true},
  });
  map.on('dragstart', e => { if (e.originalEvent && following) stopFollowing(); });

  const lighting = new deck.LightingEffect({
    ambient: new deck.AmbientLight({color: [235, 240, 255], intensity: 0.8}),
    sun: new deck.DirectionalLight({color: [255, 244, 225], intensity: 1.55, direction: SUN.map(v => -v)}),
    fill: new deck.DirectionalLight({color: [200, 215, 255], intensity: 0.25, direction: [SUN[0], SUN[1], -0.6]}),
  });
  overlay = new deck.MapboxOverlay({interleaved: true, effects: [lighting], layers: []});
  map.addControl(overlay);
  makeStaticLayers();
  makePlaceMarkers();
  wireToolbar();
  // capture phase: keys reach us even if the map canvas has focus
  window.addEventListener('keydown', onKey, true);
  connect();

  let started = false, lastMarkerUpdate = 0;
  let lastError = '';
  const frame = () => {
    requestAnimationFrame(frame);        // schedule first: one bad frame must never stop rendering
    if (!map.isStyleLoaded()) return;    // don't wait for every satellite tile
    try {
      const now = performance.now();
      const {layers, followed} = buildLayers(now);
      overlay.setProps({layers});
      if (followed && !started) {        // first frame with cars: drop into the chase camera
        started = true;
        $('loading').classList.add('done');
        map.getCanvas().focus();         // so keyboard shortcuts work without clicking first
        const attrib = document.querySelector('.maplibregl-ctrl-attrib');   // start collapsed to the (i) button
        if (attrib) { attrib.removeAttribute('open'); attrib.classList.remove('maplibregl-compact-show'); }
        followCar(followId);
      }
      updateCamera(followed);
      if (now - lastMarkerUpdate > 150) { lastMarkerUpdate = now; updatePlaceMarkers(); }
    } catch (err) {
      if (String(err) !== lastError) { lastError = String(err); console.error('frame error:', err.stack || err); }
    }
  };
  requestAnimationFrame(frame);
}

main().catch(err => {
  $('loading-text').textContent = 'Error: ' + err.message;
  console.error(err);
});
