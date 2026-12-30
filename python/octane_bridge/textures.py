# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Image files Octane can load, found the way qkLiveBridge finds them.

Octane crashes on an empty image file (cloud storage keeps 0-byte
placeholders for online-only files) and stops at a dialog for a missing
one, so only files that exist and are not empty go to Octane. A path that
doesn't is looked for again:

1. replacements from `path_map.json` in the bridge folder, such as
   {"D:/Textures": "/Volumes/Data/Textures"} (the longest prefix wins;
   backslashes count as slashes);
2. the part from "Dropbox/" on (also "<team> Dropbox/") under the home
   folder, for scenes made on another computer;
3. the file name in the folders listed under "search" in `path_map.json`.

What isn't found is collected, so the status line can name it; the
material goes without that texture.
"""
import json
import os

MAP_FILE = "path_map.json"


def usable(path):
    """True for an existing file that isn't empty."""
    try:
        return bool(path) and os.path.isfile(path) and os.path.getsize(path) > 0
    except OSError:
        return False


def _slashes(path):
    return str(path).replace("\\", "/")


class Finder:
    """Finds image files; remembers what it couldn't find."""

    def __init__(self, root=None, home=None):
        self.root = root
        self.home = home or os.path.expanduser("~")
        self.missing = set()
        self._map = None
        self._map_mtime = None
        self._found = {}

    def _load_map(self):
        path = os.path.join(self.root, MAP_FILE) if self.root else None
        try:
            mtime = os.path.getmtime(path) if path else None
        except OSError:
            mtime = None
        if mtime == self._map_mtime and self._map is not None:
            return self._map
        doc = {}
        if mtime is not None:
            try:
                with open(path) as f:
                    doc = json.load(f)
            except (OSError, ValueError):
                doc = {}
        if not isinstance(doc, dict):
            doc = {}
        search = doc.pop("search", [])
        pairs = sorted(((_slashes(k).rstrip("/"), _slashes(v).rstrip("/"))
                        for k, v in doc.items() if isinstance(v, str)),
                       key=lambda kv: -len(kv[0]))
        self._map = {"pairs": pairs,
                     "search": [os.path.expanduser(s) for s in search
                                if isinstance(s, str)]}
        self._map_mtime = mtime
        self._found = {}
        return self._map

    def candidates(self, path):
        m = self._load_map()
        p = _slashes(path)
        low = p.lower()
        for old, new in m["pairs"]:
            if low.startswith(old.lower() + "/") or low == old.lower():
                yield new + p[len(old):]
        at = low.find("dropbox/")
        if at >= 0:
            start = low.rfind("/", 0, at) + 1
            yield os.path.join(self.home, p[start:])
        name = p.rsplit("/", 1)[-1]
        for folder in m["search"]:
            yield os.path.join(folder, name)

    def find(self, path):
        """A usable file for `path` (its real path), or None."""
        if not path:
            return None
        if usable(path):
            return os.path.realpath(path)
        self._load_map()
        if path in self._found:
            return self._found[path]
        hit = next((c for c in self.candidates(path) if usable(c)), None)
        hit = os.path.realpath(hit) if hit else None
        self._found[path] = hit
        if hit is None:
            self.missing.add(path)
        else:
            self.missing.discard(path)
        return hit

    def note(self):
        """One line for the status, or ""."""
        if not self.missing:
            return ""
        names = sorted(os.path.basename(_slashes(p)) for p in self.missing)
        more = len(names) - 3
        text = ", ".join(names[:3]) + (" and %d more" % more if more > 0 else "")
        return "texture%s not found: %s (path_map.json in the bridge folder)" % (
            "s" if len(names) > 1 else "", text)


_default = Finder()


def default():
    return _default
