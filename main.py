"""Traffic simulation on a top-down 2D map of Katargam, Surat.

Usage:
    uv run main.py               # 40 cars
    uv run main.py --cars 80     # choose the number of cars
    uv run main.py --refresh     # re-download the map data
    uv run main.py --3d          # 3D view in the browser (http://localhost:8765)
"""

import sys

from buildings3d import load_buildings
from city_data import DRIVE_LEFT, load_city
from network import RoadNetwork
from traffic import TrafficWorld
from viewer import Viewer


def main():
    argv = sys.argv[1:]
    n_cars = 40
    if "--cars" in argv:
        n_cars = int(argv[argv.index("--cars") + 1])
    city = load_city(refresh="--refresh" in argv)
    # Overture's ~2,100 building outlines instead of OSM's ~54
    city["buildings"] = load_buildings(refresh="--refresh" in argv)
    net = RoadNetwork(city)
    world = TrafficWorld(net, city.get("places", []), n_cars=n_cars, drive_left=DRIVE_LEFT)
    print(f"{len(world.cars)} cars in Katargam", flush=True)
    if "--3d" in argv:
        from server import SimServer
        SimServer(city, net, world).run(open_browser="--no-browser" not in argv)
    else:
        Viewer(city, net, world=world).run()


if __name__ == "__main__":
    main()
