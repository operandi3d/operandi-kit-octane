# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Whether the Octane on the other side fits the kit: Octane 2027.1 or
newer (the compositor's nodes, blend modes and passes are Octane 2027.1's)
and the service script the kit ships (octane/OperandiLiveBridge_service.lua);
an older one gets a clear note in the render view's status line and the
log instead of odd failures."""
import functools
import os
import re

MIN_OCTANE = (2027, 1)
SERVICE_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "octane",
                            "OperandiLiveBridge_service.lua")


def _numbers(text):
    return tuple(int(x) for x in re.findall(r"\d+", str(text)))


@functools.lru_cache(maxsize=4)
def shipped_service(path=SERVICE_FILE):
    """The version of the service script in the kit, or None."""
    try:
        with open(path, encoding="utf-8") as f:
            m = re.search(r'SVC\.VERSION\s*=\s*"([^"]+)"', f.read())
    except OSError:
        return None
    return m.group(1) if m else None


def octane_release(name):
    """(year, minor) from Octane's version name ("2027.1 Beta 1"), or None."""
    m = re.search(r"(20\d\d)\.(\d+)", str(name or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def problem(status, shipped=None):
    """A note when Octane or its service is older than the kit needs; None
    when they fit or it can't be told yet."""
    st = status or {}
    release = octane_release((st.get("stats") or {}).get("octane"))
    if release is not None and release < MIN_OCTANE:
        return "Octane %d.%d or newer is needed (this is %s)" % (
            MIN_OCTANE + ((st.get("stats") or {}).get("octane"),))
    have, want = st.get("version"), shipped
    if have and want and _numbers(have) < _numbers(want):
        return ("Octane runs the bridge script %s, the kit needs %s: in Octane, "
                "Script > OperandiLiveBridge_start" % (have, want))
    return None
