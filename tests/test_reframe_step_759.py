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

    python -m unittest tests.test_reframe_step_759 -v
"""

__all__ = ()

import unittest
from types import SimpleNamespace
from unittest import mock

import test_reframe_plain_632 as R
from tests.test_reframe_layouts import _import
from tests.test_reframe_auto_key_745 import _Strips

rr = _import("wand.reframe_rule")
E = _import("wand.reframe_entries")
places = _import("wand.panel_places")
rf = R.rf
PAN = ("LEFT", "RIGHT", "UP", "DOWN")
ZOOM = ("ZOOM_IN", "ZOOM_OUT")


def _event(shift=False, ctrl=False):
    return SimpleNamespace(shift=shift, ctrl=ctrl, alt=False)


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
        text = (R._ADDON / "reframe.py").read_text(encoding="utf-8") if hasattr(R, "_ADDON") else             (__import__("pathlib").Path(rf.__file__)).read_text(encoding="utf-8")
        body = text[text.index("class BFACW_OT_reframe(Operator)"):text.index("class BFACW_OT_reframe_follow_subject")]
        self.assertIn("self.properties.is_property_set(", body)
        self.assertNotIn("self.is_property_set(", body)
        # Blender keeps the last value of a property and reports it as set on the next click (seen in Bforartists 5.2.3:
        # the first plain click made Shift and Ctrl do nothing): the step must not be remembered
        step_line = next(line for line in body.splitlines() if line.strip().startswith("step: FloatProperty"))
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
        self.assertEqual(rr.STEP_NOTE, "Shift: small step. Ctrl: large step.")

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
        self.assertEqual([e.id for e in E.rows("reframe", "x") if e is not E.SEPARATOR],
                         ["move_left", "move_right", "move_up", "move_down", "move_zoom_in", "move_zoom_out",
                          "full", "full_blur", "zoom_to", "full_tracked", "follow_stop", "reset"])


if __name__ == "__main__":
    unittest.main()
