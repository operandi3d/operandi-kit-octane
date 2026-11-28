# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""The live link on Operandi's turn: every tick reads the scene snapshot,
asks again for the geometry of meshes whose revision changed, and sends one
batch when the service took the last one. The flow of qkLiveBridge's
engine.py tick; `scene` is any object with snapshot(geometry=None), so the
tests run without Operandi."""
import time

from .exchange import Exchange
from .sync import Sync

# Longest wait for an acknowledgement before sending anyway (a service that
# restarted never acknowledges the old gen).
ACK_TIMEOUT = 5.0


def merge_geometry(snap, extra):
    """Puts the geometry from a second snapshot into the first one's meshes."""
    by_id = {m["id"]: m for m in (extra.get("meshes") or []) if "points" in m}
    for m in snap.get("meshes") or []:
        g = by_id.get(m["id"])
        if g is not None:
            for k in ("points", "polygons", "tags", "uvs", "normals"):
                if k in g:
                    m[k] = g[k]
    return snap


def follow_view(snap, view):
    """`snap` with the 3D view's eye as its camera (operandi.view_camera):
    Octane renders what the viewport shows, at the render's width and the
    view's aspect. A Camera view, or no view, keeps the render camera."""
    if not view or view.get("through") or not view.get("world"):
        return snap
    snap["camera"] = view
    aspect = float(view.get("aspect") or 0.0)
    if aspect > 0.0:
        render = dict(snap.get("render") or {})
        width = int(render.get("width", 1920))
        render["height"] = max(16, int(round(width / aspect / 2.0)) * 2)
        snap["render"] = render
    return snap


class Live:
    def __init__(self, scene, exchange=None, scale=0.5, max_samples=None, follow=True):
        self.scene = scene
        self.exchange = exchange or Exchange()
        self.sync = Sync(self.exchange, scale=scale, max_samples=max_samples)
        self.note = ""
        self.batches = 0
        # The camera follows the 3D view (True) or is the render camera.
        self.follow = follow

    def view(self):
        """The 3D view's eye, or None (an Operandi without the query, a
        scene object for tests that has none)."""
        ask = getattr(self.scene, "view_camera", None)
        if ask is None:
            return None
        try:
            return ask()
        except Exception:       # outside the app: no view to follow
            return None

    def snapshot(self):
        snap = self.scene.snapshot()
        if self.follow:
            follow_view(snap, self.view())
        need = self.sync.needs_geometry(snap)
        if need:
            merge_geometry(snap, self.scene.snapshot(geometry=need))
        return snap

    def tick(self):
        """One step; returns the gen sent, or None."""
        ex = self.exchange
        if not ex.service_alive():
            self.note = "Octane isn't listening: in Octane, Script > qkLiveBridge_start"
            return None
        waiting = not ex.acknowledged() and time.time() - ex.sent_at < ACK_TIMEOUT
        if waiting and ex.sent_at:
            self.note = "Octane is working on the last change"
            return None
        gen = self.sync.push(self.snapshot())
        if gen is not None:
            self.batches += 1
        self.note = "live"
        return gen

    def resend(self):
        """Everything again (another Octane project, a restarted service)."""
        self.sync.forget()
        return self.sync.push(self.snapshot())

    def send(self, op):
        return self.exchange.send([op])
