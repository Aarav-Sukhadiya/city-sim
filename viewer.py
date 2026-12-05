"""Top-down 2D viewer for city data (roads + buildings + road network) using pygame."""

import math

import pygame

from network import ROAD_WIDTH_M

# Road width in meters and color, by OSM highway type.
_ROAD_COLOR = {   # soft tones: major roads slightly warm, the rest white
    "motorway": (248, 222, 214), "trunk": (249, 228, 214), "primary": (250, 236, 214),
    "secondary": (250, 244, 224), "tertiary": (255, 255, 255), "residential": (255, 255, 255),
    "unclassified": (255, 255, 255), "living_street": (246, 246, 246), "service": (255, 255, 255),
}
# Road type -> (width in meters, color); widths come from the network so cars match the drawing.
ROAD_STYLE = {t: (w, _ROAD_COLOR[t.removesuffix("_link")]) for t, w in ROAD_WIDTH_M.items()}
PATH_STYLE = (2, (200, 190, 180))   # footway, path, cycleway, steps, ...
# Importance, minor -> major: minor roads are drawn first so major ones sit on top,
# and major roads get their names placed first.
ROAD_ORDER = ["service", "living_street", "residential", "unclassified",
              "tertiary_link", "tertiary", "secondary_link", "secondary",
              "primary_link", "primary", "trunk_link", "trunk", "motorway_link", "motorway"]
MAJOR_RANK = ROAD_ORDER.index("tertiary_link")  # tertiary and above are "major"

BG = (242, 239, 233)
ROAD_EDGE = (190, 185, 180)
PRIVATE_ROAD = (222, 216, 210)
BUILDING_FILL = (217, 208, 201)
BUILDING_EDGE = (180, 168, 158)
LABEL = (60, 60, 60)
HUD_BG = (30, 30, 30)
HUD_FG = (235, 235, 235)
NET_MAIN = (40, 110, 220)       # connected network
NET_ISOLATED = (220, 60, 60)    # parts cars can't fully reach / leave
NET_NODE = (20, 60, 140)
ROUTE = (255, 120, 0)
START, GOAL = (30, 170, 70), (210, 40, 40)
CRASH = (225, 30, 30)
CAR_BODY = (80, 86, 98)           # ordinary cars: dark grey, stands out on white roads
CAR_FOLLOWED = (30, 110, 230)     # the car the camera follows
CRASH_MARK_SECONDS = 120          # crash sites stay marked this long (sim time)
CAR_LEN_M = 3.9

# Important places: category -> (marker letter, color, legend name)
PLACE_STYLE = {
    "health":     ("H", (215, 40, 50),   "Hospitals & clinics"),
    "education":  ("S", (40, 110, 210),  "Schools & colleges"),
    "government": ("G", (120, 60, 170),  "Government & police"),
    "market":     ("M", (235, 125, 0),   "Markets & malls"),
    "transport":  ("T", (0, 140, 140),   "Stations"),
    "worship":    ("W", (150, 100, 50),  "Places of worship"),
    "leisure":    ("E", (210, 60, 150),  "Cinemas & stadiums"),
}


def _thick_polyline(surface, color, pts, width):
    """Draw a polyline with exact width: one quad per segment plus round joints."""
    half = width / 2
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        dx, dy = x1 - x0, y1 - y0
        length = (dx * dx + dy * dy) ** 0.5
        if length == 0:
            continue
        nx, ny = -dy / length * half, dx / length * half
        pygame.draw.polygon(surface, color, [(x0 + nx, y0 + ny), (x1 + nx, y1 + ny),
                                             (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)])
    for p in pts:
        pygame.draw.circle(surface, color, p, half)


def _bounds(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _point_along(pts, frac):
    """Point and direction (unit vector) at a fraction of a polyline's length."""
    seglens = [math.dist(a, b) for a, b in zip(pts, pts[1:])]
    target = sum(seglens) * frac
    for (a, b), L in zip(zip(pts, pts[1:]), seglens):
        if target <= L and L > 0:
            t = target / L
            return ((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t),
                    ((b[0] - a[0]) / L, (b[1] - a[1]) / L))
        target -= L
    a, b = pts[-2], pts[-1]
    L = math.dist(a, b) or 1
    return b, ((b[0] - a[0]) / L, (b[1] - a[1]) / L)


class Viewer:
    def __init__(self, city, network, world=None, size=(1280, 800)):
        pygame.init()
        pygame.display.set_caption(f"City Sim - {city['name']}")
        self.screen = pygame.display.set_mode(size, pygame.RESIZABLE)
        self.font = pygame.font.SysFont("sans", 12)
        # Fonts for Indian-script names (fall back to the default font if missing)
        self.script_fonts = [
            ((0x0A80, 0x0AFF), pygame.font.SysFont("notosansgujaratiui,notosansgujarati,sans", 12)),
            ((0x0900, 0x097F), pygame.font.SysFont("notosansdevanagariui,notosansdevanagari,sans", 12)),
        ]
        self.hud_font = pygame.font.SysFont("sans", 14)
        self.city = city
        self.net = network
        self.net_stats = network.stats()
        self._label_cache = {}

        self.roads = []
        for r in city["roads"]:
            width, color = ROAD_STYLE.get(r["type"], PATH_STYLE)
            is_path = r["type"] not in ROAD_STYLE
            if r["tags"].get("access") in ("private", "no"):
                color = PRIVATE_ROAD   # e.g. gated society lanes: not used by traffic
            rank = -1 if is_path else ROAD_ORDER.index(r["type"])
            self.roads.append({**r, "w": width, "color": color, "rank": rank,
                               "is_path": is_path, "bb": _bounds(r["pts"])})
        self.roads.sort(key=lambda r: r["rank"])

        # One label per street name, placed at the middle of its longest piece.
        longest = {}
        for r in self.roads:
            if r["name"] and not r["is_path"]:
                L = sum(math.dist(a, b) for a, b in zip(r["pts"], r["pts"][1:]))
                if L > longest.get(r["name"], (0,))[0]:
                    longest[r["name"]] = (L, r)
        self.road_labels = sorted(
            ((r["rank"], name, _point_along(r["pts"], 0.5)[0]) for name, (_, r) in longest.items()),
            reverse=True)

        self.buildings = [{**b, "bb": _bounds(b["pts"])} for b in city["buildings"]]
        for b in self.buildings:
            xs, ys = zip(*b["pts"])
            b["c"] = (sum(xs) / len(xs), sum(ys) / len(ys))

        # Network edges to draw (one per road piece, not one per direction)
        self.net_edges = [(e, _bounds(e.pts)) for e in network.edges
                          if e.twin is None or e.id < e.twin.id]

        self.places = sorted(city.get("places", []), key=lambda p: p["major"])  # major on top
        self.place_counts = {c: sum(p["cat"] == c for p in self.places) for c in PLACE_STYLE}
        self._marker_cache = {}

        self.show_places = True
        self.show_labels = True
        self.show_paths = False
        self.show_network = False
        self.show_help = False
        self.route_ends = []   # [start_node, goal_node]
        self.route = None      # list of edges, or None if unreachable
        self.world = world
        self.cars = world.cars if world else []
        self.followed = 0               # index of the car the camera follows
        self.follow = bool(self.cars)
        self.paused = False
        self.sim_speed = 1
        self.reset_view()
        if self.cars:
            self.scale = 3.0            # close enough to see cars to scale (3 px per meter)

    # ---- view transform -------------------------------------------------
    def reset_view(self):
        w, h = self.screen.get_size()
        half = self.city["half_size"]
        self.scale = min(w, h) / (2 * half)  # pixels per meter
        self.cx, self.cy = 0.0, 0.0          # world point at screen center
        self.dirty = True

    def to_screen(self, x, y):
        w, h = self.screen.get_size()
        return (w / 2 + (x - self.cx) * self.scale,
                h / 2 - (y - self.cy) * self.scale)

    def to_world(self, sx, sy):
        w, h = self.screen.get_size()
        return (self.cx + (sx - w / 2) / self.scale,
                self.cy - (sy - h / 2) / self.scale)

    def visible_world_box(self):
        w, h = self.screen.get_size()
        x0, y1 = self.to_world(0, 0)
        x1, y0 = self.to_world(w, h)
        return x0, y0, x1, y1

    # ---- drawing --------------------------------------------------------
    def draw(self):
        scr = self.screen
        scr.fill(BG)
        vx0, vy0, vx1, vy1 = self.visible_world_box()

        def visible(bb):
            return not (bb[2] < vx0 or bb[0] > vx1 or bb[3] < vy0 or bb[1] > vy1)

        # Buildings
        for b in self.buildings:
            if visible(b["bb"]):
                pts = [self.to_screen(*p) for p in b["pts"]]
                pygame.draw.polygon(scr, BUILDING_FILL, pts)
                if self.scale > 0.6:
                    pygame.draw.polygon(scr, BUILDING_EDGE, pts, 1)

        # Roads: outline pass then fill pass, so junctions look clean
        roads = [r for r in self.roads if visible(r["bb"])
                 and (self.show_paths or not r["is_path"])]
        for outline in (True, False):
            for r in roads:
                if r["is_path"] and outline:
                    continue
                px = max(1, int(r["w"] * self.scale))
                if outline:
                    px += 2
                color = ROAD_EDGE if outline else r["color"]
                pts = [self.to_screen(*p) for p in r["pts"]]
                if px <= 3:
                    pygame.draw.lines(scr, color, False, pts, px)
                else:
                    _thick_polyline(scr, color, pts, px)

        if self.show_network:
            self.draw_network(visible)
        self.draw_route()
        if self.show_places:
            self.draw_places()
        self.draw_cars()
        if self.show_labels:
            self.draw_labels()
        self.draw_hud()
        if self.show_help:
            self.draw_help()
        pygame.display.flip()
        self.dirty = False

    def draw_network(self, visible):
        scr = self.screen
        for e, bb in self.net_edges:
            if not visible(bb):
                continue
            color = NET_MAIN if e.main else NET_ISOLATED
            pts = [self.to_screen(*p) for p in e.pts]
            pygame.draw.lines(scr, color, False, pts, 2)
            if e.twin is None and self.scale > 1.2:   # one-way: arrow at the middle
                (mx, my), (dx, dy) = _point_along(e.pts, 0.5)
                sx, sy = self.to_screen(mx, my)
                dx, dy = dx, -dy                      # screen y points down
                s = 6
                pygame.draw.polygon(scr, color, [
                    (sx + dx * s, sy + dy * s),
                    (sx - dx * s - dy * s * 0.7, sy - dy * s + dx * s * 0.7),
                    (sx - dx * s + dy * s * 0.7, sy - dy * s - dx * s * 0.7)])
        if self.scale > 0.8:
            for n in self.net.nodes.values():
                if n.degree >= 3:
                    pygame.draw.circle(scr, NET_NODE if n.main else NET_ISOLATED,
                                       self.to_screen(n.x, n.y), 3)

    def _marker(self, cat, major):
        key = (cat, major)
        surf = self._marker_cache.get(key)
        if surf is None:
            letter, color, _ = PLACE_STYLE[cat]
            r = 10 if major else 8
            surf = pygame.Surface((2 * r + 2, 2 * r + 2), pygame.SRCALPHA)
            pygame.draw.circle(surf, (255, 255, 255), (r + 1, r + 1), r + 1)
            pygame.draw.circle(surf, color, (r + 1, r + 1), r - 1)
            font = self.hud_font if major else self.font
            t = font.render(letter, True, (255, 255, 255))
            surf.blit(t, t.get_rect(center=(r + 1, r + 1)))
            self._marker_cache[key] = surf
        return surf

    def draw_places(self):
        w, h = self.screen.get_size()
        for p in self.places:
            sx, sy = self.to_screen(p["x"], p["y"])
            if -20 < sx < w + 20 and -20 < sy < h + 20:
                m = self._marker(p["cat"], p["major"])
                self.screen.blit(m, m.get_rect(center=(sx, sy)))

    def draw_help(self):
        onoff = lambda flag: "on" if flag else "off"
        keys = [
            ("Drag / WASD", "move around (stops following)"),
            ("Wheel / + -", "zoom"),
            ("F", "follow the blue car"),
            ("Tab", "follow the next car"),
            ("K", "jump to the latest crash"),
            ("Space", "pause" + ("  (paused)" if self.paused else "")),
            ("[  ]", f"simulation speed (now x{self.sim_speed})"),
            ("Click x2", "fastest route between 2 points (C clears)"),
            ("I", f"important places ({onoff(self.show_places)})"),
            ("L", f"labels ({onoff(self.show_labels)})"),
            ("N", f"road network overlay ({onoff(self.show_network)})"),
            ("R", "reset view"),
            ("H / Esc", "close help / quit"),
        ]
        scr = self.screen
        w, h = scr.get_size()
        row_h = 20
        legend = [(c, n) for c, n in self.place_counts.items() if n]
        box = pygame.Rect(0, 0, 420, row_h * (len(keys) + len(legend)) + 60)
        box.center = (w / 2, h / 2)
        pygame.draw.rect(scr, HUD_BG, box, border_radius=8)
        y = box.y + 12
        for k, desc in keys:
            scr.blit(self.hud_font.render(k, True, (255, 210, 120)), (box.x + 16, y))
            scr.blit(self.hud_font.render(desc, True, HUD_FG), (box.x + 120, y))
            y += row_h
        y += 10
        scr.blit(self.hud_font.render("Important places", True, (255, 210, 120)), (box.x + 16, y))
        y += row_h + 4
        for cat, n in legend:
            m = self._marker(cat, False)
            scr.blit(m, m.get_rect(center=(box.x + 26, y + 8)))
            scr.blit(self.font.render(f"{PLACE_STYLE[cat][2]}  ({n})", True, HUD_FG), (box.x + 44, y + 1))
            y += row_h

    def draw_legend(self):
        rows = [(c, n) for c, n in self.place_counts.items() if n]
        if not rows:
            return
        scr = self.screen
        w, h = scr.get_size()
        row_h = 22
        box = pygame.Rect(0, 0, 230, row_h * len(rows) + 30)
        box.bottomright = (w - 10, h - 10)
        pygame.draw.rect(scr, HUD_BG, box, border_radius=6)
        scr.blit(self.hud_font.render("Important places", True, HUD_FG), (box.x + 10, box.y + 6))
        y = box.y + 28
        for cat, n in rows:
            m = self._marker(cat, False)
            scr.blit(m, m.get_rect(center=(box.x + 20, y + row_h / 2)))
            scr.blit(self.font.render(f"{PLACE_STYLE[cat][2]}  ({n})", True, HUD_FG),
                     (box.x + 36, y + 4))
            y += row_h

    def draw_cars(self):
        scr = self.screen
        w, h = scr.get_size()
        tiny = self.scale * CAR_LEN_M < 8     # zoomed out: cars are only a few pixels

        # Recent crash sites: small red crosses
        if self.world:
            for c in self.world.collisions:
                if self.world.time - c.time > CRASH_MARK_SECONDS:
                    continue
                sx, sy = self.to_screen(c.x, c.y)
                if -10 < sx < w + 10 and -10 < sy < h + 10:
                    r = 5
                    pygame.draw.line(scr, CRASH, (sx - r, sy - r), (sx + r, sy + r), 2)
                    pygame.draw.line(scr, CRASH, (sx - r, sy + r), (sx + r, sy - r), 2)

        # Followed car's remaining route and destination
        if self.follow and self.cars:
            car = self.cars[self.followed]
            if car.state == "driving":
                # Light dotted line, one dot every few meters
                path, gap = car.path, max(4.0, 12 / self.scale)
                d = car.s + gap
                while d < path.length:
                    pygame.draw.circle(scr, CAR_FOLLOWED, self.to_screen(*path.point(d)), 1.5)
                    d += gap
                gx, gy = self.to_screen(car.goal.x, car.goal.y)
                pygame.draw.circle(scr, CAR_FOLLOWED, (gx, gy), 6, 2)

        blink = int(pygame.time.get_ticks() / 400) % 2
        for idx, car in enumerate(self.cars):
            (x, y), _ = car.pose()
            sx, sy = self.to_screen(x, y)
            if not (-30 < sx < w + 30 and -30 < sy < h + 30):
                continue
            crashed = car.state == "crashed"
            followed = self.follow and idx == self.followed
            color = CRASH if crashed else CAR_FOLLOWED if followed else CAR_BODY
            if tiny:
                # Not to scale (would be ~2 px): draw a dot so cars stay visible
                pygame.draw.circle(scr, color, (sx, sy), 3)
                pygame.draw.circle(scr, (60, 60, 70), (sx, sy), 3, 1)
            else:
                body = [self.to_screen(*c) for c in car.corners()]
                pygame.draw.polygon(scr, color, body)
                pygame.draw.polygon(scr, CAR_FOLLOWED if followed else (60, 60, 70), body,
                                    3 if followed else 1)
                f1, f2, r2, r1 = car.corners()
                lerp = lambda a, b, t: (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
                if self.scale * car.length > 12:
                    ws = [lerp(f1, r1, 0.22), lerp(f2, r2, 0.22), lerp(f2, r2, 0.42), lerp(f1, r1, 0.42)]
                    pygame.draw.polygon(scr, (175, 190, 210), [self.to_screen(*q) for q in ws])
                if crashed and blink:   # hazard lights
                    for q in (f1, f2, r1, r2):
                        pygame.draw.circle(scr, (255, 170, 0), self.to_screen(*q), max(2, self.scale * 0.3))
            if crashed and tiny:
                pygame.draw.circle(scr, CRASH, (sx, sy), 9, 1)

    def draw_route(self):
        scr = self.screen
        if self.route:
            for e in self.route:
                pts = [self.to_screen(*p) for p in e.pts]
                _thick_polyline(scr, ROUTE, pts, 5)
        for node, color in zip(self.route_ends, (START, GOAL)):
            p = self.to_screen(node.x, node.y)
            pygame.draw.circle(scr, (255, 255, 255), p, 9)
            pygame.draw.circle(scr, color, p, 7)

    def _font_for(self, ch):
        if not ch.isspace():
            for (lo, hi), font in self.script_fonts:
                if lo <= ord(ch) <= hi:
                    return font
        return None

    def _render_mixed(self, text, color):
        """Render text whose parts may need different fonts (e.g. Gujarati + Latin commas)."""
        runs = []   # [(font, text)]
        for ch in text:
            font = self._font_for(ch)
            if font is None and runs and ch.isspace():
                font = runs[-1][0]          # spaces join the current run
            font = font or self.font
            if runs and runs[-1][0] is font:
                runs[-1] = (font, runs[-1][1] + ch)
            else:
                runs.append((font, ch))
        if len(runs) == 1:
            return runs[0][0].render(text, True, color)
        parts = [f.render(t, True, color) for f, t in runs]
        h = max(pt.get_height() for pt in parts)
        out = pygame.Surface((sum(pt.get_width() for pt in parts), h), pygame.SRCALPHA)
        x = 0
        for pt in parts:
            out.blit(pt, (x, (h - pt.get_height()) // 2))
            x += pt.get_width()
        return out

    def _label(self, text, color=LABEL):
        surf = self._label_cache.get((text, color))
        if surf is None:
            fg = self._render_mixed(text, color)
            halo = self._render_mixed(text, (255, 255, 255))
            surf = pygame.Surface((fg.get_width() + 2, fg.get_height() + 2), pygame.SRCALPHA)
            for ox, oy in ((0, 1), (2, 1), (1, 0), (1, 2)):
                surf.blit(halo, (ox, oy))
            surf.blit(fg, (1, 1))
            self._label_cache[(text, color)] = surf
        return surf

    def draw_labels(self):
        scr = self.screen
        w, h = scr.get_size()
        taken = [pygame.Rect(0, 0, 700, 60)]  # avoid overlapping labels (and the HUD)

        def place(text, pos, color=LABEL):
            surf = self._label(text, color)
            rect = surf.get_rect(center=pos)
            if rect.right < 0 or rect.left > w or rect.bottom < 0 or rect.top > h:
                return
            if rect.collidelist(taken) != -1:
                return
            taken.append(rect.inflate(8, 4))
            scr.blit(surf, rect)

        # Important places: major ones always, the rest once zoomed in a little
        if self.show_places:
            for p in reversed(self.places):   # major first
                if p["name"] and (p["major"] or self.scale > 1.0):
                    sx, sy = self.to_screen(p["x"], p["y"])
                    place(p["name"], (sx, sy + 17), PLACE_STYLE[p["cat"]][1])

        # Street names: major roads at every zoom, small streets once zoomed in
        for rank, name, pos in self.road_labels:
            if rank >= MAJOR_RANK or self.scale > 1.2:
                place(name, self.to_screen(*pos))
        if self.scale > 1.5:
            for b in self.buildings:
                if b["name"]:
                    place(b["name"], self.to_screen(*b["c"]))

    def draw_hud(self):
        scr = self.screen
        line = "Surat - Katargam"
        if self.follow and self.cars:
            car = self.cars[self.followed]
            state = {"crashed": f"CRASHED, stopped for {car.crash_timer:.0f} more s",
                     "parked": "parked, choosing next trip"}.get(car.state) or (
                f"{car.v * 3.6:.0f} km/h (limit {car.edge.speed * 3.6:.0f}) to "
                f"{car.dest_name}, {car.remaining:.0f} m left")
            line += f"   |   Blue car: {state}"
        if len(self.route_ends) == 2:
            line += ("   |   Route: no path" if self.route is None else
                     f"   |   Route: {sum(e.length for e in self.route) / 1000:.2f} km")
        lines = [line, "H: help & keys"]

        y = 6
        for i, text in enumerate(lines):
            font = self.hud_font if i == 0 else self.font
            surf = font.render(text, True, HUD_FG)
            bg = surf.get_rect(topleft=(8, y)).inflate(10, 4)
            pygame.draw.rect(scr, HUD_BG, bg, border_radius=4)
            scr.blit(surf, (8, y))
            y += surf.get_height() + 8

        if self.world:
            self.draw_stats()

        # Scale bar
        w, h = scr.get_size()
        for meters in (10, 20, 50, 100, 200, 500, 1000):
            if meters * self.scale >= 80:
                break
        px = meters * self.scale
        x0, y0 = 16, h - 20
        pygame.draw.line(scr, LABEL, (x0, y0), (x0 + px, y0), 3)
        label = f"{meters} m" if meters < 1000 else "1 km"
        scr.blit(self.font.render(label, True, LABEL), (x0, y0 - 16))

    def draw_stats(self):
        st = self.world.stats()
        t = int(st["time"])
        rows = [
            ("Simulation", f"{t // 3600}:{t // 60 % 60:02d}:{t % 60:02d}  (x{self.sim_speed})"
                           + ("  PAUSED" if self.paused else "")),
            ("Cars", f"{st['cars']}:  {st['driving']} driving, {st['crashed']} crashed, "
                     f"{st['parked']} parked"),
            ("TOTAL COLLISIONS", f"{st['collisions']}"),
            ("  by type", f"rear-end {st['rear-end']}, side {st['side']}, head-on {st['head-on']}"),
            ("  rate", f"{st['per_min']:.1f} per min, {st['per_100km']:.0f} per 100 km"),
            ("Trips done", f"{st['trips']}"),
            ("Distance", f"{st['km']:.1f} km driven"),
            ("Avg speed", f"{st['avg_kmh']:.0f} km/h while moving"),
        ]
        recent = self.world.collisions[-3:][::-1]
        scr = self.screen
        w, _ = scr.get_size()
        row_h = 19
        box = pygame.Rect(0, 0, 420, row_h * (len(rows) + len(recent) + (1 if recent else 0)) + 14)
        box.topright = (w - 10, 10)
        pygame.draw.rect(scr, HUD_BG, box, border_radius=6)
        y = box.y + 7
        for label, value in rows:
            color = (255, 110, 110) if label == "TOTAL COLLISIONS" else HUD_FG
            scr.blit(self.hud_font.render(label, True, color), (box.x + 10, y))
            scr.blit(self.hud_font.render(value, True, color), (box.x + 165, y))
            y += row_h
        if recent:
            scr.blit(self.font.render("Latest collisions:", True, (180, 180, 180)), (box.x + 10, y + 2))
            y += row_h
            for c in recent:
                ago = int(st["time"] - c.time)
                text = f"  {c.kind} on {c.road}, cars {c.cars[0] + 1} & {c.cars[1] + 1}, {ago}s ago"
                scr.blit(self.font.render(text, True, (255, 150, 150)), (box.x + 10, y + 2))
                y += row_h

    # ---- input ----------------------------------------------------------
    def zoom(self, factor, anchor):
        wx, wy = self.to_world(*anchor)
        self.scale = max(0.05, min(40, self.scale * factor))
        nx, ny = self.to_world(*anchor)
        self.cx += wx - nx
        self.cy += wy - ny
        self.dirty = True

    def click(self, pos):
        node = self.net.nearest_node(*self.to_world(*pos))
        if node is None:
            return
        if len(self.route_ends) != 1:
            self.route_ends, self.route = [node], None
        else:
            self.route_ends.append(node)
            self.route = self.net.route(*self.route_ends)
        self.dirty = True

    def run(self):
        clock = pygame.time.Clock()
        press_pos, moved = None, 0
        dt = 0.0
        while True:
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT or (ev.type == pygame.KEYDOWN and ev.key == pygame.K_ESCAPE):
                    pygame.quit()
                    return
                if ev.type == pygame.VIDEORESIZE:
                    self.dirty = True
                elif ev.type == pygame.MOUSEWHEEL:
                    self.zoom(1.15 ** ev.y, pygame.mouse.get_pos())
                elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    press_pos, moved = ev.pos, 0
                elif ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
                    if press_pos is not None and moved < 5:
                        self.click(ev.pos)
                    press_pos = None
                elif ev.type == pygame.MOUSEMOTION and press_pos is not None:
                    dx, dy = ev.rel
                    moved += abs(dx) + abs(dy)
                    if moved >= 5:
                        self.follow = False
                    self.cx -= dx / self.scale
                    self.cy += dy / self.scale
                    self.dirty = True
                elif ev.type == pygame.KEYDOWN:
                    center = (self.screen.get_width() / 2, self.screen.get_height() / 2)
                    if ev.key == pygame.K_r:
                        self.reset_view()
                        self.follow = False
                    elif ev.key == pygame.K_h:
                        self.show_help = not self.show_help
                    elif ev.key == pygame.K_f and self.cars:
                        self.follow = not self.follow
                    elif ev.key == pygame.K_TAB and self.cars:
                        self.followed = (self.followed + 1) % len(self.cars)
                        self.follow = True
                    elif ev.key == pygame.K_k and self.world and self.world.collisions:
                        c = self.world.collisions[-1]
                        self.follow = False
                        self.cx, self.cy = c.x, c.y
                        self.scale = max(self.scale, 6.0)
                    elif ev.key == pygame.K_SPACE:
                        self.paused = not self.paused
                    elif ev.key == pygame.K_RIGHTBRACKET:
                        self.sim_speed = min(16, self.sim_speed * 2)
                    elif ev.key == pygame.K_LEFTBRACKET:
                        self.sim_speed = max(1, self.sim_speed // 2)
                    elif ev.key == pygame.K_l:
                        self.show_labels = not self.show_labels
                    elif ev.key == pygame.K_p:
                        self.show_paths = not self.show_paths
                    elif ev.key == pygame.K_i:
                        self.show_places = not self.show_places
                    elif ev.key == pygame.K_n:
                        self.show_network = not self.show_network
                    elif ev.key == pygame.K_c:
                        self.route_ends, self.route = [], None
                    elif ev.key in (pygame.K_PLUS, pygame.K_EQUALS, pygame.K_KP_PLUS):
                        self.zoom(1.25, center)
                    elif ev.key in (pygame.K_MINUS, pygame.K_KP_MINUS):
                        self.zoom(0.8, center)
                    self.dirty = True

            keys = pygame.key.get_pressed()
            step = 10 / self.scale
            dx = (keys[pygame.K_d] or keys[pygame.K_RIGHT]) - (keys[pygame.K_a] or keys[pygame.K_LEFT])
            dy = (keys[pygame.K_w] or keys[pygame.K_UP]) - (keys[pygame.K_s] or keys[pygame.K_DOWN])
            if dx or dy:
                self.follow = False
                self.cx += dx * step
                self.cy += dy * step
                self.dirty = True

            self.step_cars(dt)
            if self.dirty:
                self.draw()
            dt = min(clock.tick(60) / 1000, 0.1)

    def step_cars(self, dt):
        if not self.world:
            return
        if not self.paused:
            sim_dt = dt * self.sim_speed
            n = max(1, math.ceil(sim_dt / (1 / 30)))   # small steps keep physics stable
            for _ in range(n):
                self.world.step(sim_dt / n)
        if self.follow:
            (self.cx, self.cy), _ = self.cars[self.followed].pose()
        self.dirty = True
