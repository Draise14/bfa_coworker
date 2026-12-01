# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The Range choice of the video tools (#750): Selected Strips, Scene Frame Range, Whole Edit.

1. ``wand/scope.py`` (bpy-free): the words, each choice, the preview range on and off, nothing selected, strips partly
   inside the range and outside it, the line every dialog shows, what is remembered, the chat tools' argument.
2. Level Voice: the volume curve of a levelling that covers part of a sound keeps what plays outside as it was (edge keys,
   an earlier levelling outside stays), the old ``SELECTED`` / ``EDIT`` values and the dialog's choice.
3. Remove Silences and Auto Captions: the sound is read only inside the range, cuts and captions are made only inside
   it, the polls allow nothing selected, the chat tools take the argument.
4. Edit Transcript: the document covers the strips the choice stands for, the tools take the argument.

Run with::

    python -m unittest discover -s tests -p "test_range_choice_750.py" -v
"""

__all__ = ()

import importlib
import json
import math
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import test_level_voice_697 as T
import test_wand_remove_silences as W

SC = W._import("wand.scope")
LV = T.LV
LP = T.LP
SEQ = T.SEQ
_ROOT = Path(__file__).resolve().parents[1]
_TOOLS = _ROOT / "mcp" / "blmcp" / "tools"


def _strip(name, left, right, select=False, kind="SOUND"):
    return types.SimpleNamespace(name=name, type=kind, left_handle=left, right_handle=right, select=select,
                                 channel=1, content_start=float(left), sound_offset=0.0, lock=False,
                                 sound=types.SimpleNamespace(name=name, filepath="", library=None), connections=[])


def _scene(first=1, last=250, preview=None):
    scene = types.SimpleNamespace(frame_start=first, frame_end=last, use_preview_range=preview is not None,
                                  frame_preview_start=preview[0] if preview else 0,
                                  frame_preview_end=preview[1] if preview else 0,
                                  render=types.SimpleNamespace(fps=30, fps_base=1.0), name="Scene")
    return scene


def _sound(strip):
    return strip.type == "SOUND"


class TestWords(unittest.TestCase):

    def test_one_set_of_words_in_one_order(self):
        self.assertEqual([i[1] for i in SC.ITEMS], ["Selected Strips", "Scene Frame Range", "Whole Edit"])
        self.assertEqual([i[0] for i in SC.ITEMS], ["SELECTED", "SCENE", "EDIT"])
        self.assertEqual([i[4] for i in SC.ITEMS], [0, 1, 2])

    def test_every_tool_uses_them(self):
        self.assertEqual(sys.modules[W._PKG + ".wand.scope"].ITEMS, SC.ITEMS)
        for name in ("level_voice_ops.py", "captions_ops.py", "transcript_edit_ops.py", "wand/sequencer.py"):
            text = (_ROOT / "addon" / "bfa_coworker" / name).read_text(encoding="utf-8")
            self.assertIn("_scope.items(", text.replace("tuple(_scope.items(", "_scope.items("), name)
        # Level Voice's dialog keeps its names: stored files and callers say SELECTED and EDIT
        ops = (_ROOT / "addon" / "bfa_coworker" / "level_voice_ops.py").read_text(encoding="utf-8")
        self.assertIn("SCOPES = tuple(_scope.items())", ops)

    def test_the_names_a_script_or_a_tool_may_use(self):
        for value, want in (("selected", "SELECTED"), ("SELECTED", "SELECTED"), ("Selected Strips", "SELECTED"),
                            ("scene_range", "SCENE"), ("Scene Frame Range", "SCENE"), ("SCENE", "SCENE"),
                            ("whole_edit", "EDIT"), ("Whole Edit", "EDIT"), ("EDIT", "EDIT"), ("whole-edit", "EDIT")):
            self.assertEqual(SC.normal(value), want, value)
        for value in (None, "", "everything", 3):
            self.assertIsNone(SC.normal(value))

    def test_the_tools_argument(self):
        self.assertEqual(SC.choice_for_tool(None), (None, ""))
        self.assertEqual(SC.choice_for_tool(""), (None, ""))
        self.assertEqual(SC.choice_for_tool("scene_range"), ("SCENE", ""))
        choice, problem = SC.choice_for_tool("sideways")
        self.assertIsNone(choice)
        self.assertIn("whole_edit", problem)
        self.assertEqual(SC.TOOL_VALUES, ("selected", "scene_range", "whole_edit"))


class TestFrames(unittest.TestCase):

    def test_the_scenes_frame_range(self):
        self.assertEqual(SC.frame_range(_scene(10, 99)), (10, 100, False))

    def test_the_preview_range_when_it_is_on(self):
        self.assertEqual(SC.frame_range(_scene(1, 250, preview=(40, 79))), (40, 80, True))

    def test_clock(self):
        self.assertEqual((SC.clock(0), SC.clock(35), SC.clock(160.4), SC.clock(3723)), ("0:00", "0:35", "2:40", "1:02:03"))


class TestPick(unittest.TestCase):

    def setUp(self):
        self.a = _strip("a", 1, 300, select=True)
        self.b = _strip("b", 301, 600)
        self.c = _strip("c", 601, 900)
        self.title = _strip("t", 1, 900, select=True, kind="TEXT")
        self.every = [self.a, self.b, self.c, self.title]

    def names(self, got):
        return [s.name for s in got.strips]

    def test_selected_strips(self):
        got = SC.pick("SELECTED", self.every, _scene(), _sound)
        self.assertEqual((self.names(got), got.span, got.scope), (["a"], None, "SELECTED"))

    def test_selected_with_nothing_selected_is_nothing(self):
        self.a.select = False
        self.assertEqual(self.names(SC.pick("SELECTED", self.every, _scene(), _sound)), [])

    def test_whole_edit_needs_no_selection_and_takes_every_fitting_strip(self):
        self.a.select = self.title.select = False
        got = SC.pick("EDIT", self.every, _scene(), _sound)
        self.assertEqual((self.names(got), got.span), (["a", "b", "c"], None))

    def test_scene_frame_range_takes_the_selected_strips_that_are_inside(self):
        got = SC.pick("SCENE", self.every, _scene(100, 400), _sound)
        self.assertEqual((self.names(got), got.span, got.scope), (["a"], (100, 401), "SCENE"))

    def test_scene_frame_range_with_nothing_selected_takes_every_strip_inside_it(self):
        self.a.select = self.title.select = False
        got = SC.pick("SCENE", self.every, _scene(250, 650), _sound)
        self.assertEqual((self.names(got), got.span), (["a", "b", "c"], (250, 651)))

    def test_strips_partly_inside_are_in_and_strips_outside_are_out(self):
        self.a.select = False
        got = SC.pick("SCENE", self.every, _scene(299, 301), _sound)          # frames 299 (the last of a) to 301 (the first of b)
        self.assertEqual(self.names(got), ["a", "b"])
        got = SC.pick("SCENE", self.every, _scene(1000, 2000), _sound)
        self.assertEqual(self.names(got), [])

    def test_a_strip_ending_at_the_first_frame_is_outside(self):
        edge = _strip("e", 1, 100)                         # its last frame is 99
        self.assertEqual([s.name for s in SC.overlapping([edge], (100, 200))], [])
        self.assertEqual([s.name for s in SC.overlapping([edge], (99, 200))], ["e"])

    def test_the_preview_range_wins_while_it_is_on(self):
        self.a.select = False
        scene = _scene(1, 900, preview=(650, 700))
        got = SC.pick("SCENE", self.every, scene, _sound)
        self.assertEqual((self.names(got), got.span), (["c"], (650, 701)))
        scene.use_preview_range = False
        self.assertEqual(SC.pick("SCENE", self.every, scene, _sound).span, (1, 901))

    def test_named_strips_take_the_place_of_the_selection_and_of_the_whole_edit(self):
        got = SC.pick("EDIT", self.every, _scene(), _sound, named=[self.c])
        self.assertEqual(self.names(got), ["c"])
        got = SC.pick("SCENE", self.every, _scene(1, 100), _sound, named=[self.b, self.a])
        self.assertEqual((self.names(got), got.span), (["a"], (1, 101)))

    def test_the_default_follows_the_selection(self):
        self.assertEqual(SC.default(self.every, _sound), "SELECTED")
        self.a.select = False
        self.assertEqual(SC.default(self.every, _sound), "EDIT")       # only the title is selected, and it is no sound
        self.assertEqual(SC.pick(None, self.every, _scene(), _sound).scope, "EDIT")


class TestLine(unittest.TestCase):

    def test_selected(self):
        strips = [_strip("a", 1, 301), _strip("b", 301, 901)]
        self.assertEqual(SC.covers_line("SELECTED", strips, None, 30.0), "Selected Strips: 2 strips, 0:30 long")

    def test_a_movie_and_its_sound_are_one_stretch_of_the_edit(self):
        strips = [_strip("m", 1, 901, kind="MOVIE"), _strip("m audio", 1, 901)]
        self.assertEqual(SC.covers_line("SELECTED", strips, None, 30.0), "Selected Strips: 2 strips, 0:30 long")
        strips = [_strip("a", 1, 301), _strip("b", 201, 601), _strip("c", 1000, 1100)]
        self.assertEqual(SC.covers_line("EDIT", strips, None, 30.0), "Whole Edit: 3 strips, 0:23 long")

    def test_whole_edit_and_one_strip(self):
        self.assertEqual(SC.covers_line("EDIT", [_strip("a", 1, 301)], None, 30.0), "Whole Edit: 1 strip, 0:10 long")

    def test_scene_frame_range_says_the_frames_and_the_time(self):
        strips = [_strip("a", 1, 3000)]
        line = SC.covers_line("SCENE", strips, (300, 1351), 30.0)
        self.assertEqual(line, "Scene Frame Range 0:10 to 0:45 (frames 300 to 1,350): 1 strip, 0:35 long")

    def test_the_preview_range_is_named(self):
        line = SC.covers_line("SCENE", [_strip("a", 1, 3000)], (300, 1351), 30.0, preview=True)
        self.assertIn("the preview range", line)

    def test_a_strip_is_counted_only_inside_the_range(self):
        strips = [_strip("a", 1, 301), _strip("b", 301, 601)]
        line = SC.covers_line("SCENE", strips, (251, 351), 30.0)
        self.assertTrue(line.endswith(": 2 strips, 0:03 long"), line)          # 50 + 50 frames

    def test_nothing(self):
        self.assertEqual(SC.covers_line("SELECTED", [], None, 30.0), "Selected Strips: no strip to work on")


class TestWrap(unittest.TestCase):

    def test_a_short_line_stays_whole(self):
        self.assertEqual(SC.wrap("Whole Edit: 14 strips, 2:13 long", 46), ["Whole Edit: 14 strips, 2:13 long"])

    def test_a_long_line_is_cut_where_the_words_are(self):
        line = "Scene Frame Range 1:00 to 2:00 (frames 1,801 to 3,600): 26 strips, 1:00 long"
        rows = SC.wrap(line, 46)
        self.assertEqual(rows, ["Scene Frame Range 1:00 to 2:00", "(frames 1,801 to 3,600): 26 strips, 1:00 long"])
        self.assertTrue(all(len(r) <= 46 for r in rows))
        self.assertEqual(SC.wrap(line, 56), ["Scene Frame Range 1:00 to 2:00 (frames 1,801 to 3,600):", "26 strips, 1:00 long"])


class TestRemembered(unittest.TestCase):

    def test_only_scene_frame_range_is_kept(self):
        self.assertEqual(SC.with_range({"a": 1}, "SCENE"), {"a": 1, "range": "SCENE"})
        self.assertEqual(SC.with_range({"a": 1}, "SELECTED"), {"a": 1})
        self.assertEqual(SC.with_range({"a": 1, "range": "SCENE"}, "EDIT"), {"a": 1})
        self.assertEqual(SC.remembered({"range": "SCENE"}), "SCENE")
        self.assertIsNone(SC.remembered({}))
        self.assertIsNone(SC.remembered({"range": "EDIT"}))
        self.assertIsNone(SC.remembered(None))


# -- Level Voice -------------------------------------------------------------------------------------------

class TestEdgeKeys(unittest.TestCase):

    def test_a_range_cut_at_the_start_ramps_from_the_old_level_to_the_first_sentence(self):
        keys = [(2.0, 6.0), (5.0, 6.0)]
        out = LV.edge_keys(keys, 0.0, None)
        self.assertEqual(out[0], (0.0, 0.0))
        self.assertEqual(out[-1], (5.0, 6.0))
        ramp_end = [k for k in out if k[1] == 6.0][0][0]
        self.assertAlmostEqual(ramp_end, 2.0 - LP.RAMP_OFFSET_S)
        self.assertTrue(all(a[0] <= b[0] for a, b in zip(out, out[1:])))

    def test_a_range_cut_at_the_end_comes_back_to_the_old_level(self):
        out = LV.edge_keys([(0.5, 4.0), (3.0, 4.0)], None, 10.0, end_db=-2.0)
        self.assertEqual(out[0], (0.5, 4.0))
        self.assertEqual(out[-1], (10.0, -2.0))
        self.assertEqual([k for k in out if k[1] == -2.0][0][0] > 3.0, True)

    def test_a_ramp_never_starts_before_the_range_or_ends_after_it(self):
        out = LV.edge_keys([(0.05, 8.0), (0.1, 8.0)], 0.0, 0.2)
        self.assertTrue(all(0.0 <= t <= 0.2 for t, _g in out))
        self.assertTrue(all(a[0] <= b[0] for a, b in zip(out, out[1:])))

    def test_no_keys_no_edges(self):
        self.assertEqual(LV.edge_keys([], 0.0, 5.0), [])

    def test_value_at(self):
        pts = [(10.0, 1.0), (20.0, 2.0)]
        self.assertEqual(LV.value_at(pts, 5.0, 9.0), 1.0)
        self.assertEqual(LV.value_at(pts, 15.0, 9.0), 1.5)
        self.assertEqual(LV.value_at(pts, 25.0, 9.0), 2.0)
        self.assertEqual(LV.value_at([], 5.0, 9.0), 9.0)


class TestApplyInsideARange(unittest.TestCase):
    """A strip of 3000 frames at 30 fps (100 s); the range is frames 1001 to 2000 (33.3 s to 66.6 s)."""

    def setUp(self):
        self.scene = T.Scene()
        self.strip = T.Strip(self.scene, "voice", volume=0.5)

    def _item(self, kind="free", edges=(True, True), volume=0.5):
        item = T._item(self.strip, None, volume=volume, frame0=1001.0)
        item.update(kind=kind, span=(1001, 2001), edges=edges)
        return item

    def _points(self):
        return [tuple(k.co) for k in T._curve(self.scene, self.strip).keyframe_points]

    def test_outside_the_range_the_volume_is_the_strips_own(self):
        keys = [(2.0, 6.0), (6.0, 6.0), (6.3, -3.0), (9.0, -3.0)]
        out = LV.apply(self.scene, [(self._item(), T._plan(keys))])
        self.assertEqual(out["levelled"], ["voice"])
        pts = self._points()
        self.assertEqual(pts[0], (1001.0, 0.5))                      # the strip's own volume at the first frame
        self.assertAlmostEqual(pts[-1][1], 0.5)                      # and at the last
        self.assertEqual(pts[-1][0], 2001.0)
        self.assertTrue(all(1001.0 <= f <= 2001.0 for f, _v in pts))
        loud = max(v for _f, v in pts)
        self.assertAlmostEqual(loud, 0.5 * 10 ** (6.0 / 20), places=5)

    def test_the_curve_inside_the_range_is_the_levelling(self):
        keys = [(2.0, 6.0), (6.0, 6.0)]
        LV.apply(self.scene, [(self._item(), T._plan(keys))])
        values = {round(f): v for f, v in self._points()}
        self.assertAlmostEqual(values[1001 + 60], 0.5 * 10 ** (6.0 / 20), places=5)
        self.assertAlmostEqual(values[1001 + 180], 0.5 * 10 ** (6.0 / 20), places=5)

    def test_a_range_that_starts_inside_the_strip_leaves_its_end_alone_when_the_sound_ends_in_it(self):
        keys = [(1.0, 4.0), (5.0, 4.0)]
        LV.apply(self.scene, [(self._item(edges=(True, False)), T._plan(keys))])
        pts = self._points()
        self.assertEqual(pts[0], (1001.0, 0.5))
        self.assertAlmostEqual(pts[-1][1], 0.5 * 10 ** (4.0 / 20), places=5)       # held to the strip's end

    def test_an_earlier_levelling_outside_the_range_stays(self):
        whole = T._item(self.strip, None, volume=0.5, frame0=1.0)
        whole.update(kind="free", span=(1, 3001), edges=(False, False))
        LV.apply(self.scene, [(whole, T._plan([(1.0, 3.0), (90.0, 3.0), (90.3, -4.0), (99.0, -4.0)]))])
        before = self._points()
        item = self._item(kind="ours", volume=0.5)
        LV.apply(self.scene, [(item, T._plan([(2.0, 8.0), (6.0, 8.0)]))])
        after = self._points()
        old_outside_left = [p for p in before if p[0] < 1001.0]
        old_outside_right = [p for p in before if p[0] > 2001.0]
        self.assertEqual([p for p in after if p[0] < 1001.0], old_outside_left)
        self.assertEqual([p for p in after if p[0] > 2001.0], old_outside_right)
        # at the left edge the volume is the one the earlier levelling had there
        want = LV.value_at(before, 1001.0, 0.5)
        self.assertAlmostEqual(dict(after)[1001.0], want, places=3)
        self.assertEqual(LV.state(self.scene, self.strip)[0], "ours")          # one curve, tagged, Remove Levelling works
        self.assertEqual(len(self.scene.bag.fcurves), 1)

    def test_a_range_with_nothing_to_change_over_an_earlier_levelling_flattens_it_there(self):
        whole = T._item(self.strip, None, volume=0.5, frame0=1.0)
        whole.update(kind="free", span=(1, 3001), edges=(False, False))
        LV.apply(self.scene, [(whole, T._plan([(1.0, 6.0), (99.0, 6.0)]))])
        LV.apply(self.scene, [(self._item(kind="ours"), T._plan([]))])
        pts = self._points()
        for frame in (1100.0, 1500.0, 1900.0):
            self.assertAlmostEqual(LV.value_at(pts, frame, 0.5), 0.5, places=6)       # back to the strip's own volume
        self.assertAlmostEqual(LV.value_at(pts, 900.0, 0.5), 0.5 * 10 ** (6.0 / 20), places=5)     # and outside: as it was

    def test_a_plan_with_no_keys_and_no_earlier_levelling_changes_nothing(self):
        out = LV.apply(self.scene, [(self._item(), T._plan([]))])
        self.assertEqual((out["levelled"], out["unchanged"]), ([], ["voice"]))
        self.assertEqual(self.scene.bag.fcurves, [])

    def test_a_whole_strip_run_is_as_before(self):
        item = T._item(self.strip, None, volume=0.5, frame0=1.0)
        LV.apply(self.scene, [(item, T._plan(T.KEYS))])
        self.assertEqual(len(self._points()), 5)


class TestLevelPrepareInsideARange(unittest.TestCase):

    def test_prepare_reads_only_the_range_and_marks_the_cut_edges(self):
        scene = T.Scene()
        strip = T.Strip(scene, "voice", left=1, right=3001)
        info = {"sound": strip, "name": "voice", "env": [0.1] * 1000, "peaks": [0.2] * 1000, "peaks_sum": None,
                "t0": 33.3, "t1": 43.3, "offset": 0.0, "content_start": 1.0, "fps": 30.0, "left": 1000, "right": 1300,
                "free": (1, 3001), "gaps": [], "mix_db": 0.0}
        with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])) as analyse:
            prepared = LV.prepare(scene, [strip], None, False, sentences=[], limit=(1000, 1300))
        self.assertEqual(analyse.call_args.kwargs["limit"], (1000, 1300))
        item = prepared.items[0]
        self.assertEqual((item["edges"], item["span"]), ((True, True), (1000, 1300)))

    def test_a_whole_strip_prepare_has_no_edges(self):
        scene = T.Scene()
        strip = T.Strip(scene, "voice")
        info = {"sound": strip, "name": "voice", "env": [0.1] * 100, "peaks": [0.2] * 100, "peaks_sum": None,
                "t0": 0.0, "t1": 1.0, "offset": 0.0, "content_start": 1.0, "fps": 30.0, "left": 1, "right": 3001,
                "gaps": [], "mix_db": 0.0}
        with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])) as analyse:
            prepared = LV.prepare(scene, [strip], None, False, sentences=[])
        self.assertNotIn("limit", analyse.call_args.kwargs)
        self.assertEqual(prepared.items[0]["edges"], (False, False))


# -- the sequencer: reading and cutting inside the range ---------------------------------------------------

def _editor(strips):
    return types.SimpleNamespace(strips=strips, meta_stack=[], channels=None)


class TestShownAndRead(unittest.TestCase):

    def test_shown_is_cut_down_to_the_limit(self):
        scene, strip = _scene(), _strip("a", 100, 900)
        self.assertEqual(SEQ._shown(scene, strip), (100, 900))
        self.assertEqual(SEQ._shown(scene, strip, (300, 500)), (300, 500))
        self.assertEqual(SEQ._shown(scene, strip, (0, 200)), (100, 200))
        left, right = SEQ._shown(scene, strip, (1000, 2000))
        self.assertGreaterEqual(left, right - 0)               # outside: empty

    def test_the_sound_read_is_the_part_inside_the_range(self):
        scene, strip = _scene(), _strip("a", 1, 5401)                     # three minutes at 30 fps
        scene.sequence_editor = _editor([strip])
        factory = object()
        with mock.patch.object(SEQ, "_source", return_value=(("k",), factory)), \
                mock.patch.object(SEQ, "_retimed", return_value=False):
            whole = SEQ._read_jobs(scene, [strip])[0][0]
            part = SEQ._read_jobs(scene, [strip], (1801, 3601))[0][0]
        self.assertAlmostEqual(whole[4] - whole[3], 180.0, places=1)
        self.assertAlmostEqual(part[4] - part[3], 60.0, places=1)          # the middle minute
        self.assertAlmostEqual(part[3], 60.0, places=1)
        self.assertNotEqual(whole[1], part[1])                              # another cache key: the part is not "the whole read"

    def test_a_sound_outside_the_range_is_not_read(self):
        scene, strip = _scene(), _strip("a", 1, 301)
        with mock.patch.object(SEQ, "_source", return_value=(("k",), object())), mock.patch.object(SEQ, "_retimed", return_value=False):
            plans, problems, _blocked, _retimed = SEQ._read_jobs(scene, [strip], (1000, 2000))
        self.assertEqual(plans, [])
        self.assertIn("outside the frame range", problems[0])


class TestRangeSounds(unittest.TestCase):

    def setUp(self):
        self.a = _strip("a", 1, 300, select=True)
        self.b = _strip("b", 301, 600)
        self.c = _strip("c", 601, 900)
        self.scene = _scene(250, 650)
        self.scene.sequence_editor = _editor([self.a, self.b, self.c])

    def names(self, scope, named=None):
        sounds, span, choice = SEQ.range_sounds(self.scene, scope, named)
        return [s.name for s in sounds], span, choice

    def test_selected_strips(self):
        self.assertEqual(self.names("SELECTED"), (["a"], None, "SELECTED"))

    def test_whole_edit_with_nothing_selected(self):
        self.a.select = False
        self.assertEqual(self.names("EDIT"), (["a", "b", "c"], None, "EDIT"))

    def test_scene_frame_range_with_a_selection_and_without(self):
        self.assertEqual(self.names("SCENE"), (["a"], (250, 651), "SCENE"))
        self.a.select = False
        self.assertEqual(self.names("SCENE"), (["a", "b", "c"], (250, 651), "SCENE"))

    def test_the_default_when_no_choice_is_given(self):
        self.assertEqual(self.names(None)[2], "SELECTED")
        self.a.select = False
        self.assertEqual(self.names(None)[2], "EDIT")

    def test_a_scene_with_no_editor_has_no_sounds(self):
        self.scene.sequence_editor = None
        self.assertEqual(self.names("EDIT"), ([], None, "EDIT"))


class TestRemoveSilencesInsideARange(unittest.TestCase):

    def setUp(self):
        self.a = _strip("a", 1, 3001, select=True)
        self.scene = _scene(901, 1800)
        self.scene.sequence_editor = _editor([self.a])

    def _infos(self, limit):
        return [{"sound": self.a, "env": [-10.0] * 10, "t0": 0.0, "t1": 1.0, "fps": 30.0, "content_start": 1.0,
                 "offset": 0.0, "left": limit[0] if limit else 1, "right": limit[1] if limit else 3001, "name": "a",
                 "gaps": []}]

    def test_the_read_is_limited_and_the_cuts_are_kept_inside_the_range(self):
        seen = {}

        def analyse(scene, sounds, context, progress, **kw):
            seen["limit"] = kw.get("limit")
            seen["sounds"] = [s.name for s in sounds]
            return self._infos(kw.get("limit")), [], []
        with mock.patch.object(SEQ, "_analyse", side_effect=analyse), \
                mock.patch.object(SEQ, "_common", return_value=([(100, 200), (1000, 1100), (1900, 2000)], [])), \
                mock.patch.object(SEQ, "apply_cuts", return_value={"status": "ok", "cuts": 1, "seconds_removed": 3.0,
                                                                   "scene_end_changed": False, "captions_dropped": []}) as cuts:
            out = SEQ.remove_silences(self.scene, (-40.0, 0.4, 0.15, 0.1), None, scope="SCENE")
        self.assertEqual(seen["limit"], (901, 1801))
        self.assertEqual(cuts.call_args.args[1], [(1000, 1100)])             # only the cut inside the frames
        self.assertEqual(out["status"], "ok")
        self.assertIn("inside frames 901 to 1,800", out["message"])

    def test_no_scope_is_as_before(self):
        seen = {}

        def analyse(scene, sounds, context, progress, **kw):
            seen["kw"] = kw
            return [], [], []
        with mock.patch.object(SEQ, "_analyse", side_effect=analyse):
            out = SEQ.remove_silences(self.scene, (-40.0, 0.4, 0.15, 0.1), None)
        self.assertEqual(seen["kw"], {})
        self.assertEqual(out["status"], "nothing")

    def test_whole_edit_runs_with_nothing_selected(self):
        self.a.select = False
        with mock.patch.object(SEQ, "_analyse", return_value=([], [], [])) as analyse:
            out = SEQ.remove_silences(self.scene, (-40.0, 0.4, 0.15, 0.1), None, scope="EDIT")
        self.assertEqual([s.name for s in analyse.call_args.args[1]], ["a"])
        self.assertEqual(out["status"], "nothing")
        self.assertIn("Nothing is quiet enough", out["message"])

    def test_nothing_selected_and_no_scope_still_asks_for_a_selection(self):
        self.a.select = False
        out = SEQ.remove_silences(self.scene, (-40.0, 0.4, 0.15, 0.1), None)
        self.assertEqual(out["status"], "nothing")
        self.assertIn("Select", out["message"])

    def test_a_range_with_no_sound_in_it(self):
        self.scene.frame_start, self.scene.frame_end = 5000, 6000
        out = SEQ.remove_silences(self.scene, (-40.0, 0.4, 0.15, 0.1), None, scope="SCENE")
        self.assertEqual(out["status"], "nothing")
        self.assertIn("frame range", out["message"])

    def test_the_tool_takes_the_argument_and_says_when_it_is_wrong(self):
        with mock.patch.object(SEQ, "_tool_scene", return_value=self.scene), mock.patch.object(SEQ, "remove_silences",
                                                                                              return_value={"status": "ok"}) as run,                 mock.patch.object(SEQ.bpy, "context", create=True), mock.patch.object(SEQ, "_push_undo"):
            SEQ.tool_remove_silences(scope="scene_range")
            self.assertEqual(run.call_args.kwargs["scope"], "SCENE")
            SEQ.tool_remove_silences()
            self.assertIsNone(run.call_args.kwargs["scope"])
            bad = SEQ.tool_remove_silences(scope="elsewhere")
        self.assertEqual(bad["status"], "error")

    def test_the_tool_without_a_scope_falls_back_to_every_sound_as_before(self):
        self.a.select = False
        with mock.patch.object(SEQ, "_tool_scene", return_value=self.scene), mock.patch.object(SEQ, "remove_silences",
                                                                                              return_value={"status": "ok"}) as run,                 mock.patch.object(SEQ.bpy, "context", create=True), mock.patch.object(SEQ, "_push_undo"):
            SEQ.tool_remove_silences()
        self.assertEqual(run.call_args.args[2], ["a"])


# -- the dialogs and polls ----------------------------------------------------------------------------------

class TestSequencerDialog(unittest.TestCase):

    def test_the_operator_polls_without_a_selection(self):
        text = (_ROOT / "addon" / "bfa_coworker" / "wand" / "sequencer.py").read_text(encoding="utf-8")
        poll = text[text.index("class COWORKER_OT_sequencer_remove_silences"):]
        poll = poll[poll.index("def poll"):poll.index("def _settings")]
        self.assertNotIn("select", poll)

    def test_the_range_is_not_remembered_across_selection_changes(self):
        text = (_ROOT / "addon" / "bfa_coworker" / "wand" / "sequencer.py").read_text(encoding="utf-8")
        self.assertIn('options={"SKIP_SAVE"}, update=_range_changed', text)
        self.assertIn("_scope.remembered(_RANGE_MEMORY.recall(scene))", text)


class TestLevelVoiceOps(unittest.TestCase):

    def setUp(self):
        import test_level_voice_ops_697 as O
        self.O = O
        self.OPS = O.OPS

    def test_the_old_values_still_work(self):
        self.assertEqual([i[0] for i in self.OPS.SCOPES], ["SELECTED", "SCENE", "EDIT"])
        for old in ("SELECTED", "EDIT"):
            self.assertIn(old, [i[0] for i in self.OPS.SCOPES])

    def test_the_default_follows_the_selection(self):
        scene = _scene()
        a = _strip("a", 1, 300, select=True)
        scene.sequence_editor = _editor([a])
        ctx = types.SimpleNamespace(scene=scene)
        with mock.patch.object(self.OPS, "_scene", return_value=scene):
            self.assertEqual(self.OPS._default_scope(ctx), "SELECTED")
            a.select = False
            self.assertEqual(self.OPS._default_scope(ctx), "EDIT")
            self.assertEqual([s.name for s in self.OPS._sounds(ctx, "EDIT")], ["a"])
            self.assertEqual(self.OPS._sounds(ctx, "SELECTED"), [])
            self.assertEqual(self.OPS._limit(ctx, "EDIT"), None)

    def test_the_scene_frame_range_limits_the_dialogs_read(self):
        scene = _scene(100, 199)
        scene.sequence_editor = _editor([_strip("a", 1, 900, select=True)])
        ctx = types.SimpleNamespace(scene=scene)
        with mock.patch.object(self.OPS, "_scene", return_value=scene):
            self.assertEqual(self.OPS._limit(ctx, "SCENE"), (100, 200))
            line = self.OPS._line(ctx, "SCENE", self.OPS._sounds(ctx, "SCENE"))
        self.assertTrue(line.startswith("Scene Frame Range"), line)
        self.assertIn("1 strip", line)

    def test_scene_frame_range_is_remembered_and_the_other_two_are_not(self):
        op = types.SimpleNamespace(scope="SCENE", target="PODCAST", strength=100.0, max_change=12.0, raise_whole=True,
                                   headroom="STANDARD")
        self.assertEqual(self.OPS._values_of(op)["range"], "SCENE")
        for scope in ("SELECTED", "EDIT"):
            op.scope = scope
            self.assertNotIn("range", self.OPS._values_of(op))

    def test_the_dialog_shows_the_range_and_the_line(self):
        L = self.O.Layout()
        op = self.O.Op()
        self.OPS._STATE.update(prepared=None, pending=0.0, line="Selected Strips: 2 strips, 0:30 long")
        self.OPS._draw_dialog(L, op)
        labels = [c[2].get("text") for c in L.named("label")]
        self.assertIn("Selected Strips: 2 strips, 0:30 long", labels)
        self.assertTrue(any(str(t).startswith("Range") for t in labels))


class TestToolArguments(unittest.TestCase):

    def test_level_voice_tool_takes_the_argument(self):
        scene = T.Scene()
        scene.frame_start, scene.frame_end = 1, 250
        strip = T.Strip(scene, "voice", select=False)
        scene.sequence_editor = _editor([strip])
        with mock.patch.object(LV.seq, "_tool_scene", return_value=scene), mock.patch.object(LV.bpy, "context", create=True), \
                mock.patch.object(LV, "prepare", return_value=LV.Prepared([], [("voice", "no")], [])) as prepare:
            out = LV.tool_level_voice(scope="scene_range")
            self.assertEqual(prepare.call_args.kwargs["limit"], (1, 251))
            out2 = LV.tool_level_voice(scope="whole_edit")
            self.assertIsNone(prepare.call_args.kwargs["limit"])
            bad = LV.tool_level_voice(scope="sideways")
        self.assertEqual(out["status"], "refused")
        self.assertEqual(out2["status"], "refused")
        self.assertEqual(bad["status"], "error")

    def test_every_tool_lists_the_argument_the_same_way(self):
        line = "scope: ``selected``, ``scene_range`` (the scene's frame range, or the preview range) or ``whole_edit``. None: as before."
        for name in ("add_captions", "level_voice", "remove_silences", "get_transcript_text"):
            text = (_TOOLS / (name + ".py")).read_text(encoding="utf-8")
            self.assertIn(line, text, name)
            self.assertIn("scope: str = \"\"", text, name)
            tool = (_TOOLS / (name + "_toolcode.py")).read_text(encoding="utf-8")
            self.assertIn("scope: str = \"\"", tool, name)
        apply_text = (_TOOLS / "apply_transcript_edit.py").read_text(encoding="utf-8")
        self.assertIn("scope: The one get_transcript_text was read with.", apply_text)

    def test_the_toolcodes_hand_the_argument_on(self):
        for name in ("add_captions", "level_voice", "remove_silences", "get_transcript_text", "apply_transcript_edit"):
            tool = (_TOOLS / (name + "_toolcode.py")).read_text(encoding="utf-8")
            self.assertIn("params.scope", tool, name)


# -- Auto Captions ------------------------------------------------------------------------------------------

def _load_captions():
    try:
        import test_captions as C
        return C._ops()
    except Exception as ex:  # pylint: disable=broad-exception-caught
        return ex


CAPS = _load_captions()


@unittest.skipIf(isinstance(CAPS, Exception), "captions_ops does not load with the stand-in bpy")
class TestAutoCaptionsRange(unittest.TestCase):

    def setUp(self):
        self.a = _strip("a", 1, 3001, select=False, kind="MOVIE")
        self.b = _strip("b", 3001, 6001, select=False, kind="SOUND")
        self.scene = _scene(1000, 1999)
        self.scene.sequence_editor = types.SimpleNamespace(strips=[self.a, self.b])

    def test_the_sources_follow_the_choice(self):
        names = lambda scope: ([s.name for s in CAPS.range_sources(self.scene, scope)[0]], CAPS.range_sources(self.scene, scope)[1])
        self.assertEqual(names("EDIT"), (["a", "b"], None))
        self.assertEqual(names("SELECTED"), ([], None))
        self.assertEqual(names("SCENE"), (["a"], (1000, 2000)))
        self.b.select = True
        self.assertEqual(names("SELECTED"), (["b"], None))
        self.assertEqual(names("SCENE"), ([], (1000, 2000)))             # the selected one is outside the range

    def test_the_poll_does_not_need_a_selection(self):
        poll = CAPS.BFACW_OT_auto_captions.poll.__func__
        cls = types.SimpleNamespace(poll_message_set=lambda *_a: None)
        ctx = types.SimpleNamespace(scene=self.scene)
        with mock.patch.object(CAPS, "seq_scene", return_value=self.scene), mock.patch.object(CAPS._seq, "poll", return_value=True):
            self.assertTrue(poll(cls, ctx))
            self.scene.sequence_editor = types.SimpleNamespace(strips=[_strip("t", 1, 10, kind="TEXT")])
            self.assertFalse(poll(cls, ctx))

    def test_the_transcription_asks_only_for_the_range(self):
        speech = types.SimpleNamespace(media_duration=lambda path: 600.0, WHOLE=None)
        seen = []

        def window(scene, strip, duration, margin=None, frame_range=None):
            seen.append(frame_range)
            return (0.0, 1.0)
        speech.strip_window = window
        transcripts = types.SimpleNamespace(merge_windows=lambda ws: list(ws), merge_spans=lambda ws: list(ws))
        with mock.patch.object(CAPS, "_speech", return_value=speech), mock.patch.object(CAPS, "_transcripts", return_value=transcripts):
            CAPS._file_need(self.scene, "x.mp4", [self.a], frame_range=(1000, 2000))
            CAPS._file_need(self.scene, "x.mp4", [self.a])
        self.assertEqual(seen, [(1000, 2000), None])

    def test_the_captions_are_made_only_inside_the_range(self):
        text = (_ROOT / "addon" / "bfa_coworker" / "captions_ops.py").read_text(encoding="utf-8")
        self.assertIn("frame_range=span, **self._look(scene, sources)", text)
        self.assertIn('"frame_range": span', text)
        self.assertIn('frame_range=p.get("frame_range")', text)

    def test_the_tool_checks_the_argument(self):
        with mock.patch.object(CAPS, "seq_scene", return_value=self.scene):
            out = CAPS.tool_add_captions(scope="sideways")
        self.assertEqual(out["status"], "error")
        self.assertIn("whole_edit", out["message"])


# -- Edit Transcript ----------------------------------------------------------------------------------------

def _load_transcript_ops():
    sys.modules.pop(W._PKG + ".transcript_edit_ops", None)
    return None


class TestEditTranscriptRange(unittest.TestCase):

    def setUp(self):
        self.TE = W._import("transcript_edit")
        self.words = [{"text": "w%d" % i, "start": float(i), "end": float(i) + 0.5} for i in range(20)]

    def _module(self):
        try:
            import test_transcript_edit_ops as TO
            return TO._load(TO._fake_bpy())
        except Exception:  # pylint: disable=broad-exception-caught
            return None

    def test_the_view_keeps_only_the_words_inside_the_windows(self):
        mod = self._module()
        if mod is None:
            self.skipTest("transcript_edit_ops does not load with the stand-in bpy")
        occ = [{"i": i, "frame": i * 30, "piece": "p"} for i in range(20)]
        state = {"windows": json.dumps([[5.0, 9.0], [15.0, 16.0]])}
        got = mod._in_windows(state, self.words, occ, 30.0)
        self.assertEqual([o["i"] for o in got], [5, 6, 7, 8, 15])
        self.assertEqual(mod._in_windows({}, self.words, occ, 30.0), occ)


class TestSourcesOfTheTranscript(unittest.TestCase):

    def test_text_checks(self):
        text = (_ROOT / "addon" / "bfa_coworker" / "transcript_edit_ops.py").read_text(encoding="utf-8")
        self.assertIn("scope: Any = None", text)
        self.assertIn("open_transcript(scene, strip, self.transcript_path, self.scope)", text)
        self.assertIn('default=_scope.EDIT, options={\'SKIP_SAVE\'}', text)
        self.assertRegex(text, r"def tool_get_transcript_text\(strip: str \| None = None, scope: Any = None\)")
        self.assertIn("_RANGE_MEMORY.remember(scene, _scope.with_range({}, self.scope))", text)


if __name__ == "__main__":
    unittest.main()
