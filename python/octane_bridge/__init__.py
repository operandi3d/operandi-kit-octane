# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""Octane Live Bridge, the kit (kit API 2): Operandi's half of the bridge.

Operandi imports this module when the kit is turned on and calls
start(kit); each [[python.command]] in kit.toml calls the function of the same
name here, on Operandi's turn. The live link is a timer (operandi.every)
that reads operandi.scene_snapshot() and writes batches to the bridge
folder the Octane service reads (PROTOCOL.md).
"""
from .exchange import Exchange, default_dir
from .live import Live
from .sync import Sync

__all__ = ["Exchange", "Live", "Sync", "default_dir"]

TICK = 0.1          # seconds between live ticks (the camera follows the view)

_kit = None
_live = None
_timer = None


class _Scene:
    """The scene as the live link reads it, through the operandi module."""

    def snapshot(self, geometry=None):
        import operandi
        return operandi.scene_snapshot(geometry)

    def view_camera(self):
        import operandi
        ask = getattr(operandi, "view_camera", None)
        return ask() if ask is not None else None


def _status_text():
    if _timer is None:
        return "Live link off"
    text = "Live link on"
    if _live is not None:
        text += ", %d batches sent" % _live.batches
        if not _live.exchange.service_alive():
            text += "; the Octane service isn't running"
        elif _live.note:
            text += "; " + _live.note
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


def _start_link():
    global _live
    _live = Live(_Scene())


def start(kit):
    global _kit
    _kit = kit
    _show_status()


def stop():
    global _timer
    if _timer is not None:
        _timer.stop()
        _timer = None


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
    try:
        follow = _panel_follow()
        if follow is not None:
            _live.follow = follow
        _live.tick()
    except Exception as e:          # keep the timer; say what went wrong once
        msg = "Octane: %s" % e
        if _live.note != msg:
            _live.note = msg
            print(msg)
            _show_status()


# -- commands (kit.toml [[python.command]]) -----------------------------------------

def live(on="true"):
    global _timer
    import operandi
    link = _need_live()
    if _flag(on):
        if _timer is None:
            link.resend()
            _timer = operandi.every(TICK, _tick, "Octane Sync",
                                    kit=_kit.id if _kit else "octane_bridge")
        print("Octane: live link on, bridge folder %s" % link.exchange.root)
    else:
        stop()
        print("Octane: live link off")
    _show_status()


def sync():
    gen = _need_live().resend()
    print("Octane: sent the whole scene (batch %s)" % gen)
    _show_status()


def render(action="restart"):
    if action not in ("pause", "resume", "restart"):
        import operandi
        raise operandi.CommandError("action: pause, resume or restart")
    _need_live().send({"op": "render", "action": action})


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


def region(x0=None, y0=None, x1=None, y1=None):
    """The render region in fractions of the picture from its top left
    (the Octane Render view drags it); no values renders all of it."""
    if None in (x0, y0, x1, y1):
        _need_live().send({"op": "region"})
        print("Octane: whole picture")
        return
    r = [float(x0), float(y0), float(x1), float(y1)]
    _need_live().send({"op": "region", "rel": r})
    print("Octane: region %.2f %.2f - %.2f %.2f" % tuple(r))


def export(path, optimize="true"):
    import os
    _need_live().send({"op": "export", "path": os.path.abspath(os.path.expanduser(path)),
                       "optimize": _flag(optimize)})
    print("Octane: exporting %s (report: out/export.json)" % path)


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
