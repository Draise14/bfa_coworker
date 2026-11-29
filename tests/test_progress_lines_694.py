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

_ADDON = pathlib.Path(__file__).resolve().parent.parent / "addon" / "bfa_coworker"
_spec = importlib.util.spec_from_file_location("wp694", _ADDON / "wand_progress.py")
WP = importlib.util.module_from_spec(_spec)
sys.modules["wp694"] = WP
_spec.loader.exec_module(WP)


class Sink:
    def __init__(self):
        self.shown, self.done, self.cleared = [], [], 0

    def show(self, text):
        self.shown.append(text)

    def show_for(self, text, seconds=0):
        self.done.append(text)

    def clear(self):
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


class TestSpeedUpSteps(unittest.TestCase):
    """The generator gives the window back between pieces; running it to the end is the same as before."""

    def test_the_retiming_yields_between_slices_and_the_selection_comes_back_each_time(self):
        src = (_ADDON / "wand" / "sequencer.py").read_text(encoding="utf-8")
        body = src[src.index("def _retime_steps("):src.index("def speed_up(")]
        self.assertIn("yield done, len(jobs)", body)
        self.assertLess(body.index("with _retiming_context(scene):"), body.index("yield done, len(jobs)"))
        # the borrowed context (the with block) and the selection (finally) are both closed before the yield
        self.assertLess(body.index("finally:"), body.index("yield done, len(jobs)"))

    def test_the_operator_refuses_esc_with_a_line_and_holds_keys(self):
        src = (_ADDON / "wand" / "sequencer.py").read_text(encoding="utf-8")
        self.assertIn("Speed Up cannot stop half-way", src)
        self.assertIn('_SPEED_PASS = frozenset({"TIMER"', src)
        self.assertIn('"bfacw.speed_up_run"', (_ADDON / "wand" / "spec.py").read_text(encoding="utf-8"))


class TestFollowSubjectSteps(unittest.TestCase):

    def test_the_pictures_are_made_one_moment_per_step(self):
        from unittest import mock
        from types import SimpleNamespace
        from test_short_trims_694 import RS, _Sc
        rs = RS.rs
        made = []

        def pictures(strip, wanted, outdir):
            for f in wanted:
                made.append(f)
                yield (f, "p%d" % f)
        strip = SimpleNamespace(name="m", left_handle=1, right_handle=4000)
        with mock.patch.object(RS._REFRAME, "iter_render_samples", pictures, create=True),                 mock.patch.object(rs, "_grid", lambda path: [[0.0]]):
            steps = rs._moment_steps(strip, _Sc(1, 250, short=False), "out", 6)
            yields, job = 0, None
            while True:
                try:
                    next(steps)
                    yields += 1
                    self.assertEqual(len(made) % 2, 0)          # a step ends with both pictures of a moment made
                except StopIteration as stop:
                    job = stop.value
                    break
        self.assertEqual(yields, 6)
        self.assertEqual(len(job.moments), 6)

    def test_progress_counts_the_pictures_while_they_are_made(self):
        from test_short_trims_694 import RS
        rs = RS.rs
        thread = types.SimpleNamespace(is_alive=lambda: False)
        rs._RUN.clear()
        rs._RUN.update(state={"done": 0, "total": 0}, prep={"done": 12, "total": 64})
        try:
            self.assertEqual(rs.progress(), "12/64")
            self.assertTrue(rs.cancel())
        finally:
            rs._RUN.clear()
        del thread


if __name__ == "__main__":
    unittest.main()
