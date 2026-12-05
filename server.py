"""Runs the traffic simulation and streams it to the 3D browser view.

The Python simulation stays the source of truth; the browser only draws.
  GET  /            the 3D page (web/index.html)
  GET  /scene.json  static scene: buildings, roads, places, map center
  WS   /ws          live frames ~20 per second; accepts commands (pause, speed, follow)
"""

import asyncio
import json
import math
import time
import webbrowser
from pathlib import Path

from aiohttp import WSMsgType, web

from car import CAR_LENGTH, CAR_WIDTH, clean_name
from network import ROAD_WIDTH_M

WEB_DIR = Path(__file__).parent / "web"
PHYSICS_DT = 1 / 30
FRAME_INTERVAL = 0.05     # s between frames sent to the browser (20 Hz)
STATE_CODE = {"driving": 0, "parked": 1, "crashed": 2}


class SimServer:
    def __init__(self, city, network, world, port=8765):
        self.city, self.net, self.world, self.port = city, network, world, port
        self.paused = False
        self.speed = 1
        self.clients = {}     # websocket -> {"follow": car id, "sent": collisions sent}
        self.scene_json = json.dumps(self._scene())

    # ---- static scene -----------------------------------------------------
    def _scene(self):
        lat, lon = self.city["center"]
        return {
            "center": [lon, lat],
            "half_size": self.city["half_size"],
            "car": {"length": CAR_LENGTH, "width": CAR_WIDTH, "height": 1.5},
            "buildings": [{"h": b["h"], "name": b.get("name", ""), "pts": b["pts"]}
                          for b in self.city["buildings"]],
            "roads": [{"w": ROAD_WIDTH_M[r["type"]], "type": r["type"], "name": r["name"],
                       "private": r["tags"].get("access") in ("private", "no"), "pts": r["pts"]}
                      for r in self.city["roads"] if r["type"] in ROAD_WIDTH_M],
            "places": [{"cat": p["cat"], "name": clean_name(p["name"]), "x": p["x"], "y": p["y"],
                        "major": p["major"]} for p in self.city.get("places", [])],
        }

    # ---- live frames --------------------------------------------------------
    def _frame(self, client):
        cars = []
        for c in self.world.cars:
            (x, y), (dx, dy) = c.pose()
            cars.append([c.id, round(x, 2), round(y, 2), round(math.atan2(dy, dx), 4),
                         round(c.v, 2), STATE_CODE[c.state]])
        new = self.world.collisions[client["sent"]:]
        client["sent"] = len(self.world.collisions)
        frame = {
            "t": round(self.world.time, 2),
            "paused": self.paused,
            "speed": self.speed,
            "cars": cars,
            "stats": self.world.stats(),
            "crashes": [{"t": c.time, "x": round(c.x, 1), "y": round(c.y, 1), "kind": c.kind,
                         "cars": c.cars, "road": c.road} for c in new],
        }
        fid = client.get("follow")
        if fid is not None and 0 <= fid < len(self.world.cars):
            c = self.world.cars[fid]
            info = {"id": fid, "state": c.state, "v": c.v, "dest": c.dest_name,
                    "trips": c.trips, "crashes": c.crashes, "wait": c.crash_timer}
            if c.state == "driving":
                i = c.path.seg(c.s)
                info.update(limit=c.edge.speed, remaining=c.remaining,
                            route=[[round(p[0], 1), round(p[1], 1)]
                                   for p in [c.path.point(c.s)] + c.path.pts[i + 1:]])
            frame["focus"] = info
        return frame

    async def sim_loop(self):
        last = time.perf_counter()
        next_frame = last
        while True:
            await asyncio.sleep(1 / 120)
            now = time.perf_counter()
            dt, last = min(now - last, 0.1), now
            if not self.paused:
                sim_dt = dt * self.speed
                n = max(1, math.ceil(sim_dt / PHYSICS_DT))
                for _ in range(n):
                    self.world.step(sim_dt / n)
            if now >= next_frame:
                next_frame = now + FRAME_INTERVAL
                for ws, client in list(self.clients.items()):
                    try:
                        await ws.send_str(json.dumps(self._frame(client)))
                    except (ConnectionResetError, RuntimeError):
                        self.clients.pop(ws, None)

    # ---- http handlers ------------------------------------------------------
    async def index(self, request):
        return web.FileResponse(WEB_DIR / "index.html")

    async def scene(self, request):
        return web.Response(text=self.scene_json, content_type="application/json")

    async def ws(self, request):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        self.clients[ws] = {"follow": 0, "sent": max(0, len(self.world.collisions) - 3)}
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                cmd = json.loads(msg.data)
            except ValueError:
                continue
            match cmd.get("cmd"):
                case "pause":
                    self.paused = not self.paused
                case "speed":
                    self.speed = int(min(16, max(1, cmd.get("value", 1))))
                case "follow":
                    v = cmd.get("id")
                    self.clients[ws]["follow"] = v if isinstance(v, int) else None
        self.clients.pop(ws, None)
        return ws

    def run(self, open_browser=True):
        app = web.Application()
        app.router.add_get("/", self.index)
        app.router.add_get("/scene.json", self.scene)
        app.router.add_get("/ws", self.ws)
        app.router.add_static("/web/", WEB_DIR)

        async def start(app):
            app["sim"] = asyncio.create_task(self.sim_loop())
            if open_browser:
                webbrowser.open(f"http://localhost:{self.port}")

        async def stop(app):
            app["sim"].cancel()

        app.on_startup.append(start)
        app.on_cleanup.append(stop)
        print(f"3D view: http://localhost:{self.port}  (Ctrl+C to stop)", flush=True)
        web.run_app(app, host="127.0.0.1", port=self.port, print=None)
