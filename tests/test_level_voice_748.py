# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Level Voice, #748: Headroom (the plan, the settings, the tool), the settings the dialog remembers, Level Voice and
Remove Levelling as one group in the Video panel and the Strip menu, Remove Levelling polling false unless a selected
strip carries Level Voice's tag.

Run with::

    python -m unittest discover -s tests -p "test_level_voice_748.py" -v
"""

__all__ = ()

import math
import types
import unittest
from unittest import mock

import test_level_plan_697 as P
import test_level_voice_697 as T
import test_level_voice_ops_697 as O
import test_wand_remove_silences as W

LP = P.LP
LV = T.LV
OPS = O.OPS


def _headroom(db):
    return -db


class TestHeadroomPlan(unittest.TestCase):

    def test_the_standard_choice_is_the_ceiling_of_before(self):
        self.assertEqual(LP.DEFAULT_HEADROOM_DB, 1.0)
        self.assertEqual(LP.CEILING_DB, -1.0)
        self.assertEqual([(i, v) for i, _l, v, _t in LP.HEADROOMS], [("STANDARD", 1.0), ("SAFE", 3.0), ("EXTRA", 6.0)])
        self.assertEqual(LP.headroom_for("SAFE"), 3.0)
        self.assertEqual(LP.headroom_for("nonsense"), 1.0)
        for _ident, _label, value, tip in LP.HEADROOMS:
            self.assertIn("{:g} dB".format(value), tip)                      # the dB is in the tooltip
            self.assertIn("raised past", tip)                                 # it says what it does: nothing is turned down

    def test_a_sentence_is_held_to_what_keeps_its_loudest_sample_under_the_headroom(self):
        parts = [(1.0, 2.0, -26.0, -6.0)]                                     # +10 dB wanted; the peak is at -6 dB
        for headroom, gain in ((1.0, 5.0), (3.0, 3.0), (6.0, 0.0)):
            plan, _ = P.run(parts, target_db=-16.0, ceiling_db=_headroom(headroom))
            self.assertAlmostEqual(plan.sentences[0]["gain"], gain, places=3, msg=headroom)
            self.assertEqual(plan.sentences[0]["why"], "peak")
            self.assertEqual(plan.stats["headroom"], headroom)

    def test_the_dips_between_sentences_follow_the_headroom_too(self):
        env, peaks, sentences = P.TestLoudSoundsBetweenSentences()._with_event()      # a -3 dB event between sentences
        for headroom in (1.0, 3.0):
            plan = LP.plan(sentences, env, peaks, target_db=-16.0, ceiling_db=_headroom(headroom))
            for k, peak in enumerate(peaks):
                t = (k + 0.5) * P.W
                self.assertLessEqual(20 * math.log10(peak) + P.gain_at(plan.keys, t), -headroom + 0.02, (headroom, k))
        plan = LP.plan(sentences, env, peaks, target_db=-16.0, ceiling_db=-6.0)       # already over -6: never cut below 0 dB
        self.assertGreaterEqual(min(g for _t, g in plan.keys), -1e-9)

    def test_a_stereo_file_with_a_loud_strip_volume_stays_under_every_headroom(self):
        # The recording of #748 (2 minutes of a stereo file, both channels nearly the same): the loudest sample of any
        # channel is 0.2117 (-13.5 dB), the mixdown after Level Voice peaked at -1.0 dB with nothing at full scale.  The
        # plan works on the loudest sample of any channel (what a mixdown clips on), not on the sum of the channels
        # (what the Sequencer's waveform draws: 6 dB higher, so red from -6 dB up).
        peak_db = 20.0 * math.log10(0.2117)
        parts = [(0.5, 2.0, -40.0, peak_db), (0.5, 2.0, -36.0, peak_db - 4.0), (0.5, 2.0, -44.0, peak_db - 9.0)]
        for base in (1.0, 4.21):                                                       # the strip's own volume
            base_db = 20.0 * math.log10(base)
            for headroom in (1.0, 3.0, 6.0):
                env, peaks, sentences = P.talk(*parts)
                plan = LP.plan(sentences, env, peaks, target_db=-16.0, base_db=base_db, level_offset_db=-3.0,
                               ceiling_db=_headroom(headroom))
                for k, peak in enumerate(peaks):
                    own = 20.0 * math.log10(peak) + base_db
                    heard = own + P.gain_at(plan.keys, (k + 0.5) * P.W)
                    self.assertLessEqual(heard, max(-headroom, own) + 0.02, (base, headroom, k))
                loudest = max(20.0 * math.log10(p) + base_db + P.gain_at(plan.keys, (k + 0.5) * P.W)
                              for k, p in enumerate(peaks))
                if base == 1.0:
                    self.assertLessEqual(loudest, -headroom + 0.02)
                    self.assertGreaterEqual(loudest, -headroom - 3.0)                  # and it does use the room it has

    def test_the_preview_says_how_many_were_held_back_by_the_headroom(self):
        plan, _ = P.run([(1.0, 2.0, -26.0, -6.0), (1.0, 2.0, -26.0, -6.0)], target_db=-16.0, ceiling_db=-3.0)
        lines = LP.preview_lines(plan.stats, "Podcast (-16)")
        self.assertIn("held back by the headroom (3 dB under full scale)", lines[1])
        self.assertNotIn("limited by a peak", lines[1])
        plain, _ = P.run([(1.0, 2.0, -20.0, -30.0)], target_db=-16.0)
        self.assertNotIn("headroom", LP.preview_lines(plain.stats, "Podcast (-16)")[1])


class TestHeadroomSettings(unittest.TestCase):

    def _prepared(self, peak):
        scene = T.Scene()
        strip = T.Strip(scene, "voice")
        info = T._info(strip, [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500, [peak] * 1100)
        with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])):
            return scene, LV.prepare(scene, [strip], None, False, sentences=[T._sentence(0.0, 5.0), T._sentence(6.0, 11.0)],
                                     media_key=lambda s: "k")

    def test_compute_passes_the_headroom_and_more_sentences_are_held_with_more_headroom(self):
        _scene, prepared = self._prepared(0.1)                               # -20 dB
        self.assertEqual(LV.LevelSettings().headroom_db, 1.0)
        held = []
        for headroom in (1.0, 3.0, 6.0):
            done = LV.compute(prepared, LV.LevelSettings(-16.0, 1.0, 12.0, True, headroom))
            self.assertEqual(done["stats"]["headroom"], headroom)
            held.append(done["stats"]["limited_peak"])
            for _item, plan in done["plans"]:
                for row in plan.sentences:
                    self.assertLessEqual(row["peak"] + row["gain"], -headroom + 1e-6)
        self.assertEqual(held, sorted(held))                                  # never fewer held with more headroom
        gains = [LV.compute(prepared, LV.LevelSettings(-16.0, 1.0, 12.0, True, h))["plans"][0][1].sentences[0]["gain"]
                 for h in (1.0, 3.0, 6.0)]
        self.assertEqual(gains, sorted(gains, reverse=True))
        self.assertGreater(gains[0], gains[2])

    def test_the_report_line_names_the_headroom(self):
        scene, prepared = self._prepared(0.5)
        done = LV.compute(prepared, LV.LevelSettings(-16.0, 1.0, 12.0, True, 3.0))
        applied = LV.apply(scene, done["plans"])
        self.assertIn("held back by the headroom (3 dB)", LV.report_line(applied, done["stats"], prepared))


class TestToolHeadroom(unittest.TestCase):

    def setUp(self):
        self.case = T.TestTool()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)

    def test_the_tool_takes_headroom_db_and_answers_with_it(self):
        out = self.case._call(strips=["voice"], headroom_db=3)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["headroom_db"], 3.0)
        out = self.case._call(strips=["voice"], action="level")
        self.assertEqual(out["headroom_db"], 1.0)                            # the default is today's -1 dB

    def test_a_headroom_outside_0_5_to_12_is_an_error(self):
        for value in (0.0, 0.4, 12.5, -3, "loud"):
            out = self.case._call(strips=["voice"], headroom_db=value)
            self.assertEqual(out["status"], "error", value)
            self.assertIn("headroom_db", out["message"])

    def test_the_mcp_tool_passes_it_on(self):
        from blmcp.tools import level_voice_toolcode as code
        self.assertEqual(code.Params().headroom_db, 1.0)
        seen = []
        fake = types.SimpleNamespace(tool_level_voice=lambda *args: seen.append(args) or {"status": "ok", "message": "x",
                                                                                           "headroom_db": args[6]})
        with mock.patch.object(code, "_level_wand", return_value=fake):
            out = code.main(code.Params(headroom_db=6.0))
        self.assertEqual(seen[0][6], 6.0)
        self.assertEqual(out.headroom_db, 6.0)


class TestRemembered(unittest.TestCase):

    def setUp(self):
        self.scene = T.Scene()

    def test_a_scene_remembers_what_it_was_given_and_nothing_else(self):
        self.assertEqual(LV.recall(self.scene), {})
        LV.remember(self.scene, {"target": "VIDEO", "strength": 40.0})
        self.assertEqual(LV.recall(self.scene), {"target": "VIDEO", "strength": 40.0})
        LV.forget_session()
        self.scene._props[LV.SETTINGS_PROP] = "not json"
        self.assertEqual(LV.recall(self.scene), {})
        self.scene._props[LV.SETTINGS_PROP] = "[1, 2]"
        self.assertEqual(LV.recall(self.scene), {})

    def test_a_run_remembers_the_options_and_the_dialog_opens_with_them(self):
        case = O.TestExecute()
        case.setUp()
        self.addCleanup(case.doCleanups)
        op = case._op()
        op.target, op.strength, op.max_change, op.raise_whole, op.headroom = "VIDEO", 60.0, 8.0, False, "SAFE"
        case._execute(op)
        kept = LV.recall(case.scene)
        self.assertEqual(kept, {"target": "VIDEO", "strength": 60.0, "max_change": 8.0, "raise_whole": False,
                                "headroom": "SAFE"})
        fresh = case._op()                                                    # a new session of the dialog: the defaults
        self.assertEqual((fresh.target, fresh.headroom), ("PODCAST", "STANDARD"))
        OPS._recall_into(fresh, case.scene)
        self.assertEqual(OPS._values_of(fresh), kept)
        self.assertEqual(fresh.scope, "SELECTED")                             # the scope follows the selection, not the memory

    def test_a_remembered_value_that_does_not_fit_is_left_out(self):
        LV.remember(self.scene, {"target": "LOUD", "headroom": "EXTRA", "strength": 400, "max_change": "x",
                                 "raise_whole": 1, "extra": 5})
        op = O.Op()
        OPS._recall_into(op, self.scene)
        self.assertEqual((op.target, op.headroom, op.strength, op.max_change, op.raise_whole),
                         ("PODCAST", "EXTRA", 100.0, 12.0, True))

    def test_a_failed_run_remembers_nothing(self):
        case = O.TestExecute()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.strips[0].keyframe_insert("volume", frame=4)                     # hand work: refused
        case._op().execute(types.SimpleNamespace())
        self.assertEqual(LV.recall(case.scene), {})

    def test_reset_to_defaults_puts_every_option_back_and_switches_itself_off(self):
        op = O.Op()
        op.target, op.strength, op.max_change, op.raise_whole, op.headroom = "QUIET", 10.0, 3.0, False, "EXTRA"
        op.reset_defaults = True
        OPS._reset_defaults(op, None)
        self.assertEqual(OPS._values_of(op), OPS.DEFAULTS)
        self.assertEqual(OPS.DEFAULTS["headroom"], "STANDARD")
        self.assertFalse(op.reset_defaults)
        op.target = "QUIET"
        OPS._reset_defaults(op, None)                                          # called with the switch off: nothing changes
        self.assertEqual(op.target, "QUIET")

    def test_the_dialog_offers_headroom_in_plain_words_with_the_db_in_the_tooltip(self):
        items = OPS._headroom_items()
        self.assertEqual([i[0] for i in items], ["STANDARD", "SAFE", "EXTRA"])
        self.assertEqual([i[1] for i in items], ["Standard (1 dB)", "Safe (3 dB)", "Extra Safe (6 dB)"])
        for item in items:
            self.assertEqual(len(item), 5)
            self.assertIn("dB under full scale", item[2])
        self.assertEqual(OPS.DEFAULTS["max_change"], LP.MAX_CHANGE_DB)

    def test_the_chat_tool_does_not_read_the_memory(self):
        case = T.TestTool()
        case.setUp()
        self.addCleanup(case.doCleanups)
        LV.remember(case.scene, {"headroom": "EXTRA", "target": "QUIET"})
        out = case._call(strips=["voice"])
        self.assertEqual((out["headroom_db"], out["target"]), (1.0, -16.0))


class TestRemoveOnlyWhenThereIsSomething(unittest.TestCase):

    def setUp(self):
        self.scene = T.Scene()
        self.scene.sequence_editor = types.SimpleNamespace(meta_stack=[], strips=self.scene.strips, channels=None)
        self.voice = T.Strip(self.scene, "voice", select=True)
        self.other = T.Strip(self.scene, "other", select=True)
        patch = mock.patch.object(OPS, "_scene", return_value=self.scene)
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(OPS._seq, "poll", return_value=True)
        patch.start()
        self.addCleanup(patch.stop)
        self.messages = []
        patch = mock.patch.object(OPS.BFACW_OT_level_remove, "poll_message_set", create=True,
                                  new=classmethod(lambda cls, text: self.messages.append(text)))
        patch.start()
        self.addCleanup(patch.stop)

    def _level(self, strip):
        strip["bfacw_level"] = '{"volume": 1.0, "keys": 3, "fp": "x"}'

    def _poll(self):
        return OPS.BFACW_OT_level_remove.poll(types.SimpleNamespace())

    def test_it_polls_false_with_the_reason_when_no_strip_has_levelling(self):
        self.assertFalse(self._poll())
        self.assertEqual(self.messages, ["No selected strip has levelling from Level Voice"])

    def test_it_polls_true_when_a_selected_sound_strip_carries_the_tag(self):
        self._level(self.voice)
        self.assertTrue(self._poll())
        self.assertEqual(self.messages, [])

    def test_a_tag_on_a_strip_that_is_not_selected_does_not_count(self):
        self._level(self.voice)
        self.voice.select = False
        self.assertFalse(self._poll())

    def test_a_selected_movie_counts_through_the_tagged_sound_that_goes_with_it(self):
        self._level(self.voice)
        self.voice.select = False
        movie = types.SimpleNamespace(type="MOVIE", select=True, name="clip")
        self.scene.strips.append(movie)
        with mock.patch.object(LV.seq, "_listen", return_value=[self.voice]) as listen:
            self.assertTrue(LV.has_levelling(self.scene))
        listen.assert_called_once_with([self.voice, movie], [movie])        # only the tagged sounds are looked through
        with mock.patch.object(LV.seq, "_listen", return_value=[]):
            self.assertFalse(LV.has_levelling(self.scene))

    def test_the_poll_reads_the_tag_and_not_the_curves(self):
        self._level(self.voice)
        with mock.patch.object(LV, "curve_of", side_effect=AssertionError("the curves were read")), \
                mock.patch.object(LV, "_channelbags", side_effect=AssertionError("the curves were read")):
            self.assertTrue(self._poll())

    def test_nothing_is_looked_up_when_no_sound_has_the_tag(self):
        movie = types.SimpleNamespace(type="MOVIE", select=True, name="clip")
        self.scene.strips.append(movie)
        with mock.patch.object(LV.seq, "_listen", side_effect=AssertionError("looked for partners")):
            self.assertFalse(LV.has_levelling(self.scene))

    def test_a_scene_without_strips_has_nothing_to_remove(self):
        self.scene.sequence_editor = None
        self.assertFalse(LV.has_levelling(self.scene))

    def test_it_takes_the_levelling_off_the_selected_strips_only(self):
        for strip in (self.voice, self.other):
            strip.volume = 1.0
        case = O.TestExecute()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case._execute(case._op())
        self.assertEqual(LV.state(case.scene, case.strips[0])[0], "ours")
        remove = OPS.BFACW_OT_level_remove.__new__(OPS.BFACW_OT_level_remove)
        remove.report = lambda kind, text: None
        remove.scope = "SELECTED"
        self.assertEqual(remove.execute(types.SimpleNamespace()), {'FINISHED'})         # the real _sounds, no mock
        self.assertEqual(LV.state(case.scene, case.strips[0])[0], "free")


class TestGroup(unittest.TestCase):
    """Level Voice and Remove Levelling are one group, between separators, in the panel and the Strip menu."""

    def setUp(self):
        self.seq = W._load_sequencer(W._fake_bpy(False))
        patch = mock.patch.object(self.seq, "_registered", return_value=True)
        patch.start()
        self.addCleanup(patch.stop)

    def _names(self, rows):
        return ["-" if r is None else r[0].split(".")[1] for r in rows]

    def test_the_group_sits_between_separators_and_remove_follows_level_voice(self):
        self.assertEqual(self._names(self.seq._rows()),
                         ["-", "level_voice", "level_remove", "-", "transcribe", "auto_captions", "open_transcript",
                          "open_captions", "transcript_remove_fillers", "-", "make_vertical"])

    def test_the_panel_entries_have_the_separators_in_both_layouts(self):
        marker = object()
        entries = self.seq._entries(marker)
        kinds = ["-" if e is marker else e.operator for e in entries]
        self.assertEqual(kinds[:6], [self.seq.SPEC.bl_idname, "-", "bfacw.level_voice", "bfacw.level_remove", "-",
                                     "bfacw.transcribe"])
        self.assertEqual(kinds.count("-"), 3)
        # the sidebar of Blender (a column of wide buttons) and the toolshelf of Bforartists (icons, or text in the
        # wide layout) are drawn from the same list
        self.assertIs(self.seq._entries()[1], self.seq.SEPARATOR)

    def test_the_strip_menu_follows_the_same_rows_and_the_submenus_come_after(self):
        calls = []

        class _Layout:
            operator_context = ""

            def separator(self):
                calls.append("-")

            def operator(self, idname, **kw):
                calls.append(idname + ("|" + kw["text"] if "text" in kw else ""))

            def menu(self, menu_id, **kw):
                calls.append("menu " + menu_id)
        self.seq._draw_strip_menu(types.SimpleNamespace(layout=_Layout()),
                                  types.SimpleNamespace(space_data=types.SimpleNamespace(view_type="SEQUENCER")))
        names = [c.split("|")[0] for c in calls]
        self.assertEqual(names[:7], ["-", self.seq.SPEC.bl_idname, "-", "bfacw.level_voice", "bfacw.level_remove", "-",
                                     "bfacw.transcribe"])
        self.assertIn("bfacw.level_remove|Remove Levelling", calls)             # no dots: it opens no dialog
        self.assertIn("bfacw.level_voice|Level Voice...", calls)
        self.assertTrue(all(c.startswith("menu ") for c in calls[-3:]))

    def test_without_level_voice_the_others_follow_remove_silences_as_before(self):
        self.seq._registered.side_effect = lambda name: name != "BFACW_OT_level_voice" and name != "BFACW_OT_level_remove"
        self.assertEqual(self._names(self.seq._rows())[0], "transcribe")
        self.seq._registered.side_effect = lambda name: name in ("BFACW_OT_level_voice", "BFACW_OT_level_remove")
        self.assertEqual(self._names(self.seq._rows()), ["-", "level_voice", "level_remove"])


class TestFollowUp(unittest.TestCase):
    """The review of #751: the dialog's Remove, Mono, what the headroom cannot do, undo and the memories."""

    def setUp(self):
        self.scene = T.Scene()
        self.scene.sequence_editor = types.SimpleNamespace(meta_stack=[], strips=self.scene.strips, channels=None)

    # -- the plan: held back, or already louder ---------------------------------------------------------

    def test_a_sentence_already_over_the_headroom_is_left_and_said_so_not_counted_as_held_back(self):
        plan, _ = P.run([(1.0, 2.0, -26.0, -0.2), (1.0, 2.0, -26.0, -6.0)], target_db=-16.0)
        first, second = plan.sentences
        self.assertEqual((first["why"], first["gain"]), ("over", 0.0))
        self.assertEqual(second["why"], "peak")
        self.assertEqual((plan.stats["over_headroom"], plan.stats["limited_peak"]), (1, 1))
        lines = LP.preview_lines(plan.stats, "Podcast (-16)")
        self.assertEqual(lines[2], "1 sentence was already louder than the headroom: left as it is.")
        self.assertIn("1 held back by the headroom", lines[1])
        two, _ = P.run([(1.0, 2.0, -26.0, -0.2), (1.0, 2.0, -26.0, -0.1)], target_db=-16.0, raise_whole=True)
        self.assertEqual(LP.preview_lines(two.stats, "Podcast (-16)")[2],
                         "2 sentences were already louder than the headroom: left as they are.")
        self.assertEqual(len(LP.preview_lines(P.run([(1.0, 2.0, -20.0, -30.0)])[0].stats, "x")), 2)     # none: no third line

    def test_a_member_held_by_its_neighbours_limit_is_not_counted_as_held_back(self):
        plan, _ = P.run([(0.5, 1.0, -26.0, -9.5), (0.5, 1.0, -26.0, -8.0)], target_db=-16.0)
        self.assertEqual(len(plan.keys), 1)                                   # one group, one gain
        first, second = plan.sentences
        self.assertAlmostEqual(first["gain"], second["gain"], places=6)
        self.assertAlmostEqual(second["gain"], 7.0, places=3)                 # the stricter neighbour's cap
        self.assertEqual((first["why"], second["why"]), ("", "peak"))
        self.assertEqual(plan.stats["limited_peak"], 1)

    def test_the_report_line_says_how_many_were_already_louder(self):
        scene = T.Scene()
        strip = T.Strip(scene, "voice")
        info = T._info(strip, [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500, [0.99] * 1100)
        with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])):
            prepared = LV.prepare(scene, [strip], None, False, sentences=[T._sentence(0.0, 5.0), T._sentence(6.0, 11.0)],
                                  media_key=lambda s: "k")
        done = LV.compute(prepared, LV.LevelSettings())
        self.assertEqual(done["stats"]["over_headroom"], 2)
        self.assertIn("2 already louder than the headroom, left as they are",
                      LV.report_line({"levelled": ["voice"], "keys": 3}, done["stats"], prepared))

    # -- Mono -----------------------------------------------------------------------------------------------

    def test_a_mono_sound_and_a_mono_mix_play_the_channels_added(self):
        # Measured on the strip of #748 (loudest channel 0.2117, channels added 0.4230): Mono ticked on the sound and a
        # stereo mix: 0.2991 (the sum less 3 dB); a mono mix: 0.4230.
        peaks, summed = [0.2117, 0.1], [0.4230, 0.2]
        strip = types.SimpleNamespace(sound=types.SimpleNamespace(use_mono=False))
        scene = types.SimpleNamespace(render=types.SimpleNamespace(ffmpeg=types.SimpleNamespace(audio_channels="STEREO")))
        self.assertEqual(LV._heard_peaks(scene, strip, peaks, summed), (peaks, False))
        strip.sound.use_mono = True
        got, used = LV._heard_peaks(scene, strip, peaks, summed)
        self.assertTrue(used)
        self.assertAlmostEqual(got[0], 0.2991, places=4)
        scene.render.ffmpeg.audio_channels = "MONO"
        got, used = LV._heard_peaks(scene, strip, peaks, summed)
        self.assertEqual((got, used), ([0.4230, 0.2], True))
        strip.sound.use_mono = False
        self.assertEqual(LV._heard_peaks(scene, strip, peaks, summed)[0], [0.4230, 0.2])
        self.assertEqual(LV._heard_peaks(scene, strip, peaks, None), (peaks, False))                 # a mono file

    def test_mono_on_keeps_standard_under_full_scale_where_the_channel_peak_alone_would_clip(self):
        peak_db = 20.0 * math.log10(0.2117)
        parts = [(0.5, 2.0, -40.0, peak_db), (0.5, 2.0, -36.0, peak_db - 4.0)]
        env, channel_peaks, sentences = P.talk(*parts)
        summed = [p * 2.0 for p in channel_peaks]                                   # the same sound on both channels
        strip = types.SimpleNamespace(sound=types.SimpleNamespace(use_mono=True))
        scene = types.SimpleNamespace(render=types.SimpleNamespace(ffmpeg=types.SimpleNamespace(audio_channels="STEREO")))
        heard, _used = LV._heard_peaks(scene, strip, channel_peaks, summed)
        top = max(20.0 * math.log10(p) for p in heard)
        self.assertAlmostEqual(top, peak_db + 3.0103, places=2)
        plain = LP.plan(sentences, env, channel_peaks, target_db=-16.0, level_offset_db=-3.0)
        safe = LP.plan(sentences, env, heard, target_db=-16.0, level_offset_db=-3.0)
        def loudest(plan, source):
            return max(20.0 * math.log10(source[k]) + P.gain_at(plan.keys, (k + 0.5) * P.W) for k in range(len(source)))
        self.assertGreater(loudest(plain, heard), -1.0)                          # what the channel peak alone let through
        self.assertLessEqual(loudest(safe, heard), -1.0 + 0.02)

    def test_prepare_uses_the_summed_peaks_for_a_mono_strip_and_says_so(self):
        strip = T.Strip(self.scene, "voice")
        strip.sound.use_mono = True
        info = T._info(strip, [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500, [0.2] * 1100)
        info["peaks_sum"] = [0.4] * 1100
        with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])):
            got = LV.prepare(self.scene, [strip], None, False, sentences=[T._sentence(0.0, 5.0)], media_key=lambda s: "k")
        item = got.items[0]
        self.assertAlmostEqual(item["peaks"][0], 0.4 * math.sqrt(0.5), places=6)
        self.assertEqual((item["stereo"], item["summed"]), (True, True))

    def test_the_waveform_note_is_for_stereo_strips_that_play_as_stereo_only(self):
        def note(peaks_sum, mono):
            strip = T.Strip(T.Scene(), "voice")
            strip.sound.use_mono = mono
            info = T._info(strip, [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500)
            info["peaks_sum"] = peaks_sum
            with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])):
                OPS._STATE["prepared"] = LV.prepare(strip.scene, [strip], None, False, sentences=[T._sentence(0.0, 5.0)],
                                                    media_key=lambda s: "k")
            layout = O.Layout()
            with mock.patch.object(OPS, "_wrapped", side_effect=lambda lay, text, width: lay.calls.append(("wrapped", (text,), {"text": text}))):
                OPS._draw_dialog(layout, O.Op())
            return [c[2]["text"] for c in layout.named("wrapped") if "waveform" in c[2]["text"]]
        self.addCleanup(OPS._clear_state)
        self.assertEqual(note([0.4] * 1100, False), ["A stereo strip's waveform can show red up to 6 dB before the mix clips."])
        self.assertEqual(note(None, False), [])                                  # a mono file
        self.assertEqual(note([0.4] * 1100, True), [])                           # Mono on: the mix is the sum, it can clip

    # -- the dialog's Remove button and the poll ------------------------------------------------------------

    def _tagged(self, name="voice", select=False):
        strip = T.Strip(self.scene, name, select=select)
        strip["bfacw_level"] = '{"volume": 1.0, "keys": 3, "fp": "x"}'
        return strip

    def test_the_dialog_passes_its_scope_to_the_remove_button(self):
        for scope in ("SELECTED", "EDIT"):
            op = O.Op()
            op.scope = scope
            layout = O.Layout()
            _s, prepared = O._prepared_for(self.scene, [self._tagged("t" + scope, True)])
            prepared.items[0]["kind"] = "ours"
            OPS._STATE["prepared"] = prepared
            with mock.patch.object(OPS, "_wrapped"), mock.patch.object(OPS, "_scene", return_value=self.scene):
                OPS._draw_dialog(layout, op)
            self.assertEqual(layout.scope, scope)                                # set on the button the dialog drew
            self.assertEqual(OPS._STATE["dialog_scope"], scope)
        OPS._clear_state()
        self.assertIsNone(OPS._STATE["dialog_scope"])

    def test_with_whole_edit_the_poll_asks_whether_any_strip_of_the_edit_has_levelling(self):
        self._tagged("away", select=False)
        T.Strip(self.scene, "plain", select=True)
        self.assertFalse(LV.has_levelling(self.scene))                             # the panel and the menu: a selection
        self.assertTrue(LV.has_levelling(self.scene, whole_edit=True))
        with mock.patch.object(OPS, "_scene", return_value=self.scene), mock.patch.object(OPS._seq, "poll", return_value=True), \
                mock.patch.object(OPS.BFACW_OT_level_remove, "poll_message_set", create=True, new=classmethod(lambda cls, t: None)):
            self.assertFalse(OPS.BFACW_OT_level_remove.poll(None))
            OPS._STATE["dialog_scope"] = "EDIT"
            self.addCleanup(OPS._clear_state)
            self.assertTrue(OPS.BFACW_OT_level_remove.poll(None))

    def test_remove_acts_on_the_scope_it_was_given(self):
        voice = self._tagged("voice", select=False)
        voice.volume = 3.0
        remove = OPS.BFACW_OT_level_remove.__new__(OPS.BFACW_OT_level_remove)
        remove.report = lambda kind, text: None
        remove.scope = "SELECTED"
        with mock.patch.object(OPS, "_scene", return_value=self.scene):
            self.assertEqual(remove.execute(types.SimpleNamespace()), {'CANCELLED'})   # nothing selected: nothing taken off
            remove.scope = "EDIT"
            remove.execute(types.SimpleNamespace())
        self.assertIsNone(voice.get("bfacw_level"))                                # whole edit: the stale tag went (no keys behind it)

    def test_a_tag_with_no_keys_behind_it_is_taken_off_so_the_button_goes_grey(self):
        voice = self._tagged("voice", select=True)
        self.assertTrue(LV.has_levelling(self.scene))
        self.assertFalse(LV.remove(self.scene, voice))                              # no curve: nothing to take off
        self.assertIsNone(voice.get("bfacw_level"))
        self.assertFalse(LV.has_levelling(self.scene))

    # -- the memories, undo, explicit properties -----------------------------------------------------------

    def test_an_undo_does_not_roll_the_remembered_settings_back(self):
        LV.remember(self.scene, {"headroom": "SAFE"})
        saved = self.scene._props[LV.SETTINGS_PROP]
        LV.remember(self.scene, {"headroom": "EXTRA"})
        self.scene._props[LV.SETTINGS_PROP] = saved                                 # Ctrl+Z: the property is back to the old run
        self.assertEqual(LV.recall(self.scene), {"headroom": "EXTRA"})              # the session copy is newer and wins
        self.scene._props.clear()                                                   # undo of the very first run
        self.assertEqual(LV.recall(self.scene), {"headroom": "EXTRA"})

    def test_a_newer_scene_property_beats_the_session_copy_and_a_file_load_forgets_the_copy(self):
        LV.remember(self.scene, {"headroom": "SAFE"})
        newer = '{"headroom": "EXTRA", "_at": 9999999999.0}'
        self.scene._props[LV.SETTINGS_PROP] = newer                                 # e.g. a file saved by a later session
        self.assertEqual(LV.recall(self.scene), {"headroom": "EXTRA"})
        LV.forget_session()
        self.scene._props.clear()
        self.assertEqual(LV.recall(self.scene), {})

    def _invoke(self, op, prepared):
        wm = types.SimpleNamespace(invoke_props_dialog=lambda *a, **k: {'RUNNING_MODAL'})
        with mock.patch.object(OPS, "_scene", return_value=self.scene), mock.patch.object(OPS, "_unread", return_value=0.0), \
                mock.patch.object(OPS, "_prepare", return_value=prepared), \
                mock.patch.object(OPS, "_sounds", return_value=[object()]):
            return op.invoke(types.SimpleNamespace(window=object(), window_manager=wm), None)

    def test_invoke_loads_the_stored_settings_and_keeps_the_ones_the_caller_passed(self):
        LV.remember(self.scene, {"target": "QUIET", "headroom": "EXTRA", "strength": 50.0, "max_change": 5.0,
                                 "raise_whole": False})
        case = O.TestExecute()
        case.setUp()
        self.addCleanup(case.doCleanups)
        _strips, prepared = O._prepared_for(self.scene, [T.Strip(self.scene, "v")])
        op = case._op()
        op.read_done = True
        self.assertEqual(self._invoke(op, prepared), {'RUNNING_MODAL'})
        self.assertEqual(OPS._values_of(op), {"target": "QUIET", "headroom": "EXTRA", "strength": 50.0, "max_change": 5.0,
                                              "raise_whole": False})
        op = case._op()
        op.read_done, op.headroom = True, "SAFE"
        op.properties = types.SimpleNamespace(is_property_set=lambda name: name == "headroom")   # passed by the caller
        self._invoke(op, prepared)
        self.assertEqual((op.headroom, op.target), ("SAFE", "QUIET"))

    def test_the_options_are_not_kept_by_blender_so_the_scene_is_the_one_memory(self):
        import re
        from pathlib import Path
        source = Path(OPS.__file__).read_text(encoding="utf-8")
        body = source.split("class BFACW_OT_level_voice(Operator)", 1)[1].split("read_done: BoolProperty", 1)[0]
        seen = {}
        for block in re.split(r"\n    (?=\w+: \w+Property)", body)[1:]:
            seen[block.split(":", 1)[0]] = "SKIP_SAVE" in block
        for name in ("target", "raise_whole", "strength", "max_change", "headroom"):
            self.assertTrue(seen.get(name), name)

    def test_the_hint_to_choose_a_smaller_headroom_is_not_shown_at_standard(self):
        scene = T.Scene()
        strip = T.Strip(scene, "peaky")
        info = T._info(strip, [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500, [0.9] * 1100)
        with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])):
            OPS._STATE["prepared"] = LV.prepare(scene, [strip], None, False, sentences=[T._sentence(0.0, 5.0), T._sentence(6.0, 11.0)],
                                                media_key=lambda s: "k")
        self.addCleanup(OPS._clear_state)
        for headroom, wanted in (("STANDARD", False), ("SAFE", True)):
            op = O.Op()
            op.headroom = headroom
            layout = O.Layout()
            with mock.patch.object(OPS, "_wrapped", side_effect=lambda lay, text, width: lay.calls.append(("wrapped", (text,), {"text": text}))):
                OPS._draw_dialog(layout, op)
            hints = [c[2]["text"] for c in layout.named("wrapped") if "Loud peaks stop" in c[2]["text"]]
            self.assertEqual(len(hints), 1)
            self.assertEqual("smaller Headroom" in hints[0], wanted, headroom)

    def test_the_headroom_choices_carry_no_icon(self):
        self.assertEqual([i[3] for i in OPS._headroom_items()], ["", "", ""])


if __name__ == "__main__":
    unittest.main()
