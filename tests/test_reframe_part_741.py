# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #741: Strip > Reframe (Pan, Zoom, Zoom To, Reset Framing, Follow Subject) works on the selected part of a split,
bpy-free, on the stand-ins of ``test_frame_inside_625`` and ``test_reframe_plain_632``.

1. The numbers (``wand/reframe_inside.nudged`` / ``zoom_anchors``): the plain strip's steps and the sliders' limits.
2. ``reframe_apply.nudge_inside`` / ``zoom_inside``: only the named part moves, each of several selected parts moves, keyed
   parts follow the plain strip's rule (Auto Keying off: a pan or zoom moves every key and adds none; on: a key at the current frame), a part keyed by
   Follow Subject is refused with what to do, Reset Framing gives the centre and takes the keys.
3. ``reframe.py``: Centre Crop and Blur Fill on a part say which Reframe layout to press, in one text; the operator handles a
   mixed selection strip by strip and says it in one line; the old refusal is gone.
4. Zoom To on a part, Follow Subject on a part (target, one crop, the part's own keys).

Run with::

    python -m unittest tests.test_reframe_part_741 -v
"""

__all__ = ()

import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

import test_reframe_plain_632 as R
from tests.test_frame_inside_625 import KeyedStand, _split
from tests.test_reframe_layouts import _edit, _apply, ra, rl, _import

ri = _import("wand.reframe_inside")
rf = R.rf
STEP = 0.1


def _now(strips, name, backend):
    return ra.inside_of(None, {s.name: s for s in strips}[name], backend)


class TestNumbers(unittest.TestCase):

    def test_a_pan_moves_a_step_of_the_room_and_stops_at_the_edge(self):
        now = ri.Inside(0.0, 0.0, 1.5)
        self.assertEqual(ri.nudged(now, "RIGHT", STEP).x, STEP)
        self.assertEqual(ri.nudged(now, "LEFT", STEP).x, -STEP)
        self.assertEqual(ri.nudged(now, "UP", STEP).y, STEP)
        self.assertEqual(ri.nudged(now, "DOWN", STEP).y, -STEP)
        self.assertEqual(ri.nudged(ri.Inside(0.95, 0, 1), "RIGHT", STEP).x, 1.0)
        self.assertEqual(ri.nudged(ri.Inside(0, -0.95, 1), "DOWN", STEP).y, -1.0)
        self.assertEqual(ri.nudged(now, "RIGHT", STEP).zoom, 1.5)

    def test_a_zoom_is_the_plain_strips_factor_inside_the_sliders_limits(self):
        self.assertAlmostEqual(ri.nudged(ri.Inside(0.3, 0.2, 1.0), "ZOOM_IN", STEP).zoom, 1.1)
        self.assertAlmostEqual(ri.nudged(ri.Inside(0.3, 0.2, 1.1), "ZOOM_OUT", STEP).zoom, 1.0)
        self.assertEqual(ri.nudged(ri.Inside(0, 0, 1.0), "ZOOM_OUT", STEP).zoom, 1.0)
        self.assertEqual(ri.nudged(ri.Inside(0, 0, 3.9), "ZOOM_IN", STEP).zoom, ri.MAX_ZOOM)
        self.assertEqual(ri.nudged(ri.Inside(0.3, 0.2, 1.0), "ZOOM_IN", STEP)[:2], (0.3, 0.2))

    def test_the_pan_direction_is_the_plain_strips(self):
        # Offset X up = Frame Inside x up: the same picture fraction at the window's middle.
        rp, rm = R.rp, R.rm
        sw, sh, fw, fh = 1920, 1080, 1080, 1920
        plain = rp.plain_part(sw, sh, fw, fh, STEP)
        rect = (0, 0, fw, fh)
        plain_u = rl.framing_of(rect, plain.scale, plain.offset, sw, sh, fw, fh).u
        inside = ri.framing_from_inside(ri.Inside(STEP, 0, 1.0 * rm.BLEED), rect, sw, sh)
        self.assertAlmostEqual(plain_u, inside.u, 4)
        self.assertGreater(plain_u, 0.5)

    def test_anything_else_is_not_a_step(self):
        with self.assertRaises(ValueError):
            ri.nudged(ri.Inside(), "CROP", STEP)

    def test_a_keyed_zoom_rescales_every_key_and_keeps_each_subject(self):
        rect = rl.part_rects("split_half", 1080, 1920)[0]
        anchors = {1: (0.3, 0.5, 1.0), 40: (0.7, 0.5, 2.0)}
        out = ri.zoom_anchors(anchors, "ZOOM_IN", STEP, rect, 1920, 1080)
        self.assertEqual(sorted(out), [1, 40])
        self.assertAlmostEqual(out[1][2], 1.1, 6)
        self.assertAlmostEqual(out[40][2], 2.2, 6)
        self.assertAlmostEqual(out[1][0], 0.3, 6)                  # the point it looked at
        self.assertAlmostEqual(out[40][0], 0.7, 6)
        again = ri.zoom_anchors(out, "ZOOM_OUT", STEP, rect, 1920, 1080)
        self.assertAlmostEqual(again[40][2], 2.0, 6)

    def test_a_keyed_zoom_in_never_leaves_the_picture(self):
        rect = rl.part_rects("split_half", 1080, 1920)[0]
        half_u, _hv = ri._halves(rect, 1920, 1080, 1.0)             # pylint: disable=protected-access
        anchors = {1: (half_u, 0.5, 1.0)}                           # looking at the far left
        out = ri.zoom_anchors(anchors, "ZOOM_IN", 0.5, rect, 1920, 1080)
        new_half_u = ri._halves(rect, 1920, 1080, out[1][2])[0]     # pylint: disable=protected-access
        self.assertGreaterEqual(out[1][0], new_half_u - 1e-9)


class TestNudgeInside(unittest.TestCase):

    def test_a_pan_moves_that_part_only(self):
        strips, top, bottom, backend = _split("split_half")
        before = (bottom.transform.scale_x, bottom.transform.offset_x, bottom.transform.offset_y, bottom.crop.min_x)
        for _ in range(2):
            out = ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP)
            self.assertEqual((out["status"], out["changed"]), ("ok", ["clip"]))
        self.assertAlmostEqual(_now(strips, "clip", backend)["x"], 0.2, 3)
        self.assertEqual(before, (bottom.transform.scale_x, bottom.transform.offset_x, bottom.transform.offset_y,
                                  bottom.crop.min_x))
        self.assertEqual(top.props["coworker_layout"]["layout"], "split_half")

    def test_every_direction(self):
        strips, _top, _b, backend = _split("split_half")
        ra.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", 0.5)                    # room to pan up and down
        for action, key, sign in (("RIGHT", "x", 1), ("LEFT", "x", -1), ("UP", "y", 1), ("DOWN", "y", -1)):
            ra.set_inside(None, strips, ["clip"], backend, x=0.0, y=0.0)
            ra.nudge_inside(None, strips, ["clip"], backend, action, STEP)
            self.assertAlmostEqual(_now(strips, "clip", backend)[key], sign * STEP, 3, action)

    def test_zoom_in_and_out(self):
        strips, _top, _b, backend = _split("split_top")
        ra.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", STEP)
        ra.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", STEP)
        self.assertAlmostEqual(_now(strips, "clip", backend)["zoom"], 1.21, 3)
        ra.nudge_inside(None, strips, ["clip"], backend, "ZOOM_OUT", STEP)
        self.assertAlmostEqual(_now(strips, "clip", backend)["zoom"], 1.1, 3)

    def test_several_selected_parts_each_move(self):
        strips, _top, _bottom, backend = _split("split_half")
        out = ra.nudge_inside(None, strips, ["clip", "clip (bottom)"], backend, "ZOOM_IN", STEP)
        self.assertEqual(out["changed"], ["clip", "clip (bottom)"])
        for name in ("clip", "clip (bottom)"):
            self.assertAlmostEqual(_now(strips, name, backend)["zoom"], 1.1, 3)

    def test_the_bottom_part_alone(self):
        strips, _top, _bottom, backend = _split("split_bottom")
        ra.nudge_inside(None, strips, ["clip (bottom)"], backend, "LEFT", STEP)
        self.assertAlmostEqual(_now(strips, "clip (bottom)", backend)["x"], -STEP, 3)
        self.assertAlmostEqual(_now(strips, "clip", backend)["x"], 0.0, 3)

    def test_a_keyed_pan_with_auto_keying_off_moves_every_anchor_and_adds_none(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        ra.set_inside(None, strips, ["clip"], backend, x=-0.5, key=True)
        backend.frame = 30
        ra.set_inside(None, strips, ["clip"], backend, x=0.25)                     # a keyed part: an anchor at 30
        rect = rl.part_rects("split_half", 1080, 1920)[0]

        def xs():
            return {f: ri.inside_from_framing(rl.Framing(*a), rect, 1920, 1080).x for f, a in backend.anchors(top).items()}
        before = xs()
        out = ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP)       # Auto Keying off (the default)
        self.assertEqual(sorted(backend.anchors(top)), [1, 30])                       # no anchor added
        self.assertEqual(out["every"], {"clip": 2})
        self.assertEqual(out["keyed"], [])
        for frame, x in xs().items():
            self.assertAlmostEqual(x, before[frame] + STEP, 3)                        # each key by the same step

    def test_a_keyed_pan_with_auto_keying_on_keys_the_current_frame(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        ra.set_inside(None, strips, ["clip"], backend, x=-0.5, key=True)
        backend.frame = 30
        shown = _now(strips, "clip", backend)["x"]                   # what frame 30 shows now: the pan starts from it
        ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP, True)
        self.assertEqual(sorted(backend.anchors(top)), [1, 30])
        rect = rl.part_rects("split_half", 1080, 1920)[0]

        def x_at(frame):
            u, v, z = backend.anchors(top)[frame]
            return ri.inside_from_framing(rl.Framing(u, v, z), rect, 1920, 1080).x
        self.assertAlmostEqual(x_at(30), shown + STEP, 3)                # a step the right way
        self.assertAlmostEqual(x_at(1), -0.5, 3)                         # the first key is kept

    def test_a_keyed_zoom_rescales_the_keys_and_adds_none(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        ra.set_inside(None, strips, ["clip"], backend, x=-0.5, zoom=1.0, key=True)
        backend.frame = 21
        ra.set_inside(None, strips, ["clip"], backend, x=0.5, zoom=2.0)
        backend.frame = 11
        out = ra.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", STEP)
        self.assertEqual(out["status"], "ok")
        anchors = backend.anchors(top)
        self.assertEqual(sorted(anchors), [1, 21])                                             # no key at frame 11
        self.assertAlmostEqual(anchors[1][2], 1.1, 6)
        self.assertAlmostEqual(anchors[21][2], 2.2, 6)

    def test_a_part_followed_to_a_subject_is_refused_with_what_to_do(self):
        strips, top, _b, backend = _split("split_half")
        top.keys = {1: None, 20: None}                                    # keyed by Follow Subject: no Frame Inside anchors
        out = ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP)
        self.assertEqual(out["status"], "nothing")
        self.assertIn("Reset Framing", out["skipped"][0]["reason"])

    def test_a_plain_strip_and_a_missing_one_are_named_not_moved(self):
        strips = _edit()
        out = ra.nudge_inside(None, strips, ["clip", "nope"], KeyedStand(), "RIGHT", STEP)
        self.assertEqual(out["status"], "nothing")
        self.assertEqual({row["strip"] for row in out["skipped"]}, {"clip", "nope"})

    def test_a_locked_part_is_skipped(self):
        strips, top, _b, backend = _split("split_half")
        top.lock = True
        self.assertEqual(ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP)["status"], "nothing")

    def test_the_active_strip_does_not_matter(self):
        # nothing here reads an active strip: only the names given
        strips, _top, _b, backend = _split("split_half")
        strips.active_strip = next(s for s in strips if s.name == "talk")
        out = ra.nudge_inside(None, strips, ["clip (bottom)"], backend, "UP", STEP)
        self.assertEqual(out["changed"], ["clip (bottom)"])


class TestResetAndZoomTo(unittest.TestCase):

    def test_reset_framing_centres_the_part_and_takes_its_keys(self):
        strips, top, bottom, backend = _split("split_half")
        backend.frame = 1
        ra.set_inside(None, strips, ["clip"], backend, x=-0.5, zoom=2.0, key=True)
        ra.nudge_inside(None, strips, ["clip (bottom)"], backend, "ZOOM_IN", STEP)
        other = _now(strips, "clip (bottom)", backend)
        out = ra.reset_framing(None, strips, ["clip"], backend)
        self.assertEqual(out["status"], "ok")
        now = _now(strips, "clip", backend)
        self.assertEqual((round(now["x"], 4), round(now["y"], 4), round(now["zoom"], 4), now["keyed"]), (0.0, 0.0, 1.0, False))
        self.assertEqual(backend.anchors(top), {})
        self.assertEqual(top.props["coworker_layout"]["layout"], "split_half")             # the split stays
        self.assertEqual(_now(strips, "clip (bottom)", backend), other)                    # the other part untouched

    def test_zoom_to_a_corner_inside_the_part(self):
        strips, top, _b, backend = _split("split_half")
        out = ra.zoom_inside(None, strips, ["clip"], backend, 1.0, 1.0, 2.0)
        self.assertEqual(out["status"], "ok")
        now = _now(strips, "clip", backend)
        self.assertAlmostEqual(now["zoom"], 2.0, 3)
        self.assertAlmostEqual(now["x"], 1.0, 3)
        self.assertAlmostEqual(now["y"], 1.0, 3)
        self.assertAlmostEqual(_now(strips, "clip (bottom)", backend)["zoom"], 1.0, 3)

    def test_zoom_to_follows_the_keys_rule_on_a_part_that_has_keys(self):
        # #769: a keyed part is refused with Auto Keying off (nothing moves); on, the preset is keyed at the current frame
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        ra.set_inside(None, strips, ["clip"], backend, x=-0.5, zoom=1.0, key=True)
        before = dict(backend.anchors(top))
        out = ra.zoom_inside(None, strips, ["clip"], backend, 0.0, 0.0, 1.5)
        self.assertEqual((out["status"], dict(backend.anchors(top))), ("nothing", before))
        self.assertIn("turn Auto Keying on", out["skipped"][0]["reason"])
        backend.frame = 40
        out = ra.zoom_inside(None, strips, ["clip"], backend, 0.0, 0.0, 2.0, True)
        self.assertEqual((sorted(backend.anchors(top)), out["keyed"]), ([1, 40], ["clip"]))

    def test_zoom_to_on_a_plain_strip_is_named_not_done(self):
        strips = _edit()
        out = ra.zoom_inside(None, strips, ["clip"], KeyedStand(), 0.0, 0.0, 2.0)
        self.assertEqual(out["status"], "nothing")


class _Scene:
    sequence_editor = None
    frame_current = 1


def _fake_layouts(backend, strips=None):
    mod = types.ModuleType(R._PKG + ".reframe_layouts")
    mod.BlenderBackend = lambda scene: backend
    mod.build = lambda scene, layout, names: ra.apply_layout(None, strips, layout, names, backend)
    return mod


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestReframeEntries(unittest.TestCase):

    def setUp(self):
        self.backend = KeyedStand()
        self.strips = _edit()
        _apply(self.strips, "split_half", ["clip"], self.backend)
        self.top = self.strips[0]
        self.bottom = next(s for s in self.strips if s.name == "clip (bottom)")
        self.patcher = mock.patch.dict(sys.modules, {R._PKG + ".reframe_layouts": _fake_layouts(self.backend, self.strips)})
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def tearDown_patch(self):
        self.patcher.stop()

    def test_apply_reframe_pans_and_zooms_a_part(self):
        self.assertEqual(rf.apply_reframe(_Scene(), self.top, "RIGHT", STEP), "nudged")
        self.assertEqual(rf.apply_reframe(_Scene(), self.top, "ZOOM_IN", STEP), "zoomed")
        now = ra.inside_of(None, self.top, self.backend)
        self.assertAlmostEqual(now["x"], STEP, 3)
        self.assertAlmostEqual(now["zoom"], 1.1, 3)
        self.assertAlmostEqual(ra.inside_of(None, self.bottom, self.backend)["zoom"], 1.0, 3)

    def test_apply_reframe_resets_a_part(self):
        rf.apply_reframe(_Scene(), self.top, "ZOOM_IN", STEP)
        self.assertEqual(rf.apply_reframe(_Scene(), self.top, "RESET_FRAMING"), "reset")
        self.assertAlmostEqual(ra.inside_of(None, self.top, self.backend)["zoom"], 1.0, 3)

    def test_centre_crop_and_blur_fill_make_the_strip_one_picture_again(self):
        for action, modifier in (("CROP", "CROP"), ("BLUR_FILL", "BLUR_FILL")):
            self.setUp()
            self.assertEqual(rf.apply_reframe(_Scene(), self.top, action), "single")
            self.assertEqual([s.name for s in self.strips if s.type == "MOVIE"], ["clip"])     # the bottom part is gone
            self.assertEqual(ra.tag_of(self.strips[0])["layout"], "full" if action == "CROP" else "full_blur")
            self.assertEqual(self.strips[0].mod, modifier)
            self.assertFalse(ra.is_split_part(self.strips[0]))
            self.tearDown_patch()

    def test_the_bottom_part_may_be_the_one_pressed(self):
        self.assertEqual(rf.apply_reframe(_Scene(), self.bottom, "CROP"), "single")
        self.assertEqual([s.name for s in self.strips if s.type == "MOVIE"], ["clip"])

    def test_reframe_strip_itself_still_refuses_a_part_and_says_where_to_go(self):
        with self.assertRaises(rf.ReframeError) as ctx:
            rf.reframe_strip(_Scene(), self.top, "CROP")
        self.assertIn("Strip > Reframe > Centre Crop", str(ctx.exception))
        self.assertNotIn("Full Frame", str(ctx.exception))

    def test_an_unknown_action_on_a_part_is_an_error(self):
        with self.assertRaises(rf.ReframeError):
            rf.apply_reframe(_Scene(), self.top, "SIDEWAYS")

    def test_a_part_that_cannot_be_framed_says_why(self):
        self.top.keys = {1: None}
        with self.assertRaises(rf.ReframeError) as ctx:
            rf.apply_reframe(_Scene(), self.top, "RIGHT")
        self.assertIn("Reset Framing", str(ctx.exception))


class Level(list):
    """``scene.sequence_editor.strips_all``: a list with Blender's ``get``."""

    def get(self, name):
        return next((s for s in self if s.name == name), None)


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestOperator(unittest.TestCase):
    """The operator on parts and plain strips: which strips it changes, and the one report line."""

    def setUp(self):
        self.backend = KeyedStand()
        self.strips = Level(_edit(2))
        _apply(self.strips, "split_half", ["clip1"], self.backend)
        self.top = self.strips[0]
        self.bottom = next(s for s in self.strips if s.name == "clip1 (bottom)")
        self.plain = next(s for s in self.strips if s.name == "clip2")
        patcher = mock.patch.dict(sys.modules, {R._PKG + ".reframe_layouts": _fake_layouts(self.backend, self.strips)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_op(self, action, selected, active=None):
        for s in self.strips:
            s.select = s.name in selected
        reports = []
        op = SimpleNamespace(action=action, step=STEP, report=lambda kind, text: reports.append((kind, text)))
        editor = SimpleNamespace(strips_all=self.strips, active_strip=next((s for s in self.strips if s.name == active), None))
        scene = SimpleNamespace(sequence_editor=editor, frame_current=1)
        real = rf.apply_reframe

        def apply(scene_, strip, act, step, auto_key=False, keyed_at=None, notes=None):             # a plain strip needs Blender's data: stand in for it
            return real(scene_, strip, act, step, auto_key, keyed_at, notes) if ra.is_split_part(strip) else "nudged"
        with mock.patch.object(rf, "sequencer_scene", lambda _c: scene), mock.patch.object(rf, "apply_reframe", apply):
            result = rf.BFACW_OT_reframe.execute(op, None)
        return result, reports

    def x(self, name):
        return ra.inside_of(None, next(s for s in self.strips if s.name == name), self.backend)["x"]

    def test_both_parts_selected_and_one_active_only_the_active_one_moves(self):
        for active, moved, still in (("clip1", "clip1", "clip1 (bottom)"), ("clip1 (bottom)", "clip1 (bottom)", "clip1")):
            self.setUp()
            result, reports = self.run_op("RIGHT", {"clip1", "clip1 (bottom)"}, active)
            self.assertEqual(result, {'FINISHED'})
            self.assertAlmostEqual(self.x(moved), STEP, 3)
            self.assertAlmostEqual(self.x(still), 0.0, 3)
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0], ({'INFO'}, "Pan Right: {:s} part of 'clip1'".format("top" if moved == "clip1" else "bottom")))

    def test_a_single_selected_part_is_the_one_changed_whoever_is_active(self):
        result, reports = self.run_op("ZOOM_IN", {"clip1 (bottom)"}, "clip1")
        self.assertEqual(result, {'FINISHED'})
        self.assertAlmostEqual(ra.inside_of(None, self.bottom, self.backend)["zoom"], 1.1, 3)
        self.assertAlmostEqual(ra.inside_of(None, self.top, self.backend)["zoom"], 1.0, 3)
        self.assertIn("bottom part of 'clip1'", reports[0][1])

    def test_both_selected_and_neither_active_both_change(self):
        result, reports = self.run_op("RIGHT", {"clip1", "clip1 (bottom)"}, "clip2")
        self.assertEqual(result, {'FINISHED'})
        self.assertAlmostEqual(self.x("clip1"), STEP, 3)
        self.assertAlmostEqual(self.x("clip1 (bottom)"), STEP, 3)
        self.assertIn("top part of 'clip1', bottom part of 'clip1'", reports[0][1])
        result, _ = self.run_op("RIGHT", {"clip1", "clip1 (bottom)"}, None)                # nothing active at all
        self.assertAlmostEqual(self.x("clip1"), 2 * STEP, 3)

    def test_reset_follows_the_same_rule(self):
        self.run_op("RIGHT", {"clip1", "clip1 (bottom)"}, "clip2")
        result, reports = self.run_op("RESET_FRAMING", {"clip1", "clip1 (bottom)"}, "clip1")
        self.assertAlmostEqual(self.x("clip1"), 0.0, 3)
        self.assertAlmostEqual(self.x("clip1 (bottom)"), STEP, 3)                           # the other part kept its pan
        self.assertIn("Reset Framing: top part of 'clip1'", reports[0][1])

    def test_a_mixed_selection_is_one_line_and_each_strip_follows_its_own_rule(self):
        result, reports = self.run_op("RIGHT", {"clip1", "clip1 (bottom)", "clip2"}, "clip1")
        self.assertEqual(result, {'FINISHED'})
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0][0], {'INFO'})
        self.assertIn("Pan Right: 1 strip; Pan Right: top part of 'clip1'", reports[0][1])
        self.assertNotIn("left alone", reports[0][1])
        self.assertAlmostEqual(self.x("clip1 (bottom)"), 0.0, 3)

    def test_centre_crop_on_both_parts_makes_the_strip_one_picture_once_and_reads_no_freed_strip(self):
        # neither is active: both are asked for; the first one's build removes the other (a freed strip raises on any read)
        result, reports = self.run_op("CROP", {"clip1", "clip1 (bottom)"}, "clip2")
        self.assertEqual(result, {'FINISHED'})
        self.assertEqual([s.name for s in self.strips if s.type == "MOVIE"], ["clip1", "clip2"])
        self.assertEqual(reports, [({'INFO'}, "'clip1' is one picture again (Centre Crop)")])

    def test_blur_fill_on_one_part_says_blur_fill(self):
        result, reports = self.run_op("BLUR_FILL", {"clip1 (bottom)"}, "clip1 (bottom)")
        self.assertEqual(result, {'FINISHED'})
        self.assertEqual(self.strips[0].mod, "BLUR_FILL")
        self.assertEqual(reports, [({'INFO'}, "'clip1' is one picture again (Blur Fill)")])

    def test_what_is_refused_is_said_and_the_rest_still_goes(self):
        self.top.keys = {1: None}                                   # followed: refuses a pan
        result, reports = self.run_op("RIGHT", {"clip1", "clip2"}, "clip2")
        self.assertEqual(result, {'FINISHED'})
        self.assertEqual(reports[0][0], {'WARNING'})
        self.assertIn("Pan Right: 1 strip", reports[0][1])
        self.assertIn("Not changed: 'clip1' is keyed to follow a subject", reports[0][1])

    def test_when_nothing_works_it_is_an_error_with_the_reason(self):
        self.top.keys = {1: None}
        result, reports = self.run_op("RIGHT", {"clip1"}, "clip1")
        self.assertEqual(result, {'CANCELLED'})
        self.assertEqual(reports[0][0], {'ERROR'})
        self.assertIn("Reset Framing", reports[0][1])


class TestDrift(unittest.TestCase):
    """Zoom steps no longer walk the picture toward the seam (the review's table): the framing a part was given is
    remembered with the transform it produced, and read back from the transform only when the artist moved it."""

    CASES = (((1080, 1920), (1080, 1920)), ((1440, 1080), (1080, 1350)), ((1920, 1080), (1920, 1080)),
             ((1920, 1080), (1080, 1920)), ((3840, 1600), (1080, 1920)), ((1279, 721), (1081, 1921)))

    def test_fifty_zoom_cycles_bring_y_back_within_a_source_pixel(self):
        for layout_id in ("split_half", "split_top", "split_bottom"):
            for src, canvas in self.CASES:
                for name in ("clip", "clip (bottom)"):
                    strips = _edit()
                    backend = KeyedStand(source=src, canvas=canvas)
                    _apply(strips, layout_id, ["clip"], backend)
                    part = next(s for s in strips if s.name == name)
                    ra.nudge_inside(None, strips, [name], backend, "ZOOM_IN", 0.5)                 # room to move in y
                    ra.nudge_inside(None, strips, [name], backend, "UP", 0.3)
                    start = ra.inside_of(None, part, backend)
                    rect = rl.part_rects(layout_id, *canvas)[0 if name == "clip" else 1]
                    for _ in range(50):
                        for action in ("ZOOM_IN", "ZOOM_IN", "ZOOM_OUT", "ZOOM_OUT"):
                            ra.nudge_inside(None, strips, [name], backend, action, 0.1)
                    end = ra.inside_of(None, part, backend)
                    half_v = ri._halves(rect, src[0], src[1], start["zoom"])[1]              # pylint: disable=protected-access
                    pixels = abs(end["y"] - start["y"]) * (0.5 - half_v) * src[1]
                    self.assertLessEqual(pixels, 1.0, (layout_id, src, canvas, name, start, end))
                    self.assertAlmostEqual(end["zoom"], start["zoom"], 3)
                    self.assertAlmostEqual(end["x"], start["x"], 3)

    def test_the_sliders_do_not_drift_either(self):
        for src, canvas in self.CASES[:4]:
            strips = _edit()
            backend = KeyedStand(source=src, canvas=canvas)
            _apply(strips, "split_half", ["clip"], backend)
            ra.set_inside(None, strips, ["clip"], backend, y=0.4, zoom=1.5)
            start = ra.inside_of(None, strips[0], backend)
            for _ in range(20):
                for zoom in (1.1, 1.21, 1.1, 1.5):
                    ra.set_inside(None, strips, ["clip"], backend, zoom=zoom)
            end = ra.inside_of(None, strips[0], backend)
            self.assertAlmostEqual(end["y"], start["y"], 3, (src, canvas))

    def test_a_part_the_artist_moved_by_hand_is_read_from_its_transform(self):
        strips = _edit()
        backend = KeyedStand()
        _apply(strips, "split_half", ["clip"], backend)
        ra.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", 0.5)
        ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", 0.1)
        top = strips[0]
        assert ra.NOW in top.props
        top.transform.offset_x += 40.0                                  # dragged in the preview
        moved = ra.inside_of(None, top, backend)["x"]
        self.assertNotAlmostEqual(moved, 0.1, 2)                        # not the remembered value
        ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", 0.1)
        self.assertAlmostEqual(ra.inside_of(None, top, backend)["x"], moved + 0.1, 2)   # a step from where it is now

    def test_every_other_way_of_setting_the_transform_forgets_the_remembered_framing(self):
        strips = _edit()
        backend = KeyedStand()
        _apply(strips, "split_half", ["clip"], backend)
        ra.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", 0.5)
        self.assertIn(ra.NOW, strips[0].props)
        ra.set_part(strips[0], rl.plan("split_half", 1920, 1080, 1080, 1920).parts[0])
        self.assertNotIn(ra.NOW, strips[0].props)


class TestFollowedParts(unittest.TestCase):

    def test_zoom_to_on_a_followed_part_refuses_and_keeps_the_follow_keys(self):
        strips, top, _b, backend = _split("split_half")
        top.keys = {1: "a", 20: "b"}                                       # keyed by Follow Subject: no anchors
        out = ra.zoom_inside(None, strips, ["clip"], backend, 1.0, 1.0, 2.0)
        self.assertEqual(out["status"], "nothing")
        self.assertEqual(out["skipped"][0]["reason"], ra.FOLLOW_KEYED)
        self.assertEqual(top.keys, {1: "a", 20: "b"})
        self.assertNotIn("Zoomed", out["message"])

    def test_zoom_inside_skips_a_part_that_follows_a_subject_and_says_why(self):
        strips, top, _b, backend = _split("split_half")
        top.keys = {1: "a"}
        for auto in (False, True):
            out = ra.zoom_inside(None, strips, ["clip"], backend, 0.0, 0.0, 2.0, auto)
            self.assertEqual(out["status"], "nothing")
            self.assertEqual(out["skipped"], [{"strip": "clip", "reason": ra.FOLLOW_KEYED}])

    def test_set_inside_says_the_same_as_pan(self):
        strips, top, _b, backend = _split("split_half")
        top.keys = {1: "a"}
        for out in (ra.set_inside(None, strips, ["clip"], backend, x=0.5), ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP)):
            self.assertEqual(out["skipped"][0]["reason"], ra.FOLLOW_KEYED)

    def test_swap_is_refused_when_a_part_follows_a_subject(self):
        for which in ("clip", "clip (bottom)"):
            strips, top, bottom, backend = _split("split_half")
            part = top if which == "clip" else bottom
            part.keys = {1: "a", 9: "b"}
            before = (top.transform.offset_x, bottom.transform.offset_x)
            out = ra.swap_parts(None, strips, ["clip"], backend)
            self.assertEqual(out["status"], "nothing")
            self.assertIn("Swap is not available", out["message"])
            self.assertIn("Reset Framing on the part first", out["message"])
            self.assertEqual(before, (top.transform.offset_x, bottom.transform.offset_x))

    def test_swap_still_works_with_frame_inside_keys(self):
        strips, top, _bottom, backend = _split("split_half")
        backend.frame = 1
        ra.set_inside(None, strips, ["clip"], backend, x=-0.5, key=True)
        self.assertEqual(ra.swap_parts(None, strips, ["clip"], backend)["status"], "ok")


class TestPickParts(unittest.TestCase):

    def test_the_rule(self):
        strips, _t, _b, _backend = _split("split_half")
        both = ["clip", "clip (bottom)"]
        self.assertEqual(ra.pick_parts(strips, both, "clip"), (["clip"], []))
        self.assertEqual(ra.pick_parts(strips, both, "clip (bottom)"), (["clip (bottom)"], []))
        self.assertEqual(ra.pick_parts(strips, both, "talk"), (both, []))
        self.assertEqual(ra.pick_parts(strips, both, None), (both, []))
        self.assertEqual(ra.pick_parts(strips, ["clip (bottom)"], "clip"), (["clip (bottom)"], []))
        self.assertEqual(ra.pick_parts(strips, ["clip", "talk"], "talk"), (["clip", "talk"], []))

    def test_follow_takes_one_part_or_refuses_the_pair(self):
        strips, _t, _b, _backend = _split("split_half")
        both = ["clip", "clip (bottom)"]
        self.assertEqual(ra.pick_parts(strips, both, "clip", only_fixed=True), (["clip"], []))
        self.assertEqual(ra.pick_parts(strips, both, "talk", only_fixed=True), ([], ["clip"]))
        self.assertEqual(ra.pick_parts(strips, ["clip"], "talk", only_fixed=True), (["clip"], []))

    def test_track_all_parts_are_not_touched_by_the_follow_rule(self):
        strips, _t, _b, _backend = _split("track_all")
        both = ["clip", "clip (bottom)"]
        self.assertEqual(ra.pick_parts(strips, both, "talk", only_fixed=True), (both, []))

    def test_a_split_makes_the_top_part_the_active_strip(self):
        strips = _edit()
        seen = []

        class Active(KeyedStand):
            def set_active(self, scene, strip):
                seen.append(strip.name)
        _apply(strips, "split_half", ["clip"], Active())
        self.assertEqual(seen, ["clip"])
        self.assertTrue(strips[0].select and next(s for s in strips if s.name == "clip (bottom)").select)

    def test_the_part_label(self):
        strips, top, bottom, _b = _split("split_half")
        self.assertEqual(ra.part_label(top), "top part of 'clip'")
        self.assertEqual(ra.part_label(bottom), "bottom part of 'clip'")


def _vis(part, sw, sh, fw, fh):
    return rl.visible_rect(part, sw, sh, fw, fh)


class TestMargin(unittest.TestCase):
    """A keyed part's picture reaches a source pixel past the part's window (the seam and the frame edges); a static one is
    exactly as before.  Where the picture has no room (zoom 1 on the axis it just covers) that axis gets no margin."""

    SOURCES = ((1920, 1080), (1440, 1080), (1000, 1000))
    FRAME = (1080, 1920)

    def test_an_unkeyed_part_is_exactly_as_before(self):
        for layout_id in ("split_half", "split_top", "split_bottom"):
            for sw, sh in self.SOURCES:
                for index, rect in enumerate(rl.part_rects(layout_id, *self.FRAME)):
                    for framing in (rl.Framing(), rl.Framing(0.3, 0.6, 2.0), rl.Framing(0.9, 0.1, 3.5)):
                        self.assertEqual(rl.part_for(index, rect, sw, sh, *self.FRAME, framing),
                                         rl.part_for(index, rect, sw, sh, *self.FRAME, framing, margin=False))

    def test_a_keyed_part_reaches_a_source_pixel_and_a_frame_pixel_past_the_window_where_there_is_room(self):
        for layout_id in ("split_half", "split_top", "split_bottom"):
            for sw, sh in self.SOURCES:
                for index, rect in enumerate(rl.part_rects(layout_id, *self.FRAME)):
                    framing = rl.Framing(0.5, 0.5, 2.0)
                    part = rl.part_for(index, rect, sw, sh, *self.FRAME, framing, margin=True)
                    vis = _vis(part, sw, sh, *self.FRAME)
                    s = part.scale
                    self.assertLessEqual(vis[0], rect[0] - s - 1.0 + 1e-6, (layout_id, sw, sh, index))
                    self.assertLessEqual(vis[1], rect[1] - s - 1.0 + 1e-6)
                    self.assertGreaterEqual(vis[2], rect[2] + s + 1.0 - 1e-6)
                    self.assertGreaterEqual(vis[3], rect[3] + s + 1.0 - 1e-6)
                    plain = rl.part_for(index, rect, sw, sh, *self.FRAME, framing)
                    self.assertEqual(plain.scale, part.scale)                        # larger window, not a larger picture

    def test_the_margin_never_leaves_the_picture_at_the_pan_limits_or_zoom_1(self):
        for layout_id in ("split_half", "split_top", "split_bottom"):
            for sw, sh in self.SOURCES:
                for index, rect in enumerate(rl.part_rects(layout_id, *self.FRAME)):
                    for zoom in (1.0, 1.01, 1.5, 4.0):
                        for u, v in ((0, 0), (1, 1), (0, 1), (1, 0), (0.5, 0.5)):
                            part = rl.part_for(index, rect, sw, sh, *self.FRAME, rl.Framing(u, v, zoom), margin=True)
                            self.assertTrue(all(c >= 0 for c in part.crop), (layout_id, sw, sh, index, zoom, u, v, part.crop))
                            vis = _vis(part, sw, sh, *self.FRAME)
                            self.assertLessEqual(vis[0], rect[0] + 1e-6)             # and the window is still covered
                            self.assertLessEqual(vis[1], rect[1] + 1e-6)
                            self.assertGreaterEqual(vis[2], rect[2] - 1e-6)
                            self.assertGreaterEqual(vis[3], rect[3] - 1e-6)

    def test_at_zoom_1_the_axis_the_picture_just_covers_gets_no_margin(self):
        # 16:9 in the top half of 1080x1920 (1080x960): the picture fills the height exactly, so no margin up or down and no crop
        rect = rl.part_rects("split_half", *self.FRAME)[0]
        part = rl.part_for(0, rect, 1920, 1080, *self.FRAME, rl.Framing(0.5, 0.5, 1.0), margin=True)
        vis = _vis(part, 1920, 1080, *self.FRAME)
        self.assertEqual(part.crop[2:], (0, 0))
        self.assertAlmostEqual(vis[1], rect[1], 6)
        self.assertAlmostEqual(vis[3], rect[3], 6)
        self.assertLess(vis[0], rect[0] - 1.0)                                      # the axis with room has its margin

    def test_every_frame_between_keys_covers_the_window_for_all_layouts_parts_and_pictures(self):
        """The render check of the review, in maths: between two keys Blender interpolates scale and offset linearly and
        rounds the crop; nothing may fall inside the window at any frame (1920x1080 and 1440x1080 in 1080x1920), for tracks
        that move in x and y and change zoom, Track All's rectangles included."""
        import random
        rng = random.Random(3)
        worst = 0.0
        cases = 0
        for layout_id in ("split_half", "split_top", "split_bottom", "track_all"):
            for index in (0, 1):
                rect = rl.part_rects(layout_id, *self.FRAME)[index]
                for sw, sh in self.SOURCES[:2]:
                    for _ in range(25):
                        a0 = (rng.uniform(0, 1), rng.uniform(0, 1), rng.uniform(1, 4))
                        a1 = (rng.uniform(0, 1), rng.uniform(0, 1), rng.choice([a0[2], rng.uniform(1, 4)]))
                        span = rng.choice([2, 7, 60, 300])
                        keys = ri.bake({1: a0, 1 + span: a1})
                        parts = [(f, rl.part_for(index, rect, sw, sh, *self.FRAME, fr, margin=True)) for f, fr in keys]
                        for frame in range(1, span + 2):
                            lo = max(p for p in parts if p[0] <= frame)
                            hi = min((p for p in parts if p[0] >= frame), default=lo)
                            t = 0.0 if hi[0] == lo[0] else (frame - lo[0]) / (hi[0] - lo[0])
                            p0, p1 = lo[1], hi[1]
                            part = rl.Part(index, rect, p0.scale + (p1.scale - p0.scale) * t,
                                           tuple(a + (b - a) * t for a, b in zip(p0.offset, p1.offset)),
                                           tuple(round(a + (b - a) * t) for a, b in zip(p0.crop, p1.crop)), rl.DEFAULT_FRAMING)
                            vis = _vis(part, sw, sh, *self.FRAME)
                            worst = max(worst, vis[0] - rect[0], vis[1] - rect[1], rect[2] - vis[2], rect[3] - vis[3])
                            fw, fh = self.FRAME
                            for outside, on_frame_edge in ((rect[0] - vis[0], rect[0] == 0), (vis[2] - rect[2], rect[2] == fw),
                                                           (rect[1] - vis[1], rect[1] == 0), (vis[3] - rect[3], rect[3] == fh)):
                                if on_frame_edge:                  # Bforartists leaves that edge pixel black at 0.94 .. 1.0 outside
                                    self.assertFalse(0.93 <= outside <= 1.03, (layout_id, index, sw, sh, frame, outside))
                        cases += 1
        self.assertGreater(cases, 150)
        self.assertLess(worst, 1e-6)


class TestRandomZoomTo(unittest.TestCase):
    """Random Zoom To on a part, Auto Keying on and off (#769): on keys an anchor at the frame; off sets a part without keys and
    refuses one with keys, changing nothing; no traceback ever."""

    def test_random_sequences(self):
        import random
        rng = random.Random(769)
        for _seq in range(60):
            strips, top, _b, backend = _split("split_half")
            for _step in range(rng.randint(2, 10)):
                backend.frame = rng.randint(1, 200)
                auto = rng.random() < 0.6
                x, y, zoom = rng.choice([-1.0, 0.0, 1.0]), rng.choice([-1.0, 0.0, 1.0]), rng.choice([1.5, 2.0])
                before = dict(backend.anchors(top))
                out = ra.zoom_inside(None, strips, ["clip"], backend, x, y, zoom, auto)
                if before and not auto:
                    self.assertEqual((out["status"], dict(backend.anchors(top))), ("nothing", before))
                    self.assertIn("turn Auto Keying on", out["skipped"][0]["reason"])
                elif auto:
                    self.assertEqual(out["keyed"], ["clip"])
                    self.assertEqual(sorted(backend.anchors(top)), sorted(set(before) | {backend.frame}))
                    now = ra.inside_of(None, top, backend)
                    for got, want in zip((now["x"], now["y"], now["zoom"]), (x, y, zoom)):
                        self.assertAlmostEqual(got, want, delta=0.03)
                else:
                    self.assertEqual((out["status"], out["keyed"], backend.anchors(top)), ("ok", [], {}))


class TestKeyCount(unittest.TestCase):

    def test_a_pan_at_one_zoom_is_one_key_per_anchor(self):
        anchors = {1 + 60 * i: (0.2 + 0.1 * (i % 5), 0.4, 1.7) for i in range(300)}           # a move every 2 s for 10 minutes
        self.assertEqual(len(ri.bake(anchors)), 300)

    def test_a_zoom_change_is_keyed_finely_enough_and_no_finer(self):
        keys = ri.bake({1: (0.5, 0.5, 1.0), 101: (0.5, 0.5, 1.1)})
        frames = [f for f, _fr in keys]
        self.assertEqual((frames[0], frames[-1]), (1, 101))
        self.assertTrue(5 < len(keys) < 40, len(keys))
        for (_f0, a), (_f1, b) in zip(keys, keys[1:]):
            self.assertLessEqual(abs(__import__("math").log(b.zoom / a.zoom)), ri.ZOOM_LOG_STEP * 1.5)        # the key frames are whole numbers: segments differ by a frame
        self.assertLessEqual(max(b - a for a, b in zip(frames, frames[1:])), ri.ZOOM_MAX_SPAN)
        self.assertEqual([f for f, _fr in ri.bake({1: (0.5, 0.5, 1.0), 3: (0.5, 0.5, 3.0)})], [1, 2, 3])   # never more than a frame

    def test_follow_keys_are_the_found_positions_only_and_a_pan_shifts_the_track(self):
        strips, top, _b, backend = _split("split_half")
        found = {1: (0.4, 0.5, 1.5), 90: (0.6, 0.5, 1.5), 180: (0.5, 0.5, 1.5)}
        ra.key_inside(None, top, backend, found)
        self.assertEqual(sorted(top.keys), [1, 90, 180])                          # not every frame
        backend.frame = 45
        out = ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP)     # Auto Keying off: the whole track shifts
        self.assertEqual(out["status"], "ok")
        self.assertEqual(sorted(top.keys), [1, 90, 180])
        out = ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP, True)     # Auto Keying on: one anchor more
        self.assertEqual(sorted(top.keys), [1, 45, 90, 180])
        before = dict(backend.anchors(top))
        ra.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", STEP)         # a zoom rescales the keys and adds none
        self.assertEqual(sorted(backend.anchors(top)), sorted(before))
        self.assertLess(len(top.keys), 400)


if __name__ == "__main__":
    unittest.main()
