# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Level Voice's plan (#697), ``wand/level_plan.py``: made-up envelopes only, no Blender.

The whole-strip gain (the standard's gated loudness of the speech), the riding around it, the limit, the peak
protection, a pause taking the lower gain, ramps beside the words, touching sentences, the dead band, a quiet
recording (thresholds relative), no transcript, an unreadable stretch, two speakers, the preview lines.

Run with::

    python -m unittest discover -s tests -p "test_level_plan_697.py" -v
"""

__all__ = ()

import bisect
import importlib
import math
import sys
import types
import unittest
from pathlib import Path

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = "bfacw_level_plan_697_pkg"
if _PKG not in sys.modules:
    _pkg = types.ModuleType(_PKG)
    _pkg.__path__ = [str(_ADDON)]
    sys.modules[_PKG] = _pkg
LP = importlib.import_module(_PKG + ".wand.level_plan")

W = 0.01        # one window = 10 ms
PAUSE = -80.0   # the room, far below any sentence


def talk(*parts):
    """``(env, peaks, sentences)`` from ``(seconds of pause, seconds of speech, dB, peak dB)`` parts: speech
    is a flat level (the peak is the loudest window), a pause the room at -80 dB."""
    env, peaks, sentences, t = [], [], [], 0.0
    for pause, speech, level, peak in parts:
        env.extend([PAUSE] * int(round(pause / W)))
        peaks.extend([10 ** (PAUSE / 20)] * int(round(pause / W)))
        t += pause
        count = int(round(speech / W))
        env.extend([level] * count)
        peaks.extend([10 ** (peak / 20)] * count)
        sentences.append((t, t + speech))
        t += speech
    return env, peaks, sentences


def run(parts, **kwargs):
    env, peaks, sentences = talk(*parts)
    return LP.plan(sentences, env, peaks, **kwargs), sentences


def gain_at(keys, t):
    """The curve's value at second *t*: linear between keys, held outside them."""
    if not keys:
        return 0.0
    if t <= keys[0][0]:
        return keys[0][1]
    for (t0, g0), (t1, g1) in zip(keys, keys[1:]):
        if t0 <= t <= t1:
            return g0 if t1 == t0 else g0 + (g1 - g0) * (t - t0) / (t1 - t0)
    return keys[-1][1]


class TestWholeStrip(unittest.TestCase):

    def test_one_sentence_goes_to_the_target(self):
        plan, _ = run([(1.0, 2.0, -26.0, -12.0)], target_db=-16.0)
        row = plan.sentences[0]
        self.assertAlmostEqual(row["level"], -26.0, places=3)
        self.assertAlmostEqual(plan.stats["overall"], 10.0, places=3)
        self.assertAlmostEqual(row["gain"], 10.0, places=3)

    def test_the_strips_level_is_the_gated_mean_of_its_sentences(self):
        # -20 and -30 dB: mean power -22.6 dB; the -30 block is inside the 10 dB gate and counts
        plan, _ = run([(1.0, 2.0, -20.0, -30.0), (1.0, 2.0, -30.0, -40.0)], target_db=-16.0)
        self.assertAlmostEqual(plan.stats["strip_level"], -22.596, places=2)
        self.assertAlmostEqual(plan.stats["overall"], 6.596, places=2)

    def test_a_very_quiet_sentence_is_outside_the_relative_gate_of_the_strip_but_still_measured(self):
        plan, _ = run([(1.0, 2.0, -20.0, -30.0), (1.0, 2.0, -45.0, -50.0)], target_db=-16.0)
        self.assertAlmostEqual(plan.stats["strip_level"], -20.0, places=2)      # the -45 dB sentence is under the gate
        self.assertAlmostEqual(plan.sentences[1]["level"], -45.0, places=2)    # but it has a level of its own

    def test_the_whole_strip_gain_is_not_held_by_a_boost_limit(self):
        plan, _ = run([(1.0, 2.0, -45.0, -30.0)], target_db=-16.0, max_change_db=12.0)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 29.0, places=2)      # +29 dB: only the peak could hold it

    def test_the_peak_holds_the_whole_strip_gain(self):
        plan, _ = run([(1.0, 2.0, -26.0, -6.0)], target_db=-16.0)             # +10 wanted, only 5 dB to -1 dBFS
        self.assertAlmostEqual(plan.sentences[0]["gain"], 5.0, places=3)
        self.assertEqual(plan.sentences[0]["why"], "peak")
        self.assertEqual(plan.stats["limited_peak"], 1)

    def test_a_peak_over_the_ceiling_is_never_cut_below_0_db(self):
        plan, _ = run([(1.0, 2.0, -26.0, -0.2)], target_db=-16.0)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 0.0, places=3)

    def test_with_the_switch_off_the_strip_keeps_its_loudness(self):
        plan, _ = run([(1.0, 2.0, -20.0, -12.0), (1.0, 2.0, -30.0, -12.0)], target_db=-16.0, raise_whole=False)
        self.assertEqual(plan.stats["overall"], 0.0)
        self.assertAlmostEqual(plan.sentences[0]["gain"] + plan.sentences[0]["level"],
                               plan.sentences[1]["gain"] + plan.sentences[1]["level"], places=2)       # evened out
        self.assertAlmostEqual(plan.sentences[0]["gain"] + plan.sentences[0]["level"], plan.stats["strip_level"], places=2)

    def test_the_strips_own_volume_counts(self):
        plan, _ = run([(1.0, 2.0, -26.0, -14.0)], target_db=-16.0, base_db=6.0)
        self.assertAlmostEqual(plan.sentences[0]["level"], -20.0, places=3)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 4.0, places=3)

    def test_the_channel_offset_moves_the_loudness_not_the_peak(self):
        plan, _ = run([(1.0, 2.0, -26.0, -12.0)], target_db=-16.0, level_offset_db=-3.0)
        self.assertAlmostEqual(plan.sentences[0]["level"], -29.0, places=3)
        self.assertAlmostEqual(plan.sentences[0]["peak"], -12.0, places=3)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 11.0, places=3)

    def test_measure_keeps_the_gaps_between_words_in_the_power(self):
        env = [-20.0] * 50 + [-60.0] * 20 + [-20.0] * 50          # two words and a breath between them
        level, _peak = LP.measure(env, None, 0.0, 1.2, W)
        self.assertLess(level, -20.0)
        self.assertGreater(level, -24.0)

    def test_measure_on_a_flat_level_is_that_level(self):
        level, peak = LP.measure([-23.0] * 300, [0.1] * 300, 0.0, 3.0, W)
        self.assertAlmostEqual(level, -23.0, places=3)
        self.assertAlmostEqual(peak, -20.0, places=3)
        self.assertEqual(LP.measure([-90.0] * 300, None, 0.0, 3.0, W), (None, None))


class TestRiding(unittest.TestCase):

    def test_sentences_are_moved_around_the_strips_level(self):
        plan, _ = run([(1.0, 2.0, -20.0, -30.0), (1.0, 2.0, -30.0, -40.0)], target_db=-16.0)
        for row in plan.sentences:                                  # both end at the target
            self.assertAlmostEqual(row["level"] + row["gain"], -16.0, places=2)

    def test_the_riding_is_held_to_the_limit_and_says_so(self):
        plan, _ = run([(1.0, 4.0, -20.0, -30.0), (1.0, 2.0, -42.0, -50.0)], target_db=-16.0, max_change_db=6.0)
        quiet = plan.sentences[1]
        self.assertEqual(quiet["why"], "limit")
        self.assertAlmostEqual(quiet["gain"], plan.stats["overall"] + 6.0, places=2)
        self.assertEqual(plan.stats["at_limit"], 1)
        wider, _ = run([(1.0, 4.0, -20.0, -30.0), (1.0, 2.0, -42.0, -50.0)], target_db=-16.0, max_change_db=30.0)
        self.assertEqual(wider.stats["at_limit"], 0)
        self.assertAlmostEqual(wider.sentences[1]["level"] + wider.sentences[1]["gain"], -16.0, places=2)

    def test_strength_zero_is_only_the_whole_strip_gain(self):
        plan, _ = run([(1.0, 2.0, -20.0, -12.0), (1.0, 2.0, -30.0, -22.0)], target_db=-16.0, strength=0.0)
        gains = {round(r["gain"], 3) for r in plan.sentences}
        self.assertEqual(len(gains), 1)
        self.assertAlmostEqual(gains.pop(), plan.stats["overall"], places=3)
        self.assertEqual(len(plan.keys), 1)                         # one steady gain: one key

    def test_strength_zero_without_the_switch_changes_nothing(self):
        plan, _ = run([(1.0, 2.0, -26.0, -12.0), (1.0, 2.0, -10.0, -4.0)], strength=0.0, raise_whole=False)
        self.assertEqual([s["gain"] for s in plan.sentences], [0.0, 0.0])
        self.assertEqual(plan.keys, [])

    def test_strength_100_reaches_the_level_and_50_half_way(self):
        parts = [(1.0, 2.0, -20.0, -30.0), (1.0, 2.0, -30.0, -40.0)]
        full, _ = run(parts, strength=1.0, target_db=-16.0)
        half, _ = run(parts, strength=0.5, target_db=-16.0)
        spread = lambda p: abs((p.sentences[0]["level"] + p.sentences[0]["gain"]) - (p.sentences[1]["level"] + p.sentences[1]["gain"]))
        self.assertAlmostEqual(spread(full), 0.0, places=2)
        self.assertAlmostEqual(spread(half), 5.0, places=2)

    def test_a_stray_word_in_the_room_is_left_alone(self):
        plan, _ = run([(1.0, 2.0, -26.0, -12.0), (1.0, 0.5, -78.0, -60.0)])
        self.assertEqual(plan.sentences[1]["kind"], "quiet")
        self.assertAlmostEqual(plan.sentences[1]["gain"], plan.sentences[0]["gain"], places=3)

    def test_what_is_left_alone_is_relative_to_the_strip(self):
        # -69 dB is above the standard's -70 dB gate, but 44 dB under a strip at -25: not speech
        plan, _ = run([(1.0, 3.0, -25.0, -12.0), (1.0, 1.0, -69.0, -55.0)])
        self.assertEqual(plan.sentences[1]["kind"], "quiet")
        quiet_strip, _ = run([(1.0, 3.0, -60.0, -45.0), (1.0, 1.0, -69.0, -55.0)])      # on a quiet recording it is speech
        self.assertEqual(quiet_strip.sentences[1]["kind"], "level")

    def test_the_same_input_gives_the_same_keys(self):
        parts = [(0.4, 1.3, -31.0, -14.0), (1.9, 0.7, -22.0, -9.0), (0.2, 2.2, -27.0, -13.0)]
        a, _ = run(parts)
        b, _ = run(parts)
        self.assertEqual(a.keys, b.keys)
        self.assertEqual(a.stats, b.stats)


class TestTheCurve(unittest.TestCase):

    def test_a_pause_takes_the_lower_gain_and_the_ramp_sits_beside_the_louder_sentence(self):
        # the first sentence is the one that goes up the most (quiet): high gain; the second needs less
        plan, s = run([(1.0, 2.0, -34.0, -22.0), (4.0, 2.0, -22.0, -10.0), (4.0, 2.0, -22.0, -10.0)], target_db=-16.0,
                      max_change_db=12.0)
        g0, g1 = plan.sentences[0]["gain"], plan.sentences[1]["gain"]
        self.assertGreater(g0, g1 + 2.0)
        mid = (s[0][1] + s[1][0]) / 2
        self.assertAlmostEqual(gain_at(plan.keys, mid), g1, places=2)                       # the lower, in the pause
        self.assertAlmostEqual(gain_at(plan.keys, s[0][1] + 0.05), g0, places=2)            # the higher holds past its words
        ramp = [k for k in plan.keys if s[0][1] < k[0] < s[1][0]]
        self.assertAlmostEqual(ramp[0][0], s[0][1] + LP.RAMP_OFFSET_S, places=3)            # ~0.1 s off the words, not mid-pause

    def test_when_the_next_sentence_is_the_louder_the_ramp_ends_before_it(self):
        plan, s = run([(1.0, 2.0, -22.0, -10.0), (4.0, 2.0, -34.0, -22.0), (4.0, 2.0, -34.0, -22.0)], target_db=-16.0)
        g0, g1 = plan.sentences[0]["gain"], plan.sentences[1]["gain"]
        self.assertLess(g0 + 2.0, g1)
        self.assertAlmostEqual(gain_at(plan.keys, (s[0][1] + s[1][0]) / 2), g0, places=2)
        ramp = [k for k in plan.keys if s[0][1] < k[0] < s[1][0]]
        self.assertAlmostEqual(ramp[-1][0], s[1][0] - LP.RAMP_OFFSET_S, places=3)

    def test_ramps_never_click_and_are_never_inside_words(self):
        parts = [(0.4 + 0.1 * i, 1.0 + 0.2 * i, -34.0 + 3 * (i % 5), -14.0) for i in range(30)]
        plan, s = run(parts)
        self.assertGreater(len(plan.keys), 10)
        times = [t for t, _g in plan.keys]
        self.assertEqual(times, sorted(times))
        for (t0, g0), (t1, g1) in zip(plan.keys, plan.keys[1:]):
            if g0 != g1 and t1 - t0 < LP.MIN_RAMP_S - 1e-6:       # only across a pause shorter than the ramp
                self.assertTrue(any(a <= t0 + 1e-6 and t1 - 1e-6 <= b for a, b in zip([x[1] for x in s], [x[0] for x in s[1:]])))
        for t, _g in plan.keys[1:]:
            self.assertTrue(all(not (a + 1e-6 < t < b - 1e-6) for a, b in s), t)

    def test_a_short_pause_is_ramped_across(self):
        plan, s = run([(0.5, 1.0, -34.0, -22.0), (0.3, 1.0, -20.0, -10.0)])
        t1, t2 = plan.keys[1][0], plan.keys[2][0]
        self.assertGreaterEqual(t1, s[0][1] - 1e-6)
        self.assertLessEqual(t2, s[1][0] + 1e-6)

    def test_touching_sentences_share_one_gain_even_15_dB_apart(self):
        plan, s = run([(1.0, 1.0, -30.0, -20.0), (0.05, 1.0, -15.0, -5.0), (3.0, 1.0, -22.0, -12.0)], target_db=-16.0)
        self.assertEqual(plan.sentences[0]["gain"], plan.sentences[1]["gain"])
        self.assertGreater(abs(plan.sentences[0]["want"] - plan.sentences[1]["want"]), 10.0)
        for t, _g in plan.keys:                                    # no key in the touching boundary
            self.assertFalse(s[0][1] - 0.01 < t < s[1][0] + 0.01 and t != plan.keys[0][0], t)

    def test_gains_within_the_dead_band_share_one_gain_and_no_keys_between_them(self):
        parts = [(0.5, 1.0, -26.0, -12.0), (0.5, 1.0, -27.2, -12.0), (0.5, 1.0, -25.2, -12.0), (0.5, 1.0, -26.6, -12.0)]
        plan, _ = run(parts)
        self.assertEqual(len(plan.keys), 1)
        self.assertEqual(len({round(r["gain"], 6) for r in plan.sentences}), 1)
        self.assertEqual(LP.HYSTERESIS_DB, 2.0)

    def test_a_drift_is_followed_step_by_step(self):
        parts = [(0.5, 1.0, -20.0 - 1.1 * i, -12.0) for i in range(6)]
        plan, _ = run(parts)
        gains = [r["gain"] for r in plan.sentences]
        self.assertEqual(gains, sorted(gains))
        self.assertGreaterEqual(len(set(round(g, 6) for g in gains)), 3)

    def test_a_group_keeps_every_member_under_its_peak_limit(self):
        parts = [(0.5, 1.0, -26.0, -12.0), (0.5, 1.0, -26.5, -10.8)]
        plan, _ = run(parts, target_db=-16.0)
        self.assertEqual(len(plan.keys), 1)
        for row in plan.sentences:
            self.assertLessEqual(row["peak"] + row["gain"], LP.CEILING_DB + 1e-6)

    def test_lead_in_and_tail_hold_the_gain_of_the_sentence_beside_them(self):
        plan, s = run([(5.0, 1.0, -30.0, -20.0), (4.0, 1.0, -22.0, -10.0)])
        self.assertAlmostEqual(gain_at(plan.keys, 0.0), plan.sentences[0]["gain"], places=3)
        self.assertAlmostEqual(gain_at(plan.keys, s[1][1] + 30.0), plan.sentences[1]["gain"], places=3)

    def test_a_curve_that_changes_nothing_has_no_keys(self):
        plan, _ = run([(1.0, 2.0, -16.0, -6.0), (1.0, 2.0, -16.2, -6.0)], target_db=-16.0)
        self.assertEqual(plan.keys, [])


class TestLoudSoundsBetweenSentences(unittest.TestCase):
    """The peak limit holds in the pauses too: a laugh the transcript has no word for is not boosted into clipping."""

    def _with_event(self, event_peak=-3.0, event_at=1.5, event_len=0.2, event_db=-30.0):
        env, peaks, sentences = talk((0.5, 2.0, -28.0, -14.0), (3.0, 2.0, -28.0, -14.0))
        first = int(round((sentences[0][1] + event_at) / W))
        for k in range(first, first + int(round(event_len / W))):
            env[k] = event_db
            peaks[k] = 10 ** (event_peak / 20)
        return env, peaks, sentences

    def test_a_loud_sound_in_a_pause_gets_a_dip_and_stays_under_the_ceiling(self):
        env, peaks, sentences = self._with_event()
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        self.assertEqual(plan.stats["dips"], 1)
        for k, peak in enumerate(peaks):
            gain = gain_at(plan.keys, (k + 0.5) * W)
            self.assertLessEqual(20 * math.log10(peak) + gain, LP.CEILING_DB + 0.02, k)
        self.assertAlmostEqual(gain_at(plan.keys, sentences[0][1] + 1.6), 2.0, places=1)
        self.assertAlmostEqual(gain_at(plan.keys, sentences[0][1] + 0.5), 12.0, places=1)
        self.assertAlmostEqual(gain_at(plan.keys, sentences[1][0] + 0.5), 12.0, places=1)

    def test_the_dip_is_ramped_not_a_step(self):
        env, peaks, sentences = self._with_event()
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        times = [t for t, _g in plan.keys]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(set(round(t, 6) for t in times)), len(times))
        self.assertEqual(sorted({round(g, 3) for _t, g in plan.keys}), [2.0, 12.0])
        for (t0, g0), (t1, g1) in zip(plan.keys, plan.keys[1:]):
            if g0 != g1:
                self.assertGreaterEqual(t1 - t0, LP.MIN_RAMP_S - 1e-6)

    def test_a_dip_is_at_least_two_frames_wide_so_a_frame_by_frame_reading_cannot_miss_it(self):
        env, peaks, sentences = self._with_event(event_len=0.01)
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        low = [t for t, g in plan.keys if abs(g - 2.0) < 1e-6]
        self.assertGreaterEqual(low[-1] - low[0], 2.0 / 24.0)             # the bottom lasts over two frames at 24 fps
        for fps in (24.0, 30.0, 60.0):                                    # any frame-by-frame reading stays under the ceiling
            for k in range(int(sentences[0][1] * fps), int(sentences[1][0] * fps)):
                t = k / fps
                w = min(int(t / W), len(peaks) - 1)
                self.assertLessEqual(20 * math.log10(peaks[w]) + gain_at(plan.keys, t), LP.CEILING_DB + 0.02, (fps, t))

    def test_a_sound_that_fits_needs_no_dip(self):
        env, peaks, sentences = self._with_event(event_peak=-18.0)
        self.assertEqual(LP.plan(sentences, env, peaks, target_db=-16.0).stats["dips"], 0)

    def test_a_sound_already_over_the_ceiling_is_not_cut_below_0_db(self):
        env, peaks, sentences = self._with_event(event_peak=-0.3)
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        self.assertAlmostEqual(gain_at(plan.keys, sentences[0][1] + 1.6), 0.0, places=2)

    def test_the_strips_own_volume_counts_for_the_dip_too(self):
        env, peaks, sentences = self._with_event(event_peak=-9.0)
        plan = LP.plan(sentences, env, peaks, target_db=-16.0, base_db=6.0)
        self.assertAlmostEqual(gain_at(plan.keys, sentences[0][1] + 1.6), 2.0, places=1)

    def test_a_click_just_outside_the_words_is_a_short_dip_not_a_cap_on_the_sentence(self):
        env, peaks, sentences = talk((1.0, 2.0, -28.0, -20.0))
        k = int(round(sentences[0][0] / W)) - 5
        peaks[k] = 10 ** (-6.0 / 20)
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 12.0, places=2)      # the sentence keeps its gain
        self.assertEqual(plan.sentences[0]["why"], "")
        self.assertEqual(plan.stats["dips"], 1)
        self.assertLessEqual(-6.0 + gain_at(plan.keys, (k + 0.5) * W), LP.CEILING_DB + 0.02)

    def test_guard_leaves_keys_alone_without_a_boost_or_without_peaks(self):
        keys = [(1.0, -3.0), (5.0, -6.0)]
        self.assertEqual(LP.guard(keys, [1.0] * 700, W, -1.0), (keys, 0))
        self.assertEqual(LP.guard([(1.0, 6.0)], [], W, -1.0), ([(1.0, 6.0)], 0))
        self.assertEqual(LP.guard([], [1.0], W, -1.0), ([], 0))


class TestExpandKeys(unittest.TestCase):
    """A volume is a factor and Blender interpolates it linearly: a ramp is cut into small steps in dB."""

    def test_a_ramp_is_cut_into_steps_of_3_db_and_keeps_its_ends(self):
        out = LP.expand_keys([(1.0, 20.0), (2.0, 20.0), (2.3, 4.0), (5.0, 4.0)])
        self.assertEqual(out[0], (1.0, 20.0))
        self.assertEqual(out[-1], (5.0, 4.0))
        ramp = [k for k in out if 2.0 <= k[0] <= 2.3]
        self.assertEqual(len(ramp), 7)                              # 16 dB in steps of at most 3
        for (t0, g0), (t1, g1) in zip(out, out[1:]):
            self.assertLessEqual(abs(g1 - g0), 3.0 + 1e-9)
            self.assertGreater(t1, t0)

    def test_flat_stretches_and_small_steps_are_untouched(self):
        keys = [(1.0, 5.0), (2.0, 5.0), (2.5, 7.0)]
        self.assertEqual(LP.expand_keys(keys), keys)
        self.assertEqual(LP.expand_keys([]), [])

    def test_playing_the_factor_linearly_stays_within_a_fifth_of_a_dB_of_the_plan_and_never_below_it(self):
        keys = LP.expand_keys([(0.0, 20.27), (0.3333, 4.56)])
        times = [t for t, _g in keys]
        worst = 0.0
        for i in range(0, 334):
            t = i / 1000.0
            j = max(1, min(len(keys) - 1, bisect.bisect_right(times, t)))
            (t0, g0), (t1, g1) = keys[j - 1], keys[j]
            amp = 10 ** (g0 / 20) + (10 ** (g1 / 20) - 10 ** (g0 / 20)) * (t - t0) / (t1 - t0)
            planned = 20.27 + (4.56 - 20.27) * t / 0.3333
            error = 20 * math.log10(amp) - planned
            worst = max(worst, abs(error))
            self.assertGreaterEqual(error, -0.01)
        self.assertLess(worst, 0.25)
        plain = [(0.0, 10 ** (20.27 / 20)), (0.3333, 10 ** (4.56 / 20))]      # the unexpanded ramp: 3 dB high in the middle
        mid = (plain[0][1] + plain[1][1]) / 2
        self.assertGreater(20 * math.log10(mid) - (20.27 + 4.56) / 2, 3.0)


class TestSpeakersAndGaps(unittest.TestCase):

    def test_two_speakers_each_get_their_own_whole_strip_gain_and_end_at_the_target(self):
        host, hs = run([(1.0, 2.0, -24.0, -10.0), (1.0, 2.0, -25.0, -10.0)], target_db=-16.0)
        guest, gs = run([(1.0, 2.0, -38.0, -22.0), (1.0, 2.0, -37.0, -22.0)], target_db=-16.0)
        self.assertGreater(guest.stats["overall"], host.stats["overall"] + 10.0)
        for plan in (host, guest):
            for row in plan.sentences:
                self.assertLess(abs(row["level"] + row["gain"] - (-16.0)), 1.1)

    def test_an_unreadable_stretch_gets_no_change(self):
        env, peaks, sentences = talk((1.0, 2.0, -26.0, -12.0), (1.0, 2.0, -26.0, -12.0), (1.0, 2.0, -26.0, -12.0))
        gap = (sentences[1][0] + 0.5, sentences[1][0] + 1.0)
        plan = LP.plan(sentences, env, peaks, gaps=[gap])
        self.assertEqual([r["kind"] for r in plan.sentences], ["level", "unread", "level"])
        self.assertAlmostEqual(plan.sentences[1]["gain"], 0.0)
        self.assertAlmostEqual(gain_at(plan.keys, (sentences[1][0] + sentences[1][1]) / 2), 0.0, places=3)
        self.assertAlmostEqual(gain_at(plan.keys, sentences[0][0]), 10.0, places=3)
        self.assertEqual(plan.stats["unread"], 1)

    def test_sentences_outside_the_envelope_are_dropped_not_guessed(self):
        env, peaks, sentences = talk((1.0, 2.0, -26.0, -12.0))
        self.assertEqual(len(LP.plan(sentences + [(500.0, 502.0)], env, peaks).sentences), 1)

    def test_no_peaks_means_no_peak_limit(self):
        env, _peaks, sentences = talk((1.0, 2.0, -26.0, -2.0))
        self.assertAlmostEqual(LP.plan(sentences, env, None).sentences[0]["gain"], 10.0, places=3)

    def test_nothing_to_measure_changes_nothing(self):
        plan = LP.plan([], [-30.0] * 100, None)
        self.assertEqual((plan.keys, plan.sentences), ([], []))
        self.assertEqual(plan.stats["overall"], 0.0)


class TestWithoutATranscript(unittest.TestCase):

    def test_phrases_are_the_stretches_between_pauses(self):
        env, _peaks, sentences = talk((0.5, 2.0, -25.0, -10.0), (1.0, 1.5, -30.0, -10.0), (0.6, 0.0001, -90.0, -90.0))
        found = LP.phrases(env, W, min_pause_s=0.4)
        self.assertEqual(len(found), 2)
        for (a, b), (s, e) in zip(found, sentences):
            self.assertAlmostEqual(a, s, delta=0.02)
            self.assertAlmostEqual(b, e, delta=0.02)

    def test_the_threshold_follows_the_recording_not_a_fixed_number(self):
        quiet = [-85.0] * 100 + [-52.0] * 200 + [-85.0] * 100 + [-52.0] * 200 + [-85.0] * 100
        self.assertEqual(len(LP.phrases(quiet, W)), 2)                      # speech at -52 dB, found
        self.assertEqual(LP.phrases(quiet, W, threshold_db=-40.0), [])      # a fixed -40 dB would hear nothing
        self.assertAlmostEqual(LP.phrase_threshold([-60.0] * 100 + [-25.0] * 100), -50.0, places=1)
        self.assertEqual(LP.phrase_threshold([]), -40.0)

    def test_a_short_pause_does_not_split_a_phrase(self):
        env, _p, _s = talk((0.5, 2.0, -25.0, -10.0), (0.2, 2.0, -25.0, -10.0))
        self.assertEqual(len(LP.phrases(env, W, -40.0, 0.4)), 1)

    def test_a_blip_is_not_a_phrase_and_all_quiet_is_none(self):
        env, _p, _s = talk((2.0, 0.05, -25.0, -10.0), (2.0, 0.0001, -90.0, -90.0))
        self.assertEqual(LP.phrases(env, W, -40.0, 0.4), [])
        self.assertEqual(LP.phrases([-80.0] * 500, W, -40.0), [])
        self.assertEqual(LP.phrases([], W), [])

    def test_the_phrases_can_be_levelled(self):
        env, peaks, _s = talk((0.5, 2.0, -30.0, -16.0), (1.0, 2.0, -20.0, -8.0))
        plan = LP.plan(LP.phrases(env, W), env, peaks, target_db=-16.0)
        self.assertEqual(len(plan.sentences), 2)
        self.assertGreater(plan.sentences[0]["gain"], plan.sentences[1]["gain"])


class TestTargetsAndText(unittest.TestCase):

    def test_targets_have_plain_names_and_numbers(self):
        self.assertEqual([(t[1], t[2]) for t in LP.TARGETS], [("Video sites", -14.0), ("Podcast", -16.0), ("Quiet", -20.0)])
        self.assertEqual(LP.target_for("PODCAST"), -16.0)
        self.assertEqual(LP.target_for("video sites"), -14.0)
        self.assertEqual(LP.target_for("Quiet (-20)"), -20.0)
        self.assertIsNone(LP.target_for("loud"))
        self.assertEqual(LP.target_label(-16.0), "Podcast (-16)")
        self.assertEqual(LP.target_label(-18.0), "-18 dB")

    def test_volume_from_gain(self):
        self.assertAlmostEqual(LP.db_to_volume(1.0, 6.0206), 2.0, places=3)
        self.assertAlmostEqual(LP.db_to_volume(0.5, 0.0), 0.5)
        self.assertEqual(LP.db_to_volume(50.0, 40.0), 100.0)
        self.assertEqual(LP.db_to_volume(0.0, 10.0), 0.0)

    def test_the_two_preview_lines(self):
        parts = [(0.5, 2.0, -40.0 + 4 * (i % 3), -50.0) for i in range(12)]
        plan, _ = run(parts, target_db=-16.0, max_change_db=3.0)
        whole, riding = LP.preview_lines(plan.stats, "Podcast (-16)")
        self.assertTrue(whole.startswith("Whole strip: +"), whole)
        self.assertIn("to reach Podcast (-16). Room noise comes up by the same.", whole)
        self.assertTrue(riding.startswith("Sentence by sentence: 12 sentences evened out"), riding)
        self.assertIn("held at the limit", riding)
        one = LP.preview_lines({"sentences": 1, "strength": 1.0, "overall": 19.4, "raise_whole": True}, "Podcast (-16)", "phrase")
        self.assertEqual(one[0], "Whole strip: +19 dB to reach Podcast (-16). Room noise comes up by the same.")
        self.assertIn("1 phrase evened out", one[1])
        many = LP.preview_lines({"sentences": 4, "strength": 1.0, "overall": 19.0, "raise_whole": True}, "Quiet (-20)",
                                overall=[19.0, 5.0])
        self.assertIn("+5 to +19 dB", many[0])
        off = LP.preview_lines({"sentences": 4, "strength": 1.0, "raise_whole": False}, "Quiet (-20)")
        self.assertIn("left as it is", off[0])
        self.assertEqual(LP.preview_lines({"sentences": 0, "raise_whole": True}, "x")[1], "No speech found to level.")
        self.assertIn("already at", LP.preview_lines({"sentences": 3, "strength": 1.0, "overall": 0.2, "raise_whole": True}, "x")[0])
        self.assertIn("goes down", LP.preview_lines({"sentences": 3, "strength": 1.0, "overall": -6.0, "raise_whole": True}, "x")[0])

    def test_the_stats_say_before_and_after(self):
        parts = [(0.5, 2.0, -40.0 + 4 * i, -20.0 + 2 * i) for i in range(8)]
        plan, _ = run(parts, target_db=-16.0, max_change_db=30.0)
        before, after = plan.stats["before"], plan.stats["after"]
        self.assertLess(after["p90"] - after["p10"], before["p90"] - before["p10"])


if __name__ == "__main__":
    unittest.main()
