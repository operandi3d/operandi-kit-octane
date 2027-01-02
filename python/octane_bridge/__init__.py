# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane Live Bridge, the kit (kit API 2): Operandi's half of the bridge.

Operandi imports this module when the kit is turned on and calls
start(kit); each [[python.command]] in kit.toml calls the function of the same
name here, on Operandi's turn. The live link is a timer (operandi.every)
that reads operandi.scene_snapshot() and writes batches to the bridge
folder the Octane service reads (PROTOCOL.md).
"""
import os
import sys
import time


def _forget_old_modules():
    """Operandi reloads only this module when the kit is updated while it
    runs; the modules it imports stayed the old version's (#33: 0.5.4 with
    an older compositor.py had no live link, and the old picture stayed)."""
    for name in [n for n in sys.modules if n.startswith(__name__ + ".")]:
        old = sys.modules.pop(name)
        # `from . import x` takes the package's attribute before it imports
        if globals().get(name.rpartition(".")[2]) is old:
            del globals()[name.rpartition(".")[2]]


_forget_old_modules()

from . import comp_masks, comp_menu, comp_time, compositor, light_link, light_settings, ocio
from . import proxies, snapshots
from .exchange import Exchange, default_dir
from .live import Live
from .sync import Sync

__all__ = ["Exchange", "Live", "Sync", "default_dir"]

# Seconds between the timer's ticks, the fastest Operandi runs one. Each
# looks at the view's camera; every SCENE_EVERY seconds it does everything
# else too (moves, the scene, comps, the view's info file).
TICK = 0.05
SCENE_EVERY = 0.1
# A live timer whose ticks stopped coming for this long is replaced
# (Leo, 2026-12-10: after an error Octane stopped following until he
# reconnected). Again at most every RESTART_AGAIN seconds.
STALL = 5.0
RESTART_AGAIN = 30.0
LOG_NAME = "kit.log"      # in the bridge folder, next to the service's journal
LOG_MAX = 1 << 20         # bytes; the older half goes to kit.log.1

_kit = None
_live = None
_timer = None
_job = None         # a RenderJob while an animation renders
_selftest = None    # (gen, sent at) while a self test waits for Octane
_catalog_wait = None  # (gen, sent at) while the node catalog is asked for
_last_tick = 0.0    # time.time() of the last tick that ran
_scene_due = [0.0]  # time.monotonic() from which a tick does everything again
_restarted = 0.0    # when the watchdog last replaced the timer
_watchdog = None    # the watchdog thread while the live link is on
_timer_lock = __import__("threading").Lock()    # stop() against the watchdog


def _log(text):
    """One line in the bridge folder's kit.log. Must never break the caller."""
    import os
    import time
    try:
        root = _live.exchange.root if _live is not None else default_dir()
        path = os.path.join(root, LOG_NAME)
        if os.path.exists(path) and os.path.getsize(path) > LOG_MAX:
            os.replace(path, path + ".1")
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
        with open(path, "a", encoding="utf-8") as f:
            for line in str(text).rstrip().splitlines() or [""]:
                f.write("%s %s\n" % (stamp, line))
    except Exception:
        pass


class _Scene:
    """The scene as the live link reads it, through the operandi module."""

    def snapshot(self, geometry=None, time=None, lxo=False, transforms=False, matrices=None):
        import operandi
        if matrices is not None:
            # TypeError from an Operandi without matrices=: Live asks for all
            return operandi.scene_snapshot(geometry, matrices=matrices)
        if transforms:
            # TypeError from an Operandi without it: Live turns Send Moves off
            return operandi.scene_snapshot(transforms=True)
        if lxo:
            # records an LXO import kept (an Operandi before them: no lxo=)
            try:
                return operandi.scene_snapshot(geometry, lxo=True)
            except TypeError:
                return {}
        if time is None:
            return operandi.scene_snapshot(geometry)
        return operandi.scene_snapshot(geometry, time=time)

    def proxy_keys(self, frames):
        """What moves on the inputs of ORBX proxies (timeline.sample)."""
        return _proxy_keys(frames)

    def view_camera(self):
        import operandi
        ask = getattr(operandi, "view_camera", None)
        return ask() if ask is not None else None


def _status_text():
    if _frames is not None:
        return "Octane: " + _frames.note
    if _job is not None:
        return "Octane: " + _job.note
    if _timer is None:
        return "Live link off"
    text = "Live link on"
    if _live is not None:
        text += ", %d batches sent" % _live.batches
        if not _live.exchange.service_alive():
            text += "; the Octane service isn't running"
        elif _live.note:
            text += "; " + _live.note
        missing = _live.sync.textures.note()
        if missing:
            text += "; " + missing
        if _live.sync.proxy_note:
            text += "; " + _live.sync.proxy_note
        if _live.sync.dome_note:
            text += "; " + _live.sync.dome_note
        if _live.sync.link_note:
            text += "; " + _live.sync.link_note
    return text


def _show_status():
    """The kit panel's status line ([[panel]] live in kit.toml). Older
    Operandi builds have no kit panels; the bridge works without it."""
    import operandi
    panel_set = getattr(operandi, "panel_set", None)
    if panel_set is None:
        return
    try:
        panel_set("octane_bridge.live", "status", _status_text())
    except Exception:   # a status line must never break the kit
        pass


def _flag(value):
    return str(value).lower() in ("1", "true", "on", "yes")


def _need_live():
    if _live is None:
        _start_link()
    return _live


def _shared_view():
    """Whether kit.toml's render view shows Octane's shared frame."""
    import re
    from .octane_app import KIT_ROOT
    try:
        with open(os.path.join(KIT_ROOT, "kit.toml"), encoding="utf-8") as f:
            return re.search(r'^shared\s*=', f.read(), re.M) is not None
    except OSError:
        return False


def _start_link():
    global _live
    # The render camera by default (Leo, 2026-12-02): what renders is what
    # the scene sets as its render camera, not the 3D view.
    _live = Live(_Scene(), follow=False)
    _live.sync.shared_view = _shared_view()


_host_beat = None


def _beat_host():
    """Tells a headless Octane that Operandi still runs (octane_app.beat_host),
    until Operandi quits (a daemon thread). Must never raise."""
    import time
    from . import exchange, octane_app
    while True:
        try:
            root = _live.exchange.root if _live is not None else exchange.default_dir()
            octane_app.beat_host(root)
        except Exception:
            pass
        time.sleep(octane_app.HOST_EVERY)


def _start_host_beat():
    global _host_beat
    import threading
    if _host_beat is None or not _host_beat.is_alive():
        _host_beat = threading.Thread(target=_beat_host, name="octane-kit-host", daemon=True)
        _host_beat.start()


def start(kit):
    global _kit, _idle_timer, _frames, _view
    _kit = kit
    if _view is not None:       # turned off meanwhile: Operandi ended the view
        _view.link.eye = _view = None
    if _frames is not None:     # turned off while it rendered: Operandi ended the frame
        _frames.link.exchange.release()
        _frames = None
    _start_host_beat()
    _hear_settings()
    _hear_proxies()
    try:
        _octane_program()       # the Octane Program of the last session
    except Exception:
        _log("octane program:\n" + _traceback())
    _show_idle()
    _show_status()
    # the Compositor view's file is of the last session until the comps of
    # the scene now open are read (Leo, 2026-12-15: a new scene showed the
    # last comp until it was clicked); with the live link off a slow timer
    # keeps it with the scene
    _idle_comps()
    try:
        import operandi
        if _idle_timer is not None:
            _idle_timer.stop()      # a kit reload: the module and its timer stay
        _idle_timer = operandi.every(IDLE_EVERY, _idle_comps, "Octane Compositor",
                                     kit=kit.id if kit else "octane_bridge")
    except Exception:
        _log("compositor timer:\n" + _traceback())


# Seconds between looks at the open scene's comps while the live link is off.
IDLE_EVERY = 1.0
_idle_timer = None


def _idle_comps():
    """The Compositor view follows the scene that is open while the live
    tick doesn't run (its own tick does it then). Must never raise."""
    if _timer is not None:
        return
    try:
        _load_comps()
        _write_comp_stack()
        _write_view()
    except Exception:
        _log("compositor while idle:\n" + _traceback())


def stop():
    global _timer, _view
    if _view is not None:
        view, _view = _view, None
        view.end("The live link was turned off")
    with _timer_lock:
        timer, _timer = _timer, None
    if timer is not None:
        timer.stop()
        _log("live link off")
    _show_idle()


def _start_timer():
    """The live timer, and the watchdog that replaces it when its ticks
    stop coming (a job Operandi lost: the timer then waits forever)."""
    global _timer, _last_tick, _watchdog
    import operandi
    import threading
    import time
    _last_tick = time.time()
    _timer = operandi.every(TICK, _tick, "Octane Sync",
                            kit=_kit.id if _kit else "octane_bridge")
    if _watchdog is None or not _watchdog.is_alive():
        _watchdog = threading.Thread(target=_watch, name="octane-kit-watchdog", daemon=True)
        _watchdog.start()


def _watch():
    import time
    while _timer is not None:
        time.sleep(1.0)
        try:
            _check_timer(time.time())
        except Exception:
            _log("watchdog failed:\n" + _traceback())


def _check_timer(now):
    """Replaces a live timer whose last tick is more than STALL seconds
    old; returns whether it did. Runs on the watchdog thread: every() and
    a timer's stop() may be called from any thread."""
    global _timer, _restarted, _last_tick
    import operandi
    with _timer_lock:
        old = _timer
        if old is None or now - _last_tick < STALL or now - _restarted < RESTART_AGAIN:
            return False
        stalled = now - _last_tick
        _restarted = _last_tick = now
        _timer = operandi.every(TICK, _tick, "Octane Sync",
                                kit=_kit.id if _kit else "octane_bridge")
    old.stop()      # a tick of it that still comes runs nothing
    _log("no live tick for %.1f s: the timer was replaced" % stalled)
    return True


def _show_idle():
    """The render view's picture goes black with a play symbol: Octane's
    frame no longer follows the scene. Must never break the caller."""
    try:
        from . import viewtools
        root = _live.exchange.root if _live is not None else default_dir()
        viewtools.write_display(root, False, _live.exchange.status() if _live is not None else None)
        if _live is None:
            # no link yet, so _write_view writes nothing: the last session's
            # state (live, meshes, passes) would stay beside the picture
            viewtools.write_passes(root, [], "Beauty")
            viewtools.write_view(root, None, {
                "click": "octane_bridge.live on:true", "live": False, "anim": False,
                "frameCurrent": False, "follow": False, "pass": "Beauty"}, alive=False, idle=viewtools.LINK_OFF)
    except Exception:
        _log("idle picture:\n" + _traceback())


def _panel_follow():
    """The panel's Follow View check, or None (no panels in this build)."""
    import operandi
    panel_get = getattr(operandi, "panel_get", None)
    if panel_get is None:
        return None
    try:
        value = panel_get("octane_bridge.live", "follow")
    except Exception:
        return None
    return value if isinstance(value, bool) else None


def _tick():
    global _last_tick
    import time
    _last_tick = time.time()
    try:
        _tick_once()
    except BaseException as e:      # never lose the timer to one tick
        _log("tick failed:\n" + _traceback())
        if isinstance(e, KeyboardInterrupt):
            raise


def _traceback():
    import traceback
    return traceback.format_exc()


def _tick_once():
    global _job
    import time
    if _frames is not None:
        if _view is not None:
            _view.interrupted()
        return              # Octane has a render's scene, not the open one
    _tell_packed()
    if _view is not None:
        if _view.over:
            _end_view()
            return
        _view.before()
    now = time.monotonic()
    if _job is None and now < _scene_due[0]:
        try:
            _live.follow_camera()
            if _view is not None:
                _view.after()
            _compare_tick()
        except Exception:       # the next whole tick says what is wrong
            _scene_due[0] = 0.0
        return
    # a little early rather than a whole tick late
    _scene_due[0] = now + SCENE_EVERY - TICK / 4
    if _job is not None:
        try:
            running = _job.tick()
        except Exception as e:
            _job.stop(str(e))
            running = False
        if not running:
            print("Octane: " + _job.note)
            _show_status()
            _job = None
            _comp_sent[0] = None    # the job sent the comps frame by frame
        elif _job.index >= 0:
            _show_status()
        return
    try:
        if _selftest is not None:
            _selftest_result()
        if _catalog_wait is not None:
            _catalog_result()
        if _proxy_wait:
            _proxy_result()
        if _proxy_saves:
            _proxy_saved()
        _follow_proxies(_live)
        follow = _panel_follow()
        if follow is not None:
            _live.follow = follow
        _follow_item_tags(_live)    # first: a new scene's lights with their own values
        _live.tick()
        _follow_settings(_live)
        _live.exchange.send(_color_ops(_live))
        if _view is not None:
            _view.after()
        _follow_comp_undo()
        resets = _live.sync.resets
        if _comps and resets != _comp_resets[0]:
            # a reset (a render job's end, another Octane) removed the comps
            _comp_sent[0] = None
        _comp_resets[0] = resets
        if _comps and (_comp_sent[0] is None or comp_time.timed(_comps) or _following(_comps)):
            _send_comps(_live, quiet=True)
        if _comps is not None:
            _write_comp_stack()
        _write_view()
    except Exception as e:          # keep the timer; say what went wrong once
        msg = "Octane: %s" % e
        if _live is not None and _live.note != msg:
            _live.note = msg
            print(msg)
            _log(msg + "\n" + _traceback())
            _show_status()


# -- commands (kit.toml [[python.command]]) -----------------------------------------

def _link_on(link):
    global _since_gen
    _load_settings(link)
    _since_gen = link.resend() or link.exchange.gen
    _comp_sent[0] = None
    # the pass shown before is given back once the comps went over;
    # a kit reload keeps the module, so here and not at import
    _display_restored[0] = False
    _send_comps(link)
    _load_light_values(link)
    _load_link_masks(link)
    _load_proxies(link)
    _load_blur(link)
    _start_timer()
    _log("live link on")


def live(on="true"):
    import operandi
    link = _need_live()
    if str(on).lower() == "toggle":
        on = "false" if _timer is not None else "true"
    if _flag(on):
        if _timer is None:
            _move_old_settings(link)
            _link_on(link)
            askLaunch()
        elif _view is not None:
            _view.started_link = False      # stays on when the view closes
        print("Octane: live link on, bridge folder %s" % link.exchange.root)
    else:
        stop()
        print("Octane: live link off")
    _show_status()
    _write_view()


def moves(on="toggle"):
    """Send Moves at Once: on, every tick (0.1 s) asks Operandi only where
    the camera, the lights and the meshes are and sends what moved, between
    the full snapshots; off, moves wait for the next full snapshot."""
    link = _need_live()
    link.instant = (not link.instant) if str(on).lower() == "toggle" else _flag(on)
    print("Octane: moves are sent %s" % ("at once" if link.instant else "with the scene"))
    _show_status()
    _write_view()


def sync():
    gen = _need_live().resend()
    _comp_sent[0] = None
    _send_comps(_live)
    print("Octane: sent the whole scene (batch %s)" % gen)
    _show_status()


def render(action="restart"):
    """action: pause, resume, restart, or toggle (pause or resume)."""
    link = _need_live()
    askLaunch()
    if action == "toggle":
        action = "resume" if (link.exchange.status() or {}).get("paused") else "pause"
    if action not in ("pause", "resume", "restart"):
        import operandi
        raise operandi.CommandError("action: pause, resume, restart or toggle")
    link.send({"op": "render", "action": action})


def camera(source="view"):
    """source:view renders through the 3D view and follows it while you
    navigate; source:render uses the scene's render camera."""
    import operandi
    if source not in ("view", "render"):
        raise operandi.CommandError("source: view or render")
    link = _need_live()
    link.follow = source == "view"
    panel_set = getattr(operandi, "panel_set", None)
    if panel_set is not None:
        try:
            panel_set("octane_bridge.live", "follow", link.follow)
        except Exception:
            pass
    print("Octane: camera follows the 3D view" if link.follow
          else "Octane: camera is the render camera")


_draw_mask = [False]    # the view's Region drag draws a mask (drawMask)


def drawMask(on="toggle"):
    """While on, a rectangle dragged in the render view's Region mode is a
    mask (Leo, 2026-12-15): the chosen layer gets a new rectangle mask, a
    chosen rectangle or ellipse mask takes it as its new box."""
    _draw_mask[0] = (not _draw_mask[0]) if on == "toggle" else _flag(on)
    print("Octane: %s" % ("drag a rectangle in the render view's Region mode to draw a mask"
                          if _draw_mask[0] else "Region drags set the render region again"))
    _write_view()


def _draw_mask_box(box):
    """A dragged rectangle as a mask of the chosen compositor row."""
    from . import comp_stack
    comps = _load_comps()
    found = comp_stack.find(comps, _comp_view["selected"] or "")
    if found is None:
        import operandi
        raise operandi.CommandError("Choose a layer or a drawn mask in the Octane Compositor first")
    _, layer, child = found
    if child is not None and child.get("src") in ("rect", "ellipse"):
        comp_masks.update_mask(child, box=box)
        what = "%s mask" % child["src"]
    elif child is None:
        mask = comp_masks.new_mask(layer, "rect", box=box)
        _comp_view["selected"] = mask["id"]
        _comp_view["closed"].discard(layer["id"])
        what = "new rectangle mask"
    else:
        import operandi
        raise operandi.CommandError("A Cryptomatte mask or an effect has no box: choose its layer")
    _changed()
    print("Octane: %s %.2f %.2f - %.2f %.2f" % ((what,) + tuple(box)))


_region = [None]    # the render region as last set, None: the whole picture


def region(x0=None, y0=None, x1=None, y1=None):
    """The render region in fractions of the picture from its top left
    (the Octane Render view drags it); no values renders all of it. With
    Draw Mask on, a dragged rectangle is a mask instead."""
    if _draw_mask[0]:
        if None not in (x0, y0, x1, y1):
            _draw_mask_box([float(x0), float(y0), float(x1), float(y1)])
        return
    if None in (x0, y0, x1, y1):
        _region[0] = None
        _need_live().send({"op": "region"})
        print("Octane: whole picture")
        return
    r = [float(x0), float(y0), float(x1), float(y1)]
    _region[0] = r
    _need_live().send({"op": "region", "rel": r})
    print("Octane: region %.2f %.2f - %.2f %.2f" % tuple(r))


def export(path, optimize="true", animation="false"):
    """Packs the scene in Octane as an ORBX at path; animation:true samples
    the scene's time range into it (moving items, camera, lights, bending
    meshes, Replicators)."""
    import os
    from . import timeline as anim_mod
    _solo_refuses("export")
    _view_refuses("export")
    link = _need_live()
    op = {"op": "export", "path": os.path.abspath(os.path.expanduser(path)),
          "optimize": _flag(optimize)}
    if op["optimize"]:
        op["compact"] = link.sync.compact_meshes() or None
    if _flag(animation):
        snap = link.scene.snapshot()
        times = anim_mod.frame_times(snap.get("time") or {})
        anim, _ = anim_mod.sample(link.scene, times, link.exchange, lights=link.sync.light_items,
                                  camera="always" if link.follow else "varying")
        op["animation"] = anim_mod.write(link.exchange, anim, "export.json")
        if op["optimize"]:
            op["compact"] = link.sync.compact_meshes(anim) or None
        print("Octane: %d frames sampled for the ORBX" % len(times))
        # keyed visibility needs its switches in Octane before the export
        before = link.keyed_vis(anim, snap)
        if before:
            link.exchange.send(before + [op])
            print("Octane: exporting %s (report: out/export.json)" % path)
            return
    link.send(op)
    print("Octane: exporting %s (report: out/export.json)" % path)


_packing = [None, None]      # the pass or shot ORBX Octane is packing, the time it was asked


def _tell_packed():
    """Octane's report of the pass or shot ORBX, once it is there."""
    import json
    from . import pass_export
    path, asked = _packing
    if path is None or _live is None:
        return
    report_file = os.path.join(_live.exchange.out, "export.json")
    try:
        if os.path.getmtime(report_file) < asked:
            return
        with open(report_file, encoding="utf-8") as f:
            report = json.load(f)
    except (OSError, ValueError):
        return
    if report.get("path") != path:
        return
    _packing[0] = None
    print("Octane: packed %s" % path)
    for line in pass_export.report_lines(report):
        print("  " + line)


def exportPasses(path, groups=None, passes=None, targets="false", optimize="true"):
    """Packs the scene's render passes into one ORBX, a frame per pass, for
    a farm that renders animations: what every pass shares is stored once,
    the rest hangs on Octane switches, one selector per pass group. groups:
    pass groups by name, comma separated (the pass table's current one when
    left out); several give every combination of their passes. passes: only
    these, by name. targets:true adds a render target per pass."""
    import operandi
    from . import pass_export, versions
    _solo_refuses("export")
    link = _need_live()
    if _job is not None or _frames is not None:
        raise operandi.CommandError("Octane is rendering: export the passes once it is done")
    if not link.exchange.service_alive():
        askLaunch()
        raise operandi.CommandError("Octane isn't running: it packs the passes")
    old = versions.problem(link.exchange.status(), pass_export.SERVICE)
    if old:
        raise operandi.CommandError(old)
    names = lambda v: [n.strip() for n in str(v or "").split(",") if n.strip()]
    path = os.path.abspath(os.path.expanduser(path))
    if not path.lower().endswith(".orbx"):
        path += ".orbx"
    try:
        held, frames = pass_export.plan(pass_export.read_groups(operandi.run, names(groups)), names(passes))
        with pass_export.Activated(operandi, held) as activated:
            ops = pass_export.Collector(link, held, frames, activated.switch).ops(
                path, _flag(targets), _flag(optimize))
    except pass_export.PassError as e:
        raise operandi.CommandError(str(e))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    _packing[:] = [path, time.time() - 1.0]
    link.exchange.send(ops)
    if _view is not None:
        _view.interrupted()     # Octane's frames are the passes' for a moment
    print("Octane: packing %d passes into %s, one frame each at %g fps (report: out/export.json)"
          % (len(frames), path, ops[-1]["fps"]))
    for line in pass_export.table(frames):
        print("  " + line)


def exportShots(path, shots=None, optimize="true"):
    """Packs shots of the shot list into one ORBX, a render target per shot
    with the shot's camera, frames, passes and actions: what several shots
    share is stored once. shots: codes, comma separated (the ones ticked in
    Render > Shots when left out). A shot with several passes in a group
    gives a render target per combination."""
    import operandi
    from . import pass_export, shot_export, versions
    _solo_refuses("export")
    link = _need_live()
    if _job is not None or _frames is not None:
        raise operandi.CommandError("Octane is rendering: export the shots once it is done")
    if not link.exchange.service_alive():
        askLaunch()
        raise operandi.CommandError("Octane isn't running: it packs the shots")
    old = versions.problem(link.exchange.status(), shot_export.SERVICE)
    if old:
        raise operandi.CommandError(old)
    path = os.path.abspath(os.path.expanduser(path))
    if not path.lower().endswith(".orbx"):
        path += ".orbx"
    groups = []

    def is_group(name):
        try:
            groups.extend(pass_export.read_groups(operandi.run, [name]))
        except operandi.CommandError:
            return False
        return True
    try:
        head, rows = shot_export.read_list(operandi.run)
        rows = shot_export.chosen(rows, [c.strip() for c in str(shots or "").split(",") if c.strip()])
        targets = shot_export.plan(rows, shot_export.pass_columns(head, is_group))
        with shot_export.Entered(operandi, groups) as entered:
            ops = shot_export.ops(link, targets, entered.switch, path, _flag(optimize))
    except pass_export.PassError as e:
        raise operandi.CommandError(str(e))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    listed = shot_export.write_table(path, targets, ops[-1]["fps"])
    _packing[:] = [path, time.time() - 1.0]
    link.exchange.send(ops)
    if _view is not None:
        _view.interrupted()     # Octane's frames are the shots' for a moment
    print("Octane: packing %d render targets into %s at %g fps (listed in %s)"
          % (len(targets), path, ops[-1]["fps"], os.path.basename(listed)))
    for line in shot_export.table(targets):
        print("  " + line)


def animation(on="true"):
    """Animation Live: the time range sampled into Octane's animators, so
    scrubbing and playing only send the time; edits sample it again once
    they rest."""
    link = _need_live()
    if str(on).lower() == "toggle":
        on = "false" if link.anim_live else "true"
    link.anim_live = _flag(on)
    print("Octane: animation live %s" % ("on" if link.anim_live else "off"))
    _show_status()
    _write_view()


def realtime(on="toggle"):
    """Octane's real-time mode for the live view (Octane 2027: the
    lightning button, an AI denoiser and upscaler over few samples). An
    animation render turns it off first."""
    global _realtime
    link = _need_live()
    if str(on).lower() == "toggle":
        on = "false" if _realtime else "true"
    _realtime = _flag(on)
    link.send({"op": "realtime", "on": _realtime})
    print("Octane: real-time %s" % ("on" if _realtime else "off"))
    _write_view()


_realtime = False


def motionblur(shutter="0.5", alignment="center"):
    """Motion blur with a shutter of `shutter` frames (0 turns it off),
    sampled before, centred on or after the frame."""
    import operandi
    from . import timeline as anim_mod
    alignment = _choice(alignment, ("before", "center", "after")) or alignment
    if alignment not in anim_mod.ALIGNMENTS:
        raise operandi.CommandError("alignment: before, center or after")
    try:
        frames = max(0.0, float(shutter))
    except ValueError:
        raise operandi.CommandError("shutter: frames, such as 0.5")
    link = _need_live()
    _set_blur(link, frames, alignment)
    _keep_blur(frames, alignment)
    # sampled again, so the speeds of bending meshes go over now and not
    # only at the next time change
    link.baked = None
    link.bakes = 0
    print("Octane: motion blur %s" % ("%.2f frames, %s" % (frames, alignment) if frames else "off"))


# The render camera's tag that keeps the scene's motion blur ("0.5 center";
# Leo, 2026-12-15: it was lost with every start of the app).
BLUR_TAG = "octaneMotionBlur"


def _set_blur(link, frames, alignment):
    from . import timeline as anim_mod
    align = anim_mod.ALIGNMENTS[alignment]
    link.blur = (frames, align) if frames > 0 else None
    fps = (link.scene.snapshot().get("time") or {}).get("fps") or 24.0
    link.send({"op": "motionblur", "shutter": frames, "alignment": align, "fps": fps})


def _keep_blur(frames, alignment):
    """The motion blur goes with the scene, on its render camera."""
    import operandi
    set_tag, camera = getattr(operandi, "set_tag", None), _render_camera()
    if set_tag is None or camera is None:
        return
    try:
        set_tag(camera, BLUR_TAG, "%g %s" % (frames, alignment) if frames > 0 else "")
    except Exception:
        _log("motion blur tag:\n" + _traceback())


def _load_blur(link):
    """The scene's kept motion blur, given to Octane when the link starts."""
    import operandi
    from . import timeline as anim_mod
    tag, camera = getattr(operandi, "tag", None), _render_camera()
    if tag is None or camera is None:
        return
    try:
        frames, alignment = (tag(camera, BLUR_TAG) or "").split()
        frames = float(frames)
    except (ValueError, TypeError):
        return
    except Exception:
        _log("motion blur tag:\n" + _traceback())
        return
    if frames > 0 and alignment in anim_mod.ALIGNMENTS:
        _set_blur(link, frames, alignment)


def _passes(link):
    """Octane's passes as the service lists them (out/aovs.json)."""
    import json
    import os
    try:
        with open(os.path.join(link.exchange.out, "aovs.json")) as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return [{"id": 0, "name": "Beauty"}], 0
    return doc.get("passes") or [{"id": 0, "name": "Beauty"}], doc.get("display", 0)


def showPass(name="next", value=None):
    """The pass the render view shows: next, previous, beauty or a pass's
    name (the Render Outputs of the Shader Tree become Octane's passes);
    value is the same, from the view's Pass drop-down."""
    global _shown_pass
    name = value or name
    link = _need_live()
    passes, shown = _passes(link)
    ids = [p["id"] for p in passes]
    if name in ("next", "previous"):
        at = ids.index(shown) if shown in ids else 0
        at = (at + (1 if name == "next" else -1)) % len(ids)
        chosen = passes[at]
    elif name.lower() == "beauty":
        chosen = passes[0]
    else:
        chosen = next((p for p in passes if p["name"].lower() == name.lower()), None)
        if chosen is None:
            import operandi
            raise operandi.CommandError("No pass %s; Octane has: %s"
                                        % (name, ", ".join(p["name"] for p in passes)))
    _display(link, chosen["id"])
    _shown_pass = chosen["name"]
    print("Octane: showing %s" % chosen["name"])
    _write_view()


def _panel_text(key):
    import operandi
    panel_get = getattr(operandi, "panel_get", None)
    if panel_get is None:
        return ""
    try:
        value = panel_get("octane_bridge.live", key)
    except Exception:
        return ""
    return value if isinstance(value, str) else ""


def _octane_program():
    """The panel's Octane Program, kept in the bridge folder so the next
    session has it again: an empty field takes the kept path back (and
    shows it), a filled one is kept."""
    import operandi
    from . import octane_app
    root = _live.exchange.root if _live is not None else default_dir()
    value = _panel_text("octaneApp").strip()
    kept = octane_app.saved_program(root)
    if value:
        if value != kept:
            octane_app.save_program(root, value)
        return value
    if kept:
        panel_set = getattr(operandi, "panel_set", None)
        if panel_set is not None:
            try:
                panel_set("octane_bridge.live", "octaneApp", kept)
            except Exception:
                pass
    return kept


_ocio = {"config": None, "views": [ocio.NONE], "looks": [ocio.NONE, ocio.VIEW_LOOK]}


def _panel_choice(key, names):
    """A choice of the live panel as its name (older builds: text)."""
    import operandi
    panel_get = getattr(operandi, "panel_get", None)
    if panel_get is None:
        return ""
    try:
        value = panel_get("octane_bridge.live", key)
    except Exception:
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, int):
        return names[value] if 0 <= value < len(names) else ""
    return value if isinstance(value, str) else ""


def _sync_ocio_panel():
    """The OCIO View and Look drop-downs: the views and looks of the OCIO
    Config file the panel names, read again when it changes."""
    import os
    import operandi
    choices = getattr(operandi, "panel_choices", None)
    if choices is None:
        return
    config = os.path.expanduser(_panel_text("ocioConfig").strip())
    if config == _ocio["config"]:
        return
    info = ocio.read(config) if config else {}
    _ocio.update(config=config, views=ocio.view_choices(info), looks=ocio.look_choices(info))
    choices("octane_bridge.live", "ocioView", _ocio["views"])
    choices("octane_bridge.live", "ocioLook", _ocio["looks"])


def color(view=None, look=None, lut=None, strength="1", config=None):
    """Octane's colour management: an OCIO view ("Display: View", as in
    Octane's preferences), a look, and a LUT file over the picture (empty:
    none); config: an OCIO config file Octane takes as its own (its
    preference, so other projects get it too). Without arguments the
    panel's values."""
    import os
    link = _need_live()
    if config is None and view is None:
        try:
            _sync_ocio_panel()
        except Exception:
            pass
        config = _panel_text("ocioConfig")
    view = _panel_choice("ocioView", _ocio["views"]) if view is None else view
    look = _panel_choice("ocioLook", _ocio["looks"]) if look is None else look
    lut = _panel_text("lut") if lut is None else lut
    view = "" if view == ocio.NONE else view
    look = "" if look == ocio.NONE else look
    op = {"op": "ocio", "view": view, "look": look}
    config = os.path.abspath(os.path.expanduser(config)) if config else ""
    if config:
        if os.path.isfile(config):
            op["config"] = config
            op["use_config"] = True
        else:
            print("Octane: no OCIO config at %s" % config)
    ops_ = [op]
    path = os.path.abspath(os.path.expanduser(lut)) if lut else ""
    if path and not os.path.isfile(path):
        print("Octane: no LUT file at %s" % path)
        path = ""
    ops_.append({"op": "lut", "file": path, "strength": float(strength)})
    _keep_color({"ocioConfig": config, "ocioView": view, "ocioLook": look, "lutFile": path,
                 "lutStrength": float(strength)}, ops_)
    link.exchange.send(ops_)
    print("Octane: OCIO view %s, look %s, LUT %s" % (view or "(none)", look or "(none)", path or "(none)"))


def renderAnimation(path=None, start=None, end=None, step="1", samples=None, passes=None):
    """Renders frames start..end (seconds; the scene's range when left out)
    in Octane to files at path: a run of # takes the frame number
    (renders/shot.####.exr), else _#### goes before the extension; the
    extension picks the format (png, exr, tif, jpg); without path the
    panel's Animation Files. samples: per frame (the render's own when
    left out). passes:true also saves every render pass, in a folder per
    pass beside the frames (passes/<pass>/), for After Effects. The live
    link pauses meanwhile."""
    global _job
    import operandi
    from .render_job import RenderJob, format_of, frame_path
    if _job is not None:
        raise operandi.CommandError("An animation is rendering: octane_bridge.stopRender first")
    if _frames is not None:
        raise operandi.CommandError("Operandi's Render is using Octane: wait for it, or cancel it in the Render window")
    path = path or _panel_text("renderPath") or "~/Documents/Octane Renders/frame.####.png"
    if format_of(frame_path(path, 0)) is None:
        raise operandi.CommandError("path: a .png, .exr, .tif or .jpg file")
    _solo_refuses("render to files")
    _view_refuses("render to files")
    link = _need_live()
    if not link.exchange.service_alive():
        askLaunch()
        raise operandi.CommandError("Octane isn't running: open it, then render again")
    if _realtime:
        # final frames render in full, not in the live view's real-time mode
        realtime("false")
    as_float = lambda v: None if v in (None, "") else float(v)
    _job = RenderJob(link, path, as_float(start), as_float(end), int(step or 1),
                     int(samples) if samples else None,
                     per_frame=lambda frames: _comps_by_frame(link, frames),
                     pass_names=_pass_names(link) if _flag(passes or False) else None)
    if _timer is None:
        live("true")
    print("Octane: rendering %d frames to %s" % (len(_job.times), frame_path(path, 0)))
    _show_status()


def _comps_for_ae(comps, path, start, end, step):
    """comp action:ae: the description the After Effects Export kit reads
    (comp_ae.py)."""
    import operandi
    from . import comp_ae, timeline
    if not comps:
        raise operandi.CommandError("No comps yet: comp action:new starts one")
    link = _need_live()
    pattern = _panel_text("renderPath") or "~/Documents/Octane Renders/frame.####.png"
    snap = link.scene.snapshot() or {}
    info = snap.get("time") or {}
    fps = float(info.get("fps") or 24.0)
    as_float = lambda v: None if v in (None, "") else float(v)
    frames = [int(round(t * fps)) for t in timeline.frame_times(info, as_float(start), as_float(end),
                                                                   int(step or 1))]
    values_at = None
    if comp_time.timed(comps):
        if _comp_holder[0] is None:
            _comp_holder_id()
        _, _, at = comp_time.read_query(_comp_query(frames), _comp_holder[0])
        values_at = lambda f: comp_time.values_at(at, f)
    render = dict(snap.get("render") or {}, fps=fps)
    out = comp_ae.write(path or comp_ae.default_path(pattern),
                        comp_ae.describe(comps, render, pattern, frames, values_at))
    print("Octane: comps for After Effects in %s (render with passes:true for their footage)" % out)


def _pass_names(link):
    """{pass id: name} from Octane's pass list."""
    passes, _ = _passes(link)
    return {p.get("id"): p.get("name") for p in passes if p.get("id") is not None}


# -- the render batch (batch_queue.py, octane/OperandiBatch.lua; panel "batch") ------

BATCH_RESTART = 30.0     # seconds between attempts to start the batch Octane
_batch_state = {"started": 0.0, "lines": None, "names": None}


def _batch():
    from .batch_queue import Batch
    return Batch(_need_live().exchange.root)


def addToBatch(name=None, path=None, animation="false", start=None, end=None, step="1",
               samples=None):
    """Puts the scene as it is now in the render batch: Octane packs it
    (an ORBX in the job's folder) and a second Octane without a window
    renders the jobs one after another while this one stays live.
    animation:true renders the frames start..end (seconds; the scene's
    range when left out), else the current frame. path: the files (a run
    of # takes the frame number); without it the panel's Batch Files."""
    import operandi
    from . import timeline as anim_mod
    from .render_job import format_of, frame_path
    _solo_refuses("add a job")
    _view_refuses("add a job")
    link = _need_live()
    if not link.exchange.service_alive():
        askLaunch()
        raise operandi.CommandError("Octane isn't running: it packs the scene for the batch")
    path = path or _panel_text_of("batch", "path") or "~/Documents/Octane Renders/batch.####.png"
    path = os.path.abspath(os.path.expanduser(path))
    fmt = format_of(frame_path(path, 0))
    if fmt is None:
        raise operandi.CommandError("path: a .png, .exr, .tif or .jpg file")
    snap = link.scene.snapshot()
    info = snap.get("time") or {}
    fps = float(info.get("fps") or 24.0)
    animated = _flag(animation)
    as_float = lambda v: None if v in (None, "") else float(v)
    if animated:
        times = anim_mod.frame_times(info, as_float(start), as_float(end), int(step or 1))
    else:
        times = [float(info.get("current") or 0.0)]
    frames = [int(round(t * fps)) for t in times]
    render = snap.get("render") or {}
    n = int(samples) if samples else int(render.get("samples") or 0) or 1000
    name = name or _panel_text_of("batch", "name") or os.path.basename(path)
    if not animated:
        times = []          # a still: the scene as packed, no time set
    batch = _batch()
    job_id, orbx = batch.add(name, path, fmt, n, times, frames)
    export(orbx, optimize="true", animation="true" if animated else "false")
    _batch_state["lines"] = None
    print("Octane: %s added to the batch (%d frame%s)" % (name, len(frames), "" if len(frames) == 1 else "s"))
    _sync_batch_panel(force=True)


def batch(action="open", job=None):
    """The render batch: action open (its window), up, down, remove, stop,
    again (render a finished job again), pause, resume, clear (finished
    jobs off the list), startOctane, quitOctane. job: the job's number in
    the list, or the panel's."""
    import operandi
    b = _batch()
    jobs = b.jobs()
    if action == "open":
        _open_panel("batch")
        _sync_batch_panel(force=True)
        return
    if action in ("pause", "resume"):
        b.pause(action == "pause")
    elif action == "clear":
        b.clear_finished()
    elif action == "startOctane":
        print("Octane: " + _start_batch_octane(b, force=True))
    elif action == "quitOctane":
        b.quit_worker()
        print("Octane: asked the batch Octane to quit")
    elif action in ("up", "down", "remove", "stop", "again"):
        if not jobs:
            raise operandi.CommandError("The batch is empty")
        index = _batch_index(job, len(jobs))
        job_id = jobs[index][0]
        if action == "up":
            b.move(job_id, -1)
        elif action == "down":
            b.move(job_id, 1)
        elif action == "remove":
            b.remove(job_id)
        elif action == "stop":
            b.stop(job_id)
        else:
            b.again(job_id)
        if action in ("up", "down"):
            _batch_select(index + (-1 if action == "up" else 1))
    else:
        raise operandi.CommandError(
            "action: open, up, down, remove, stop, again, pause, resume, clear, startOctane or quitOctane")
    _sync_batch_panel(force=True)


def _batch_index(job, count):
    """The job meant: its number (1-based) given, or the panel's choice."""
    import operandi
    if job not in (None, ""):
        try:
            i = int(job) - 1
        except ValueError:
            raise operandi.CommandError("job: the job's number in the list")
    else:
        try:
            i = int(operandi.panel_get("octane_bridge.batch", "selected"))
        except Exception:
            i = 0
    if not 0 <= i < count:
        raise operandi.CommandError("job: 1 to %d" % count)
    return i


def _batch_select(index):
    import operandi
    try:
        operandi.panel_set("octane_bridge.batch", "selected", max(0, index))
    except Exception:
        pass


def _panel_text_of(panel, key):
    import operandi
    panel_get = getattr(operandi, "panel_get", None)
    if panel_get is None:
        return ""
    try:
        value = panel_get("octane_bridge." + panel, key)
    except Exception:
        return ""
    return value if isinstance(value, str) else ""


def _start_batch_octane(b, force=False):
    """Starts the batch Octane when jobs wait and none runs (at most every
    BATCH_RESTART seconds unless forced)."""
    import time
    from . import octane_app
    if b.worker_alive():
        return "the batch Octane runs"
    now = time.time()
    if not force and now - _batch_state["started"] < BATCH_RESTART:
        return "the batch Octane is starting"
    _batch_state["started"] = now
    msg = octane_app.launch_batch(b.dir, _octane_program())
    _log("batch: " + msg)
    return msg


def _sync_batch_panel(force=False):
    """Marks packed jobs ready, starts the batch Octane when one waits,
    and shows the list in the Batch panel."""
    import json
    import operandi
    if _live is None:
        return
    b = _batch()
    jobs = b.jobs()
    if not jobs and not force:
        return
    try:
        with open(os.path.join(_live.exchange.out, "export.json")) as f:
            b.mark_ready(json.load(f))
    except (OSError, ValueError):
        pass
    if not b.queue()["paused"] and any(st.get("state") == "waiting" for _i, _j, st in b.jobs()):
        _start_batch_octane(b)
    lines = b.lines() or ["No jobs: Add to Batch puts the scene in."]
    head = "Batch Octane: %s%s" % ("running" if b.worker_alive() else "not running",
                                   ", paused" if b.queue()["paused"] else "")
    text = "\n".join([head] + lines)
    if text != _batch_state["lines"]:
        _batch_state["lines"] = text
        try:
            operandi.panel_set("octane_bridge.batch", "status", text)
        except Exception:
            pass
    names = b.names() or ["(empty)"]
    choices = getattr(operandi, "panel_choices", None)
    if choices is not None and names != _batch_state["names"]:
        _batch_state["names"] = names
        try:
            choices("octane_bridge.batch", "selected", names)
        except Exception:
            pass


def stopRender():
    """Stops the animation render after the frame Octane is on."""
    global _job
    if _job is None:
        print("Octane: no animation is rendering")
        return
    _job.stop("stopped")
    print("Octane: " + _job.note)
    _job = None
    _show_status()


PANELS = ("live", "kernel", "imager", "passes", "environment", "animation", "batch", "comp", "linking",
          "compare")


def panel(name="live"):
    """Opens one of the kit's panels as a floating popover near the
    pointer (pin it with the circle in its title strip; a pinned one
    stays when another opens); again closes it."""
    import operandi
    if name not in PANELS:
        raise operandi.CommandError("name: " + ", ".join(PANELS))
    _open_panel(name)


def _open_panel(name):
    """A popover (operandi.panel.popover), else the panel's own window in
    an Operandi without kit popovers."""
    import operandi
    hash_ = "kit.octane_bridge." + name
    if operandi.run("operandi.panel.popover", check=False, panel=hash_) is False:
        operandi.run("layout.window", hash=hash_)


def askLaunch(answer="ask"):
    """The question whether to open Octane Standalone: answer:ask shows it
    when Octane isn't running (its own window), answer:no closes it."""
    import operandi
    hash_ = "kit.octane_bridge.askLaunch"
    if answer == "no":
        try:
            operandi.run("layout.window", hash=hash_, open=False)
        except Exception:
            pass
        return
    from . import octane_app
    link = _need_live()
    if link.exchange.service_alive():
        return
    _ask_status(ASK_RUNNING if octane_app.running() else ASK_OPEN)
    try:
        operandi.run("layout.window", hash=hash_)
    except Exception:       # an Operandi without kit windows: say it instead
        print("Octane: Octane Standalone isn't running; Kits > Octane > Launch opens it")


# The question's text: Octane not running, or running without the service
# (which can't be started from outside: Octane's Script menu does it).
ASK_OPEN = "Octane Standalone isn't running. Open it now? The scene goes over once it is ready."
ASK_RUNNING = ("Octane Standalone is running, but without the bridge. In Octane, choose "
               "Script > OperandiLiveBridge_start; the scene goes over at once.")


def _ask_status(text):
    import operandi
    panel_set = getattr(operandi, "panel_set", None)
    if panel_set is not None:
        try:
            panel_set("octane_bridge.askLaunch", "status", text)
        except Exception:
            pass


def launch(headless="true"):
    """Starts Octane Standalone with the bridge service, without its window
    (headless:false with it; Leo, 2026-12-10: no window unless asked). The panel's Octane Program names the program when
    it isn't found. An Octane that runs without the service can't be
    reached: the question then says to start it from Octane's Script menu."""
    from . import octane_app
    link = _need_live()
    if not link.exchange.service_alive() and _still_running(octane_app):
        _ask_status(ASK_RUNNING)
        askLaunch()
        print("Octane: " + ASK_RUNNING)
        return
    askLaunch("no")
    since = octane_app.log_size(link.exchange)
    line = octane_app.launch(link.exchange, _flag(headless), _octane_program())
    print("Octane: " + line)
    if line.startswith("Starting"):
        _wait_for_octane(link.exchange, since)


# Seconds an Octane that was just quit may take to be gone.
QUIT_GRACE = 2.0


def _still_running(octane_app):
    """Whether Octane runs, asking again for a moment: one that was just
    quit is still listed while it closes."""
    end = time.time() + QUIT_GRACE
    while octane_app.running():
        if time.time() >= end:
            return True
        time.sleep(0.25)
    return False


def _wait_for_octane(exchange, since):
    """Off Operandi's turn: once a started Octane answers, nothing more;
    if it doesn't, the question comes back saying why it may not have."""
    import threading
    import operandi
    from . import octane_app
    kit_id = _kit.id if _kit else "octane_bridge"

    def wait():
        why = octane_app.wait_for_service(exchange, since)
        if why is None:
            return
        _log(why)
        operandi.post(lambda: _not_connected(why), "Octane Start", kit=kit_id)
    threading.Thread(target=wait, name="octane-kit-start", daemon=True).start()


def _not_connected(why):
    print("Octane: " + why)
    _ask_status(why)
    askLaunch()


def quitOctane():
    """Asks an Octane started without a window to quit."""
    from . import octane_app
    print("Octane: " + octane_app.quit_headless(_need_live().exchange))


def status():
    link = _need_live()
    ex = link.exchange
    st = ex.status() or {}
    print("Octane: service %s, live link %s, %d batches sent, last acknowledged %s"
          % ("running" if ex.service_alive() else "not running",
             "on" if _timer is not None else "off", link.batches, st.get("gen", "-")))
    if link.note:
        print("Octane: " + link.note)
    print("Octane: picture %s" % ex.frame_path)
    _show_status()


# -- the render view's tools (viewtools.py; [[view]] render in kit.toml) ------

_connected_marked = [False]   # Octane answered once this session (octane_app.CONNECTED_MARK)
_since_gen = 0       # the batch that started this live session: older frames are another scene's
_shown_pass = "Beauty"
_clay = "normal"
_white = [1.0, 1.0, 1.0]     # the white balance last picked


_pass_panel = {"names": None, "index": None}   # what the Passes panel last showed


def _sync_pass_panel(passes):
    """The Render Passes panel's Show Pass list: Octane's passes (the ones
    an LXO turned on too), the shown one chosen; picking another there
    shows it. Older Operandi builds without panel_choices skip it."""
    import operandi
    choices = getattr(operandi, "panel_choices", None)
    if choices is None:
        return
    names = [p["name"] for p in passes]
    panel = "octane_bridge.passes"
    if names != _pass_panel["names"]:
        choices(panel, "shown", names)
        _pass_panel["names"] = names
        _pass_panel["index"] = None
    picked = operandi.panel_get(panel, "shown")
    if _pass_panel["index"] is not None and picked != _pass_panel["index"] \
            and isinstance(picked, int) and 0 <= picked < len(names):
        _pass_panel["index"] = picked
        if names[picked] != _shown_pass:
            showPass(names[picked])
        return
    shown = names.index(_shown_pass) if _shown_pass in names else 0
    if shown != _pass_panel["index"]:
        operandi.panel_set(panel, "shown", shown)
        _pass_panel["index"] = shown


PANELS_EVERY = 0.3                 # seconds between looks at the panels' drop-downs
_panels_due = [0.0]
_kernel_panel = {"index": None}    # the Kernel panel's choice as the kit last set it


def _hide_other_kernels(operandi, panel, kernel):
    """Only the chosen kernel's values show (an Operandi with
    operandi.panel_hide; older ones show them all)."""
    hide = getattr(operandi, "panel_hide", None)
    if hide is None or _kernel_panel.get("hidden_for") == kernel:
        return
    from . import pages
    hide(panel, pages.kernel_hidden(kernel))
    _kernel_panel["hidden_for"] = kernel


def _sync_kernel_panel():
    """The Kernel panel's Kernel choice, as in Standalone's render settings:
    picking one switches Octane's kernel; the render view's Kernel list
    moves it along."""
    import operandi
    from . import ops
    panel = "octane_bridge.kernel"
    current = ops.KERNELS.index(_live.sync.kernel) if _live.sync.kernel in ops.KERNELS else 0
    _hide_other_kernels(operandi, panel, ops.KERNELS[current])
    picked = operandi.panel_get(panel, "kernelType")
    if _kernel_panel["index"] is not None and picked != _kernel_panel["index"] \
            and isinstance(picked, int) and 0 <= picked < len(ops.KERNELS):
        _kernel_panel["index"] = picked
        if picked != current:
            kernel(ops.KERNELS[picked])
        return
    if current != _kernel_panel["index"]:
        operandi.panel_set(panel, "kernelType", current)
        _kernel_panel["index"] = current
    _sync_clay_field(operandi, panel)


def _sync_clay_field(operandi, panel):
    """The Kernel panel's Clay Mode choice: picking one switches Octane's
    clay mode at once; octane_bridge.clay moves it along."""
    from . import viewtools
    modes = [v for _, v in viewtools.CLAY]
    current = modes.index(_clay) if _clay in modes else 0
    picked = operandi.panel_get(panel, "clayMode")
    if _kernel_panel.get("clay") is not None and picked != _kernel_panel["clay"] \
            and isinstance(picked, int) and 0 <= picked < len(modes):
        _kernel_panel["clay"] = picked
        if picked != current:
            clay(modes[picked])
        return
    if current != _kernel_panel.get("clay"):
        operandi.panel_set(panel, "clayMode", current)
        _kernel_panel["clay"] = current


_version_note = [None]


def _note_versions(status):
    """Says once in the log when Octane or its script is too old for the
    kit (versions.py); the render view's status line says it too."""
    from . import versions
    note = versions.problem(status, versions.shipped_service())
    if note and note != _version_note[0]:
        print("Octane: " + note)
    _version_note[0] = note


DISPLAY_FILE = "display.json"
_display_restored = [False]   # the shown pass was given back after a reload


def _display(link, pass_id):
    """Shows a pass (a comp: 10000 + n) and remembers it in the bridge
    folder, so a reloaded kit shows it again (Leo, 2026-12-15: after a
    reload Octane showed the bare Beauty)."""
    import json
    from . import viewtools
    link.send({"op": "display", "id": pass_id})
    _display_restored[0] = True
    try:
        viewtools.write_atomic(os.path.join(viewtools.ui_dir(link.exchange.root), DISPLAY_FILE),
                               json.dumps({"id": pass_id}))
    except Exception:
        _log("display file:\n" + _traceback())


def _wanted_display(root):
    import json
    from . import viewtools
    try:
        with open(os.path.join(viewtools.ui_dir(root), DISPLAY_FILE)) as f:
            return int(json.load(f)["id"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _restore_display(link, shown):
    """Once per kit start, after the comps went over: the pass shown before
    the reload, if Octane shows another and still has it."""
    if _display_restored[0] or _comp_sent[0] is None:
        return
    _display_restored[0] = True
    wanted = _wanted_display(link.exchange.root)
    passes, _ = _passes(link)
    if wanted is not None and wanted != shown and (wanted >= 10000 or wanted in
                                                   [p["id"] for p in passes]):
        link.send({"op": "display", "id": wanted})
        _log("shows pass %d again, as before the reload" % wanted)


def _shown_name(passes, shown):
    """The name of the pass Octane shows (a comp, a Cryptomatte pass), for
    the status line; None when Octane doesn't list it."""
    return next((p["name"] for p in passes if p.get("id") == shown), None)


def _write_view():
    """The render view's info file (status plus the kit's state) and its
    Pass list. Must never break the caller."""
    if _live is None:
        return
    try:
        from . import viewtools
        global _shown_pass
        root = _live.exchange.root
        passes, shown = _passes(_live)
        # Octane's list and numbers are of the scene the live link sent;
        # with the link off they may be of another scene (Leo, 2026-12-15)
        ours = _live.exchange.service_alive() and _timer is not None
        if ours:
            _restore_display(_live, shown)
            _shown_pass = _shown_name(passes, shown) or _shown_pass
            viewtools.write_passes(root, passes, _shown_pass)
        else:
            # Octane's last list (comps among them) may be of another scene
            # (Leo, 2026-12-15: a new scene's render view still offered the
            # last scene's comps): only Beauty until the link sends this one
            viewtools.write_passes(root, passes[:1], "Beauty")
        import time
        if time.time() >= _panels_due[0]:
            # the panels' drop-downs: a few queries, not on every tick
            _panels_due[0] = time.time() + PANELS_EVERY
            for sync_panel in (lambda: _sync_pass_panel(passes), _sync_ocio_panel,
                               _sync_kernel_panel, _sync_batch_panel,
                               lambda: _sync_comp_panel(passes),
                               _sync_link_panel):
                try:
                    sync_panel()
                except Exception:
                    pass
        status = _live.exchange.status()
        _note_versions(status)
        alive = _live.exchange.service_alive()
        if alive and not _connected_marked[0]:
            # Octane answered (also one started from its Script menu): later
            # starts from the kit need no window for a sign-in
            from . import octane_app
            octane_app.mark_connected(_live.exchange)
            _connected_marked[0] = True
        current = viewtools.frame_current(status, _timer is not None, alive, _since_gen)
        comparing = _write_compare(root, current)
        if not comparing:
            viewtools.write_display(root, current, status)
        viewtools.write_view(root, status, {
            # the idle picture's play symbol is a button: it starts the live
            # link, or Octane when the link waits for it
            "click": _idle_click(current),
            # the comparison is a picture file: the shared frame is Octane's alone
            "frameCurrent": bool(current) and not comparing,
            "compare": _compare.on,
            "live": _timer is not None, "anim": bool(_live.anim_live),
            "drawMask": _draw_mask[0],
            "solo": _live.sync.solo is not None,
            "follow": bool(_live.follow), "instant": bool(_live.instant),
            "scale": viewtools.scale_label(_live.sync.scale),
            "pass": ("Solo: " + _live.sync.solo["name"]) if _live.sync.solo_tree else _shown_pass, "clay": _clay, "realtime": _realtime,
            "kernel": _live.sync.kernel or "pathtracing"}, alive=ours,
            idle=viewtools.LINK_OFF if alive else viewtools.NOT_RUNNING)
    except Exception:
        pass


# -- render snapshots and Compare (snapshots.py) --------------------------------------

_compare = snapshots.Compare()


def _compare_panel(key, value=None):
    """The Compare panel's value, or sets it; None without kit panels."""
    import operandi
    call = getattr(operandi, "panel_get" if value is None else "panel_set", None)
    if call is None:
        return None
    try:
        return call("octane_bridge.compare", key) if value is None else \
            call("octane_bridge.compare", key, value)
    except Exception:
        return None


def _read_compare_panel():
    """The line follows the panel while its Position is dragged."""
    position, direction = _compare_panel("position"), _compare_panel("direction")
    if isinstance(position, (int, float)) and not isinstance(position, bool):
        _compare.position = min(1.0, max(0.0, position / 100.0))
    if direction in (0, 1) and not isinstance(direction, bool) and direction != _compare.direction:
        _compare.direction = int(direction)
        _compare_status()


def _write_compare(root, current):
    """The render view's picture as the comparison; False when it shows
    Octane's frame (or the idle picture) as always."""
    snapshots.write_list(root, _compare)
    if not _compare.on or not current:
        return False
    try:
        _read_compare_panel()
        return _compare.write(root)
    except Exception:
        _log("compare:\n" + _traceback())
        return False


def _compare_tick():
    """Between two whole ticks: a dragged line needn't wait for the scene."""
    if _compare.on and _compare.shown:
        _read_compare_panel()
        _compare.write(_live.exchange.root)


def _compare_status():
    name = _compare.name()
    if name is None:
        text = "No snapshots yet: Keep Snapshot keeps Octane's picture."
    elif _compare.on:
        text = "%s: %s. %s: Octane now." % (
            ("Left", name, "Right") if _compare.direction == 0 else ("Top", name, "Bottom"))
    else:
        text = "Compare is off. Newest snapshot: %s" % snapshots.names()[0]
    _compare_panel("status", text)


def _show_compare():
    """After a command: the view and the panel's status, also with the live
    link off (its ticks then don't write them)."""
    if _live is not None:
        _write_view()
    else:
        snapshots.write_list(default_dir(), _compare)
    _read_compare_panel()
    _compare_status()


def _frame_is_ours():
    from . import viewtools
    return _live is not None and viewtools.frame_current(
        _live.exchange.status(), _timer is not None, _live.exchange.service_alive(), _since_gen)


def snapshot(name=None):
    """Keeps Octane's picture as it is now, as a PNG in Documents/Octane
    Renders/Snapshots, to compare later renders with. name: else the
    panel's Name, else Snapshot 1, 2 ..."""
    import operandi
    if not _frame_is_ours():
        raise operandi.CommandError("No picture of this scene to keep yet: turn Live on first")
    wanted = name or _compare_panel("name") or ""
    try:
        kept = snapshots.keep(_live.exchange.root, wanted)
    except OSError as e:
        raise operandi.CommandError("Can't write the snapshot: %s" % e)
    if kept is None:
        raise operandi.CommandError("Can't read Octane's picture; try again when it has samples")
    print("Octane: kept %s" % snapshots.path_of(kept))
    _show_compare()


def compare(on="toggle", value=None):
    """Lays a snapshot over Octane's picture up to a line. on: true, false
    or toggle; value: the snapshot (Newest follows the last one kept),
    which turns it on."""
    import operandi
    if value is not None:
        if value == snapshots.NONE:
            raise operandi.CommandError("No snapshots yet: Keep Snapshot first")
        if value != snapshots.NEWEST and value not in snapshots.names():
            raise operandi.CommandError("No snapshot named %s" % value)
        _compare.snapshot, wanted = value, True
    else:
        wanted = not _compare.on if str(on).lower() == "toggle" else _flag(on)
    if wanted and _compare.name() is None:
        raise operandi.CommandError("No snapshots yet: Keep Snapshot first")
    _compare.on = wanted
    if not wanted:
        _compare.forget()
    print("Octane: compare %s" % ("with " + _compare.name() if wanted else "off"))
    _show_compare()


def compareLine(x=None, y=None, **rest):
    """Moves the line to x y (0..1 from the picture's top left): the render
    view's picking tool. Turns Compare on."""
    import operandi
    if x is None or y is None:
        raise operandi.CommandError("x and y: where the line goes, 0..1 from the top left")
    if _compare.name() is None:
        raise operandi.CommandError("No snapshots yet: Keep Snapshot first")
    _read_compare_panel()
    at = min(1.0, max(0.0, float(y if _compare.direction == 1 else x)))
    _compare.position = at
    _compare_panel("position", round(at * 100.0, 1))
    _compare.on = True
    _show_compare()


def deleteSnapshot(name=None):
    """Deletes the snapshot chosen in the view's Compare With list, or name.
    Newest isn't enough: it could be another one than meant."""
    import operandi
    name = name or _compare.snapshot
    if name == snapshots.NEWEST or name not in snapshots.names():
        raise operandi.CommandError("Choose the snapshot by its name first (Compare With, under the picture)")
    try:
        os.remove(snapshots.path_of(name))
    except OSError as e:
        raise operandi.CommandError("Can't delete %s: %s" % (name, e))
    if _compare.snapshot == name:
        _compare.snapshot = snapshots.NEWEST
        _compare.on = False         # not another picture in its place unasked
        _compare.forget()
    print("Octane: deleted snapshot %s" % name)
    _show_compare()


def _idle_click(current):
    """What a click on the render view's picture runs: nothing while it
    shows Octane's frame."""
    if current:
        return None
    if _timer is None:
        return "octane_bridge.live on:true"
    if not _live.exchange.service_alive():
        return "octane_bridge.launch"
    return None


def scale(value="-1280"):
    """The preview size Octane renders at: -n fits the longer side into n
    pixels (Fit 1280), a fraction scales the render size (0.5 = 50 %)."""
    import operandi
    from . import viewtools
    try:
        v = viewtools.scale_value(value)
    except ValueError:
        raise operandi.CommandError("value: -960, -1280, -1920 (fit) or 0.25, 0.5, 1")
    link = _need_live()
    _load_settings(link)
    link.sync.scale = v
    _remember_view(link)
    print("Octane: preview %s" % next((l for l, x in viewtools.SCALES if float(x) == v), value))
    _write_view()


def clay(value="normal"):
    """Octane's clay mode: normal, clay (grey) or color (coloured clay)."""
    global _clay
    import operandi
    from . import viewtools
    modes = [v for _, v in viewtools.CLAY]
    if value not in modes:
        raise operandi.CommandError("value: " + ", ".join(modes))
    link = _need_live()
    _load_settings(link)
    link.send({"op": "clay", "mode": value})
    _clay = value
    _remember_view(link)
    print("Octane: clay mode %s" % value)
    _write_view()


def _solo_refuses(what):
    """Files are never rendered with a node solo by accident."""
    import operandi
    if _live is not None and _live.sync.solo is not None:
        raise operandi.CommandError("Solo Node is on: turn it off before you " + what)


def _view_refuses(what):
    """While Octane draws a view, its camera and size are that view's."""
    import operandi
    if _view is not None and not _view.over:
        raise operandi.CommandError("Octane draws a Preview or 3D view: close it or pick another style there before you " + what)


def _selected_node(layers):
    """The layer id of the Octane texture node selected in the Schematic,
    else in the Shader Tree; None when there is none."""
    import operandi
    ids = []
    for query, key in (("operandi.graph.selection", "nodes"), ("operandi.shader.selection", "layers")):
        try:
            answer = operandi.query(query)
        except Exception:       # an older Operandi, or no window
            continue
        for node in (answer.get(key) or []) if isinstance(answer, dict) else []:
            ids.append(str(node).rpartition(":")[2] if str(node).startswith("layer:") else str(node))
    from . import materials
    return next((i for i in ids if materials.node_kind_of(layers.get(i))), None)


def solo(action="toggle"):
    """Solo Node: the render view shows only the selected Octane texture
    node on its material, without light. The scene stays as it is.
    action:toggle (another node: that one instead), on or off."""
    import operandi
    from . import materials
    if action not in ("toggle", "on", "off"):
        raise operandi.CommandError("action: toggle, on or off")
    link = _need_live()
    now = link.sync.solo
    node = None
    layers = {}
    if action != "off":
        layers = (link.scene.snapshot() or {}).get("kit_layers") or {}
        node = _selected_node(layers)
    if action == "off" or (action == "toggle" and now and node in (None, now["node"])):
        link.sync.solo = None
        print("Octane: Solo Node off")
    elif node is None:
        raise operandi.CommandError("Select an Octane texture node in the Schematic first")
    elif materials.node_tree(node, layers) is None:
        raise operandi.CommandError("This node is switched off")
    else:
        link.sync.solo = dict(_solo_group(node), node=node, kind=layers[node].get("kind"),
                              name=layers[node].get("name") or "node")
        print("Octane: Solo Node: %s" % link.sync.solo["name"])
    if _timer is not None:
        link.next_full = 0.0        # the next tick sends it
    elif link.sync.solo is not None:
        print("Octane: the live link is off; it shows once the link is on")
    _write_view()


def _solo_group(node):
    """The solo node's Material Group: its tag and its layers' ids."""
    rows = {str(r.get("layer", r.get("id"))): r for r in _shader_layers() or []}
    parent = (rows.get(node) or {}).get("parent")
    if parent is None:
        return {"near": [], "tag": None}
    group = rows.get(str(parent)) or {}
    return {"near": [i for i, r in rows.items() if r.get("parent") == parent],
            "tag": group.get("tag") if group.get("tag_type", "Material") == "Material" else None}


def pick(mode="object", x=None, y=None, **rest):
    """The render view's pickers, at x y (0..1 from the picture's top left):
    object selects the item under it, material says its material and
    selects the item, focus sets the camera's focus distance to it,
    whitebalance makes the pixel there neutral, matte picks the name under
    it for the Cryptomatte mask or layer chosen in the Compositor (with
    shift adds it, with command removes it, as in After Effects)."""
    global _white
    import operandi
    from . import viewtools
    if mode not in viewtools.PICKS:
        raise operandi.CommandError("mode: " + ", ".join(viewtools.PICKS))
    if x is None or y is None:
        raise operandi.CommandError("x and y: where to pick, 0..1 from the top left")
    u, v = float(x), float(y)
    link = _need_live()
    if mode == "whitebalance":
        try:
            rgb = viewtools.png_pixel(link.exchange.frame_path, u, v)
        except OSError:
            rgb = None
        if rgb is None:
            raise operandi.CommandError("No Octane picture to pick from yet")
        _white = viewtools.white_balance(_white, rgb)
        link.send({"op": "whitebalance", "rgb": _white})
        print("Octane: white balance %.2f %.2f %.2f" % tuple(_white))
        return
    how = _pick_how(rest.get("with"))
    if mode == "matte":
        _comp_pick_target()          # says what to choose before any search
    snap = _pick_snapshot(link)
    cam = snap.get("camera")
    if not cam or not cam.get("world"):
        raise operandi.CommandError("No camera to pick through")
    meshes = snap.get("meshes") or []
    missing = link.picker.missing(meshes)
    if missing:
        # shapes the live link hasn't read (it is off): once, on this turn
        from .live import merge_geometry
        link.picker.keep(merge_geometry(snap, link.scene.snapshot(geometry=missing)))
    origin, direction = viewtools.camera_ray(cam, snap.get("render") or {}, u, v)
    kit_id = _kit.id if _kit else "octane_bridge"

    def search():
        # off Operandi's turn: a big scene mustn't stop the app
        try:
            hit = link.picker.pick(meshes, origin, direction)
        except Exception:
            _log("pick failed:\n" + _traceback())
            return
        operandi.post(lambda: _picked(link, mode, cam, origin, direction, hit, how),
                      "Octane Pick", kit=kit_id)
    import threading
    threading.Thread(target=search, name="octane-kit-pick", daemon=True).start()


def _pick_snapshot(link):
    """The scene as the live link last read it, through the view's eye
    now; a fresh snapshot when the link hasn't read one."""
    from .live import follow_view
    if link.full is not None:
        snap = dict(link.full, camera=dict(link.full.get("camera") or {}),
                    render=dict(link.full.get("render") or {}))
    else:
        snap = link.scene.snapshot()
    if link.follow:
        follow_view(snap, link.view())
    return snap


def _pick_how(held):
    """A click's modifiers as a Cryptomatte pick takes them."""
    held = str(held or "")
    if "command" in held:
        return "remove"
    return "add" if "shift" in held else "replace"


def _comp_pick_target():
    """The Cryptomatte mask or layer chosen in the Compositor."""
    import operandi
    from . import comp_masks, comp_stack
    comps = _load_comps()
    found = comp_stack.find(comps, _comp_view["selected"] or "")
    target = None if found is None else (found[2] if found[2] is not None else found[1])
    if target is not None and comp_masks.is_crypto(target):
        return target
    # nothing (or something else) chosen: the comp's only Cryptomatte layer
    # or mask, or its solo one
    shown = comps[_comp_index]["layers"] if comps else []
    crypto = [t for layer in shown for t in [layer] + list(layer.get("masks") or ())
              if comp_masks.is_crypto(t)]
    solo = [t for t in crypto if t.get("solo")]
    if len(crypto) == 1 or len(solo) == 1:
        return (solo or crypto)[0]
    _log("pick matte: no Cryptomatte row chosen (%s)" % _comp_view["selected"])
    raise operandi.CommandError("Choose a Cryptomatte layer or mask in the Compositor first")


def _comp_pick(link, hit, how):
    """A Cryptomatte pick: the material (its Octane node name, the tag) or
    the geometry ("<mesh> (mesh)", as the service names it) under the
    click."""
    from . import comp_masks
    from .objfile import pin_name
    target = _comp_pick_target()
    sync = link.sync
    key = sync.geometry_keys.get(str(hit["id"]))
    geometry = sync.mesh_labels.get(key, hit.get("name")) + " (mesh)" if key or hit.get("name") else None
    material = pin_name(hit["tag"]) if hit.get("tag") else None
    names = comp_masks.pick_crypto(target, material, geometry, how)
    _changed()
    _log("pick matte %s %s: %s" % (target["id"], how, ", ".join(names) or "nothing"))
    print("Octane: matte %s" % (", ".join(names) or "nothing"))


def _picked(link, mode, cam, origin, direction, hit, how="replace"):
    """A pick's answer, on Operandi's turn."""
    import operandi
    from . import viewtools
    if hit is None:
        if mode == "matte":
            _log("pick matte: nothing under the click")
        print("Octane: nothing there")
        return
    if mode == "matte":
        try:
            _comp_pick(link, hit, how)
        except ValueError as e:
            _log("pick matte: %s" % e)
            raise operandi.CommandError(str(e))
        except Exception:
            # a pick runs as a posted job: its errors reach only the
            # console (Leo, 2026-12-11: the pipette did nothing)
            _log("pick matte failed:\n" + _traceback())
            raise
        return
    if mode == "focus":
        link.focus = viewtools.focus_depth(cam, origin, direction, hit["depth"])
        link.refresh()
        print("Octane: focus %.3f m (%s)" % (link.focus, hit["name"]))
        return
    operandi.run("select.item", item=hit["id"])
    if mode == "material":
        print("Octane: material %s on %s" % (hit["tag"], hit["name"]))
    else:
        print("Octane: selected %s" % hit["name"])


# -- the compositor (compositor.py; panel "comp" in kit.toml) ----------------

_comps = None        # the comps as last loaded or changed
_comp_index = 0      # the comp the panel works on (0-based)


def _store():
    import operandi
    return compositor.Store(_need_live().exchange.root,
                            getattr(operandi, "tag", None), getattr(operandi, "set_tag", None))


def _render_camera():
    """The open scene's render camera, read now: the live link's last
    snapshot may be of the scene open before (Leo, 2026-12-15: a new scene
    showed the last one's comps with Octane off)."""
    try:
        link = _need_live()
        try:
            snap = link.scene.snapshot(transforms=True)
        except TypeError:       # an Operandi without transforms=
            snap = link.scene.snapshot()
        return ((snap or {}).get("camera") or {}).get("id")
    except Exception:
        return None


_comps_kept = [None]   # (render camera, comps text) as last read or saved


def _load_comps():
    """The comps of the scene that is open: read again whenever its
    render camera or that camera's tag changed (another scene, a new one
    without a camera, an undo), else the ones in memory."""
    global _comps, _comp_index
    store = _store()
    camera = _comp_holder_id()
    kept = (camera, store.text(camera))
    if _comps is None or kept != _comps_kept[0]:
        _comps = store.load(camera)
        reloaded = _comps_kept[0] is not None
        _comps_kept[0] = kept
        _comp_index = min(_comp_index, max(0, len(_comps) - 1))
        if reloaded:
            # an undo or another scene: Octane, the file and the render
            # view (its pass list, its picture) follow
            _comp_live.clear()
            _comps_followed()
            _write_view()
    return _comps


# How often the live tick looks whether the scene's comps changed under
# it (an undo or redo): reading the camera's tag is cheap, but not free.
COMP_UNDO_EVERY = 0.5
_comp_undo_at = [0.0]


def _follow_comp_undo(now=None):
    """An undo changes the comps in the scene without a comp command:
    the live tick reads them again, and _load_comps sends what changed."""
    import time
    now = time.time() if now is None else now
    if _comps is None or now - _comp_undo_at[0] < COMP_UNDO_EVERY:
        return
    _comp_undo_at[0] = now
    try:
        _load_comps()
    except Exception:
        _log("comps after undo:\n" + _traceback())


def _comps_followed():
    """Octane gets the comps that were read again from the scene."""
    import json
    if _live is None:
        return
    try:
        link = _need_live()
        store = _store()
        os.makedirs(os.path.dirname(store.path), exist_ok=True)
        with open(store.path, "w") as f:
            f.write(json.dumps(_comps, indent=1))
        _send_comps(link, quiet=True)
    except Exception:
        _log("comps after undo:\n" + _traceback())


def _following(comps):
    return any(l.get("follow") not in (None, "") for c in comps or () for l in c["layers"])


def _followed(comps, link):
    """Layers that follow a locator take its place in the frame, as the
    render camera sees it now (comp_image.follow): a copy of the comps."""
    if not _following(comps):
        return comps
    import copy
    from . import comp_image
    out = copy.deepcopy(comps)
    snap = getattr(link, "full", None)
    for c in out:
        for layer in c["layers"]:
            at = comp_image.follow(layer, snap)
            if at is not None:
                layer["posX"], layer["posY"] = at
    return out


def _send_comps(link, quiet=False):
    """The comps as they are at the current time (comp_time.py): keyed
    values and layer ranges applied. Sends only what changed since the
    last send; quiet leaves out the note on missing passes."""
    from . import comp_stack
    comps = comp_stack.solo_applied(_load_comps())
    passes, _ = _passes(link)
    if comp_time.timed(comps):
        frame, now = _comp_now()
        comps = comp_time.at_time(comps, frame, now)
    for (tid, key), v in list(_comp_live.items()):
        found = comp_stack.find(comps, tid)
        if found is None:
            _comp_live.pop((tid, key), None)
            continue
        comp_time.put(found[2] if found[2] is not None else found[1], key, v)
    comps = _followed(comps, link)
    if _comp_view["before"]:
        from . import comp_looks
        comps = comp_looks.before(comps)
    op, missing = compositor.comps_op(comps, passes, *_mask_target())
    import json
    text = json.dumps(op, sort_keys=True)
    if text != _comp_sent[0]:
        link.send(op)
        _comp_sent[0] = text
    if missing and not quiet:
        print("Octane: no pass %s yet (Render Outputs become Octane passes)" % ", ".join(missing))
    return op


_comp_resets = [0]        # the resets sent when the comps last went over
_comp_live = {}           # {(row id, key): value} of a number being dragged
_comp_sent = [None]       # the comps op as last sent (json), so a tick sends only changes
_comp_holder = [None]     # the render camera, which holds the comps' keys


def _comp_holder_id(create=False):
    """The item whose user channels hold the comps' keys (comp_time.py):
    the render camera, which has the comps too. With create it's an error
    when the scene has none."""
    _comp_holder[0] = _render_camera()
    if _comp_holder[0] is None and create:
        import operandi
        raise operandi.CommandError("The comps' keys are kept on the render camera: add a camera first")
    return _comp_holder[0]


def _comp_query(frames=None):
    """operandi.anim.query for the holder's channels (and the frame)."""
    import operandi
    args = {"item": _comp_holder[0] if _comp_holder[0] is not None else 0}
    if frames:
        args["frames"] = ",".join("%g" % f for f in frames)
    try:
        return operandi.query("operandi.anim.query", **args)
    except Exception:
        return None


def _comp_now():
    """(current frame, {channel: value now}) for the comps' keys."""
    if _comp_holder[0] is None and comp_time.keyed(_comps):
        try:
            _comp_holder_id()
        except Exception:
            pass
    frame, now, _ = comp_time.read_query(_comp_query(), _comp_holder[0])
    return frame, now


def _comps_by_frame(link, frames):
    """{frame: [comps op]} for an animation render, when the comps change
    with time, or when Octane has them without their look (Before); {}
    otherwise."""
    comps = _load_comps()
    if not comps or not (comp_time.timed(comps) or _comp_view["before"]):
        return {}
    passes, _ = _passes(link)
    _, _, at = comp_time.read_query(_comp_query(frames), _comp_holder[0])
    folder, size = _mask_target()
    return {f: [compositor.comps_op(comp_time.at_time(comps, f, comp_time.values_at(at, f)), passes,
                                    folder, size)[0]]
            for f in frames}


def _mask_target():
    """(folder, render size) for masks drawn as shapes."""
    import os
    folder = os.path.join(_need_live().exchange.root, "masks")
    try:
        render = (_need_live().scene.snapshot() or {}).get("render") or {}
    except Exception:
        render = {}
    return folder, (int(render.get("width", 1920)), int(render.get("height", 1080)))


def _load_layer_types():
    """Octane's blend modes and pins, when it listed them (comp action:types)."""
    import os
    try:
        compositor.load_types(os.path.join(_need_live().exchange.out, "comp_layers.json"))
    except Exception:
        pass


_comp_view = {"selected": None, "closed": set(), "opened": set(), "hidden": set(), "before": False}


def _write_comp_stack():
    """ui/comp_stack.json for the Compositor view (comp_stack.py): the
    values as they are at the current time, the frames of the keys, and
    the passes Octane renders now."""
    from . import comp_stack, viewtools
    link = _need_live()
    comp_menu.LOCATORS[:] = [(str(l["id"]), l.get("name") or str(l["id"]))
                             for l in (getattr(link, "full", None) or {}).get("locators") or ()]
    try:
        info = (link.scene.snapshot() or {}).get("time") or {}
    except Exception:
        info = {}
    comp_menu.LOOKS[:] = _config_looks()
    comps = _comps or []
    key_frames, channel_frames = {}, {}
    if comp_time.keyed(comps):
        if _comp_holder[0] is None:
            try:
                _comp_holder_id()
            except Exception:
                pass
        answer = _comp_query()
        _, now, _ = comp_time.read_query(answer, _comp_holder[0])
        comps = comp_time.at_time(comps, None, now)
        key_frames = comp_time.key_frames(answer, _comp_holder[0], comps)
        channel_frames = comp_time.channel_keys(answer, _comp_holder[0])
    passes, _ = _passes(link)
    stack = comp_stack.build(comps, _comp_index, _comp_view["selected"], _comp_view["closed"],
                             comp_stack.time_of(info), key_frames,
                             [p["name"] for p in passes if not p.get("comp")], channel_frames,
                             _comp_view["opened"], _comp_view["hidden"])
    comp_stack.write(viewtools.ui_dir(link.exchange.root), stack)


def compStack(action=None, id=None, key=None, value=None, to=None, place=None,
              start=None, end=None, **rest):
    """What the Compositor view's stack sends (comp_stack.py, comp_menu.py):
    tab, select, open, whip (key's pick whip dropped on row `to`),
    clearmattes, set (a cell or a menu setting), preview (a number
    being dragged: shown, not kept), animate (a
    stopwatch: value true keys `key` now, false removes its keys), move (a
    layer onto another's row), range (a bar dragged), key (a key dragged
    from frame `from` to frame `to`), drop (a pass dragged in:
    value its name, id and place the row it went to), add (value
    pass:<name> or kind:<kind>), pass (the layer reads pass `value`),
    effect, mask, duplicate, delete (without id: the chosen row), newcomp,
    deletecomp."""
    import operandi
    comps = _load_comps()
    try:
        changed = _comp_stack_action(comps, action, id, key, value, to, place, start, end, rest)
    except ValueError as e:
        _log("compStack %s %s: %s" % (action, id, e))
        raise operandi.CommandError(str(e))
    except Exception as e:
        # Operandi shows a kit command's error only in its status line:
        # keep it in kit.log too (Leo, 2026-12-10: keys "didn't work")
        import traceback
        _log("compStack %s %s failed: %s\n%s" % (action, id, e, traceback.format_exc()))
        raise
    if changed:
        _changed()
    else:
        _comp_status()


def _comp_stack_action(comps, action, id, key, value, to, place, start, end, rest):
    """compStack's work; returns whether the comps changed."""
    global _comp_index
    from . import comp_masks, comp_stack
    if action == "tab":
        ids = [c["id"] for c in comps]
        if id in ids:
            _comp_index = ids.index(id)
        return False
    if action == "select":
        _comp_view["selected"] = id
        found = comp_stack.find(comps, id)
        if found is not None:
            _comp_index = comps.index(found[0])
            _set_panel_layer(found[0]["layers"].index(found[1]))
        return False
    prop = None
    if id and "|" in id:
        # a property row: <target id>|<key>
        id, prop = id.split("|", 1)
        key = key or prop
    if action == "open":
        found = comp_stack.find(comps, id)
        if found is not None and found[2] is not None:
            (_comp_view["opened"].add if _flag(value) else _comp_view["opened"].discard)(id)
        else:
            (_comp_view["closed"].discard if _flag(value) else _comp_view["closed"].add)(id)
            _comp_view["hidden"].discard(id)
        return False
    if action == "newcomp":
        _comp_index = compositor.new_comp(comps)
        compositor.new_layer(comps[_comp_index], "pass", "Beauty")
        return True
    tab = next((i for i, c in enumerate(comps) if c["id"] == id), None)
    if tab is not None and action in ("deletecomp", "showcomp", "set"):
        # a comp tab's menu
        _comp_index = tab
        if action == "set":
            if key != "name" or not str(value or "").strip():
                raise ValueError("a comp takes a name")
            compositor.rename_comp(comps, comps[tab], str(value).strip())
            return True
        if action == "showcomp":
            comp(action="show")
            return False
    if action == "showcomp":
        # back from a Cryptomatte pass to the comp
        comp(action="show")
        return False
    if action == "imagepanel":
        _open_panel("compImage")
        return False
    if action == "grapheditor":
        comp(action="timeline")
        return False
    if action == "deletecomp":
        if comps:
            for layer in comps[_comp_index]["layers"]:
                _comp_unkey_all(layer)
            comps.pop(_comp_index)
            _comp_index = max(0, _comp_index - 1)
        return True
    if action in ("add", "drop"):
        _comp_add(comps, value, id or None, place)
        return True
    if action == "reveal":
        _comp_reveal(comps)
        return False
    if action == "lutpanel":
        _open_panel("compLut")
        return False
    if action == "before":
        # only what is seen live: a render always has the look
        _comp_view["before"] = not _comp_view["before"]
        _send_comps(_need_live(), quiet=True)
        return False
    if action in ("keeplook", "uselook", "looktocomp", "deletelook"):
        return _comp_look(comps, action, tab, value)
    if not id:
        # a view button (Duplicate, Delete): the chosen row
        id = _comp_view["selected"]
        if not id:
            raise ValueError("choose a layer first (click its name)")
    found = comp_stack.find(comps, id)
    if found is None:
        raise ValueError("no row %s (it was removed)" % id)
    target = found[2] if found[2] is not None else found[1]
    if action == "preview":
        # a number being dragged: Octane shows it at once; the set on
        # release keeps it (one undo step, keyed when animated)
        comp_stack.set_value(comps, id, key, value)
        _comp_live[(target["id"], key)] = comp_time.get(target, key)
        _send_comps(_need_live(), quiet=True)
        return False
    if action == "set":
        _comp_live.pop((target["id"], key), None)
        comp_stack.set_value(comps, id, key, value)
        _key_value(target, key)
    elif action == "animate":
        comp_time.channel_spec(key)
        _comp_key(target, key, _flag(value))
    elif action == "move":
        comp_stack.move(comps, id, to, place)
    elif action == "range":
        if found[2] is not None:
            raise ValueError("only a layer has a bar")
        comp_time.set_range(found[1], start, end)
    elif action == "key":
        _comp_move_keys(target, rest.get("from"), rest.get("to") or to, prop)
        return False
    elif action == "keyhere":
        _comp_key_here(target, key)
    elif action == "pass":
        if found[1]["kind"] != "pass":
            raise ValueError("only a render pass layer reads a pass")
        found[1]["pass"] = _comp_pass_on(value)
    elif action == "effect":
        compositor.add_effect(found[1], value)
        _comp_view["closed"].discard(found[1]["id"])
    elif action == "copyfx":
        from . import comp_looks
        comp_looks.copy_effects(found[1], found[2])
        return False
    elif action == "pastefx":
        from . import comp_looks
        comp_looks.paste_effects(found[1])
        _comp_view["closed"].discard(found[1]["id"])
    elif action == "newmatte":
        matte = comp_stack.new_matte(comps, found[1]["id"])
        _comp_view["selected"] = matte["id"]
    elif action == "whip":
        comp_stack.whip(comps, id, key, to)
    elif action == "cryptopass":
        # Octane's Cryptomatte pass in the render view: every name in its
        # own colour, as AE's Cryptomatte shows them
        if not comp_masks.is_crypto(target):
            raise ValueError("only a Cryptomatte layer or mask has a pass")
        # the comps first: they make Octane render the pass (the service
        # turns on what a comp reads), then it can be shown
        _send_comps(_need_live(), quiet=True)
        _display(_need_live(), comp_masks.crypto_type(target))
        return False
    elif action == "clearmattes":
        if not comp_masks.is_crypto(target):
            raise ValueError("only a Cryptomatte layer or mask has mattes")
        comp_masks.set_crypto_names(target, [])
    elif action == "mask":
        mask = comp_masks.new_mask(found[1], value or "crypto")
        if mask["src"] == "crypto":
            # the matte pipette picks for the chosen row
            _comp_view["selected"] = mask["id"]
            _comp_view["closed"].discard(found[1]["id"])
        _comp_view["closed"].discard(found[1]["id"])
    elif action == "duplicate":
        _comp_view["selected"] = comp_stack.duplicate(comps, id)["id"]
    elif action == "delete":
        _comp_unkey_all(comp_stack.delete(comps, id))
        if _comp_view["selected"] == id:
            _comp_view["selected"] = None
    else:
        raise ValueError("compStack action: tab, select, open, set, animate, move, range, key, "
                         "drop, add, pass, effect, mask, duplicate, delete, newcomp, deletecomp, showcomp or "
                         "grapheditor")
    return True


def _comp_look(comps, action, tab, name):
    """A look kept or used (comp_looks.py); returns whether the comps
    changed. tab: the comp whose tab's menu it came from, else None."""
    global _comp_index
    from . import comp_looks
    if tab is not None:
        _comp_index = tab
    if action == "deletelook":
        comp_looks.delete(name)
        return False
    if action == "looktocomp":
        _comp_index = comp_looks.as_comp(comps, name)
        return True
    if not comps:
        raise ValueError("no comp yet")
    c = comps[_comp_index]
    if action == "keeplook":
        now = comp_time.at_time(comps, None, comp_time.read_query(_comp_query(), _comp_holder[0])[1]) \
            if comp_time.keyed(comps) else comps
        print("Octane: kept the look %s" % comp_looks.path_of(comp_looks.save(now[_comp_index])))
        return False
    _, gone = comp_looks.apply(c, name)
    for layer in gone:
        _comp_unkey_all(layer)
    if any(_comp_view["selected"] and str(_comp_view["selected"]).startswith(l["id"]) for l in gone):
        _comp_view["selected"] = None
    return True


def _comp_reveal(comps):
    """U, as in After Effects: the chosen layer (or every layer of the comp
    shown) folds to its values with keys; pressed again, they go too."""
    from . import comp_stack
    found = comp_stack.find(comps, _comp_view["selected"]) if _comp_view["selected"] else None
    if found is not None:
        layers = [found[1]]
    elif comps:
        layers = comps[max(0, min(len(comps) - 1, _comp_index))]["layers"]
    else:
        layers = []
    shown = [l for l in layers if l["id"] not in _comp_view["closed"]
             or (l["id"] not in _comp_view["hidden"] and comp_stack.has_keys(l))]
    for l in layers:
        _comp_view["closed"].add(l["id"])
        (_comp_view["hidden"].add if shown else _comp_view["hidden"].discard)(l["id"])


def _comp_add(comps, value, target, place):
    """A layer from the stack: value pass:<name> (or a bare pass name, as
    a drag from the render view brings it) or kind:<kind>; next to row
    `target` (above or below), else on top. Starts a comp when there is
    none."""
    global _comp_index
    from . import comp_stack
    text = str(value or "").strip()
    if not text:
        raise ValueError("add: pass:<name> or kind:<kind>")
    if not comps:
        _comp_index = compositor.new_comp(comps)
    if target:
        found = comp_stack.find(comps, target)
        if found is not None:
            _comp_index = comps.index(found[0])
            target = found[1]["id"]
    c = comps[_comp_index]
    inner = _comp_named(comps, text)
    if inner is not None:
        # a comp (from the Pre-comp menu, or dragged from the pass row)
        at = compositor.new_precomp(comps, c, inner)
    elif text.startswith("kind:"):
        at = compositor.new_layer(c, text[5:])
    else:
        name = _comp_pass_on(text[5:] if text.startswith("pass:") else text)
        at = compositor.new_layer(c, "pass", name)
    layer = c["layers"][at]
    comp_stack.place_layer(comps, _comp_index, at, target, place)
    _comp_view["selected"] = layer["id"]


def compImage(file=None):
    """An image layer on top of the shown comp (or next to the chosen
    layer): the Image… panel's Add, or a script."""
    import os
    import operandi
    from . import comp_stack
    path = os.path.expanduser(str(file or "").strip())
    if not path or not os.path.isfile(path):
        raise operandi.CommandError("No image file %s" % (path or "given"))
    comps = _load_comps()
    global _comp_index
    if not comps:
        _comp_index = compositor.new_comp(comps)
    c = comps[_comp_index]
    at = compositor.new_layer(c, "image")
    layer = c["layers"][at]
    compositor.update_layer(layer, file=path)
    found = comp_stack.find(comps, _comp_view["selected"] or "")
    comp_stack.place_layer(comps, _comp_index, at,
                           found[1]["id"] if found is not None and found[0] is c else None, "above")
    _comp_view["selected"] = layer["id"]
    _changed()
    _write_comp_stack()
    print("Octane: image layer %s" % os.path.basename(path))


def compLut(file=None):
    """A LUT file for the chosen LUT, else as a new effect of the chosen
    layer, or as an adjustment over the whole comp when none is chosen: the
    Choose LUT File… panel's button, or a script."""
    import operandi
    from . import comp_stack
    comps = _load_comps()
    try:
        found = comp_stack.find(comps, _comp_view["selected"] or "")
        layer, child = (found[1], found[2]) if found is not None else (None, None)
        target = next((t for t in (child, layer) if t is not None and t.get("kind") == "lut"), None)
        if target is None:
            # checked before anything is made
            comp_menu.set_look_field({}, "file", file)
            if not str(file or "").strip():
                raise ValueError("Choose a LUT file (.cube) first")
            if layer is not None and layer["kind"] in compositor.SOURCES:
                target = compositor.add_effect(layer, "lut")
                _comp_view["closed"].discard(layer["id"])
            else:
                _comp_add(comps, "kind:lut", layer["id"] if layer is not None else None, "above")
                target = comp_stack.find(comps, _comp_view["selected"])[1]
        comp_menu.set_look_field(target, "file", file)
    except ValueError as e:
        raise operandi.CommandError(str(e))
    _changed()
    _write_comp_stack()
    print("Octane: LUT %s" % (target["file"] or "(none)"))


def _config_looks():
    """The looks of the OCIO config the scene or the panel names."""
    import os
    import operandi
    from . import renderer_settings as rs
    config = ""
    try:
        config = operandi.query(rs.SETTING, renderer=rs.RENDERER, key=rs.OCIO_CONFIG) or ""
    except Exception:
        pass
    config = os.path.expanduser(str(config or _panel_text("ocioConfig") or "").strip())
    if config != _config_looks_read[0]:
        info = ocio.read(config) if config else {}
        _config_looks_read[:] = [config, [n for n in ocio.look_choices(info) if n not in (ocio.NONE, ocio.VIEW_LOOK)]]
    return _config_looks_read[1]


_config_looks_read = [None, []]


def _comp_named(comps, text):
    """The comp a value names: comp:<id>, or a comp's name; else None."""
    if text.startswith("comp:"):
        found = next((c for c in comps if c["id"] == text[5:]), None)
        if found is None:
            raise ValueError("no comp %s" % text[5:])
        return found
    return next((c for c in comps if c["name"].lower() == text.lower()), None)


def _comp_pass_on(name):
    """A pass for a layer, by name: when Octane doesn't render it yet, its
    switch in the render passes settings goes on (comp_schema.py). Returns
    the name the layer keeps."""
    from . import comp_schema
    from . import pages as cfg
    name = str(name or "").strip()
    from . import comp_stack
    if any(c["name"].lower() == name.lower() for c in _comps or ()) or name.lower().startswith("comp "):
        raise ValueError(comp_stack.NO_PRECOMP)
    rendered = [p["name"] for p in _passes(_need_live())[0] if not p.get("comp")]
    if any(r.lower() == name.lower() for r in rendered):
        return name
    a = comp_schema.aov(name)
    if a is None:
        raise ValueError("Octane has no pass %s" % name)
    switch = comp_schema.pass_switch(name, cfg.FIELDS["passes"])
    if switch:
        settings(page="passes", action="apply", **{switch: "true"})
        print("Octane: pass %s turned on for the compositor" % a[1])
    elif a[2] not in (0, 43):
        print("Octane: turn on the %s pass in Octane to see it in the comp" % a[1])
    return a[1]


def _comp_key_here(target, key):
    """◆ of a property row: a key at the current time, or, when there is
    one, it goes (the last one takes the value's animation with it)."""
    import operandi
    comp_time.channel_spec(key)
    if key not in (target.get("keys") or ()):
        _comp_key(target, key, True)
        return
    holder = _comp_holder_id()
    name = comp_time.channel(target["id"], key)
    answer = _comp_query()
    frame, _, _ = comp_time.read_query(answer, holder)
    frames = comp_time.channel_keys(answer, holder).get(name, [])
    here = [f for f in frames if frame is not None and abs(f - float(frame)) < 1e-6]
    if not here:
        _key_value(target, key)
        return
    if len(frames) == 1:
        _comp_key(target, key, False)
        return
    operandi.run("operandi.key.select", keys="%s:%s@%g" % (holder, name, here[0]), mode="replace")
    operandi.run("operandi.key.delete")


def _comp_move_keys(target, frm, to, only=None):
    """A key dragged in the stack's timeline: the keys of every animated
    value of the row at frame `frm` go to frame `to` (only: one value's,
    from its property row)."""
    import operandi
    if frm is None or to is None:
        raise ValueError("key: from and to frames")
    holder = _comp_holder_id()
    if holder is None or not target.get("keys"):
        return
    frm, to = float(frm), float(to)
    have = comp_time.channel_keys(_comp_query(), holder)
    names = [comp_time.channel(target["id"], k) for k in target["keys"] if only in (None, k)]
    keys = ",".join("%s:%s@%g" % (holder, n, frm) for n in names
                    if any(abs(f - frm) < 1e-6 for f in have.get(n, ())))
    if not keys:
        return
    operandi.run("operandi.key.select", keys=keys, mode="replace")
    operandi.run("operandi.key.move", frames="%g" % (to - frm))


def _comp_status():
    import operandi
    panel_set = getattr(operandi, "panel_set", None)
    if panel_set is None:
        return
    try:
        _write_comp_stack()
    except Exception:
        pass
    try:
        panel_set("octane_bridge.comp", "status", "\n".join(compositor.describe(_comps or [], _comp_index)))
        panel_set("octane_bridge.comp", "comp", _comp_index + 1)
    except Exception:
        pass


def _changed():
    store, camera = _store(), _render_camera()
    store.save(camera, _comps)
    _comps_kept[0] = (camera, store.text(camera))
    _send_comps(_need_live())
    _comp_status()


def _index(value, count, default):
    """A 1-based panel number as a list index, kept in range."""
    try:
        i = int(float(value)) - 1
    except (TypeError, ValueError):
        i = default
    return max(0, min(count - 1, i)) if count else 0


def _choice(value, names):
    """A choice field's index or a name, as the name."""
    if value is None or value == "":
        return None
    try:
        return names[int(float(value))]
    except (ValueError, IndexError):
        return value if value in names else None


def comp(action="show", name=None, comp=None, path=None, start=None, end=None, step="1"):
    """The comps: new (name), delete, show (in the render view), on, off,
    list, types (Octane writes the layer nodes it has), ae (writes the
    comps for After Effects to path, by default <frames>.comps.json beside
    the panel's Animation Files, for frames start..end in seconds); comp
    is its number (1 = the first)."""
    global _comp_index
    import os
    import operandi
    comps = _load_comps()
    if action == "new":
        _comp_index = compositor.new_comp(comps, name or None)
        compositor.new_layer(comps[_comp_index], "pass", "Beauty")
        _changed()
        print("Octane: comp %s" % comps[_comp_index]["name"])
        return
    if action == "types":
        # Octane lists its output AOV layer nodes and blend modes.
        _need_live().send({"op": "complayertypes"})
        print("Octane: writes the layer kinds it has to %s" % os.path.join(_need_live().exchange.out, "comp_layers.json"))
        return
    if action == "ae":
        _comps_for_ae(comps, path, start, end, step)
        return
    if not comps:
        if action == "list":
            _comp_status()
            return
        raise operandi.CommandError("No comps yet: comp action:new starts one")
    _comp_index = _index(comp, len(comps), _comp_index)
    c = comps[_comp_index]
    if action == "delete":
        for layer in comps.pop(_comp_index)["layers"]:
            _comp_unkey_all(layer)
        _comp_index = max(0, _comp_index - 1)
        _changed()
    elif action in ("on", "off"):
        c["on"] = action == "on"
        _changed()
    elif action == "show":
        # The n-th comp is Octane's pass 10000 + n - 1 (the service).
        _display(_need_live(), 10000 + _comp_index)
        _comp_status()
        print("Octane: showing comp %s" % c["name"])
    elif action == "list":
        _comp_status()
        print("\n".join(compositor.describe(comps, _comp_index)))
    elif action == "timeline":
        # the keys live on the render camera: select it, show them
        holder = _comp_holder_id(create=True)
        operandi.run("select.item", item=holder)
        if operandi.run("operandi.panel.popover", check=False, panel="graphEditor") is False:
            operandi.run("layout.window", hash="graphEditor")
        print("Octane: the comps' keys are on the render camera (timeline, graph editor)")
    else:
        raise operandi.CommandError("comp action: new, delete, show, on, off, list or timeline")


def compLayer(action="add", comp=None, layer=None, kind=None, renderPass=None,
              blend=None, opacity=None, amount=None, on=None, value=None, start=None, end=None,
              pin=None, file=None, effect=None, matte=None, matteMode=None, pinValue=None):
    """A layer of a comp: add (on top), update, remove, up, down, key
    (keys `value` at the current time: opacity, amount or on), unkey
    (removes that value's keys, keeping the value now), range (start and
    end frames, empty for open), pin (an Octane pin of the layer by name:
    pinValue, empty for Octane's default), effect (adds an effect of `kind`
    inside the layer: it changes only this layer), uneffect (removes
    effect number `effect`), matte (layer number `matte` becomes the
    track matte, 0 releases it; matteMode alpha, alpha inverted, luma or
    luma inverted). layer is its number (1 = the bottom); kind, blend,
    renderPass: a name or the panel's index; opacity in percent."""
    global _comp_index
    import operandi
    comps = _load_comps()
    if not comps:
        raise operandi.CommandError("No comps yet: comp action:new starts one")
    _comp_index = _index(comp, len(comps), _comp_index)
    c = comps[_comp_index]
    _load_layer_types()
    kind = _choice(kind, compositor.KIND_NAMES)
    blend = compositor.blend_name(blend) if blend not in (None, "") else None
    renderPass = _comp_pass_name(renderPass)
    values = {"kind": kind, "pass": renderPass or None, "blend": blend,
              "opacity": None if opacity in (None, "") else float(opacity) / 100.0,
              "amount": None if amount in (None, "") else float(amount),
              "on": None if on in (None, "") else _flag(on), "file": file}
    layers = c["layers"]
    if action == "add":
        at = compositor.new_layer(c, kind or "pass", values["pass"] or "Beauty",
                                  blend or "Normal", 1.0 if values["opacity"] is None else values["opacity"],
                                  values["amount"])
        _set_panel_layer(at)
    else:
        if not layers:
            raise operandi.CommandError("Comp %s has no layers" % c["name"])
        i = _index(layer, len(layers), len(layers) - 1)
        if action == "update":
            compositor.update_layer(layers[i], **values)
            _key_changed(layers[i], values)
        elif action in ("key", "unkey"):
            _comp_key(layers[i], _choice(value, comp_time.KEYABLE_NAMES) or "opacity", action == "key")
        elif action == "range":
            comp_time.set_range(layers[i], "" if start is None else start, "" if end is None else end)
        elif action == "remove":
            _comp_unkey_all(layers.pop(i))
        elif action in ("up", "down"):
            _set_panel_layer(compositor.move_layer(c, i, 1 if action == "up" else -1))
        elif action in ("pin", "effect", "uneffect", "matte"):
            _layer_extra(action, layers, i, kind, pin, pinValue, effect, matte,
                         _choice(matteMode, comp_masks.MATTE_MODES), amount)
        else:
            raise operandi.CommandError("compLayer action: add, update, remove, up, down, key, unkey, "
                                        "range, pin, effect, uneffect or matte")
    _changed()


def _layer_extra(action, layers, i, kind, pin, value, effect, matte, mode, amount):
    """compLayer's pin, effect, uneffect and matte (compositor.py,
    comp_masks.py)."""
    import operandi
    from . import comp_masks
    try:
        if action == "pin":
            if not pin:
                raise ValueError("pin: the name of one of the layer's Octane pins")
            compositor.set_pin(layers[i], pin, value)
        elif action == "effect":
            compositor.add_effect(layers[i], kind or "brightness", amount)
        elif action == "uneffect":
            fx = layers[i].get("effects") or []
            if not fx:
                raise ValueError("the layer has no effects")
            fx.pop(_index(effect, len(fx), len(fx) - 1))
        else:
            n = int(float(matte or 0))
            comp_masks.set_matte(layers, i, None if n <= 0 else n - 1, mode or "alpha")
    except ValueError as e:
        raise operandi.CommandError(str(e))


def compMask(action="add", comp=None, layer=None, mask=None, source=None, maskMode=None,
             invert=None, feather=None, expand=None, maskOpacity=None, cryptoType=None,
             mattes=None, box=None, maskOn=None, pickName=None, how=None):
    """A layer's masks, as in After Effects: add (source crypto, rect or
    ellipse), update, remove, pick (a Cryptomatte name: how replace, add or
    remove). maskMode add, subtract, intersect or difference; feather and
    expand in pixels; maskOpacity in percent; cryptoType material or
    object; mattes: names, comma separated; box: left top
    right bottom, 0..1 from the top left. layer and mask are numbers
    (1 = the first)."""
    global _comp_index
    import operandi
    from . import comp_masks
    comps = _load_comps()
    if not comps:
        raise operandi.CommandError("No comps yet: comp action:new starts one")
    _comp_index = _index(comp, len(comps), _comp_index)
    layers = comps[_comp_index]["layers"]
    if not layers:
        raise operandi.CommandError("Comp %s has no layers" % comps[_comp_index]["name"])
    target = layers[_index(layer, len(layers), len(layers) - 1)]
    values = {"mode": _choice(maskMode, comp_masks.MASK_MODES),
              "invert": None if invert in (None, "") else _flag(invert),
              "feather": feather, "expand": expand,
              "opacity": None if maskOpacity in (None, "") else float(maskOpacity) / 100.0,
              "type": _choice(cryptoType, sorted(comp_masks.CRYPTO_TYPES)), "mattes": mattes, "box": box,
              "on": None if maskOn in (None, "") else _flag(maskOn)}
    source = _choice(source, comp_masks.MASK_SOURCES)
    try:
        if action == "add":
            comp_masks.new_mask(target, source or "crypto", **values)
        else:
            masks = target.get("masks") or []
            if not masks:
                raise ValueError("the layer has no masks: compMask action:add makes one")
            m = masks[_index(mask, len(masks), len(masks) - 1)]
            if action == "update":
                comp_masks.update_mask(m, **values)
            elif action == "pick":
                if m["src"] != "crypto" or not pickName:
                    raise ValueError("pick: a Cryptomatte mask and the picked name")
                comp_masks.pick(m, pickName, _choice(how, ("replace", "add", "remove")) or "replace")
            elif action == "remove":
                masks.remove(m)
                if not masks:
                    target.pop("masks", None)
            else:
                raise ValueError("compMask action: add, update, remove or pick")
    except ValueError as e:
        raise operandi.CommandError(str(e))
    _changed()


def _comp_pass_name(value):
    """The panel's pass drop-down sends an index into Octane's passes; a
    command line may give the name."""
    if value is None or value == "":
        return None
    try:
        i = int(float(value))
    except (TypeError, ValueError):
        return value
    names = _comp_panel["names"] or ["Beauty"]
    return names[i] if 0 <= i < len(names) else None


def _comp_key(layer, key, on):
    """Keys `key` of the layer (or effect or mask) at the current time
    (on), or removes its keys and keeps the value it has now."""
    import operandi
    name = comp_time.channel(layer["id"], key)
    keys = layer.setdefault("keys", [])
    holder = _comp_holder_id(create=on)
    if on:
        _, kind, lo, hi = comp_time.channel_spec(key)
        value = _num(comp_time.get(layer, key))
        if key not in keys:
            args = {"item": holder, "name": name, "type": kind, "default": value}
            if lo is not None:
                args.update(min=lo, max=hi)
            operandi.run("operandi.rig.userChannelAdd", **args)
            keys.append(key)
        operandi.run("operandi.rig.userChannelSet", item=holder, name=name, value=value)
        operandi.set_key(holder, name)
        return
    if key in keys:
        _, now = _comp_now()
        if now.get(name) is not None:
            comp_time.put(layer, key, now[name])
        keys.remove(key)
        if holder is not None:
            operandi.run("operandi.rig.userChannelRemove", check=False, item=holder, name=name)
    if not keys:
        layer.pop("keys", None)


def _comp_unkey_all(layer):
    for t in [layer] + list(layer.get("effects") or ()) + list(layer.get("masks") or ()):
        for key in list(t.get("keys", ())):
            _comp_key(t, key, False)


def _key_changed(layer, values):
    """An animated value changed: keyed at the current time, as Auto Key
    does for animated channels."""
    for key in layer.get("keys", ()):
        if values.get(key) is not None:
            _key_value(layer, key)


def _key_value(target, key):
    """Keys `key` of a layer, effect or mask at the current time when it
    is animated (a value set in the stack or a menu)."""
    import operandi
    if key not in (target.get("keys") or ()):
        return
    holder = _comp_holder_id()
    if holder is None:
        return
    name = comp_time.channel(target["id"], key)
    operandi.run("operandi.rig.userChannelSet", item=holder, name=name,
                 value=_num(comp_time.get(target, key)))
    operandi.set_key(holder, name)


def _num(v):
    if isinstance(v, bool):
        return 1 if v else 0
    return float(v)


_comp_panel = {"names": None}      # the comp panel's pass drop-down, as last filled


def _sync_comp_panel(passes):
    """The comp panel's Pass drop-down: Octane's passes."""
    import operandi
    choices = getattr(operandi, "panel_choices", None)
    if choices is None:
        return
    names = [p["name"] for p in passes]
    if names != _comp_panel["names"]:
        choices("octane_bridge.comp", "renderPass", names)
        _comp_panel["names"] = names


# -- Octane's settings of Operandi's lights (light_settings.py; Properties > Octane) ---

_tags_moved = set()      # (light id, tag) turned into channels in this session


def _light_tag(item):
    import operandi
    try:
        return light_settings.decode(operandi.tag(int(item), light_settings.TAG))
    except Exception:
        return {}


def _load_light_values(link):
    """Every light's values from an older kit (their octaneLight tags) for
    the sync."""
    import operandi
    try:
        tagged = operandi.items(tag=light_settings.TAG)
    except Exception:
        return
    link.sync.light_values = {str(i["id"]): v for i in tagged for v in [_light_tag(i["id"])] if v}


def _light_channels(item):
    """The names of the kit's channels a light has."""
    import operandi
    names = [light_settings.PREFIX + k for k in light_settings.KEYS]
    states = operandi.query("operandi.channel.state", channels=",".join("%s:%s" % (item, n) for n in names))
    return {s["channel"].split(":", 1)[1] for s in states if s.get("value") is not None}


def _move_light_tags(link):
    """An older kit's values become channels of their lights, in one undo
    step. Once for each: after an undo the tag counts as it did."""
    import operandi
    moving = {}
    for item, kept in link.sync.light_values.items():
        mark = (item, light_settings.encode(kept))
        if mark not in _tags_moved and any(k not in light_settings.OWN for k in kept):
            _tags_moved.add(mark)
            moving[item] = kept
    if not moving:
        return
    try:
        with _one_undo("Octane Light Values to Channels"):
            for item, kept in moving.items():
                # a channel set since is newer than the tag
                there = _light_channels(item)
                old = {k: v for k, v in kept.items() if light_settings.PREFIX + k not in there}
                for name, args in light_settings.channel_lines(item, old, there):
                    operandi.run(name, **args)
                rest = {k: v for k, v in kept.items() if k in light_settings.OWN}
                operandi.set_tag(int(item), light_settings.TAG, light_settings.encode(rest))
    except Exception as e:      # the tags still count
        _log("light values stay in their tags: %s" % e)
    _load_light_values(link)
    link.refresh()


ITEM_TAGS_EVERY = 0.5
_item_tags_at = [0.0]


def _follow_item_tags(link, now=None):
    """An undo or another scene changes the lights' and objects' kept values
    without a command of the kit: the live tick reads them again. A new
    scene counts its items from the start, so a light there would take on
    the values of the one with its number before."""
    import time
    now = time.time() if now is None else now
    if now - _item_tags_at[0] < ITEM_TAGS_EVERY:
        return
    _item_tags_at[0] = now
    before = (link.sync.light_values, link.sync.link_masks)
    _load_light_values(link)
    _load_link_masks(link)
    if before != (link.sync.light_values, link.sync.link_masks):
        _link_panel["ids"] = None
        link.refresh()
    _move_light_tags(link)


def light(action="apply", **values):
    """Octane's settings of the selected lights: action:apply sets the
    given ones in the lights' channels (the rows in Properties > Octane),
    reset removes them all, which goes back to Operandi's own."""
    import operandi
    lights = [i for i in operandi.items() if i.get("selected") and i.get("kind") == "light"]
    if not lights:
        raise operandi.CommandError("Select a light first")
    if action not in ("apply", "reset"):
        raise operandi.CommandError("action: apply or reset")
    try:
        vals = light_settings.parse(values)
    except ValueError as e:
        raise operandi.CommandError("%s: a number (or true/false)" % e)
    own = [k for k in vals if k in light_settings.OWN]
    if own:
        raise operandi.CommandError("%s: set it on the light itself" % ", ".join(own))
    with _one_undo("Octane Light"):
        for item in lights:
            there = _light_channels(item["id"])
            if action == "apply":
                for name, args in light_settings.channel_lines(item["id"], vals, there):
                    operandi.run(name, **args)
                continue
            for name in sorted(there):
                operandi.run("operandi.rig.userChannelRemove", item=int(item["id"]), name=name)
            if _light_tag(item["id"]):
                operandi.set_tag(int(item["id"]), light_settings.TAG, "")
    if _live is not None:
        _load_light_values(_live)
        _live.refresh()
    print("Octane light %s: %s" % (", ".join(i.get("name") or str(i["id"]) for i in lights),
                                   light_settings.describe(vals) if action == "apply" else "Operandi's values"))


# -- light linking (light_link.py; panel "linking") --------------------------

_link_panel = {"ids": None}       # the objects the panel shows


def _selected_meshes():
    """[(id, name)] of the selected objects the live link sends."""
    import operandi
    full = _live.full if _live is not None else None
    meshes = {str(m.get("id")) for m in (full or {}).get("meshes") or []}
    return [(str(i["id"]), i.get("name", "")) for i in operandi.items()
            if i.get("selected") and str(i.get("id")) in meshes]


def _link_tag(item):
    import operandi
    try:
        return light_link.decode(operandi.tag(int(item), light_link.TAG))
    except Exception:
        return None


def _load_link_masks(link):
    """Every object's kept light linking (their octaneLightLink tags)."""
    import operandi
    try:
        tagged = operandi.items(tag=light_link.TAG)
    except Exception:
        return
    link.sync.link_masks = {str(i["id"]): m for i in tagged for m in [_link_tag(i["id"])]
                            if m is not None}


def _sync_link_panel():
    """The Light Linking panel follows the selection: the first selected
    object's mask."""
    import operandi
    if getattr(operandi, "panel_set", None) is None:
        return
    sel = _selected_meshes()
    ids = [i for i, _n in sel]
    if ids == _link_panel["ids"]:
        return
    _link_panel["ids"] = ids
    panel = "octane_bridge.linking"
    if not sel:
        operandi.panel_set(panel, "status", "Select objects to see which lights light them.")
        return
    mask = _link_tag(sel[0][0])
    for key, on in light_link.switches(light_link.ALL if mask is None else mask).items():
        operandi.panel_set(panel, key, on)
    more = " (and %d more)" % (len(sel) - 1) if len(sel) > 1 else ""
    operandi.panel_set(panel, "status", "%s%s: %s" % (sel[0][1] or "Object", more,
                                                      light_link.describe(mask)))


def lightLink(action="apply", **values):
    """Light linking of the selected objects: action:apply keeps the
    panel's switches (sunlight, environment, light passes 1-20) in each
    object and sends them as its light pass mask, reset lights them by
    every light again, open shows the panel."""
    import operandi
    if action == "open":
        _open_panel("linking")
        _link_panel["ids"] = None
        _sync_link_panel()
        return
    link = _need_live()
    sel = _selected_meshes()
    if not sel:
        raise operandi.CommandError("Select objects first (the live link must have seen them)")
    if action == "reset":
        mask = None
    elif action == "apply":
        try:
            mask = light_link.parse(values)
        except ValueError as e:
            raise operandi.CommandError("%s: true or false" % e)
        mask = None if mask == light_link.ALL else mask
    else:
        raise operandi.CommandError("action: apply, reset or open")
    for item, _name in sel:
        operandi.set_tag(int(item), light_link.TAG, light_link.encode(mask))
        if mask is None:
            link.sync.link_masks.pop(item, None)
        else:
            link.sync.link_masks[item] = mask
    link.refresh()
    _link_panel["ids"] = None
    _sync_link_panel()
    print("Octane light linking, %d object(s): %s" % (len(sel), light_link.describe(mask)))


# -- ORBX proxies and their inputs (proxies.py; Properties > Octane of a mesh) --

_proxy_docs = {}            # mesh id (text) -> its octaneProxy tag, decoded
_proxy_heard = [True]       # an item changed since the tags were read
_proxy_due = [0.0]          # when to read them again when Operandi doesn't tell
_proxy_tells = [False]
_proxy_new = set()          # ids of items just added (a duplicate comes without channels)
_proxy_saves = []           # [(gen, sent, mesh id to use it on, file)]
_proxy_wait = []            # [(gen, sent, mesh ids, file)] questions to Octane


def _hear_proxies():
    """Operandi tells when an item's settings change (also by undo)."""
    import operandi
    kit = _kit.id if _kit else "octane_bridge"

    def heard(event):
        _proxy_heard[0] = True
        if event.get("kind") == "item_added" and event.get("cause") not in ("undo", "redo", "load"):
            _proxy_new.update(str(i) for i in event.get("items") or [])
    try:
        operandi.on("item_changed", heard, what="channels", kit=kit)
        for kind in ("item_added", "item_removed", "scene_loaded"):
            operandi.on(kind, heard, kit=kit)
    except Exception:           # the tests' stand-ins, an older Operandi
        return
    _proxy_tells[0] = True


def _read_proxy_docs():
    import operandi
    out = {}
    for i in operandi.items(tag=proxies.TAG):
        text = (i.get("tags") or {}).get(proxies.TAG)
        doc = proxies.decode(operandi.tag(int(i["id"]), proxies.TAG) if text is None else text)
        if doc:
            out[str(i["id"])] = doc
    return out


def _proxy_states(docs):
    """What the inputs' channels hold now (operandi.channel.state)."""
    import operandi
    names = proxies.query_channels(docs)
    states = operandi.query("operandi.channel.state", channels=",".join(names)) if names else []
    if any(s.get("state") == "driven" for s in states):
        # a wired channel's own value is what it was before the wire: what
        # arrives there says the rig
        states = proxies.with_wires(states, operandi.query("operandi.rig.query").get("pieces"))
    return states


def _fill_copies():
    """Operandi's Duplicate copies a mesh's tags but not its user channels:
    a new mesh with an ORBX gets its input channels here, with the values
    of the mesh it was copied from. An instance stays without: it follows
    its source."""
    import operandi
    new = [i for i in sorted(_proxy_new) if i in _proxy_docs]
    _proxy_new.clear()
    if not new:
        return
    names = {str(i["id"]): i.get("name", "") for i in operandi.items()}
    follows = {str(m["id"]) for m in _live.scene.snapshot().get("meshes") or []
               if m.get("instance_of") is not None}
    values = {s.get("channel"): s.get("value") for s in _proxy_states(_proxy_docs)}
    for item in new:
        doc = _proxy_docs[item]
        if (not doc["inputs"] or item in follows
                or any(values.get(c) is not None for c in proxies.query_channels({item: doc}))):
            continue
        source = proxies.copied_from(item, _proxy_docs, values, names)
        with _one_undo("Copy ORBX Values"):
            for e in doc["inputs"]:
                lines = proxies.add_lines(e)
                held = [values.get("%s:%s" % (source, c)) for c in proxies.channels(e)]
                if source is not None and None not in held:
                    lines += proxies.set_lines(e, held if len(held) > 1 else held[0])
                    taken = values.get("%s:%s" % (source, e.get("from")))
                    if taken:
                        lines += proxies.link_line(e, taken)
                for name, args in lines:
                    operandi.run(name, item=int(item), **args)


def _load_proxies(link):
    """Every mesh's ORBX and the values on its inputs, for the sync."""
    global _proxy_docs
    try:
        _proxy_docs = _read_proxy_docs()
        link.sync.proxies = proxies.resolve(_proxy_docs, _proxy_states(_proxy_docs))
        _loose_materials(link)
    except Exception:
        return
    _proxy_heard[0] = False


def _loose_materials(link):
    """The materials the inputs name that no shown mesh has: Operandi's
    snapshot leaves those out, so their plain values come from the Shader
    Tree (its images and layers only from a shown mesh)."""
    import operandi
    from . import materials
    shown = set((link.full or {}).get("materials") or {})
    names = link.sync.proxy_tags(link.full) - shown
    if not names:
        link.sync.loose_materials = {}
        return
    layers = operandi.query("operandi.shader.tree").get("layers") or []
    kit_layers = (link.full or {}).get("kit_layers") or {}
    out = {}
    for tag in names:
        groups = [l["layer"] for l in layers if l.get("tag") == tag and l.get("enable", True)]
        for l in layers:
            if l.get("parent") not in groups or not l.get("enable", True):
                continue
            kit = kit_layers.get(str(l["layer"]))
            if kit and not materials.model_of(kit):
                out[tag] = {"kit_layer": l["layer"]}
                break
            if l.get("type") == "Material":
                states = operandi.query("operandi.channel.state", layer=l["layer"])
                out[tag] = proxies.layer_values({s["channel"].rsplit(":", 1)[1]: s.get("value") for s in states})
                if kit:     # its Shading Model
                    out[tag]["shader"] = {k: kit[k] for k in ("kind", "version", "values")}
                break
    link.sync.loose_materials = out


def _follow_proxies(link):
    """On every tick: the files when an item changed, the values always (a
    key or a wire moves them without an edit). Only a value goes to Octane
    by itself; another file or copy goes with the next scene."""
    global _proxy_docs
    import time
    files = {k: d["file"] for k, d in _proxy_docs.items()}
    now = time.monotonic()
    due = now >= _proxy_due[0]
    if _proxy_heard[0] or (not _proxy_tells[0] and due):
        _proxy_heard[0], _proxy_due[0] = False, now + 2.0
        _proxy_docs = _read_proxy_docs()
        _fill_copies()
    if not _proxy_docs and not link.sync.proxies:
        return
    values = proxies.resolve(_proxy_docs, _proxy_states(_proxy_docs))
    changed = values != link.sync.proxies
    link.sync.proxies = values
    # a named material may have left the scene with its last shown mesh
    hidden = link.sync.proxy_tags(link.full) - set((link.full or {}).get("materials") or {})
    if changed or ((hidden or link.sync.loose_materials) and due):
        _proxy_due[0] = now + 2.0       # a material nobody shows tells nothing
        before = link.sync.loose_materials
        _loose_materials(link)
        if before != link.sync.loose_materials:
            link.refresh()
    if not changed:
        return
    ops = link.sync.proxy_ops() if files == {k: d["file"] for k, d in _proxy_docs.items()} else None
    if ops is None:
        link.refresh()
    elif ops:
        link.exchange.send(ops)


def _proxies_at(frames):
    """The proxies' values (as Sync.proxies) at each of `frames`. Keys are
    read from their curves; what a wire moves needs the document at that
    frame, so the time goes there for the moment of reading and back."""
    import operandi
    states = _proxy_states(_proxy_docs)
    if not proxies.driven(_proxy_docs, states):
        curves = operandi.query("operandi.anim.query", channels=",".join(proxies.query_channels(_proxy_docs)),
                                frames=",".join("%.9g" % f for f in frames)).get("channels")
        return [proxies.at_frame(_proxy_docs, states, curves, float("%.9g" % f)) for f in frames]
    here = operandi.query("operandi.anim.query").get("frame")
    out = []
    try:
        for f in frames:
            operandi.run("operandi.time.set", frame="%.9g" % f)
            out.append(proxies.resolve(_proxy_docs, _proxy_states(_proxy_docs)))
    finally:
        operandi.run("operandi.time.set", frame=here)
    return out


def _proxy_ops_at(link, frames):
    """The proxyinputs op of each frame."""
    was, out = link.sync.proxies, []
    try:
        for now in _proxies_at(frames):
            link.sync.proxies = now
            out.append(link.sync.proxy_op_now())
    finally:
        link.sync.proxies = was
    return out


def _proxy_keys(frames):
    """For timeline.sample: the values of the proxies' inputs that move."""
    link = _live
    if link is None or not link.sync.proxy_users or not link.sync.proxies:
        return []
    now = link.sync.proxy_op_now()
    moving = any(p.get("moving") for p in link.sync.proxies.values())
    return proxies.keys(now, _proxy_ops_at(link, frames) if moving else [now for _f in frames])


def _proxies_by_frame(link, frames):
    """{frame: [proxyinputs op]} when keys or wires move a proxy's values."""
    if not any(p.get("moving") for p in link.sync.proxies.values()):
        return {}
    return {f: [op] for f, op in zip(frames, _proxy_ops_at(link, frames)) if op["items"]}


def _proxy_items(item=None):
    """[(id, name)] of the mesh given, or of the selected ones."""
    import operandi
    listed = [i for i in operandi.items() if i.get("kind", "mesh") == "mesh"]
    if item not in (None, ""):
        listed = [i for i in listed if str(i["id"]) == str(item)]
    else:
        listed = [i for i in listed if i.get("selected")]
    if not listed:
        raise operandi.CommandError("Select a mesh first")
    return [(int(i["id"]), i.get("name", "")) for i in listed]


def _proxy_doc(item):
    """The mesh's proxy; one from a scene of Octane's plug-in counts too."""
    import operandi
    doc = proxies.decode(operandi.tag(item, proxies.TAG))
    if doc is None and _live is not None and _live.sync.plugin is not None:
        px = (_live.sync.plugin.mesh_settings().get(item) or {}).get("proxy")
        doc = {"file": px["file"], "inputs": []} if px else None
    return doc


def _ask_proxy_inputs(ids, file):
    """Asks Octane what the ORBX leaves open; _proxy_result makes the channels."""
    import time
    link = _need_live()
    if not link.exchange.service_alive():
        print("Octane: open Octane and the live link, then Read Inputs shows what %s leaves open"
              % os.path.basename(file))
        return
    if _timer is None:
        live("true")
    gen = link.exchange.gen + 1
    link.send({"op": "proxyinfo", "gen": gen, "file": os.path.expanduser(file)})
    _proxy_wait.append((gen, time.time(), list(ids), file))


def _proxy_result():
    import time
    gen, sent, ids, file = _proxy_wait[0]
    doc = proxies.report(os.path.join(_live.exchange.out, "proxy_inputs.json"))
    if doc is None or doc.get("gen") != gen:
        if time.time() - sent > 60.0:
            _proxy_wait.pop(0)
            print("Octane: no answer about %s (the bridge script in Octane must be %s or newer)"
                  % (os.path.basename(file), proxies.SERVICE))
        elif doc is not None and (doc.get("gen") or 0) > gen:
            _proxy_wait.pop(0)      # two questions in one go: the later one answered
            _ask_proxy_inputs(ids, file)
        return
    _proxy_wait.pop(0)
    if doc.get("error"):
        print("Octane: %s: %s" % (os.path.basename(file), doc["error"]))
        return
    for item in ids:
        _take_inputs(item, file, doc.get("inputs"))


def _one_undo(name):
    """The block's changes as one undo step, where Operandi has that."""
    import contextlib
    import operandi
    group = getattr(operandi, "undo_group", None)
    return group(name) if group else contextlib.nullcontext()


def _take_inputs(item, file, found):
    """Gives the mesh a user channel for each input of its ORBX."""
    import operandi
    doc = proxies.decode(operandi.tag(item, proxies.TAG)) or {}
    old = doc.get("inputs") or []
    inputs, skipped = proxies.from_report(found, old)
    # channels there now: a copy of the mesh may lack them, and one without
    # a tag is left over (its input isn't known any more)
    names = proxies.query_channels({item: {"inputs": inputs}})
    states = {s.get("channel").split(":", 1)[1]: s
              for s in (operandi.query("operandi.channel.state", channels=",".join(names)) if names else [])
              if s.get("value") is not None}
    there = {c.split(".")[0] for c in states}
    kept = {i["channel"]: i for i in old if set(proxies.bases(i)) <= there}
    stay = {c for i in inputs for c in proxies.bases(i)}
    remove = "operandi.rig.userChannelRemove"
    linked = {}
    alike = proxies.matches(inputs, _mesh_materials(item))
    with _one_undo("Read ORBX Inputs"):
        for i in old:
            for c in proxies.bases(i):
                if c not in stay:
                    operandi.run(remove, check=False, item=item, name=c)
        for i in inputs:
            was = kept.get(i["channel"])
            if was and proxies.bases(was) == proxies.bases(i):
                # the file has another value now: a channel nobody changed
                # shows that one, a changed, keyed or wired one stays
                for c, value in proxies.new_start(was, i, states):
                    operandi.run("operandi.rig.userChannelSet", item=item, name=c, value=value)
                continue
            for c in proxies.bases(i):
                if c in there:
                    operandi.run(remove, check=False, item=item, name=c)
            for name, args in proxies.add_lines(i):
                operandi.run(name, item=item, **args)
            leader = proxies.followed(i, doc.get("follow")) if proxies.can_follow(i) else None
            if leader:
                linked[i["name"]] = "=" + leader
                for name, args in proxies.follow_lines(i, leader):
                    operandi.run(name, item=item, **args)
            elif i.get("from"):
                # a colour named like a material of the mesh takes its colour
                source = alike.get(i["name"])
                if source:
                    linked[i["name"]] = source
                    for name, args in proxies.link_line(i, source):
                        operandi.run(name, item=item, **args)
        operandi.set_tag(item, proxies.TAG, proxies.encode(dict(doc, file=file, inputs=inputs)))
    _proxy_heard[0] = True
    print("Octane: %s has %s%s" % (
        os.path.basename(file),
        "the inputs " + ", ".join(i["name"] for i in inputs) if inputs
        else "no inputs (Material In, Texture In, Float In) to change",
        "; not to be set from Operandi: " + ", ".join(skipped) if skipped else ""))
    if linked:
        print("Octane: from the mesh's materials: " + ", ".join(
            n if n == v else "%s (%s)" % (n, v) for n, v in sorted(linked.items())))


def proxy(action="choose", file=None, item=None, input=None, value=None):
    """The ORBX Octane renders in place of the selected meshes, and its
    inputs: action:choose asks for the file, file takes `file`, inputs
    reads the ORBX's open inputs into user channels, edit opens the ORBX in
    another Octane, save writes the selected meshes as an ORBX with their
    materials as inputs (value:true: and puts it on the first of them), set gives `input` a
    `value` (a colour 0.8,0.1,0.1, a number, a material's name, or =name of
    another input to follow), follow lets the inputs `input` ("handle,hinge")
    follow the input `value`, also those of a file read later, match puts
    the mesh's own materials on the material inputs named like them, reset
    goes back to the file's values, remove renders the mesh itself again."""
    import operandi
    chosen = _proxy_items(item)
    ids = [i for i, _name in chosen]
    if action == "save":
        _save_proxy(ids, file, _flag(value or False))
        return
    if action in ("choose", "file"):
        if action == "choose":
            file = operandi.pick_file(filters=["orbx"], title="ORBX for Octane")
            if not file:
                return
        if not file or not os.path.isfile(os.path.expanduser(file)):
            raise operandi.CommandError("file: an ORBX file that is there")
        for i in ids:
            old = proxies.decode(operandi.tag(i, proxies.TAG)) or {"inputs": []}
            operandi.set_tag(i, proxies.TAG, proxies.encode(dict(old, file=file)))
        _proxy_heard[0] = True
        _ask_proxy_inputs(ids, file)
        return
    docs = {i: _proxy_doc(i) for i in ids}
    docs = {i: d for i, d in docs.items() if d}
    if not docs:
        raise operandi.CommandError("The selected mesh has no ORBX: Choose ORBX first")
    if action == "edit":
        from . import octane_app
        for path in sorted({d["file"] for d in docs.values()}):
            print("Octane: " + octane_app.open_file(os.path.expanduser(path), _octane_program()))
        return
    if action == "inputs":
        by_file = {}
        for i, d in docs.items():
            by_file.setdefault(d["file"], []).append(i)
        for path, users in by_file.items():
            _ask_proxy_inputs(users, path)
        return
    with _one_undo("ORBX Proxy"):
        _change_proxies(action, docs, input, value)
    _proxy_heard[0] = True


def _change_proxies(action, docs, input, value):
    """The proxy command's changes to the meshes in docs {id: doc}."""
    import operandi
    if action == "remove":
        for i, d in docs.items():
            for e in d["inputs"]:
                for c in proxies.bases(e):
                    operandi.run("operandi.rig.userChannelRemove", check=False, item=i, name=c)
            operandi.set_tag(i, proxies.TAG, "")
    elif action == "set":
        done = 0
        for i, d in docs.items():
            for e in d["inputs"]:
                if e["name"] == input:
                    try:
                        lines = proxies.set_lines(e, value)
                    except (TypeError, ValueError) as err:
                        raise operandi.CommandError("%s: %s" % (input, err))
                    for name, args in lines:
                        operandi.run(name, item=i, **args)
                    done += 1
        if not done:
            raise operandi.CommandError("No input %s; there are: %s" % (input, ", ".join(
                sorted({e["name"] for d in docs.values() for e in d["inputs"]})) or "none (Read Inputs)"))
    elif action == "reset":
        for i, d in docs.items():
            for e in d["inputs"]:
                for name, args in proxies.set_lines(e, None):
                    operandi.run(name, item=i, **args)
    elif action == "follow":
        names = [n.strip() for n in str(input or "").split(",") if n.strip()]
        if not names:
            raise operandi.CommandError("input: the names that follow, value: the input they follow")
        for i, d in docs.items():
            rules = dict(d.get("follow") or {}, **{n: str(value or "").strip() for n in names})
            rules = {n: v for n, v in rules.items() if v}
            for e in d["inputs"]:
                if proxies.can_follow(e) and any(proxies.followed(e, {n: "x"}) for n in names):
                    to = proxies.followed(e, rules)
                    for name, args in proxies.follow_lines(e, to) if to else proxies.set_lines(e, None):
                        operandi.run(name, item=i, **args)
            operandi.set_tag(i, proxies.TAG, proxies.encode(dict(d, follow=rules)))
    elif action == "match":
        count = 0
        for i, d in docs.items():
            tags = {str(t) for t in _mesh_materials(i)}
            found = proxies.matches(d["inputs"], tags)
            for e in d["inputs"]:
                leader = proxies.followed(e, d.get("follow")) if proxies.can_follow(e) else None
                tag = "=" + leader if leader else found.get(e["name"])
                if not tag:
                    continue
                lines = proxies.link_line(e, tag) if e.get("from") else proxies.set_lines(e, tag)
                for line, args in lines:
                    operandi.run(line, item=i, **args)
                count += 1
        print("Octane: %d input%s linked by name" % (count, "" if count == 1 else "s"))
    else:
        raise operandi.CommandError("action: choose, file, inputs, edit, save, set, follow, match, reset or remove")


def _save_proxy(ids, file, use):
    """The meshes in Octane, with their materials, as an ORBX: each material
    behind a Material In of its name, and its colour behind a Texture In
    "<name> Color". The first mesh's place is the ORBX's origin."""
    import operandi
    import time
    link = _need_live()
    if not link.exchange.service_alive():
        raise operandi.CommandError("Open Octane and the live link first")
    if not file:
        file = operandi.pick_file(mode="save", filters=["orbx"], title="Save Meshes as ORBX")
        if not file:
            return
    file = os.path.abspath(os.path.expanduser(file))
    if not file.lower().endswith(".orbx"):
        file += ".orbx"
    if _timer is None:
        live("true")
    proxied = [i for i in ids if _proxy_doc(i)]
    if proxied:
        raise operandi.CommandError("A selected mesh is an ORBX already: Remove ORBX first")
    gen = link.exchange.gen + 1
    link.send({"op": "proxysave", "gen": gen, "path": file, "items": [str(i) for i in ids]})
    _proxy_saves.append((gen, time.time(), ids[0] if use else None, file))


def _proxy_saved():
    import time
    gen, sent, item, file = _proxy_saves[0]
    doc = proxies.report(os.path.join(_live.exchange.out, "proxy_saved.json"))
    if doc is None or doc.get("gen") != gen:
        if time.time() - sent > 120.0:
            _proxy_saves.pop(0)
            print("Octane: no answer about %s" % os.path.basename(file))
        return
    _proxy_saves.pop(0)
    if doc.get("error"):
        print("Octane: %s: %s" % (os.path.basename(file), doc["error"]))
        return
    print("Octane: saved %s" % file)
    if item is not None:
        proxy("file", file=file, item=item)


def _mesh_materials(item):
    """The material tags on a mesh's polygons."""
    snap = _need_live().scene.snapshot(geometry=[item])
    mesh = next((m for m in snap.get("meshes") or [] if m.get("id") == item), {})
    return set(mesh.get("tags") or ())


def _set_panel_layer(index):
    import operandi
    panel_set = getattr(operandi, "panel_set", None)
    if panel_set is not None:
        try:
            panel_set("octane_bridge.comp", "layer", index + 1)
        except Exception:
            pass


# -- kernel, saving the picture, self test ---------------------------------------

def kernel(type=None, samples=None, value=None):
    """Octane's kernel: type pathtracing (default), directlighting,
    photontracing, pmc or info (value: the same, from the render view's
    Kernel list); samples: the most samples per pixel."""
    import operandi
    from . import ops
    type = type or value
    link = _need_live()
    _load_settings(link)
    if type is not None:
        if type not in ops.KERNELS:
            raise operandi.CommandError("type: " + ", ".join(ops.KERNELS))
        link.sync.kernel = type
    if samples is not None:
        try:
            n = int(samples)
        except ValueError:
            raise operandi.CommandError("samples: a whole number, such as 2048")
        if n < 1:
            raise operandi.CommandError("samples: 1 or more")
        # the Kernel page's Max Samples: kept with the scene and sent as
        # the page's Kernel pins (pages.FIELDS)
        settings("kernel", "apply", maxSamples=str(n))
    _remember_view(link)
    shown = ((_settings or {}).get("kernel") or {}).get("maxSamples", 2048)
    print("Octane: kernel %s, %s samples" % (link.sync.kernel or "pathtracing", shown))
    _write_view()


# Picture formats Octane saves (the service's SAVE_FORMATS), by extension.
SAVE_FORMATS = {".png": "png8", ".exr": "exr16", ".tif": "tiff8", ".tiff": "tiff8",
                ".jpg": "jpeg", ".jpeg": "jpeg"}


def saveImage(path=None, when="now", fmt=None):
    """Saves Octane's picture at path (png, exr, tif or jpg by its
    extension; fmt: png8, png16, exr16, exr32, tiff8, tiff16 or jpeg).
    when:done waits until the frame has all its samples."""
    import os
    import operandi
    path = path or _panel_text("imagePath") or "~/Documents/Octane Renders/still.png"
    path = os.path.abspath(os.path.expanduser(path))
    ext = os.path.splitext(path)[1].lower()
    fmt = fmt or SAVE_FORMATS.get(ext)
    if fmt is None:
        raise operandi.CommandError("path: a .png, .exr, .tif or .jpg file")
    if when not in ("now", "done"):
        raise operandi.CommandError("when: now or done")
    _need_live().send({"op": "saveimage", "when": when, "path": path, "fmt": fmt,
                       "id": "save-%s" % os.path.basename(path)})
    print("Octane: saving %s%s" % (path, " once the frame has all its samples"
                                   if when == "done" else ""))


def selftest():
    """Asks Octane whether what the live link sent arrived (objects and
    their meshes, materials and their images, lights, Replicators, the
    render target); the answer comes as lines and in the status."""
    global _selftest
    import time
    from . import checkup as st
    link = _need_live()
    if _timer is None:
        print("Octane: the self test checks what the live link sent; turn it on first")
        return
    if not link.exchange.service_alive():
        print("Octane: the service isn't running; in Octane, Script > OperandiLiveBridge_start")
        return
    gen = link.exchange.gen + 1
    link.send(st.op(link.sync.expect, gen))
    _selftest = (gen, time.time())
    print("Octane: self test sent, the answer follows")


def _selftest_result():
    global _selftest
    import time
    from . import checkup as st
    gen, sent = _selftest
    doc, _ = st.read(_live.exchange.out)
    if doc is not None and doc.get("gen") == gen:
        _selftest = None
        ok, lines = st.report(doc)
        for line in lines:
            print("Octane: " + line)
        _live.note = lines[0]
        _show_status()
    elif time.time() - sent > 10.0:
        _selftest = None
        print("Octane: no answer to the self test (is the service running?)")



def nodeCatalog():
    """Asks the running Octane for every node type it makes, with their pins
    (node_catalog.py); the Schematic's Octane nodes come from this list."""
    global _catalog_wait
    import time
    from . import node_catalog as nc
    link = _need_live()
    if not link.exchange.service_alive():
        print("Octane: the service isn't running; in Octane, Script > OperandiLiveBridge_start")
        return
    gen = link.exchange.gen + 1
    link.send(nc.op(gen))
    _catalog_wait = (gen, time.time())
    print("Octane: asking Octane for its node types")


def octane_nodes():
    """The last node catalog Octane wrote ({nt: node kind}), or {}."""
    from . import node_catalog as nc
    link = _need_live()
    doc, _ = nc.read(link.exchange.out)
    return nc.normalize(doc) if doc else {}


def _catalog_result():
    global _catalog_wait
    import time
    from . import node_catalog as nc
    gen, sent = _catalog_wait
    doc, _ = nc.read(_live.exchange.out)
    if doc is not None and doc.get("gen") == gen:
        _catalog_wait = None
        kinds = nc.normalize(doc)
        print("Octane: %d node types from %s (%d Octane couldn't make)"
              % (len(kinds), doc.get("octane") or "Octane", len(doc.get("failed") or [])))
    elif time.time() - sent > 30.0:
        _catalog_wait = None
        print("Octane: no node catalog from Octane (is the service %s or newer running?)" % "0.8.48")

# -- the settings pages (pages.py; panels kernel, imager, environment) -------

_settings = None     # the pages' values as last loaded or applied
_seen_settings = [None]  # (render camera, {key: value}) as last taken over from the scene


def _settings_store():
    import operandi
    from . import pages as cfg
    return cfg.Store(_need_live().exchange.root,
                     getattr(operandi, "tag", None), getattr(operandi, "set_tag", None))


def _load_settings(link):
    """The scene's Octane settings (the Render item's, renderer_settings.py)
    into the live link. Read every time: its rows change without a command
    of the kit. Without Operandi's renderer settings (the tests) the render
    camera's tag or the file counts, read once per session."""
    global _settings
    values = _scene_settings(link)
    if values is not None:
        _take_settings(link, values)
    elif _settings is None:
        try:
            _settings = _settings_store().load(_render_camera())
        except Exception:
            _settings = {}
        _restore_view(link, _settings.get("view") or {})
    link.sync.node_values = _settings


# -- the settings on the Render item (renderer_settings.py) ------------------

def _old_settings(link):
    """Every value an older version of the kit kept with the scene (on the
    render camera's tag or a settings item), or None when there are none."""
    import operandi
    from . import pages as cfg
    from . import renderer_settings
    item = renderer_settings.old_item(link.kit_items)
    if item is not None:
        return dict(renderer_settings.from_settings({}), **(item.get("values") or {}))
    tag, camera = getattr(operandi, "tag", None), _render_camera()
    if tag is None or camera is None:
        return None
    try:
        kept = cfg.decode(tag(camera, cfg.TAG))
    except Exception:
        _log("old settings:\n" + _traceback())
        return None
    return renderer_settings.from_settings(kept) if kept else None


def _scene_settings(link, values=None):
    """Every Octane setting of the scene now: the Render item's values (or
    a render job's), over an older kit's. None when Operandi can't say."""
    import operandi
    from . import renderer_settings
    values = renderer_settings.read(operandi) if values is None else values
    return None if values is None else renderer_settings.merged(values, _old_settings(link))


def _take_settings(link, values):
    """The scene's values become the kit's. True when they changed."""
    global _settings
    from . import renderer_settings
    seen = (_render_camera(), values)
    if _seen_settings[0] == seen and _settings is not None:
        return False
    same = _seen_settings[0] is not None and _seen_settings[0][0] == seen[0]
    _seen_settings[0] = seen
    _settings = renderer_settings.to_pages(values, _settings if same else None)
    _settings["view"] = renderer_settings.to_view(values)
    _settings["color"] = renderer_settings.to_color(values)
    _restore_view(link, _settings["view"])
    return True


def _keep_settings():
    """The settings into the scene's Render item, one undo step inside a
    command; what an older kit kept elsewhere goes."""
    import operandi
    from . import renderer_settings
    link = _need_live()
    now = renderer_settings.read(operandi)
    if now is None:
        _settings_store().save(_render_camera(), _settings)
        return
    wanted = renderer_settings.from_settings(_settings)
    kept = dict(now)
    for key, text in renderer_settings.changes(now, wanted):
        try:
            operandi.run(renderer_settings.SETTING, renderer=renderer_settings.RENDERER, key=key, value=text)
            kept[key] = wanted[key]
        except operandi.CommandError as e:
            print("Octane: %s stays as it is: %s" % (key, e))
    _drop_old_settings(link)
    _seen_settings[0] = (_render_camera(), kept)


def _drop_old_settings(link):
    """After their values moved to the Render item: the camera's tag, and
    the settings item of the test versions with its disc."""
    import operandi
    from . import pages as cfg
    from . import renderer_settings
    tag, camera = getattr(operandi, "tag", None), _render_camera()
    try:
        if tag is not None and camera is not None and tag(camera, cfg.TAG):
            operandi.set_tag(camera, cfg.TAG, "")
        item = renderer_settings.old_item(link.kit_items)
        if item is not None:
            for disc in operandi.items(tag=renderer_settings.OLD_DISC_TAG):
                if disc.get("parent") == item["id"]:
                    operandi.run("item.delete", item=disc["id"])
            operandi.run("item.delete", item=item["id"])
            link.kit_items = [i for i in link.kit_items if i is not item]
    except operandi.CommandError as e:      # such as a locked item: it stays, its values are moved
        print("Octane: the old settings stay in the scene too: %s" % e)


def _move_old_settings(link):
    """An older scene's settings to the Render item, where they show."""
    link.kit_items = _kit_items()
    if _old_settings(link) is not None:
        _load_settings(link)
        _keep_settings()
        print("Octane: the scene's Octane settings are on the Render item now")


def _kit_items():
    import operandi
    snapshot = getattr(operandi, "scene_snapshot", None)
    try:
        return (snapshot(matrices="none") or {}).get("kit_items") or [] if snapshot else []
    except Exception:
        _log("kit items:\n" + _traceback())
        return []


def _follow_settings(link):
    """A row changed on the Render item, an undo or another scene: the live
    tick takes the values over and sends what changed."""
    from . import pages as cfg
    if _heard[0] is None:       # an Operandi that doesn't tell: ask with every snapshot
        if link.kit_items is None or link.kit_items is _items_seen[0]:
            return              # no newer snapshot than the last time
        _items_seen[0] = link.kit_items
    elif not _heard[0]:
        return
    else:
        _heard[0] = False
    before = _settings or {}
    kernel = link.sync.kernel
    values = _scene_settings(link)
    if values is None or not _take_settings(link, values):
        return
    link.sync.node_values = _settings
    out = []
    # Another kernel type makes a new node, with the scene below: its values
    # must follow it, not go to the old node first
    if link.sync.kernel == kernel:
        link.sync._node_ops(out)
    if out:
        link.exchange.send(out)
    link.refresh()              # the kernel type and the passes go with the scene
    for page in cfg.PAGES:
        _settings_panel(page, before)
    _write_view()


_heard = [None]     # whether Octane's rows changed since the last look; None: Operandi doesn't tell


def _hear_settings():
    """Operandi tells when a row of the Render item changed."""
    import operandi
    kit = _kit.id if _kit else "octane_bridge"
    try:
        operandi.on("render_settings_changed", _rows_changed, kit=kit)
        operandi.on("scene_loaded", lambda event: _rows_changed(None), kit=kit)
    except Exception:           # the tests' stand-ins, an older Operandi
        return
    _rows_changed(None)


def _rows_changed(event):
    """`event` None: another scene, everything is new."""
    from . import renderer_settings
    keys = None if event is None else (event.get("settings") or {}).get(renderer_settings.RENDERER) or []
    if keys == []:
        return
    _heard[0] = True
    _scene_due[0] = 0.0         # the next tick takes them over
    if keys is None or renderer_settings.OCIO_CONFIG in keys:
        try:
            _name_ocio()
        except Exception:
            _log("ocio choices:\n" + _traceback())


def _name_ocio():
    """The views and looks of the scene's OCIO config as the choices of
    their rows. A value the config doesn't have stays with the scene."""
    import operandi
    from . import renderer_settings as rs
    config = operandi.query(rs.SETTING, renderer=rs.RENDERER, key=rs.OCIO_CONFIG)
    info = ocio.read(config) if config else {}
    operandi.renderer_choices(rs.OCIO_VIEW, rs.named(ocio.view_choices(info)), renderer=rs.NAME)
    operandi.renderer_choices(rs.OCIO_LOOK, rs.named(ocio.look_choices(info)), renderer=rs.NAME)


def _color_ops(link):
    """The scene's OCIO and LUT for Octane, when they changed. A scene
    that sets none leaves Octane's own alone."""
    import os
    from . import renderer_settings as rs
    color = (_settings or {}).get("color")
    if color is None or (color == rs.COLOR and "color" not in link.sync.sent):
        return []
    op = {"op": "ocio", "view": color[rs.OCIO_VIEW], "look": color[rs.OCIO_LOOK]}
    if color[rs.OCIO_CONFIG]:
        if os.path.isfile(color[rs.OCIO_CONFIG]):
            op.update(config=os.path.abspath(color[rs.OCIO_CONFIG]), use_config=True)
        else:
            _say_once("Octane: no OCIO config at %s" % color[rs.OCIO_CONFIG])
    lut = color[rs.LUT]
    if lut and not os.path.isfile(lut):
        _say_once("Octane: no LUT file at %s" % lut)
        lut = ""
    ops_ = [op, {"op": "lut", "file": os.path.abspath(lut) if lut else "", "strength": float(color[rs.LUT_STRENGTH])}]
    return ops_ if link.sync._changed("color", ops_) else []


def _keep_color(color, ops_):
    """What the colour command sent, on the Render item too: saved with the
    scene, one undo step."""
    try:
        import operandi
    except ImportError:         # outside Operandi
        return
    from . import renderer_settings as rs
    now = rs.read(operandi)
    if now is None:
        return
    for key, text in rs.changes(now, color):
        operandi.run(rs.SETTING, renderer=rs.RENDERER, key=key, value=text)
    _load_settings(_live)
    _live.sync._changed("color", ops_)


_said = set()


def _say_once(text):
    if text not in _said:
        _said.add(text)
        print(text)


_items_seen = [None]     # the snapshot's list as last looked at


def useRenderer():
    """Octane becomes the scene's renderer: Render (F9) goes through it and
    the Render item shows its settings."""
    import operandi
    from . import renderer_settings
    operandi.run("operandi.render.renderer", name=renderer_settings.RENDERER)
    _move_old_settings(_need_live())
    try:
        operandi.run("operandi.render.showItem", tab=renderer_settings.TABS["kernel"])
    except operandi.CommandError:   # no window
        pass
    print("Octane: Render (F9) uses Octane; its settings are on the Render item in the Shader Tree")


# -- Render (F9) and Render Range (render_frame.py) --------------------------

_frames = None      # a render_frame.Session while Operandi renders through Octane
_frame_timer = None


def _wake_octane(link, again):
    """Starts Octane without its window when none answers; returns what to
    say meanwhile. Raises when it can't."""
    import operandi
    from . import octane_app
    if link.exchange.service_alive():
        return ""
    if _still_running(octane_app):
        raise operandi.CommandError(ASK_RUNNING.rpartition(";")[0] + ", then " + again)
    line = octane_app.launch(link.exchange, True, _octane_program())
    if not line.startswith("Starting"):
        raise operandi.CommandError(line)
    return line


def renderFrame(job):
    """Operandi's Render asks for one frame. Only starts it: the frame's
    timer waits for Octane and ends the job."""
    global _frames, _frame_timer
    import operandi
    from . import render_frame
    if _job is not None:
        raise operandi.CommandError("Octane is rendering an animation: Kits > Octane > Stop Render first")
    link = _need_live()
    job = operandi.render_job(job)
    line = _wake_octane(link, "render again")
    if line:
        job.status(line)
    if _frames is None:
        _frames = render_frame.Session(link, _FrameHost())
        _frame_timer = operandi.every(render_frame.TICK, _frame_tick, "Octane Render",
                                      kit=_kit.id if _kit else "octane_bridge")
    _frames.add(job)


def _frame_tick():
    global _frames, _frame_timer
    try:
        running = _frames.tick()
    except Exception as e:
        _log("render:\n" + _traceback())
        _frames.fail("%s: %s" % (type(e).__name__, e))
        running = True
    if not running:
        _frame_timer.stop()
        _frames = _frame_timer = None
        _comp_sent[0] = None
        _show_status()


# -- the picture in Operandi's Preview and 3D views (live_view.py) -----------

_view = None        # the live_view.LiveView that has Octane's picture


def drawLive(session):
    """Operandi opens a Preview or a 3D view that Octane draws. Octane has
    one picture, so the newest view gets it."""
    global _view
    import operandi
    from . import live_view
    link = _need_live()
    session = operandi.live_session(session)
    line = _wake_octane(link, "restart the view")
    if line:
        session.status(line)
    started = _timer is None
    if _view is not None:
        old, _view = _view, None
        started = started or old.started_link
        old.end(live_view.ONE_VIEW)
    if _timer is None:
        _link_on(link)
    _view = live_view.LiveView(session, link, started).start()
    _show_status()


def _end_view():
    global _view
    view, _view = _view, None
    view.end()
    if view.started_link:
        stop()
    _show_status()
    _write_view()


class _FrameHost:
    """What a frame needs from the kit's state besides the live link."""

    def settings(self, link, values):
        """The job's values into the link; the ops that aren't in the scene's."""
        _take_settings(link, _scene_settings(link, values))
        link.sync.node_values = _settings
        if _timer is None:
            # the live link reads these when it starts
            _load_light_values(link)
            _load_link_masks(link)
            _load_proxies(link)
            _load_blur(link)
        return [{"op": "clay", "mode": _clay}] + _color_ops(link)

    def comps(self, link, frame):
        """What goes with the frame besides the scene: the comps, and the
        proxies' values at that frame."""
        return self._comps(link, frame) + _proxies_by_frame(link, [frame]).get(frame, [])

    def _comps(self, link, frame):
        comps = _load_comps()
        if not comps:
            return []
        timed = _comps_by_frame(link, [frame])
        if timed:
            return timed[frame]
        return [compositor.comps_op(comps, _passes(link)[0], *_mask_target())[0]]

    def before(self, link):
        """(ops, ops that take them back): the full picture, rendering, the
        Beauty or the comp shown."""
        ops, back = [], []
        if _realtime:
            ops.append({"op": "realtime", "on": False})
            back.append({"op": "realtime", "on": True})
        if (link.exchange.status() or {}).get("paused"):
            ops.append({"op": "render", "action": "resume"})
            back.append({"op": "render", "action": "pause"})
        ops.append({"op": "region"})
        if _region[0] is not None:
            back.append({"op": "region", "rel": _region[0]})
        shown = _passes(link)[1]
        if 0 < shown < 10000:
            ops.append({"op": "display", "id": 0})
            back.append({"op": "display", "id": shown})
        return ops, back


def _restore_view(link, view):
    global _clay
    if "kernel" in view:
        link.sync.kernel = view["kernel"]
    if "scale" in view:
        link.sync.scale = view["scale"]
    if view.get("clay", "normal") != _clay:
        _clay = view["clay"]
        link.send({"op": "clay", "mode": _clay})


def _remember_view(link):
    """Keeps the kernel, clay mode and preview size with the scene."""
    _load_settings(link)
    view = {"kernel": link.sync.kernel or "pathtracing", "clay": _clay, "scale": link.sync.scale}
    if _settings.get("view") != view:
        _settings["view"] = view
        try:
            _keep_settings()
        except Exception:
            _log("view settings:\n" + _traceback())


def _settings_panel(page, before=None):
    """The page's panel shows the stored values and what they change;
    with `before` (settings), only the values that differ from those: each
    field is a call to Operandi, too many for every step of a drag."""
    import operandi
    from . import pages as cfg
    panel_set = getattr(operandi, "panel_set", None)
    if panel_set is None:
        return
    vals = dict(cfg.defaults()[page])
    vals.update((_settings or {}).get(page, {}))
    if before is not None:
        was = dict(cfg.defaults()[page])
        was.update(before.get(page, {}))
        vals = {k: v for k, v in vals.items() if v != was[k]}
        if not vals:
            return
    try:
        for key, value in vals.items():
            panel_set("octane_bridge." + page, key, value)
        panel_set("octane_bridge." + page, "status", cfg.describe(page, _settings))
    except Exception:
        pass


def settings(page="kernel", action="apply", **values):
    """Octane's own settings, by page: kernel (depths, GI clamp, adaptive
    sampling), imager (exposure, tone mapping, denoiser, post processing),
    environment (importance sampling, where it is seen). action:open shows
    the page's panel, apply sends the values given (the panel's) and keeps
    them with the scene, reset goes back to Octane's defaults."""
    global _settings
    import operandi
    from . import pages as cfg
    if page == "animation" and action == "open":
        # a panel of commands (render animation, motion blur), no values kept
        _open_panel("animation")
        return
    if page not in cfg.PAGES:
        raise operandi.CommandError("page: " + ", ".join(cfg.PAGES + ("animation",)))
    link = _need_live()
    _load_settings(link)
    if action == "open":
        _open_panel(page)
        _settings_panel(page)
        return
    if action == "reset":
        _settings.pop(page, None)
    elif action == "apply":
        try:
            vals = cfg.parse(page, values)
        except ValueError as e:
            raise operandi.CommandError("%s: a number (or true/false)" % e)
        old = _settings.get(page, {})
        _settings.setdefault(page, {}).update(cfg.keep(page, old, vals))
    else:
        raise operandi.CommandError("action: open, apply or reset")
    link.sync.node_values = _settings
    _keep_settings()
    if _timer is not None:
        out = []
        link.sync._node_ops(out)
        if out:
            link.exchange.send(out)
    _settings_panel(page)
    print("Octane %s: %s" % (page, cfg.describe(page, _settings)))


# -- scenes of Octane's plug-in, made editable (convert.py) -------------------

def _shader_layers():
    """The Shader Tree's layers (operandi.shader.tree), or None in an
    Operandi without that query."""
    import operandi
    try:
        answer = operandi.query("operandi.shader.tree")
    except Exception:
        return None
    return answer.get("layers") if isinstance(answer, dict) else None


def _group_for(tag, layers):
    """The topmost enabled Material Group with polygon tag `tag`, or None."""
    for row in layers:
        if (row.get("type") == "Material Group" and row.get("tag") == tag
                and row.get("tag_type", "Material") == "Material"
                and row.get("enable", True) and not row.get("library")):
            return row.get("layer")
    return None


def convertScene(apply="false"):
    """Turns the plug-in's Octane materials of an opened Modo scene into this
    kit's Shader Tree materials (apply:true); without apply it only says
    what it would make."""
    import operandi
    from . import convert, plugin as plugin_mod
    snap = _Scene().snapshot(lxo=True) or {}
    scene = plugin_mod.PluginScene.from_snapshot(snap)
    if scene is None:
        print("Octane: this scene has no materials of Octane's plug-in")
        return
    made, skipped = convert.plan(scene)
    if not _flag(apply):
        for m in made:
            print("Octane: %s -> %s under tag %s%s" % (
                m["label"], m["kind"], m["tag"] or "(all)",
                (" (left out: %s)" % ", ".join(m["left_out"])) if m["left_out"] else ""))
        print("Octane: would be " + convert.summary(made, skipped) + " (apply:true makes them)")
        return
    layers = _shader_layers()
    if layers is None:
        raise operandi.CommandError(
            "this Operandi can't list the Shader Tree for kits yet (operandi.shader.tree)")
    if any(str(r.get("kit") or "").startswith("octane_bridge.") for r in layers):
        raise operandi.CommandError("the Shader Tree already has Octane materials: delete them first")
    # bottom-most first: each new layer goes on top of its group
    for m in reversed(made):
        group = None
        if m["tag"]:
            group = _group_for(m["tag"], layers)
            if group is None:
                operandi.run("operandi.shader.addGroup", tag=m["tag"])
                layers = _shader_layers() or []
                group = _group_for(m["tag"], layers)
        before = {r.get("layer") for r in layers}
        args = {"type": "octane_bridge." + m["kind"]}
        if group is not None:
            args["layer"] = group
        operandi.run("operandi.shader.create", **args)
        layers = _shader_layers() or []
        new = [r.get("layer") for r in layers if r.get("layer") not in before]
        if not new:
            raise operandi.CommandError("no new layer for " + m["label"])
        for key, value in sorted(m["values"].items()):
            if isinstance(value, bool):
                value = "true" if value else "false"
            elif isinstance(value, list):
                value = " ".join("%g" % c for c in value)
            # in braces, so a node tree's JSON (spaces and braces in it)
            # arrives as one value; the outer pair is taken off
            operandi.run("item.channel name:%s value:{%s} layer:%d" % (key, value, new[0]))
    print("Octane: " + convert.summary(made, skipped))
