# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Rendering an animation in Octane, frame by frame, to image files.

The job samples the time range into Octane's animators once (as an
animated ORBX would carry it, through the render camera), renders at the
full render size, and for every frame sends the time and a save that waits
until the frame has all its samples (`saveimage` when:"done"). The next
frame goes out when the service has written out/saved.json for this one.
The live link pauses meanwhile and gets the scene back afterwards.
"""
import json
import os
import re
import time

from . import ops, timeline

FORMATS = {".png": "png8", ".exr": "exr16", ".tif": "tiff8", ".tiff": "tiff8",
           ".jpg": "jpeg", ".jpeg": "jpeg"}

# Longest wait for one frame before the job gives up (seconds).
FRAME_TIMEOUT = 3600.0


def frame_path(pattern, frame):
    """The file for `frame`: a run of # in `pattern` takes the number,
    zero-padded to its length; without one, _#### goes before the
    extension."""
    pattern = os.path.abspath(os.path.expanduser(pattern))
    if "#" not in pattern:
        stem, ext = os.path.splitext(pattern)
        pattern = stem + "_####" + ext
    run = re.findall(r"#+", pattern)[-1]
    i = pattern.rfind(run)
    return pattern[:i] + str(int(frame)).zfill(len(run)) + pattern[i + len(run):]


def pass_folder(pattern, name):
    """The folder of one render pass beside the frames."""
    safe = re.sub(r"[^\w\- ]", "_", str(name)).strip() or "pass"
    return os.path.join(os.path.dirname(os.path.abspath(os.path.expanduser(pattern))), "passes", safe)


def sort_passes(saved, names):
    """Moves the pass files of one saved frame (service 0.8.37:
    saved.json passFiles) into passes/<pass name>/, named like the
    frame. Returns the new paths."""
    out = []
    frame = saved.get("path") or ""
    for f in saved.get("passFiles") or ():
        src = f.get("path")
        if not src or not os.path.isfile(src):
            continue
        name = names.get(f.get("id")) or names.get(str(f.get("id"))) or str(f.get("id"))
        folder = pass_folder(frame, name)
        os.makedirs(folder, exist_ok=True)
        dst = os.path.join(folder, os.path.basename(frame))
        os.replace(src, dst)
        out.append(dst)
    return out


def format_of(path):
    return FORMATS.get(os.path.splitext(path)[1].lower())


class RenderJob:
    def __init__(self, live, pattern, start=None, end=None, step=1, samples=None, fmt=None,
                 per_frame=None, pass_names=None):
        self.live = live
        # pass_names {pass id: name}: also every render pass, one folder
        # per pass beside the frames (passes/<name>/<frame file>), as
        # After Effects imports image sequences
        self.pass_names = pass_names
        # per_frame(frames) -> {frame: [ops]}: what else changes per frame
        # (the compositor's keys), asked once when the job starts
        self.per_frame = per_frame
        self.frame_extra = {}
        self.pattern = pattern
        snap = live.scene.snapshot()
        self.info = snap.get("time") or {}
        self.fps = float(self.info.get("fps") or 24.0)
        self.times = timeline.frame_times(self.info, start, end, step)
        render = dict(snap.get("render") or {})
        self.samples = int(samples or render.get("samples") or 0) or None
        self.fmt = fmt or format_of(frame_path(pattern, 0)) or "png8"
        self.render = render
        self.index = -1
        self.waiting_since = None
        self.saved = []
        self.done = False
        self.error = None
        self.started = False
        self.was_follow = live.follow
        self.anim = None

    @property
    def note(self):
        if self.error:
            return "render stopped: " + self.error
        if self.done:
            return "rendered %d frames" % len(self.saved)
        return "rendering frame %d of %d" % (max(0, self.index) + 1, len(self.times))

    def start_ops(self):
        """Full size, the job's samples, the render camera and the range
        sampled into Octane's animators."""
        self.live.follow = False
        settings = {"op": "settings", "res": ops.resolution(self.render, 1.0)}
        if self.samples:
            settings["maxSamples"] = self.samples
        out = [settings]
        snap = self.live.scene.snapshot()
        if snap.get("camera"):
            out.append(ops.camera_op(snap["camera"], snap.get("render", {})))
        if self.per_frame is not None:
            self.frame_extra = self.per_frame([int(round(t * self.fps)) for t in self.times]) or {}
        times = list(self.times)
        if times:
            # a frame beyond each end, so the first and last frames blur too
            times = [times[0] - 1.0 / self.fps] + times + [times[-1] + 1.0 / self.fps]
        anim, _ = timeline.sample(self.live.scene, times, self.live.exchange, camera="always",
                                  lights=self.live.sync.light_items)
        self.anim = anim
        if timeline.is_animated(anim):
            out.append({"op": "animate", "file": timeline.write(self.live.exchange, anim, "render.json")})
        return out

    def frame_ops(self):
        t = self.times[self.index]
        frame = int(round(t * self.fps))
        path = frame_path(self.pattern, frame)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        # deformation blur: Octane blurs with its shutter whenever the
        # animators move things, so the speeds always go along
        vel = timeline.velocity_op(self.anim, t)
        return list(self.frame_extra.get(frame, ())) + [
            {"op": "time", "t": t}] + ([vel] if vel else []) + [
            dict({"op": "saveimage", "when": "done", "id": "job-%d" % frame,
                  "path": path, "fmt": self.fmt},
                 # an EXR is for compositing: Octane's light itself, with
                 # nothing cut off at white and without the imager
                 **({"linear": True} if self.fmt in ("exr16", "exr32") else {}),
                 **({"layers": "DiscreteFiles"} if self.pass_names is not None else {}))]

    def _saved(self):
        try:
            with open(os.path.join(self.live.exchange.out, "saved.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def tick(self):
        """One step on the live link's timer; True while the job runs."""
        if self.done:
            return False
        ex = self.live.exchange
        if not ex.service_alive():
            return self.stop("Octane stopped answering")
        if not self.started:
            self.started = True
            try:
                os.remove(os.path.join(ex.out, "saved.json"))
            except OSError:
                pass
            self.index = 0
            ex.send(self.start_ops() + self.frame_ops())
            self.waiting_since = time.time()
            return True
        saved = self._saved()
        want = self.frame_ops()[-1]["id"]
        if saved and saved.get("id") == want:
            if not saved.get("ok"):
                return self.stop("Octane couldn't save %s: %s" % (saved.get("path"), saved.get("error")))
            self.saved.append(saved.get("path"))
            if self.pass_names is not None:
                sort_passes(saved, self.pass_names)
            self.index += 1
            if self.index >= len(self.times):
                return self.stop(None)
            ex.send(self.frame_ops())
            self.waiting_since = time.time()
        elif time.time() - self.waiting_since > FRAME_TIMEOUT:
            return self.stop("frame %s took longer than an hour" % want)
        return True

    def stop(self, error):
        """Ends the job (error None: finished) and gives the live link its
        scene back: the animators cleared, everything sent again."""
        self.error = error
        self.done = True
        self.live.follow = self.was_follow
        self.live.baked = None
        self.live.exchange.send([{"op": "animate"}])
        self.live.sync.forget()
        return False
