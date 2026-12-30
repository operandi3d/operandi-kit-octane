#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Local test without Operandi: sends a small scene (floor, two cubes sharing
one mesh, camera) to a running Octane service and waits for the picture.

  1. In Octane: Script > OperandiLiveBridge_start
  2. python3 tools/push_test_scene.py      (from the kit's python/ folder)
  3. Optional: --move moves the second cube every second (xform ops only).
"""
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from octane_bridge import Exchange, Sync  # noqa: E402

CUBE_P = [(-.5, 0, -.5), (.5, 0, -.5), (.5, 1, -.5), (-.5, 1, -.5),
          (-.5, 0, .5), (.5, 0, .5), (.5, 1, .5), (-.5, 1, .5)]
CUBE_F = [[0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4], [2, 3, 7, 6], [1, 2, 6, 5], [0, 4, 7, 3]]
FLOOR_P = [(-5, 0, -5), (5, 0, -5), (5, 0, 5), (-5, 0, 5)]


def at(x, z=0.0):
    return [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [x, 0, z, 1]]


def scene(x2):
    s = 0.7071
    return {
        "render": {"width": 1280, "height": 720},
        # looking down at 45 degrees from +Z
        "camera": {"world": [[1, 0, 0, 0], [0, s, -s, 0], [0, s, s, 0], [0, 4, 4, 1]],
                   "focal_length": 0.035, "aperture": [0.036, 0.024], "focus_distance": 5.66},
        "materials": {"Red": {"albedo": [0.8, 0.1, 0.1], "roughness": 0.3},
                      "Floor": {"albedo": [0.7, 0.7, 0.7], "roughness": 0.8}},
        "environment": None,
        "meshes": [
            {"id": "floor", "world": at(0), "revision": 1, "points": FLOOR_P,
             "polygons": [[0, 3, 2, 1]], "tags": ["Floor"]},
            {"id": "cube1", "world": at(-1), "revision": 1, "points": CUBE_P,
             "polygons": CUBE_F, "tags": ["Red"] * 6},
            {"id": "cube2", "world": at(x2), "revision": 1, "points": CUBE_P,
             "polygons": CUBE_F, "tags": ["Red"] * 6},
        ],
    }


def wait_ack(ex, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        if ex.acknowledged():
            return True
        time.sleep(0.1)
    return False


def main():
    ex = Exchange()
    print("bridge folder:", ex.root)
    if not ex.service_alive():
        sys.exit("The Octane service isn't running: in Octane, Script > OperandiLiveBridge_start.")
    sync = Sync(ex, scale=0.5)
    gen = sync.push(scene(1.0))
    print("sent batch", gen)
    print("acknowledged" if wait_ack(ex) else "no answer within 30 s (see out/journal.txt)")
    print("picture:", ex.frame_path)
    if "--move" in sys.argv:
        x = 1.0
        while True:
            time.sleep(1.0)
            x = 2.0 if x < 1.5 else 1.0
            if sync.push(scene(x)):
                wait_ack(ex, 5)
                print("moved to", x)


if __name__ == "__main__":
    main()
