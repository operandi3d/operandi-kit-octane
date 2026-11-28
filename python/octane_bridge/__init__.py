# SPDX-License-Identifier: MIT
# Copyright (c) 2026 Leonard Billeke
"""Octane Live Bridge, the kit (kit API 2): Operandi's half of the bridge.

Operandi imports this module when the kit is turned on and calls
start(kit); each [[command]] in kit.toml calls the function of the same
name here, on Operandi's turn. The live link is a timer (operandi.every)
that reads operandi.scene_snapshot() and writes batches to the bridge
folder the Octane service reads (PROTOCOL.md).
"""
from .exchange import Exchange, default_dir
from .live import Live
from .sync import Sync

__all__ = ["Exchange", "Live", "Sync", "default_dir"]

TICK = 0.2          # seconds between live ticks

_kit = None
_live = None
_timer = None


class _Scene:
    """The scene as the live link reads it, through the operandi module."""

    def snapshot(self, geometry=None):
        import operandi
        return operandi.scene_snapshot(geometry)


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


def stop():
    global _timer
    if _timer is not None:
        _timer.stop()
        _timer = None


def _tick():
    try:
        _live.tick()
    except Exception as e:          # keep the timer; say what went wrong once
        msg = "Octane: %s" % e
        if _live.note != msg:
            _live.note = msg
            print(msg)


# -- commands (kit.toml [[command]]) -----------------------------------------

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


def sync():
    gen = _need_live().resend()
    print("Octane: sent the whole scene (batch %s)" % gen)


def render(action="restart"):
    if action not in ("pause", "resume", "restart"):
        import operandi
        raise operandi.CommandError("action: pause, resume or restart")
    _need_live().send({"op": "render", "action": action})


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
