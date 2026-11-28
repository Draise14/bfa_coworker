# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #692 (made-up data only, no Blender): an empty read of a sound is not its end.

* ``_envelope`` on a stand-in sound that answers with nothing when it is resampled first and cut after
  (audaspace does this for many pieces when the strip starts a fraction of a sample into the sound; which
  pieces depends on the start and the sample rate): the reader cuts first and converts after, so the envelope
  covers the whole sound, also when the first piece is the empty one and for a sound over 35 minutes.
* A piece (a quarter of it) that can't be read at all is loud, listed as a gap, and never a silence; the
  other quarters of the piece are kept; the real end of the sound still ends the read.
* ``_analyse`` says it again when the envelope comes from the cache; ``remove_silences`` says it once, in
  its message, and with ``max_share`` / ``min_keep_s`` (Make Short) it refuses to take almost all of the
  pick; Make Short shows that as a skipped step.

Run with::

    python -m unittest discover -s tests -p "test_empty_sound_read_692.py" -v
"""

__all__ = ()

import unittest
from types import SimpleNamespace
from unittest import mock

import test_wand_remove_silences as W

RATE = 8000
SEQ = W._load_sequencer(W._fake_bpy(False))
SIL = W._import("wand.silences")


def _level(t: float) -> float:
    return 0.0 if 40.0 <= t < 60.0 else 0.1      # speech, a silence from 40 s to 60 s, speech


class FakeSound:
    """What ``aud.Sound`` is to the reader: specs, length, rechannel / resample / limit, data."""

    def __init__(self, seconds, bad=None, dead=None, steps=(), window=None):
        self.seconds, self.bad, self.dead, self.steps, self.window = seconds, bad, dead, steps, window
        self.specs, self.length = (48000.0, 2), int(seconds * 48000)

    def _next(self, step, window=None):
        return FakeSound(self.seconds, self.bad, self.dead, self.steps + (step,), window or self.window)

    def rechannel(self, _n):
        return self._next("rechannel")

    def resample(self, _rate, *_quality):
        return self._next("resample")

    def limit(self, start, end):
        base = self.window[0] if self.window else 0.0
        return self._next("limit", (base + start, base + end))

    def data(self):
        a, b = self.window if self.window else (0.0, self.seconds)
        b = min(b, self.seconds)
        if b <= a:
            return []
        first_limit = self.steps.index("limit") if "limit" in self.steps else 99
        first_resample = self.steps.index("resample") if "resample" in self.steps else 99
        resampler_first = first_resample < first_limit            # resample(...).limit(...): the broken order
        if self.dead and a < self.dead[1] and b > self.dead[0]:        # any overlap: nothing comes back
            return []
        if self.bad and resampler_first and self.bad[0] <= a < self.bad[1]:
            return []
        count = int(round((b - a) * RATE))
        return [(_level(a + i / RATE),) for i in range(count)]


def _read(sound, start, end):
    """The envelope only (the call main has too)."""
    return SEQ._envelope(sound, start, end, lambda s: None)


def _read_gaps(sound, start, end):
    gaps = []
    env = SEQ._envelope(sound, start, end, lambda s: None, gaps=gaps)
    return env, gaps


class TestEmptyPieceInTheMiddle(unittest.TestCase):

    def test_the_whole_sound_is_read_when_the_old_read_order_goes_empty(self):
        good = _read(FakeSound(100.0), 0.0333, 100.0)
        broken = _read(FakeSound(100.0, bad=(20.0, 80.0)), 0.0333, 100.0)
        self.assertGreater(len(broken), 9900)               # the whole sound, not the first 20 s
        self.assertEqual(broken, good)

    def test_the_first_piece_empty_is_read_too(self):
        # the 44.1 kHz case: the very first piece goes empty with the old read order
        good = _read(FakeSound(100.0), 1 / 30, 100.0)
        broken = _read(FakeSound(100.0, bad=(0.0, 100.0)), 1 / 30, 100.0)
        self.assertGreater(len(broken), 9900)
        self.assertEqual(broken, good)

    def test_the_silence_after_the_empty_piece_is_found(self):
        env = _read(FakeSound(100.0, bad=(20.0, 80.0)), 0.0333, 100.0)
        runs = SIL.find_silences(env, SEQ.WINDOW_S, -40.0, 0.3, 0.1, 0.2)
        self.assertEqual(len(runs), 1)
        self.assertAlmostEqual(runs[0][0], 39.97 + 0.1, delta=0.1)       # 40 s, less the strip's start
        self.assertAlmostEqual(runs[0][1], 59.97 - 0.1, delta=0.1)

    def test_a_strip_one_frame_in_on_a_sound_over_35_minutes(self):
        # the real case: a one-frame start on a 36:40 sound; the old order goes empty from 34:20 on
        sound = FakeSound(2200.0, bad=(2060.0, 2200.0))
        env, gaps = _read_gaps(sound, 2050.0 + 1 / 30, 2200.0)
        self.assertEqual(gaps, [])
        self.assertEqual(len(env), int((2200.0 - 2050.0 - 1 / 30) / SEQ.WINDOW_S))
        self.assertEqual(SIL.find_silences(env, SEQ.WINDOW_S, -40.0, 0.3, 0.1, 0.2), [])   # all speech there
        old = _read(FakeSound(2200.0), 2050.0 + 1 / 30, 2200.0)
        self.assertEqual(env, old)


class TestAPieceThatCannotBeRead(unittest.TestCase):

    def test_it_is_loud_and_listed_never_silent(self):
        env, gaps = _read_gaps(FakeSound(100.0, dead=(40.2, 61.0)), 0.0333, 100.0)
        self.assertEqual(len(gaps), 1)
        self.assertAlmostEqual(gaps[0][0], 40.0333, places=3)
        self.assertGreater(gaps[0][1], 59.0)
        self.assertEqual(len(env), 9996)                    # the envelope still covers the whole sound
        self.assertEqual(SIL.find_silences(env, SEQ.WINDOW_S, -40.0, 0.3, 0.1, 0.2), [])

    def test_one_empty_quarter_does_not_discard_the_other_three(self):
        env, gaps = _read_gaps(FakeSound(100.0, dead=(46.0, 49.0)), 0.0333, 100.0)
        self.assertEqual(len(gaps), 1)
        self.assertAlmostEqual(gaps[0][0], 45.0333, places=3)
        self.assertAlmostEqual(gaps[0][1], 50.0333, places=3)
        self.assertEqual(len(env), 9996)
        mid = env[int(40.0 / SEQ.WINDOW_S):int(44.9 / SEQ.WINDOW_S)]     # the first quarter of that piece: read
        self.assertEqual(max(mid), min(mid))
        self.assertLess(mid[0], -15.0)                                   # speech level (0.1 = -20 dB)
        self.assertEqual(env[int(47.0 / SEQ.WINDOW_S)], SEQ.UNREAD_DB)   # the empty quarter: loud
        quiet = SIL.find_silences(env, SEQ.WINDOW_S, -40.0, 0.3, 0.1, 0.2)
        self.assertEqual(len(quiet), 2)       # 40 s to 45 s, and 50 s to 60 s: the gap in between is not a silence

    def test_unreadable_to_the_end_is_not_quiet_to_the_end(self):
        env, gaps = _read_gaps(FakeSound(100.0, dead=(20.0, 100.0)), 0.0333, 100.0)
        self.assertEqual(len(gaps), 1)
        self.assertGreaterEqual(len(env), 9990)
        self.assertEqual(SIL.find_silences(env, SEQ.WINDOW_S, -40.0, 0.3, 0.1, 0.2), [])

    def test_the_real_end_of_the_sound_still_ends_the_read(self):
        env, gaps = _read_gaps(FakeSound(50.0), 0.0333, 70.0)    # the strip is 20 s longer than its sound
        self.assertEqual(gaps, [])
        self.assertLess(len(env), 5000)

    def test_a_sound_that_reads_fine_gives_what_it_gave_before(self):
        env, gaps = _read_gaps(FakeSound(45.0), 0.0, 45.0)
        self.assertEqual(gaps, [])
        self.assertEqual(len(env), 4500)

    def test_the_note_names_the_stretch(self):
        text = SEQ._unread_note("talk", [(2060.0, 2080.0), (2080.0, 2100.0)])
        self.assertIn("2 stretches", text)
        self.assertIn("34:20 to 34:40", text)
        self.assertIn("sound file", text)
        self.assertIn("left alone", text)


class TestTheNoteComesFromTheCacheToo(unittest.TestCase):

    def test_analyse_says_it_again_for_a_cached_envelope(self):
        sound = SimpleNamespace(name="talk", sound=SimpleNamespace(), sound_offset=0.0)
        calls = []

        def fake_envelope(factory, t0, t1, progress, gaps=None):
            calls.append(1)
            gaps.append((2060.0, 2080.0))
            return [-20.0] * 100

        scene = SimpleNamespace(render=SimpleNamespace(fps=30, fps_base=1.0))
        with mock.patch.multiple(SEQ, _source=lambda snd: (("k", 1), object()), _retimed=lambda *a: False,
                                 _left=lambda s: 1, _right=lambda s: 31, _content_start=lambda s: 1,
                                 _envelope=fake_envelope):
            SEQ._ENVELOPES.clear()
            SEQ._UNREAD.clear()
            try:
                first = SEQ._analyse(scene, [sound], None, False)
                second = SEQ._analyse(scene, [sound], None, False)
            finally:
                SEQ._ENVELOPES.clear()
                SEQ._UNREAD.clear()
        self.assertEqual(len(calls), 1)                      # the second time it was cached
        for _infos, problems, _blocked in (first, second):
            self.assertEqual(len([p for p in problems if "could not be read" in p]), 1)


class TestRemoveSilencesReports(unittest.TestCase):

    def _run(self, cuts, frame_range, problems=(), **kwargs):
        sound = SimpleNamespace(name="talk", select=False)
        scene = SimpleNamespace(name="Scene", sequence_editor=SimpleNamespace(),
                                render=SimpleNamespace(fps=30, fps_base=1.0))
        applied = []

        def fake_apply(scn, got, ripple, update_end, what):
            applied.append(list(got))
            return {"status": "ok", "cuts": len(got), "seconds_removed": 1.0, "captions_dropped": [],
                    "scene_end_changed": False, "frames_removed": sum(b - a for a, b in got)}

        with mock.patch.multiple(SEQ, _level=lambda ed: ([sound], None), _listen=lambda every, chosen: [sound],
                                 _analyse=lambda *a: ([{"name": "talk"}], list(problems), []),
                                 _overhang=lambda *a: None, _common=lambda *a: (cuts, []), apply_cuts=fake_apply):
            out = SEQ.remove_silences(scene, (-40.0, 0.3, 0.1, 0.2), ["talk"], frame_range=frame_range, **kwargs)
        return out, applied

    NOTE = "1 stretch of “talk” could not be read (34:20 to 34:40, 20 s in all): left alone, not cut"

    def test_the_report_line_says_what_could_not_be_read(self):
        out, _ = self._run([(100, 130)], None, problems=[self.NOTE])
        self.assertEqual(out["status"], "ok")
        self.assertIn("could not be read", out["message"])
        self.assertIn("left alone", out["message"])

    def test_the_note_is_said_once(self):
        out, _ = self._run([(100, 130)], None, problems=[self.NOTE, "something else"])
        self.assertEqual(out["problems"], ["something else"])
        self.assertEqual(out["message"].count("could not be read"), 1)

    def test_nothing_found_says_it_too(self):
        out, _ = self._run([], None, problems=[self.NOTE])
        self.assertEqual(out["status"], "nothing")
        self.assertIn("could not be read", out["message"])

    def test_make_short_guard_refuses_to_take_almost_all_of_the_pick(self):
        out, applied = self._run([(1, 1395)], (1, 1396), max_share=0.6, min_keep_s=3.0)   # a 46 s pick, 1 frame left
        self.assertEqual(out["status"], "too_much")
        self.assertEqual(applied, [])
        self.assertIn("would take", out["message"])

    def test_the_guard_looks_at_what_stays(self):
        out, applied = self._run([(1, 1300)], (1, 1396), min_keep_s=3.0)       # 3.2 s would stay: fine
        self.assertEqual(out["status"], "ok")
        out, applied = self._run([(1, 1350)], (1, 1396), min_keep_s=3.0)       # 1.5 s would stay
        self.assertEqual(out["status"], "too_much")

    def test_a_normal_short_is_polished_as_before(self):
        out, applied = self._run([(100, 160), (300, 330)], (1, 1396), max_share=0.6, min_keep_s=3.0)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(applied, [[(100, 160), (300, 330)]])

    def test_without_the_guard_nothing_changes(self):
        out, _ = self._run([(1, 1395)], (1, 1396))
        self.assertEqual(out["status"], "ok")


class TestMakeShortSkipsTheStep(unittest.TestCase):
    """``highlight_short._silences`` with Remove Silences answering ``too_much``: a skipped line, 0 frames."""

    def test_the_line_and_the_frames(self):
        import importlib
        import sys
        import test_short_615 as T
        pkg, stubs = T.TestBuildFailureRemovesTheCopy._module([])
        stubs[pkg + ".wand.sequencer"].remove_silences = lambda *a, **k: {
            "status": "too_much", "message": "it would take 98% of the pick (0:45 of 0:46)", "unread": ""}
        with mock.patch.dict(sys.modules, stubs):
            sys.modules.pop(pkg + ".highlight_short", None)
            hs = importlib.import_module(pkg + ".highlight_short")
            short = T._FakeShort("Short 01")
            line, frames = hs._silences(short, 1, 300)
            sys.modules.pop(pkg + ".highlight_short", None)
        self.assertEqual(frames, 0)
        self.assertTrue(line.startswith("Remove Silences: skipped, it would take 98% of the pick (0:45 of 0:46): "
                                        "the short keeps the whole pick."), line)
        self.assertIn("below -40 dB", line)
        self.assertIn("lower threshold", line)
        self.assertIn(hs.sp.TOO_MUCH, line)               # make_short shows it as a warning


if __name__ == "__main__":
    unittest.main()
