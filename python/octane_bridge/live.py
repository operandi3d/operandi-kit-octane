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


class Live:
    def __init__(self, scene, exchange=None, scale=0.5, max_samples=None):
        self.scene = scene
        self.exchange = exchange or Exchange()
        self.sync = Sync(self.exchange, scale=scale, max_samples=max_samples)
        self.note = ""
        self.batches = 0

    def snapshot(self):
        snap = self.scene.snapshot()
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
