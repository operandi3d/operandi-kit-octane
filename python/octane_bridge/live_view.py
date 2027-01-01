# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's picture in Operandi's Preview window or in a 3D view
(kit.toml `live_command`; Operandi's guide, "Draw live with a command").

Octane draws one picture. While Operandi shows it in a view, the live link
looks through that view (`Live.eye`) at the view's size, and the newest
session has it: an older one ends and says so. When the session ends, the
link goes back to the camera it had, or off if the session turned it on.

Two sides, which only share plain attributes:
- the thread (`_follow`) is the only one that uses Operandi's session: it
  reads the orders and shows Octane's frames;
- the live tick (`before`, `after`) turns the newest view into the link's
  camera and notes which batch carried which view and scene (`Sent`), so a
  frame is shown as the picture of the view it was rendered for."""

import math
import threading
import time
from collections import namedtuple

from . import snapshots

WAIT = 0.02             # s between looks for orders and frames
START_WAIT = 180.0      # s for an Octane that is starting
GONE = 10.0             # s without a sign of life before the view gives up
SAME_PLACE = 1e-5       # m and axis length: the view looks through the render camera
ONE_VIEW = "Octane draws one view at a time"

Sent = namedtuple("Sent", "gen view scene")     # the batch, the view order, the scene's number


def camera(view, scene_camera=None):
    """A session's view order as the link's camera (scene_snapshot's form),
    with its size in pixels. A view through the render camera keeps that
    camera's depth of field, which the order doesn't carry."""
    eye, right, up, forward = (list(view[k]) for k in ("eye", "right", "up", "forward"))
    world = [right, up, [-v for v in forward], eye]
    out = {"world": world, "lens_shift": [0.0, 0.0], "aperture_radius": 0.0, "focus_distance": 4.0,
           "pixels": [int(view["width"]), int(view["height"])]}
    half = float(view["half"][0])
    if view.get("orthographic"):
        out.update(projection="orthographic", ortho_width=2.0 * half, fov=40.0)
    else:
        out.update(projection="perspective", fov=math.degrees(2.0 * math.atan(half)))
    if scene_camera and _same_place(world, scene_camera.get("world")):
        out.update({k: scene_camera[k] for k in ("id", "aperture_radius", "focus_distance", "dof")
                    if k in scene_camera})
    return out


def _same_place(a, b):
    if not b or len(b) < 4:
        return False
    return all(abs(x - y) <= SAME_PLACE * max(1.0, abs(x)) for p, q in zip(a, b) for x, y in zip(p[:3], q[:3]))


def top_first(w, h, rgba):
    """Octane's rows run bottom first, Operandi wants the top row first."""
    line, data = w * 4, memoryview(rgba)
    return b"".join([data[at:at + line] for at in range((h - 1) * line, -1, -line)])


class LiveView:
    def __init__(self, session, link, started_link):
        self.session, self.link = session, link
        self.started_link = started_link    # the link was off before
        self.view, self.scene, self.paused = None, 0, False
        self.why = None                     # the tick's side ends it with this
        self.over = False
        self.sent = []                      # what the batches carried, oldest first
        self._asked_scene = self._read_scene = 0
        self._told_pause = False
        self._told = None                   # the status text Operandi has
        self._now = None
        self._gen = None
        self._shown = None                  # (Sent, frame mark, finished) as last shown
        self._stale = None                  # the mark of the frame before the newest view's
        self.began = self.seen = time.time()

    def start(self):
        threading.Thread(target=self._follow, name="octane-kit-view", daemon=True).start()
        return self

    # -- the thread ----------------------------------------------------------

    def _follow(self):
        try:
            while not self.session.ended:
                if self.why:
                    self.session.fail(self.why)
                    break
                self.step(WAIT)
        except Exception as e:
            self.session.fail("%s: %s" % (type(e).__name__, e))
        finally:
            self.over = True

    def step(self, wait=0.0):
        if self.session.orders(wait=wait):
            self.view, self.scene = self.session.view, self.session.scene
            self.paused = self.session.paused
        ex = self.link.exchange
        now = time.time()
        if ex.service_alive():
            self.seen = now
        elif self._shown is None and now - self.began < START_WAIT:
            self._tell("Waiting for Octane")
            return
        elif now - self.seen > GONE:
            self.why = "Octane stopped answering" if self._shown else "Octane didn't start"
            return
        status = ex.status() or {}
        self._show(ex, status)
        if self._shown is not None:
            self._tell(self._progress(ex, status))

    def _tell(self, text):
        if text != self._told:
            self._told = text
            self.session.status(text)

    def _progress(self, ex, status):
        """How far Octane is, for Operandi's Live Renderer Progress line.
        Empty while Octane's numbers are of an older view or scene: the line
        then says "Drawing"."""
        shown, done, most = self._shown[0], int(status.get("spp") or 0), int(status.get("maxSpp") or 0)
        if not most or status.get("gen", 0) < ex.gen or shown.gen != ex.gen:
            return ""
        text = "%d of %d samples" % (min(done, most), most)
        return "Paused at " + text if status.get("paused") and done < most else text

    def _show(self, ex, status):
        done = status.get("gen", 0)
        entry = next((s for s in reversed(self.sent) if s.gen <= done), None)
        if entry is None or entry.view is None:
            return
        mark = snapshots.frame_mark(ex.root)
        before = self._shown
        if before is None or before[0].gen != entry.gen:
            # until the next frame, Octane's picture is of the view before
            if self._stale is None or self._stale[0] != entry.gen:
                self._stale = (entry.gen, mark)
            if mark == self._stale[1]:
                return
        finished = bool(done >= ex.gen and entry is self.sent[-1] and entry.view is self.view
                        and entry.scene == self.scene and status.get("maxSpp")
                        and status.get("spp", 0) >= status["maxSpp"])
        if before and before[:2] == (entry, mark) and before[2] >= finished:
            return
        picture = snapshots.frame(ex.root)
        if picture is None:
            return
        w, h, rgba = picture
        s = self.session
        # show() takes the newest orders for the picture's own
        newest, s.view, s.scene = (s.view, s.scene), entry.view, entry.scene
        try:
            s.show(w, h, top_first(w, h, rgba), finished=finished)
        finally:
            s.view, s.scene = newest
        self._shown = (entry, mark, finished)

    # -- the live tick -------------------------------------------------------

    def before(self):
        """The newest view becomes the link's; what changed in the scene is
        read at once."""
        link = self.link
        self._now = (self.view, self.scene)
        if self.view is not None:
            link.eye = camera(self.view, link.scene_camera)
        if self.scene != self._asked_scene:
            self._asked_scene = self.scene
            link.refresh()
        if self.paused != self._told_pause:
            self._told_pause = self.paused
            link.send({"op": "render", "action": "pause" if self.paused else "resume"})

    def after(self):
        """Notes what Octane has now, unless it still works on older orders."""
        link, ex = self.link, self.link.exchange
        view, scene = self._now
        if view is None or link.full is None or not ex.service_alive():
            return
        if link.next_full > 0 or link.animating():      # the scene was read since
            self._read_scene = scene
        if ex.gen == self._gen and not ex.acknowledged():
            return
        self._gen = ex.gen
        entry = Sent(ex.gen, view, self._read_scene)
        if not self.sent or self.sent[-1] != entry:
            self.sent = self.sent[-50:] + [entry]

    def interrupted(self):
        """Octane rendered something else (F9): its frames aren't this
        view's until the next batch is through."""
        self.sent, self._gen, self._stale = [], None, None

    def end(self, why=None):
        """The live tick's side lets go of the link."""
        self.why = self.why or why
        self.link.eye = None
        self.link.refresh()
        if self._told_pause:
            self.link.send({"op": "render", "action": "resume"})
