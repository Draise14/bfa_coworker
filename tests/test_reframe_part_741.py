# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #741: Strip > Reframe (Pan, Zoom, Zoom To, Reset Framing, Follow Subject) works on the selected part of a split,
bpy-free, on the stand-ins of ``test_frame_inside_625`` and ``test_reframe_plain_632``.

1. The numbers (``wand/reframe_inside.nudged`` / ``zoom_anchors``): the plain strip's steps and the sliders' limits.
2. ``reframe_apply.nudge_inside`` / ``zoom_inside``: only the named part moves, each of several selected parts moves, keyed
   parts follow the plain strip's rule (a pan keys the current frame, a zoom rescales and adds no key), a part keyed by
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

    def test_a_keyed_pan_keys_the_current_frame(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        ra.set_inside(None, strips, ["clip"], backend, x=-0.5, key=True)
        backend.frame = 30
        ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP)
        self.assertEqual(sorted(backend.anchors(top)), [1, 30])
        self.assertAlmostEqual(backend.anchors(top)[30][0] - backend.anchors(top)[1][0], 0.0, 1)  # moved from the shown value
        again = dict(backend.anchors(top))
        ra.nudge_inside(None, strips, ["clip"], backend, "RIGHT", STEP)
        self.assertEqual(sorted(backend.anchors(top)), [1, 30])                                    # same frame: replaced
        self.assertGreater(backend.anchors(top)[30][0], again[30][0])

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

    def test_zoom_to_replaces_the_keys_the_part_had(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        ra.set_inside(None, strips, ["clip"], backend, x=-0.5, zoom=1.0, key=True)
        ra.zoom_inside(None, strips, ["clip"], backend, 0.0, 0.0, 1.5)
        self.assertEqual(backend.anchors(top), {})
        self.assertFalse(_now(strips, "clip", backend)["keyed"])
        self.assertAlmostEqual(_now(strips, "clip", backend)["zoom"], 1.5, 3)

    def test_zoom_to_on_a_plain_strip_is_named_not_done(self):
        strips = _edit()
        out = ra.zoom_inside(None, strips, ["clip"], KeyedStand(), 0.0, 0.0, 2.0)
        self.assertEqual(out["status"], "nothing")


class _Scene:
    sequence_editor = None
    frame_current = 1


def _fake_layouts(backend):
    mod = types.ModuleType(R._PKG + ".reframe_layouts")
    mod.BlenderBackend = lambda scene: backend
    return mod


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestReframeEntries(unittest.TestCase):

    def setUp(self):
        self.backend = KeyedStand()
        self.strips = _edit()
        _apply(self.strips, "split_half", ["clip"], self.backend)
        self.top = self.strips[0]
        self.bottom = next(s for s in self.strips if s.name == "clip (bottom)")
        patcher = mock.patch.dict(sys.modules, {R._PKG + ".reframe_layouts": _fake_layouts(self.backend)})
        patcher.start()
        self.addCleanup(patcher.stop)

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

    def test_centre_crop_and_blur_fill_name_the_button_in_one_text(self):
        for action, mode, button in (("CROP", "CROP", "Full Frame"), ("BLUR_FILL", "BLUR_FILL", "Blur Fill")):
            with self.assertRaises(rf.ReframeError) as via_apply:
                rf.apply_reframe(_Scene(), self.top, action)
            with self.assertRaises(rf.ReframeError) as via_strip:
                rf.reframe_strip(_Scene(), self.top, mode)
            self.assertEqual(str(via_apply.exception), str(via_strip.exception))
            self.assertEqual(str(via_apply.exception), rf.whole_picture_message(self.top.name, mode))
            self.assertIn("press " + button + " in Strip > Reframe Layout", str(via_apply.exception))
            self.assertIn("whole picture", str(via_apply.exception))

    def test_an_unknown_action_on_a_part_is_an_error(self):
        with self.assertRaises(rf.ReframeError):
            rf.apply_reframe(_Scene(), self.top, "SIDEWAYS")

    def test_a_part_that_cannot_be_framed_says_why(self):
        self.top.keys = {1: None}
        with self.assertRaises(rf.ReframeError) as ctx:
            rf.apply_reframe(_Scene(), self.top, "RIGHT")
        self.assertIn("Reset Framing", str(ctx.exception))


@unittest.skipIf(rf is None, "reframe.py could not be imported without Blender")
class TestOperator(unittest.TestCase):
    """The operator's report on a mixed selection (parts and plain strips): each by its own rule, one line."""

    def run_op(self, strips, action, outcome):
        reports = []
        op = SimpleNamespace(action=action, step=STEP, report=lambda kind, text: reports.append((kind, text)))
        scene = SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=strips))
        calls = []

        def fake_apply(_scene, strip, act, _step):
            calls.append(strip.name)
            result = outcome(strip)
            if isinstance(result, str):
                raise rf.ReframeError(result)
            return "nudged"
        with mock.patch.object(rf, "sequencer_scene", lambda _c: scene), mock.patch.object(rf, "apply_reframe", fake_apply):
            result = rf.BFACW_OT_reframe.execute(op, None)
        return result, reports, calls

    def _selected(self):
        strips = _edit(2)
        _apply(strips, "split_half", ["clip1"], KeyedStand())
        for s in strips:
            s.select = s.type == "MOVIE"
        return strips

    def test_a_mixed_selection_is_one_line_and_nothing_is_left_alone_that_works(self):
        strips = self._selected()
        result, reports, calls = self.run_op(strips, "RIGHT", lambda s: None)
        self.assertEqual(result, {'FINISHED'})
        self.assertEqual(sorted(calls), ["clip1", "clip1 (bottom)", "clip2"])
        self.assertEqual(len(reports), 1)
        kind, text = reports[0]
        self.assertEqual(kind, {'INFO'})
        self.assertIn("Pan Right: 3 strips", text)
        self.assertIn("2 of them inside a part of a split", text)
        self.assertNotIn("left alone", text)

    def test_what_is_refused_is_said_and_the_rest_still_goes(self):
        strips = self._selected()
        result, reports, _calls = self.run_op(
            strips, "CROP", lambda s: rf.whole_picture_message(s.name, "CROP") if rf._layouts.is_split_part(s) else None)
        self.assertEqual(result, {'FINISHED'})
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0][0], {'WARNING'})
        self.assertIn("1 strip", reports[0][1])
        self.assertIn("Not changed:", reports[0][1])
        self.assertIn("press Full Frame in Strip > Reframe Layout", reports[0][1])

    def test_when_nothing_works_it_is_an_error_with_the_reason(self):
        strips = self._selected()
        for s in strips:
            s.select = s.name == "clip1"
        result, reports, _calls = self.run_op(strips, "CROP", lambda s: rf.whole_picture_message(s.name, "CROP"))
        self.assertEqual(result, {'CANCELLED'})
        self.assertEqual(reports[0][0], {'ERROR'})
        self.assertIn("press Full Frame", reports[0][1])

    def test_the_old_refusal_is_gone(self):
        text = (R._ADDON / "reframe.py").read_text(encoding="utf-8")
        op = text[text.index("class BFACW_OT_reframe(Operator)"):text.index("class BFACW_OT_reframe_follow_subject")]
        self.assertNotIn("left alone: use the Reframe layouts", op)
        self.assertNotIn("keep to the Reframe layouts", op)
        self.assertNotIn("use the Reframe layouts (Strip > Reframe Layout) to change it",
                         text[text.index("def reframe_strip"):text.index("def make_vertical")])


if __name__ == "__main__":
    unittest.main()
