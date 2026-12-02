# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #759, bpy-free: Pan and Zoom are a panel of their own, and Shift / Ctrl on a Pan or Zoom button change the step.

1. The step rule (``wand/reframe_rule``): FINE and COARSE, Shift, Ctrl, both, neither.
2. ``BFACW_OT_reframe.invoke`` reads the event (and leaves an explicit ``step`` alone, and the actions that are no step).
3. The tooltip and the report line.
4. The two panels: what each draws and where each sits.

Run with::

    python -m unittest discover -s tests -p test_reframe_step_759.py -v
"""

__all__ = ()

import pathlib
import unittest
from types import SimpleNamespace
from unittest import mock

import sys

import test_reframe_plain_632 as R
from tests.test_frame_inside_625 import KeyedStand
from tests.test_reframe_auto_key_745 import PlainCase, TestModifier, _Strips, _framing_at, _goto, _pts
from tests.test_reframe_layouts import _apply, _edit, _import, ra
from tests.test_reframe_part_741 import Level, _fake_layouts

rr = _import("wand.reframe_rule")
E = _import("wand.reframe_entries")
places = _import("wand.panel_places")
rf = R.rf
PAN = ("LEFT", "RIGHT", "UP", "DOWN")
ZOOM = ("ZOOM_IN", "ZOOM_OUT")


def _event(shift=False, ctrl=False):
    return SimpleNamespace(shift=shift, ctrl=ctrl, alt=False)


def _operator_source():
    text = pathlib.Path(rf.__file__).read_text(encoding="utf-8")
    return text[text.index("class BFACW_OT_reframe(Operator)"):text.index("class BFACW_OT_reframe_follow_subject")]


class _Op:
    """The operator's stand-in: its ``step`` (and whether the caller set it), its ``action``, what ``execute`` saw."""

    def __init__(self, action, step=None):
        self.action = action
        self.step = 0.1 if step is None else step
        self._set = step is not None
        # Blender: an operator's own properties are asked through ``self.properties`` (the operator itself has no
        # ``is_property_set``: "is_property_set('step') not found", seen in Bforartists 5.2.3)
        self.properties = SimpleNamespace(is_property_set=self.is_property_set)
        self.ran = []
        self.reports = []

    def is_property_set(self, name):
        return name == "step" and self._set

    def execute(self, _context):
        self.ran.append(self.step)
        return {'FINISHED'}

    def report(self, kind, text):
        self.reports.append((kind, text))


def _invoke(action, event, step=None):
    op = _Op(action, step)
    result = rf.BFACW_OT_reframe.invoke(op, None, event)
    return op, result


class TestStepRule(unittest.TestCase):

    def test_the_constants_and_the_three_steps(self):
        self.assertEqual((rr.FINE, rr.COARSE), (0.25, 4.0))
        self.assertAlmostEqual(rr.modified_step(0.1), 0.1)
        self.assertAlmostEqual(rr.modified_step(0.1, shift=True), 0.025)
        self.assertAlmostEqual(rr.modified_step(0.1, ctrl=True), 0.4)

    def test_both_keys_held_the_small_step_wins(self):
        self.assertAlmostEqual(rr.modified_step(0.1, shift=True, ctrl=True), 0.025)
        self.assertEqual(rr.step_label(True, True), "small step")

    def test_every_step_is_inside_the_property_and_the_zoom_limits(self):
        for keys in ((False, False), (True, False), (False, True)):
            step = rr.modified_step(0.1, *keys)
            self.assertTrue(0.01 <= step <= 1.0, keys)
            self.assertTrue(0.1 < 1.0 + step < 10.0, keys)

    def test_the_label(self):
        self.assertEqual(rr.step_label(), "")
        self.assertEqual(rr.step_label(shift=True), "small step")
        self.assertEqual(rr.step_label(ctrl=True), "large step")


class TestInvoke(unittest.TestCase):

    def test_plain_shift_ctrl_on_every_pan_and_zoom(self):
        for action in PAN + ZOOM:
            for shift, ctrl, want in ((False, False, 0.1), (True, False, 0.025), (False, True, 0.4), (True, True, 0.025)):
                op, result = _invoke(action, _event(shift, ctrl))
                self.assertEqual(result, {'FINISHED'}, action)
                self.assertEqual(len(op.ran), 1, action)
                self.assertAlmostEqual(op.ran[0], want, msg=(action, shift, ctrl))

    def test_invoke_asks_the_operators_properties_not_the_operator(self):
        body = _operator_source()
        self.assertIn("self.properties.is_property_set(", body)
        self.assertNotIn("self.is_property_set(", body)

    def test_the_step_is_not_remembered_between_clicks(self):
        # the stand-in's FloatProperty keeps no options, so this one reads the source.  Measured in Bforartists 5.2.3 without
        # SKIP_SAVE: after a Shift click (0.025) the next plain click moved by 0.025 and a Ctrl click after it by 0.1
        step_line = next(line for line in _operator_source().splitlines() if line.strip().startswith("step: FloatProperty"))
        self.assertIn("SKIP_SAVE", step_line)

    def test_an_explicit_step_is_left_alone(self):
        for event in (_event(), _event(shift=True), _event(ctrl=True)):
            op, _result = _invoke("RIGHT", event, step=0.3)
            self.assertEqual(op.ran, [0.3])

    def test_the_actions_that_are_no_step_ignore_the_keys(self):
        for action in ("CROP", "BLUR_FILL", "RESET_FRAMING"):
            for event in (_event(shift=True), _event(ctrl=True), _event(True, True)):
                op, _result = _invoke(action, event)
                self.assertEqual(op.ran, [0.1], action)

    def test_an_event_without_the_keys_is_the_plain_step(self):
        op = _Op("LEFT")
        rf.BFACW_OT_reframe.invoke(op, None, SimpleNamespace())
        self.assertEqual(op.ran, [0.1])


class TestReportAndTooltip(unittest.TestCase):

    def _run(self, event, step=None):
        R._fake_modifier_api(self)
        scene = R._Scene()
        strip = scene.add("clip")
        scene.frame_current = 1
        scene.tool_settings = SimpleNamespace(use_keyframe_insert_auto=False)
        rf.reframe_strip(scene, strip, "CROP")
        strip.select = True
        scene.sequence_editor = SimpleNamespace(strips_all=_Strips([strip]), active_strip=strip)
        op = _Op("RIGHT", step)
        op.execute = lambda ctx: rf.BFACW_OT_reframe.execute(op, ctx)
        with mock.patch.object(rf, "sequencer_scene", lambda _c: scene):
            rf.BFACW_OT_reframe.invoke(op, SimpleNamespace(scene=scene), event)
        return op.reports

    def test_the_report_names_the_step_only_when_it_was_not_the_default(self):
        self.assertEqual(self._run(_event())[0][1].split(":")[0], "Pan Right")
        self.assertEqual(self._run(_event(shift=True))[0][1].split(":")[0], "Pan Right (small step)")
        self.assertEqual(self._run(_event(ctrl=True))[0][1].split(":")[0], "Pan Right (large step)")
        self.assertEqual(self._run(_event(ctrl=True), step=0.2)[0][1].split(":")[0], "Pan Right")

    def test_the_tooltip_of_a_pan_and_a_zoom_says_both_keys(self):
        for action in PAN + ZOOM:
            text = rf.BFACW_OT_reframe.description(None, SimpleNamespace(action=action))
            self.assertIn(rr.KEY_NOTE + " " + rr.STEP_NOTE, text, action)
        self.assertEqual(rf.BFACW_OT_reframe.description(None, SimpleNamespace(action="RIGHT")),
                         "Pan the frame right (Offset X up). Auto Keying on: keys this frame; off: moves the whole keyed "
                         "framing. Shift: finer, Ctrl: coarser."
                         "\nWorks without the agent started.")

    def test_the_other_tooltips_do_not(self):
        for action in ("CROP", "BLUR_FILL", "RESET_FRAMING"):
            text = rf.BFACW_OT_reframe.description(None, SimpleNamespace(action=action))
            self.assertNotIn("Shift", text, action)


class TestPanels(unittest.TestCase):

    def test_pan_and_zoom_are_their_own_panel_and_reframe_keeps_the_rest(self):
        pan = [e.id for e in E.rows("pan") if e is not E.SEPARATOR]
        self.assertEqual(pan, ["move_left", "move_right", "move_up", "move_down", "move_zoom_in", "move_zoom_out"])
        rest = {e.id for e in E.rows("panel", "running") if e is not E.SEPARATOR}
        self.assertFalse(rest & set(pan))
        self.assertTrue({"full", "full_blur", "full_tracked", "split_half", "swap", "reset"} <= rest)
        self.assertNotIn("Pan and Zoom", [title for title, _g in E.SECTIONS])

    def test_every_entry_is_drawn_once_per_place_and_the_menu_has_them_all(self):
        every = {e.id for e in E.ENTRIES}
        panels = {e.id for place in ("pan", "panel") for e in E.rows(place, "running") if e is not E.SEPARATOR}
        menus = {e.id for place in ("reframe", "layout") for e in E.rows(place, "running") if e is not E.SEPARATOR}
        self.assertEqual(panels | {"zoom_to"}, every)
        self.assertEqual(menus, every)

    def test_the_panel_sits_right_above_reframe(self):
        self.assertLess(places.SHELF_ORDER["pan_zoom"], places.SHELF_ORDER["reframe"])
        self.assertLess(places.SHELF_ORDER["video"], places.SHELF_ORDER["pan_zoom"])
        self.assertLess(places.TOOL_ORDER["pan_zoom"], places.TOOL_ORDER["reframe"])
        self.assertEqual(sorted(places.SHELF_ORDER.values()), sorted(set(places.SHELF_ORDER.values())))

    def test_the_menu_keeps_the_order_it_had(self):
        # the menu is the two panels' entries in the order of the list, the layouts left out, Zoom To in; not a literal list
        # (another entry may be added to the list later)
        menu = [e.id for e in E.rows("reframe", "x") if e is not E.SEPARATOR]
        panels = [e.id for place in ("pan", "panel") for e in E.rows(place, "x") if e is not E.SEPARATOR]
        listed = [e.id for e in E.ENTRIES]
        self.assertEqual([i for i in listed if i in menu], menu)
        self.assertEqual([i for i in menu if i != "zoom_to"], [i for i in listed if i in panels and i in menu])
        self.assertEqual(menu[:6], [e.id for e in E.rows("pan") if e is not E.SEPARATOR])


def _clicker(scene):
    """A click on a button: a new operator, ``invoke`` with the keys, the real ``execute`` on *scene*."""
    def click(action, event, step=None):
        op = _Op(action, step)
        op.execute = lambda ctx: rf.BFACW_OT_reframe.execute(op, ctx)
        with mock.patch.object(rf, "sequencer_scene", lambda _c: scene):
            rf.BFACW_OT_reframe.invoke(op, None, event)
        return op
    return click


class TestValuesOnAPlainStrip(unittest.TestCase):
    """What the strip shows after Shift, plain and Ctrl clicks in a row (values, not only the report text)."""

    def setUp(self):
        R._fake_modifier_api(self)
        self.scene = R._Scene()
        self.strip = self.scene.add("clip", (1920, 1080))
        self.scene.tool_settings = SimpleNamespace(use_keyframe_insert_auto=False)
        rf.reframe_strip(self.scene, self.strip, "CROP")
        self.strip.select = True
        self.scene.sequence_editor = SimpleNamespace(strips_all=_Strips([self.strip]), active_strip=self.strip)
        self.click = _clicker(self.scene)

    def framing(self):
        return rf.plain_framing_of(self.scene, self.strip)

    def test_a_pan_moves_by_the_small_the_usual_and_the_large_step_in_a_row(self):
        seen = []
        for event in (_event(shift=True), _event(), _event(ctrl=True)):
            before = self.framing()["Offset X"]
            self.click("RIGHT", event)
            seen.append(self.framing()["Offset X"] - before)
        for got, want in zip(seen, (0.025, 0.1, 0.4)):
            self.assertAlmostEqual(got, want, 4)
        self.assertAlmostEqual(self.framing()["Offset X"], 0.525, 4)

    def test_a_zoom_multiplies_by_the_small_the_usual_and_the_large_factor_in_a_row(self):
        for event, factor in ((_event(shift=True), 1.025), (_event(), 1.1), (_event(ctrl=True), 1.4)):
            before = self.framing()["Zoom"]
            self.click("ZOOM_IN", event)
            self.assertAlmostEqual(self.framing()["Zoom"] / before, factor, 4)

    def test_the_vertical_pan_and_zoom_out_follow_the_same_steps(self):
        self.click("UP", _event(ctrl=True))
        self.assertAlmostEqual(self.framing()["Offset Y"], 0.4, 4)
        self.click("DOWN", _event(shift=True))
        self.assertAlmostEqual(self.framing()["Offset Y"], 0.375, 4)
        self.click("ZOOM_IN", _event(ctrl=True))
        self.click("ZOOM_OUT", _event(ctrl=True))
        self.assertAlmostEqual(self.framing()["Zoom"], 1.0, 4)


class TestRedoPanel(unittest.TestCase):
    """The word on the report belongs to the click, not to what the redo panel makes of it afterwards."""

    def setUp(self):
        R._fake_modifier_api(self)
        self.scene = R._Scene()
        self.strip = self.scene.add("clip", (1920, 1080))
        self.scene.tool_settings = SimpleNamespace(use_keyframe_insert_auto=False)
        rf.reframe_strip(self.scene, self.strip, "CROP")
        self.strip.select = True
        self.scene.sequence_editor = SimpleNamespace(strips_all=_Strips([self.strip]), active_strip=self.strip)
        self.click = _clicker(self.scene)

    def rerun(self, op, **changes):
        for name, value in changes.items():
            setattr(op, name, value)
        with mock.patch.object(rf, "sequencer_scene", lambda _c: self.scene):
            rf.BFACW_OT_reframe.execute(op, None)
        return op.reports[-1][1]

    def test_the_click_says_its_step_and_a_rerun_with_the_same_step_still_does(self):
        op = self.click("RIGHT", _event(shift=True))
        self.assertTrue(op.reports[-1][1].startswith("Pan Right (small step):"))
        self.assertTrue(self.rerun(op).startswith("Pan Right (small step):"))

    def test_a_changed_step_in_the_redo_panel_drops_the_word(self):
        op = self.click("RIGHT", _event(ctrl=True))
        self.assertTrue(self.rerun(op, step=0.3).startswith("Pan Right:"))

    def test_a_changed_action_in_the_redo_panel_drops_the_word(self):
        op = self.click("LEFT", _event(shift=True))
        self.assertTrue(self.rerun(op, action="CROP").startswith("Centre Crop:"))


class TestValuesOnAPart(unittest.TestCase):

    def setUp(self):
        self.backend = KeyedStand()
        self.strips = Level(_edit(1))
        _apply(self.strips, "split_half", ["clip"], self.backend)
        self.top = self.strips[0]
        self.bottom = next(s for s in self.strips if s.name == "clip (bottom)")
        patcher = mock.patch.dict(sys.modules, {R._PKG + ".reframe_layouts": _fake_layouts(self.backend, self.strips)})
        patcher.start()
        self.addCleanup(patcher.stop)
        for s in self.strips:
            s.select = s is self.top
        scene = SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=self.strips, active_strip=self.top),
                                frame_current=1, tool_settings=SimpleNamespace(use_keyframe_insert_auto=False))
        self.click = _clicker(scene)

    def inside(self):
        return ra.inside_of(None, self.top, self.backend)

    def test_a_pan_moves_by_the_small_the_usual_and_the_large_step_in_a_row(self):
        for event, want in ((_event(shift=True), 0.025), (_event(), 0.125), (_event(ctrl=True), 0.525)):
            self.click("RIGHT", event)
            self.assertAlmostEqual(self.inside()["x"], want, 3)
        self.assertAlmostEqual(ra.inside_of(None, self.bottom, self.backend)["x"], 0.0, 3)

    def test_a_zoom_multiplies_by_the_small_the_usual_and_the_large_factor_in_a_row(self):
        zoom = 1.0
        for event, factor in ((_event(shift=True), 1.025), (_event(), 1.1), (_event(ctrl=True), 1.4)):
            zoom *= factor
            self.click("ZOOM_IN", event)
            self.assertAlmostEqual(self.inside()["zoom"], zoom, 3)

    def test_large_zooms_from_2_reach_the_cap_of_4_and_the_report_says_so(self):
        ra.set_inside(None, self.strips, ["clip"], self.backend, zoom=2.0)
        said = []
        for _ in range(4):
            said.append(self.click("ZOOM_IN", _event(ctrl=True)).reports[-1][1])
        self.assertAlmostEqual(self.inside()["zoom"], 4.0, 3)         # 2.8, 3.92, then the cap
        self.assertTrue(all("largest" not in text for text in said[:3]), said)
        self.assertTrue(said[3].endswith("already at the largest zoom"), said[3])

    def test_zoom_out_at_the_smallest_zoom_says_so(self):
        text = self.click("ZOOM_OUT", _event()).reports[-1][1]
        self.assertIn("already at the smallest zoom", text)


class TestLimitsOnAPlainStrip(PlainCase):
    """Limits said out loud: a pan stops at the edge of the room, a zoom at 1 and 10."""

    def apply(self, action, step, auto=False, frame=None):
        if frame is not None:
            _goto(self.scene, self.strip, frame)
        notes = []
        rf.apply_reframe(self.scene, self.strip, action, step, auto, self.keyed, notes)
        _goto(self.scene, self.strip, self.scene.frame_current)
        return notes

    def keyed_near_the_edge(self):
        self.do("RIGHT", 1, times=9)                 # a key at 0.9 on frame 1
        self.do("LEFT", 60, times=9)                 # and a key at 0.0 on frame 60
        self.assertEqual([f for f, _v in _pts(self.scene, self.strip, "offset_x")], [1, 60])

    def test_a_large_pan_stops_each_key_at_its_own_edge_and_counts_them(self):
        self.keyed_near_the_edge()
        self.assertIn("1 key stopped at the edge", self.apply("RIGHT", 0.4))          # 0.9 + 0.4 > 1; 0.0 + 0.4 is fine
        self.assertIn("1 key stopped at the edge", self.apply("RIGHT", 0.4))          # 1.0 stays; 0.4 + 0.4 is fine
        self.assertIn("2 keys stopped at the edge", self.apply("RIGHT", 0.4))         # 1.0 and 1.2: both
        self.assertAlmostEqual(_framing_at(self.scene, self.strip, 60)["Offset X"], 1.0, 2)

    def test_a_pan_that_stops_nothing_says_nothing_of_edges(self):
        self.keyed_near_the_edge()
        self.assertEqual([n for n in self.apply("LEFT", 0.1) if "edge" in n], [])

    def test_the_largest_zoom(self):
        for _ in range(4):
            self.assertEqual([n for n in self.apply("ZOOM_IN", 1.0) if "zoom" in n], [])     # 2, 4, 8, 10
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Zoom"], 10.0, 3)
        self.assertIn("already at the largest zoom", self.apply("ZOOM_IN", 1.0))

    def test_the_smallest_zoom(self):
        self.assertIn("already at the smallest zoom", self.apply("ZOOM_OUT", 0.1))
        self.assertEqual([n for n in self.apply("ZOOM_IN", 0.1) if "zoom" in n], [])

    def test_the_limits_of_a_keyed_strip_with_auto_keying_on_and_off(self):
        self.keyed_near_the_edge()
        self.assertIn("already at the smallest zoom", self.apply("ZOOM_OUT", 0.1, auto=True, frame=30))
        self.assertIn("already at the smallest zoom", self.apply("ZOOM_OUT", 0.1))          # every key at 1: none changes
        for _ in range(4):
            self.apply("ZOOM_IN", 1.0)
        self.assertIn("already at the largest zoom", self.apply("ZOOM_IN", 1.0))
        self.assertIn("already at the largest zoom", self.apply("ZOOM_IN", 1.0, auto=True))


class TestLimitsOnAModifier(unittest.TestCase):
    setUp = TestModifier.setUp
    do = TestModifier.do

    def test_a_keyed_input_counts_the_keys_a_large_pan_stops(self):
        self.items["Offset X"].fc.keyframe_points.extend([R._KP(1, 0.9), R._KP(90, 0.0)])
        self.notes.clear()
        rf.apply_reframe(self.scene, self.strip, "RIGHT", 0.4, False, self.keyed, self.notes)
        self.assertIn("1 key stopped at the edge", self.notes)

    def test_the_zoom_limits_of_the_modifier(self):
        self.items["Zoom"].value = self.mod.inputs["Zoom"] = 10.0
        self.do("ZOOM_IN", False)
        self.assertIn("already at the largest zoom", self.notes)
        self.notes.clear()
        self.items["Zoom"].value = self.mod.inputs["Zoom"] = 0.1
        self.do("ZOOM_OUT", False)
        self.assertIn("already at the smallest zoom", self.notes)


if __name__ == "__main__":
    unittest.main()
