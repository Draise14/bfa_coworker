# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The loudness reader's additions for Level Voice (#697), ``wand/sequencer.py``: made-up sound only.

* ``_envelope(..., peaks=...)``: the largest sample of every window, read at the file's own rate and channels
  (cut first, as the reader does), in step with the envelope, also over a chunk boundary; 1.0 (full scale) where
  nothing could be read;
* ``mix``: how far the mono mix reads above the power of the channels (3 dB for the same sound on both);
* ``_envelope_steps``: the same read as a generator (Esc between pieces), and ``_warm_steps`` filling the cache
  so that ``_analyse`` does not read again;
* Remove Silences' own read is unchanged: it still asks for no peaks.

Run with::

    python -m unittest discover -s tests -p "test_level_reader_697.py" -v
"""

__all__ = ()

import unittest
from types import SimpleNamespace
from unittest import mock

import test_wand_remove_silences as W

RATE = 8000
NATIVE = 16000
SEQ = W._load_sequencer(W._fake_bpy(False))

try:
    import numpy  # noqa: F401  # pylint: disable=unused-import
    HAVE_NUMPY = True
except ImportError:
    HAVE_NUMPY = False


def _amp(t: float) -> float:
    return 0.02 if t < 25.0 else 0.4          # quiet speech, then louder from 25 s (a chunk boundary is at 20 and 40)


class Stereo:
    """A two-channel sound at 16 kHz.  ``rechannel(1).resample(RATE)`` gives its mono mix at 8 kHz (the sum of
    the channels, as audaspace does); without them ``data()`` is the file's own samples (a list of (left, right))."""

    def __init__(self, seconds, right=0.5, dead=None, window=None, steps=()):
        self.seconds, self.right, self.dead, self.window, self.steps = seconds, right, dead, window, steps
        self.specs, self.length = (float(NATIVE), 2), int(seconds * NATIVE)

    def _next(self, step, window=None):
        return Stereo(self.seconds, self.right, self.dead, window or self.window, self.steps + (step,))

    def rechannel(self, _n):
        return self._next("rechannel")

    def resample(self, _rate, *_q):
        return self._next("resample")

    def limit(self, start, end):
        base = self.window[0] if self.window else 0.0
        return self._next("limit", (base + start, base + end))

    def _sample(self, t, i):
        a = _amp(t)
        return a if i % 2 == 0 else -a          # alternating, so the largest sample of a window is its amplitude

    def data(self):
        a, b = self.window if self.window else (0.0, self.seconds)
        b = min(b, self.seconds)
        if b <= a or (self.dead and a < self.dead[1] and b > self.dead[0] and "resample" not in self.steps):
            return []
        mono = "resample" in self.steps
        rate = RATE if mono else NATIVE
        count = int(round((b - a) * rate))
        out = []
        for i in range(count):
            left = self._sample(a + i / rate, i)
            out.append((left * (1.0 + self.right),) if mono else (left, left * self.right))
        return numpy.array(out) if HAVE_NUMPY else out


def _read(sound, start, end, **kw):
    peaks, mix = [], {}
    env = SEQ._envelope(sound, start, end, lambda s: None, peaks=peaks, mix=mix, **kw)
    return env, peaks, mix


class TestPeaks(unittest.TestCase):

    def test_peaks_are_one_per_window_and_the_largest_sample_of_any_channel(self):
        env, peaks, _mix = _read(Stereo(8.0, right=0.5), 0.0, 8.0)
        self.assertEqual(len(peaks), len(env))
        self.assertEqual(len(env), 800)
        for value in (peaks[0], peaks[400], peaks[799]):
            self.assertAlmostEqual(value, 0.02, places=6)     # the left channel's sample, not the mono mix's 0.03

    def test_the_peaks_follow_the_level_over_a_chunk_boundary(self):
        env, peaks, _mix = _read(Stereo(45.0), 0.0, 45.0)
        self.assertEqual(len(peaks), len(env))
        self.assertAlmostEqual(peaks[2498], 0.02, places=6)
        self.assertAlmostEqual(peaks[2501], 0.4, places=6)     # the step at 25 s, after the chunk edge at 20 s
        self.assertAlmostEqual(peaks[4499], 0.4, places=6)

    def test_a_strip_that_starts_a_fraction_of_a_sample_in_is_read_the_same(self):
        env, peaks, _mix = _read(Stereo(30.0), 1 / 30, 30.0)
        self.assertEqual(len(peaks), len(env))
        self.assertAlmostEqual(peaks[100], 0.02, places=6)
        self.assertAlmostEqual(peaks[2600], 0.4, places=6)

    def test_what_the_file_cannot_give_natively_counts_as_full_scale(self):
        sound = Stereo(60.0, dead=(20.0, 40.0))        # the native read of the piece 20..40 s comes back empty
        _env, peaks, _mix = _read(sound, 0.0, 60.0)
        self.assertEqual(peaks[500], 0.02)
        self.assertEqual(peaks[3000], 1.0)
        self.assertEqual(peaks[3999], 1.0)
        self.assertEqual(peaks[4001], 0.4)           # read again after the dead piece

    def test_the_envelope_is_the_same_with_and_without_peaks(self):
        sound = Stereo(30.0)
        plain = SEQ._envelope(sound, 0.0, 30.0, lambda s: None)
        with_peaks, _p, _m = _read(sound, 0.0, 30.0)
        self.assertEqual(plain, with_peaks)

    @unittest.skipUnless(HAVE_NUMPY, "the mix is worked out with numpy")
    def test_the_mix_says_how_far_the_mono_mix_reads_above_the_channels(self):
        _env, _peaks, mix = _read(Stereo(8.0, right=1.0), 0.0, 8.0)         # the same sound on both channels
        self.assertAlmostEqual(SEQ._mix_db(mix), 3.01, places=1)
        _env, _peaks, mix = _read(Stereo(8.0, right=0.0), 0.0, 8.0)         # one channel only
        self.assertAlmostEqual(SEQ._mix_db(mix), 0.0, places=1)
        self.assertEqual(SEQ._mix_db({}), 0.0)
        self.assertEqual(SEQ._mix_db(None), 0.0)


class TestSteps(unittest.TestCase):

    def test_the_generator_yields_the_seconds_read_and_returns_the_envelope(self):
        steps = SEQ._envelope_steps(Stereo(45.0), 0.0, 45.0)
        seen, result = [], None
        while True:
            try:
                seen.append(next(steps))
            except StopIteration as done:
                result = done.value
                break
        self.assertEqual(seen, [20.0, 40.0, 45.0])
        self.assertEqual(result, SEQ._envelope(Stereo(45.0), 0.0, 45.0, lambda s: None))

    def test_dropping_the_generator_stops_the_read(self):
        sound = Stereo(100.0)
        reads = []
        original = SEQ._piece
        with mock.patch.object(SEQ, "_piece", side_effect=lambda *a, **k: reads.append(a[1]) or original(*a, **k)):
            steps = SEQ._envelope_steps(sound, 0.0, 100.0)
            next(steps)
            steps.close()                              # Esc: nothing more is read
        self.assertEqual(reads, [0.0])


class TestWarm(unittest.TestCase):

    def setUp(self):
        SEQ._ENVELOPES.clear()
        SEQ._UNREAD.clear()
        SEQ._PEAKS.clear()
        SEQ._MIX.clear()
        self.addCleanup(SEQ._ENVELOPES.clear)
        self.addCleanup(SEQ._PEAKS.clear)
        self.addCleanup(SEQ._MIX.clear)
        self.addCleanup(SEQ._UNREAD.clear)
        self.sound = SimpleNamespace(name="talk", sound=SimpleNamespace(), sound_offset=0.0, select=True)
        self.scene = SimpleNamespace(render=SimpleNamespace(fps=30, fps_base=1.0))
        self.read = Stereo(45.0)
        patch = mock.patch.multiple(SEQ, _source=lambda snd: (("k", 1), self.read), _retimed=lambda *a: False,
                                    _left=lambda s: 1, _right=lambda s: 1351, _content_start=lambda s: 1)
        patch.start()
        self.addCleanup(patch.stop)

    def test_warming_reads_a_piece_at_a_time_and_analyse_then_reads_nothing(self):
        got = list(SEQ._warm_steps(self.scene, [self.sound], True))
        self.assertEqual([g[3:] for g in got], [(1, 1)] * len(got))
        self.assertEqual(got[-1][0], got[-1][1])                       # all of it read
        self.assertTrue(SEQ._cached(("k", 1, 0.0, 45.0), True))
        with mock.patch.object(SEQ, "_envelope", side_effect=AssertionError("read again")):
            infos, problems, _blocked = SEQ._analyse(self.scene, [self.sound], None, False, peaks=True)
        self.assertEqual(problems, [])
        self.assertEqual(len(infos[0]["peaks"]), len(infos[0]["env"]))
        self.assertIn("mix_db", infos[0])
        self.assertEqual(infos[0]["gaps"], [])

    def test_a_cache_without_peaks_is_read_again_for_peaks_only(self):
        infos, _p, _b = SEQ._analyse(self.scene, [self.sound], None, False)           # Remove Silences' read
        self.assertIsNone(infos[0]["peaks"])
        self.assertFalse(SEQ._cached(("k", 1, 0.0, 45.0), True))
        infos, _p, _b = SEQ._analyse(self.scene, [self.sound], None, False, peaks=True)
        self.assertEqual(len(infos[0]["peaks"]), len(infos[0]["env"]))

    def test_a_warm_read_that_is_already_cached_yields_nothing(self):
        SEQ._analyse(self.scene, [self.sound], None, False, peaks=True)
        self.assertEqual(list(SEQ._warm_steps(self.scene, [self.sound], True)), [])


if __name__ == "__main__":
    unittest.main()
