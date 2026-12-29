# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The folder shared with the Octane service (see PROTOCOL.md).

Command batches go into inbox/, meshes into meshes/; the service writes
out/frame.png, out/status.json and touches out/heartbeat. Ported from
qkLiveBridge's bridge.py; nothing in here knows about the host application.
"""
import json
import os
import sys
import time


def cache_dir():
    """The bridge folder under the system's cache folder, where kit.toml's
    views read their files ({cache}/OctaneRender/OperandiLiveBridge), with
    no override."""
    if sys.platform == "darwin":
        base = os.path.expanduser("~/Library/Caches/OctaneRender")
    elif os.name == "nt":
        base = os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "OctaneRender")
    else:
        base = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"),
                            "OctaneRender")
    return os.path.join(base, "OperandiLiveBridge")


def default_dir():
    """Octane's temp directory + /OperandiLiveBridge, where the Lua service looks.
    OPERANDI_OCTANE_DIR (or QKLB_DIR, as in the Modo kit) overrides it."""
    env = os.environ.get("OPERANDI_OCTANE_DIR") or os.environ.get("QKLB_DIR")
    if env:
        return env
    return cache_dir()


def write_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "wb" if isinstance(data, bytes) else "w") as f:
        f.write(data)
    os.replace(tmp, path)


FRAME_NAMES = ("frame.bmp", "frame.png")


def newest_frame(out):
    """Octane's last frame in `out`: frame.bmp (the service copies the
    render buffer as it is, a few ms even at 4K) or frame.png (older
    services, and the fallback when the buffer can't be read), whichever
    was written last; frame.png when there is neither."""
    best, when = None, None
    for name in FRAME_NAMES:
        path = os.path.join(out, name)
        try:
            t = os.path.getmtime(path)
        except OSError:
            continue
        if when is None or t > when:
            best, when = path, t
    return best or os.path.join(out, "frame.png")


class Exchange:
    """One bridge folder. Batches are numbered; the service acknowledges a
    batch by writing its gen into status.json. At most one batch should be in
    flight: the newest state wins, so a caller that finds the last batch not
    yet acknowledged keeps collecting instead of sending."""

    def __init__(self, root=None):
        self.root = root or default_dir()
        self.inbox = os.path.join(self.root, "inbox")
        self.meshes = os.path.join(self.root, "meshes")
        self.out = os.path.join(self.root, "out")
        for d in (self.root, self.inbox, self.meshes, self.out):
            os.makedirs(d, exist_ok=True)
        # above anything an earlier session may have written
        self.camera_gen = None
        self.gen = int(time.time() * 1000) % 10**11
        self.sent_at = 0.0
        self.held = None        # what waits while a render has Octane (hold)

    @property
    def frame_path(self):
        return newest_frame(self.out)

    def hold(self):
        """From now on only send(held=False) goes out: Operandi's Render
        has Octane (render_frame.py). The rest waits for release()."""
        if self.held is None:
            self.held = []

    def release(self, first=()):
        """`first` and what waited go out, in their order."""
        ops, self.held = list(first) + (self.held or []), None
        return self.send(ops)

    def send(self, ops, held=True):
        if not ops:
            return None
        if held and self.held is not None:
            self.held += ops
            return self.gen
        self.gen += 1
        write_atomic(os.path.join(self.inbox, "%012d.json" % self.gen),
                     json.dumps({"gen": self.gen, "ops": ops}, separators=(",", ":")))
        self.sent_at = time.time()
        # the last batch, when it was nothing but a camera (Live.follow_camera)
        self.camera_gen = self.gen if all(op.get("op") == "camera" for op in ops) else None
        return self.gen

    def waiting(self, gen):
        """Whether batch `gen` still lies in the inbox."""
        return os.path.exists(os.path.join(self.inbox, "%012d.json" % gen))

    def withdraw(self, gen):
        """Takes batch `gen` back out of the inbox. The service may be
        reading it just now: it then runs all the same, before any later one."""
        try:
            os.remove(os.path.join(self.inbox, "%012d.json" % gen))
        except OSError:
            pass

    def status(self):
        try:
            with open(os.path.join(self.out, "status.json")) as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def acknowledged(self, status=None):
        status = self.status() if status is None else status
        return status is not None and status.get("gen", 0) >= self.gen

    def service_alive(self, max_age=4.0, max_busy=900.0):
        """The service touches out/heartbeat once a second while its timer
        runs. During a long batch it can't; it keeps out/busy instead, which
        counts as alive for up to max_busy seconds."""
        now = time.time()
        for name, limit in (("heartbeat", max_age), ("busy", max_busy)):
            try:
                if now - os.path.getmtime(os.path.join(self.out, name)) < limit:
                    return True
            except OSError:
                pass
        return False

    def write_mesh(self, key, data, ext="obj"):
        """Stores an OBJ (or a points file, ext pts or nrm) under its content
        key; an existing file is reused. Returns the path relative to the
        bridge folder, as ops carry it."""
        rel = "meshes/%s.%s" % (key, ext)
        path = os.path.join(self.root, rel)
        if not os.path.exists(path):
            write_atomic(path, data)
        return rel
