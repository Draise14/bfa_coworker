# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #542 Zoom To: quick presets (the centre or a corner, 1.5x or 2x) that set a strip's own crop and transform,
optionally keyed as a punch-in over the shot (made-up strips on the stand-ins of ``test_reframe_plain_632``).

1. The preset: every region at both zooms leaves the frame covered (no black areas) on landscape and vertical frames,
   reads back as the zoom it was made with, and pushes the picture to the right edge.
2. Punch In: four keys on scale and offset, the strip's first frame, the end of the ease-in, the start of the ease-out and
   its last frame; the picture covers the frame at each key and at every blend between them; the crop is zero.
3. Reset Framing takes every key, the tag, the crop and the offsets away; Zoom To again replaces a punch-in; a nudge is
   refused; a followed strip, a Blur Fill strip, a split's part and a too short strip are refused with the reason.
4. The operator, its menu, the tool arguments.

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


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestPunchIn(unittest.TestCase):

    def setUp(self):
        _split_free(self)
        self.patch = mock.patch.object(rz._layouts, "is_split_part", lambda strip: bool(strip.get("is_split")))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.scene = R._Scene((1080, 1920))
        self.strip = _strip(self.scene, left=11, right=131)          # 120 frames at 24 fps: 5 s

    def punch(self, region="TOP_RIGHT", zoom=2.0, ease=0.5):
        return rz.zoom_to(self.scene, self.strip, region, zoom, True, ease)

    def test_the_key_frames_ease_in_hold_and_ease_out(self):
        self.assertEqual(self.punch(), "punched")
        for prop in ("scale_x", "scale_y", "offset_x", "offset_y"):
            self.assertEqual([f for f, _v in _curve(self.scene, self.strip, prop)], [11, 23, 118, 130], prop)

    def test_the_ends_are_the_plain_framing_and_the_middle_the_zoomed_one(self):
        self.punch("BOTTOM_LEFT", 2.0)
        base = rp.plain_part(1920, 1080, 1080, 1920)
        scale = _curve(self.scene, self.strip, "scale_x")
        self.assertAlmostEqual(scale[0][1], base.scale, places=6)
        self.assertAlmostEqual(scale[3][1], base.scale, places=6)
        self.assertAlmostEqual(scale[1][1], scale[2][1], places=9)
        self.assertAlmostEqual(scale[1][1], base.scale * 2.0, places=6)
        self.assertGreater(_curve(self.scene, self.strip, "offset_x")[1][1], 0)   # the left edge shows
        self.assertGreater(_curve(self.scene, self.strip, "offset_y")[1][1], 0)   # the bottom edge shows
        self.assertAlmostEqual(_curve(self.scene, self.strip, "offset_x")[0][1], 0.0, places=6)

    def test_the_frame_is_covered_at_every_key_and_every_blend(self):
        for region, *_rest in rz.REGIONS:
            for zoom in (1.5, 2.0):
                scene = R._Scene((1080, 1920))
                strip = _strip(scene, left=1, right=97, size=(1920, 1080))
                rz.zoom_to(scene, strip, region, zoom, True, 0.5)
                curves = {p: _curve(scene, strip, p) for p in ("scale_x", "offset_x", "offset_y")}
                for frame in range(1, 97):
                    self.assertTrue(_covers(strip, scene, _at(curves["scale_x"], frame),
                                            (_at(curves["offset_x"], frame), _at(curves["offset_y"], frame))),
                                    (region, zoom, frame))

    def test_there_is_no_crop_while_keyed(self):
        self.punch()
        c = self.strip.crop
        self.assertEqual((c.min_x, c.max_x, c.min_y, c.max_y), (0, 0, 0, 0))

    def test_the_keys_are_smoothed_and_the_strip_is_tagged(self):
        self.punch("CENTER", 1.5, 0.4)
        self.assertEqual(dict(self.strip[rp.PUNCH]), {"region": "CENTER", "zoom": 1.5, "ease": 0.4, "base": [0.0, 0.0, 1.0]})
        self.assertTrue(all(kp.interpolation == "BEZIER" and kp.handle_left_type == "AUTO_CLAMPED"
                            for fc in self.scene.fcurves for kp in fc.keyframe_points))
        self.assertIsNotNone(rf.plain_marker(self.strip))

    def test_zoom_to_again_replaces_the_punch_in(self):
        self.punch("TOP_LEFT", 2.0)
        self.punch("CENTER", 1.5)
        self.assertEqual(len(self.scene.fcurves), 4)
        self.assertEqual(len(_curve(self.scene, self.strip, "scale_x")), 4)
        rz.zoom_to(self.scene, self.strip, "CENTER", 2.0)               # a static zoom takes the keys off
        self.assertEqual(self.scene.fcurves, [])
        self.assertIsNone(self.strip.get(rp.PUNCH))

    def test_reset_framing_takes_every_key_and_the_tag_away(self):
        self.punch()
        rf.apply_reframe(self.scene, self.strip, "RESET_FRAMING")
        self.assertEqual(self.scene.fcurves, [])
        self.assertIsNone(self.strip.get(rp.PUNCH))
        self.assertAlmostEqual(self.strip.transform.offset_x, 0.0, places=6)
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Zoom"], 1.0, places=4)
        self.assertGreater(self.strip.crop.min_x, 0)                    # the plain Centre Crop is back

    def test_a_nudge_on_a_punch_in_is_refused_with_the_way_out(self):
        self.punch()
        with self.assertRaises(rf.ReframeError) as cm:
            rf.apply_reframe(self.scene, self.strip, "ZOOM_IN")
        self.assertIn("Reset Framing", str(cm.exception))

    def test_a_short_ease_is_at_most_a_third_of_the_shot(self):
        self.assertEqual(rz.punch_frames(1, 31, 24.0, 5.0), [1, 10, 21, 30])
        self.assertEqual(rz.punch_frames(1, 121, 24.0, 0.5), [1, 13, 108, 120])
        self.assertIsNone(rz.punch_frames(1, 6, 24.0, 0.5))
        self.assertEqual(rz.punch_frames(1, 7, 24.0, 0.01), [1, 2, 5, 6])

    def test_a_too_short_strip_is_refused(self):
        strip = _strip(self.scene, left=200, right=204, name="Blip")
        with self.assertRaises(rf.ReframeError) as cm:
            rz.zoom_to(self.scene, strip, "CENTER", 2.0, True)
        self.assertIn("too short", str(cm.exception))
        self.assertEqual(self.scene.fcurves, [])


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestRefusals(unittest.TestCase):

    def setUp(self):
        _split_free(self)
        self.patch = mock.patch.object(rz._layouts, "is_split_part", lambda strip: bool(strip.get("is_split")))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.scene = R._Scene((1080, 1920))

    def test_a_followed_strip_is_refused(self):
        strip = _strip(self.scene)
        rf.reframe_strip(self.scene, strip, "CROP")
        rf.apply_follow(self.scene, {"Shot": [(1, 0.3), (25, 0.5), (49, 0.8)]})
        with self.assertRaises(rf.ReframeError) as cm:
            rz.zoom_to(self.scene, strip, "CENTER", 2.0)
        self.assertIn("Reset Framing", str(cm.exception))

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
        part.assert_called_once_with(self.scene, strip, "TOP_LEFT", 1.5, False)

    def test_a_part_of_a_split_has_no_punch_in_and_a_limit(self):
        strip = _strip(self.scene)
        strip["is_split"] = True
        with self.assertRaises(rf.ReframeError) as cm:
            rz.zoom_to(self.scene, strip, "CENTER", 2.0, True)
        self.assertIn("Punch In is not available inside a part", str(cm.exception))
        with self.assertRaises(rf.ReframeError) as cm:
            rz.zoom_to(self.scene, strip, "CENTER", 6.0)
        self.assertIn("up to 4", str(cm.exception))

    def test_zoom_strips_says_what_it_did_and_what_it_left(self):
        a, b = _strip(self.scene, name="A"), _strip(self.scene, name="B")
        rf.reframe_strip(self.scene, b, "CROP")
        rf.apply_follow(self.scene, {"B": [(1, 0.3), (25, 0.5), (49, 0.8)]})
        out = rz.zoom_strips(self.scene, [a, b], "TOP_LEFT", 2.0)
        self.assertEqual(out["done"], ["A"])
        self.assertEqual([s["strip"] for s in out["skipped"]], ["B"])
        self.assertTrue(out["message"].startswith("Zoomed 1 strip to Top Left at 2x"))
        self.assertIn("left alone", out["message"])
        out = rz.zoom_strips(self.scene, [a], "CENTER", 1.5, True)
        self.assertEqual(out["message"], "Zoomed 1 strip to Centre at 1.5x as a punch-in (eases in, holds, eases out)")
        self.assertEqual(rz.zoom_strips(self.scene, [], "CENTER")["message"], "Nothing to zoom")


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestPunchInAndTheRest(unittest.TestCase):
    """What the other Reframe tools do with a punched-in strip, and what Zoom To leaves of the artist's own keys."""

    def setUp(self):
        _split_free(self)
        self.patch = mock.patch.object(rz._layouts, "is_split_part", lambda strip: bool(strip.get("is_split")))
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.scene = R._Scene((1080, 1920))
        self.strip = _strip(self.scene, left=11, right=131)

    def test_the_punch_eases_from_and_back_to_the_framing_the_strip_had(self):
        rf.reframe_strip(self.scene, self.strip, "CROP")
        rf.build_plain(self.scene, self.strip, {"Offset X": 0.5, "Offset Y": -0.5, "Zoom": 1.3})
        had = rf.plain_framing_of(self.scene, self.strip)
        rz.zoom_to(self.scene, self.strip, "TOP_LEFT", 2.0, True, 0.5)
        for prop in ("scale_x", "offset_x", "offset_y"):
            pts = _curve(self.scene, self.strip, prop)
            self.assertAlmostEqual(pts[0][1], pts[3][1], places=6)
        want = rp.plain_part(1920, 1080, 1080, 1920, had["Offset X"], had["Offset Y"], had["Zoom"])
        self.assertAlmostEqual(_curve(self.scene, self.strip, "scale_x")[0][1], want.scale, places=6)
        self.assertAlmostEqual(_curve(self.scene, self.strip, "offset_x")[0][1], want.offset[0], places=4)
        self.assertAlmostEqual(_curve(self.scene, self.strip, "offset_y")[3][1], want.offset[1], places=4)
        # the blend between two covered framings is covered, from any start
        curves = {p: _curve(self.scene, self.strip, p) for p in ("scale_x", "offset_x", "offset_y")}
        for frame in range(11, 131):
            self.assertTrue(_covers(self.strip, self.scene, _at(curves["scale_x"], frame),
                                    (_at(curves["offset_x"], frame), _at(curves["offset_y"], frame))), frame)
        # a second punch starts from the same framing, not from the first one's end
        rz.zoom_to(self.scene, self.strip, "BOTTOM_RIGHT", 1.5, True, 0.5)
        self.assertAlmostEqual(_curve(self.scene, self.strip, "scale_x")[0][1], want.scale, places=6)

    def test_follow_subject_skips_a_punched_in_strip_and_says_why(self):
        rz.zoom_to(self.scene, self.strip, "CENTER", 2.0, True)
        other = _strip(self.scene, name="Other")
        rf.reframe_strip(self.scene, other, "CROP")
        ok, skipped = rf._follow_targets(self.scene, [self.strip, other])
        self.assertEqual([s.name for s in ok], ["Other"])
        self.assertEqual(len(skipped), 1)
        self.assertIn("punch-in", skipped[0])
        self.assertIn("Reset Framing", skipped[0])
        before = _curve(self.scene, self.strip, "offset_x")
        rf.apply_follow(self.scene, {"Shot": [(11, 0.2), (40, 0.8)]})
        self.assertEqual(_curve(self.scene, self.strip, "offset_x"), before)

    def test_centre_crop_run_again_keys_the_punch_from_its_tag_not_with_follow_maths(self):
        rz.zoom_to(self.scene, self.strip, "TOP_RIGHT", 2.0, True, 0.5)
        keys_before = {p: _curve(self.scene, self.strip, p) for p in ("scale_x", "offset_x", "offset_y")}
        self.assertEqual(rf.reframe_strip(self.scene, self.strip, "CROP"), "kept")
        for p, pts in keys_before.items():
            self.assertEqual(_curve(self.scene, self.strip, p), pts)
        self.assertEqual(self.strip[rp.PUNCH]["region"], "TOP_RIGHT")
        # a new frame size: the keys are made again for it, still covered
        self.scene.render.resolution_x, self.scene.render.resolution_y = 1080, 1080
        self.assertEqual(rf.reframe_strip(self.scene, self.strip, "CROP"), "kept")
        self.assertEqual(dict(self.strip[rp.MARKER]), {"w": 1080, "h": 1080})
        curves = {p: _curve(self.scene, self.strip, p) for p in ("scale_x", "offset_x", "offset_y")}
        self.assertEqual(len(curves["scale_x"]), 4)
        for frame in range(11, 131, 7):
            self.assertTrue(_covers(self.strip, self.scene, _at(curves["scale_x"], frame),
                                    (_at(curves["offset_x"], frame), _at(curves["offset_y"], frame))), frame)

    def test_a_hand_keyed_zoom_survives_follow_subject_and_reset_framing_takes_it(self):
        rf.reframe_strip(self.scene, self.strip, "CROP")
        for frame, scale in ((11, 1.8), (60, 2.4)):
            self.strip.transform.scale_x = scale
            self.strip.transform.keyframe_insert("scale_x", frame=frame)
            self.strip.transform.offset_y = frame * 1.0
            self.strip.transform.keyframe_insert("offset_y", frame=frame)
        rf.apply_follow(self.scene, {"Shot": [(11, 0.3), (40, 0.7)]})
        paths = {fc.data_path.rsplit(".", 1)[1] for fc in self.scene.fcurves}
        self.assertEqual(paths, {"scale_x", "offset_y", "offset_x"})       # Follow Subject added its pan; the zoom keys stay
        rf._clear_plain_keys(self.scene, self.strip)                        # pylint: disable=protected-access
        paths = {fc.data_path.rsplit(".", 1)[1] for fc in self.scene.fcurves}   # what Follow Subject's own clearing path does
        self.assertEqual(paths, {"scale_x", "offset_y"})                    # only the pan keys went, as before this change
        rf.clear_plain(self.scene, self.strip)                              # Reset Framing: every framing key goes (#745)
        self.assertEqual(self.scene.fcurves, [])

    def test_zoom_to_replaces_every_framing_key_because_it_is_the_new_framing(self):
        rf.reframe_strip(self.scene, self.strip, "CROP")
        self.strip.transform.keyframe_insert("scale_x", frame=11)
        rz.zoom_to(self.scene, self.strip, "CENTER", 2.0)
        self.assertEqual(self.scene.fcurves, [])

    def test_a_punch_strips_keys_all_go_with_the_tag(self):
        rz.zoom_to(self.scene, self.strip, "CENTER", 2.0, True)
        self.assertEqual(len(self.scene.fcurves), 4)
        rf.clear_plain(self.scene, self.strip)
        self.assertEqual(self.scene.fcurves, [])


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

    def _run(self, **kw):
        mod, F = self.mod, self.F
        scene = types.SimpleNamespace(name="Scene", sequence_editor=object())
        strips = F._edit()
        calls = []
        done = {"done": ["clip"], "skipped": [], "message": "Zoomed 1 strip"}

        def zoom_strips(scene_, found, region, factor, punch_in=False, ease_s=0.5):
            calls.append((region, factor, punch_in, [s.name for s in found]))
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

    def test_a_given_zoom_is_the_factor_and_punch_in_goes_on(self):
        _out, calls, _undo = self._run(zoom_to="centre", zoom=1.5, punch_in=True)
        self.assertEqual(calls, [("CENTER", 1.5, True, ["clip"])])
        _out, calls, _undo = self._run(zoom_to="centre", zoom=3.5)
        self.assertEqual(calls[0][1], 3.5)

    def test_the_factor_is_more_than_one_and_up_to_four(self):
        for bad in (1.0, 0.5, 4.5, "x"):
            out, calls, undo = self._run(zoom_to="centre", zoom=bad)
            self.assertEqual(out["status"], "error", bad)
            self.assertIn("up to 4", out["message"])
            self.assertEqual(calls, [])
            undo.assert_not_called()

    def test_zoom_to_with_pan_or_key_is_refused_with_the_reason(self):
        for kw in ({"pan_x": 0.5}, {"pan_y": -1}, {"key": True}):
            out, calls, undo = self._run(zoom_to="centre", **kw)
            self.assertEqual(out["status"], "error", kw)
            self.assertIn("cannot be combined", out["message"])
            self.assertEqual(calls, [])
            undo.assert_not_called()

    def test_punch_in_without_zoom_to_is_refused(self):
        out, calls, _undo = self._run(punch_in=True, zoom=2)
        self.assertEqual(out["status"], "error")
        self.assertIn("punch_in goes with zoom_to", out["message"])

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
        self.assertIn("Cannot be combined with ``pan_x``", tool)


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
        self.assertEqual(rows[-1], ("Zoom To...", "KEYFRAME_HLT", None, None, True))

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
        self.assertTrue(all(r[3].zoom == "2.0" and r[3].punch_in is False for r in wide.log))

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
        self.assertEqual(rows[-1], ("Zoom To...", "KEYFRAME_HLT", None, None, True))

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
        self.assertIn("options", rz.BFACW_OT_reframe_zoom_to.description(None, types.SimpleNamespace(region="", zoom="", dialog=True)))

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
        for name in ("zoom_to", "zoom", "punch_in"):
            self.assertIn("            {:s}:".format(name), tool)
        docs = (_ADDON / "skills" / "mcp_tools.md").read_text(encoding="utf-8")
        self.assertIn("zoom_to", docs)
        self.assertIn("reframe_zoom_to", docs)


if __name__ == "__main__":
    unittest.main()
