# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Level Voice's plan (#697), ``wand/level_plan.py``: made-up envelopes only, no Blender.

A quiet sentence, a loud one, a peak that limits the boost, a long pause, a short pause, two speakers, no
transcript, an unreadable stretch, strength 0 and 100, the merge hysteresis, a sentence that is no speech, the
strip's own volume, the text of the preview line, and that the same input gives the same keys.

Run with::

    python -m unittest discover -s tests -p "test_level_plan_697.py" -v
"""

__all__ = ()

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


class TestOneSentence(unittest.TestCase):

    def test_a_quiet_sentence_comes_up_to_the_target(self):
        plan, _ = run([(1.0, 2.0, -26.0, -12.0)], target_db=-16.0)
        row = plan.sentences[0]
        self.assertAlmostEqual(row["level"], -26.0, places=3)
        self.assertAlmostEqual(row["gain"], 10.0, places=3)
        self.assertEqual(row["why"], "")

    def test_a_loud_sentence_goes_down(self):
        plan, _ = run([(1.0, 2.0, -8.0, -2.0)], target_db=-16.0)
        self.assertAlmostEqual(plan.sentences[0]["gain"], -8.0, places=3)

    def test_the_boost_is_capped_and_says_so(self):
        plan, _ = run([(1.0, 2.0, -40.0, -25.0)], target_db=-16.0)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 12.0, places=3)
        self.assertEqual(plan.sentences[0]["why"], "boost")
        self.assertEqual(plan.stats["limited_boost"], 1)
        wider, _ = run([(1.0, 2.0, -40.0, -25.0)], target_db=-16.0, max_boost_db=20.0)
        self.assertAlmostEqual(wider.sentences[0]["gain"], 20.0, places=3)

    def test_the_cut_is_capped(self):
        plan, _ = run([(1.0, 2.0, 0.0, -0.5)], target_db=-16.0, max_cut_db=6.0)
        self.assertAlmostEqual(plan.sentences[0]["gain"], -6.0, places=3)
        self.assertEqual(plan.sentences[0]["why"], "cut")

    def test_a_peak_limits_the_boost(self):
        # +10 dB wanted, but the loudest sample is at -6 dBFS: only 5 dB up to the -1 dB ceiling
        plan, _ = run([(1.0, 2.0, -26.0, -6.0)], target_db=-16.0)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 5.0, places=3)
        self.assertEqual(plan.sentences[0]["why"], "peak")
        self.assertEqual(plan.stats["limited_peak"], 1)
        self.assertLessEqual(plan.sentences[0]["peak"] + plan.sentences[0]["gain"], LP.CEILING_DB + 1e-6)

    def test_a_peak_never_turns_a_sentence_down_that_needed_no_cut(self):
        plan, _ = run([(1.0, 2.0, -26.0, -0.2)], target_db=-16.0)        # already over the ceiling: left as it is
        self.assertAlmostEqual(plan.sentences[0]["gain"], 0.0, places=3)

    def test_strength_zero_changes_nothing_and_writes_no_keys(self):
        plan, _ = run([(1.0, 2.0, -26.0, -12.0), (1.0, 2.0, -10.0, -4.0)], strength=0.0)
        self.assertEqual([s["gain"] for s in plan.sentences], [0.0, 0.0])
        self.assertEqual(plan.keys, [])

    def test_strength_100_reaches_the_target_and_50_half_way(self):
        full, _ = run([(1.0, 2.0, -28.0, -14.0)], target_db=-16.0, strength=1.0)
        half, _ = run([(1.0, 2.0, -28.0, -14.0)], target_db=-16.0, strength=0.5)
        self.assertAlmostEqual(full.sentences[0]["gain"], 12.0, places=3)
        self.assertAlmostEqual(half.sentences[0]["gain"], 6.0, places=3)

    def test_the_strips_own_volume_counts(self):
        # a strip already played 6 dB up: its sentences are 6 dB louder than the file, so 6 dB less is needed
        plan, _ = run([(1.0, 2.0, -26.0, -14.0)], target_db=-16.0, base_db=6.0)
        self.assertAlmostEqual(plan.sentences[0]["level"], -20.0, places=3)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 4.0, places=3)

    def test_the_channel_offset_moves_the_loudness_not_the_peak(self):
        # the mono mix of a voice on both channels reads 3 dB high: the caller passes -3 and the peak stays
        plan, _ = run([(1.0, 2.0, -26.0, -12.0)], target_db=-16.0, level_offset_db=-3.0)
        self.assertAlmostEqual(plan.sentences[0]["level"], -29.0, places=3)
        self.assertAlmostEqual(plan.sentences[0]["peak"], -12.0, places=3)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 11.0, places=3)

    def test_loudness_ignores_the_gaps_between_words(self):
        env = [-20.0] * 50 + [-60.0] * 20 + [-20.0] * 50       # two words and a breath between them
        level, _peak = LP.measure(env, None, 0.0, 1.2, W)
        self.assertAlmostEqual(level, -20.0, places=2)

    def test_a_stray_word_in_the_room_is_left_alone(self):
        plan, _ = run([(1.0, 2.0, -26.0, -12.0), (1.0, 0.5, -78.0, -60.0)])
        self.assertEqual(plan.sentences[1]["kind"], "quiet")
        self.assertEqual(plan.stats["quiet"], 1)
        self.assertAlmostEqual(plan.sentences[1]["gain"], plan.sentences[0]["gain"], places=3)   # holds the neighbour's gain


class TestTheCurve(unittest.TestCase):

    def test_two_keys_at_a_change_and_the_ramp_sits_in_the_pause(self):
        plan, s = run([(1.0, 2.0, -30.0, -16.0), (3.0, 2.0, -22.0, -10.0)], target_db=-16.0)
        self.assertEqual(len(plan.keys), 3)
        (t0, g0), (t1, g1), (t2, g2) = plan.keys
        self.assertAlmostEqual(t0, s[0][0])
        self.assertAlmostEqual(g0, 12.0, places=3)                 # +14 wanted, capped at +12
        self.assertGreaterEqual(t1, s[0][1])                       # the ramp starts after the first sentence
        self.assertLessEqual(t2, s[1][0])                          # and ends before the second
        self.assertAlmostEqual(g1, 12.0, places=3)
        self.assertAlmostEqual(g2, 6.0, places=3)
        self.assertAlmostEqual((t1 + t2) / 2, (s[0][1] + s[1][0]) / 2, places=3)    # centred in the pause

    def test_a_long_pause_ramps_over_the_minimum_time_not_the_whole_pause(self):
        plan, s = run([(0.5, 1.0, -30.0, -20.0), (10.0, 1.0, -20.0, -10.0)])
        t1, t2 = plan.keys[1][0], plan.keys[2][0]
        self.assertAlmostEqual(t2 - t1, abs(plan.keys[2][1] - plan.keys[1][1]) / LP.RAMP_DB_PER_S, places=3)
        self.assertGreaterEqual(t2 - t1, LP.MIN_RAMP_S - 1e-9)

    def test_the_pause_holds_the_gain_of_the_sentence_beside_it(self):
        plan, s = run([(0.5, 1.0, -30.0, -20.0), (10.0, 1.0, -20.0, -10.0)])
        self.assertAlmostEqual(gain_at(plan.keys, s[0][1] + 2.0), plan.sentences[0]["gain"], places=3)
        self.assertAlmostEqual(gain_at(plan.keys, s[1][0] - 2.0), plan.sentences[1]["gain"], places=3)
        self.assertAlmostEqual(gain_at(plan.keys, 0.0), plan.sentences[0]["gain"], places=3)       # before the first
        self.assertAlmostEqual(gain_at(plan.keys, s[1][1] + 30.0), plan.sentences[1]["gain"], places=3)   # after the last

    def test_a_short_pause_is_ramped_across(self):
        plan, s = run([(0.5, 1.0, -30.0, -20.0), (0.08, 1.0, -20.0, -10.0)])
        t1, t2 = plan.keys[1][0], plan.keys[2][0]
        self.assertAlmostEqual(t1, s[0][1], places=3)
        self.assertAlmostEqual(t2, s[1][0], places=3)
        for t, _g in plan.keys:                                    # never inside a sentence's speech
            self.assertTrue(all(not (a + 1e-6 < t < b - 1e-6) for a, b in s), t)

    def test_no_key_is_inside_a_sentence(self):
        parts = [(0.4 + 0.1 * i, 1.0 + 0.2 * i, -34.0 + 3 * (i % 5), -14.0) for i in range(30)]
        plan, s = run(parts)
        self.assertGreater(len(plan.keys), 10)
        for t, _g in plan.keys[1:]:
            self.assertTrue(all(not (a + 1e-6 < t < b - 1e-6) for a, b in s), t)
        times = [t for t, _g in plan.keys]
        self.assertEqual(times, sorted(times))

    def test_sentences_within_a_dB_share_one_gain_and_no_keys_between_them(self):
        parts = [(0.5, 1.0, -26.0, -12.0), (0.5, 1.0, -26.4, -12.0), (0.5, 1.0, -25.7, -12.0), (0.5, 1.0, -26.2, -12.0)]
        plan, _ = run(parts)
        self.assertEqual(len(plan.keys), 1)                        # one gain all through
        self.assertEqual(len({round(r["gain"], 6) for r in plan.sentences}), 1)

    def test_a_drift_does_not_chain_into_one_group(self):
        # 0.6 dB steps: a chain would hide a 3 dB walk; the group is held to 1 dB from first to last
        parts = [(0.5, 1.0, -20.0 - 0.6 * i, -12.0) for i in range(6)]
        plan, _ = run(parts)
        self.assertGreater(len(plan.keys), 3)
        gains = [r["gain"] for r in plan.sentences]
        self.assertEqual(gains, sorted(gains))                # the walk is followed, step by step
        self.assertGreaterEqual(len(set(round(g, 6) for g in gains)), 3)
        self.assertLess(plan.sentences[0]["gain"], plan.sentences[-1]["gain"] - 2.0)      # and the drift is followed

    def test_a_group_keeps_every_member_under_its_peak_limit(self):
        parts = [(0.5, 1.0, -26.0, -12.0), (0.5, 1.0, -26.5, -10.8)]     # the second may only come up 9.8 dB, the first wants 10
        plan, _ = run(parts, target_db=-16.0)
        self.assertEqual(len(plan.keys), 1)
        for row in plan.sentences:
            self.assertLessEqual(row["peak"] + row["gain"], LP.CEILING_DB + 1e-6)

    def test_the_same_input_gives_the_same_keys(self):
        parts = [(0.4, 1.3, -31.0, -14.0), (1.9, 0.7, -22.0, -9.0), (0.2, 2.2, -27.0, -13.0)]
        a, _ = run(parts)
        b, _ = run(parts)
        self.assertEqual(a.keys, b.keys)
        self.assertEqual(a.stats, b.stats)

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
        for k, peak in enumerate(peaks):                            # no window passes the ceiling, anywhere
            gain = gain_at(plan.keys, (k + 0.5) * W)
            self.assertLessEqual(20 * math.log10(peak) + gain, LP.CEILING_DB + 0.02, k)
        t = sentences[0][1] + 1.6
        self.assertAlmostEqual(gain_at(plan.keys, t), 2.0, places=1)         # -3 dBFS up to -1: 2 dB fit
        self.assertAlmostEqual(gain_at(plan.keys, sentences[0][1] + 0.5), 12.0, places=1)    # before the dip: as planned
        self.assertAlmostEqual(gain_at(plan.keys, sentences[1][0] + 0.5), 12.0, places=1)    # after it: as planned

    def test_the_dip_is_ramped_not_a_step(self):
        env, peaks, sentences = self._with_event()
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        times = [t for t, _g in plan.keys]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(set(round(t, 6) for t in times)), len(times))
        gains = sorted({round(g, 3) for _t, g in plan.keys})
        self.assertEqual(gains, [2.0, 12.0])                          # plateau and dip: the ramps run between their keys
        for (t0, g0), (t1, g1) in zip(plan.keys, plan.keys[1:]):
            if g0 != g1:
                self.assertGreaterEqual(t1 - t0, LP.MIN_RAMP_S - 1e-6)    # never a click

    def test_a_sound_that_fits_needs_no_dip(self):
        env, peaks, sentences = self._with_event(event_peak=-18.0)
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        self.assertEqual(plan.stats["dips"], 0)

    def test_a_sound_already_over_the_ceiling_is_not_cut_below_0_db(self):
        env, peaks, sentences = self._with_event(event_peak=-0.3)
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        self.assertAlmostEqual(gain_at(plan.keys, sentences[0][1] + 1.6), 0.0, places=2)

    def test_the_strips_own_volume_counts_for_the_dip_too(self):
        env, peaks, sentences = self._with_event(event_peak=-9.0)         # at volume x2 (+6 dB) it is at -3 dBFS
        plan = LP.plan(sentences, env, peaks, target_db=-16.0, base_db=6.0)
        self.assertAlmostEqual(gain_at(plan.keys, sentences[0][1] + 1.6), 2.0, places=1)

    def test_a_peak_just_outside_the_words_still_limits_the_sentence(self):
        # the transcript's times are not exact: a loud start 0.05 s before the first word counts
        env, peaks, sentences = talk((1.0, 2.0, -28.0, -20.0))
        k = int(round(sentences[0][0] / W)) - 5
        peaks[k] = 10 ** (-6.0 / 20)
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 5.0, places=2)
        self.assertEqual(plan.sentences[0]["why"], "peak")

    def test_guard_leaves_keys_alone_without_a_boost_or_without_peaks(self):
        keys = [(1.0, -3.0), (5.0, -6.0)]
        self.assertEqual(LP.guard(keys, [1.0] * 700, W, -1.0), (keys, 0))
        self.assertEqual(LP.guard([(1.0, 6.0)], [], W, -1.0), ([(1.0, 6.0)], 0))
        self.assertEqual(LP.guard([], [1.0], W, -1.0), ([], 0))

    def test_the_preview_line_mentions_the_dips(self):
        env, peaks, sentences = self._with_event()
        plan = LP.plan(sentences, env, peaks, target_db=-16.0)
        self.assertIn("1 loud sound between sentences kept under full scale", LP.preview_line(plan.stats))


class TestSpeakersAndGaps(unittest.TestCase):

    def test_two_speakers_end_at_the_same_level(self):
        host, hs = run([(1.0, 2.0, -24.0, -10.0), (1.0, 2.0, -25.0, -10.0)], target_db=-16.0)
        guest, gs = run([(1.0, 2.0, -28.0, -18.0), (1.0, 2.0, -27.0, -18.0)], target_db=-16.0)
        for plan in (host, guest):
            for row in plan.sentences:
                self.assertLess(abs(row["level"] + row["gain"] - (-16.0)), 1.1)
        spread = [r["level"] + r["gain"] for r in host.sentences + guest.sentences]
        self.assertLess(max(spread) - min(spread), 1.1)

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
        plan = LP.plan(sentences + [(500.0, 502.0)], env, peaks)
        self.assertEqual(len(plan.sentences), 1)

    def test_no_peaks_means_no_peak_limit(self):
        env, _peaks, sentences = talk((1.0, 2.0, -26.0, -2.0))
        plan = LP.plan(sentences, env, None)
        self.assertAlmostEqual(plan.sentences[0]["gain"], 10.0, places=3)


class TestWithoutATranscript(unittest.TestCase):

    def test_phrases_are_the_stretches_between_pauses(self):
        env, _peaks, sentences = talk((0.5, 2.0, -25.0, -10.0), (1.0, 1.5, -30.0, -10.0), (0.6, 0.0001, -90.0, -90.0))
        found = LP.phrases(env, W, threshold_db=-40.0, min_pause_s=0.4)
        self.assertEqual(len(found), 2)
        for (a, b), (s, e) in zip(found, sentences):
            self.assertAlmostEqual(a, s, delta=0.02)
            self.assertAlmostEqual(b, e, delta=0.02)

    def test_a_short_pause_does_not_split_a_phrase(self):
        env, _p, _s = talk((0.5, 2.0, -25.0, -10.0), (0.2, 2.0, -25.0, -10.0))
        self.assertEqual(len(LP.phrases(env, W, -40.0, 0.4)), 1)

    def test_a_blip_is_not_a_phrase_and_all_quiet_is_none(self):
        env, _p, _s = talk((2.0, 0.05, -25.0, -10.0), (2.0, 0.0001, -90.0, -90.0))
        self.assertEqual(LP.phrases(env, W, -40.0, 0.4), [])
        self.assertEqual(LP.phrases([-80.0] * 500, W), [])
        self.assertEqual(LP.phrases([], W), [])

    def test_the_phrases_can_be_levelled(self):
        env, peaks, _s = talk((0.5, 2.0, -30.0, -16.0), (1.0, 2.0, -20.0, -8.0))
        found = LP.phrases(env, W)
        plan = LP.plan(found, env, peaks, target_db=-16.0)
        self.assertEqual(len(plan.sentences), 2)
        self.assertGreater(plan.sentences[0]["gain"], plan.sentences[1]["gain"])


class TestTargetsAndText(unittest.TestCase):

    def test_targets_have_plain_names_and_numbers(self):
        self.assertEqual([(t[1], t[2]) for t in LP.TARGETS], [("Video sites", -14.0), ("Podcast", -16.0), ("Quiet", -20.0)])
        self.assertEqual(LP.target_for("PODCAST"), -16.0)
        self.assertEqual(LP.target_for("video sites"), -14.0)
        self.assertEqual(LP.target_for("Quiet (-20)"), -20.0)
        self.assertIsNone(LP.target_for("loud"))

    def test_volume_from_gain(self):
        self.assertAlmostEqual(LP.db_to_volume(1.0, 6.0206), 2.0, places=3)
        self.assertAlmostEqual(LP.db_to_volume(0.5, 0.0), 0.5)
        self.assertEqual(LP.db_to_volume(50.0, 40.0), 100.0)        # a Sequencer strip's volume stops at 100
        self.assertEqual(LP.db_to_volume(0.0, 10.0), 0.0)

    def test_the_preview_line(self):
        parts = [(0.5, 2.0, -31.0 + 0.5 * (i % 3) * 6, -14.0 if i % 4 else -8.0) for i in range(12)]
        plan, _ = run(parts, target_db=-16.0)
        line = LP.preview_line(plan.stats)
        self.assertIn("12 sentences", line)
        self.assertIn("mostly from", line)
        self.assertIn("levelled to -16 dB", line)
        self.assertIn("largest boost +", line)
        self.assertIn("limited by a peak", line)
        self.assertIn("1 phrase", LP.preview_line({"sentences": 1, "measured": 1, "target": -16.0, "largest_boost": 3.0,
                                                   "largest_cut": 0.0}, "phrase"))
        self.assertEqual(LP.preview_line({"sentences": 0}), "No speech found to level")

    def test_the_stats_say_before_and_after(self):
        parts = [(0.5, 2.0, -40.0 + 4 * i, -20.0 + 2 * i) for i in range(8)]
        plan, _ = run(parts, target_db=-16.0)
        before, after = plan.stats["before"], plan.stats["after"]
        self.assertLess(after["p90"] - after["p10"], before["p90"] - before["p10"])


if __name__ == "__main__":
    unittest.main()
