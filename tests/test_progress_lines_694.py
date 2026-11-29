# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
#694: the one progress line of the wands (``wand_progress.py``) and its use by Follow Subject, Speed Up and Translate
(Find Highlights and Make Chapters are in their own test files).  Stand-ins only; no Blender.

Run with::

    python -m unittest discover -s tests -p "test_progress_lines_694.py" -v
"""

__all__ = ()

import importlib.util
import pathlib
import sys
import types
import unittest
import unittest.mock

_ADDON = pathlib.Path(__file__).resolve().parent.parent / "addon" / "bfa_coworker"
_spec = importlib.util.spec_from_file_location("wp694", _ADDON / "wand_progress.py")
WP = importlib.util.module_from_spec(_spec)
sys.modules["wp694"] = WP
_spec.loader.exec_module(WP)


class Sink:
    def __init__(self):
        self.shown, self.done, self.cleared = [], [], 0

    def show(self, text, owner=None):
        self.shown.append(text)

    def show_for(self, text, seconds=0, owner=None):
        self.done.append(text)

    def clear(self, owner=None):
        self.cleared += 1


class TestLine(unittest.TestCase):

    def setUp(self):
        self.t = [10.0]
        self.sink = Sink()
        self.p = WP.WandProgress("Find Highlights", "Esc stops.", clock=lambda: self.t[0], sink=self.sink)

    def test_the_line_carries_a_count_and_seconds_that_move(self):
        self.p.begin("Reading the transcript...")
        self.p.step("Reading part 2 of 4")
        self.assertEqual(self.p.line(), "Find Highlights: reading part 2 of 4, 0 s. Esc stops.")
        self.t[0] += 14
        self.assertEqual(self.p.refresh(), "Find Highlights: reading part 2 of 4, 14 s. Esc stops.")
        self.t[0] += 1
        self.p.refresh()
        self.p.refresh()                                  # unchanged: not written twice
        self.assertEqual(len(self.sink.shown), 2)
        self.p.step("Ranking 6 pieces")
        self.assertIn("ranking 6 pieces, 0 s.", self.p.line())

    def test_a_loop_counts_from_the_start_and_a_minute_reads_as_minutes(self):
        self.p.begin("starting")
        self.t[0] += 130
        self.p.step("piece 120 of 469", since_start=True)
        self.assertEqual(self.p.line(), "Find Highlights: piece 120 of 469, 2 min 10 s. Esc stops.")
        self.p.step("moment 3 of 9", seconds=False)
        self.assertEqual(self.p.line(), "Find Highlights: moment 3 of 9. Esc stops.")

    def test_the_done_line_is_given_once_and_the_line_ends(self):
        self.p.begin("x")
        self.t[0] += 62
        self.assertEqual(self.p.finish("done in {elapsed}: 6 picks kept"), "Find Highlights: done in 62 s: 6 picks kept.")
        self.assertEqual(self.p.finish("done again"), "")
        self.assertEqual(self.p.line(), "")
        self.assertEqual(len(self.sink.done), 1)

    def test_reset_ends_the_line_without_a_done_line(self):
        self.p.begin("x")
        self.p.refresh()
        self.p.reset()
        self.assertEqual(self.p.line(), "")
        self.assertEqual(self.sink.cleared, 1)
        self.assertEqual(self.sink.done, [])
        self.p.reset()
        self.assertEqual(self.sink.cleared, 1)

    def test_a_worker_thread_step_after_the_end_does_nothing(self):
        self.p.begin("x")
        self.p.finish("done")
        self.p.step("late")
        self.assertEqual(self.p.line(), "")

    def test_the_video_panel_lists_only_the_running_wands_that_ask_for_it(self):
        a = WP.WandProgress("Speed Up", clock=lambda: 0.0, sink=Sink(), video_panel=True)
        b = WP.WandProgress("Other", clock=lambda: 0.0, sink=Sink())
        self.assertEqual(WP.video_panel_lines(), [])
        a.begin("piece 1 of 2")
        b.begin("x")
        self.assertEqual(WP.video_panel_lines(), ["Speed Up: piece 1 of 2, 0 s."])


class TestTwoToolsAtOnce(unittest.TestCase):
    """Each tool's line keeps to its own text; a done line stays readable (the real StatusBar, no Blender)."""

    def setUp(self):
        WP.StatusBar.shown = WP.StatusBar.owner = None
        WP._HOLD.update(text=None, until=0.0, owner=None)
        self.t = [0.0]
        self.a = WP.WandProgress("Find Highlights", clock=lambda: self.t[0])
        self.b = WP.WandProgress("Make Chapters", clock=lambda: self.t[0])

    def test_a_reset_clears_only_text_it_wrote_last(self):
        self.a.begin("reading part 1 of 4")
        self.a.refresh()
        self.b.begin("reading part 1 of 3")
        self.b.refresh()
        self.assertEqual(WP.StatusBar.shown, "Make Chapters: reading part 1 of 3, 0 s.")
        self.a.reset()                                    # A's line is no longer in the status bar: B's stays
        self.assertEqual(WP.StatusBar.shown, "Make Chapters: reading part 1 of 3, 0 s.")
        self.b.reset()
        self.assertIsNone(WP.StatusBar.shown)

    def test_another_writers_text_is_not_cleared_by_a_progress_line(self):
        self.a.begin("x")
        self.a.refresh()
        WP.StatusBar.note_other("Level Voice: reading the sound (Esc stops)")
        self.a.reset()
        self.assertEqual(WP.StatusBar.shown, "Level Voice: reading the sound (Esc stops)")

    def test_a_done_line_is_not_overwritten_for_a_few_seconds(self):
        self.a.begin("x")
        done = self.a.finish("done in {elapsed}: 3 picks kept")
        self.assertEqual(WP.StatusBar.shown, done)
        self.b.begin("reading part 1 of 3")
        self.b.refresh()
        self.assertEqual(WP.StatusBar.shown, done)        # still A's done line
        WP._HOLD["until"] = 0.0                           # the few seconds are over
        self.t[0] += 1
        self.b.refresh()
        self.assertEqual(WP.StatusBar.shown, "Make Chapters: reading part 1 of 3, 1 s.")

    def test_the_expiry_clears_only_its_own_done_line(self):
        self.a.begin("x")
        done = self.a.finish("done")
        WP.StatusBar.note_other("another tool")
        WP._HOLD["until"] = 0.0
        WP._expire()
        self.assertEqual(WP.StatusBar.shown, "another tool")
        self.assertEqual(done, "Find Highlights: done.")


class TestSpeedUpNotice(unittest.TestCase):
    """Speed Up holds the window; it says so, and for how long, before it starts."""

    @classmethod
    def setUpClass(cls):
        import test_wand_remove_silences as W
        cls.W = W
        cls.seq = W._load_sequencer(W._fake_bpy(False))

    def test_the_sentence_and_the_estimate(self):
        pieces, text = self.seq.speed_up_notice(235, 2, 12)
        self.assertEqual(pieces, 470)
        self.assertEqual(text, "retiming 470 pieces. The window will not respond for a few seconds")
        self.assertEqual(self.seq.speed_up_notice(442, 2, 2)[1],
                         "retiming 884 pieces. The window will not respond for about 25 s")         # measured: 24 s
        self.assertEqual(self.seq.speed_up_notice(442, 2, 1502)[1],
                         "retiming 884 pieces. The window will not respond for about 50 s")         # measured: 49 s
        self.assertEqual(self.seq.speed_up_estimate(0, 100), 1.0)                                    # never below 1 s
        self.assertAlmostEqual(self.seq.speed_up_estimate(469, 4800), 52.0, delta=1.0)               # the real episode: 54 s
        self.assertEqual(self.seq.speed_up_notice(1, 1, 3)[1], "retiming 1 piece. The window will not respond for a few seconds")
        self.assertLess(self.seq.speed_up_estimate(400, 10), self.seq.speed_up_estimate(800, 10))
        self.assertLess(self.seq.speed_up_estimate(400, 10), self.seq.speed_up_estimate(400, 4000))

    def _op(self, notified, from_dialog=True):
        seq = self.seq
        reports, timers = [], []
        seq.bpy.app = types.SimpleNamespace(timers=types.SimpleNamespace(
            register=lambda fn, first_interval=0.0, **kw: timers.append((fn, first_interval)), is_registered=lambda f: False))
        seq._SPEED_PROGRESS.reset()
        seq._SPEED_PENDING["on"] = False
        op = types.SimpleNamespace(mode="SPEED", notified=notified, from_dialog=from_dialog, ripple=True, update_scene_end=True, speed="4",
                                   threshold_db=-40.0, min_silence=0.4, padding=0.15, min_keep=0.1,
                                   report=lambda level, text: reports.append(text), _settings=lambda: (-40.0, 0.4, 0.15, 0.1))
        op._announce = types.MethodType(seq.COWORKER_OT_sequencer_remove_silences._announce, op)
        return op, reports, timers

    def test_the_notice_is_written_first_and_the_work_starts_on_a_later_tick(self):
        seq = self.seq
        op, reports, timers = self._op(False)
        ctx = types.SimpleNamespace(window=object(), area=None, region=None)
        calls = []
        with unittest.mock.patch.object(seq, "_common", lambda *a: ([(1, 2)] * 235, [])), \
                unittest.mock.patch.object(seq, "_members_and_strips", lambda scene: (2, 12)), \
                unittest.mock.patch.object(seq, "_scene", lambda c: types.SimpleNamespace(name="Edit")), \
                unittest.mock.patch.object(seq, "remove_silences", lambda *a, **k: calls.append(1)):
            seq._PREVIEW["groups"] = [{}]
            out = seq.COWORKER_OT_sequencer_remove_silences.execute(op, ctx)
        self.assertEqual(out, {"CANCELLED"})
        self.assertEqual(calls, [])                         # the block has not started
        self.assertEqual(len(timers), 1)                    # it starts from a timer, after a redraw
        self.assertGreater(timers[0][1], 0.0)
        self.assertRegex(seq._SPEED_PROGRESS.line(), r"^Speed Up: retiming 470 pieces\. The window will not respond for ")
        self.assertRegex(reports[0], r"^Speed Up: retiming 470 pieces\.")
        refused_op, refused_reports, _ = self._op(False)    # a second start while one is about to run
        seq._SPEED_PROGRESS.begin("x")
        self.assertEqual(seq.COWORKER_OT_sequencer_remove_silences._announce(
            types.SimpleNamespace(report=lambda l, t: refused_reports.append(t)), ctx), True)
        self.assertEqual(refused_reports, ["Speed Up is already running"])
        seq._SPEED_PROGRESS.reset()

    def test_after_the_block_the_done_line_comes_once(self):
        seq = self.seq
        op, reports, _timers = self._op(True)
        seq._SPEED_PROGRESS.begin("retiming 470 pieces", seconds=False)
        shown = []
        seq._SPEED_PROGRESS.sink = types.SimpleNamespace(show=lambda t, owner=None: shown.append(t), clear=lambda owner=None: None,
                                                         show_for=lambda t, s=0, owner=None: shown.append("DONE " + t))
        self.addCleanup(setattr, seq._SPEED_PROGRESS, "sink", WP.StatusBar())
        with unittest.mock.patch.object(seq, "_scene", lambda c: types.SimpleNamespace(name="Edit")), \
                unittest.mock.patch.object(seq, "remove_silences", lambda *a, **k: {"status": "ok", "message": "Sped up"}):
            out = seq.COWORKER_OT_sequencer_remove_silences.execute(op, types.SimpleNamespace(window=object()))
        self.assertEqual(out, {"FINISHED"})
        self.assertEqual([x for x in shown if x.startswith("DONE")], ["DONE Speed Up: done in 0 s."])
        self.assertEqual(reports, ["Sped up"])

    def test_a_failing_block_still_ends_the_line(self):
        seq = self.seq
        op, _reports, _timers = self._op(True)
        seq._SPEED_PROGRESS.begin("x")
        with unittest.mock.patch.object(seq, "_scene", lambda c: types.SimpleNamespace(name="Edit")), \
                unittest.mock.patch.object(seq, "remove_silences", unittest.mock.Mock(side_effect=RuntimeError("boom"))):
            with self.assertRaises(RuntimeError):
                seq.COWORKER_OT_sequencer_remove_silences.execute(op, types.SimpleNamespace(window=object()))
        self.assertFalse(seq._SPEED_PROGRESS.running)

    def test_a_script_or_a_redo_runs_in_one_go_and_returns_finished(self):
        """Not from the dialog (a script, the agent, the redo panel): no notice, no timer, FINISHED when done, as on main."""
        seq = self.seq
        op, reports, timers = self._op(False, from_dialog=False)
        calls = []
        with unittest.mock.patch.object(seq, "_scene", lambda c: types.SimpleNamespace(name="Edit")),                 unittest.mock.patch.object(seq, "remove_silences", lambda *a, **k: calls.append(k.get("mode")) or {"status": "ok", "message": "Sped up"}):
            out = seq.COWORKER_OT_sequencer_remove_silences.execute(op, types.SimpleNamespace(window=object()))
        self.assertEqual(out, {"FINISHED"})
        self.assertEqual(calls, ["SPEED"])                  # it ran, at once
        self.assertEqual(timers, [])
        self.assertEqual(reports, ["Sped up"])
        self.assertFalse(seq._SPEED_PROGRESS.running)

    def test_the_dialog_flag_is_used_up_so_a_repeat_runs_in_one_go(self):
        seq = self.seq
        op, _reports, timers = self._op(False, from_dialog=True)
        with unittest.mock.patch.object(seq, "_common", lambda *a: ([(1, 2)] * 10, [])),                 unittest.mock.patch.object(seq, "_members_and_strips", lambda scene: (2, 4)),                 unittest.mock.patch.object(seq, "_scene", lambda c: types.SimpleNamespace(name="Edit")):
            seq._PREVIEW["groups"] = [{}]
            seq.COWORKER_OT_sequencer_remove_silences.execute(op, types.SimpleNamespace(window=object()))
        self.assertFalse(op.from_dialog)
        self.assertEqual(len(timers), 1)
        seq._SPEED_PROGRESS.reset()
        seq._SPEED_PENDING.update(on=False, token=None)

    def _announce_and_fire(self, shows, windows):
        """Announce from the dialog, then run the timer's function with the scene the Sequencer shows *shows* and the
        window list *windows*; returns the calls of the operator the timer starts and the status line."""
        seq = self.seq
        op, _reports, timers = self._op(False)
        window = object()
        ctx = types.SimpleNamespace(window=window, area=None, region=None)
        started = []
        seq.bpy.context = types.SimpleNamespace(
            window_manager=types.SimpleNamespace(windows=[window] if windows else []),
            temp_override=lambda **k: unittest.mock.MagicMock())
        seq.bpy.ops = types.SimpleNamespace(coworker=types.SimpleNamespace(
            sequencer_remove_silences=lambda *a, **k: started.append(k) or {"FINISHED"}))
        self.pushed = []
        scenes = {"now": types.SimpleNamespace(name="Edit")}
        with unittest.mock.patch.object(seq, "_common", lambda *a: ([(1, 2)] * 10, [])),                 unittest.mock.patch.object(seq, "_members_and_strips", lambda scene: (2, 4)),                 unittest.mock.patch.object(seq, "_push_undo", self.pushed.append),                 unittest.mock.patch.object(seq, "_scene", lambda c: scenes["now"]):
            seq._PREVIEW["groups"] = [{}]
            seq.COWORKER_OT_sequencer_remove_silences.execute(op, ctx)
            scenes["now"] = types.SimpleNamespace(name=shows)
            self.assertEqual(len(timers), 1)
            timers[0][0]()
            timers[0][0]()                                  # a timer that fires twice starts the edit once
        return started

    def test_the_dialog_path_announces_then_runs_once_on_the_same_scene(self):
        started = self._announce_and_fire("Edit", True)
        self.assertEqual(len(started), 1)
        self.assertTrue(started[0]["notified"])
        self.assertEqual(self.pushed, ["Remove Silences"])           # one undo step, pushed by the timer's run

    def test_another_scene_or_no_window_when_the_timer_fires_runs_nothing_and_says_so(self):
        for shows, windows in (("Other", True), ("Edit", False)):
            started = self._announce_and_fire(shows, windows)
            self.assertEqual(started, [])
            self.assertFalse(self.seq._SPEED_PROGRESS.running)
            self.assertFalse(self.seq._SPEED_PENDING["on"])

    def test_a_file_load_before_the_timer_fires_runs_nothing(self):
        seq = self.seq
        op, _r, timers = self._op(False)
        started = []
        seq.bpy.ops = types.SimpleNamespace(coworker=types.SimpleNamespace(sequencer_remove_silences=lambda *a, **k: started.append(k)))
        with unittest.mock.patch.object(seq, "_common", lambda *a: ([(1, 2)] * 10, [])),                 unittest.mock.patch.object(seq, "_members_and_strips", lambda scene: (2, 4)),                 unittest.mock.patch.object(seq, "_scene", lambda c: types.SimpleNamespace(name="Edit")):
            seq._PREVIEW["groups"] = [{}]
            seq.COWORKER_OT_sequencer_remove_silences.execute(op, types.SimpleNamespace(window=object()))
        seq._speed_on_load()
        timers[0][0]()
        self.assertEqual(started, [])
        self.assertFalse(seq._SPEED_PROGRESS.running)

    def test_a_cut_is_not_announced(self):
        op, _reports, timers = self._op(False)
        op.mode = "CUT"
        with unittest.mock.patch.object(self.seq, "_scene", lambda c: types.SimpleNamespace(name="Edit")), \
                unittest.mock.patch.object(self.seq, "remove_silences", lambda *a, **k: {"status": "ok", "message": "Removed"}):
            self.assertEqual(self.seq.COWORKER_OT_sequencer_remove_silences.execute(op, types.SimpleNamespace(window=object())),
                             {"FINISHED"})
        self.assertEqual(timers, [])


class TestProgressBoxDoesNotJump(unittest.TestCase):

    @staticmethod
    def _count(seq, lines):
        labels = []

        class L:
            scale_y = 1
            active = True

            def box(self): return self
            def row(self, **k): return self
            def column(self, **k): return self
            def label(self, text="", **k): labels.append(text)
        with unittest.mock.patch.object(seq, "video_panel_lines", lambda: lines):
            seq._draw_progress_box(L(), types.SimpleNamespace(region=types.SimpleNamespace(width=300)))
        return labels

    def test_the_video_panel_box_is_as_tall_idle_as_busy_and_as_text_grows(self):
        import test_wand_remove_silences as W
        seq = W._load_sequencer(W._fake_bpy(False))
        idle = self._count(seq, [])
        busy = self._count(seq, ["Speed Up: retiming 469 pieces. The window will not respond for about 50 s."])
        long = self._count(seq, ["Make Chapters: reading part 2 of 4, 14 s. Esc stops. " * 4])
        self.assertEqual(idle[0], "Idle")
        self.assertEqual(busy[0], "Working")
        self.assertEqual(len(idle), len(busy))
        self.assertEqual(len(busy), len(long))
        self.assertTrue(long[-1].endswith("..."))


class TestFollowSubjectNotice(unittest.TestCase):

    def setUp(self):
        from test_short_trims_694 import RS
        self.rs = RS.rs
        self.rs._RUN.clear()
        self.addCleanup(self.rs._RUN.clear)
        self.rs._PROGRESS.reset()
        self.addCleanup(self.rs._PROGRESS.reset)

    def test_the_block_waits_for_a_tick_and_the_line_changes_to_the_model_phase(self):
        rs = self.rs
        made = []
        scene = types.SimpleNamespace(sequence_editor=types.SimpleNamespace(strips_all={"m": object()}))
        state = {"results": None, "error": "", "faces": True}
        pending = {"plans": [("m", 5)], "total": 5, "outdir": "o", "follow": "auto", "layout": "single", "ask": object(),
                   "scene": "S"}
        rs._RUN.update(state=state, pending=pending)
        rs._PROGRESS.begin("sampling 5 moments of the video. The window will not respond for a few seconds, then it asks the model",
                           seconds=False)
        self.assertRegex(rs._PROGRESS.line(), r"^Follow Subject: sampling 5 moments of the video\. The window will not respond")
        self.assertEqual(rs.progress(), "0/5")
        data = rs.bpy.data
        had = "scenes" in getattr(data, "__dict__", {})
        old = data.__dict__.get("scenes")
        data.scenes = {"S": scene}
        self.addCleanup(lambda: setattr(data, "scenes", old) if had else data.__dict__.pop("scenes", None))
        with \
                unittest.mock.patch.object(rs, "_moments", lambda strip, sc, out, n: made.append(n) or types.SimpleNamespace(moments=[1] * n)), \
                unittest.mock.patch.object(rs, "_work", lambda *a: None), \
                unittest.mock.patch.object(rs.bpy.app.timers, "register", create=True):
            rs._begin()
        self.assertEqual(made, [5])
        self.assertRegex(rs._PROGRESS.line(), r"^Follow Subject: asking the model, request 1 of 5, 0 s\. Stop: Reframe menu\.$")
        rs._RUN["thread"].join(2)

    def test_stop_before_the_block_makes_no_pictures_and_ends_with_a_line(self):
        rs = self.rs
        rs._RUN.update(state={"cancel": True}, pending={"plans": [("m", 5)], "total": 5})
        rs._PROGRESS.begin("x")
        with unittest.mock.patch.object(rs, "_moments", unittest.mock.Mock()) as moments:
            rs._begin()
        moments.assert_not_called()
        self.assertFalse(rs._PROGRESS.running)

    def test_a_loaded_file_ends_the_run_and_the_line(self):
        rs = self.rs
        rs._RUN.update(state={}, pending={"plans": [], "total": 1})
        rs._PROGRESS.begin("x")
        rs._on_load()
        self.assertEqual(rs._RUN, {})
        self.assertEqual(rs._PROGRESS.line(), "")


if __name__ == "__main__":
    unittest.main()
