# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane node graphs, format 2: what an "Octane Node Tree" layer stores.

Format 1 (still read) is the nested tree the plug-in converter writes and
the service builds: {"cm", "nt", "label", "values", "links": {pin: tree}}.
It can't hold a node that feeds two pins, node positions or a node on the
canvas that isn't wired yet, which a node editor needs. Format 2 is flat:

    {"version": 2,
     "output": "n1",
     "nodes": {"n1": {"nt": "NT_MAT_UNIVERSAL", "label": "Floor",
                      "pos": [0, 0], "values": {"roughness": 0.2}},
               "n2": {"nt": "NT_TEX_IMAGE", "pos": [-220, 0],
                      "values": {"filename": "wood.png"}}},
     "wires": [{"from": "n2", "to": "n1", "pin": "albedo"}]}

A node may also keep `cm` (the plug-in's node name) so converted scenes
round-trip. `to_tree()` turns format 2 back into format 1 for the service
(a node feeding several pins is built once per pin, as format 1 always
did); nodes not reached from the output are kept but not sent.
"""
import json

VERSION = 2
COLUMN = 220.0     # canvas units between depth columns (NG-91: nodes are 180 wide)
ROW = 140.0


def parse(text):
    """A format-2 graph from a layer's stored text (format 1 or 2), or None."""
    if isinstance(text, dict):
        data = text
    else:
        try:
            data = json.loads(text or "")
        except ValueError:
            return None
    if not isinstance(data, dict):
        return None
    if data.get("version") == VERSION:
        return data
    if data.get("cm") or data.get("nt"):
        return from_tree(data)
    return None


def dumps(graph):
    return json.dumps(graph, sort_keys=True, separators=(",", ":"))


def from_tree(tree):
    """Format 1 -> format 2, laid out in depth columns right to left."""
    nodes, wires = {}, []
    rows = {}

    def add(t, depth):
        nid = "n%d" % (len(nodes) + 1)
        row = rows.get(depth, 0)
        rows[depth] = row + 1
        node = {"pos": [-COLUMN * depth, ROW * row], "values": dict(t.get("values") or {})}
        for key in ("nt", "cm", "label"):
            if t.get(key):
                node[key] = t[key]
        nodes[nid] = node
        for pin, sub in sorted((t.get("links") or {}).items()):
            if isinstance(sub, dict):
                wires.append({"from": add(sub, depth + 1), "to": nid, "pin": pin})
        return nid

    out = add(tree, 0)
    return {"version": VERSION, "output": out, "nodes": nodes, "wires": wires}


def inputs_of(graph, nid):
    """{pin: source node id} of the wires into a node."""
    return {w["pin"]: w["from"] for w in graph.get("wires") or [] if w.get("to") == nid}


def to_tree(graph, _nid=None, _seen=None):
    """Format 2 -> format 1 from the output node (for the service)."""
    nodes = graph.get("nodes") or {}
    nid = graph.get("output") if _nid is None else _nid
    seen = _seen or ()
    if nid not in nodes:
        raise ValueError("no node %r" % nid)
    if nid in seen:
        raise ValueError("a loop through node %r" % nid)
    n = nodes[nid]
    tree = {"cm": n.get("cm") or n.get("nt"), "values": dict(n.get("values") or {}), "links": {}}
    for key in ("nt", "label"):
        if n.get(key):
            tree[key] = n[key]
    for pin, src in sorted(inputs_of(graph, nid).items()):
        tree["links"][pin] = to_tree(graph, src, seen + (nid,))
    return tree


def problems(graph, catalog=None):
    """What's wrong with a graph, as lines (empty when it can be sent). With
    a catalog (node_catalog.normalize) pins and types are checked too."""
    from .node_catalog import can_wire
    out = []
    nodes = graph.get("nodes") or {}
    if graph.get("output") not in nodes:
        out.append("no output node")
    taken = {}
    for w in graph.get("wires") or []:
        a, b, pin = w.get("from"), w.get("to"), w.get("pin")
        if a not in nodes or b not in nodes:
            out.append("a wire to or from a node that isn't there (%s -> %s)" % (a, b))
            continue
        if (b, pin) in taken:
            out.append("%s.%s has two wires" % (b, pin))
        taken[(b, pin)] = a
        if catalog is None:
            continue
        src, dst = catalog.get(nodes[a].get("nt")), catalog.get(nodes[b].get("nt"))
        if src is None or dst is None:
            continue
        port = next((p for p in dst["inputs"] if p["name"] == pin), None)
        if port is None:
            out.append("%s has no pin %s" % (dst["label"], pin))
        elif not can_wire(src["output"], port["type"]):
            out.append("%s (%s) can't drive %s.%s (%s)"
                       % (src["label"], src["output"], dst["label"], pin, port["type"]))
    if catalog is not None:
        for nid, n in sorted(nodes.items()):
            if n.get("nt") and n["nt"] not in catalog:
                out.append("this Octane has no node %s (%s)" % (n["nt"], nid))
    if graph.get("output") in nodes:
        try:
            to_tree(graph)
        except ValueError as e:
            out.append(str(e))
    return out
