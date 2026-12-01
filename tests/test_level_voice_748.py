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
        self.assertEqual(LP.headroom_id(6.0), "EXTRA")
        self.assertEqual(LP.headroom_id(2.0), "")
        for _ident, _label, value, tip in LP.HEADROOMS:
            self.assertIn("{:g} dB".format(value), tip)                      # the dB is in the tooltip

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
                plan = LP.plan(sentences, env, peaks, target_db=-16.0, base_db=base_db, ceiling_db=_headroom(headroom))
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
        self.assertEqual(held[0], held[0])
        self.assertGreaterEqual(held[2], held[0])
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
        with mock.patch.object(OPS, "_sounds", side_effect=lambda ctx, scope: list(case.strips) if scope == "SELECTED" else []):
            self.assertEqual(remove.execute(types.SimpleNamespace()), {'FINISHED'})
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
                         ["-", "level_voice", "level_remove", "-", "auto_captions", "make_chapters", "make_vertical",
                          "open_transcript"])

    def test_the_panel_entries_have_the_separators_in_both_layouts(self):
        marker = object()
        entries = self.seq._entries(marker)
        kinds = ["-" if e is marker else e.operator for e in entries]
        self.assertEqual(kinds[:6], [self.seq.SPEC.bl_idname, "-", "bfacw.level_voice", "bfacw.level_remove", "-",
                                     "bfacw.auto_captions"])
        self.assertEqual(kinds.count("-"), 2)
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
                                     "bfacw.auto_captions"])
        self.assertIn("bfacw.level_remove|Remove Levelling", calls)             # no dots: it opens no dialog
        self.assertIn("bfacw.level_voice|Level Voice...", calls)
        self.assertTrue(all(c.startswith("menu ") for c in calls[-3:]))

    def test_without_level_voice_the_others_follow_remove_silences_as_before(self):
        self.seq._registered.side_effect = lambda name: name != "BFACW_OT_level_voice" and name != "BFACW_OT_level_remove"
        self.assertEqual(self._names(self.seq._rows())[0], "auto_captions")
        self.seq._registered.side_effect = lambda name: name in ("BFACW_OT_level_voice", "BFACW_OT_level_remove")
        self.assertEqual(self._names(self.seq._rows()), ["-", "level_voice", "level_remove"])


if __name__ == "__main__":
    unittest.main()
