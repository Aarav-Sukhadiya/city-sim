"""A single car that drives routes on the road network, in real-world units.

Units: meters, seconds, m/s. The car keeps to its side of the road, follows the
speed limit, slows down before turns and the destination, and accelerates and
brakes at realistic rates.
"""

import bisect
import math
import random

# Typical Indian hatchback (Maruti Swift: 3.85 m x 1.73 m)
CAR_LENGTH = 3.9
CAR_WIDTH = 1.75

ACCEL = 2.0          # m/s^2, normal acceleration (0-50 km/h in ~7 s)
BRAKE = 2.5          # m/s^2, comfortable braking used for planning
MAX_BRAKE = 6.0      # m/s^2, hard braking limit
LATERAL_ACCEL = 2.5  # m/s^2, comfortable sideways acceleration in turns
MIN_TURN_SPEED = 2.0 # m/s, even very sharp turns are taken at walking pace or more
LOOKAHEAD = 150      # m, how far ahead the car plans its speed
CRASH_WAIT = 60.0    # s, how long crashed cars stay stopped at the scene
CLEAR_AFTER = 30.0   # s, a car still boxed in by wrecks this long after its own wait is
                     # cleared (police / tow truck) and may drive off through the pile-up
PARK_WAIT = 3.0      # s, stop at a destination before the next trip
LANE_SHIFT_RATE = 1.5  # m/s, how fast the car moves sideways when its lane position changes
TURN_SPREAD = 4.5    # m, the car starts turning this far before a corner and finishes after


def _circumradius(a, b, c):
    ab, bc, ca = math.dist(a, b), math.dist(b, c), math.dist(c, a)
    area2 = abs((b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]))
    return math.inf if area2 == 0 else ab * bc * ca / (2 * area2)


class Path:
    """A route (list of edges) flattened into one polyline with distance lookup."""

    def __init__(self, edges):
        self.pts, self.seg_edge = [], []
        for e in edges:
            pts = e.pts if not self.pts else e.pts[1:]
            for p in pts:
                if self.pts:
                    self.seg_edge.append(e)
                self.pts.append(p)
        self.s = [0.0]
        for a, b in zip(self.pts, self.pts[1:]):
            self.s.append(self.s[-1] + math.dist(a, b))
        self.length = self.s[-1]
        self.edges = edges
        self.slow_points = self._slow_points()
        self.slow_s = [sp for sp, _ in self.slow_points]

    def seg(self, s):
        return min(max(bisect.bisect_right(self.s, s) - 1, 0), len(self.pts) - 2)

    def edge_at(self, s):
        return self.seg_edge[self.seg(s)]

    def point(self, s):
        i = self.seg(s)
        (x0, y0), (x1, y1) = self.pts[i], self.pts[i + 1]
        L = self.s[i + 1] - self.s[i]
        t = 0 if L == 0 else min(max((s - self.s[i]) / L, 0), 1)
        return x0 + (x1 - x0) * t, y0 + (y1 - y0) * t

    def direction(self, s, spread=TURN_SPREAD):
        """Unit heading at s, smoothed over a few meters so corners turn gradually."""
        (x0, y0), (x1, y1) = self.point(s - spread), self.point(s + spread)
        L = math.hypot(x1 - x0, y1 - y0) or 1
        return (x1 - x0) / L, (y1 - y0) / L

    def _slow_points(self):
        """(distance along path, max speed there) for corners and speed-limit drops."""
        out = []
        for i in range(1, len(self.pts) - 1):
            a, b, c = self.pts[i - 1], self.pts[i], self.pts[i + 1]
            h1 = math.atan2(b[1] - a[1], b[0] - a[0])
            h2 = math.atan2(c[1] - b[1], c[0] - b[0])
            angle = abs((h2 - h1 + math.pi) % (2 * math.pi) - math.pi)
            if angle > math.radians(5):
                # Turn radius: the tighter of (a) a junction-style corner, where a 90 degree
                # turn is about a 6 m radius, and (b) the circle through the 3 points, which
                # matters on curvy roads drawn with closely spaced points.
                radius = min(6 / math.tan(min(angle, math.radians(170)) / 2),
                             _circumradius(a, b, c))
                out.append((self.s[i], max(MIN_TURN_SPEED, math.sqrt(LATERAL_ACCEL * radius))))
            if self.seg_edge[i].speed < self.seg_edge[i - 1].speed:
                out.append((self.s[i], self.seg_edge[i].speed))
        out.append((self.length, 0.0))  # stop at the destination
        out.sort()
        return out


def clean_name(name, limit=40):
    """Business listings often carry SEO junk: 'X | Best X in Surat | X Near Me'."""
    name = (name or "").split("|")[0].split(" - ")[0].strip()
    return name if len(name) <= limit else name[:limit - 1].rstrip() + "…"


def snap_places(network, places):
    """Important places -> (road node, name) destinations. Done once for all cars."""
    targets = []
    for p in places:
        node = network.nearest_node(p["x"], p["y"])
        if node and math.dist((node.x, node.y), (p["x"], p["y"])) < 150:
            targets.append((node, clean_name(p["name"]) or p["kind"].replace("_", " ").title()))
    return targets


class Car:
    def __init__(self, network, targets=(), drive_left=False, color=(30, 110, 230),
                 seed=None, start_node=None, car_id=0):
        self.id = car_id
        self.net = network
        self.rng = random.Random(seed)
        self.side = -1 if drive_left else 1     # +1: keep right, -1: keep left
        self.color = color
        self.length, self.width = CAR_LENGTH, CAR_WIDTH
        self.targets = list(targets)
        self.main_nodes = [n for n in network.nodes.values() if n.main]

        self.node = start_node or self.rng.choice(self.main_nodes)
        self.path = None
        self.s = 0.0            # distance travelled along the path
        self.v = 0.0            # speed, m/s
        self.offset = None      # current sideways offset from the road center line
        self.wait = 0.0         # seconds left parked at a destination
        self.crash_timer = 0.0  # seconds left stopped after a collision
        self.touching = []      # cars whose outline overlaps this one right now
        self.hold = 0.0         # seconds spent boxed in after the crash wait ended
        self.dest_name = ""
        self.trips = 0
        self.crashes = 0
        self.odometer = 0.0
        self.drive_time = 0.0
        self.new_trip()

    @property
    def state(self):
        if self.crash_timer > 0:
            return "crashed"
        if self.wait > 0:
            return "parked"
        return "driving"

    def _ahead(self, other):
        (x, y), (dx, dy) = self.pose()
        (ox, oy), _ = other.pose()
        return (ox - x) * dx + (oy - y) * dy > 0.3

    def blocked_by(self, crashed_only=False):
        """Touching cars in front of this one, which it can't drive through.

        `touching` is filled in by the traffic world each step. When two cars are
        each in front of the other (head-on), the lower id may go first.
        """
        out = []
        for o in self.touching:
            if crashed_only and o.crash_timer <= 1e-9:
                continue
            if self._ahead(o) and not (o._ahead(self) and self.id < o.id):
                out.append(o)
        return out

    def crash(self):
        self.hold = 0.0
        self.v = 0.0
        self.crash_timer = CRASH_WAIT
        self.crashes += 1

    # ---- planning -------------------------------------------------------
    def new_trip(self):
        for _ in range(50):
            if self.targets and self.rng.random() < 0.8:
                goal, name = self.rng.choice(self.targets)
            else:
                goal, name = self.rng.choice(self.main_nodes), "random street"
            if math.dist((goal.x, goal.y), (self.node.x, self.node.y)) < 300:
                continue
            route = self.net.route(self.node, goal)
            if route:
                self.path = Path(route)
                self.goal, self.dest_name = goal, name
                self.s = 0.0
                return
        raise RuntimeError("Could not find a route for the car")

    def lane_offset(self, edge):
        """Sideways distance from the road's center line to this car's lane center."""
        if edge.twin is None:                      # one-way: use the whole road
            return 0.0 if edge.lanes == 1 else self.side * edge.width / 4
        return self.side * edge.width / 4          # two-way: middle of our half

    def target_speed(self):
        """Fastest speed from which the car can still slow down for everything ahead."""
        edge = self.path.edge_at(self.s)
        v = edge.speed
        pts = self.path.slow_points
        for k in range(bisect.bisect_left(self.path.slow_s, self.s - 1), len(pts)):
            s_pt, v_pt = pts[k]
            d = s_pt - self.s
            if d > LOOKAHEAD:
                break
            v = min(v, math.sqrt(v_pt ** 2 + 2 * BRAKE * max(d - 0.3, 0)))
        return v

    # ---- simulation step ------------------------------------------------
    def update(self, dt):
        if self.crash_timer > 0:
            self.crash_timer = max(0.0, self.crash_timer - dt)
            if self.crash_timer == 0 and self.hold < CLEAR_AFTER and self.blocked_by(crashed_only=True):
                self.crash_timer = 1e-9   # wreck in front still there: keep waiting
                self.hold += dt
            return
        if self.wait > 0:
            self.wait -= dt
            if self.wait <= 0:
                self.new_trip()
            return

        if not self.touching:
            self.hold = 0.0
        elif self.hold < CLEAR_AFTER and self.blocked_by():
            self.v = 0.0               # a car we touch is in front: wait for it to clear
            self.hold += dt
            return

        target = self.target_speed()
        if self.v < target:
            self.v = min(target, self.v + ACCEL * dt)
        else:
            self.v = max(target, self.v - MAX_BRAKE * dt)
        step = self.v * dt
        self.drive_time += dt
        self.s += step
        self.odometer += step

        want = self.lane_offset(self.path.edge_at(self.s))
        if self.offset is None:
            self.offset = want
        else:
            shift = LANE_SHIFT_RATE * dt
            self.offset += max(-shift, min(shift, want - self.offset))

        if self.remaining < 1.0 and self.v < 0.5:
            self.s, self.v = self.path.length, 0.0
            self.node = self.goal
            self.trips += 1
            self.wait = PARK_WAIT  # park briefly, then head somewhere new

    # ---- geometry for drawing ---------------------------------------------
    def pose(self):
        """Center position (x, y) in meters and heading unit vector (dx, dy)."""
        cx, cy = self.path.point(self.s)
        dx, dy = self.path.direction(self.s)
        # right-hand normal of the heading is (dy, -dx)
        off = self.offset or 0.0
        return (cx + dy * off, cy - dx * off), (dx, dy)

    def corners(self):
        """The car's outline (4 corners) in world meters, front corners first."""
        (x, y), (dx, dy) = self.pose()
        hl, hw = self.length / 2, self.width / 2
        nx, ny = dy, -dx
        return [(x + dx * hl + nx * hw, y + dy * hl + ny * hw),
                (x + dx * hl - nx * hw, y + dy * hl - ny * hw),
                (x - dx * hl - nx * hw, y - dy * hl - ny * hw),
                (x - dx * hl + nx * hw, y - dy * hl + ny * hw)]

    @property
    def edge(self):
        return self.path.edge_at(self.s)

    @property
    def remaining(self):
        return max(0.0, self.path.length - self.s)
