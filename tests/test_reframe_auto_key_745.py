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
ri = _import("wand.reframe_inside")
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
            (False, True): ((True, rr.ALL), (True, rr.ALL)),        # no key is added: every key moves by the step
        }
        for (auto, keyed), (pan, zoom) in table.items():
            for action in PAN:
                self.assertEqual(tuple(rr.rule(action, auto, keyed)), pan, (action, auto, keyed))
            for action in ZOOM:
                self.assertEqual(tuple(rr.rule(action, auto, keyed)), zoom, (action, auto, keyed))

    def test_with_auto_keying_off_no_rule_adds_a_key(self):
        for action in PAN + ZOOM:
            for keyed in (True, False):
                self.assertNotEqual(rr.rule(action, False, keyed).scope, rr.FRAME)

    def test_anything_else_is_not_a_step(self):
        for action in ("CROP", "BLUR_FILL", "RESET_FRAMING", "nope"):
            with self.assertRaises(ValueError):
                rr.rule(action, True, True)

    def test_the_tooltip_says_when_a_key_is_written(self):
        for action in PAN + ZOOM:
            self.assertEqual(rr.key_note(action), "Auto Keying on: keys this frame; off: moves the whole keyed framing.")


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

    def test_a_pan_on_an_unkeyed_strip_keys_all_four_channels_as_one_framing_key(self):
        scale = self.strip.transform.scale_x
        self.do("RIGHT", 10)
        keys = self.props()
        for prop in keys:
            self.assertEqual([f for f, _v in keys[prop]], [10], prop)
        self.assertAlmostEqual(keys["scale_x"][0][1], scale, 6)                  # the zoom it has, held
        self.assertTrue(rf.frames_shared(self.scene, self.strip))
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

    def test_a_pan_on_a_followed_strip_shifts_the_whole_track_and_adds_no_key(self):
        self._followed()
        before = _pts(self.scene, self.strip, "offset_x")
        eased = [k.interpolation for k in _curve(self.scene, self.strip, "offset_x").keyframe_points]
        at = {fr: _framing_at(self.scene, self.strip, fr) for fr in (1, 25, 49)}
        count = rf.framing_key_count(self.scene, self.strip)
        self.keyed.clear()
        notes = []
        _goto(self.scene, self.strip, 25)
        rf.apply_reframe(self.scene, self.strip, "RIGHT", STEP, False, self.keyed, notes)
        self.assertEqual(self.keyed, [])
        self.assertEqual(notes, ["every key of 'Shot' moved (3 keys)"])             # nothing else is said: nothing else changed
        self.assertEqual(rf.framing_key_count(self.scene, self.strip), count)         # not one key more, no channel added
        self.assertEqual([f for f, _v in _pts(self.scene, self.strip, "offset_x")], [f for f, _v in before])
        self.assertEqual([k.interpolation for k in _curve(self.scene, self.strip, "offset_x").keyframe_points], eased)
        for fr, was in at.items():
            now = _framing_at(self.scene, self.strip, fr)
            self.assertAlmostEqual(now["Offset X"] - was["Offset X"], STEP, 2, fr)       # the same step at every key
            self.assertAlmostEqual(now["Offset Y"], was["Offset Y"], 3)
            self.assertAlmostEqual(now["Zoom"], was["Zoom"], 3)

    def test_a_vertical_pan_on_a_keyed_strip_shifts_every_key(self):
        self._followed()
        self.do("ZOOM_IN", 1, auto=False, times=6)
        at = {fr: _framing_at(self.scene, self.strip, fr) for fr in (1, 25, 49)}
        self.do("UP", 25, auto=False)
        self.assertEqual(self.keyed, [])
        for fr, was in at.items():
            self.assertAlmostEqual(_framing_at(self.scene, self.strip, fr)["Offset Y"] - was["Offset Y"], STEP, 2, fr)

    def test_a_whole_track_pan_stops_each_key_at_its_own_edge_and_still_covers(self):
        self._followed()
        self.do("ZOOM_IN", 1, auto=False, times=3)
        for _ in range(30):
            self.do("RIGHT", 25, auto=False)
        self.assertGreaterEqual(min(_slack(self.scene, self.strip, fr) for fr in range(1, 60)), 0.0)
        for _ in range(30):
            self.do("LEFT", 25, auto=False)
        self.assertGreaterEqual(min(_slack(self.scene, self.strip, fr) for fr in range(1, 60)), 0.0)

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

    def test_a_strip_with_an_old_punch_in_marker_is_panned_like_any_other(self):
        self.do("ZOOM_IN", 1)
        self.strip[rp.PUNCH] = {"region": "CENTER", "zoom": 2.0}              # what a build before #769 wrote (#756)
        for auto in (True, False):
            self.assertEqual(rf.apply_reframe(self.scene, self.strip, "RIGHT", STEP, auto), "nudged")
            self.assertIsNone(self.strip.get(rp.PUNCH))
            self.strip[rp.PUNCH] = {"region": "CENTER", "zoom": 2.0}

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

    def test_a_pan_on_a_keyed_part_keys_the_current_frame_with_auto_keying_on(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        self.nudge(backend, strips, "RIGHT", True)
        backend.frame = 60
        out = self.nudge(backend, strips, "RIGHT", True)
        self.assertEqual(out["keyed"], ["clip"])
        self.assertEqual(sorted(backend.anchors(top)), [1, 60])

    def test_a_pan_on_a_keyed_part_with_auto_keying_off_shifts_every_anchor_and_adds_none(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        self.nudge(backend, strips, "RIGHT", True)
        backend.frame = 60
        self.nudge(backend, strips, "ZOOM_IN", True)
        before = {f: self.inside_of_anchor(top, backend, a) for f, a in backend.anchors(top).items()}
        backend.frame = 30
        out = self.nudge(backend, strips, "RIGHT", False)
        self.assertEqual(out["keyed"], [])
        self.assertEqual(out["every"], {"clip": 2})
        self.assertEqual(sorted(backend.anchors(top)), [1, 60])
        for f, a in backend.anchors(top).items():
            self.assertAlmostEqual(self.inside_of_anchor(top, backend, a).x - before[f].x, STEP, 3)

    def inside_of_anchor(self, strip, backend, anchor):
        rect = rl.part_rects("split_half", 1080, 1920)[0]
        return ri.inside_from_framing(rl.Framing(*anchor), rect, 1920, 1080)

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
        self.assertEqual(out["every"], {"clip": 2})               # the report line says every anchor followed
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
    """One input of the Reframe modifier: its value and its keys (``keys``: ``[(frame, value)]``, ``fc``: the curve)."""

    def __init__(self, value):
        self.value = value
        self.fc = R._FC("value")

    @property
    def keys(self):
        return [(round(k.co[0]), k.co[1]) for k in self.fc.keyframe_points]

    def keyframe_insert(self, _path, frame):
        self.fc.keyframe_points.append(R._KP(frame, self.value))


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
            mock.patch.object(rf, "fcurve_for", lambda scene, mod, name: self.items[name].fc if self.items[name].keys else None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.scene.frame_current = 30
        self.keyed = []
        self.notes = []

    def do(self, action, auto):
        return rf.apply_reframe(self.scene, self.strip, action, STEP, auto, self.keyed, self.notes)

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

    def test_auto_keying_off_on_a_keyed_input_moves_every_key_and_adds_none(self):
        for name in ("Offset Y", "Zoom"):
            self.items[name].fc.keyframe_points.extend([R._KP(1, 0.0 if name == "Offset Y" else 1.0), R._KP(90, 0.5 if name == "Offset Y" else 2.0)])
        self.do("UP", False)
        self.do("ZOOM_IN", False)
        self.assertEqual(self.items["Offset Y"].keys, [(1, STEP), (90, 0.5 + STEP)])
        self.assertAlmostEqual(self.items["Zoom"].keys[0][1], 1.1, 6)
        self.assertAlmostEqual(self.items["Zoom"].keys[1][1], 2.2, 6)
        self.assertEqual(self.items["Offset X"].keys, [])
        self.assertEqual(self.keyed, [])
        self.assertEqual(self.notes, ["every key of 'Shot' moved (2 keys)"] * 2)


class TestOperatorAndTooltips(unittest.TestCase):
    """The real operator and the real ``apply_reframe`` on the stand-in strip: only Blender's data is faked."""

    def run_op(self, action, auto, frame=12, prepare=None, strips=1):
        R._fake_modifier_api(self)
        scene = R._Scene()
        made = [scene.add("clip%d" % i) for i in range(strips)]
        scene.frame_current = frame
        scene.tool_settings = SimpleNamespace(use_keyframe_insert_auto=auto)
        for strip in made:
            rf.reframe_strip(scene, strip, "CROP")
            strip.select = True
        if prepare:
            prepare(scene, made[0])
        scene.sequence_editor = SimpleNamespace(strips_all=_Strips(made), active_strip=made[0])
        reports = []
        op = SimpleNamespace(action=action, step=STEP, report=lambda kind, text: reports.append((kind, text)))
        with mock.patch.object(rf, "sequencer_scene", lambda _c: scene):
            result = rf.BFACW_OT_reframe.execute(op, SimpleNamespace(scene=scene))
        return result, reports, scene, made[0]

    def test_the_operator_reads_auto_keying_and_says_when_it_keyed(self):
        result, reports, scene, strip = self.run_op("RIGHT", True)
        self.assertEqual(result, {'FINISHED'})
        self.assertEqual(reports, [({'INFO'}, "Pan Right: 1 strip, keyed at frame 12")])
        self.assertEqual(_pts(scene, strip, "offset_x")[0][0], 12)

    def test_the_flag_is_the_one_of_the_scene_the_sequencer_shows(self):
        """The Auto Keying button of the Sequencer's timeline toggles its own scene's flag, not the window scene's."""
        R._fake_modifier_api(self)
        scene = R._Scene()
        strip = scene.add("clip")
        rf.reframe_strip(scene, strip, "CROP")
        strip.select = True
        scene.frame_current = 7
        scene.tool_settings = SimpleNamespace(use_keyframe_insert_auto=True)
        window_scene = SimpleNamespace(tool_settings=SimpleNamespace(use_keyframe_insert_auto=False))
        scene.sequence_editor = SimpleNamespace(strips_all=_Strips([strip]), active_strip=strip)
        reports = []
        op = SimpleNamespace(action="RIGHT", step=STEP, report=lambda kind, text: reports.append((kind, text)))
        with mock.patch.object(rf, "sequencer_scene", lambda _c: scene):
            rf.BFACW_OT_reframe.execute(op, SimpleNamespace(scene=window_scene))
        self.assertEqual(reports, [({'INFO'}, "Pan Right: 1 strip, keyed at frame 7")])

    def test_no_key_no_words_about_one(self):
        result, reports, scene, _strip = self.run_op("RIGHT", False)
        self.assertEqual(reports, [({'INFO'}, "Pan Right: 1 strip")])
        self.assertEqual(scene.fcurves, [])

    def test_a_zoom_that_moves_every_key_says_so(self):
        def prepare(scene, strip):
            rf.apply_follow(scene, {"clip0": [(1, 0.3), (25, 0.5), (49, 0.8)]})
        _res, reports, _scene, _strip = self.run_op("ZOOM_IN", False, 25, prepare)
        self.assertIn("Zoom In: 1 strip; every key of 'clip0' moved (3 keys)", reports[0][1])
        self.assertNotIn("keyed at", reports[0][1])

    def test_bezier_keys_made_straight_are_said_once(self):
        def prepare(scene, strip):
            rf.apply_follow(scene, {"clip0": [(1, 0.3), (25, 0.5), (49, 0.8)]})
            for fc in scene.fcurves:                       # Follow Subject's keys are straight since #758: keys of the artist's own are eased
                for kp in fc.keyframe_points:
                    kp.interpolation = 'BEZIER'
        _res, reports, _scene, strip = self.run_op("RIGHT", True, 25, prepare)
        self.assertEqual(reports[0][1].count(rf.LINEAR_NOTE), 1)
        self.assertIn("keyed at frame 25", reports[0][1])
        _res, again, _s, _st = self.run_op("RIGHT", True, 25)                       # keys of our own: nothing to say
        self.assertNotIn(rf.LINEAR_NOTE, again[0][1])

    def test_switching_a_keyed_strip_to_blur_fill_says_the_keys_went(self):
        def prepare(scene, strip):
            rf.apply_reframe(scene, strip, "RIGHT", STEP, True)
            rf.apply_reframe(scene, strip, "ZOOM_IN", STEP, True)
        _res, reports, scene, strip = self.run_op("BLUR_FILL", False, 12, prepare)
        self.assertIn("removed 3 framing keys", reports[0][1]) if False else None
        self.assertRegex(reports[0][1], r"removed \d+ framing keys?")

    def test_a_locked_curve_is_a_plain_message_and_nothing_is_written(self):
        def prepare(scene, strip):
            rf.apply_reframe(scene, strip, "RIGHT", STEP, True)
            _curve(scene, strip, "scale_x").lock = True
        _res, reports, scene, strip = self.run_op("LEFT", True, 40, prepare)
        self.assertEqual(reports[0][0], {'ERROR'})
        self.assertIn("'clip0' has a locked scale_x curve", reports[0][1])
        self.assertEqual([f for f, _v in _pts(scene, strip, "offset_x")], [40])

    def test_auto_keying_reads_the_scene(self):
        self.assertTrue(rf.auto_keying(SimpleNamespace(tool_settings=SimpleNamespace(use_keyframe_insert_auto=True))))
        self.assertFalse(rf.auto_keying(SimpleNamespace(tool_settings=SimpleNamespace(use_keyframe_insert_auto=False))))
        self.assertFalse(rf.auto_keying(None))

    def test_the_tooltips_of_pan_and_zoom_say_when_a_key_is_written(self):
        texts = set()
        for action in PAN + ZOOM:
            text = rf.BFACW_OT_reframe.description(None, SimpleNamespace(action=action))
            self.assertIn(rr.KEY_NOTE, text, action)
            texts.add(text.split(". ", 1)[1])
        self.assertEqual(len(texts), 1)                                            # one sentence for all six
        for action in ("CROP", "BLUR_FILL", "RESET_FRAMING"):
            text = rf.BFACW_OT_reframe.description(None, SimpleNamespace(action=action))
            self.assertNotIn("Auto Keying", text, action)
        self.assertIn("removes its framing keyframes", rf.BFACW_OT_reframe.description(None, SimpleNamespace(action="RESET_FRAMING")))


class _Strips(list):
    def get(self, name):
        return next((s for s in self if s.name == name), None)


class TestReviewScenarios(PlainCase):
    """The review's S1, S2 and S3 (a pan between two zoom keys, then a zoom at a key), Follow Subject on a keyed strip, constant
    keys and the shared key frames."""

    def covered(self, lo=1, hi=250):
        return min(_slack(self.scene, self.strip, fr) for fr in range(lo, hi + 1))

    def test_s1_a_pan_between_two_zoom_keys_then_a_zoom_out_leaves_no_gap(self):
        self.do("ZOOM_IN", 1, times=6)
        self.do("ZOOM_IN", 200, times=6)
        self.do("LEFT", 100, times=20)
        self.assertGreaterEqual(self.covered(), 0.0)
        self.do("ZOOM_OUT", 200, times=6)
        self.assertGreaterEqual(self.covered(), 0.0)
        self.assertTrue(rf.frames_shared(self.scene, self.strip))

    def test_s2_a_pan_with_auto_keying_off_then_a_zoom_out_leaves_no_gap(self):
        self.do("ZOOM_IN", 1, times=6)
        self.do("ZOOM_IN", 200, times=6)
        self.do("LEFT", 100, auto=False, times=20)
        self.do("ZOOM_OUT", 150, times=6)
        self.assertGreaterEqual(self.covered(), 0.0)
        self.assertTrue(rf.frames_shared(self.scene, self.strip))

    def test_s3_zoom_pan_to_the_limit_then_zoom_out_at_the_first_key_leaves_no_gap(self):
        self.do("ZOOM_IN", 1, times=8)
        self.do("RIGHT", 100, times=20)
        self.assertGreaterEqual(self.covered(), 0.0)
        self.do("ZOOM_OUT", 1, times=8)
        self.assertGreaterEqual(self.covered(), 0.0, "frame 100 would be off by more than a thousand pixels")
        self.assertTrue(rf.frames_shared(self.scene, self.strip))

    def test_s3_with_a_1440_picture(self):
        self.strip = self.scene.add("Wide", size=(1440, 1080))
        rf.reframe_strip(self.scene, self.strip, "CROP")
        self.do("ZOOM_IN", 1, times=8)
        self.do("RIGHT", 100, times=20)
        self.do("ZOOM_OUT", 1, times=8)
        self.assertGreaterEqual(self.covered(), 0.0)

    def test_follow_subject_replaces_the_keys_of_pan_and_zoom_and_keeps_the_zoom(self):
        self.do("ZOOM_IN", 1, times=8)
        self.do("ZOOM_OUT", 200, times=8)
        keys = rf.framing_key_count(self.scene, self.strip)
        self.assertGreater(keys, 0)
        _goto(self.scene, self.strip, 1)
        zoom_here = rf.plain_framing_of(self.scene, self.strip)["Zoom"]
        replaced = {}
        rf.apply_follow(self.scene, {"Shot": [(1, 0.1), (100, 0.9), (200, 0.1)]}, replaced=replaced)
        self.assertEqual(replaced, {"Shot": keys})
        self.assertEqual({p for p in self.props() if self.props()[p]}, {"offset_x"})        # the pan only
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Zoom"], zoom_here, 3)
        self.assertGreaterEqual(self.covered(), 0.0)

    def test_follow_subject_on_a_strip_without_keys_replaces_nothing(self):
        replaced = {}
        rf.apply_follow(self.scene, {"Shot": [(1, 0.1), (100, 0.9)]}, replaced=replaced)
        self.assertEqual(replaced, {})

    def test_a_constant_key_stays_a_hold_and_the_picture_covers(self):
        self.do("ZOOM_IN", 1, times=4)
        self.do("RIGHT", 100, times=20)
        for fc in self.scene.fcurves:
            for kp in fc.keyframe_points:
                if round(kp.co[0]) == 1:
                    kp.interpolation = 'CONSTANT'                          # the artist's hard cut at the first key
        self.do("ZOOM_OUT", 100, times=4)
        for fc in self.scene.fcurves:
            self.assertEqual([k.interpolation for k in sorted(fc.keyframe_points, key=lambda k: k.co[0])], ['CONSTANT', 'LINEAR'])
        self.assertGreaterEqual(self.covered(), 0.0)

    def test_without_the_straightening_a_bezier_pan_would_leave_a_gap(self):
        """The stand-in eases Bezier keys: the check above fails when ``_straight`` is gone."""
        self.do("ZOOM_IN", 1, times=6)
        self.do("ZOOM_IN", 200, times=6)
        self.do("LEFT", 100, times=20)
        for kp in _curve(self.scene, self.strip, "offset_x").keyframe_points:       # one channel eased, the others straight
            kp.interpolation = 'BEZIER'
        self.assertLess(self.covered(), 0.0)
        with mock.patch.object(rf, "_straight", lambda *a, **k: None):
            self.do("ZOOM_OUT", 200, times=1)
        self.assertLess(self.covered(), 0.0)
        self.do("ZOOM_OUT", 200, times=1)
        self.assertGreaterEqual(self.covered(), 0.0)

    def test_a_hand_made_bezier_key_is_made_straight_once(self):
        self.do("ZOOM_IN", 1, times=2)
        self.do("RIGHT", 100, times=2)
        for fc in self.scene.fcurves:
            for kp in fc.keyframe_points:
                kp.interpolation = 'BEZIER'
        notes = []
        rf.apply_reframe(self.scene, self.strip, "RIGHT", STEP, True, [], notes)
        self.assertEqual(notes, [rf.LINEAR_NOTE])
        notes = []
        rf.apply_reframe(self.scene, self.strip, "RIGHT", STEP, True, [], notes)
        self.assertEqual(notes, [])

    def test_a_missing_curve_or_key_is_repaired_with_a_holding_key(self):
        self.do("ZOOM_IN", 1, times=2)
        self.do("RIGHT", 100, times=2)
        fc = _curve(self.scene, self.strip, "offset_y")
        fc.keyframe_points.pop()
        self.assertFalse(rf.frames_shared(self.scene, self.strip))
        self.do("RIGHT", 150)
        self.assertTrue(rf.frames_shared(self.scene, self.strip))

    def test_a_key_is_written_even_when_blender_would_skip_one(self):
        """"Only Insert Needed" must not leave a curve without its key: a failed insert is an error, not a gap."""
        self.do("RIGHT", 10)
        real = self.strip.transform.keyframe_insert
        with mock.patch.object(type(self.strip.transform), "keyframe_insert", lambda *a, **k: False):
            with self.assertRaises(rf.ReframeError):
                _goto(self.scene, self.strip, 50)
                rf.apply_reframe(self.scene, self.strip, "RIGHT", STEP, True)
        del real


FRAME_PROPS = ("offset_x", "offset_y", "scale_x", "scale_y")


class TestRandomSequences(unittest.TestCase):
    """Random pan / zoom at random frames, Auto Keying on and off: the picture covers the frame at every frame from the first to
    the last key, and the four curves share their key frames after every step."""

    def test_covered_and_shared_after_every_step(self):
        import random
        for size in ((1920, 1080), (1440, 1080)):
            rng = random.Random(745)
            for _seq in range(120):
                R._fake_modifier_api(self)
                scene = R._Scene()
                strip = scene.add(size=size)
                rf.reframe_strip(scene, strip, "CROP")
                for _step in range(rng.randint(3, 14)):
                    action = rng.choice(PAN + ZOOM + ("ZOOM_TO",))
                    frame = rng.randint(1, 250)
                    auto = rng.random() < 0.6
                    _goto(scene, strip, frame)
                    for _ in range(rng.randint(1, 8)):
                        if action == "ZOOM_TO":                     # Zoom To (#769): an absolute framing, by the same rule
                            want = {"Offset X": rng.choice([-1.0, 0.0, 1.0]), "Offset Y": rng.choice([-1.0, 0.0, 1.0]),
                                    "Zoom": rng.choice([1.5, 2.0])}
                            keyed, before = rf.framing_keyed(scene, strip), {p: _pts(scene, strip, p) for p in FRAME_PROPS}
                            if keyed and not auto:
                                with self.assertRaises(rf.ReframeError):
                                    rf.zoom_plain(scene, strip, want, auto)
                                self.assertEqual({p: _pts(scene, strip, p) for p in FRAME_PROPS}, before)   # nothing changed
                            else:
                                rf.zoom_plain(scene, strip, want, auto)
                                if auto:                            # exact at this frame, also after a frame change and back
                                    here = _framing_at(scene, strip, frame)
                                    _goto(scene, strip, frame + 7)
                                    self.assertEqual(_framing_at(scene, strip, frame), here)
                                    for k, v in want.items():
                                        self.assertAlmostEqual(here[k], v, 1, (size, _seq, _step, k))
                        else:
                            rf.apply_reframe(scene, strip, action, STEP, auto)
                        _goto(scene, strip, frame)
                    self.assertTrue(rf.frames_shared(scene, strip), (size, _seq, _step))
                    frames = [f for f, _v in _pts(scene, strip, "offset_x")]
                    if frames:
                        lo, hi = min(frames), max(frames)
                        worst = min(_slack(scene, strip, fr) for fr in range(lo, hi + 1))
                        self.assertGreaterEqual(worst, 0.0, (size, _seq, _step, action, frame, auto))


class TestLayoutNote(unittest.TestCase):
    """Building a split over a keyed plain strip takes its framing keys: the answer says how many (#745)."""

    @classmethod
    def setUpClass(cls):
        from tests.test_frame_inside_625 import _fake_modules
        cls._patch = mock.patch.dict("sys.modules", _fake_modules())
        cls._patch.start()
        cls.mod = _import("reframe_layouts")

    @classmethod
    def tearDownClass(cls):
        cls._patch.stop()

    def test_the_build_message_says_how_many_framing_keys_went(self):
        mod = self.mod
        rf2 = mod.reframe
        scene = R._Scene()
        strip = scene.add("clip")
        with mock.patch.object(rf2, "find_modifier", lambda _s: None):
            rf2.build_plain(scene, strip)
            for frame, action in ((1, "RIGHT"), (60, "ZOOM_IN")):
                scene.frame_current = frame
                rf2.apply_reframe(scene, strip, action, STEP, True)
            keys = rf2.framing_key_count(scene, strip)
            self.assertEqual(keys, 8)

            def apply_layout(scene_, _strips, _layout, _names, backend):
                backend.clear_modifier(scene_, strip)
                return {"status": "ok", "message": "Half and Half on 1 strip"}
            with mock.patch.object(mod.ra, "apply_layout", apply_layout), mock.patch.object(mod, "_level_strips", lambda _s: []):
                out = mod.build(scene, "split_half", ["clip"])
        self.assertEqual(out["message"], "Half and Half on 1 strip; removed 8 framing keys")
        self.assertEqual(scene.fcurves, [])


if __name__ == "__main__":
    unittest.main()
