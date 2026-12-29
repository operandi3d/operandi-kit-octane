# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The render batch: scenes queued as they were, rendered one after
another by a second Octane without a window (octane/OperandiBatch.lua)
while the first one stays live (Leo, 2026-12-10).

The folder is <bridge folder>/batch (the batch script's layout is in its
header): this module writes queue.json and each job's job.json, the
batch Octane writes state.json and worker.json. The live service packs
each job's scene.orbx (the export op); a job is ready once that export
has reported.
"""
import json
import os
import shutil
import time

ALIVE = 6.0          # seconds a worker.json heartbeat counts as running
FINISHED = ("done", "failed", "stopped")


def _read(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path, value):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(value, f, indent=1)
    os.replace(tmp, path)


class Batch:
    def __init__(self, root):
        self.dir = os.path.join(root, "batch")
        self.jobs_dir = os.path.join(self.dir, "jobs")
        os.makedirs(self.jobs_dir, exist_ok=True)

    # -- the queue ---------------------------------------------------------

    def queue(self):
        q = _read(os.path.join(self.dir, "queue.json"), {}) or {}
        return {"order": [str(i) for i in q.get("order") or []], "paused": bool(q.get("paused"))}

    def _save_queue(self, q):
        _write(os.path.join(self.dir, "queue.json"), q)

    def job_dir(self, job_id):
        return os.path.join(self.jobs_dir, job_id)

    def add(self, name, output, fmt, samples, times, frames):
        """A new job, not ready until its scene is packed; returns (id, the
        ORBX path the live service is to write)."""
        job_id = time.strftime("%Y%m%d-%H%M%S") + "-%03d" % (int(time.time() * 1000) % 1000)
        while os.path.exists(self.job_dir(job_id)):
            job_id += "a"
        os.makedirs(self.job_dir(job_id))
        orbx = os.path.join(self.job_dir(job_id), "scene.orbx")
        _write(os.path.join(self.job_dir(job_id), "job.json"), {
            "name": name, "orbx": orbx, "output": output, "fmt": fmt,
            "samples": samples, "times": times, "frames": frames,
            "ready": False, "added": time.time()})
        q = self.queue()
        q["order"].append(job_id)
        self._save_queue(q)
        return job_id, orbx

    def job(self, job_id):
        return _read(os.path.join(self.job_dir(job_id), "job.json"), {}) or {}

    def state(self, job_id):
        st = _read(os.path.join(self.job_dir(job_id), "state.json"))
        if st:
            return st
        return {"state": "waiting" if self.job(job_id).get("ready") else "packing",
                "frame": 0, "frames": len(self.job(job_id).get("times") or []) or 1}

    def jobs(self):
        """[(id, job, state)] in queue order."""
        return [(i, self.job(i), self.state(i)) for i in self.queue()["order"]]

    def mark_ready(self, export_report):
        """A job whose scene the live service has packed (out/export.json
        names it) can render. Returns whether one became ready."""
        path = (export_report or {}).get("path")
        if not path:
            return False
        for job_id in self.queue()["order"]:
            job = self.job(job_id)
            if not job.get("ready") and os.path.abspath(job.get("orbx", "")) == os.path.abspath(path):
                job["ready"] = True
                _write(os.path.join(self.job_dir(job_id), "job.json"), job)
                return True
        return False

    def move(self, job_id, step):
        """Moves a job step places up (-1) or down (+1) the queue."""
        q = self.queue()
        if job_id not in q["order"]:
            return False
        i = q["order"].index(job_id)
        j = max(0, min(len(q["order"]) - 1, i + step))
        q["order"].insert(j, q["order"].pop(i))
        self._save_queue(q)
        return i != j

    def remove(self, job_id):
        """Takes a job off the queue; one that renders is asked to stop
        first, and its folder stays until the batch Octane lets go."""
        q = self.queue()
        if job_id in q["order"]:
            q["order"].remove(job_id)
            self._save_queue(q)
        if self.state(job_id).get("state") == "rendering":
            with open(os.path.join(self.job_dir(job_id), "stop"), "w") as f:
                f.write("1")
        else:
            shutil.rmtree(self.job_dir(job_id), ignore_errors=True)

    def stop(self, job_id):
        if self.state(job_id).get("state") == "rendering":
            with open(os.path.join(self.job_dir(job_id), "stop"), "w") as f:
                f.write("1")

    def again(self, job_id):
        """A finished, failed or stopped job waits to render again."""
        try:
            os.remove(os.path.join(self.job_dir(job_id), "state.json"))
        except OSError:
            pass

    def clear_finished(self):
        for job_id, _job, st in self.jobs():
            if st.get("state") in FINISHED:
                self.remove(job_id)

    def pause(self, paused):
        q = self.queue()
        q["paused"] = bool(paused)
        self._save_queue(q)

    # -- the batch Octane --------------------------------------------------

    def worker(self):
        return _read(os.path.join(self.dir, "worker.json"), {}) or {}

    def worker_alive(self, now=None):
        now = time.time() if now is None else now
        return now - float(self.worker().get("alive") or 0) < ALIVE

    def quit_worker(self):
        with open(os.path.join(self.dir, "quit"), "w") as f:
            f.write("1")

    # -- for the panel -----------------------------------------------------

    def lines(self):
        """One status line per job: position, name, state."""
        out = []
        for n, (job_id, job, st) in enumerate(self.jobs(), 1):
            s = st.get("state", "waiting")
            if s == "rendering":
                s = "rendering %d/%d" % (min(st.get("frame", 0) + 1, st.get("frames", 1)), st.get("frames", 1))
            elif s == "failed" and st.get("message"):
                s = "failed: " + st["message"]
            out.append("%d. %s: %s" % (n, job.get("name") or job_id, s))
        return out

    def names(self):
        return ["%d. %s" % (n, job.get("name") or job_id)
                for n, (job_id, job, _st) in enumerate(self.jobs(), 1)]
