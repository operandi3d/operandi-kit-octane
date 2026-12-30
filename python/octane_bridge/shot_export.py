# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Shots of Operandi's shot list in one ORBX, a render target per shot.

Which shots: the ones ticked in the Shots panel, or the ones named. Each is
entered once, so its camera, frames, passes and actions are Operandi's own
doing; its state goes to Octane as the live link would send it (`passsnap`)
with its frames sampled into an animation file. The service then packs the
states into one scene (`export` with shots): what is the same in several
shots is stored once, and every render target has the shot's own frame
numbers. A shot that picks several passes in a group gives a render target
per combination, as Render Marked gives a picture."""
import csv
import io
import itertools
import os
import tempfile

from . import timeline
from .pass_export import NO_CAMERA, PassError, activate_line, farm_picture, hidden_items, visible_ids

SERVICE = "0.8.53"       # the first that packs shots
MAX_TARGETS = 500        # more is a slip in the list, not a wish
NO_SHOTS = "This scene has no shots: make some in Render > Shots"

FIXED = ("code", "name", "frames", "camera", "status", "note", "render")
ACTION = "action:"
NO = ("no", "false", "0", "off", "")


def read_list(host):
    """(columns, [{column: cell}]) of Operandi's shot list, which it has no
    query for: its CSV export."""
    folder = tempfile.mkdtemp(prefix="operandi-shots-")
    path = os.path.join(folder, "shots.csv")
    try:
        host("operandi.shot.exportCsv path:{%s}" % path)
        with open(path, encoding="utf-8", newline="") as f:
            rows = [r for r in csv.reader(io.StringIO(f.read().lstrip("\ufeff"))) if r]
    finally:
        if os.path.exists(path):
            os.remove(path)
        os.rmdir(folder)
    head = rows[0] if rows else []
    return head, [dict(zip(head, r)) for r in rows[1:]]


def chosen(rows, codes=()):
    """The rows named by code, in the list's order; the ticked ones when
    none is named."""
    if not rows:
        raise PassError(NO_SHOTS)
    if codes:
        known = {r["code"].lower() for r in rows}
        for c in codes:
            if c.lower() not in known:
                raise PassError("No shot %s in the list" % c)
        wanted = {c.lower() for c in codes}
        return [r for r in rows if r["code"].lower() in wanted]
    picked = [r for r in rows if r.get("render", "yes").strip().lower() not in NO]
    if not picked:
        raise PassError("No shot is ticked in Render > Shots")
    return picked


def pass_columns(head, is_group):
    """The columns that are pass groups. A free column of an imported list
    looks the same: is_group(name) tells."""
    return [h for h in head if h not in FIXED and not h.startswith(ACTION) and is_group(h)]


def plan(rows, columns):
    """[{name, code, passes: [(group, pass)]}], one per render target. The
    passes are the picks of the groups the shot has several in: entering the
    shot activates the others."""
    out, seen = [], {}
    for r in rows:
        picks = [(g, [p for p in r.get(g, "").split("|") if p]) for g in columns]
        several = [(g, p) for g, p in picks if len(p) > 1]
        for combo in itertools.product(*([(g, name) for name in names] for g, names in several)):
            by_group = dict(combo)
            names = [by_group.get(g) or (p[0] if p else "") for g, p in picks]
            name = "_".join([r["code"]] + [n for n in names if n])
            if name in seen:
                raise PassError("Two render targets would be called %s: give the shots codes of their own" % name)
            seen[name] = True
            out.append({"name": name, "code": r["code"], "title": r.get("name", ""), "passes": list(combo)})
            if len(out) > MAX_TARGETS:
                raise PassError("More than %d render targets: tick fewer shots" % MAX_TARGETS)
    return out


def enter_lines(target):
    return ["operandi.shot.enter shot:{%s}" % target["code"]] + [activate_line(g, p) for g, p in target["passes"]]


class Entered:
    """Enters one shot after the other, each from the scene as it is now: a
    group a shot leaves "(as is)" shows its own pass, not the last shot's.
    Entering is one undo step, undone again."""

    def __init__(self, operandi, groups):
        self.operandi, self.held = operandi, visible_ids(groups)
        self.block = None

    def __enter__(self):
        return self

    def switch(self, target):
        """Enters the target's shot; the ids of the items its passes hide."""
        self.back()
        self.time = self.operandi.scene_snapshot([]).get("time", {}).get("current")
        self.mark = self.operandi.history()["mark"]
        self.block = self.operandi.undo_group("Export Shots")
        self.block.__enter__()
        for line in enter_lines(target):
            self.operandi.run(line)
        return hidden_items(self.operandi.scene_info()["items"], self.held) if self.held else set()

    def back(self):
        if self.block is None:
            return
        block, self.block = self.block, None
        block.__exit__(None, None, None)
        if self.operandi.history()["mark"] != self.mark:
            self.operandi.undo()
        if self.time is not None:       # an undo leaves the time where it is
            self.operandi.run("operandi.time.set time:%r" % self.time)

    def __exit__(self, *error):
        self.back()
        return False


def ops(link, targets, switch, path, optimize=True, progress=None):
    """The batch of one export; each target gets its `frames` (first, last).
    `switch(target)` enters a target's shot and answers what it hides."""
    sync = link.sync
    with farm_picture(link) as (out, _keyed):
        out.append({"op": "passclear"})
        files, fps = {}, 24.0
        for i, target in enumerate(targets):
            link.scene.hidden = switch(target) or set()
            snap = link.scene.snapshot()
            if not snap.get("camera"):
                raise PassError(NO_CAMERA)
            now = snap.get("time") or {}
            fps = float(now.get("fps") or 24.0)
            times = timeline.frame_times(now)
            target["frames"] = (timeline.frame_key(times[0], fps), timeline.frame_key(times[-1], fps))
            anim, _ = timeline.sample(link.scene, times, link.exchange,
                                      lights=link.sync.light_items)
            # visibility that changes within the shot needs its switch
            sync.set_keyed_vis(set((anim.get("visibility") or {}).get("obj") or {}))
            out += sync.collect(link.prepare(link.scatter_rows.read(link.scene)))
            snapped = {"op": "passsnap", "index": i + 1, "name": target["name"]}
            if timeline.is_animated(anim):
                snapped["animation"] = timeline.write(link.exchange, anim, "shot-%d.json" % (i + 1))
            out.append(snapped)
            if optimize:
                files.update(sync.compact_meshes(anim))
            if progress:
                progress(i + 1, len(targets))
        out.append({"op": "export", "path": path, "optimize": bool(optimize), "fps": fps,
                    "compact": files or None, "passes": True, "shots": True})
        return out


def frames_text(target):
    first, last = target["frames"]
    return "frame %d" % first if first == last else "frames %d-%d" % (first, last)


def table(targets):
    """What each render target is, for the panel and the log."""
    return ["%s: %s%s" % (t["name"], frames_text(t), ", " + t["title"] if t["title"] else "") for t in targets]


def write_table(path, targets, fps):
    """The list beside the ORBX: which frames of which render target to order."""
    name = os.path.splitext(path)[0] + "_shots.txt"
    with open(name, "w", encoding="utf-8") as f:
        f.write("# %s\n# %g frames per second\n# render target\tfirst frame\tlast frame\tshot\n"
                % (os.path.basename(path), fps))
        for t in targets:
            f.write("%s\t%d\t%d\t%s\n" % (t["name"], t["frames"][0], t["frames"][1], t["title"] or t["code"]))
    return name
