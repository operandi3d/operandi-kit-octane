# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (c) 2026 Leonard Billeke
# Additional permission (GPL section 7): see LICENSE-EXCEPTION.
"""Octane's own settings pages (pages.py), the settings command and the
render view's status line."""
import json
import os
import struct
import sys
import tempfile
import tomllib
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from octane_bridge import Exchange, Live, pages, viewtools  # noqa: E402
from octane_bridge.sync import Sync  # noqa: E402

KIT = os.path.join(os.path.dirname(__file__), "..", "..", "kit.toml")


class PagesTest(unittest.TestCase):
    def test_every_field_is_a_panel_field_and_an_argument(self):
        with open(KIT, "rb") as f:
            kit = tomllib.load(f)
        panels = {p["id"]: p for p in kit["panel"]}
        args = next(c for c in kit["python"]["command"] if c["name"] == "settings")["args"]
        for page in pages.PAGES:
            fields = {f["key"]: f for f in panels[page]["field"]}
            for key, label, kind, default, _node, _pin, section in pages.FIELDS[page]:
                self.assertIn(key, args)
                self.assertEqual((fields[key]["kind"], fields[key]["default"]), (kind, default), key)

    def test_read_node_types_has_a_menu_entry(self):
        # the README sends people to Kits > Octane > Read Node Types
        with open(KIT, "rb") as f:
            kit = tomllib.load(f)
        menus = {m["path"]: m["command"] for m in kit["menu"]}
        self.assertEqual(menus.get("Octane/Read Node Types"), "octane_bridge.nodeCatalog")

    def test_the_render_view_takes_navigation_drags(self):
        with open(KIT, "rb") as f:
            views = {v["id"]: v for v in tomllib.load(f)["view"]}
        self.assertIs(views["render"].get("navigate"), True)

    def test_max_samples_goes_to_the_kernel(self):
        # the Kernel page's Max Samples, kept with the scene like its other values
        op = pages.node_ops({"kernel": {"maxSamples": 500}})["Kernel"]
        self.assertEqual(op["pins"]["maxsamples"], 500)
        self.assertIn("Kernel", pages.changed_nodes({"kernel": {"maxSamples": 500}}))
        self.assertEqual(pages.defaults()["kernel"]["maxSamples"], 2048)

    def test_the_passes_page(self):
        self.assertEqual(pages.parse("passes", {"layerOn": "true", "layerId": "3",
                                                "layerMode": "2", "cryptoBins": "8"}),
                         {"layerOn": True, "layerId": 3, "layerMode": 2, "cryptoBins": 8})
        self.assertEqual(pages.parse("passes", {"layerMode": "hide from camera"})["layerMode"], 3)
        with self.assertRaises(ValueError):
            pages.parse("passes", {"layerMode": "7"})
        ops = pages.node_ops({"passes": {"layerOn": True, "layerId": 2}})
        layer = ops["RenderLayer"]
        self.assertEqual((layer["nt"], layer["rtPin"]), ("NT_RENDER_LAYER", "renderLayer"))
        self.assertEqual((layer["pins"]["enabled"], layer["pins"]["layerId"]), (True, 2))
        self.assertNotIn("nt", ops["Render AOVs"])
        self.assertEqual(pages.describe("passes", {"passes": {"layerMode": 1}}),
                         "Mode Hide Inactive Layers")
        with open(KIT, "rb") as f:
            kit = tomllib.load(f)
        field = next(f for p in kit["panel"] if p["id"] == "passes" for f in p["field"]
                     if f["key"] == "layerMode")
        self.assertEqual(tuple(field["choices"]), pages.CHOICES["layerMode"])

    def test_the_passes_octane_renders(self):
        vals = {"passes": pages.parse("passes", {"passDiffuse": "true", "passZDepth": "true",
                                                 "passLight3": "true", "passSSS": "false"})}
        self.assertEqual(pages.chosen_passes(vals), {"renderPassDiffuse": True, "renderPassZDepth": True,
                                                     "renderPassLight3": True})
        self.assertNotIn("Passes", pages.node_ops(vals))
        # besides the Render Outputs; nothing chosen leaves the op as it is
        op = {"op": "aovs", "on": True, "values": {"renderPassReflection": True}}
        self.assertEqual(pages.with_passes(op, vals)["values"],
                         {"renderPassReflection": True, "renderPassDiffuse": True,
                          "renderPassZDepth": True, "renderPassLight3": True})
        off = pages.with_passes({"op": "aovs", "on": False, "values": {}}, vals)
        self.assertTrue(off["on"])
        self.assertIs(pages.with_passes(op, {}), op)
        with tempfile.TemporaryDirectory() as tmp:
            sync = Sync(Exchange(tmp))
            sync.node_values = vals
            sent = sync.collect({"outputs": [], "meshes": [], "materials": {}})
            aovs = next(o for o in sent if o["op"] == "aovs")
            self.assertTrue(aovs["on"])
            self.assertIn("renderPassLight3", aovs["values"])

    def test_each_kernel_shows_its_own_values(self):
        self.assertIn("giMode", pages.kernel_hidden("pathtracing"))
        self.assertNotIn("giMode", pages.kernel_hidden("directlighting"))
        self.assertIn("adaptive", pages.kernel_hidden("pmc"))
        self.assertNotIn("zDepthMax", pages.kernel_hidden("info"))
        self.assertEqual(pages.kernel_hidden("other"), [])
        every = set(pages.keys("kernel"))
        for kernel in pages.KERNEL_PINS:
            self.assertLess(set(pages.kernel_hidden(kernel)), every, kernel)

    def test_values_are_parsed_and_checked(self):
        self.assertEqual(pages.parse("kernel", {"diffuseDepth": "4", "adaptive": "true",
                                                "giClamp": "10", "other": "x"}),
                         {"diffuseDepth": 4, "adaptive": True, "giClamp": 10.0})
        with self.assertRaises(ValueError):
            pages.parse("kernel", {"diffuseDepth": "deep"})

    def test_node_ops_cover_every_node(self):
        ops = pages.node_ops({"imager": {"exposure": 2.0}})
        self.assertEqual(sorted(ops), ["Environment", "Imager", "Kernel", "Postproc", "Render AOVs",
                                       "RenderLayer"])
        self.assertEqual(ops["Imager"]["pins"]["exposure"], 2.0)
        self.assertEqual((ops["Imager"]["nt"], ops["Imager"]["rtPin"]), ("NT_IMAGER_CAMERA", "imager"))
        self.assertNotIn("nt", ops["Kernel"])
        self.assertEqual(ops["Kernel"]["pins"]["maxDiffuseDepth|diffusedepth"], 8)

    def test_sparse_fields_go_only_once_set(self):
        # a kernel-specific pin isn't sent at a default that isn't every kernel's
        ops = pages.node_ops({"kernel": {"diffuseDepth": 4}})
        self.assertNotIn("pathTermPower", ops["Kernel"]["pins"])
        self.assertNotIn("GI_mode", ops["Kernel"]["pins"])
        # Apply sends the whole panel: a sparse field left at its default isn't kept
        kept = pages.keep("kernel", {}, pages.parse("kernel", {"pathTermPower": "0.3", "giMode": "ambient occlusion",
                                                                "coherentRatio": "0.5"}))
        self.assertEqual(kept, {"coherentRatio": 0.5})
        self.assertEqual(pages.keep("kernel", {"coherentRatio": 0.5}, {"coherentRatio": 0.0}),
                         {"coherentRatio": 0.0})
        self.assertEqual(pages.changed_nodes({"kernel": {"coherentRatio": 0.0}}), {"Kernel"})
        # once sent, a reset sends its default
        ops = pages.node_ops({}, seen={"coherentRatio"})
        self.assertEqual(ops["Kernel"]["pins"]["coherentRatio"], 0.0)

    def test_every_kernel_pin_has_a_field(self):
        # every value pin of Standalone's kernels (Octane 2027.1) is on the page;
        # aoTexture is a texture input (a node), not a value
        pins = {p for f in pages.FIELDS["kernel"] if f[5] for p in f[5].split("|")}
        for kernel, kpins in pages.KERNEL_PINS.items():
            self.assertEqual(sorted(kpins - pins - {"aoTexture"}), [], kernel)

    def test_light_ids_go_as_octanes_mask(self):
        self.assertEqual(pages.parse("kernel", {"lightIds": "E, sun 3-5 1"}), {"lightIds": "s e 1 3 4 5"})
        with self.assertRaises(ValueError):
            pages.parse("kernel", {"lightIds": "21"})
        pins = pages.node_ops({"kernel": {"lightIds": "s e 1 3-5", "lightLinkInvert": "20"}})["Kernel"]["pins"]
        self.assertEqual(pins["globalLightIdMask"], 1 + 2 + 4 + 16 + 32 + 64)
        self.assertEqual(pins["lightPassMask"], 1 << 21)
        # not sent until set: a kernel keeps its own
        self.assertNotIn("globalLightIdMask", pages.node_ops({"kernel": {"diffuseDepth": 4}})["Kernel"]["pins"])

    def test_toon_ambient_and_new_info_channels(self):
        pins = pages.node_ops({"kernel": {"toonAmbient": 0.25, "infoType": 26}})["Kernel"]["pins"]
        self.assertEqual(pins["toonShadowAmbient"], [0.25, 0.25, 0.25])
        self.assertEqual(pins["type"], 28)      # Metalness
        self.assertEqual(pages.pin_value("infoType", 7), 7)

    def test_choices_send_octanes_own_numbers(self):
        vals = pages.parse("kernel", {"giMode": "ambient occlusion", "adaptiveGroup": "4x4"})
        self.assertEqual(vals, {"giMode": 1, "adaptiveGroup": 2})
        pins = pages.node_ops({"kernel": vals})["Kernel"]["pins"]
        self.assertEqual((pins["GI_mode"], pins["adaptiveSamplingPixelGroup"]), (3, 4))
        pins = pages.node_ops({"imager": {"order": 1}})["Imager"]["pins"]
        self.assertEqual(pins["order"], 5)
        with open(KIT, "rb") as f:
            kit = tomllib.load(f)
        for p in kit["panel"]:
            for field in p.get("field", ()):
                if p["id"] in pages.PAGES and field["key"] in pages.CHOICES:
                    self.assertEqual(tuple(field["choices"]), pages.CHOICES[field["key"]], field["key"])

    def test_the_denoiser_and_upsampler_are_nodes_in_the_imager(self):
        # checked in Octane 2027: the imager takes them on denoiserNode and upsamplerNode
        ops = pages.node_ops({"imager": {"denoiserType": 1, "denoiserQuality": 2, "upsampler": 2}})
        den, up = ops["Denoiser"], ops["Upsampler"]
        self.assertEqual((den["nt"], den["owner"], den["ownerPin"]),
                         ("NT_OPEN_IMAGE_DENOISER", "Imager", "denoiserNode"))
        self.assertEqual(den["pins"], {"denoiserQuality": 2})
        self.assertNotIn("rtPin", den)
        self.assertEqual((up["nt"], up["ownerPin"]), ("NT_METALFX_UPSAMPLER", "upsamplerNode"))
        self.assertIs(ops["Imager"]["pins"]["upsamplerEnabled"], True)
        self.assertNotIn("Denoiser", pages.node_ops({"imager": {"exposure": 2.0}}))
        self.assertEqual(pages.changed_nodes({"imager": {"upsampler": 1}}), {"Imager", "Upsampler"})

    def test_store_falls_back_to_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = pages.Store(tmp)
            store.save(None, {"kernel": {"diffuseDepth": 3}})
            self.assertEqual(store.load(None), {"kernel": {"diffuseDepth": 3}})
            tags = {}
            store = pages.Store(tmp, lambda c, t: tags.get((c, t)), lambda c, t, v: tags.__setitem__((c, t), v))
            store.save("cam", {"imager": {"exposure": 2.0, "junk": 1}})
            self.assertEqual(store.load("cam"), {"imager": {"exposure": 2.0}})


class SyncNodePinsTest(unittest.TestCase):
    def test_only_changed_nodes_go_out_and_follow_a_new_kernel(self):
        with tempfile.TemporaryDirectory() as tmp:
            sync = Sync(Exchange(tmp))
            out = []
            sync._node_ops(out)
            self.assertEqual(out, [])          # Octane's defaults: nothing to send
            sync.node_values = {"kernel": {"diffuseDepth": 4}}
            sync._node_ops(out)
            self.assertEqual([o["node"] for o in out], ["Kernel"])
            out = []
            sync._node_ops(out)
            self.assertEqual(out, [])
            sync.kernel = "directlighting"
            sync._node_ops(out)
            self.assertEqual([o["node"] for o in out], ["Kernel"])
            # back to the defaults: sent once more, as the node has other values
            sync.node_values = {}
            out = []
            sync._node_ops(out)
            self.assertEqual(out[0]["pins"]["maxDiffuseDepth|diffusedepth"], 8)
            sync.forget()
            self.assertEqual(sync.kernel, "directlighting")


class SettingsCommandTest(unittest.TestCase):
    def setUp(self):
        self.panel = {}
        self.ran = []
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        fake.panel_set = lambda panel, key, value: self.panel.__setitem__((panel, key), value)
        fake.run = lambda cmd, **a: self.ran.append((cmd, a))
        self._old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        self.kit = kit
        self.tmp = tempfile.TemporaryDirectory()
        kit._live = Live(None, Exchange(self.tmp.name))
        kit._settings = None
        kit._timer = object()

    def tearDown(self):
        self.kit._live = None
        self.kit._settings = None
        self.kit._timer = None
        if self._old is None:
            sys.modules.pop("operandi", None)
        else:
            sys.modules["operandi"] = self._old
        self.tmp.cleanup()

    def sent(self):
        ex = self.kit._live.exchange
        out = []
        for name in sorted(os.listdir(ex.inbox)):
            with open(os.path.join(ex.inbox, name)) as f:
                out += json.load(f)["ops"]
        return out

    def test_apply_sends_and_keeps_the_page(self):
        kit = self.kit
        kit.settings("imager", "apply", exposure="2.5", aces="true", denoise="false")
        ops = [o for o in self.sent() if o["op"] == "nodepins"]
        imager = [o for o in ops if o["node"] == "Imager"][-1]
        self.assertEqual((imager["pins"]["exposure"], imager["pins"]["acesToneMapping"]), (2.5, True))
        self.assertIn("Exposure 2.5", self.panel[("octane_bridge.imager", "status")])
        with open(os.path.join(kit._live.exchange.root, "settings.json")) as f:
            self.assertEqual(json.load(f)["imager"]["exposure"], 2.5)
        kit.settings("imager", "reset")
        self.assertEqual(self.panel[("octane_bridge.imager", "status")], "Octane's defaults")

    def test_open_shows_the_panel(self):
        self.kit.settings("kernel", "open")
        # a floating popover (pinnable), as Operandi's own panels open
        self.assertEqual(self.ran, [("operandi.panel.popover",
                                     {"check": False, "panel": "kit.octane_bridge.kernel"})])
        self.assertEqual(self.panel[("octane_bridge.kernel", "diffuseDepth")], 8)

    def test_kernel_clay_and_preview_size_are_kept_with_the_scene(self):
        kit = self.kit
        kit._clay = "normal"
        kit.kernel("directlighting")
        kit.clay("clay")
        kit.scale("-1920")
        with open(os.path.join(kit._live.exchange.root, "settings.json")) as f:
            self.assertEqual(json.load(f)["view"],
                             {"kernel": "directlighting", "clay": "clay", "scale": -1920.0})
        # a new session (a reopened scene) gets them back
        root = kit._live.exchange.root
        kit._live = Live(None, Exchange(root))
        kit._settings = None
        kit._clay = "normal"
        kit._load_settings(kit._live)
        self.assertEqual((kit._live.sync.kernel, kit._live.sync.scale, kit._clay),
                         ("directlighting", -1920.0, "clay"))
        self.assertIn({"op": "clay", "mode": "clay"}, self.sent())
        kit._clay = "normal"

    def test_the_stored_view_is_checked(self):
        from octane_bridge import ops
        self.assertEqual(pages.KERNEL_TYPES, ops.KERNELS)
        self.assertEqual(pages.CLAY_MODES, tuple(v for _, v in viewtools.CLAY))
        doc = pages.decode(json.dumps({"view": {"kernel": "nope", "clay": "clay", "scale": 0}}))
        self.assertEqual(doc, {"view": {"clay": "clay"}})

    def test_bad_values_are_refused(self):
        with self.assertRaises(Exception):
            self.kit.settings("kernel", "apply", diffuseDepth="deep")
        with self.assertRaises(Exception):
            self.kit.settings("lights")


class StatusLineTest(unittest.TestCase):
    def test_the_line_reads_like_octanes(self):
        status = {"spp": 256, "maxSpp": 256, "width": 960, "height": 540, "paused": False,
                  "stats": {"samplesPerSecond": 1.5e6, "renderTime": 3.2, "estimatedTime": 3.4,
                            "devices": [{"used": 3499.8, "total": 65536}],
                            "meshes": 11, "triangles": 13328}}
        line = viewtools.status_line(status, "Beauty")
        self.assertEqual(line, {"viewing": "Beauty", "state": "Complete (256)", "msps": "1.50",
                                "time": "00:00:03 / 00:00:03", "vram": "3.42 / 64.00 GB",
                                "meshes": 11, "tris": 13328, "res": "960 x 540"})
        self.assertEqual(viewtools.status_line({"spp": 10, "maxSpp": 256})["state"], "10 / 256")
        self.assertEqual(viewtools.status_line({}), {"viewing": "Beauty"})


class DisplayTest(unittest.TestCase):
    """The view's picture: Octane's frame while current, else black with play."""

    def test_frame_or_idle(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "out"))
            with open(os.path.join(root, "out", "frame.png"), "wb") as f:
                f.write(b"octane frame")
            shown = os.path.join(root, "ui", "frame.bmp")
            status = {"frameGen": 5, "width": 1920, "height": 1080}
            self.assertFalse(viewtools.frame_current(status, False, True, 5))   # live off
            self.assertFalse(viewtools.frame_current(status, True, False, 5))   # no service
            self.assertFalse(viewtools.frame_current(status, True, True, 6))    # an older scene's frame
            self.assertTrue(viewtools.frame_current(status, True, True, 5))
            self.assertTrue(viewtools.write_display(root, False, status))
            with open(shown, "rb") as f:
                idle = f.read()
            self.assertEqual(idle[:2], b"BM")
            self.assertEqual(struct.unpack("<ii", idle[18:26]), (960, 540))
            self.assertEqual(viewtools.png_pixel(shown, 0.1, 0.1), (0, 0, 0))
            self.assertGreater(viewtools.png_pixel(shown, 0.5, 0.5)[0], 128)   # the triangle
            self.assertFalse(viewtools.write_display(root, False, status))      # unchanged
            # an older service's PNG is turned into a BMP for the view
            with open(os.path.join(root, "out", "frame.png"), "wb") as f:
                f.write(viewtools.idle_png(64, 36))
            self.assertTrue(viewtools.write_display(root, True, status))
            self.assertEqual(viewtools.png_pixel(shown, 0.1, 0.1), (0, 0, 0))
            self.assertGreater(viewtools.png_pixel(shown, 0.5, 0.5)[0], 128)
            self.assertFalse(viewtools.write_display(root, True, status))
            # the service's BMP is shown as it is, and wins once it is newer
            frame = viewtools.bmp(2, 1, bytes([10, 20, 30, 255, 40, 50, 60, 255]))
            bmp_src = os.path.join(root, "out", "frame.bmp")
            with open(bmp_src, "wb") as f:
                f.write(frame)
            later = os.path.getmtime(os.path.join(root, "out", "frame.png")) + 5
            os.utime(bmp_src, (later, later))
            self.assertTrue(viewtools.write_display(root, True, status))
            with open(shown, "rb") as f:
                self.assertEqual(f.read(), frame)
            self.assertTrue(os.path.samefile(shown, bmp_src))     # linked, not copied
            self.assertEqual(viewtools.png_pixel(shown, 0.9, 0.5), (40, 50, 60))
            self.assertFalse(viewtools.write_display(root, True, status))

    def test_turning_the_link_off_shows_idle(self):
        fake = types.ModuleType("operandi")
        fake.CommandError = type("CommandError", (Exception,), {})
        old = sys.modules.get("operandi")
        sys.modules["operandi"] = fake
        import octane_bridge as kit
        try:
            with tempfile.TemporaryDirectory() as tmp:
                kit._live = Live(None, Exchange(tmp))
                kit.stop()
                self.assertEqual(viewtools.png_pixel(os.path.join(tmp, "ui", "frame.bmp"), 0.1, 0.1), (0, 0, 0))
        finally:
            kit._live = None
            if old is None:
                sys.modules.pop("operandi", None)
            else:
                sys.modules["operandi"] = old


if __name__ == "__main__":
    unittest.main()
