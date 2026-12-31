# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Operandi's own Render (F9, Render Range) through Octane.

Operandi asks for a frame with a job (operandi.render_job): the scene as it
was when the frame started, the picture's size and where to write it. The
frame goes to Octane as the live link would send it, only from the job's
scene and in full size, with a save that waits for all samples; a timer
watches Octane's answers and ends the job.

Octane renders one scene at a time. While a Session runs, the live link
rests and whatever else the kit wants to send waits (Exchange.hold). It
goes on a moment after the last frame, so the frames of a range follow each
other without the open scene in between."""
import json
import math
import os
import time

from . import timeline

TICK = 0.1              # seconds between looks at Octane
REST = 2.0              # seconds without a frame until the live link goes on
START_WAIT = 180.0      # longest wait for an Octane that is starting
GONE = 10.0             # seconds without a sign of Octane that end a frame
PARTIAL_EVERY = 4.0     # seconds between unfinished pictures
SETTLE = 1.0            # seconds until Octane's numbers are of the new scene
CANCEL_WAIT = 20.0      # a cancelled frame's picture must be saved by then


def _rows(camera):
    """A job camera's transform (three rows of four, the axes in the first
    three columns) as the scene snapshot's four world rows."""
    t = camera["transform"]
    return [[t[r * 4 + c] for r in range(3)] + [1.0 if c == 3 else 0.0] for c in range(4)]


def job_camera(job):
    """The job's camera as the scene snapshot gives one, for a scene
    without a camera (Operandi then renders the 3D view)."""
    c = job.camera
    out = {"world": _rows(c), "projection": c.get("projection", "perspective"), "dof": False}
    if out["projection"] == "orthographic":
        out["ortho_width"] = float(c.get("ortho_height") or 1.0) * job.width / job.height
        out["fov"] = 45.0
    else:
        half = math.tan(math.radians(float(c.get("fov_degrees") or 45.0)) / 2.0) * job.width / job.height
        out["fov"] = math.degrees(2.0 * math.atan(half))
    return out


class JobScene:
    """The job's scene, as Live and timeline read a scene."""

    def __init__(self, job):
        self.job = job

    def snapshot(self, geometry=None, time=None, lxo=False, transforms=False, matrices=None):
        args = {k: v for k, v in (("geometry", geometry), ("time", time), ("matrices", matrices)) if v is not None}
        args.update({k: True for k, v in (("lxo", lxo), ("transforms", transforms)) if v})
        snap = self.job.scene_snapshot(**args)
        if not transforms:
            # the size asked for (Render at 50 %), not always the scene's
            snap["render"] = dict(snap.get("render") or {}, width=self.job.width, height=self.job.height)
            if not snap.get("camera"):
                snap["camera"] = job_camera(self.job)
        return snap


class Frame:
    """One job: sent, watched, ended."""

    def __init__(self, link, host, job):
        self.link, self.host, self.job = link, host, job
        self.id = "f9-%s-%s" % (job.id, job.frame)
        self.asked = time.time()
        self.sent_at = None
        self.gen = None
        self.seen = time.time()         # Octane's last sign of life
        self.cancelled_at = None
        self.partial_at = None
        self.partials = 0
        self.partial_wanted = None      # (id, file) of the unfinished picture asked for

    @property
    def note(self):
        return "rendering frame %d for Operandi" % self.job.frame

    # -- sending -----------------------------------------------------------

    def ops(self):
        """Everything Octane needs for this frame, from the job's scene."""
        link, job = self.link, self.job
        live, sync = (link.scene, link.follow, link.anim_live, link.eye), link.sync
        solo, scale = sync.solo, sync.scale
        link.scene, link.follow, link.anim_live, link.eye = JobScene(job), False, False, None
        sync.solo = None
        try:
            out = []
            boot = (link.exchange.status() or {}).get("boot")
            if boot is not None and boot != link.boot:
                sync.forget()           # another Octane: it has nothing yet
                link.boot = boot
            if link.baked is not None:
                out.append({"op": "animate"})
                link.baked = None
            out += self.host.settings(link, job.settings)
            scale = sync.scale          # the live picture's, as the settings say
            sync.scale, sync.full_size = 1.0, True
            snap = link.prepare(link.scatter_rows.read(link.scene))
            out += sync.collect(snap)
            out += self.host.comps(link, job.frame)
            if link.blur:
                frames, align = link.blur
                fps = (snap.get("time") or {}).get("fps") or 24.0
                out.append({"op": "motionblur", "shutter": frames, "alignment": align, "fps": fps})
                out += link.bake(snap, timeline.scene_signature(snap))
            return out
        finally:
            link.scene, link.follow, link.anim_live, link.eye = live
            sync.solo, sync.scale, sync.full_size = solo, scale, False
            # the live link starts over from the open scene
            link.full, link.last_time, link.bakes, link.edited = None, None, 0, None
            link.refresh()

    def save_op(self, when, path=None, fmt="exr16", save_id=None):
        op = {"op": "saveimage", "when": when, "id": save_id or self.id, "path": path or self.job.picture(),
              "fmt": fmt}
        if fmt == "exr16":
            # linear light, after the imager or before it
            op.update(linear=True, force=bool(self.job.settings.get("applyImager", True)), premultiplied=True)
        return op

    def _send(self, ops):
        return self.link.exchange.send(ops, held=False)

    def send(self, first):
        ex = self.link.exchange
        try:
            os.remove(os.path.join(ex.out, "saved.json"))
        except OSError:
            pass
        self.job.status("Sending the scene to Octane")
        self.gen = self._send(first + self.ops() + [self.save_op("done")])
        self.sent_at = self.seen = time.time()

    # -- watching ------------------------------------------------------------

    def _saved(self):
        try:
            with open(os.path.join(self.link.exchange.out, "saved.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def tick(self, first):
        """One look; False once the job has ended. `first`: what goes
        before the first frame's own ops."""
        job, ex, now = self.job, self.link.exchange, time.time()
        if self.sent_at is None:
            if job.cancelled:
                return self.end()
            if not ex.service_alive():
                if now - self.asked > START_WAIT:
                    return self.end("Octane didn't start")
                return True
            self.send(first())
            return True
        if ex.service_alive():
            self.seen = now
        elif now - self.seen > GONE:
            return self.end("Octane stopped answering")
        saved = self._saved()
        if saved.get("id") == self.id:
            if saved.get("ok"):
                self._tell_samples(saved)
                return self.end()
            return self.end("Octane couldn't save the picture: %s" % (saved.get("error") or "no reason given"))
        status = ex.status() or {}
        settled = status.get("gen", 0) >= self.gen and now - self.sent_at > SETTLE
        if job.cancelled:
            return self._cancel(settled, now)
        if self.partial_wanted and saved.get("id") == self.partial_wanted[0]:
            if saved.get("ok"):
                job.partial(self.partial_wanted[1])
            self.partial_wanted = None
            if os.path.isfile(job.picture()):
                self._tell_samples(status)
                return self.end()       # saved.json went from the frame's to this one's unseen
        if settled:
            self._report(status, now)
        return True

    def _tell_samples(self, counts):
        """The samples the picture has, with the render's notes: Operandi
        itself only knows the scene's own number, which Octane doesn't use."""
        done, most = int(counts.get("spp") or 0), int(counts.get("maxSpp") or 0)
        if done >= 1:
            self.job.note("%d of %d samples" % (done, most) if done < most else "%d samples" % done)

    def _report(self, status, now):
        done, most = status.get("spp") or 0, status.get("maxSpp") or 0
        if not most:
            return
        self.job.progress(min(1.0, done / float(most)))
        self.job.status("%d of %d samples" % (done, most))
        if not getattr(self.job, "previews", True):
            return              # nobody watches: a Render Range
        if self.partial_wanted or done < 1 or done >= most:
            return
        if self.partial_at is None or now - self.partial_at >= PARTIAL_EVERY:
            self.partial_at = now
            self.partials += 1
            # two names in turn: Operandi may still read the last one
            name = "partial-%d.png" % (self.partials % 2)
            self.partial_wanted = ("%s-p%d" % (self.id, self.partials), name)
            self._send([self.save_op("now", os.path.join(self.job.output_folder, name), "png8",
                                     self.partial_wanted[0])])

    def _cancel(self, settled, now):
        """Finish early keeps what is rendered so far."""
        if self.cancelled_at is None:
            if not settled or not os.path.isdir(self.job.output_folder):
                return self.end()       # nothing of this frame yet, or too late
            self.cancelled_at = now
            self._send([self.save_op("now")])
        elif now - self.cancelled_at > CANCEL_WAIT:
            return self.end()
        return True

    def end(self, why=None):
        if self.sent_at is not None and not os.path.isfile(self.job.picture()):
            # Octane must not save it later, into a folder that is gone
            self._send([{"op": "saveimage", "when": "never", "id": self.id}])
        if why:
            self.job.fail(why)
        else:
            self.job.done()
        return False


class Session:
    """The frames Operandi asks for, one after the other, and the way back
    to the live picture."""

    def __init__(self, link, host):
        self.link, self.host = link, host
        self.frame = None
        self.waiting = []
        self.idle_since = time.time()
        self.back = None
        link.exchange.hold()

    @property
    def note(self):
        return self.frame.note if self.frame else "the render is done"

    def add(self, job):
        self.waiting.append(job)

    def _before(self):
        if self.back is not None:
            return []
        ops, self.back = self.host.before(self.link)
        return ops

    def tick(self):
        """False once the live link has Octane back."""
        if self.frame is None and self.waiting:
            self.frame = Frame(self.link, self.host, self.waiting.pop(0))
        if self.frame is not None:
            if not self.frame.tick(self._before):
                self.frame = None
                self.idle_since = time.time()
            return True
        if time.time() - self.idle_since < REST:
            return True
        self.link.exchange.release(self.back or ())
        return False

    def fail(self, why):
        """An error in the kit: the frame ends with it."""
        if self.frame is not None:
            frame, self.frame = self.frame, None
            frame.end(why)
        self.idle_since = time.time()
