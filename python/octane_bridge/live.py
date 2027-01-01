# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The live link on Operandi's turn: every tick reads the scene snapshot,
asks again for the geometry of meshes whose revision changed, and sends one
batch when the service took the last one. The flow of qkLiveBridge's
engine.py tick; `scene` is any object with snapshot(geometry=None), so the
tests run without Operandi."""
import copy
import time

from . import timeline as animation
from .exchange import Exchange
from .picking import Picker
from .sync import Sync

# Longest wait for an acknowledgement before sending anyway (a service that
# restarted never acknowledges the old gen).
ACK_TIMEOUT = 5.0
# Seconds edits must rest before the animation is sampled again.
REBAKE_AFTER = 1.0
# The full scene snapshot evaluates the scene at render quality on
# Operandi's turn: read it at most every FULL_EVERY seconds, and at most
# about 1/FULL_SHARE of the time (a snapshot that took 50 ms waits 0.5 s
# for the next one with FULL_SHARE 10). In between, a tick only follows
# the 3D view's camera (operandi.view_camera, cheap).
FULL_EVERY = 0.5
FULL_SHARE = 10.0
FULL_MAX_WAIT = 5.0


def merge_geometry(snap, extra):
    """Puts the geometry from a second snapshot into the first one's meshes."""
    by_id = {m["id"]: m for m in (extra.get("meshes") or []) if "points" in m}
    for m in snap.get("meshes") or []:
        g = by_id.get(m["id"])
        if g is not None:
            for k in ("points", "polygons", "tags", "uvs", "normals", "cuts"):
                if k in g:
                    m[k] = g[k]
    return snap


class ScatterRows:
    """The copies' matrices of Instancer scatters, read only when a
    scatter's revision changed (a liquid with 200,000 copies made every
    snapshot 18 MB). An Operandi whose scatters have a `revision` takes
    snapshot(matrices="none" or ids); an older one sends all rows."""

    def __init__(self):
        self.supported = None       # unknown until a snapshot shows revisions
        self.rows = {}              # scatter id: (revision, matrices)

    def read(self, scene):
        """A snapshot with every scatter's matrices, asked for sparingly."""
        if self.supported:
            try:
                snap = scene.snapshot(matrices="none")
            except TypeError:
                self.supported = False
                snap = scene.snapshot()
        else:
            snap = scene.snapshot()
        scatters = snap.get("scatters") or []
        if self.supported is None and scatters:
            self.supported = all("revision" in sc for sc in scatters)
        need = []
        for sc in scatters:
            rev = sc.get("revision")
            if "matrices" in sc:
                if rev is not None:
                    self.rows[sc["id"]] = (rev, sc["matrices"])
                continue
            kept = self.rows.get(sc["id"])
            if kept is not None and kept[0] == rev:
                sc["matrices"] = kept[1]
            else:
                need.append(sc)
        if need:
            extra = scene.snapshot(matrices=[sc["id"] for sc in need])
            by_id = {x["id"]: x for x in extra.get("scatters") or [] if "matrices" in x}
            for sc in need:
                got = by_id.get(sc["id"])
                sc["matrices"] = got["matrices"] if got else []
                sc["revision"] = got.get("revision", sc.get("revision")) if got else sc.get("revision")
                self.rows[sc["id"]] = (sc["revision"], sc["matrices"])
        live = {sc["id"] for sc in scatters}
        for sid in [k for k in self.rows if k not in live]:
            del self.rows[sid]
        return snap


# What a light has in a full snapshot only (Operandi's scene_snapshot_lights.rs).
FULL_LIGHT_KEYS = ("user_channels", "mesh", "use_mesh_transform", "radiance", "links")


def merge_transforms(full, moves):
    """`full` with the camera, lights and mesh matrices of a transforms
    snapshot (operandi.scene_snapshot(transforms=True))."""
    snap = dict(full)
    if moves.get("camera"):
        snap["camera"] = moves["camera"]
    if "lights" in moves and "lights" in full:
        # a transforms snapshot leaves out what only the full one says of a
        # light (its channels, a mesh light's mesh, a dome's radiance): that
        # stays as the full one had it until the next
        held = {l.get("id"): l for l in full["lights"]}
        snap["lights"] = [dict({k: v for k, v in held.get(l.get("id"), {}).items() if k in FULL_LIGHT_KEYS}, **l)
                          for l in moves["lights"]]
    if "locators" in moves:
        snap["locators"] = moves["locators"]
    by_id = {m["id"]: m for m in moves.get("meshes") or []}
    meshes = []
    for m in full.get("meshes") or []:
        t = by_id.get(m["id"])
        if t is not None:
            m = dict(m, world=t.get("world", m.get("world")), visible=t.get("visible", m.get("visible", True)))
        meshes.append(m)
    snap["meshes"] = meshes
    return snap


def through_view(snap, view):
    """`snap` with the render camera where a view looking through it has
    been navigated to: Operandi moves the camera item only when the
    gesture ends, the view's eye moves at once. Only the placement; the
    lens stays the camera's. A view through another camera (its id in
    "camera") leaves the render camera alone."""
    cam = snap.get("camera")
    if not cam or not view or not view.get("through") or not view.get("world"):
        return snap
    looked = view.get("camera")
    if looked is not None and cam.get("id") is not None and str(looked) != str(cam.get("id")):
        return snap
    snap["camera"] = dict(cam, world=view["world"])
    return snap


def follow_view(snap, view):
    """`snap` with the 3D view's eye as its camera (operandi.view_camera):
    Octane renders what the viewport shows, at the render's width and the
    view's aspect. A Camera view, or no view, keeps the render camera."""
    if not view or view.get("through") or not view.get("world"):
        return snap
    snap["camera"] = view
    if view.get("pixels"):      # one of Operandi's views shows the picture itself
        snap["render"] = dict(snap.get("render") or {}, width=view["pixels"][0], height=view["pixels"][1])
        return snap
    aspect = float(view.get("aspect") or 0.0)
    if aspect > 0.0:
        # a very thin view would ask for a frame many times the render's size
        aspect = min(8.0, max(0.125, aspect))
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
        # The view of Operandi's that shows Octane's picture (live_view.py):
        # its camera, over both. And the scene's own render camera.
        self.eye = None
        self.scene_camera = None
        # Animation Live: the timeline sampled into Octane's animators, so
        # moving the time only sends the time. Motion blur: (shutter in
        # frames, alignment 1 before / 2 centred / 3 after) or None.
        self.anim_live = False
        self.blur = None
        self.baked = None         # {"sigs": {frame: signature}, "t": time}
        self.edited = None        # (signature, since) of the scene while it changes
        self.last_time = None
        self.bakes = 0
        # A focus distance picked in the render view (metres along the
        # camera's axis), over the camera's own until the kit restarts.
        self.focus = None
        # The last full snapshot (geometry merged in) and when to read the
        # next one; ticks in between only move the camera.
        self.full = None
        self.next_full = 0.0
        self.snapshot_cost = 0.0
        # the kits' items of the last whole snapshot (renderer_settings.py)
        self.kit_items = None
        # Send Moves at Once: between full snapshots, every tick asks where
        # the camera, lights and meshes are and sends what moved (on unless
        # turned off: moves should reach Octane while the mouse drags)
        self.instant = True
        # the shapes of the meshes, for the render view's pickers
        self.picker = Picker()
        # Instancer copies' matrices, read again only when they changed
        self.scatter_rows = ScatterRows()
        # The service instance ("boot" in status.json) the scene went to:
        # a new one (Octane started or restarted after the scene was sent,
        # as on Windows with a headless start) gets everything again
        self.boot = None

    @property
    def free(self):
        """Whether the picture's camera is a view's, not the render camera."""
        return self.follow or self.eye is not None

    def view(self):
        """The 3D view's eye, or None (an Operandi without the query, a
        scene object for tests that has none)."""
        if self.eye is not None:
            return self.eye
        ask = getattr(self.scene, "view_camera", None)
        if ask is None:
            return None
        try:
            return ask()
        except Exception:       # outside the app: no view to follow
            return None

    def prepare(self, snap):
        """The live picture's snapshot: the view's camera, the geometry
        Octane hasn't got yet."""
        if self.free:
            follow_view(snap, self.view())
        else:
            through_view(snap, self.view())
        if self.focus is not None and snap.get("camera"):
            snap["camera"] = dict(snap["camera"], focus_distance=self.focus)
        if self.sync.wants_plugin(snap):
            # a scene from Octane's plug-in for the reference: its records once
            try:
                lxo = self.scene.snapshot(lxo=True).get("lxo")
            except TypeError:       # a scene object without lxo= (tests)
                lxo = None
            self.sync.set_plugin(lxo, snap.get("lxo_kept"))
        need = self.sync.needs_geometry(snap)
        if need:
            merge_geometry(snap, self.scene.snapshot(geometry=need))
        return snap

    def snapshot(self):
        return self.prepare(self.scene.snapshot())

    def full_snapshot(self, now=None):
        """A full snapshot, prepared, and when the next one is due: the
        slower the scene is to read, the longer the wait."""
        now = time.time() if now is None else now
        t0 = time.perf_counter()
        snap = self.scatter_rows.read(self.scene)
        self.snapshot_cost = time.perf_counter() - t0
        self.kit_items = snap.get("kit_items") or []
        self.scene_camera = snap.get("camera")
        snap = self.prepare(snap)
        self.full = snap
        self.picker.keep(snap)
        self.next_full = now + min(FULL_MAX_WAIT, max(FULL_EVERY, self.snapshot_cost * FULL_SHARE))
        return snap

    def moves(self):
        """The transforms snapshot (kept in moves_read), or None when the
        scene object can't give one (an Operandi before transforms=)."""
        try:
            self.moves_read = self.scene.snapshot(transforms=True)
        except TypeError:
            self.instant = False
            self.note = "Send Moves at Once needs a newer Operandi"
            self.moves_read = None
        self.scene_camera = (self.moves_read or {}).get("camera") or self.scene_camera
        return self.moves_read

    def refresh(self):
        """Read the whole scene at the next tick (a command changed it)."""
        self.next_full = 0.0

    def animating(self):
        return self.anim_live or bool(self.blur and self.blur[0] > 0)

    def tick(self):
        """One step; returns the gen sent, or None."""
        ex = self.exchange
        if not ex.service_alive():
            self.note = "Octane isn't listening: in Octane, Script > OperandiLiveBridge_start"
            return None
        boot = (ex.status() or {}).get("boot")
        if boot is not None and boot != self.boot:
            known, self.boot = self.boot, boot
            if known is not None or ex.sent_at:
                # the scene went to another Octane, or to none: send it all
                self.note = "live"
                return self.resend()
        waiting = not ex.acknowledged() and time.time() - ex.sent_at < ACK_TIMEOUT
        if waiting and ex.sent_at:
            self.note = "Octane is working on the last change"
            return None
        self.note = "live"
        if not self.animating() and self.baked is None:
            now = time.time()
            if self.full is None or now >= self.next_full:
                gen = self.sync.push(self.full_snapshot(now))
            elif self.instant and self.moves() is not None:
                snap = self.prepare(merge_transforms(self.full, self.moves_read))
                snap["render"] = dict(self.full.get("render") or {})
                self.full = snap
                gen = self.exchange.send(self.sync.collect_moves(snap))
            else:
                # between full snapshots: the view's camera only
                snap = self.prepare(dict(self.full, camera=copy.deepcopy(self.full.get("camera")),
                                         render=dict(self.full.get("render") or {})))
                gen = self.exchange.send(self.sync.collect_view(snap))
            if gen is not None:
                self.batches += 1
            return gen
        snap = self.scene.snapshot()
        self.kit_items = snap.get("kit_items") or []
        self.scene_camera = snap.get("camera")
        gen = self.exchange.send(self.animated_ops(snap))
        if gen is not None:
            self.batches += 1
        return gen

    def follow_camera(self):
        """Between ticks, while a view is navigated: only the camera, the
        newest one, and only once Octane took the last batch. The service
        takes the next when the last one's picture is out; a camera that
        still waits for that is replaced by the newer one. So moves go as
        fast as pictures come back, never queue and are never old. Returns
        the gen sent, or None."""
        if self.full is None or self.animating() or self.baked is not None:
            return None
        status = self.exchange.status()
        stale = None
        if not self.exchange.acknowledged(status):
            stale = self.exchange.camera_gen    # only a camera may be replaced
            if stale is None or not self.exchange.waiting(stale):
                return None
        boot = (status or {}).get("boot")
        if boot is not None and boot != self.boot:
            return None         # another Octane: tick() sends it everything
        snap = dict(self.full, camera=copy.deepcopy(self.full.get("camera")),
                    render=dict(self.full.get("render") or {}))
        (follow_view if self.free else through_view)(snap, self.view())
        if self.focus is not None and snap.get("camera"):
            snap["camera"] = dict(snap["camera"], focus_distance=self.focus)
        gen = self.exchange.send(self.sync.collect_view(snap))
        if gen is not None:
            self.batches += 1
            if stale is not None:
                self.exchange.withdraw(stale)
        return gen

    def blurs(self):
        """Whether Octane blurs what moves: the kit's motion blur, or
        Animation Live, whose animators Octane blurs with its own shutter
        (Leo, 2026-12-15: a keyed cube blurred, a mesh with velocities
        didn't, the speeds went only with the kit's motion blur)."""
        return bool(self.blur) or bool(self.anim_live)

    def animated_ops(self, snap):
        """The batch while Octane animates: only the time (and the view's
        camera) while the scene is as it was sampled; else the changes,
        the animators cleared, and once the edits rest a new sample."""
        info = snap.get("time") or {}
        t = info.get("current")
        fps = info.get("fps") or 24.0
        out = []
        if not self.animating():
            # switched off: Octane's animators go, the scene stays
            self.baked = None
            self.edited = None
            return [{"op": "animate"}] + self.sync.collect(self.prepare(snap))
        sig = animation.scene_signature(snap, skip_camera=self.free)
        key = animation.frame_key(t or 0.0, fps)
        if self.baked is not None and self.baked["sigs"].get(key) == sig and \
                (self.anim_live or self.baked["t"] == t):
            out = self.sync.collect_view(self.prepare(snap))
            if t != self.last_time:
                out.append({"op": "time", "t": t})
                vel = animation.velocity_op(self.baked.get("anim"), t) if self.blurs() else None
                if vel:
                    out.append(vel)
                self.last_time = t
            return out
        if self.baked is not None:
            out.append({"op": "animate"})        # clears the animators in Octane
            self.baked = None
        out += self.sync.collect(self.prepare(snap))
        now = time.time()
        if self.edited is None or self.edited[0] != sig:
            self.edited = (sig, now)
        if now - self.edited[1] >= REBAKE_AFTER or self.bakes == 0:
            out += self.bake(snap, sig)
        self.last_time = t
        return out

    def bake(self, snap, sig):
        """Samples the timeline (Animation Live) or the shutter around now
        (motion blur) and returns the animate op, if anything moves."""
        info = snap.get("time") or {}
        t = info.get("current") or 0.0
        fps = info.get("fps") or 24.0
        if self.anim_live:
            times = animation.frame_times(info)
        else:
            times = [t + o for o in animation.shutter_offsets(self.blur[0], self.blur[1], fps)]
        anim, sigs = animation.sample(self.scene, times, self.exchange, lights=self.sync.light_items,
                                      camera="none" if self.free else "varying")
        self.bakes += 1
        key = animation.frame_key(t, fps)
        self.baked = {"sigs": sigs if self.anim_live else {key: sig}, "t": t, "anim": anim}
        if self.anim_live:
            # the current time is sampled too: no new sample for it
            self.baked["sigs"][key] = sig
        out = self.keyed_vis(anim, snap)
        if not animation.is_animated(anim):
            return out
        out.append({"op": "animate", "file": animation.write(self.exchange, anim), "t": t})
        # deformation blur: the speeds of the bending meshes at t
        vel = animation.velocity_op(anim, t) if self.blurs() else None
        return out + ([vel] if vel else [])

    def keyed_vis(self, anim, snap):
        """Gives the meshes whose visibility `anim` keys their switches in
        Octane (an objects op) before the animators reach them."""
        ids = set((anim.get("visibility") or {}).get("obj") or {})
        if ids == self.sync.keyed_vis:
            return []
        self.sync.set_keyed_vis(ids)
        return self.sync.collect(self.prepare(snap))

    def resend(self):
        """Everything again (another Octane project, a restarted service),
        the animators too: a fresh Octane has none of Animation Live's
        keys, so the samples are made again on the next tick."""
        self.sync.forget()
        self.baked = None
        self.bakes = 0
        if self.exchange.service_alive():
            self.boot = (self.exchange.status() or {}).get("boot") or self.boot
        return self.sync.push(self.full_snapshot())

    def send(self, op):
        return self.exchange.send([op])
