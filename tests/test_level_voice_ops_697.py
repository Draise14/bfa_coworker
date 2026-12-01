# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Level Voice's operators (#697), ``level_voice_ops.py``, with a stand-in bpy and a stand-in layout: the dialog's
boxes and buttons, what ``execute`` reports and changes, the Esc of the reader, Remove Levelling.

Run with::

    python -m unittest discover -s tests -p "test_level_voice_ops_697.py" -v
"""

__all__ = ()

import importlib
import sys
import types
import unittest
from unittest import mock

import test_level_voice_697 as T
import test_wand_remove_silences as W

LV = T.LV
LP = T.LP


def _load_ops():
    bpy = W._fake_bpy(False)
    bpy.ops = types.SimpleNamespace()
    names = ("bpy", "bpy.props", "bpy.types")
    saved = {n: sys.modules.get(n) for n in names}
    sys.modules.update({"bpy": bpy, "bpy.props": bpy.props, "bpy.types": bpy.types})
    try:
        sys.modules.pop(W._PKG + ".level_voice_ops", None)
        module = importlib.import_module(W._PKG + ".level_voice_ops")
        module.bpy = bpy
        return module
    finally:
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


OPS = _load_ops()


class Layout:
    """Records what a dialog draws: ``calls`` is ``[(method, kwargs-or-args)]``; every container is itself."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return self
        return call

    def named(self, method):
        return [c for c in self.calls if c[0] == method]


class Op:
    scope, target, strength, max_change, raise_whole, headroom = "SELECTED", "PODCAST", 100.0, 12.0, True, "STANDARD"


def _prepared(scene, n=2):
    strips = [T.Strip(scene, "voice{:d}".format(i)) for i in range(n)]
    infos = [T._info(s, [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500) for s in strips]
    sentences = [T._sentence(0.0, 5.0), T._sentence(6.0, 11.0)]
    with mock.patch.object(LV.seq, "_analyse", return_value=(infos, [], [])):
        return strips, LV.prepare(scene, strips, None, False, sentences=sentences, media_key=lambda s: "k")


class TestDialog(unittest.TestCase):

    def setUp(self):
        self.scene = T.Scene()
        OPS._clear_state()
        self.addCleanup(OPS._clear_state)
        patch = mock.patch.object(OPS, "_wrapped", side_effect=lambda layout, text, width: layout.calls.append(("wrapped", (text,), {"text": text})))
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(OPS, "_scene", return_value=self.scene)
        patch.start()
        self.addCleanup(patch.stop)

    def test_boxes_with_headers_options_and_the_preview(self):
        _strips, prepared = _prepared(self.scene)
        OPS._STATE["prepared"] = prepared
        layout = Layout()
        OPS._draw_dialog(layout, Op())
        props = [c[1][1] for c in layout.named("prop")]
        self.assertEqual(props, ["scope", "target", "raise_whole", "headroom", "strength", "max_change", "reset_defaults"])
        headers = [c[2]["text"] for c in layout.named("label")]
        self.assertTrue(any(h.startswith("Which") for h in headers), headers)
        self.assertTrue(any(h.startswith("Target") for h in headers), headers)
        said = [c[2]["text"] for c in layout.named("wrapped")]
        self.assertTrue(any(h.startswith("Whole strip: +") and "to reach Podcast (-16)" in h for h in said), said)
        self.assertTrue(any(h.startswith("Sentence by sentence: 4 sentences evened out") for h in said), said)
        self.assertTrue(any("volume key" in h and "2 strips" in h for h in headers), headers)
        self.assertEqual(layout.named("operator"), [])               # nothing levelled yet: no Remove button
        for _name, _args, kwargs in layout.named("label"):
            self.assertIn("icon", kwargs)                              # an icon on every header

    def test_a_hint_when_the_boost_limit_holds_many_sentences(self):
        _strips, prepared = _prepared(self.scene, 1)
        OPS._STATE["prepared"] = prepared
        layout = Layout()
        op = Op()
        op.max_change = 1.0
        OPS._draw_dialog(layout, op)
        said = [c[2]["text"] for c in layout.named("wrapped")]
        self.assertTrue(any("raise Largest Change" in t for t in said), said)

    def test_a_hint_when_peaks_stop_many_sentences_short_of_the_target(self):
        scene = self.scene
        strip = T.Strip(scene, "peaky")
        infos = [T._info(strip, [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500, [0.9] * 1100)]
        with mock.patch.object(LV.seq, "_analyse", return_value=(infos, [], [])):
            OPS._STATE["prepared"] = LV.prepare(scene, [strip], None, False, sentences=[T._sentence(0.0, 5.0), T._sentence(6.0, 11.0)],
                                                media_key=lambda s: "k")
        layout = Layout()
        OPS._draw_dialog(layout, Op())
        said = [c[2]["text"] for c in layout.named("wrapped")]
        self.assertTrue(any("Loud peaks stop many sentences short" in t for t in said), said)

    def test_the_preview_follows_the_options(self):
        _strips, prepared = _prepared(self.scene, 1)
        OPS._STATE["prepared"] = prepared
        op = Op()
        a = OPS._computed(prepared, LV.LevelSettings(-16.0, 1.0, 12.0))["line"]
        b = OPS._computed(prepared, LV.LevelSettings(-14.0, 1.0, 12.0))["line"]
        self.assertIn("to reach Podcast (-16)", a)
        self.assertIn("to reach Video sites (-14)", b)
        self.assertIs(OPS._computed(prepared, LV.LevelSettings(-14.0, 1.0, 12.0)), OPS._STATE["computed"])   # kept
        self.assertEqual(op.target, "PODCAST")

    def test_remove_is_offered_last_when_a_strip_is_levelled(self):
        strips, prepared = _prepared(self.scene, 1)
        done = LV.compute(prepared, LV.LevelSettings())
        LV.apply(self.scene, done["plans"])
        _s, prepared = _prepared_for(self.scene, strips)
        OPS._STATE["prepared"] = prepared
        layout = Layout()
        OPS._draw_dialog(layout, Op())
        buttons = layout.named("operator")
        self.assertEqual([b[1][0] for b in buttons], ["bfacw.level_remove"])
        self.assertGreater(layout.calls.index(buttons[0]), max(layout.calls.index(c) for c in layout.named("prop")))

    def test_notes_and_refused_strips_are_said(self):
        prepared = LV.Prepared([], [("hand", "“hand” already has volume keyframes of its own")], ["a note"])
        OPS._STATE["prepared"] = prepared
        layout = Layout()
        OPS._draw_dialog(layout, Op())
        texts = [c[2]["text"] for c in layout.named("wrapped")]
        self.assertIn("a note", texts)
        self.assertTrue(any("volume keyframes of its own" in t for t in texts))

    def test_with_nothing_to_level_the_dialog_says_what_to_select(self):
        layout = Layout()
        OPS._draw_dialog(layout, Op())
        self.assertTrue(any("Select a sound strip" in c[2]["text"] for c in layout.named("label")))

    def test_with_the_switch_off_the_dialog_says_the_strip_is_left_as_it_is(self):
        _strips, prepared = _prepared(self.scene, 1)
        OPS._STATE["prepared"] = prepared
        layout = Layout()
        op = Op()
        op.raise_whole = False
        OPS._draw_dialog(layout, op)
        self.assertTrue(any("left as it is" in c[2]["text"] for c in layout.named("wrapped")))

    def test_a_scope_that_is_not_read_yet_is_not_read_in_the_dialog(self):
        _strips, prepared = _prepared(self.scene, 1)
        OPS._STATE["prepared"] = prepared
        op = Op()
        op.scope = "EDIT"
        with mock.patch.object(OPS, "_sounds", return_value=[object()]), \
                mock.patch.object(OPS, "_unread", return_value=3000.0), \
                mock.patch.object(OPS, "_prepare") as prepare:
            OPS._scope_changed(op, types.SimpleNamespace())
        prepare.assert_not_called()                                  # no reading inside a dialog (no Esc there)
        self.assertIsNone(OPS._STATE["prepared"])
        layout = Layout()
        OPS._draw_dialog(layout, op)
        said = [c[2]["text"] for c in layout.named("wrapped")]
        self.assertTrue(any("Press Level Voice to read 50 min of sound" in t for t in said), said)
        self.assertEqual(layout.named("operator"), [])

    def test_a_scope_that_is_cached_is_prepared_at_once(self):
        op = Op()
        with mock.patch.object(OPS, "_sounds", return_value=[object()]), \
                mock.patch.object(OPS, "_unread", return_value=0.0), \
                mock.patch.object(OPS, "_prepare") as prepare:
            OPS._scope_changed(op, types.SimpleNamespace())
        prepare.assert_called_once()

    def test_the_target_entries_have_plain_names_numbers_and_icons(self):
        items = OPS._target_items()
        self.assertEqual([i[1] for i in items], ["Video sites (-14)", "Podcast (-16)", "Quiet (-20)"])
        for item in items:
            self.assertEqual(len(item), 5)
            self.assertTrue(item[2] and item[3])
        self.assertEqual(OPS._target_db("QUIET"), -20.0)


def _prepared_for(scene, strips):
    infos = [T._info(s, [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500) for s in strips]
    with mock.patch.object(LV.seq, "_analyse", return_value=(infos, [], [])):
        return strips, LV.prepare(scene, strips, None, False, sentences=[T._sentence(0.0, 5.0), T._sentence(6.0, 11.0)],
                                  media_key=lambda s: "k")


class TestExecute(unittest.TestCase):

    def setUp(self):
        self.scene = T.Scene()
        OPS._clear_state()
        self.addCleanup(OPS._clear_state)
        self.strips = [T.Strip(self.scene, "voice")]
        self.scene.sequence_editor = types.SimpleNamespace(meta_stack=[], strips=self.scene.strips, channels=None)
        for patcher in (mock.patch.object(OPS, "_scene", return_value=self.scene),
                        mock.patch.object(OPS, "_sounds", side_effect=lambda ctx, scope: list(self.strips))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.reports = []

    def _op(self):
        op = OPS.BFACW_OT_level_voice.__new__(OPS.BFACW_OT_level_voice)
        op.scope, op.target, op.strength, op.max_change, op.raise_whole = "SELECTED", "PODCAST", 100.0, 12.0, True
        op.headroom, op.read_done = "STANDARD", False
        op.report = lambda kind, text: self.reports.append((kind, text))
        return op

    def _execute(self, op):
        _strips, prepared = _prepared_for(self.scene, self.strips)
        with mock.patch.object(OPS, "_prepare", side_effect=lambda ctx, scope, *a: OPS._STATE.update(
                prepared=prepared, key=(scope, ("voice",))) or prepared):
            return op.execute(types.SimpleNamespace())

    def test_it_levels_reports_one_line_and_clears_the_preview(self):
        result = self._execute(self._op())
        self.assertEqual(result, {'FINISHED'})
        lines = [text for kind, text in self.reports if kind == {'INFO'}]
        self.assertEqual(len(lines), 1)
        self.assertIn("Levelled “voice”", lines[0])
        self.assertEqual(T.LV.state(self.scene, self.strips[0])[0], "ours")
        self.assertIsNone(OPS._STATE["prepared"])

    def test_strength_zero_changes_nothing_and_says_so(self):
        op = self._op()
        op.strength = 0.0
        op.raise_whole = False
        self.assertEqual(self._execute(op), {'FINISHED'})
        self.assertTrue(any("Nothing to change" in text for _k, text in self.reports))
        self.assertEqual(T._curve(self.scene, self.strips[0]), None)

    def test_a_refused_strip_is_a_warning_and_nothing_is_written(self):
        self.strips[0].keyframe_insert("volume", frame=4)
        op = self._op()
        result = op.execute(types.SimpleNamespace())
        self.assertEqual(result, {'CANCELLED'})
        self.assertTrue(any(kind == {'WARNING'} and "volume keyframes of its own" in text for kind, text in self.reports))
        self.assertEqual(len(T._curve(self.scene, self.strips[0]).keyframe_points), 1)

    def test_execute_reads_the_strips_again_and_never_uses_those_of_the_dialog(self):
        _strips, old = _prepared_for(self.scene, self.strips)
        OPS._STATE.update(prepared=old, key=("SELECTED", ("voice",)))
        fresh = T.Strip(self.scene, "voice2")
        self.strips[:] = [fresh]                                     # the strip of the dialog is gone (undo, a file load)
        _s, prepared = _prepared_for(self.scene, self.strips)
        with mock.patch.object(OPS, "_prepare", return_value=prepared) as prep:
            self.assertEqual(self._op().execute(types.SimpleNamespace()), {'FINISHED'})
        prep.assert_called_once()
        self.assertEqual(T.LV.state(self.scene, fresh)[0], "ours")

    def test_the_state_is_forgotten_on_a_file_load_or_an_undo(self):
        _strips, prepared = _prepared_for(self.scene, self.strips)
        OPS._STATE.update(prepared=prepared, key=("SELECTED", ("voice",)), reading=True, pending=5.0)
        OPS._clear_state()
        self.assertEqual((OPS._STATE["prepared"], OPS._STATE["key"], OPS._STATE["reading"], OPS._STATE["pending"]),
                         (None, None, False, 0.0))

    def test_a_second_start_while_a_read_runs_is_refused_in_one_line(self):
        OPS._STATE["reading"] = True
        self.addCleanup(OPS._STATE.update, reading=False)
        op = self._op()
        self.assertEqual(op.invoke(types.SimpleNamespace(window=object()), None), {'CANCELLED'})
        self.assertIn("already reading", self.reports[-1][1])
        read = OPS.BFACW_OT_level_voice_read.__new__(OPS.BFACW_OT_level_voice_read)
        read.scope = "SELECTED"
        read.report = lambda kind, text: self.reports.append((kind, text))
        self.assertEqual(read.invoke(types.SimpleNamespace(window=object()), None), {'CANCELLED'})
        self.assertEqual(len([r for r in self.reports if "already reading" in r[1]]), 2)

    def test_after_a_read_that_failed_the_dialog_does_not_start_the_reader_again(self):
        op = self._op()
        op.read_done = True
        started = []
        OPS.bpy.ops = types.SimpleNamespace(bfacw=types.SimpleNamespace(level_voice_read=lambda *a, **k: started.append(1)))
        self.addCleanup(setattr, OPS.bpy, "ops", types.SimpleNamespace())
        _strips, prepared = _prepared_for(self.scene, self.strips)
        wm = types.SimpleNamespace(invoke_props_dialog=lambda *a, **k: {'RUNNING_MODAL'})
        with mock.patch.object(OPS, "_unread", return_value=999.0), mock.patch.object(OPS, "_prepare", return_value=prepared):
            result = op.invoke(types.SimpleNamespace(window=object(), window_manager=wm), None)
        self.assertEqual((result, started), ({'RUNNING_MODAL'}, []))
        op.read_done = False                                         # without the flag the reader would start
        OPS.bpy.ops.bfacw.level_voice_read = lambda *a, **k: started.append(1) or {'RUNNING_MODAL'}
        with mock.patch.object(OPS, "_unread", return_value=999.0):
            self.assertEqual(op.invoke(types.SimpleNamespace(window=object()), None), {'CANCELLED'})
        self.assertEqual(started, [1])

    def test_remove_levelling_reports_and_a_second_press_says_none(self):
        self._execute(self._op())
        self.reports.clear()
        remove = OPS.BFACW_OT_level_remove.__new__(OPS.BFACW_OT_level_remove)
        remove.report = lambda kind, text: self.reports.append((kind, text))
        remove.scope = "SELECTED"
        self.assertEqual(remove.execute(types.SimpleNamespace()), {'FINISHED'})
        self.assertIn("Took the levelling off “voice”", self.reports[0][1])
        self.assertEqual(remove.execute(types.SimpleNamespace()), {'CANCELLED'})
        self.assertIn("None of these strips", self.reports[1][1])


class TestReader(unittest.TestCase):
    """The modal reader: a piece of the sound at a time, Esc stops, the dialog opens when it is done."""

    def setUp(self):
        self.timer_events = []
        self.wm = types.SimpleNamespace(progress_update=lambda v: None, progress_end=lambda: None,
                                        event_timer_remove=lambda t: None)
        self.context = types.SimpleNamespace(window_manager=self.wm)
        self.op = OPS.BFACW_OT_level_voice_read.__new__(OPS.BFACW_OT_level_voice_read)
        self.op.scope, self.op._timer = "SELECTED", object()
        self.reports = []
        self.op.report = lambda kind, text: self.reports.append((kind, text))
        self.opened = []
        OPS.bpy.ops = types.SimpleNamespace(bfacw=types.SimpleNamespace(
            level_voice=lambda *a, **k: self.opened.append(k)))
        self.addCleanup(setattr, OPS.bpy, "ops", types.SimpleNamespace())
        patch = mock.patch.object(OPS._wand, "_status", lambda ctx, text: None)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_timer_reads_and_when_the_sound_is_read_the_dialog_opens(self):
        pieces = iter([(20.0, 60.0, "talk", 1, 1), (40.0, 60.0, "talk", 1, 1)])
        self.op._steps = pieces
        event = types.SimpleNamespace(type='TIMER')
        self.assertEqual(self.op.modal(self.context, event), {'FINISHED'})      # fast steps: all of them in one slice
        self.assertEqual(self.opened, [{"scope": "SELECTED", "read_done": True}])
        self.assertIsNone(self.op._steps)

    def test_esc_stops_and_nothing_opens(self):
        self.op._steps = iter([(20.0, 60.0, "talk", 1, 1)])
        self.assertEqual(self.op.modal(self.context, types.SimpleNamespace(type='ESC')), {'CANCELLED'})
        self.assertEqual(self.opened, [])
        self.assertIn("nothing was changed", self.reports[0][1])

    def test_other_events_pass_through(self):
        self.op._steps = iter([])
        self.assertEqual(self.op.modal(self.context, types.SimpleNamespace(type='MOUSEMOVE')), {'PASS_THROUGH'})

    def test_a_long_read_is_sliced(self):
        def endless():
            n = 0
            while True:
                n += 1
                yield (float(n), 1e9, "talk", 1, 1)
        self.op._steps = endless()
        with mock.patch.object(OPS, "SLICE_S", 0.01):
            self.assertEqual(self.op.modal(self.context, types.SimpleNamespace(type='TIMER')), {'RUNNING_MODAL'})


if __name__ == "__main__":
    unittest.main()
