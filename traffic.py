"""Many cars on one road network, with collision detection and statistics.

Collisions are exact: two cars collide when their real rectangles
(3.9 m x 1.75 m, rotated to their heading) overlap. A spatial grid keeps the
check fast: only cars in the same or neighbouring 6 m cells are compared.
"""

import colorsys
import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass

from car import CAR_LENGTH, Car, snap_places

CELL = 6.0   # m, grid cell size for the collision broad phase (> car length / 2 + margin)


@dataclass
class Collision:
    time: float          # simulation seconds
    x: float
    y: float
    kind: str            # "rear-end", "side", "head-on"
    cars: tuple          # (car id, car id)
    road: str


def _obb(car):
    """Center, heading axis, right axis and half sizes of a car's rectangle."""
    (x, y), (dx, dy) = car.pose()
    return (x, y), (dx, dy), (dy, -dx), car.length / 2, car.width / 2


def _overlap(a, b):
    """Separating-axis test for two rotated rectangles."""
    (ax, ay), au, an, ahl, ahw = a
    (bx, by), bu, bn, bhl, bhw = b
    tx, ty = bx - ax, by - ay
    for axx, axy in (au, an, bu, bn):
        dist = abs(tx * axx + ty * axy)
        ra = ahl * abs(au[0] * axx + au[1] * axy) + ahw * abs(an[0] * axx + an[1] * axy)
        rb = bhl * abs(bu[0] * axx + bu[1] * axy) + bhw * abs(bn[0] * axx + bn[1] * axy)
        if dist > ra + rb:
            return False
    return True


def _kind(a, b):
    """Collision type from the angle between the two cars' headings."""
    (_, au, *_), (_, bu, *_) = a, b
    cos = au[0] * bu[0] + au[1] * bu[1]
    if cos > math.cos(math.radians(30)):
        return "rear-end"
    if cos < -math.cos(math.radians(30)):
        return "head-on"
    return "side"


class TrafficWorld:
    def __init__(self, network, places=(), n_cars=40, drive_left=False, seed=0):
        self.net = network
        rng = random.Random(seed)
        targets = snap_places(network, places)
        main = [n for n in network.nodes.values() if n.main]
        starts = rng.sample(main, min(n_cars, len(main)))
        self.cars = []
        for i, node in enumerate(starts):
            hue = (i * 0.618034) % 1.0           # well-spread distinct colors
            r, g, b = colorsys.hsv_to_rgb(hue, 0.75, 0.85)
            self.cars.append(Car(network, targets, drive_left, (int(r * 255), int(g * 255), int(b * 255)),
                                 seed=rng.random(), start_node=node, car_id=i))

        self.time = 0.0
        self.collisions: list[Collision] = []
        # Pairs that are already touching (crashed together, or spawned overlapping):
        # not counted again until they have separated.
        self._touching = self._overlapping_pairs()

    # ---- simulation -----------------------------------------------------
    def step(self, dt):
        self.time += dt
        for car in self.cars:
            car.update(dt)
        self._detect()

    def _overlapping_pairs(self):
        active = [c for c in self.cars if c.state != "parked"]   # parked cars pull over
        boxes = {c.id: _obb(c) for c in active}
        grid = defaultdict(list)
        for c in active:
            (x, y), *_ = boxes[c.id]
            grid[(int(x // CELL), int(y // CELL))].append(c)
        pairs = {}
        reach = (CAR_LENGTH + 0.1) ** 2       # centers further apart than this can't touch
        for (gx, gy), cell_cars in grid.items():
            for ox in (-1, 0, 1):
                for oy in (-1, 0, 1):
                    for a in cell_cars:
                        for b in grid.get((gx + ox, gy + oy), ()):
                            if a.id >= b.id:
                                continue
                            (ax, ay), *_ = boxes[a.id]
                            (bx, by), *_ = boxes[b.id]
                            if (ax - bx) ** 2 + (ay - by) ** 2 > reach:
                                continue
                            if _overlap(boxes[a.id], boxes[b.id]):
                                pairs[(a.id, b.id)] = (a, b, boxes[a.id], boxes[b.id])
        return pairs

    def _detect(self):
        now = self._overlapping_pairs()
        for key, (a, b, box_a, box_b) in now.items():
            if key in self._touching:
                continue
            (ax, ay), *_ = box_a
            (bx, by), *_ = box_b
            self.collisions.append(Collision(self.time, (ax + bx) / 2, (ay + by) / 2,
                                             _kind(box_a, box_b), key,
                                             a.edge.name or a.edge.road_type))
            # A car already stopped at a crash just has its wait restarted.
            a.crash()
            b.crash()
        self._touching = set(now)
        for car in self.cars:
            car.touching = []
        for a, b, *_ in now.values():
            a.touching.append(b)
            b.touching.append(a)

    # ---- statistics -----------------------------------------------------
    def stats(self):
        km = sum(c.odometer for c in self.cars) / 1000
        drive_h = sum(c.drive_time for c in self.cars) / 3600
        states = Counter(c.state for c in self.cars)
        kinds = Counter(c.kind for c in self.collisions)
        minutes = self.time / 60
        return {
            "time": self.time,
            "cars": len(self.cars),
            "driving": states["driving"],
            "crashed": states["crashed"],
            "parked": states["parked"],
            "collisions": len(self.collisions),
            "rear-end": kinds["rear-end"],
            "side": kinds["side"],
            "head-on": kinds["head-on"],
            "per_min": len(self.collisions) / minutes if minutes > 0 else 0.0,
            "per_100km": 100 * len(self.collisions) / km if km > 0 else 0.0,
            "trips": sum(c.trips for c in self.cars),
            "km": km,
            "avg_kmh": km / drive_h if drive_h > 0 else 0.0,
        }
