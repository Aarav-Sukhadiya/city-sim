"""Turn OSM road ways into a directed road network that cars can drive on.

- Node: an intersection or road end (a point where cars can choose where to go)
- Edge: one driving direction of the road between two nodes, with its shape,
  length, speed limit and lane count. A two-way road gives two edges ("twins").

Only the largest strongly connected part of the network is marked as `main`:
from any node in it you can reach any other node, so cars never get trapped.
"""

import heapq
import math
from collections import Counter
from dataclasses import dataclass, field

# Drivable road types and their default speed limit (km/h) when the map has none.
DEFAULT_SPEED_KMH = {
    "motorway": 100, "trunk": 80, "primary": 60, "secondary": 50, "tertiary": 50,
    "unclassified": 40, "residential": 30, "living_street": 10, "service": 20,
    "motorway_link": 60, "trunk_link": 50, "primary_link": 40,
    "secondary_link": 40, "tertiary_link": 30,
}
DRIVABLE = set(DEFAULT_SPEED_KMH)

# Paved width in meters by road type (used for drawing and for lane positions).
ROAD_WIDTH_M = {
    "motorway": 14, "trunk": 12, "primary": 11, "secondary": 9, "tertiary": 8,
    "residential": 6, "unclassified": 6, "living_street": 5, "service": 4,
}
for _t in ("motorway", "trunk", "primary", "secondary", "tertiary"):
    ROAD_WIDTH_M[_t + "_link"] = ROAD_WIDTH_M[_t] * 0.7
NO_ACCESS = {"no", "private"}


@dataclass(eq=False)
class Node:
    id: int
    x: float
    y: float
    out: list = field(default_factory=list)   # edges leaving this node
    inc: list = field(default_factory=list)   # edges arriving at this node
    main: bool = False

    @property
    def degree(self):
        """Number of distinct neighbouring nodes (3+ means an intersection)."""
        return len({e.v for e in self.out} | {e.u for e in self.inc})


@dataclass(eq=False)
class Edge:
    id: int
    u: Node                 # from
    v: Node                 # to
    pts: list               # polyline [(x, y), ...] from u to v, in meters
    length: float           # meters
    road_type: str
    name: str
    speed: float            # speed limit, m/s
    lanes: int              # lanes in this direction
    way_id: int
    twin: "Edge | None" = None   # opposite direction of a two-way road

    @property
    def width(self):
        return ROAD_WIDTH_M.get(self.road_type, 6)

    @property
    def travel_time(self):
        return self.length / self.speed

    @property
    def main(self):
        return self.u.main and self.v.main


def parse_speed(value, road_type):
    """'50' / '30 mph' / None -> m/s."""
    if value:
        try:
            kmh = float(value.split()[0])
            if "mph" in value:
                kmh *= 1.609
            return kmh / 3.6
        except ValueError:
            pass  # e.g. 'walk', 'signals'
    return DEFAULT_SPEED_KMH.get(road_type, 30) / 3.6


def _int(value):
    try:
        return max(1, int(value))
    except (TypeError, ValueError):
        return None


def _direction(road):
    """1 = one-way forward, -1 = one-way backward, 0 = two-way."""
    tags = road["tags"]
    oneway = tags.get("oneway")
    if oneway in ("yes", "1", "true"):
        return 1
    if oneway in ("-1", "reverse"):
        return -1
    if oneway == "no":
        return 0
    if tags.get("junction") in ("roundabout", "circular") or road["type"] == "motorway":
        return 1
    return 0


def _lanes(tags, direction, forward):
    total = _int(tags.get("lanes"))
    if direction != 0:
        return total or 1
    key = "lanes:forward" if forward else "lanes:backward"
    return _int(tags.get(key)) or (max(1, total // 2) if total else 1)


def _length(pts):
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def is_drivable(road):
    tags = road["tags"]
    return (road["type"] in DRIVABLE
            and len(road.get("nodes", [])) == len(road["pts"])
            and tags.get("area") != "yes"
            and tags.get("access") not in NO_ACCESS
            and tags.get("motor_vehicle") not in NO_ACCESS
            and tags.get("motorcar") not in NO_ACCESS)


class RoadNetwork:
    def __init__(self, city):
        self.nodes: dict[int, Node] = {}
        self.edges: list[Edge] = []
        self._build([r for r in city["roads"] if is_drivable(r)])
        self._mark_main_component()
        self.max_speed = max((e.speed for e in self.edges), default=1)

    # ---- building -------------------------------------------------------
    def _node(self, osm_id, pt):
        node = self.nodes.get(osm_id)
        if node is None:
            node = self.nodes[osm_id] = Node(osm_id, *pt)
        return node

    def _add_edge(self, u, v, pts, road, forward, direction):
        e = Edge(len(self.edges), u, v, pts, _length(pts), road["type"], road["name"],
                 parse_speed(road["tags"].get("maxspeed"), road["type"]),
                 _lanes(road["tags"], direction, forward), road["id"])
        self.edges.append(e)
        u.out.append(e)
        v.inc.append(e)
        return e

    def _build(self, ways):
        # A point used more than once (by several roads, or twice by a loop) is a junction.
        uses = Counter(n for w in ways for n in w["nodes"])
        for w in ways:
            ids, pts = w["nodes"], [tuple(p) for p in w["pts"]]
            cuts = [i for i, n in enumerate(ids)
                    if i == 0 or i == len(ids) - 1 or uses[n] > 1]
            direction = _direction(w)
            for a, b in zip(cuts, cuts[1:]):
                seg = pts[a:b + 1]
                if _length(seg) < 0.5:
                    continue
                u, v = self._node(ids[a], seg[0]), self._node(ids[b], seg[-1])
                fwd = back = None
                if direction >= 0:
                    fwd = self._add_edge(u, v, seg, w, True, direction)
                if direction <= 0:
                    back = self._add_edge(v, u, seg[::-1], w, False, direction)
                if fwd and back:
                    fwd.twin, back.twin = back, fwd

    def _mark_main_component(self):
        """Kosaraju's algorithm: find the largest strongly connected component."""
        order, seen = [], set()
        for start in self.nodes.values():
            if start.id in seen:
                continue
            seen.add(start.id)
            stack = [(start, iter(start.out))]
            while stack:
                node, it = stack[-1]
                nxt = next((e.v for e in it if e.v.id not in seen), None)
                if nxt is None:
                    order.append(node)
                    stack.pop()
                else:
                    seen.add(nxt.id)
                    stack.append((nxt, iter(nxt.out)))

        assigned, best = set(), []
        for start in reversed(order):
            if start.id in assigned:
                continue
            comp, stack = [], [start]
            assigned.add(start.id)
            while stack:
                node = stack.pop()
                comp.append(node)
                for e in node.inc:
                    if e.u.id not in assigned:
                        assigned.add(e.u.id)
                        stack.append(e.u)
            if len(comp) > len(best):
                best = comp
        for node in best:
            node.main = True

    # ---- queries --------------------------------------------------------
    def nearest_node(self, x, y, main_only=True):
        candidates = (n for n in self.nodes.values() if n.main or not main_only)
        return min(candidates, key=lambda n: (n.x - x) ** 2 + (n.y - y) ** 2, default=None)

    def route(self, start, goal):
        """Fastest path (A* on travel time). Returns a list of edges, or None."""
        if start is goal:
            return []
        best = {start.id: 0.0}
        came = {}
        heap = [(0.0, 0, start)]
        counter = 1
        while heap:
            _, _, node = heapq.heappop(heap)
            if node is goal:
                path = []
                while node is not start:
                    e = came[node.id]
                    path.append(e)
                    node = e.u
                return path[::-1]
            g = best[node.id]
            for e in node.out:
                ng = g + e.travel_time
                if ng < best.get(e.v.id, math.inf):
                    best[e.v.id] = ng
                    came[e.v.id] = e
                    h = math.dist((e.v.x, e.v.y), (goal.x, goal.y)) / self.max_speed
                    heapq.heappush(heap, (ng + h, counter, e.v))
                    counter += 1
        return None

    def stats(self):
        main_nodes = sum(n.main for n in self.nodes.values())
        return {
            "nodes": len(self.nodes),
            "edges": len(self.edges),
            "intersections": sum(n.degree >= 3 for n in self.nodes.values()),
            "main_nodes": main_nodes,
            "km": sum(e.length for e in self.edges if e.twin is None or e.id < e.twin.id) / 1000,
        }
