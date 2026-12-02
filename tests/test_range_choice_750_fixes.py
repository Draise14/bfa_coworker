# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The Range choice (#750), the review's findings, as behaviour on stand-ins:

* every dialog opens on its default (Selected Strips when something fitting is selected, else Whole Edit) also right after
  a Scene Frame Range run: the choice is not remembered;
* Remove Silences with Scene Frame Range and Close the Gaps moves the end of the range up by the frames it removed;
* Auto Captions with Scene Frame Range keeps a caption that straddles an edge of the range, whole;
* Remove Silences reads the sound a piece at a time (the reader operator) before it opens its dialog;
* Remove Levelling's poll under Scene Frame Range counts only the strips that play inside it;
* the messages and the line the dialogs share.

Run with::

    python -m unittest discover -s tests -p "test_range_choice_750_fixes.py" -v
"""

__all__ = ()

import types
import unittest
from types import SimpleNamespace
from unittest import mock

import test_captions
import test_captions_look as L
import test_level_voice_697 as T
import test_level_voice_ops_697 as O
import test_range_choice_750 as R
import test_wand_remove_silences as W
from test_captions import _clip

SEQ = R.SEQ
LV = T.LV
OPS = O.OPS
SC = R.SC
CAPS = R.CAPS


def _ctx(scene, invoked=None):
    def props_dialog(*_a, **_k):
        if invoked is not None:
            invoked.append(True)
        return {"RUNNING_MODAL"}
    return SimpleNamespace(scene=scene, window=None, window_manager=SimpleNamespace(invoke_props_dialog=props_dialog))


# -- A: the choice is made per run --------------------------------------------------------------------------

class TestDefaultsAreNotRemembered(unittest.TestCase):

    def setUp(self):
        self.a = R._strip("a", 5000, 8000, select=True)          # outside the range below
        self.scene = R._scene(1000, 1999)
        self.scene.sequence_editor = R._editor([self.a])

    def test_level_voice_opens_on_the_selection_then_on_the_edit(self):
        reports, invoked = [], []
        for selected, want in ((True, "SELECTED"), (False, "EDIT")):
            self.a.select = selected
            op = SimpleNamespace(scope="SELECTED", read_done=False, report=lambda k, m: reports.append(m),
                                 properties=SimpleNamespace(is_property_set=lambda n: False))
            with mock.patch.object(OPS, "_scene", return_value=self.scene), mock.patch.object(OPS, "_recall_into"), \
                    mock.patch.object(OPS, "_unread", return_value=0.0), \
                    mock.patch.object(OPS, "_prepare", return_value=SimpleNamespace(items=[])):
                out = OPS.BFACW_OT_level_voice.invoke(op, _ctx(self.scene, invoked), None)
            self.assertEqual(op.scope, want)
            self.assertEqual(out, {"RUNNING_MODAL"})
        self.assertEqual(len(invoked), 2)

    def test_level_voice_remembers_no_range(self):
        for scope in ("SCENE", "SELECTED", "EDIT"):
            op = SimpleNamespace(scope=scope, target="PODCAST", strength=100.0, max_change=12.0, raise_whole=True, headroom="STANDARD")
            self.assertNotIn("range", OPS._values_of(op))
        scene = T.Scene()
        LV.remember(scene, OPS._values_of(SimpleNamespace(scope="SCENE", target="PODCAST", strength=100.0, max_change=12.0,
                                                          raise_whole=True, headroom="STANDARD")))
        self.assertNotIn("range", LV.recall(scene))

    @unittest.skipIf(isinstance(CAPS, Exception), "captions_ops does not load")
    def test_auto_captions_opens_on_the_selection_whatever_an_old_memory_says(self):
        invoked, reports = [], []
        scene = self.scene
        for selected, want in ((True, "SELECTED"), (False, "EDIT")):
            self.a.select = selected
            op = SimpleNamespace(scope="SELECTED", report=lambda k, m: reports.append(m),
                                 properties=SimpleNamespace(is_property_set=lambda n: False))
            with mock.patch.object(CAPS, "seq_scene", return_value=scene), \
                    mock.patch.object(CAPS.cm.MEMORY, "recall", return_value={"range": "SCENE"}), \
                    mock.patch.object(CAPS, "_recall_into"), mock.patch.object(CAPS, "_fill_speakers"):
                out = CAPS.BFACW_OT_auto_captions.invoke(op, _ctx(scene, invoked), None)
            self.assertEqual((op.scope, out), (want, {"RUNNING_MODAL"}))
        self.assertEqual(reports, [])

    @unittest.skipIf(isinstance(CAPS, Exception), "captions_ops does not load")
    def test_auto_captions_asked_for_the_selection_with_nothing_selected_says_so(self):
        self.a.select = False
        reports = []
        op = SimpleNamespace(scope="SELECTED", report=lambda k, m: reports.append(m),
                             properties=SimpleNamespace(is_property_set=lambda n: True))
        with mock.patch.object(CAPS, "seq_scene", return_value=self.scene):
            out = CAPS.BFACW_OT_auto_captions.invoke(op, _ctx(self.scene), None)
        self.assertEqual(out, {"CANCELLED"})
        self.assertTrue(reports[0].startswith("Nothing is selected"), reports)

    def test_remove_silences_opens_on_the_selection_then_on_the_edit(self):
        for selected, want in ((True, "SELECTED"), (False, "EDIT")):
            self.a.select = selected
            seen = {}
            op = SimpleNamespace(scope="SELECTED", read_done=True, report=lambda k, m: None, _given=lambda n: False,
                                 from_dialog=False)
            op._prepare = lambda context, op=op, seen=seen: seen.setdefault("scope", op.scope) and None or [1]
            with mock.patch.object(SEQ, "_scene", return_value=self.scene):
                out = SEQ.COWORKER_OT_sequencer_remove_silences.invoke(op, _ctx(self.scene), None)
            self.assertEqual((seen["scope"], out), (want, {"RUNNING_MODAL"}))

    def test_the_dialogs_do_not_remember_the_range(self):
        for name in ("level_voice_ops.py", "captions_ops.py", "wand/sequencer.py", "wand/scope.py"):
            text = (R._ROOT / "addon" / "bfa_coworker" / name).read_text(encoding="utf-8")
            self.assertNotIn("_RANGE_MEMORY", text, name)
            self.assertNotIn("with_range", text, name)
            self.assertNotIn("_scope.remembered", text, name)


# -- C: the range follows the cuts --------------------------------------------------------------------------

class TestRangeFollowsTheCuts(unittest.TestCase):

    def setUp(self):
        self.a = R._strip("a", 1, 5401, select=True)
        self.scene = R._scene(1801, 3600)
        self.scene.frame_preview_start, self.scene.frame_preview_end = 1801, 3600
        self.scene.sequence_editor = R._editor([self.a])

    def _run(self, **kw):
        ok = {"status": "ok", "cuts": 13, "seconds_removed": 47.0, "frames_removed": 1410, "scene_end_changed": False,
              "captions_dropped": []}
        with mock.patch.object(SEQ, "_analyse", return_value=([{"sound": self.a, "env": [], "t0": 0, "t1": 1, "fps": 30.0,
                                                               "content_start": 1.0, "offset": 0.0, "left": 1801,
                                                               "right": 3601, "name": "a", "gaps": []}], [], [])), \
                mock.patch.object(SEQ, "_common", return_value=([(1900, 2000), (2100, 3400)], [])), \
                mock.patch.object(SEQ, "apply_cuts", return_value=dict(ok, **kw.pop("cut", {}))), \
                mock.patch.object(SEQ, "_sped", return_value={"status": "ok", "seconds_removed": 47.0, "message": "Sped up",
                                                              "scene_end_changed": False}):
            return SEQ.remove_silences(self.scene, (-40.0, 0.4, 0.15, 0.1), None, scope="SCENE", **kw)

    def test_the_scene_range_ends_sooner_by_the_frames_removed(self):
        out = self._run()
        self.assertEqual((self.scene.frame_start, self.scene.frame_end), (1801, 3600 - 1410))
        self.assertIn("the scene range now ends at frame 2190", out["message"])

    def test_the_preview_range_follows_while_it_is_on(self):
        self.scene.use_preview_range = True
        out = self._run()
        self.assertEqual(self.scene.frame_preview_end, 2190)
        self.assertEqual(self.scene.frame_end, 3600)
        self.assertIn("the preview range now ends at frame 2190", out["message"])

    def test_gaps_left_open_leave_the_range_alone(self):
        self._run(ripple=False)
        self.assertEqual(self.scene.frame_end, 3600)

    def test_no_scope_leaves_the_range_alone(self):
        with mock.patch.object(SEQ, "_analyse", return_value=([], [], [])):
            SEQ.remove_silences(self.scene, (-40.0, 0.4, 0.15, 0.1), None)
        self.assertEqual(self.scene.frame_end, 3600)

    def test_an_end_the_run_moved_itself_is_not_moved_twice(self):
        def moved(*_a, **_k):
            self.scene.frame_end = 3000
            return {"status": "ok", "cuts": 1, "seconds_removed": 47.0, "frames_removed": 1410, "scene_end_changed": True,
                    "captions_dropped": []}
        with mock.patch.object(SEQ, "_analyse", return_value=([{"sound": self.a, "env": [], "t0": 0, "t1": 1, "fps": 30.0,
                                                               "content_start": 1.0, "offset": 0.0, "left": 1801,
                                                               "right": 3601, "name": "a", "gaps": []}], [], [])), \
                mock.patch.object(SEQ, "_common", return_value=([(1900, 2000)], [])), \
                mock.patch.object(SEQ, "apply_cuts", side_effect=moved):
            SEQ.remove_silences(self.scene, (-40.0, 0.4, 0.15, 0.1), None, scope="SCENE")
        self.assertEqual(self.scene.frame_end, 3000)

    def test_speed_up_moves_it_by_the_frames_it_saved(self):
        self._run(mode="SPEED")
        self.assertEqual(self.scene.frame_end, 3600 - 47 * 30)

    def test_the_end_never_goes_before_the_start(self):
        self._run(cut={"frames_removed": 99999})
        self.assertEqual(self.scene.frame_end, 1801)


# -- D: a caption that straddles an edge of the range stays ----------------------------------------------------

class TestStraddlingCaptions(L._LookCase):

    def _three(self):
        clip = _clip(self.scene, right=1 + 12 * 30)
        with self._measured():
            self.run_captions([clip])
        lines = sorted(self.lines(), key=lambda s: s.frame_final_start if hasattr(s, "frame_final_start") else s.left_handle)
        self.assertEqual(len(lines), 3, [s.text for s in lines])
        return clip, lines

    def _span(self, s):
        return (int(s.left_handle), int(s.right_handle))

    def test_both_edges_keep_their_caption_whole_and_the_ones_inside_are_replaced(self):
        clip, lines = self._three()
        first, middle, last = (self._span(s) for s in lines)
        names = [s.name for s in lines]
        rng = (first[0] + 6, last[1] - 6)                       # starts inside the first caption, ends inside the last
        with self._measured():
            self.run_captions([clip], frame_range=rng, keep_straddling=True)
        now = {s.name: self._span(s) for s in self.lines()}
        self.assertEqual(now[names[0]], first)                 # kept as it was
        self.assertEqual(now[names[2]], last)
        self.assertNotIn(names[1], now)                        # wholly inside: replaced
        replaced = [sp for n, sp in now.items() if n not in (names[0], names[2])]
        self.assertTrue(replaced)
        for a, b in replaced:                                  # and nothing new over the kept ones
            self.assertTrue(a >= first[1] and b <= last[0], (a, b, first, last))

    def test_the_start_edge_alone(self):
        clip, lines = self._three()
        first = self._span(lines[0])
        with self._measured():
            self.run_captions([clip], frame_range=(first[0] + 6, 1 + 12 * 30), keep_straddling=True)
        now = {s.name: self._span(s) for s in self.lines()}
        self.assertEqual(now[lines[0].name], first)
        for n, (a, b) in now.items():
            if n != lines[0].name:
                self.assertGreaterEqual(a, first[1])

    def test_the_end_edge_alone(self):
        clip, lines = self._three()
        last = self._span(lines[2])
        with self._measured():
            self.run_captions([clip], frame_range=(1, last[1] - 6), keep_straddling=True)
        now = {s.name: self._span(s) for s in self.lines()}
        self.assertEqual(now[lines[2].name], last)
        for n, (a, b) in now.items():
            if n != lines[2].name:
                self.assertLessEqual(b, last[0])

    def test_without_the_rule_a_straddling_caption_goes_as_before(self):
        clip, lines = self._three()
        first = self._span(lines[0])
        with self._measured():
            self.run_captions([clip], frame_range=(first[0] + 6, 1 + 12 * 30))
        self.assertNotIn(first, {self._span(s) for s in self.lines()})

    def test_the_rule_is_part_of_the_operators_scene_frame_range(self):
        clip, lines = self._three()
        first = self._span(lines[0])
        self.scene.frame_start, self.scene.frame_end = first[0] + 6, 1 + 12 * 30 - 1
        self.scene.use_preview_range = False
        op, reports = test_captions.TestCaptionStrips._operator(self)
        op.scope, op.transcript_path = "SCENE", self.made_up
        with self._measured():
            self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'FINISHED'}, reports)
        now = {s.name: self._span(s) for s in self.lines()}
        self.assertEqual(now[lines[0].name], first)


# -- I: Auto Captions with a Range, on stand-ins -----------------------------------------------------------

class TestAutoCaptionsRangeBehaviour(L._LookCase):

    def _op(self, scope):
        op, reports = test_captions.TestCaptionStrips._operator(self)
        op.scope, op.transcript_path = scope, self.made_up
        return op, reports

    def _run(self, op):
        with self._measured():
            return op.execute(SimpleNamespace(scene=self.scene))

    def test_selected_strips(self):
        clip = _clip(self.scene, right=1 + 12 * 30)
        op, reports = self._op("SELECTED")
        self.assertEqual(self._run(op), {'FINISHED'}, reports)
        self.assertEqual(len(self.lines()), 3)

    def test_selected_strips_with_nothing_selected_is_refused_in_words(self):
        clip = _clip(self.scene, right=1 + 12 * 30)
        clip.select = False
        op, reports = self._op("SELECTED")
        self.assertEqual(self._run(op), {'CANCELLED'})
        self.assertIn("Nothing is selected", reports[-1][1])
        self.assertEqual(self.lines(), [])

    def test_whole_edit_needs_no_selection(self):
        clip = _clip(self.scene, right=1 + 12 * 30)
        clip.select = False
        op, reports = self._op("EDIT")
        self.assertEqual(self._run(op), {'FINISHED'}, reports)
        self.assertEqual(len(self.lines()), 3)

    def test_scene_frame_range_makes_captions_only_inside_it(self):
        _clip(self.scene, right=1 + 12 * 30)
        self.scene.frame_start, self.scene.frame_end, self.scene.use_preview_range = 140, 260, False
        op, reports = self._op("SCENE")
        self.assertEqual(self._run(op), {'FINISHED'}, reports)
        made = self.lines()
        self.assertTrue(made)
        for s in made:
            self.assertTrue(140 <= s.left_handle and s.right_handle <= 261, (s.left_handle, s.right_handle))

    def test_the_preview_range_wins_while_it_is_on(self):
        _clip(self.scene, right=1 + 12 * 30)
        self.scene.frame_start, self.scene.frame_end = 1, 360
        self.scene.use_preview_range, self.scene.frame_preview_start, self.scene.frame_preview_end = True, 140, 260
        op, reports = self._op("SCENE")
        self.assertEqual(self._run(op), {'FINISHED'}, reports)
        for s in self.lines():
            self.assertTrue(140 <= s.left_handle and s.right_handle <= 261)

    def test_a_range_with_no_clip_in_it(self):
        _clip(self.scene, right=100)
        self.scene.frame_start, self.scene.frame_end, self.scene.use_preview_range = 500, 900, False
        op, reports = self._op("SCENE")
        self.assertEqual(self._run(op), {'CANCELLED'})
        self.assertEqual(self.lines(), [])

    def test_the_line_counts_a_movie_and_its_sound_as_one_clip(self):
        _clip(self.scene, "a.wav", "//a.wav", right=301)
        movie = _clip(self.scene, "a.mp4", "//a.wav", channel=2, right=301, type_="MOVIE")
        self.scene.frame_end, self.scene.use_preview_range = 300, False
        with mock.patch.object(self.ops, "seq_scene", return_value=self.scene):
            line = self.ops._range_line(SimpleNamespace(scene=self.scene), "EDIT")
        self.assertIn("1 clip,", line, line)

    def test_the_tool_says_when_nothing_is_selected(self):
        clip = _clip(self.scene, right=100)
        clip.select = False
        with mock.patch.object(self.ops, "seq_scene", return_value=self.scene):
            out = self.ops.tool_add_captions(scope="selected")
        self.assertEqual(out["status"], "error")
        self.assertIn("Nothing is selected", out["message"])


# -- E: the reader --------------------------------------------------------------------------------------------

class TestSilencesReader(unittest.TestCase):

    def setUp(self):
        self.a = R._strip("a", 1, 3001, select=True)
        self.scene = R._scene(901, 1800)
        self.scene.sequence_editor = R._editor([self.a])

    def _invoke(self, **given):
        seen = {"prepared": False}
        op = SimpleNamespace(scope="SELECTED", read_done=given.get("read_done", False), report=lambda k, m: None,
                             _given=lambda n: n in given, from_dialog=False)
        op._prepare = lambda context: seen.update(prepared=True) or [1]
        ops = SimpleNamespace(coworker=SimpleNamespace(
            sequencer_silences_read=lambda *a, **k: seen.update(reader=k) or {"RUNNING_MODAL"}))
        ctx = _ctx(self.scene)
        ctx.window = object()
        with mock.patch.object(SEQ, "_scene", return_value=self.scene), mock.patch.object(SEQ.bpy, "ops", ops, create=True), \
                mock.patch.object(SEQ, "_unread_seconds", return_value=given.pop("unread", 90.0)):
            out = SEQ.COWORKER_OT_sequencer_remove_silences.invoke(op, ctx, None)
        return out, seen

    def test_an_unread_sound_is_read_a_piece_at_a_time_before_the_dialog(self):
        out, seen = self._invoke()
        self.assertEqual(out, {"CANCELLED"})                       # the reader opens the dialog when it is done
        self.assertEqual(seen["reader"], {"scope": "SELECTED"})
        self.assertFalse(seen["prepared"])

    def test_a_cached_sound_opens_the_dialog_at_once(self):
        out, seen = self._invoke(unread=0.0)
        self.assertEqual(out, {"RUNNING_MODAL"})
        self.assertTrue(seen["prepared"])
        self.assertNotIn("reader", seen)

    def test_the_reader_hands_back_with_read_done(self):
        steps = iter([(5.0, 10.0, "a", 1, 1)])
        op = SEQ.COWORKER_OT_sequencer_silences_read()
        op._steps, op._timer = steps, None
        calls = []
        ops = SimpleNamespace(coworker=SimpleNamespace(sequencer_remove_silences=lambda *a, **k: calls.append((a, k)) or {"FINISHED"}))
        wm = SimpleNamespace(progress_update=lambda v: None, progress_end=lambda: None, event_timer_remove=lambda t: None)
        ctx = SimpleNamespace(window_manager=wm, workspace=SimpleNamespace(status_text_set=lambda t: None))
        op.scope = "SCENE"
        op.report = lambda k, m: None
        event = SimpleNamespace(type="TIMER")
        with mock.patch.object(SEQ.bpy, "ops", ops, create=True):
            result = op.modal(ctx, event)           # the one piece, then the end of the steps: the dialog is opened
        self.assertEqual(result, {"FINISHED"})
        self.assertEqual(calls[0][1], {"scope": "SCENE", "read_done": True})

    def test_esc_stops_and_changes_nothing(self):
        op = SEQ.COWORKER_OT_sequencer_silences_read()
        op._steps, op._timer = iter([]), None
        reports = []
        op.report = lambda k, m: reports.append(m)
        wm = SimpleNamespace(progress_end=lambda: None, event_timer_remove=lambda t: None)
        ctx = SimpleNamespace(window_manager=wm, workspace=SimpleNamespace(status_text_set=lambda t: None))
        self.assertEqual(op.modal(ctx, SimpleNamespace(type="ESC")), {"CANCELLED"})
        self.assertIn("nothing was changed", reports[0])

    def test_the_reader_is_registered(self):
        text = (R._ROOT / "addon" / "bfa_coworker" / "wand" / "sequencer.py").read_text(encoding="utf-8")
        self.assertIn("COWORKER_OT_sequencer_silences_read, COWORKER_PT_sequencer_sidebar", text)

    def test_the_dead_gather_is_gone(self):
        self.assertFalse(hasattr(SEQ, "_gather"))


# -- F: Remove Levelling ----------------------------------------------------------------------------------------

class TestRemoveLevellingUnderTheRange(unittest.TestCase):

    def setUp(self):
        self.scene = T.Scene()
        self.scene.frame_start, self.scene.frame_end, self.scene.use_preview_range = 1000, 1999, False
        self.inside = T.Strip(self.scene, "in", left=1000, right=1500, select=False)
        self.outside = T.Strip(self.scene, "out", left=5000, right=6000, select=False)
        self.scene.sequence_editor = R._editor(self.scene.strips)
        self.scene.sequence_editor.meta_stack = []
        for s in (self.inside, self.outside):
            s._props[LV.TAG] = '{"volume": 1.0, "keys": 1, "fp": "x"}'

    def _poll(self, shown):
        OPS._STATE["dialog_scope"] = shown
        self.addCleanup(OPS._STATE.update, dialog_scope=None)
        cls = SimpleNamespace(poll_message_set=lambda m: None)
        with mock.patch.object(OPS._seq, "poll", return_value=True), mock.patch.object(OPS, "_scene", return_value=self.scene):
            return OPS.BFACW_OT_level_remove.poll.__func__(cls, SimpleNamespace(scene=self.scene))

    def test_only_levelled_strips_inside_the_range_count(self):
        self.assertTrue(self._poll("SCENE"))
        self.inside._props.pop(LV.TAG)
        self.assertFalse(self._poll("SCENE"))                       # the other one is levelled but plays outside
        self.assertTrue(self._poll("EDIT"))

    def test_the_report_says_the_whole_curve_went(self):
        reports = []
        op = SimpleNamespace(scope="SCENE", report=lambda k, m: reports.append(m))
        with mock.patch.object(OPS, "_scene", return_value=self.scene), mock.patch.object(OPS, "_sounds", return_value=[self.inside]), \
                mock.patch.object(LV, "remove", return_value=True):
            out = OPS.BFACW_OT_level_remove.execute(op, SimpleNamespace(scene=self.scene))
        self.assertEqual(out, {"FINISHED"})
        self.assertIn("the whole of", reports[0])
        reports.clear()
        op.scope = "SELECTED"
        with mock.patch.object(OPS, "_scene", return_value=self.scene), mock.patch.object(OPS, "_sounds", return_value=[self.inside]), \
                mock.patch.object(LV, "remove", return_value=True):
            OPS.BFACW_OT_level_remove.execute(op, SimpleNamespace(scene=self.scene))
        self.assertNotIn("the whole of", reports[0])


# -- G: the dialogs read alike, the messages ------------------------------------------------------------------

class TestDialogsReadAlike(unittest.TestCase):

    def test_one_header_text(self):
        for name in ("level_voice_ops.py", "captions_ops.py", "wand/sequencer.py"):
            text = (R._ROOT / "addon" / "bfa_coworker" / name).read_text(encoding="utf-8")
            self.assertIn('"Range: which part of the edit"', text, name)

    def test_level_voice_has_the_label_left_of_the_row(self):
        layout = O.Layout()
        OPS._STATE.update(prepared=None, pending=0.0, line="Whole Edit: 1 clip, 0:10 long")
        OPS._draw_dialog(layout, O.Op())
        self.assertTrue(any(c[2].get("text") == "Range: which part of the edit" for c in layout.named("label")))
        self.assertTrue(any(c[1] and c[1][1] == "scope" for c in layout.named("prop")))
        text = (R._ROOT / "addon" / "bfa_coworker" / "level_voice_ops.py").read_text(encoding="utf-8")
        self.assertIn("col.use_property_split = True", text)           # the label of the property is drawn to its left

    def test_level_voice_from_a_script_with_nothing_selected(self):
        scene = R._scene()
        a = R._strip("a", 1, 100, select=False)
        scene.sequence_editor = R._editor([a])
        reports = []
        op = SimpleNamespace(scope="SELECTED", read_done=False, report=lambda k, m: reports.append(m),
                             properties=SimpleNamespace(is_property_set=lambda n: True))
        with mock.patch.object(OPS, "_scene", return_value=scene), mock.patch.object(OPS, "_recall_into"):
            out = OPS.BFACW_OT_level_voice.invoke(op, _ctx(scene), None)
        self.assertEqual(out, {"CANCELLED"})
        self.assertTrue(reports[0].startswith("Nothing is selected"), reports)

    def test_the_tool_listing_line_is_short_and_the_same(self):
        line = "scope: selected | scene_range | whole_edit (left out: the named or selected strips)."
        for name in ("add_captions", "level_voice", "remove_silences"):
            self.assertIn(line, (R._TOOLS / (name + ".py")).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
