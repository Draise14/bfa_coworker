# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #542 Zoom To: quick presets (the centre or a corner, 1.5x or 2x) that set a strip's own crop and transform
(made-up strips on the stand-ins of ``test_reframe_plain_632``), and for #769: Zoom To has no Punch In and keys by the rule of
the Zoom buttons.

1. The preset: every region at both zooms leaves the frame covered (no black areas) on landscape and vertical frames,
   reads back as the zoom it was made with, and pushes the picture to the right edge.
2. The keys rule (#769): Auto Keying on keys the preset as one framing key; two Zoom Tos at two frames are a punch-in that
   covers the frame at every frame; off, an unkeyed strip is set and a keyed one (or a followed strip, or a part) moves as a
   whole with no key added.
3. A strip with the marker of an earlier build's Punch In plays the same until a framing tool touches it, then it is ordinary
   framing keys; Reset Framing clears it.
4. Reset Framing; a Blur Fill strip is refused with the reason.
5. The operator, its menu, the tool arguments (the old ``punch_in`` is ignored with a note).

Run with::

    python -m unittest discover -s tests -p "test_zoom_to_542.py" -v
"""

__all__ = ()

import os
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import test_reframe_plain_632 as R
from tests.test_frame_inside_625 import _split
from tests.test_reframe_auto_key_745 import _framing_at, _goto, _pts, _slack
from tests.test_reframe_layouts import ra, rl, _import

_ROOT = Path(__file__).resolve().parents[1]
_ADDON = _ROOT / "addon" / "bfa_coworker"
_TOOLS = _ROOT / "mcp" / "blmcp" / "tools"
rf, rl, rp = R.rf, R.rl, R.rp


def _load_zoom():
    bpy = types.ModuleType("bpy")
    props = types.ModuleType("bpy.props")
    btypes = types.ModuleType("bpy.types")
    for n in ("BoolProperty", "EnumProperty", "FloatProperty", "IntProperty"):
        setattr(props, n, lambda *a, **k: None)
    btypes.Menu = btypes.Operator = type("Base", (), {})
    bpy.props, bpy.types, bpy.app = props, btypes, mock.MagicMock()
    bpy.utils = types.SimpleNamespace(register_class=lambda c: None, unregister_class=lambda c: None)
    with mock.patch.dict(sys.modules, {"bpy": bpy, "bpy.props": props, "bpy.types": btypes}):
        return R._import("reframe_zoom")


rz = _load_zoom()


def setUpModule():
    """The lazy ``from .reframe import ...`` in reframe_zoom finds the stand-in-loaded modules (the loader's sys.modules
    patch forgot them)."""
    sys.modules[R._PKG + ".reframe"] = rf
    sys.modules[R._PKG + ".reframe_zoom"] = rz


def tearDownModule():
    sys.modules.pop(R._PKG + ".reframe", None)
    sys.modules.pop(R._PKG + ".reframe_zoom", None)


def _split_free(case):
    """The stand-in strips are not parts of a split, and the modifier helpers read the strip's own list."""
    R._fake_modifier_api(case)


def _strip(scene, left=1, right=121, size=(1920, 1080), name="Shot"):
    strip = scene.add(name, size)
    strip.left_handle, strip.right_handle, strip.type = left, right, "MOVIE"
    return strip


def _covers(strip, scene, scale, offset, crop=(0, 0, 0, 0)):
    sw, sh = rf.source_size(strip)
    fw, fh = rf.frame_size(scene)
    part = rl.Part(0, (0, 0, fw, fh), scale, offset, crop, None)
    x0, y0, x1, y1 = rl.visible_rect(part, sw, sh, fw, fh)
    return x0 <= 1e-6 and y0 <= 1e-6 and x1 >= fw - 1e-6 and y1 >= fh - 1e-6


def _curve(scene, strip, prop):
    path = strip.transform.path_from_id(prop)
    return sorted(((kp.co[0], kp.co[1]) for fc in scene.fcurves if fc.data_path == path for kp in fc.keyframe_points))


def _at(points, frame):
    """The straight blend between keys (what Bezier does is a smoother version of the same line)."""
    for (f0, v0), (f1, v1) in zip(points, points[1:]):
        if f0 <= frame <= f1:
            return v0 + (v1 - v0) * ((frame - f0) / (f1 - f0) if f1 > f0 else 0.0)
    return points[-1][1]


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestPresets(unittest.TestCase):

    def setUp(self):
        _split_free(self)
        self.patch = mock.patch.object(rz._layouts, "is_split_part", lambda strip: bool(strip.get("is_split")))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_every_region_and_zoom_covers_the_frame(self):
        for frame in ((1080, 1920), (1920, 1080), (1080, 1080)):
            for size in ((1920, 1080), (1440, 1080), (1080, 1920), (3840, 1600)):
                for region, *_rest in rz.REGIONS:
                    for zoom in (1.5, 2.0):
                        scene = R._Scene(frame)
                        strip = _strip(scene, size=size)
                        self.assertEqual(rz.zoom_to(scene, strip, region, zoom), "zoomed")
                        c = strip.crop
                        self.assertTrue(_covers(strip, scene, strip.transform.scale_x,
                                                (strip.transform.offset_x, strip.transform.offset_y),
                                                (c.min_x, c.max_x, c.min_y, c.max_y)), (frame, size, region, zoom))

    def test_it_reads_back_as_the_zoom_and_pushes_to_the_corner(self):
        scene = R._Scene((1920, 1080))
        strip = _strip(scene, size=(3840, 2160))
        rz.zoom_to(scene, strip, "TOP_LEFT", 2.0)
        f = rf.plain_framing_of(scene, strip)
        self.assertAlmostEqual(f["Zoom"], 2.0, places=4)
        self.assertAlmostEqual(f["Offset X"], -1.0, places=4)
        self.assertAlmostEqual(f["Offset Y"], 1.0, places=4)
        rz.zoom_to(scene, strip, "BOTTOM_RIGHT", 1.5)
        f = rf.plain_framing_of(scene, strip)
        self.assertEqual([round(f[k], 4) for k in ("Zoom", "Offset X", "Offset Y")], [1.5, 1.0, -1.0])
        rz.zoom_to(scene, strip, "CENTER", 2.0)
        f = rf.plain_framing_of(scene, strip)
        self.assertEqual([round(f[k], 4) + 0.0 for k in ("Offset X", "Offset Y")], [0.0, 0.0])

    def test_the_corner_pushes_the_picture_the_right_way(self):
        scene = R._Scene((1080, 1920))
        strip = _strip(scene)
        rz.zoom_to(scene, strip, "TOP_LEFT", 2.0)
        left_x = strip.transform.offset_x
        rz.zoom_to(scene, strip, "TOP_RIGHT", 2.0)
        self.assertGreater(left_x, strip.transform.offset_x)        # the right edge is shown: the picture sits further left
        self.assertGreater(left_x, 0)                               # the left edge shows: the picture sits to the right
        top_y = strip.transform.offset_y
        self.assertLess(top_y, 0)                                   # the top edge shows: the picture sits lower
        rz.zoom_to(scene, strip, "BOTTOM_LEFT", 2.0)
        self.assertGreater(strip.transform.offset_y, top_y)

    def test_a_strip_with_no_framing_gets_the_centre_crop_first(self):
        scene = R._Scene((1080, 1920))
        strip = _strip(scene)
        self.assertIsNone(rf.plain_marker(strip))
        rz.zoom_to(scene, strip, "CENTER", 1.5)
        self.assertEqual(dict(strip[rp.MARKER]), {"w": 1080, "h": 1920})

    def test_it_goes_on_from_zoom_in_and_pan(self):
        scene = R._Scene((1080, 1920))
        strip = _strip(scene)
        rz.zoom_to(scene, strip, "TOP_LEFT", 2.0)
        rf.apply_reframe(scene, strip, "ZOOM_IN", 0.1)
        self.assertAlmostEqual(rf.plain_framing_of(scene, strip)["Zoom"], 2.2, places=3)

    def test_reset_framing_undoes_it(self):
        scene = R._Scene((1080, 1920))
        strip = _strip(scene)
        rf.reframe_strip(scene, strip, "CROP")
        plain = (strip.transform.scale_x, strip.transform.offset_x, strip.crop.min_x)
        rz.zoom_to(scene, strip, "BOTTOM_RIGHT", 2.0)
        self.assertNotEqual((strip.transform.scale_x, strip.transform.offset_x), plain[:2])
        rf.apply_reframe(scene, strip, "RESET_FRAMING")
        now = (strip.transform.scale_x, strip.transform.offset_x, strip.crop.min_x)
        for a, b in zip(now, plain):
            self.assertAlmostEqual(a, b, places=6)
        self.assertAlmostEqual(strip.transform.offset_y, 0.0, places=6)
        self.assertAlmostEqual(rf.plain_framing_of(scene, strip)["Zoom"], 1.0, places=4)

    def test_unknown_region_and_zoom_are_refused(self):
        scene = R._Scene()
        strip = _strip(scene)
        with self.assertRaises(rf.ReframeError):
            rz.zoom_to(scene, strip, "MIDDLE", 2.0)
        with self.assertRaises(rf.ReframeError):
            rz.zoom_to(scene, strip, "CENTER", 1.0)
        with self.assertRaises(rf.ReframeError):
            rz.zoom_to(scene, strip, "CENTER", 40.0)

    def test_region_ids_as_an_agent_writes_them(self):
        for text, want in (("top left", "TOP_LEFT"), ("Top-Right", "TOP_RIGHT"), ("centre", "CENTER"), ("center", "CENTER"),
                           ("BOTTOM_LEFT", "BOTTOM_LEFT"), ("bottom right", "BOTTOM_RIGHT"), ("", ""), ("middle", ""), (None, "")):
            self.assertEqual(rz.region_id(text), want, text)


PROPS = ("offset_x", "offset_y", "scale_x", "scale_y")


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class ZoomCase(unittest.TestCase):

    def setUp(self):
        _split_free(self)
        self.patch = mock.patch.object(rz._layouts, "is_split_part", lambda strip: bool(strip.get("is_split")))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.scene = R._Scene((1080, 1920))
        self.strip = _strip(self.scene, left=1, right=201)
        self.keyed, self.notes = [], []

    def zoom(self, region, zoom, frame, auto=True, strip=None):
        strip = strip or self.strip
        _goto(self.scene, strip, frame)
        out = rz.zoom_to(self.scene, strip, region, zoom, auto, self.keyed, self.notes)
        _goto(self.scene, strip, frame)
        return out

    def props(self, strip=None):
        strip = strip or self.strip
        return {p: _pts(self.scene, strip, p) for p in PROPS}

    def frames(self, strip=None):
        return {p: [f for f, _v in pts] for p, pts in self.props(strip).items()}

    def preset(self, region, zoom):
        ox, oy = rz.zoom_offsets(region)
        return {"Offset X": ox, "Offset Y": oy, "Zoom": zoom}

    def assert_framing(self, frame, region, zoom, places=1, strip=None):
        got = _framing_at(self.scene, strip or self.strip, frame)
        for k, v in self.preset(region, zoom).items():
            self.assertAlmostEqual(got[k], v, places, (frame, k))


class TestAutoKeyingOn(ZoomCase):

    def test_zoom_to_keys_the_preset_as_one_framing_key_on_all_four_channels(self):
        self.assertEqual(self.zoom("TOP_LEFT", 2.0, 1), "zoomed")
        self.assertEqual(self.frames(), {p: [1] for p in PROPS})
        self.assertTrue(rf.frames_shared(self.scene, self.strip))
        self.assertEqual(self.keyed, [1])
        self.assert_framing(1, "TOP_LEFT", 2.0)
        c = self.strip.crop
        self.assertEqual((c.min_x, c.max_x, c.min_y, c.max_y), (0, 0, 0, 0))

    def test_two_zoom_tos_at_two_frames_are_a_punch_in_that_covers_the_frame_between(self):
        self.zoom("TOP_LEFT", 2.0, 1)
        self.zoom("CENTER", 1.5, 100)
        self.assertEqual(self.frames(), {p: [1, 100] for p in PROPS})
        self.assertTrue(rf.frames_shared(self.scene, self.strip))
        self.assertEqual(self.keyed, [1, 100])
        self.assert_framing(1, "TOP_LEFT", 2.0)
        self.assert_framing(100, "CENTER", 1.5)
        for frame in range(1, 201):
            self.assertGreaterEqual(_slack(self.scene, self.strip, frame), -1e-6, frame)
        kinds = {kp.interpolation for fc in self.scene.fcurves for kp in fc.keyframe_points}
        self.assertEqual(kinds, {"LINEAR"})                           # the picture covers the frame between keys

    def test_every_region_and_zoom_covers_the_frame_between_two_keys(self):
        for region, *_r in rz.REGIONS:
            for other, *_o in rz.REGIONS:
                scene = R._Scene((1080, 1920))
                strip = _strip(scene, left=1, right=101, size=(1920, 1080))
                for frame, where in ((1, region), (100, other)):
                    _goto(scene, strip, frame)
                    rz.zoom_to(scene, strip, where, 2.0, True)
                for frame in range(1, 101):
                    self.assertGreaterEqual(_slack(scene, strip, frame), -1e-6, (region, other, frame))

    def test_a_key_at_a_frame_that_has_one_replaces_it(self):
        self.zoom("TOP_LEFT", 2.0, 1)
        self.zoom("BOTTOM_RIGHT", 1.5, 1)
        self.assertEqual(self.frames(), {p: [1] for p in PROPS})
        self.assert_framing(1, "BOTTOM_RIGHT", 1.5)

    def test_zoom_to_on_a_followed_strip_keys_all_four_channels(self):
        rf.reframe_strip(self.scene, self.strip, "CROP")
        rf.apply_follow(self.scene, {"Shot": [(1, 0.3), (50, 0.5), (100, 0.8)]})
        self.assertEqual(set(self.frames()) - {"offset_x"}, {"offset_y", "scale_x", "scale_y"})
        self.assertEqual(self.frames()["offset_y"], [])
        self.zoom("CENTER", 2.0, 50)
        self.assertTrue(rf.frames_shared(self.scene, self.strip))
        self.assertEqual(self.frames()["scale_x"], [1, 50, 100])
        self.assert_framing(50, "CENTER", 2.0)

    def test_reset_framing_takes_the_keys_away(self):
        self.zoom("TOP_LEFT", 2.0, 1)
        self.zoom("CENTER", 1.5, 100)
        rf.apply_reframe(self.scene, self.strip, "RESET_FRAMING")
        self.assertEqual(self.scene.fcurves, [])
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Zoom"], 1.0, places=4)

    def test_the_frame_size_changing_keeps_the_keys_and_the_cover(self):
        self.zoom("TOP_LEFT", 2.0, 1)
        self.zoom("BOTTOM_RIGHT", 1.5, 100)
        self.scene.render.resolution_x, self.scene.render.resolution_y = 1080, 1080
        self.assertEqual(rf.reframe_strip(self.scene, self.strip, "CROP"), "kept")
        self.assertEqual(self.frames(), {p: [1, 100] for p in PROPS})
        for frame in range(1, 201, 9):
            self.assertGreaterEqual(_slack(self.scene, self.strip, frame), -1e-6, frame)


class TestAutoKeyingOff(ZoomCase):
    """A preset is an absolute framing: Auto Keying off sets a strip without keys and refuses one with keys (#769)."""

    def test_an_unkeyed_strip_is_set_and_gets_no_key(self):
        self.zoom("BOTTOM_RIGHT", 1.5, 40, auto=False)
        self.assertEqual(self.scene.fcurves, [])
        self.assertEqual(self.keyed, [])
        self.assert_framing(40, "BOTTOM_RIGHT", 1.5, places=2)
        self.assertEqual(self.notes, [])

    def _punched(self):
        self.zoom("TOP_LEFT", 2.0, 1)
        self.zoom("CENTER", 1.5, 100)
        self.keyed.clear()
        self.notes.clear()

    def _snapshot(self):
        return ({p: [(f, v) for f, v in pts] for p, pts in self.props().items()},
                {p: getattr(self.strip.transform, p) for p in PROPS})

    def test_a_keyed_strip_is_refused_and_nothing_changes(self):
        self._punched()
        _goto(self.scene, self.strip, 50)
        before = self._snapshot()
        with self.assertRaises(rf.ReframeError) as cm:
            self.zoom("BOTTOM_RIGHT", 2.0, 50, auto=False)
        self.assertEqual(str(cm.exception), "'Shot' has framing keys: turn Auto Keying on to key this framing at the current "
                                            "frame, or Reset Framing first.")
        self.assertEqual(self._snapshot(), before)

    def test_a_followed_strip_is_refused_the_same_way_and_keeps_its_follow(self):
        rf.reframe_strip(self.scene, self.strip, "CROP")
        rf.apply_follow(self.scene, {"Shot": [(1, 0.3), (50, 0.5), (100, 0.8)]})
        _goto(self.scene, self.strip, 50)
        before = self._snapshot()
        with self.assertRaises(rf.ReframeError):
            self.zoom("CENTER", 2.0, 50, auto=False)
        self.assertEqual(self._snapshot(), before)

    def test_the_report_line_says_keyed_at_a_frame_or_why_it_left_the_strip_alone(self):
        out = rz.zoom_strips(self.scene, [self.strip], "TOP_LEFT", 2.0, True)
        self.assertEqual(out["message"], "Zoomed 1 strip to Top Left at 2x, keyed at frame 1")
        out = rz.zoom_strips(self.scene, [self.strip], "CENTER", 1.5, False)
        self.assertEqual(out["done"], [])
        self.assertEqual(out["message"], "left alone: " + rr.refusal("Shot"))
        out = rz.zoom_strips(self.scene, [self.strip], "CENTER", 1.5, False, tool=True)
        self.assertIn("call zoom_to with key=true", out["message"])
        self.assertNotIn("turn Auto Keying on", out["message"])

    def test_with_auto_keying_on_the_preset_is_exact_at_the_frame_also_after_a_frame_change(self):
        self.zoom("TOP_LEFT", 2.0, 1)
        self.zoom("CENTER", 1.5, 100)
        for region, zoom, frame in (("BOTTOM_RIGHT", 2.0, 50), ("TOP_RIGHT", 1.5, 50), ("CENTER", 2.0, 77)):
            self.zoom(region, zoom, frame, auto=True)
            sh = self.strip.transform
            here = {p: getattr(sh, p) for p in PROPS}
            want = rp.plain_part(1920, 1080, 1080, 1920, *rz.zoom_offsets(region), zoom, free=True)
            self.assertAlmostEqual(here["scale_x"], want.scale, 6)
            self.assertAlmostEqual(here["offset_x"], want.offset[0], 6)
            self.assertAlmostEqual(here["offset_y"], want.offset[1], 6)
            _goto(self.scene, self.strip, 150)
            _goto(self.scene, self.strip, frame)
            self.assertEqual({p: getattr(sh, p) for p in PROPS}, here)
            self.assert_framing(frame, region, zoom, places=1)


class TestPart(unittest.TestCase):
    """Zoom To inside the part of a split follows the same rule (Frame Inside anchors)."""

    def zoom(self, backend, strips, region, zoom, auto):
        ox, oy = rz.zoom_offsets(region)
        return ra.zoom_inside(None, strips, ["clip"], backend, ox, oy, zoom, auto)

    def inside(self, top, backend, frame):
        rect = rl.part_rects("split_half", 1080, 1920)[0]
        return ra_ri.inside_from_framing(rl.Framing(*backend.anchors(top)[frame]), rect, 1920, 1080)

    def test_auto_keying_on_keys_an_anchor_at_the_current_frame(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        out = self.zoom(backend, strips, "TOP_LEFT", 2.0, True)
        self.assertEqual((out["status"], out["keyed"]), ("ok", ["clip"]))
        backend.frame = 60
        out = self.zoom(backend, strips, "CENTER", 1.5, True)
        self.assertEqual(sorted(backend.anchors(top)), [1, 60])
        now = self.inside(top, backend, 60)
        self.assertEqual([round(now.x, 3), round(now.y, 3), round(now.zoom, 3)], [0.0, 0.0, 1.5])

    def test_auto_keying_off_an_unkeyed_part_is_set(self):
        strips, top, _b, backend = _split("split_half")
        out = self.zoom(backend, strips, "BOTTOM_RIGHT", 2.0, False)
        self.assertEqual((out["status"], out["keyed"]), ("ok", []))
        self.assertFalse(backend.has_keys(None, top))
        got = ra.inside_of(None, top, backend)
        self.assertEqual([got["x"], got["y"], got["zoom"]], [1.0, -1.0, 2.0])

    def test_auto_keying_off_a_keyed_part_is_refused_and_nothing_changes(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        self.zoom(backend, strips, "TOP_LEFT", 2.0, True)
        backend.frame = 60
        self.zoom(backend, strips, "CENTER", 1.5, True)
        before = dict(backend.anchors(top))
        out = self.zoom(backend, strips, "BOTTOM_RIGHT", 2.0, False)
        self.assertEqual((out["status"], out["keyed"], dict(backend.anchors(top))), ("nothing", [], before))
        self.assertEqual(out["skipped"], [{"strip": "clip", "reason": rr.refusal("clip")[7:]}])

    def test_a_failure_inside_is_a_skip_with_its_reason_and_no_traceback(self):
        strips, top, _b, backend = _split("split_half")
        with mock.patch.object(backend, "key_part", side_effect=ra.LayoutError("could not key")):
            out = self.zoom(backend, strips, "CENTER", 2.0, True)
        self.assertEqual((out["status"], out["skipped"]), ("nothing", [{"strip": "clip", "reason": "could not key"}]))
        with mock.patch.object(ra, "_keyed_parts", side_effect=ValueError("bad anchors")):
            out = self.zoom(backend, strips, "CENTER", 2.0, True)
        self.assertEqual(out["skipped"], [{"strip": "clip", "reason": "bad anchors"}])
        with mock.patch.object(ra, "_show", side_effect=ra.LayoutError("cannot show")):
            out = self.zoom(backend, strips, "CENTER", 2.0, False)
        self.assertEqual(out["skipped"], [{"strip": "clip", "reason": "cannot show"}])

    def test_zoom_strips_never_lets_it_escape(self):
        strip = _strip(R._Scene((1080, 1920)))
        strip["is_split"] = True
        fake = {R._PKG + ".reframe_layouts": types.SimpleNamespace(BlenderBackend=lambda scene: None)}
        with mock.patch.dict(sys.modules, fake), \
                mock.patch.object(rz._layouts, "zoom_inside", return_value={"status": "nothing", "skipped": [
                    {"strip": "Shot", "reason": "could not key"}], "message": "no"}), \
                mock.patch.object(rz._layouts, "is_split_part", lambda s: True):
            out = rz.zoom_strips(R._Scene((1080, 1920)), [strip], "CENTER", 2.0, True)
        self.assertEqual((out["done"], out["skipped"]), ([], [{"strip": "Shot", "reason": "'Shot' could not key"}]))

    def test_the_other_part_is_untouched(self):
        strips, _top, bottom, backend = _split("split_half")
        self.zoom(backend, strips, "CENTER", 2.0, True)
        self.assertFalse(backend.has_keys(None, bottom))


ra_ri = _import("wand.reframe_inside")


def _old_punch(scene, strip, region="TOP_RIGHT", zoom=2.0):
    """What the code of #542 wrote for a Punch In: four keys (first frame, end of the ease-in, start of the ease-out, last
    frame) on scale and offsets, Bezier with auto-clamped handles, no crop, and the marker."""
    rf.reframe_strip(scene, strip, "CROP")
    left, right = int(strip.left_handle), int(strip.right_handle) - 1
    base = rp.plain_part(1920, 1080, 1080, 1920)
    ox, oy = rz.zoom_offsets(region)
    near = rp.plain_part(1920, 1080, 1080, 1920, ox, oy, zoom)
    rf._apply_part(strip, base._replace(crop=(0, 0, 0, 0)))                   # pylint: disable=protected-access
    t = strip.transform
    for frame, part in zip((left, left + 12, right - 12, right), (base, near, near, base)):
        t.scale_x = t.scale_y = part.scale
        t.offset_x, t.offset_y = part.offset
        for prop in PROPS:
            t.keyframe_insert(prop, frame=frame)
    for fc in scene.fcurves:
        for kp in fc.keyframe_points:
            kp.interpolation = "BEZIER"
            kp.handle_left_type = kp.handle_right_type = "AUTO_CLAMPED"
    t.scale_x = t.scale_y = base.scale
    t.offset_x, t.offset_y = base.offset
    strip[rp.PUNCH] = {"region": region, "zoom": zoom, "ease": 0.5, "base": [0.0, 0.0, 1.0]}


class TestOldPunchIns(ZoomCase):
    """A strip a build before #769 punched in: the keys play as they did until a framing tool touches the strip."""

    def setUp(self):
        super().setUp()
        _old_punch(self.scene, self.strip)
        self.frames_probe = (1, 12, 60, 150, 200)

    def values(self):
        out = {}
        for frame in self.frames_probe:
            _goto(self.scene, self.strip, frame)
            out[frame] = tuple(round(getattr(self.strip.transform, p), 9) for p in PROPS)
        return out

    def test_it_is_a_punch_in_with_its_marker_and_keys_before_any_touch(self):
        self.assertIsNotNone(self.strip.get(rp.PUNCH))
        self.assertEqual(self.frames(), {p: [1, 13, 188, 200] for p in PROPS})
        self.assertEqual(self.values(), self.values())                 # reading it changes nothing
        self.assertIsNotNone(self.strip.get(rp.PUNCH))

    def test_a_pan_drops_the_marker_keeps_the_keys_and_the_invariants_hold(self):
        keys = (1, 13, 188, 200)
        before = {}
        for frame in keys:
            _goto(self.scene, self.strip, frame)
            before[frame] = tuple(round(getattr(self.strip.transform, p), 9) for p in PROPS)
        _goto(self.scene, self.strip, 60)
        out = rf.apply_reframe(self.scene, self.strip, "RIGHT", 0.1, True, self.keyed, self.notes)
        self.assertEqual(out, "nudged")
        self.assertIsNone(self.strip.get(rp.PUNCH))
        self.assertTrue(rf.frames_shared(self.scene, self.strip))
        self.assertEqual(self.frames(), {p: [1, 13, 60, 188, 200] for p in PROPS})
        self.assertIn(rf.LINEAR_NOTE, self.notes)                      # eased keys made linear, and it says so
        for frame in keys:                                             # the other keys are where they were
            _goto(self.scene, self.strip, frame)
            self.assertEqual(tuple(round(getattr(self.strip.transform, p), 9) for p in PROPS), before[frame], frame)
        for frame in range(1, 201):
            self.assertGreaterEqual(_slack(self.scene, self.strip, frame), -1e-6, frame)

    def test_pan_and_zoom_with_auto_keying_off_move_the_keys_and_add_none(self):
        for action in ("RIGHT", "ZOOM_IN"):
            scene = R._Scene((1080, 1920))
            strip = _strip(scene, left=1, right=201)
            _old_punch(scene, strip)
            n = rf.framing_key_count(scene, strip)
            notes = []
            rf.apply_reframe(scene, strip, action, 0.1, False, [], notes)
            self.assertIsNone(strip.get(rp.PUNCH), action)
            self.assertEqual(rf.framing_key_count(scene, strip), n, action)
            self.assertIn("every key of 'Shot' moved (4 keys)", notes)

    def test_zoom_to_works_on_it_and_drops_the_marker(self):
        self.zoom("BOTTOM_LEFT", 2.0, 100, auto=True)
        self.assertIsNone(self.strip.get(rp.PUNCH))
        self.assertTrue(rf.frames_shared(self.scene, self.strip))
        self.assertEqual(self.frames()["scale_x"], [1, 13, 100, 188, 200])

    def test_follow_subject_no_longer_skips_it(self):
        ok, skipped = rf._follow_targets(self.scene, [self.strip])        # pylint: disable=protected-access
        self.assertEqual(([s.name for s in ok], skipped), (["Shot"], []))
        rf.apply_follow(self.scene, {"Shot": [(1, 0.2), (40, 0.8)]})
        self.assertIsNone(self.strip.get(rp.PUNCH))
        self.assertEqual(self.frames()["scale_x"], [])
        self.assertEqual(self.frames()["offset_x"], [1, 40])

    def test_frame_subject_and_centre_crop_again_work_on_it(self):
        self.assertIn(self.strip.name, [s.name for s in rf._follow_targets(self.scene, [self.strip])[0]])   # pylint: disable=protected-access
        self.scene.render.resolution_x, self.scene.render.resolution_y = 1080, 1080
        self.assertEqual(rf.reframe_strip(self.scene, self.strip, "CROP"), "kept")
        self.assertIsNone(self.strip.get(rp.PUNCH))
        self.assertEqual(dict(self.strip[rp.MARKER]), {"w": 1080, "h": 1080})
        self.assertEqual(self.frames(), {p: [1, 13, 188, 200] for p in PROPS})
        for frame in range(1, 201, 7):
            self.assertGreaterEqual(_slack(self.scene, self.strip, frame), -1e-6, frame)

    def test_reset_framing_clears_it(self):
        rf.apply_reframe(self.scene, self.strip, "RESET_FRAMING")
        self.assertEqual(self.scene.fcurves, [])
        self.assertIsNone(self.strip.get(rp.PUNCH))

    def test_frame_subject_really_runs_on_it(self):
        _goto(self.scene, self.strip, 60)
        said = rf.frame_subject(self.scene, self.strip, "face", (0.3, 0.3, 0.1, 0.2), True)
        self.assertIsNone(self.strip.get(rp.PUNCH))
        self.assertTrue(rf.frames_shared(self.scene, self.strip))
        self.assertIn("keyed at frame 60", said)
        self.assertIn(60, self.frames()["offset_x"])
        for frame in range(1, 201):
            self.assertGreaterEqual(_slack(self.scene, self.strip, frame), -1e-6, frame)

    def _make_vertical(self, **kw):
        self.scene.name = "Scene"
        captions = types.SimpleNamespace(relayout_captions=lambda scene, old: {})
        with mock.patch.dict(sys.modules, {R._PKG + ".captions_ops": captions}):
            return rf.make_vertical(self.scene, "CROP", False, kw.pop("resolution", "1080x1080"), names=kw.pop("names", ["Shot"]))

    def test_make_vertical_run_again_keeps_the_keys_covered_and_reports_the_linear_note(self):
        out = self._make_vertical()
        self.assertEqual((out["kept"], out["skipped"]), (["Shot"], []))
        self.assertIn(rf.LINEAR_NOTE, out["notes"])
        self.assertIsNone(self.strip.get(rp.PUNCH))
        self.assertEqual(dict(self.strip[rp.MARKER]), {"w": 1080, "h": 1080})
        self.assertEqual(self.frames(), {p: [1, 13, 188, 200] for p in PROPS})
        for frame in range(1, 201, 7):
            self.assertGreaterEqual(_slack(self.scene, self.strip, frame), -1e-6, frame)

    def test_make_vertical_leaves_a_strip_with_a_locked_curve_alone_and_goes_on(self):
        other = _strip(self.scene, name="Other")
        self.scene.fcurves[0].lock = True
        out = self._make_vertical(names=["Shot", "Other"])
        self.assertEqual([x["strip"] for x in out["skipped"]], ["Shot"])
        self.assertIn("locked", out["skipped"][0]["reason"])
        self.assertEqual(out["added"], ["Other"])
        self.assertIsNotNone(self.strip.get(rp.PUNCH))                 # untouched, with its message
        self.assertIsNotNone(rf.plain_marker(other))

    def test_a_locked_curve_keeps_the_marker_and_says_so(self):
        self.scene.fcurves[0].lock = True
        with self.assertRaises(rf.ReframeError):
            rf.apply_reframe(self.scene, self.strip, "RIGHT", 0.1, True)
        self.assertIsNotNone(self.strip.get(rp.PUNCH))


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestRefusals(unittest.TestCase):

    def setUp(self):
        _split_free(self)
        self.patch = mock.patch.object(rz._layouts, "is_split_part", lambda strip: bool(strip.get("is_split")))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.scene = R._Scene((1080, 1920))

    def test_a_blur_fill_strip_is_refused_and_a_plain_modifier_converted(self):
        strip = _strip(self.scene)
        R._with_modifier(strip, blur=True)
        with self.assertRaises(rf.ReframeError):
            rz.zoom_to(self.scene, strip, "CENTER", 2.0)
        other = _strip(self.scene, name="Other")
        R._with_modifier(other)
        self.assertEqual(rz.zoom_to(self.scene, other, "TOP_LEFT", 2.0), "zoomed")
        self.assertEqual(other.modifiers, [])

    def test_a_part_of_a_split_zooms_inside_the_part(self):
        # #741: handed to Frame Inside (reframe_part_741 has the maths), not refused
        strip = _strip(self.scene)
        strip["is_split"] = True
        with mock.patch.object(rz, "_zoom_part", return_value="zoomed") as part:
            self.assertEqual(rz.zoom_to(self.scene, strip, "TOP_LEFT", 1.5), "zoomed")
        part.assert_called_once_with(self.scene, strip, "TOP_LEFT", 1.5, False, mock.ANY, mock.ANY)

    def test_a_part_of_a_split_has_a_zoom_limit(self):
        strip = _strip(self.scene)
        strip["is_split"] = True
        with self.assertRaises(rf.ReframeError) as cm:
            rz.zoom_to(self.scene, strip, "CENTER", 6.0)
        self.assertIn("up to 4", str(cm.exception))

    def test_zoom_strips_says_what_it_did_and_what_it_left(self):
        a, b = _strip(self.scene, name="A"), _strip(self.scene, name="B")
        R._with_modifier(b, blur=True)
        out = rz.zoom_strips(self.scene, [a, b], "TOP_LEFT", 2.0)
        self.assertEqual(out["done"], ["A"])
        self.assertEqual([s["strip"] for s in out["skipped"]], ["B"])
        self.assertTrue(out["message"].startswith("Zoomed 1 strip to Top Left at 2x"))
        self.assertIn("left alone", out["message"])
        self.assertEqual(rz.zoom_strips(self.scene, [], "CENTER")["message"], "Nothing to zoom")


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestOtherKeys(ZoomCase):
    """What Follow Subject and Reset Framing do with the artist's own keys; what Zoom To does with a hand-keyed zoom."""

    def test_follow_subject_replaces_a_hand_keyed_zoom_and_reset_framing_takes_the_pan(self):
        rf.reframe_strip(self.scene, self.strip, "CROP")
        for frame, scale in ((11, 1.8), (60, 2.4)):
            self.strip.transform.scale_x = scale
            self.strip.transform.keyframe_insert("scale_x", frame=frame)
            self.strip.transform.offset_y = frame * 1.0
            self.strip.transform.keyframe_insert("offset_y", frame=frame)
        replaced = {}
        rf.apply_follow(self.scene, {"Shot": [(11, 0.3), (40, 0.7)]}, replaced=replaced)
        paths = {fc.data_path.rsplit(".", 1)[1] for fc in self.scene.fcurves}
        self.assertEqual(paths, {"offset_x"})                               # Follow Subject replaces the framing animation (#745)
        self.assertEqual(replaced, {"Shot": 4})
        rf._clear_plain_keys(self.scene, self.strip)                        # pylint: disable=protected-access
        self.assertEqual({fc.data_path for fc in self.scene.fcurves}, set())   # its own clearing path takes the pan keys
        rf.clear_plain(self.scene, self.strip)                              # Reset Framing: every framing key goes (#745)
        self.assertEqual(self.scene.fcurves, [])

    def test_zoom_to_on_a_hand_keyed_zoom_follows_the_rule(self):
        rf.reframe_strip(self.scene, self.strip, "CROP")
        self.strip.transform.keyframe_insert("scale_x", frame=11)
        self.zoom("CENTER", 2.0, 11)                                        # Auto Keying on: one framing key at 11
        self.assertTrue(rf.frames_shared(self.scene, self.strip))
        self.assert_framing(11, "CENTER", 2.0)
        with self.assertRaises(rf.ReframeError):                            # off: a keyed framing is refused, nothing moves
            self.zoom("TOP_LEFT", 1.5, 11, auto=False)
        self.assertEqual(self.frames(), {p: [11] for p in PROPS})
        self.assert_framing(11, "CENTER", 2.0)


class TestToolArguments(unittest.TestCase):
    """``reframe_strips``: ``zoom_to`` uses the existing ``zoom`` as its factor (#625 gave it Frame Inside's meaning)."""

    @classmethod
    def setUpClass(cls):
        from tests import test_frame_inside_625 as F
        cls.F = F
        cls._patch = mock.patch.dict(sys.modules, F._fake_modules())
        cls._patch.start()
        cls.mod = F._import("reframe_layouts")
        cls.zoomer = F._import("reframe_zoom")

    @classmethod
    def tearDownClass(cls):
        cls._patch.stop()

    def _run(self, auto=False, **kw):
        mod, F = self.mod, self.F
        scene = types.SimpleNamespace(name="Scene", sequence_editor=object(),
                                      tool_settings=types.SimpleNamespace(use_keyframe_insert_auto=auto))
        strips = F._edit()
        calls = []
        done = {"done": ["clip"], "skipped": [], "message": "Zoomed 1 strip"}

        def zoom_strips(scene_, found, region, factor, auto_key=False, tool=False):
            calls.append((region, factor, auto_key, [s.name for s in found]))
            return done
        with mock.patch.object(mod._wand, "_tool_scene", return_value=scene), \
                mock.patch.object(mod, "_level_strips", return_value=strips), \
                mock.patch.object(mod, "BlenderBackend", lambda _scene: F.KeyedStand()), \
                mock.patch.object(mod._wand, "_push_undo") as undo, \
                mock.patch.object(sys.modules[mod.__package__ + ".reframe_zoom"], "zoom_strips", zoom_strips):
            out = mod.tool_reframe_strips(strips=["clip"], **kw)
        return out, calls, undo

    def test_zoom_to_alone_zooms_by_two(self):
        out, calls, undo = self._run(zoom_to="top left")
        self.assertEqual((out["status"], out["zoomed"]), ("ok", ["clip"]))
        self.assertEqual(calls, [("TOP_LEFT", 2.0, False, ["clip"])])
        self.assertEqual(undo.call_count, 1)

    def test_a_given_zoom_is_the_factor(self):
        _out, calls, _undo = self._run(zoom_to="centre", zoom=1.5)
        self.assertEqual(calls, [("CENTER", 1.5, False, ["clip"])])
        _out, calls, _undo = self._run(zoom_to="centre", zoom=3.5)
        self.assertEqual(calls[0][1], 3.5)

    def test_the_factor_is_more_than_one_and_up_to_four(self):
        for bad in (1.0, 0.5, 4.5, "x"):
            out, calls, undo = self._run(zoom_to="centre", zoom=bad)
            self.assertEqual(out["status"], "error", bad)
            self.assertIn("up to 4", out["message"])
            self.assertEqual(calls, [])
            undo.assert_not_called()

    def test_zoom_to_with_pan_is_refused_with_the_reason(self):
        for kw in ({"pan_x": 0.5}, {"pan_y": -1}):
            out, calls, undo = self._run(zoom_to="centre", **kw)
            self.assertEqual(out["status"], "error", kw)
            self.assertIn("cannot be combined", out["message"])
            self.assertEqual(calls, [])
            undo.assert_not_called()

    def test_key_with_zoom_to_keys_whatever_the_scenes_auto_keying_says(self):
        for scene_auto in (False, True):
            for key in (False, True):
                _out, calls, _undo = self._run(zoom_to="centre", key=key, auto=scene_auto)
                self.assertEqual(calls, [("CENTER", 2.0, key or scene_auto, ["clip"])], (scene_auto, key))

    def test_key_with_zoom_to_does_not_also_key_frame_inside(self):
        out, calls, _undo = self._run(zoom_to="centre", key=True)
        self.assertNotIn("framed", out)
        self.assertEqual(len(calls), 1)

    def test_the_old_punch_in_argument_is_ignored_with_a_note_and_never_fails(self):
        out, calls, _undo = self._run(zoom_to="centre", zoom=1.5, punch_in=True)
        self.assertEqual((out["status"], out["zoomed"]), ("ok", ["clip"]))
        self.assertEqual(calls, [("CENTER", 1.5, False, ["clip"])])         # zoomed like any other call
        self.assertIn("punch_in is ignored: call zoom_to with key=true at two frames", out["message"])
        out, calls, _undo = self._run(punch_in=True)
        self.assertEqual(out["status"], "ok")
        self.assertIn("punch_in is ignored", out["message"])
        out, _calls, _undo = self._run(zoom_to="centre")
        self.assertNotIn("punch_in", out["message"])

    def test_the_tool_text_no_longer_offers_a_punch_in(self):
        tool = (_TOOLS / "reframe_strips.py").read_text(encoding="utf-8")
        self.assertIn("punch_in: Ignored (removed)", tool)
        self.assertNotIn("eases in", tool)

    def test_without_zoom_to_zoom_is_frame_insides(self):
        out, calls, _undo = self._run(zoom=2, pan_x=0.5)
        self.assertEqual(calls, [])
        self.assertNotEqual(out.get("zoomed"), ["clip"])

    def test_an_unknown_region_is_named(self):
        out, calls, _undo = self._run(zoom_to="nowhere")
        self.assertEqual(out["status"], "error")
        self.assertIn("centre, top_left", out["message"])

    def test_the_tool_text_says_what_zoom_means_both_ways(self):
        tool = (_TOOLS / "reframe_strips.py").read_text(encoding="utf-8")
        self.assertIn("Without ``zoom_to``: Frame Inside", tool)
        self.assertIn("With ``zoom_to``", tool)
        self.assertIn("combined with ``pan_x``", tool)


class _Rec:
    """A layout stand-in recording the buttons drawn."""

    def __init__(self):
        self.log = []
        self.operator_context = ""
        self.scale_y = 1.0

    def separator(self):
        self.log.append(("--",))

    def column(self, align=False):
        return self

    def row(self, align=False):
        return self

    def label(self, text="", icon="NONE"):
        pass

    def operator(self, idname, text="", icon="NONE", icon_value=0):
        op = types.SimpleNamespace()
        self.log.append((idname, text, icon_value or icon, op))
        return op


rr = _import("wand.reframe_rule")


class TestNoPunchIn(unittest.TestCase):

    def test_the_dialog_has_no_punch_in_or_ease_and_the_code_is_gone(self):
        src = (_ADDON / "reframe_zoom.py").read_text(encoding="utf-8")
        self.assertEqual(src.count("punch_in"), 1)              # only the hidden, ignored property of old scripts
        line = next(x for x in src.splitlines() if "punch_in" in x)
        self.assertTrue("HIDDEN" in line and "SKIP_SAVE" in line and "BoolProperty" in line)
        for word in ("ease_s", "ease:", "redo_punch", "punch_frames", "Punch In"):
            self.assertNotIn(word, src, word)
        self.assertNotIn("ease_framing_keys", (_ADDON / "reframe.py").read_text(encoding="utf-8"))
        self.assertFalse(hasattr(rz, "punch_frames") or hasattr(rz, "redo_punch"))
        self.assertFalse(hasattr(rf, "ease_framing_keys"))

    def test_nothing_refuses_a_strip_for_its_punch_in_any_more(self):
        for path in (_ADDON / "reframe.py", _ADDON / "reframe_zoom.py", _ADDON / "wand" / "reframe_apply.py"):
            self.assertNotIn("has a Zoom To punch-in", path.read_text(encoding="utf-8"), path.name)


class TestPresetsAreOneList(unittest.TestCase):
    """#742: the submenu and the Zoom To panels show the same presets, each region with its own icon."""

    def _rows(self, log):
        return [(r[1], r[2], getattr(r[3], "region", None), getattr(r[3], "zoom", None), getattr(r[3], "dialog", None))
                for r in log if r[0] != "--"]

    def setUp(self):
        from unittest import mock
        self.real_icons = R._import("wand.icons")
        patcher = mock.patch.dict(sys.modules, {R._PKG + ".wand.icons": types.SimpleNamespace(icon_id=lambda name: 0)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_regions_are_in_the_frames_order_and_each_has_its_own_icon(self):
        self.assertEqual(rz.PANEL_ORDER, ("TOP_LEFT", "TOP_RIGHT", "CENTER", "BOTTOM_LEFT", "BOTTOM_RIGHT"))
        self.assertEqual(set(rz.REGION_ICONS), {r[0] for r in rz.REGIONS})
        self.assertEqual(len(set(rz.REGION_ICONS.values())), 5)                      # none repeated
        icons = self.real_icons
        for name in rz.REGION_ICONS.values():
            self.assertIn(name, icons.LAYOUT_ICON_NAMES)
            for theme in icons.THEMES:
                for size in icons.SIZES:
                    self.assertTrue(os.path.isfile(icons.png_path(name, theme, size)), name)

    def test_the_menu_draws_the_presets_in_that_order_with_those_icons(self):
        menu = _Rec()
        rz.BFACW_MT_reframe_zoom_to.draw(types.SimpleNamespace(layout=menu), None)
        rows = self._rows(menu.log)
        self.assertEqual(len(rows), 11)
        self.assertEqual([r[2] for r in rows[:5]], list(rz.PANEL_ORDER))
        self.assertEqual(menu.log[5][0], "--")                    # a separator after each zoom block
        self.assertEqual(rows[-1], ("Zoom To...", "ZOOM_IN", None, None, True))

    def test_a_sub_panel_has_the_five_regions_of_its_zoom_as_toolshelf_entries(self):
        for z_id, z_label, *_a in rz.ZOOMS:
            entries = rz.region_buttons(z_id)
            self.assertEqual([e.region for e in entries], list(rz.PANEL_ORDER))
            self.assertEqual({e.zoom for e in entries}, {z_id})
            self.assertEqual([e.label for e in entries], ["Top Left", "Top Right", "Centre", "Bottom Left", "Bottom Right"])
            self.assertEqual(rz.zoom_label(z_id), z_label)
            self.assertTrue(all(e.poll and callable(e.draw) for e in entries))          # for Bforartists' draw_entries
        self.assertEqual([rz.zoom_label(z[0]) for z in rz.ZOOMS], ["2x", "1.5x"])

    def test_the_entries_draw_their_own_icon_and_names_only_when_wide(self):
        wide, narrow = _Rec(), _Rec()
        for entry in rz.region_buttons("2.0"):
            entry.draw(wide, as_icon=False)
            entry.draw(narrow, as_icon=True)
        self.assertEqual([r[1] for r in wide.log], ["Top Left", "Top Right", "Centre", "Bottom Left", "Bottom Right"])
        self.assertTrue(all(r[1] == "" for r in narrow.log))
        self.assertEqual([r[2] for r in wide.log], ["ANCHOR_TOP", "ANCHOR_TOP", "ANCHOR_CENTER", "ANCHOR_BOTTOM", "ANCHOR_BOTTOM"])
        self.assertEqual([r[3].region for r in wide.log], list(rz.PANEL_ORDER))
        self.assertTrue(all(r[3].zoom == "2.0" for r in wide.log))
        self.assertFalse(any(hasattr(r[3], "punch_in") for r in wide.log))

    def test_the_toolshelf_draws_through_draw_entries_and_falls_back_to_a_column(self):
        seen = []
        rz.draw_toolshelf_entries(_Rec(), None, rz.region_buttons("1.5"),
                                  types.SimpleNamespace(draw_entries=lambda lay, ctx, ents: seen.append(ents)))
        self.assertEqual(len(seen[0]), 5)
        column = _Rec()
        rz.draw_toolshelf_entries(column, None, rz.region_buttons("1.5"), types.SimpleNamespace())
        self.assertEqual(len(self._rows(column.log)), 5)
        self.assertTrue(all(r[1] for r in column.log))                    # full-width buttons with names

        def boom(*_a):
            raise RuntimeError("changed")
        column = _Rec()
        rz.draw_toolshelf_entries(column, None, rz.region_buttons("1.5"), types.SimpleNamespace(draw_entries=boom))
        self.assertEqual(len(self._rows(column.log)), 5)

    def test_every_preset_sets_its_region_and_zoom_and_the_dialog_one_opens_the_dialog(self):
        panel = _Rec()
        for z_id, *_a in rz.ZOOMS:
            rz.draw_column(panel, rz.region_buttons(z_id))
        rz.draw_column(panel, [rz.dialog_button()])
        rows = self._rows(panel.log)
        self.assertEqual({(r[2], r[3]) for r in rows[:-1]},
                         {(r_id, z_id) for z_id, *_a in rz.ZOOMS for r_id, *_b in rz.REGIONS})
        self.assertEqual(rows[-1], ("Zoom To...", "ZOOM_IN", None, None, True))

    def test_each_button_has_its_own_tooltip(self):
        tips = set()
        for z_id, z_label, *_a in rz.ZOOMS:
            for r_id, r_label, *_b in rz.REGIONS:
                tip = rz.BFACW_OT_reframe_zoom_to.description(None, types.SimpleNamespace(region=r_id, zoom=z_id, dialog=False))
                tips.add(tip)
                self.assertIn(z_label, tip)
        self.assertEqual(len(tips), 10)
        self.assertTrue(any(t.startswith("Zoom to the top left corner of the picture, 2x") for t in tips))
        self.assertTrue(any(t.startswith("Zoom to the centre of the picture, 1.5x") for t in tips))
        dialog = rz.BFACW_OT_reframe_zoom_to.description(None, types.SimpleNamespace(region="", zoom="", dialog=True))
        self.assertIn("zoom you choose", dialog)
        self.assertNotIn("punch", dialog.lower())
        self.assertTrue(all(rr.ZOOM_TO_NOTE in t for t in tips))                 # the sentence the Zoom buttons share

    def test_the_icon_script_draws_the_five_icons(self):
        text = (_ROOT / "_misc" / "build_reframe_icons.py").read_text(encoding="utf-8")
        for name in rz.REGION_ICONS.values():
            self.assertIn('"{:s}"'.format(name), text)


class TestWhereItIs(unittest.TestCase):

    def test_the_menu_entries_all_have_icons_and_only_the_dialog_one_has_dots(self):
        # #742: the submenu and the Zoom To panels draw the same presets (``preset_rows``)
        icons = (_ROOT / "tests" / "data" / "blender_icons.txt").read_text(encoding="utf-8").split()
        rows = [row for row in rz.preset_rows() if row is not None]
        self.assertEqual(len(rows), 11)
        for label, _region, _zoom, icon_name, _png in rows:
            self.assertIn(icon_name, icons, label)
        self.assertEqual([r[0] for r in rows if r[0].endswith("...")], ["Zoom To..."])
        src = (_ADDON / "reframe_zoom.py").read_text(encoding="utf-8")
        menu = src[src.index("class BFACW_MT_reframe_zoom_to"):src.index("_CLASSES =")]
        self.assertEqual(len(re.findall(r"layout\.operator\(", menu)), 0)       # drawn through the buttons
        self.assertIn("button.draw(layout, as_icon=False)", menu)
        self.assertIn("icon=icon(self.icon)", src[src.index("class ZoomButton"):src.index("def buttons")])

    def test_every_region_and_zoom_has_a_tooltip_and_a_blender_icon(self):
        icons = (_ROOT / "tests" / "data" / "blender_icons.txt").read_text(encoding="utf-8").split()
        for ident, label, tip, icon in rz.REGIONS + rz.ZOOMS:
            self.assertTrue(label and tip and icon in icons, (ident, icon))

    def test_the_reframe_menu_lists_zoom_to_before_reset_framing(self):
        entries = R._import("wand.reframe_entries")
        ids = [e.id for e in entries.rows("reframe", "x") if e is not entries.SEPARATOR]
        self.assertLess(ids.index("zoom_to"), ids.index("reset"))
        self.assertEqual(next(e for e in entries.ENTRIES if e.id == "zoom_to").menu, "BFACW_MT_reframe_zoom_to")

    def test_registered_with_reframe(self):
        src = (_ADDON / "reframe.py").read_text(encoding="utf-8")
        self.assertIn("reframe_zoom.register()", src)
        self.assertIn("reframe_zoom.unregister()", src)

    def test_the_tool_takes_the_arguments_and_the_docs_say_so(self):
        tool = (_TOOLS / "reframe_strips.py").read_text(encoding="utf-8")
        for name in ("zoom_to", "zoom", "punch_in"):          # the old argument is still taken
            self.assertIn("            {:s}:".format(name), tool)
        docs = (_ADDON / "skills" / "mcp_tools.md").read_text(encoding="utf-8")
        self.assertIn("zoom_to", docs)
        self.assertIn("reframe_zoom_to", docs)


if __name__ == "__main__":
    unittest.main()
