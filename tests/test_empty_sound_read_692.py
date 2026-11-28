# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #692 (made-up data only, no Blender): an empty read of a sound is not its end.

* ``_envelope`` on a stand-in sound whose resampler gives nothing for a piece in the middle (the way
  audaspace does past 2**27 samples at 48 kHz when the strip starts a fraction into the sound): the piece is
  read another way, the envelope covers the whole sound and equals the one of a sound that reads fine.
* A piece that can't be read at all is loud, listed as a gap, and never a silence; the real end of the sound
  still ends the read (a strip longer than its sound).
* ``remove_silences`` says so in its message, and with ``max_share`` / ``min_keep_s`` (Make Short) it refuses
  to take almost all of the pick.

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
        if self.dead and self.dead[0] <= a < self.dead[1]:
            return []
        if self.bad and resampler_first and self.bad[0] <= a < self.bad[1]:
            return []
        count = int(round((b - a) * RATE))
        return [(_level(a + i / RATE),) for i in range(count)]


def _read(sound, start, end):
    gaps = []
    env = SEQ._envelope(sound, start, end, lambda s: None, gaps)
    return env, gaps


class TestEmptyPieceInTheMiddle(unittest.TestCase):

    def test_a_piece_the_resampler_leaves_empty_is_read_another_way(self):
        good, _ = _read(FakeSound(100.0), 0.0333, 100.0)
        broken, gaps = _read(FakeSound(100.0, bad=(20.0, 80.0)), 0.0333, 100.0)
        self.assertEqual(gaps, [])
        self.assertEqual(len(broken), len(good))
        self.assertGreater(len(broken), 9900)               # the whole sound, not the first 20 s
        self.assertEqual(broken, good)

    def test_the_silence_after_the_empty_piece_is_found(self):
        env, gaps = _read(FakeSound(100.0, bad=(20.0, 80.0)), 0.0333, 100.0)
        runs = SIL.find_silences(env, SEQ.WINDOW_S, -40.0, 0.3, 0.1, 0.2)
        self.assertEqual(gaps, [])
        self.assertEqual(len(runs), 1)
        self.assertAlmostEqual(runs[0][0], 39.97 + 0.1, delta=0.1)       # 40 s, less the strip's start
        self.assertAlmostEqual(runs[0][1], 59.97 - 0.1, delta=0.1)

    def test_a_strip_with_a_small_start_offset_on_a_long_sound(self):
        # the real case: 0.0333 s start, the 20 s pieces run on into the broken band and out of it again
        sound = FakeSound(130.0, bad=(2.0, 129.0))
        env, gaps = _read(sound, 0.0333, 130.0)
        self.assertEqual(gaps, [])
        self.assertEqual(len(env), int((130.0 - 0.0333) / SEQ.WINDOW_S))


class TestAPieceThatCannotBeRead(unittest.TestCase):

    def test_it_is_loud_and_listed_never_silent(self):
        env, gaps = _read(FakeSound(100.0, dead=(40.0, 61.0)), 0.0333, 100.0)
        self.assertEqual(len(gaps), 1)
        self.assertAlmostEqual(gaps[0][0], 40.0333, places=3)
        self.assertGreater(gaps[0][1], 59.0)
        self.assertEqual(len(env), 9996)                    # the envelope still covers the whole sound
        self.assertEqual(SIL.find_silences(env, SEQ.WINDOW_S, -40.0, 0.3, 0.1, 0.2), [])

    def test_unreadable_to_the_end_is_not_quiet_to_the_end(self):
        # the old loop took an empty piece for the end: everything after counted as quiet (one silence to the end)
        env, _gaps = _read(FakeSound(100.0, dead=(20.0, 100.0)), 0.0333, 100.0)
        self.assertGreaterEqual(len(env), 9990)
        self.assertEqual(SIL.find_silences(env, SEQ.WINDOW_S, -40.0, 0.3, 0.1, 0.2), [])

    def test_the_real_end_of_the_sound_still_ends_the_read(self):
        env, gaps = _read(FakeSound(50.0), 0.0333, 70.0)    # the strip is 20 s longer than its sound
        self.assertEqual(gaps, [])
        self.assertLess(len(env), 5000)

    def test_a_sound_that_reads_fine_gives_what_it_gave_before(self):
        env, gaps = _read(FakeSound(45.0), 0.0, 45.0)
        self.assertEqual(gaps, [])
        self.assertEqual(len(env), 4500)

    def test_the_note_names_the_stretch(self):
        text = SEQ._unread_note("talk", [(2060.0, 2080.0), (2080.0, 2100.0)])
        self.assertIn("2 stretches", text)
        self.assertIn("34:20 to 34:40", text)
        self.assertIn("left alone", text)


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

    def test_nothing_found_says_it_too(self):
        out, _ = self._run([], None, problems=[self.NOTE])
        self.assertEqual(out["status"], "nothing")
        self.assertIn("could not be read", out["message"])

    def test_make_short_guard_refuses_to_take_almost_all_of_the_pick(self):
        out, applied = self._run([(1, 1395)], (1, 1396), max_share=0.6, min_keep_s=3.0)   # a 46 s pick, 1 frame left
        self.assertEqual(out["status"], "too_much")
        self.assertEqual(applied, [])
        self.assertIn("not done", out["message"])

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


if __name__ == "__main__":
    unittest.main()
