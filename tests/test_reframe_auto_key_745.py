# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #745: Reframe's pan and zoom follow Auto Keying, bpy-free, on the stand-ins of ``test_reframe_plain_632`` (plain strip,
Reframe modifier) and ``test_frame_inside_625`` (a part of a split).

1. The rule (``wand/reframe_rule``): the truth table of Auto Keying x keyed x pan / zoom.
2. A plain strip: what is keyed, on every channel, with Auto Keying on and off, keyed and unkeyed; a zoom changes one frame
   or every key; the picture covers the frame at every frame between two keys; Reset Framing takes every key.
3. A part of a split, the Blur Fill modifier, the tooltips and the report line.

Run with::

    python -m unittest tests.test_reframe_auto_key_745 -v
"""

__all__ = ()

import unittest
from types import SimpleNamespace
from unittest import mock

import test_reframe_plain_632 as R
from tests.test_frame_inside_625 import _split
from tests.test_reframe_layouts import ra, rl, _import

rr = _import("wand.reframe_rule")
rf, rp, rm = R.rf, R.rp, R.rm
STEP = 0.1
PAN = ("LEFT", "RIGHT", "UP", "DOWN")
ZOOM = ("ZOOM_IN", "ZOOM_OUT")


class TestRule(unittest.TestCase):

    def test_the_truth_table(self):
        table = {
            # (auto key, keyed): (pan rule, zoom rule)
            (True, False): ((True, rr.FRAME), (True, rr.FRAME)),
            (True, True): ((True, rr.FRAME), (True, rr.FRAME)),
            (False, False): ((False, rr.STATIC), (False, rr.STATIC)),
            (False, True): ((True, rr.FRAME), (True, rr.ALL)),
        }
        for (auto, keyed), (pan, zoom) in table.items():
            for action in PAN:
                self.assertEqual(tuple(rr.rule(action, auto, keyed)), pan, (action, auto, keyed))
            for action in ZOOM:
                self.assertEqual(tuple(rr.rule(action, auto, keyed)), zoom, (action, auto, keyed))

    def test_anything_else_is_not_a_step(self):
        for action in ("CROP", "BLUR_FILL", "RESET_FRAMING", "nope"):
            with self.assertRaises(ValueError):
                rr.rule(action, True, True)

    def test_the_tooltip_says_when_a_key_is_written(self):
        for action in PAN + ZOOM:
            self.assertIn("Auto Keying on, or on a strip that is already keyed, a key is added at the current frame",
                          rr.key_note(action))
        self.assertIn("moves every key", rr.key_note("ZOOM_IN"))
        self.assertNotIn("moves every key", rr.key_note("LEFT"))


def _goto(scene, strip, frame):
    """What Blender does on a frame change: the animated properties take the value of their curve at *frame*."""
    scene.frame_current = frame
    names = {"offset_x", "offset_y", "scale_x", "scale_y"}
    for fc in scene.fcurves:
        prop = fc.data_path.rsplit(".", 1)[1]
        if prop in names and fc.keyframe_points:
            setattr(strip.transform, prop, fc.evaluate(frame))


def _curve(scene, strip, prop):
    path = strip.transform.path_from_id(prop)
    return next((fc for fc in scene.fcurves if fc.data_path == path), None)


def _pts(scene, strip, prop):
    fc = _curve(scene, strip, prop)
    return [] if fc is None else [(round(k.co[0]), k.co[1]) for k in fc.keyframe_points]


def _framing_at(scene, strip, frame):
    """The framing (Offset X / Y, Zoom) the strip shows at *frame*."""
    _goto(scene, strip, frame)
    return rf.plain_framing_of(scene, strip)


def _slack(scene, strip, frame):
    """How far (frame pixels) the picture reaches past the nearest edge of the frame at *frame*: below 0 a black edge shows."""
    sw, sh = rf.source_size(strip)
    fw, fh = rf.frame_size(scene)
    v = {p: (fc.evaluate(frame) if (fc := _curve(scene, strip, p)) is not None else getattr(strip.transform, p))
         for p in ("offset_x", "offset_y", "scale_x", "scale_y")}
    return min(sw * v["scale_x"] / 2 - v["offset_x"] - fw / 2, sw * v["scale_x"] / 2 + v["offset_x"] - fw / 2,
               sh * v["scale_y"] / 2 - v["offset_y"] - fh / 2, sh * v["scale_y"] / 2 + v["offset_y"] - fh / 2)


class PlainCase(unittest.TestCase):

    size = (1920, 1080)

    def setUp(self):
        R._fake_modifier_api(self)
        self.scene = R._Scene()
        self.strip = self.scene.add(size=self.size)
        rf.reframe_strip(self.scene, self.strip, "CROP")
        self.keyed = []

    def do(self, action, frame=None, auto=True, times=1):
        if frame is not None:
            _goto(self.scene, self.strip, frame)
        out = None
        for _ in range(times):
            out = rf.apply_reframe(self.scene, self.strip, action, STEP, auto, self.keyed)
            _goto(self.scene, self.strip, self.scene.frame_current)
        return out

    def props(self):
        return {p: _pts(self.scene, self.strip, p) for p in ("offset_x", "offset_y", "scale_x", "scale_y")}


class TestPlainAutoKeyOn(PlainCase):

    def test_a_pan_on_an_unkeyed_strip_keys_both_offsets_and_nothing_else(self):
        self.do("RIGHT", 10)
        keys = self.props()
        self.assertEqual([f for f, _v in keys["offset_x"]], [10])
        self.assertEqual([f for f, _v in keys["offset_y"]], [10])
        self.assertEqual(keys["scale_x"], [])
        self.assertEqual(keys["scale_y"], [])
        self.assertEqual(self.keyed, [10])
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Offset X"], STEP, 3)

    def test_the_pan_is_in_every_direction_and_the_crop_is_gone(self):
        self.do("ZOOM_IN", 1, times=6)                            # room to pan up and down
        for action, name, sign in (("RIGHT", "Offset X", 1), ("LEFT", "Offset X", -1), ("UP", "Offset Y", 1),
                                   ("DOWN", "Offset Y", -1)):
            before = _framing_at(self.scene, self.strip, 1)[name]
            self.do(action, 1)
            self.assertAlmostEqual(_framing_at(self.scene, self.strip, 1)[name] - before, sign * STEP, 3, action)
        c = self.strip.crop
        self.assertEqual((c.min_x, c.max_x, c.min_y, c.max_y), (0, 0, 0, 0))

    def test_a_second_pan_on_the_same_frame_replaces_the_key_and_a_later_frame_adds_one(self):
        self.do("LEFT", 1, times=2)
        self.assertEqual(len(_pts(self.scene, self.strip, "offset_x")), 1)
        first = _framing_at(self.scene, self.strip, 1)
        self.assertAlmostEqual(first["Offset X"], -2 * STEP, 3)
        self.do("RIGHT", 100, times=3)
        self.do("UP", 100)
        keys = self.props()
        self.assertEqual([f for f, _v in keys["offset_x"]], [1, 100])
        self.assertEqual([f for f, _v in keys["offset_y"]], [1, 100])
        self.assertAlmostEqual(_framing_at(self.scene, self.strip, 1)["Offset X"], -2 * STEP, 3)    # frame 1 kept
        self.assertAlmostEqual(_framing_at(self.scene, self.strip, 100)["Offset X"], STEP, 3)

    def test_a_pan_on_the_other_axis_does_not_drift_the_first(self):
        self.do("ZOOM_IN", 1, times=6)
        self.do("RIGHT", 50, times=2)
        x = _framing_at(self.scene, self.strip, 50)["Offset X"]
        self.do("UP", 50)
        self.assertAlmostEqual(_framing_at(self.scene, self.strip, 50)["Offset X"], x, 3)
        self.assertEqual(len(_pts(self.scene, self.strip, "offset_x")), 2)       # frames 1 and 50

    def test_a_zoom_on_an_unkeyed_strip_keys_scale_and_offsets_at_that_frame(self):
        self.do("ZOOM_IN", 20, times=2)
        keys = self.props()
        for prop in keys:
            self.assertEqual([f for f, _v in keys[prop]], [20], prop)
        self.assertAlmostEqual(_framing_at(self.scene, self.strip, 20)["Zoom"], 1.21, 3)
        self.assertEqual(self.keyed, [20, 20])

    def test_a_zoom_on_a_keyed_strip_changes_that_frame_only(self):
        self.do("RIGHT", 1, times=2)
        self.do("LEFT", 100, times=3)
        before = {fr: _framing_at(self.scene, self.strip, fr) for fr in (1, 100)}
        self.do("ZOOM_IN", 200, times=2)
        keys = self.props()
        self.assertEqual([f for f, _v in keys["scale_x"]], [1, 100, 200])         # the older keys got the old zoom
        self.assertEqual([f for f, _v in keys["offset_x"]], [1, 100, 200])
        for fr in (1, 100):
            now = _framing_at(self.scene, self.strip, fr)
            for k, v in before[fr].items():
                self.assertAlmostEqual(now[k], v, 4, (fr, k))
        self.assertAlmostEqual(_framing_at(self.scene, self.strip, 200)["Zoom"], 1.21, 3)
        self.assertEqual(self.keyed[-1], 200)

    def test_a_zoom_on_a_followed_strip_keeps_the_follow_keys(self):
        results = {"Shot": [(1 + 24 * i, x) for i, x in enumerate((0.3, 0.5, 0.8))]}
        rf.apply_follow(self.scene, results)
        before = _pts(self.scene, self.strip, "offset_x")
        self.do("ZOOM_IN", 30)
        after = _pts(self.scene, self.strip, "offset_x")
        self.assertEqual([f for f, _v in after], sorted({f for f, _v in before} | {30}))
        for f, v in before:
            self.assertAlmostEqual(dict(after)[f], v, 3)                        # a Follow Subject key is not moved
        self.assertEqual([f for f, _v in _pts(self.scene, self.strip, "scale_x")], [1, 25, 30, 49])

    def test_a_pan_after_a_resolution_change_reads_the_strip_in_the_frame_it_was_made_for(self):
        self.do("ZOOM_IN", 1, auto=False)
        self.scene.render.resolution_x, self.scene.render.resolution_y = 720, 1280
        self.do("RIGHT", 5)
        self.assertEqual(dict(self.strip[rp.MARKER]), {"w": 720, "h": 1280})
        f = _framing_at(self.scene, self.strip, 5)
        self.assertAlmostEqual(f["Zoom"], 1.1, 3)
        self.assertAlmostEqual(f["Offset X"], STEP, 3)

    def test_every_key_of_a_keyed_strip_is_made_by_one_call(self):
        """One undo step is one operator call: each call is one pan or zoom, nothing else is touched."""
        self.do("RIGHT", 1)
        keys = self.props()
        self.do("RIGHT", 1)
        for prop in ("offset_x", "offset_y"):
            self.assertEqual(len(_pts(self.scene, self.strip, prop)), len(keys[prop]))


class TestPlainAutoKeyOff(PlainCase):

    def test_an_unkeyed_strip_stays_unkeyed(self):
        for action in PAN + ZOOM:
            self.do(action, 10, auto=False)
        self.assertEqual(self.scene.fcurves, [])
        self.assertEqual(self.keyed, [])
        crop = self.strip.crop
        self.assertGreater(crop.min_x, 0)                                         # still the plain crop

    def test_an_unkeyed_strip_moves_as_before(self):
        self.do("RIGHT", 10, auto=False, times=2)
        self.do("ZOOM_IN", 10, auto=False)
        f = rf.plain_framing_of(self.scene, self.strip)
        self.assertAlmostEqual(f["Offset X"], 2 * STEP, 3)
        self.assertAlmostEqual(f["Zoom"], 1.1, 3)

    def _followed(self):
        rf.apply_follow(self.scene, {"Shot": [(1 + 24 * i, x) for i, x in enumerate((0.3, 0.5, 0.8))]})

    def test_a_keyed_strip_gets_a_key_for_a_pan_in_both_axes(self):
        self._followed()
        self.do("ZOOM_IN", 1, auto=False, times=6)
        self.keyed.clear()
        for action in ("UP", "DOWN", "LEFT", "RIGHT"):
            self.do(action, 30, auto=False)
            self.assertEqual(self.keyed[-1], 30, action)
        for prop in ("offset_x", "offset_y"):
            self.assertIn(30, [f for f, _v in _pts(self.scene, self.strip, prop)], prop)
        self.assertEqual(self.props()["scale_x"], [])                             # a pan keys no scale

    def test_a_vertical_pan_on_a_keyed_strip_is_held_in_time(self):
        self._followed()
        self.do("ZOOM_IN", 1, auto=False, times=6)
        self.do("UP", 25, auto=False)
        for fr in (1, 25, 49):
            _goto(self.scene, self.strip, fr)
        up = rf.plain_framing_of(self.scene, self.strip)["Offset Y"]
        _goto(self.scene, self.strip, 49)
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Offset Y"], up, 3)
        _goto(self.scene, self.strip, 1)
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Offset Y"], up, 3)

    def test_a_zoom_on_a_followed_strip_moves_every_key_and_adds_none(self):
        self._followed()
        self.do("RIGHT", 25, auto=False)
        n = len(_pts(self.scene, self.strip, "offset_x"))
        sw, _sh = rf.source_size(self.strip)
        fractions = {f: 0.5 - v / (sw * self.strip.transform.scale_x) for f, v in _pts(self.scene, self.strip, "offset_x")}
        self.keyed.clear()
        self.do("ZOOM_IN", 25, auto=False)
        self.assertEqual(self.keyed, [])
        self.assertEqual(len(_pts(self.scene, self.strip, "offset_x")), n)
        for f, v in _pts(self.scene, self.strip, "offset_x"):
            self.assertAlmostEqual(0.5 - v / (sw * self.strip.transform.scale_x), fractions[f], 3)
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Zoom"], 1.1, 3)

    def test_a_zoom_with_auto_keying_off_moves_every_zoom_key(self):
        self.do("RIGHT", 1, times=2)
        self.do("ZOOM_IN", 100, times=3)                                          # Auto Keying on: a key on 100
        zoom_1, zoom_100 = (_framing_at(self.scene, self.strip, fr)["Zoom"] for fr in (1, 100))
        self.assertAlmostEqual(zoom_100 / zoom_1, 1.1 ** 3, 3)
        before = len(_pts(self.scene, self.strip, "scale_x"))
        self.keyed.clear()
        self.do("ZOOM_IN", 100, auto=False)
        self.assertEqual(self.keyed, [])
        self.assertEqual(len(_pts(self.scene, self.strip, "scale_x")), before)
        self.assertAlmostEqual(_framing_at(self.scene, self.strip, 1)["Zoom"], zoom_1 * 1.1, 3)
        self.assertAlmostEqual(_framing_at(self.scene, self.strip, 100)["Zoom"], zoom_100 * 1.1, 3)
        self.assertEqual(len(self.props()["scale_y"]), before)


class TestPlainCovers(unittest.TestCase):
    """The picture covers the frame at every frame, also between two keys (#745): no black edge."""

    def _run(self, size, plan):
        scene = R._Scene()
        strip = scene.add(size=size)
        R._fake_modifier_api(self)
        rf.reframe_strip(scene, strip, "CROP")
        for frame, actions in plan:
            _goto(scene, strip, frame)
            for action in actions:
                rf.apply_reframe(scene, strip, action, STEP, True)
                _goto(scene, strip, frame)
        return min(_slack(scene, strip, fr) for fr in range(1, 251))

    PLAN = (
        (1, ["ZOOM_IN"] * 3 + ["LEFT"] * 20),
        (60, ["ZOOM_OUT"] * 3 + ["RIGHT"] * 20),
        (120, ["ZOOM_IN"] * 12 + ["UP"] * 20 + ["LEFT"] * 20),
        (180, ["ZOOM_OUT"] * 12 + ["DOWN"] * 3),
        (240, ["ZOOM_IN"] * 6 + ["DOWN"] * 20 + ["RIGHT"] * 20),
    )

    def test_a_pan_to_the_limit_with_a_changing_zoom_leaves_no_gap(self):
        for size in ((1920, 1080), (1440, 1080), (1080, 1080), (3840, 1600)):
            slack = self._run(size, self.PLAN)
            self.assertGreaterEqual(slack, 1.0, "{} picture: the picture reaches only {:.2f} px past the frame".format(size, slack))

    def test_a_pan_to_the_limit_alone_leaves_no_gap(self):
        plan = ((1, ["ZOOM_IN"] * 6 + ["LEFT"] * 20), (50, ["RIGHT"] * 20), (90, ["UP"] * 20), (140, ["DOWN"] * 20))
        for size in ((1920, 1080), (1440, 1080)):
            self.assertGreaterEqual(self._run(size, plan), 1.0)


class TestPlainReset(PlainCase):

    def test_reset_framing_takes_every_key_and_centres(self):
        self.do("ZOOM_IN", 1, times=3)
        self.do("RIGHT", 40, times=2)
        self.do("UP", 80)
        self.assertTrue(rf.framing_keyed(self.scene, self.strip))
        self.assertEqual(rf.apply_reframe(self.scene, self.strip, "RESET_FRAMING"), "reset")
        self.assertEqual(self.scene.fcurves, [])
        self.assertAlmostEqual(self.strip.transform.offset_x, 0.0, 6)
        self.assertAlmostEqual(self.strip.transform.offset_y, 0.0, 6)
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Zoom"], 1.0, 4)

    def test_a_punch_in_is_refused_and_says_what_to_do(self):
        self.strip[rp.PUNCH] = {"region": "CENTER", "zoom": 2.0}
        for auto in (True, False):
            with self.assertRaises(rf.ReframeError) as cm:
                rf.apply_reframe(self.scene, self.strip, "RIGHT", STEP, auto)
            self.assertIn("Reset Framing", str(cm.exception))
            self.assertIn("Zoom To", str(cm.exception))
        self.assertEqual(self.scene.fcurves, [])

    def test_the_frame_size_changing_remakes_every_key_and_keeps_the_cover(self):
        self.do("ZOOM_IN", 1, times=2)
        self.do("RIGHT", 1, times=2)
        self.do("ZOOM_IN", 100, times=2)
        self.do("LEFT", 100, times=2)
        before = {fr: _framing_at(self.scene, self.strip, fr) for fr in (1, 100)}
        self.scene.render.resolution_x, self.scene.render.resolution_y = 720, 1280
        self.assertEqual(rf.reframe_strip(self.scene, self.strip, "CROP"), "kept")
        self.assertEqual(dict(self.strip[rp.MARKER]), {"w": 720, "h": 1280})
        for fr in (1, 100):
            now = _framing_at(self.scene, self.strip, fr)
            self.assertAlmostEqual(now["Zoom"], before[fr]["Zoom"], 2)
            self.assertAlmostEqual(now["Offset X"], before[fr]["Offset X"], 1)
        self.assertGreaterEqual(min(_slack(self.scene, self.strip, fr) for fr in range(1, 150)), 0.0)


class TestPart(unittest.TestCase):

    STEP = 0.1

    def nudge(self, backend, strips, action, auto, name="clip"):
        return ra.nudge_inside(None, strips, [name], backend, action, STEP, auto)

    def inside(self, backend, strips, name="clip"):
        return ra.inside_of(None, {s.name: s for s in strips}[name], backend)

    def test_auto_keying_on_an_unkeyed_part_writes_its_first_anchor(self):
        for action in PAN + ZOOM:
            strips, top, _b, backend = _split("split_half")
            backend.frame = 40
            out = self.nudge(backend, strips, "ZOOM_IN" if action in ("UP", "DOWN") else action, True)
            out = self.nudge(backend, strips, action, True)
            self.assertEqual(out["keyed"], ["clip"], action)
            self.assertEqual(sorted(backend.anchors(top)), [40], action)
            self.assertTrue(backend.has_keys(None, top))

    def test_auto_keying_off_an_unkeyed_part_stays_unkeyed(self):
        for action in PAN + ZOOM:
            strips, top, _b, backend = _split("split_half")
            out = self.nudge(backend, strips, action, False)
            self.assertEqual(out["keyed"], [], action)
            self.assertFalse(backend.has_keys(None, top), action)
            self.assertEqual(backend.anchors(top), {})

    def test_a_pan_on_a_keyed_part_keys_the_current_frame_either_way(self):
        for auto in (True, False):
            strips, top, _b, backend = _split("split_half")
            backend.frame = 1
            self.nudge(backend, strips, "RIGHT", True)
            backend.frame = 60
            out = self.nudge(backend, strips, "RIGHT", auto)
            self.assertEqual(out["keyed"], ["clip"])
            self.assertEqual(sorted(backend.anchors(top)), [1, 60])

    def test_a_zoom_with_auto_keying_adds_an_anchor_and_leaves_the_others(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        self.nudge(backend, strips, "RIGHT", True)
        backend.frame = 60
        self.nudge(backend, strips, "RIGHT", True)
        before = dict(backend.anchors(top))
        backend.frame = 120
        out = self.nudge(backend, strips, "ZOOM_IN", True)
        self.assertEqual(out["keyed"], ["clip"])
        now = backend.anchors(top)
        self.assertEqual(sorted(now), [1, 60, 120])
        for frame, anchor in before.items():
            self.assertEqual(now[frame], anchor)
        self.assertAlmostEqual(now[120][2], before[60][2] * 1.1, 3)

    def test_a_zoom_with_auto_keying_off_on_a_keyed_part_rescales_every_anchor(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        self.nudge(backend, strips, "RIGHT", True)
        backend.frame = 60
        self.nudge(backend, strips, "RIGHT", True)
        before = dict(backend.anchors(top))
        out = self.nudge(backend, strips, "ZOOM_IN", False)
        self.assertEqual(out["keyed"], [])
        now = backend.anchors(top)
        self.assertEqual(sorted(now), [1, 60])
        for frame in (1, 60):
            self.assertAlmostEqual(now[frame][2], before[frame][2] * 1.1, 3)

    def test_the_other_part_is_never_keyed(self):
        strips, _top, bottom, backend = _split("split_half")
        self.nudge(backend, strips, "ZOOM_IN", True)
        self.assertFalse(backend.has_keys(None, bottom))

    def test_reset_framing_takes_the_keys(self):
        strips, top, _b, backend = _split("split_half")
        self.nudge(backend, strips, "RIGHT", True)
        self.assertTrue(backend.has_keys(None, top))
        out = ra.reset_framing(None, strips, ["clip"], backend)
        self.assertEqual(out["status"], "ok")
        self.assertFalse(backend.has_keys(None, top))
        self.assertEqual(backend.anchors(top), {})


class _Item:
    """One input of the Reframe modifier: its value and the keys written on it."""

    def __init__(self, value):
        self.value = value
        self.keys = []

    def keyframe_insert(self, _path, frame):
        self.keys.append((frame, self.value))


class TestModifier(unittest.TestCase):

    def setUp(self):
        R._fake_modifier_api(self)
        self.scene = R._Scene()
        self.strip = self.scene.add()
        self.mod = R._with_modifier(self.strip, blur=True)
        self.mod.node_group = None
        self.items = {n: _Item(v) for n, v in self.mod.inputs.items()}
        self.mod.properties = SimpleNamespace(inputs=SimpleNamespace(**{"id_" + n.replace(" ", "_"): it for n, it in self.items.items()}))
        ids = {n: "id_" + n.replace(" ", "_") for n in self.mod.inputs}
        patches = [
            mock.patch.object(rf, "_input_ids", lambda _ng: ids),
            mock.patch.object(rf, "set_inputs", lambda mod, v: [setattr(self.items[k], "value", x) or mod.inputs.update({k: x})
                                                                for k, x in v.items()]),
            mock.patch.object(rf, "fcurve_for", lambda scene, mod, name: object() if self.items[name].keys else None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.scene.frame_current = 30
        self.keyed = []

    def do(self, action, auto):
        return rf.apply_reframe(self.scene, self.strip, action, STEP, auto, self.keyed)

    def test_auto_keying_on_keys_the_input_that_changed_even_without_a_curve(self):
        for action, name in (("RIGHT", "Offset X"), ("UP", "Offset Y"), ("ZOOM_IN", "Zoom")):
            self.do(action, True)
            self.assertEqual([f for f, _v in self.items[name].keys], [30], action)
        self.assertEqual(self.keyed, [30, 30, 30])
        self.assertAlmostEqual(self.items["Zoom"].keys[0][1], 1.1, 6)

    def test_auto_keying_off_without_a_curve_keys_nothing(self):
        for action in PAN + ZOOM:
            self.do(action, False)
        self.assertEqual([it.keys for it in self.items.values()], [[]] * len(self.items))
        self.assertEqual(self.keyed, [])

    def test_auto_keying_off_on_a_keyed_input_keys_the_current_frame(self):
        self.items["Offset Y"].keys.append((1, 0.0))
        self.items["Zoom"].keys.append((1, 1.0))
        self.do("UP", False)
        self.do("ZOOM_IN", False)
        self.assertEqual([f for f, _v in self.items["Offset Y"].keys], [1, 30])
        self.assertEqual([f for f, _v in self.items["Zoom"].keys], [1, 30])
        self.assertEqual(self.items["Offset X"].keys, [])


class TestOperatorAndTooltips(unittest.TestCase):

    def run_op(self, action, auto, keyed_frames):
        scene = R._Scene()
        strip = scene.add("clip")
        scene.frame_current = 12
        scene.tool_settings = SimpleNamespace(use_keyframe_insert_auto=auto)
        strip.select = True
        scene.sequence_editor = SimpleNamespace(strips_all=_Strips([strip]), active_strip=strip)
        reports = []
        op = SimpleNamespace(action=action, step=STEP, report=lambda kind, text: reports.append((kind, text)))
        seen = {}

        def apply(scene_, strip_, act, step, auto_key=False, keyed_at=None):
            seen["auto"] = auto_key
            if keyed_at is not None:
                keyed_at.extend(keyed_frames)
            return "nudged"
        with mock.patch.object(rf, "sequencer_scene", lambda _c: scene), mock.patch.object(rf, "apply_reframe", apply):
            result = rf.BFACW_OT_reframe.execute(op, SimpleNamespace(scene=scene))
        return result, reports, seen

    def test_the_operator_reads_auto_keying_and_says_when_it_keyed(self):
        result, reports, seen = self.run_op("RIGHT", True, [12])
        self.assertEqual(result, {'FINISHED'})
        self.assertTrue(seen["auto"])
        self.assertEqual(reports, [({'INFO'}, "Pan Right: 1 strip, keyed at frame 12")])

    def test_no_key_no_words_about_one(self):
        result, reports, seen = self.run_op("RIGHT", False, [])
        self.assertFalse(seen["auto"])
        self.assertEqual(reports, [({'INFO'}, "Pan Right: 1 strip")])

    def test_auto_keying_reads_the_scene(self):
        self.assertTrue(rf.auto_keying(SimpleNamespace(tool_settings=SimpleNamespace(use_keyframe_insert_auto=True))))
        self.assertFalse(rf.auto_keying(SimpleNamespace(tool_settings=SimpleNamespace(use_keyframe_insert_auto=False))))
        self.assertFalse(rf.auto_keying(None))

    def test_the_tooltips_of_pan_and_zoom_say_when_a_key_is_written(self):
        for action in PAN + ZOOM:
            text = rf.BFACW_OT_reframe.description(None, SimpleNamespace(action=action))
            self.assertIn("a key is added at the current frame", text, action)
        for action in ("CROP", "BLUR_FILL", "RESET_FRAMING"):
            text = rf.BFACW_OT_reframe.description(None, SimpleNamespace(action=action))
            self.assertNotIn("Auto Keying", text, action)
        self.assertIn("removes its framing keyframes", rf.BFACW_OT_reframe.description(None, SimpleNamespace(action="RESET_FRAMING")))


class _Strips(list):
    def get(self, name):
        return next((s for s in self if s.name == name), None)


if __name__ == "__main__":
    unittest.main()
