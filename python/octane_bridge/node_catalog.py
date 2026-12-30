# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""The Octane node catalog: which nodes the Schematic can offer.

The kit ships no list of Octane's nodes. The service asks the running
Octane for every node type it makes (`nodecatalog` op) and writes
out/node_catalog.json: each type's name, output type and input pins with
their pin type, default node type and default value. `normalize()` turns
that into the catalog the node graph uses: one entry per node type, with
typed ports in the node graph's terms (docs/design/node-graph, NG-21,
NG-21b) and the family its header is tinted with (NG-92).

Value pins become the shared value types (`number`, `integer`, `boolean`,
`vector3`, `color3`, `text`); every other Octane pin type becomes a kit
port type named `octane.<type>` (`octane.texture`, `octane.material`),
which connects only to itself.
"""
import json
import os

FILE = "node_catalog.json"

# Octane value pin types -> shared value types (by dimension count where it
# matters). Anything else is a kit type.
_VALUE = {
    "PT_BOOL": "boolean",
    "PT_INT": "integer",
    "PT_ENUM": "integer",
    "PT_FLOAT": "number",
    "PT_STRING": "text",
}

# Node families (NG-92: a short fixed list; a kit's nodes pick one).
FAMILIES = ("Texture", "Math", "Input", "Material layer", "Output", "Kit")

_MATH = ("NT_TEX_ADD", "NT_TEX_SUBTRACT", "NT_TEX_MULTIPLY", "NT_TEX_MATH",
         "NT_TEX_CLAMP", "NT_TEX_INVERT", "NT_TEX_COSINE", "NT_TEX_SINE",
         "NT_TEX_COMPARE", "NT_TEX_MIX", "NT_TEX_RANGE", "NT_TEX_GAMMA")
_INPUT = ("NT_FLOAT", "NT_INT", "NT_BOOL", "NT_ENUM", "NT_STRING", "NT_TEX_RGB",
          "NT_TEX_FLOAT", "NT_TEX_IMAGE", "NT_TEX_FLOATIMAGE", "NT_TEX_ALPHAIMAGE",
          "NT_FILE")


def op(gen):
    return {"op": "nodecatalog", "gen": gen}


def read(out_dir):
    """(document, mtime) of the last catalog the service wrote, or (None, None)."""
    path = os.path.join(out_dir, FILE)
    try:
        mtime = os.path.getmtime(path)
        with open(path) as f:
            return json.load(f), mtime
    except (OSError, ValueError):
        return None, None


def port_type(pt, dims=None):
    """The node graph type of an Octane pin type (`PT_TEXTURE` -> `octane.texture`)."""
    pt = str(pt or "")
    if pt in _VALUE:
        base = _VALUE[pt]
        if base in ("number", "integer") and dims and int(dims) >= 3:
            return "vector3"
        return base
    if pt.startswith("PT_") and len(pt) > 3:
        return "octane." + pt[3:].lower()
    return "octane.unknown"


def family(nt, output):
    """The header family of a node type (NG-92)."""
    nt = str(nt or "")
    if nt in _MATH:
        return "Math"
    if nt in _INPUT:
        return "Input"
    if nt.startswith("NT_TEX_"):
        return "Texture"
    if nt.startswith("NT_MAT_"):
        return "Material layer"
    if nt.startswith("NT_OUT_") or nt.startswith("NT_OUTPUT_"):
        return "Output"
    return "Kit"


def _label(text):
    text = str(text or "").strip()
    return text[:1].upper() + text[1:] if text else text


def normalize(doc):
    """{nt: node kind} from a node_catalog.json document. A node kind is
    {nt, label, family, output, inputs: [{name, label, type, default, node}]};
    linker nodes (Octane's graph-internal links) are left out."""
    out = {}
    for n in (doc or {}).get("nodes") or []:
        nt = n.get("nt")
        if not nt or n.get("linker"):
            continue
        output = port_type(n.get("output"))
        inputs = []
        for p in n.get("pins") or []:
            name = p.get("name")
            if not name:
                continue
            t = port_type(p.get("type"), p.get("dims"))
            if t == "vector3" and str(p.get("type")) == "PT_FLOAT" and "color" in name.lower():
                t = "color3"
            inputs.append({"name": name, "label": _label(p.get("label") or name), "type": t,
                           "default": p.get("default"), "node": p.get("node")})
        out[nt] = {"nt": nt, "label": _label(n.get("name") or nt), "family": family(nt, output),
                   "output": output, "inputs": inputs}
    return out


def can_wire(out_type, in_type):
    """Whether an output of one type may drive an input of another (NG-22,
    and an Octane texture pin takes any value node: Octane makes the value
    into a texture itself)."""
    if out_type == in_type:
        return True
    values = ("number", "integer", "boolean", "vector3", "color3")
    if in_type == "octane.texture" and out_type in values:
        return True
    if out_type in ("number", "integer", "boolean") and in_type in ("number", "vector3", "color3"):
        return True
    if {out_type, in_type} == {"vector3", "color3"}:
        return True
    return False
