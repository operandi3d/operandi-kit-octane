# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Operandi's render passes in one ORBX, one frame per pass, for a render
farm that renders animations.

Every pass is activated once and the scene goes to Octane as the live link
would send it: only what the pass changes. The service keeps a copy of each
state (`passsnap`) and packs them into one scene (`export` with passes):
what is the same in every pass is stored once, what differs hangs on Octane
switches. Each pass group has one selector with an entry per pass, and the
selectors are keyed so that frame 0 shows the first pass, frame 1 the
second, and so on. With several groups every combination is a frame."""
import contextlib
import csv
import io
import itertools
import os
import tempfile

MAX_FRAMES = 1000        # more is a slip in the groups, not a wish

NO_PASSES = "This scene has no render passes: make some in Render > Render Passes"


SERVICE = "0.8.52"       # the first that has a selector per group


NO_CAMERA = "The scene has no camera: a farm renders through the render camera"


class PassError(ValueError):
    """Something about the passes the user can put right."""


def parse_csv(text):
    """(group name, [pass names], [channels]) from Operandi's pass CSV."""
    rows = [r for r in csv.reader(io.StringIO(text.lstrip("\ufeff"))) if r]
    name = rows[0][1] if rows and rows[0][0].startswith("#") and len(rows[0]) > 1 else ""
    header = next((r for r in rows if r[0] == "channel"), [])
    channels = [r[0] for r in rows if r is not header and not r[0].startswith("#")]
    return name, header[2:], channels


def read_groups(host, names=()):
    """[{name, passes, channels}] of the named groups, or of the pass table's current
    one. `host` runs a command line (operandi.run). Operandi has no query for
    its passes; its CSV export names them."""
    out = []
    folder = tempfile.mkdtemp(prefix="operandi-passes-")
    path = os.path.join(folder, "passes.csv")
    try:
        for name in names or (None,):
            line = "operandi.passGroup.exportCsv path:{%s}" % path
            if name is not None:
                line += " group:{%s}" % name
            host(line)
            with open(path, encoding="utf-8") as f:
                found, passes, channels = parse_csv(f.read())
            out.append({"name": found or name or "Passes", "passes": passes, "channels": channels})
    finally:
        for leftover in os.listdir(folder):
            os.remove(os.path.join(folder, leftover))
        os.rmdir(folder)
    return out


def plan(groups, only=()):
    """The frames: [{label, picks: [index into each group's passes]}], every
    combination of the groups' passes, the last group changing fastest.
    `only`: pass names to keep (all of a group none of them is in)."""
    if not groups:
        raise PassError(NO_PASSES)
    only = [n for n in only if n]
    known = {n for g in groups for n in g["passes"]}
    for n in only:
        if n not in known:
            raise PassError("No pass called %s in %s" % (n, ", ".join(g["name"] for g in groups)))
    kept = []
    for g in groups:
        twice = sorted({n for n in g["passes"] if g["passes"].count(n) > 1})
        if twice:
            raise PassError("%s has several passes called %s: Make Pass Names Unique first"
                            % (g["name"], twice[0]))
        passes = [n for n in g["passes"] if n in only] or g["passes"]
        if not passes:
            raise PassError("%s has no passes" % g["name"])
        kept.append(dict(g, passes=passes))
    count = 1
    for g in kept:
        count *= len(g["passes"])
    if count > MAX_FRAMES:
        raise PassError("%d combinations are too many (at most %d)" % (count, MAX_FRAMES))
    frames = [{"label": " + ".join(g["passes"][i] for g, i in zip(kept, picks)), "picks": list(picks)}
              for picks in itertools.product(*(range(len(g["passes"])) for g in kept))]
    return kept, frames


def visible_ids(groups):
    """Ids of the items whose Visible channel a pass group holds."""
    out = set()
    for g in groups:
        for channel in g.get("channels") or ():
            item, _, name = channel.partition(":")
            if name == "visible" and item.isdigit():
                out.add(int(item))
    return out


def hidden_items(items, held):
    """Ids of the items a pass hides: Visible is No on one of `held`, or No
    (Hide Children) on one above. `items`: operandi.scene_info's. Operandi's
    renders ignore Visible (it is for the 3D view), but an item whose Visible
    is in a pass group is there to be shown and hidden by the passes."""
    by_id = {i["id"]: i for i in items}
    out = set()
    for i in items:
        if i["id"] in held and str(i.get("display_visible")).startswith("No"):
            out.add(i["id"])
            continue
        above, seen = by_id.get(i.get("parent")), set()
        while above is not None and above["id"] not in seen:
            seen.add(above["id"])
            if above["id"] in held and above.get("display_visible") == "No (Hide Children)":
                out.add(i["id"])
                break
            above = by_id.get(above.get("parent"))
    return out


class PassScene:
    """The scene with what the active passes hide taken out."""

    def __init__(self, scene):
        self.scene = scene
        self.hidden = set()

    def __getattr__(self, name):
        return getattr(self.scene, name)

    def snapshot(self, *args, **options):
        snap = self.scene.snapshot(*args, **options)
        if self.hidden:
            for m in snap.get("meshes") or []:
                if m["id"] in self.hidden:
                    m["visible"] = False
            if "lights" in snap:
                snap["lights"] = [light for light in snap["lights"] if light.get("id") not in self.hidden]
        return snap


def activate_line(group, name):
    return "operandi.pass.activate group:{%s} pass:{%s}" % (group, name)


class Activated:
    """Switches the scene through its passes and puts it back as it was:
    all of it is one undo step, undone at the end."""

    def __init__(self, operandi, groups):
        self.operandi, self.groups = operandi, groups
        self.now = [None] * len(groups)
        self.held = visible_ids(groups)

    def __enter__(self):
        self.mark = self.operandi.history()["mark"]
        self.block = self.operandi.undo_group("Export Passes")
        self.block.__enter__()
        return self

    def switch(self, frame):
        """Activates the frame's passes; the ids of the items they hide."""
        for g, (group, pick) in enumerate(zip(self.groups, frame["picks"])):
            if self.now[g] != pick:
                self.operandi.run(activate_line(group["name"], group["passes"][pick]))
                self.now[g] = pick
        if not self.held:
            return set()
        return hidden_items(self.operandi.scene_info()["items"], self.held)

    def __exit__(self, *error):
        self.block.__exit__(None, None, None)
        if self.operandi.history()["mark"] != self.mark:
            self.operandi.undo()
        return False


def shown_sometimes(snaps):
    """Ids (text) of the meshes some of the snapshots show and others don't."""
    shown = [{str(m["id"]) for m in s.get("meshes") or [] if m.get("visible", True)} for s in snaps]
    return set.union(*shown) - set.intersection(*shown) if shown else set()


class Collector:
    """The ops of one export. `switch(frame)` puts a frame's passes into the
    scene and answers what they hide; whoever made this puts the scene back afterwards."""

    def __init__(self, link, groups, frames, switch):
        self.link, self.groups, self.frames, self.switch = link, groups, frames, switch

    def ops(self, path, targets=False, optimize=True):
        link, sync = self.link, self.link.sync
        with farm_picture(link) as (out, keyed):
            files = {}
            snaps = []
            for frame in self.frames:
                link.scene.hidden = self.switch(frame) or set()
                snaps.append(link.scene.snapshot(matrices="none") if link.scatter_rows.supported
                             else link.scene.snapshot())
            if not snaps[0].get("camera"):
                raise PassError(NO_CAMERA)
            # a mesh only some passes show sits behind a switch, so the
            # geometry group stays the same node in every pass
            sync.set_keyed_vis(keyed | shown_sometimes(snaps))
            out.append({"op": "passclear"})
            for i, frame in enumerate(self.frames):
                link.scene.hidden = self.switch(frame) or set()
                out += sync.collect(link.prepare(link.scatter_rows.read(link.scene)))
                out.append({"op": "passsnap", "index": i + 1, "name": frame["label"]})
                if optimize:
                    files.update(sync.compact_meshes())     # a pass may bring other shapes
            fps = float((snaps[0].get("time") or {}).get("fps") or 24.0)
            out.append({"op": "export", "path": path, "optimize": bool(optimize), "fps": fps,
                        "compact": files or None,
                        "passes": True, "passKeys": True, "passTargets": bool(targets),
                        "passGroups": [{"name": g["name"], "passes": g["passes"]} for g in self.groups],
                        "passPicks": [[k + 1 for k in f["picks"]] for f in self.frames]})
            return out


@contextlib.contextmanager
def farm_picture(link):
    """The live link set to a farm's picture, the render camera in the
    render's own size, while an export collects its states; as it was
    afterwards. Gives (the ops to start with, the keyed meshes)."""
    sync = link.sync
    kept = (link.follow, link.anim_live, getattr(link, "eye", None))
    scene = link.scene
    scale, full = sync.scale, sync.full_size
    keyed = set(sync.keyed_vis)
    link.follow, link.anim_live, link.eye = False, False, None
    link.scene = PassScene(scene)
    sync.scale, sync.full_size = 1.0, True
    try:
        out = []
        boot = (link.exchange.status() or {}).get("boot")
        if boot is not None and boot != link.boot:
            sync.forget()           # another Octane: it has nothing yet
            link.boot = boot
        if link.baked is not None:
            out.append({"op": "animate"})
            link.baked = None
        yield out, keyed
    finally:
        link.follow, link.anim_live, link.eye = kept
        link.scene = scene
        sync.scale, sync.full_size = scale, full
        sync.set_keyed_vis(keyed)
        # the live link starts over from the open scene
        link.full, link.last_time, link.bakes, link.edited = None, None, 0, None
        link.refresh()


def table(frames):
    """What each frame shows, for the panel and the log."""
    return ["frame %d: %s" % (i, f["label"]) for i, f in enumerate(frames)]


def _size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def report_lines(report):
    """The service's out/export.json in words: what went wrong first."""
    out = []
    passes = report.get("passes") or {}
    for text in passes.get("unswitched") or []:
        out.append("NOT in the passes, " + text)
    if passes and not passes.get("keyed"):
        out.append("the pass selectors couldn't be keyed: every frame shows the first pass")
    for text in (report.get("compact") or {}).get("kept") or []:
        out.append("stored as OBJ, " + text)
    shots = report.get("shots") or {}
    for text in list(shots.get("unlinked") or []) + list(shots.get("failed") or []):
        out.append("NOT in the shots, " + text)
    missing = (report.get("missing") or {}).get("textures") or 0
    if missing:
        out.append("%d textures not found" % missing)
    if not (report.get("verify") or {}).get("ok", True):
        out.append("the written file doesn't open again: %s" % (report["verify"].get("error") or "files missing"))
    size = report.get("size")
    if size and shots:
        out.append("%.1f MB, %d render targets" % (size / 1e6, len(shots.get("targets") or [])))
    elif size:
        out.append("%.1f MB, %d passes, %d switches" % (size / 1e6, len(passes.get("names") or []),
                                                        passes.get("switches") or 0))
    files = sorted(((_size(a), os.path.basename(a)) for a in report.get("assets") or [] if a), reverse=True)
    if files and files[0][0]:
        out.append("largest files: " + ", ".join("%s %.1f MB" % (n, s / 1e6) for s, n in files[:3]))
    return out

