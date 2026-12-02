# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Transcribe as its own button (#770): the transcript on its own, Edit by Transcript transcribing first, and subtitles written from
the transcript.

1. The cue building (``captions.transcript_cues``, no bpy): a cut inside a sentence, a long sentence split by the caption line
   rules, two clips of two files, a strip trimmed inside a word.
2. Transcribe on a stand-in ``bpy``: its dialog's lines, the job (Auto Captions' own owner, its status line, Esc), the result
   line, nothing made on the timeline, the language shared with Auto Captions' memory; Auto Captions after it needs no job.
3. Edit by Transcript transcribes first, opens when done, leaves nothing when stopped; the refusal no longer names Auto Captions.
4. The subtitle export from the transcript, and the Edit by Transcript header's entry for it.
5. Where the button sits: first of the text tools, with an icon and a fallback.

Run with::

    python -m unittest discover -s tests -p test_transcribe_770.py
"""

__all__ = ()

import ast
import os
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_caption_edit_ops_766 as CE
import test_captions as TC
import test_wand_remove_silences as W
from test_captions import _OpsCase, _clip, _STATE, cap

_ROOT = Path(__file__).resolve().parents[1]
_ADDON = _ROOT / "addon" / "bfa_coworker"
FPS = 25.0


def _run(text, start=0.0, step=0.5, gaps=None):
    """Words of *text*, one every *step* seconds (each 0.4 s long)."""
    out, t = [], start
    for i, w in enumerate(text.split()):
        t += (gaps or {}).get(i, 0.0)
        out.append({"w": w, "start": round(t, 3), "end": round(t + 0.4, 3)})
        t += step
    return out


def _strip(name, left, right, content_start=0.0, offset=0.0):
    return {"name": name, "content_start": content_start, "left": left, "right": right, "offset": offset}


class TestCues(unittest.TestCase):
    """captions.transcript_cues: the SRT's cues from words, with the line rules captions use."""

    def test_a_sentence_cut_by_an_edit_ends_at_the_cut(self):
        words = _run("We went to the market and bought some fresh apples")          # one sentence, 10 words from 0 s
        got = cap.transcript_cues([(words, [_strip("A", 0, 62), _strip("B", 62, 300)])], FPS, 0.0, 40, 2)
        (a0, a1, a_text), (b0, b1, b_text) = got["cues"]
        self.assertEqual(a_text.replace("\n", " "), "We went to the market")
        self.assertLessEqual(a1, 62 / FPS, "the first part ends where its strip ends: at the cut")
        self.assertEqual(b_text.replace("\n", " "), "and bought some fresh apples")
        self.assertGreaterEqual(b0, a1, "the second part begins after the cut, never over the first")
        self.assertEqual((got["captioned"], got["no_speech"]), (["A", "B"], []))

    def test_times_are_seconds_from_the_scene_start(self):
        words = _run("Hello there friend.", start=10.0)
        got = cap.transcript_cues([(words, [_strip("A", 1, 1000, content_start=1.0)])], 24.0, 1.0, 40, 2)
        self.assertEqual(len(got["cues"]), 1)
        start, _end, text = got["cues"][0]
        self.assertAlmostEqual(start, 10.0, places=2, msg="frame 1 is time 0: the word at 10 s is at 10 s")
        self.assertEqual(text, "Hello there friend.")

    def test_a_long_sentence_is_split_by_the_line_rules(self):
        text = " ".join("word{:d}".format(i) for i in range(60))
        for chars, lines in ((20, 1), (32, 2), (42, 2)):
            got = cap.transcript_cues([(_run(text, step=0.25), [_strip("A", 0, 3000)])], FPS, 0.0, chars, lines)
            self.assertGreater(len(got["cues"]), 3)
            for start, end, cue in got["cues"]:
                rows = cue.split("\n")
                self.assertLessEqual(len(rows), lines, cue)
                self.assertTrue(all(len(r) <= chars for r in rows), cue)
                self.assertLessEqual(end - start, cap.MAX_DURATION + 0.05, "a cue is never longer than a few seconds")
            self.assertEqual(" ".join(c[2].replace("\n", " ") for c in got["cues"]), text, "no word lost or doubled")

    def test_two_clips_of_two_files_come_out_in_time_order_without_overlap(self):
        one = _run("First file says this.", start=0.0)
        two = _run("Second file says that.", start=0.0)
        # file one on the timeline at frames 0..100, file two right after at frames 100..200 (its second 0 at frame 100)
        got = cap.transcript_cues([(one, [_strip("one", 0, 100)]), (two, [_strip("two", 100, 200, content_start=100.0)])],
                                  FPS, 0.0, 40, 2)
        cues = got["cues"]
        self.assertEqual([c[2] for c in cues], ["First file says this.", "Second file says that."])
        self.assertLessEqual(cues[0][1], cues[1][0])
        self.assertAlmostEqual(cues[1][0], 4.0, places=2, msg="the second clip starts at frame 100: 4 s")

    def test_a_strip_trimmed_inside_a_word_keeps_it_only_when_its_start_is_shown(self):
        words = [{"w": "before", "start": 3.0, "end": 3.5}, {"w": "important", "start": 4.0, "end": 4.8},
                 {"w": "after", "start": 5.0, "end": 5.4}]
        # "important" starts on frame 100; the strip begins at frame 102 (inside the word): the word is not shown
        got = cap.transcript_cues([(words, [_strip("A", 102, 400)])], FPS, 0.0, 40, 2)
        self.assertEqual([c[2] for c in got["cues"]], ["after"])
        # begins at frame 100: the word is shown; its strip ends at frame 101, inside the word: the cue ends there
        got = cap.transcript_cues([(words, [_strip("A", 100, 101)])], FPS, 0.0, 40, 2)
        self.assertEqual([c[2] for c in got["cues"]], ["important"])
        self.assertLessEqual(got["cues"][0][1], 101 / FPS + 1e-9)

    def test_a_clip_with_no_speech_in_its_part_is_named(self):
        got = cap.transcript_cues([(_run("late words", start=50.0), [_strip("A", 0, 100)])], FPS, 0.0, 40, 2)
        self.assertEqual((got["cues"], got["no_speech"]), ([], ["A"]))


# -- Transcribe, on a stand-in bpy -----------------------------------------------------------------------

class _Stand(_OpsCase):
    """The speech stand-ins of Auto Captions' own tests (#516), and a Transcribe operator."""

    _speech_stand_ins = TC.TestCaptionStrips._speech_stand_ins
    _window = TC.TestCaptionStrips._window
    _operator = TC.TestCaptionStrips._operator

    def setUp(self):
        super().setUp()
        self.addCleanup(self.ops.cm.MEMORY.forget_session)
        self.ops.cm.MEMORY.forget_session()

    def stand_ins(self, **kw):
        app = self.ops.bpy.app
        self.addCleanup(setattr, self.ops.bpy, "app", app)              # the stand-ins replace it: the next test gets it back
        flags, timers, lj = self._speech_stand_ins(**kw)
        tx = TC.sys.modules[TC._PKG + ".transcripts"]
        tx.plan_spans = lambda doc, need, duration: [(0.0, 30.0)]       # 30 s are read: "0:30"
        lj.running = lambda: []
        patch = mock.patch.object(self.ops, "_file_need", lambda scene, path, strips, join=True, frame_range=None:
                                  ([(0.0, 30.0)], 120.0))
        patch.start()
        self.addCleanup(patch.stop)
        self.words_in_part = len([w for w in tx.words(TC.json.loads(TC._SAMPLE.read_text(encoding="utf-8")))
                                  if 0.0 <= w["start"] < 30.0])
        return flags, timers, lj

    def transcribe_op(self, scope="SELECTED", language="auto"):
        op = self.ops.BFACW_OT_transcribe()
        op.scope, op.language = scope, language
        reports = []
        op.report = lambda kind, msg: reports.append((sorted(kind)[0], msg))
        return op, reports

    def labels(self, op, ctx):
        op.layout = TC._Layout()
        op.draw(ctx)
        return [row[1] for row in op.layout.log if row[0] == "label"]


class TestTranscribe(_Stand):

    def test_the_dialog_says_what_will_be_read_and_where_the_sound_goes(self):
        flags, _timers, _lj = self.stand_ins(background=False)
        _clip(self.scene)
        ctx, _calls = self._window()
        op, _reports = self.transcribe_op()
        text = " ".join(self.labels(op, ctx))
        self.assertIn("speech isn't transcribed yet: Transcribe reads 0:30 of it (the status bar shows how far; Esc stops).",
                      " ".join(text.split()))
        self.assertIn("Local speech server", text)
        self.assertIn("the sound stays on this computer", text)
        flags["done"] = True
        self.ops._DIALOG.clear()
        self.assertIn("Already transcribed: nothing to do.", " ".join(self.labels(op, ctx)))

    def test_the_dialog_with_speech_not_set_up_says_so_and_offers_the_setup(self):
        self.stand_ins(problem="Speech isn't set up yet: the model is missing.", background=False)
        _clip(self.scene)
        ctx, _calls = self._window()
        op, _reports = self.transcribe_op()
        op.layout = TC._Layout()
        op.draw(ctx)
        text = " ".join(" ".join(row[1].split()) for row in op.layout.log if row[0] == "label")
        self.assertIn("Speech isn't set up yet", text)
        self.assertIn(("operator", "bfacw.open_addon_prefs", "Set Up Speech..."), op.layout.log)

    def test_the_run_waits_in_a_window_says_how_far_and_ends_with_one_line_per_file(self):
        flags, timers, lj = self.stand_ins(background=False)
        _clip(self.scene)
        ctx, calls = self._window()
        strips_before = len(self.scene.sequence_editor.strips)
        op, reports = self.transcribe_op()
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(flags["owners"], ["captions"], "Auto Captions' own job: Esc stops it, a chat's Stop doesn't (#522)")
        self.assertEqual(flags["started"], [("speech", "")])
        self.assertEqual(calls["status"][-1], "Transcribe: Transcribing speech, 0 s. Esc to stop.")
        flags["done"] = True
        self.assertIsNone(timers[0](), "done: the timer stops")
        self.assertEqual(op.modal(ctx, SimpleNamespace(type='TIMER', value='NOTHING')), {'FINISHED'})
        self.assertEqual(reports[-1], ('INFO', "Transcribed 0:30 of 'speech' ({:d} words)".format(self.words_in_part)))
        self.assertEqual(len(self.scene.sequence_editor.strips), strips_before, "nothing is made on the timeline")
        self.assertEqual((self.lines(), _STATE["undo"]), ([], []), "no captions, no undo step")
        self.assertEqual((calls["removed"], calls["status"][-1]), (["timer"], None))

    def test_a_movie_and_its_sound_over_the_same_frames_are_one_clip_in_the_result_line(self):
        flags, timers, _lj = self.stand_ins(background=False)
        _clip(self.scene)
        _clip(self.scene, "movie", "//media/talk.wav", channel=2, type_="MOVIE")
        ctx, _calls = self._window()
        op, reports = self.transcribe_op()
        op.execute(ctx)
        flags["done"] = True
        timers[0]()
        op.modal(ctx, SimpleNamespace(type='TIMER', value='NOTHING'))
        self.assertIn("of 'speech' (", reports[-1][1])

    def test_the_operator_has_no_undo_step_and_no_change_to_the_selection(self):
        self.stand_ins(background=False)
        clip = _clip(self.scene)
        other = _clip(self.scene, "other", "//media/other.wav", channel=2)
        other.select = False
        ctx, _calls = self._window()
        op, _reports = self.transcribe_op()
        self.assertNotIn('UNDO', self.ops.BFACW_OT_transcribe.bl_options)
        op.execute(ctx)
        self.assertEqual((clip.select, other.select), (True, False))

    def test_esc_stops_it_and_leaves_nothing(self):
        flags, timers, _lj = self.stand_ins(background=False)
        _clip(self.scene)
        ctx, calls = self._window()
        op, reports = self.transcribe_op()
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(op.modal(ctx, SimpleNamespace(type='ESC', value='PRESS')), {'CANCELLED'})
        self.assertEqual(reports[-1], ('WARNING', self.ops.TRANSCRIBE_STOPPED))
        self.assertEqual((self.ops._PENDING, timers, flags["stop_owners"]), ([], [], ["captions"]))
        self.assertEqual((calls["removed"], calls["status"][-1]), (["timer"], None))
        self.assertEqual(self.lines(), [])

    def test_without_a_window_a_timer_ends_it_and_the_console_has_the_line(self):
        flags, timers, _lj = self.stand_ins(background=True)
        _clip(self.scene)
        op, reports = self.transcribe_op()
        self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'FINISHED'})
        self.assertEqual(reports[-1], ('INFO', "Transcribing 1 clip."))
        job = self.ops._PENDING[0]
        flags["done"] = True
        self.assertIsNone(timers[0]())
        self.assertEqual((job["state"], job["message"]), ("done", "Transcribed 0:30 of 'speech' ({:d} words)".format(self.words_in_part)))
        self.assertEqual(_STATE["undo"], [])

    def test_transcribed_already_says_so_and_starts_nothing(self):
        flags, _timers, _lj = self.stand_ins()
        flags["done"] = True
        _clip(self.scene)
        op, reports = self.transcribe_op()
        self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'FINISHED'})
        self.assertEqual((reports, flags["started"]), ([('INFO', "Already transcribed")], []))

    def test_speech_not_set_up_refuses_with_what_to_do(self):
        flags, _timers, _lj = self.stand_ins(problem="Speech isn't set up yet: whisper-server isn't downloaded.")
        _clip(self.scene)
        op, reports = self.transcribe_op()
        self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'CANCELLED'})
        self.assertEqual(reports[-1][0], 'ERROR')
        self.assertIn("speech hasn't been transcribed yet. Speech isn't set up yet", reports[-1][1])
        self.assertEqual(flags["started"], [])

    def test_muted_strips_are_left_out_and_it_says_so(self):
        self.stand_ins()
        clip = _clip(self.scene)
        clip.mute = True
        self.scene.sequence_editor.channels[1].mute = False
        op, reports = self.transcribe_op()
        self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'CANCELLED'})
        self.assertEqual(reports[-1][1], "Nothing to transcribe: 'speech' is muted: it is left out")

    def test_the_language_is_the_one_memory_of_both_dialogs(self):
        self.stand_ins()
        clip = _clip(self.scene)
        op, _reports = self.transcribe_op(language="es")
        op.execute(SimpleNamespace(scene=self.scene))
        self.assertEqual(self.ops.cm.MEMORY.recall(self.scene).get("language"), "es")
        captions, _r = self._operator()
        self.ops._recall_into(captions, self.scene, [clip])
        self.assertEqual(captions.language, "es", "Auto Captions opens with the language Transcribe was run with")
        # and the other way: Auto Captions' run is what Transcribe opens with
        self.ops._remember(self.scene, captions)
        self.assertEqual(self.ops.cm.MEMORY.recall(self.scene).get("language"), "es")


class TestAutoCaptionsAfterTranscribe(_Stand):

    def test_the_dialog_says_nothing_needs_transcribing_and_the_run_makes_captions_at_once(self):
        flags, timers, _lj = self.stand_ins(background=False)
        _clip(self.scene)
        ctx, _calls = self._window()
        op, _reports = self.transcribe_op()
        op.execute(ctx)
        flags["done"] = True
        timers[0]()
        op.modal(ctx, SimpleNamespace(type='TIMER', value='NOTHING'))
        started = list(flags["started"])
        self.assertEqual(self.ops._dialog_state(ctx, "auto", "SELECTED"), ([], ""), "nothing to transcribe first")
        captions, reports = self._operator()
        with self._measured():
            self.assertEqual(captions.execute(SimpleNamespace(scene=self.scene)), {'FINISHED'})
        self.assertEqual(flags["started"], started, "Auto Captions started no transcription")
        self.assertGreater(len(self.lines()), 10, "the captions came at once")
        self.assertIn("captions on channel", reports[-1][1])
        self.assertNotIn("Transcribing", reports[-1][1])


class TestAutoCaptionsKeepsItsWords(_Stand):
    """The shared job must not change what Auto Captions says."""

    def test_the_messages_and_the_status_line_are_its_own(self):
        flags, timers, _lj = self.stand_ins(background=False)
        _clip(self.scene)
        ctx, calls = self._window()
        op, reports = self._operator()
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(calls["status"][-1], "Auto Captions: Transcribing speech, 0 s. Esc to stop.")
        job = self.ops._PENDING[0]
        self.assertEqual(job["message"], "Transcribing 1 clip first; the captions follow when it's done.")
        self.assertEqual(op.modal(ctx, SimpleNamespace(type='ESC', value='PRESS')), {'CANCELLED'})
        self.assertEqual(reports[-1], ('WARNING', "Auto Captions stopped: no captions were made."))


# -- Edit by Transcript transcribes first -----------------------------------------------------------------

class TestEditByTranscript(CE._Env):

    _speech_stand_ins = TC.TestCaptionStrips._speech_stand_ins
    _window = TC.TestCaptionStrips._window

    def setUp(self):
        super().setUp()
        self.clip = _clip(self.scene)
        self.text = CE._Text("speech transcript")
        self.opened, self.shown = [], []
        self.tops.open_transcript = lambda scene, strip, path="": self.opened.append(strip.name) or (self.text, "")
        self.tops.show_text = lambda ctx, text: self.shown.append(text.name) or True

    def stand_ins(self, **kw):
        app = self.ops.bpy.app
        self.addCleanup(setattr, self.ops.bpy, "app", app)
        flags, timers, lj = self._speech_stand_ins(**kw)
        lj.running = lambda: []
        return flags, timers, lj

    def run_op(self):
        return self.op(self.tops.BFACW_OT_open_transcript, strip=self.clip.name, transcript_path="")

    def test_an_untranscribed_clip_is_transcribed_first_then_opened(self):
        flags, timers, _lj = self.stand_ins(background=False)
        ctx, calls = self._window()
        op = self.run_op()
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(self.opened, [], "nothing opens before the words are there")
        self.assertEqual(flags["owners"], ["captions"])
        self.assertEqual(calls["status"][-1], "Edit by Transcript: transcribing “speech” first, 0 s. Esc to stop.")
        flags["done"] = True
        self.assertIsNone(timers[0]())
        self.assertEqual(op.modal(ctx, SimpleNamespace(type='TIMER', value='NOTHING')), {'FINISHED'})
        self.assertEqual((self.opened, self.shown), (["speech"], ["speech transcript"]))
        self.assertIn("“speech transcript”", self.reports[-1][1])
        self.assertEqual(sorted(self.reports[-1][0]), ['INFO'])
        self.assertEqual(_STATE["undo"], [], "the operator's own undo step holds it")

    def test_esc_leaves_nothing_open_and_nothing_half_made(self):
        flags, timers, _lj = self.stand_ins(background=False)
        ctx, calls = self._window()
        op = self.run_op()
        op.execute(ctx)
        self.assertEqual(op.modal(ctx, SimpleNamespace(type='ESC', value='PRESS')), {'CANCELLED'})
        flags["done"] = True                 # a result that comes anyway opens nothing
        self.assertEqual((self.opened, self.shown, timers, self.ops._PENDING), ([], [], [], []))
        self.assertEqual((sorted(self.reports[-1][0]), self.reports[-1][1]), (['WARNING'], "Edit by Transcript stopped: nothing was opened."))
        self.assertEqual((calls["removed"], calls["status"][-1]), (["timer"], None))
        self.assertEqual(len(self.bpy.data.texts), 0)

    def test_a_transcribed_clip_opens_at_once_as_before(self):
        flags, _timers, _lj = self.stand_ins(background=False)
        flags["done"] = True
        ctx, _calls = self._window()
        op = self.run_op()
        self.assertEqual(op.execute(ctx), {'FINISHED'})
        self.assertEqual((flags["started"], self.opened, self.shown), ([], ["speech"], ["speech transcript"]))

    def test_without_a_window_the_text_is_made_when_the_job_is_done(self):
        flags, timers, _lj = self.stand_ins(background=True)
        op = self.run_op()
        self.assertEqual(op.execute(SimpleNamespace(scene=self.scene, sequencer_scene=self.scene, workspace=None)),
                         {'FINISHED'})
        self.assertIn("the transcript opens when it's done", self.reports[-1][1])
        flags["done"] = True
        self.assertIsNone(timers[0]())
        self.assertEqual(self.opened, ["speech"])
        self.assertEqual(_STATE["undo"], ["Edit by Transcript"], "no operator waits: it pushes its own step")

    def test_speech_not_set_up_is_still_refused_with_what_to_do(self):
        flags, _timers, _lj = self.stand_ins(problem="Speech isn't set up yet: whisper-server isn't downloaded.",
                                             background=False)
        ctx, _calls = self._window()
        op = self.run_op()
        self.assertEqual(op.execute(ctx), {'CANCELLED'})
        self.assertEqual(sorted(self.reports[-1][0]), ['WARNING'])
        self.assertIn("hasn't been transcribed yet. Speech isn't set up yet", self.reports[-1][1])
        self.assertEqual((flags["started"], self.opened), ([], []))

    def test_the_refusal_no_longer_names_auto_captions(self):
        self.assertNotIn("Auto Captions", self.tops.NOT_TRANSCRIBED)
        self.assertIn("Transcribe", self.tops.NOT_TRANSCRIBED)

    def test_the_header_menu_offers_export_subtitles_in_edit_by_transcript_only(self):
        mine = [e for e in self.tops._entries(False) if e["idname"] == "bfacw.captions_export_srt"] \
            if all("idname" in e for e in self.tops._entries(False)) else \
            [e for e in self.tops._entries(False) if e.get("idname") == "bfacw.captions_export_srt"]
        self.assertEqual([(e["label"], e["args"]) for e in mine], [("Export Subtitles...", {"source": "TRANSCRIPT"})])
        self.assertIsNone(mine[0]["tier"], "in the menu, not in the header's row")
        self.assertEqual([e for e in self.tops._entries(True) if e.get("idname") == "bfacw.captions_export_srt"], [])
        # drawn: the source and the document's clip are set on the operator
        made = []
        layout = SimpleNamespace(operator=lambda idname, **kw: made.append(SimpleNamespace(idname=idname, **kw)) or made[-1])
        state = {"source": "c:/media/talk.wav"}
        self.tops._draw_entry(layout, mine[0], state, SimpleNamespace(), True, True)
        self.assertEqual((made[0].idname, made[0].source, made[0].media), ("bfacw.captions_export_srt", "TRANSCRIPT", "c:/media/talk.wav"))


# -- Subtitles from the transcript ------------------------------------------------------------------------

class TestSubtitleExport(_OpsCase):

    def setUp(self):
        super().setUp()
        self.addCleanup(self.ops.cm.MEMORY.forget_session)
        self.ops.cm.MEMORY.forget_session()
        self.doc = {"words": [dict(w, p=0.9) for w in
                              _run("Hello there and welcome. This is the second sentence of the talk.", start=10.0)]}
        tx = types.ModuleType(TC._PKG + ".transcripts")
        tx.load_for_media = lambda path, model=None, language=None, **kw: self.doc
        tx.words = lambda t: t["words"]
        self.saved = TC.sys.modules.get(TC._PKG + ".transcripts", "unset")
        TC.sys.modules[TC._PKG + ".transcripts"] = tx

    def clip(self, **kw):
        return _clip(self.scene, **kw)

    def test_cues_for_what_the_clip_shows_with_timeline_times_and_no_strips_made(self):
        clip = self.clip(left=1, right=3001)          # fps 24, scene starts at frame 1, media second 0 at frame 1
        before = len(self.scene.sequence_editor.strips)
        got = self.ops.transcript_subtitles(self.scene, [clip], None)
        self.assertEqual(len(self.scene.sequence_editor.strips), before, "no caption strips")
        first = got["cues"][0]
        self.assertEqual(first[2], "Hello there and welcome.")
        self.assertAlmostEqual(first[0], 10.0, places=1, msg="the word at 10 s of the file is at 10 s of the timeline")
        self.assertEqual([c[2] for c in got["cues"]][1], "This is the second sentence of the talk.")
        self.assertLessEqual(got["max_lines"], 2)

    def test_a_trimmed_clip_writes_only_what_it_shows(self):
        clip = self.clip(left=1, right=1 + 283)                  # shows media seconds 0 to 11.8: the first sentence only
        got = self.ops.transcript_subtitles(self.scene, [clip], None)
        self.assertEqual([c[2] for c in got["cues"]], ["Hello there and welcome."])

    def test_a_clip_that_is_not_transcribed_says_transcribe_first(self):
        self.doc = None                                           # load_for_media finds nothing
        TC.sys.modules[TC._PKG + ".transcripts"].load_for_media = lambda *a, **k: None
        clip = self.clip()
        with self.assertRaises(self.ops.CaptionsError) as ctx:
            self.ops.transcript_subtitles(self.scene, [clip], None)
        self.assertIn("Transcribe first", str(ctx.exception))
        self.assertIn("speech", str(ctx.exception))

    def test_the_export_writes_an_srt_from_the_transcript_before_any_captions_exist(self):
        clip = self.clip(left=1, right=3001)
        self.assertEqual(self.ops.caption_lines(self.scene), [], "no captions on the timeline")
        op = self.ops.BFACW_OT_captions_export_srt()
        reports = []
        op.report = lambda kind, msg: reports.append((sorted(kind)[0], msg))
        with tempfile.TemporaryDirectory(dir=os.environ.get("TEMP") or None) as tmp:
            op.filepath = os.path.join(tmp, "talk.srt")
            op.source, op.selected_only, op.scope, op.media = "TRANSCRIPT", False, "SELECTED", ""
            self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'FINISHED'})
            with open(op.filepath, encoding="utf-8", newline="") as fh:
                srt = fh.read()
        self.assertTrue(srt.startswith("1\r\n00:00:10,0"), srt[:40])
        self.assertIn("Hello there and welcome.", srt)
        self.assertEqual(reports[-1], ('INFO', "2 subtitles written to talk.srt"))
        self.assertIsNotNone(clip)

    def test_the_captions_source_is_what_it_was(self):
        self.clip()
        op = self.ops.BFACW_OT_captions_export_srt()
        reports = []
        op.report = lambda kind, msg: reports.append((sorted(kind)[0], msg))
        op.filepath, op.source, op.selected_only = "unused.srt", "CAPTIONS", False
        self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'CANCELLED'})
        self.assertEqual(reports[-1], ('ERROR', "No captions to export"))

    def test_the_export_stands_in_the_captions_menu_next_to_export_srt(self):
        made = []

        class Layout:
            operator_context = ""

            def operator(self, idname, **kw):
                made.append(SimpleNamespace(idname=idname, **kw))
                return made[-1]
        self.ops.BFACW_MT_captions.draw(SimpleNamespace(layout=Layout()), SimpleNamespace(scene=self.scene, workspace=None, sequencer_scene=self.scene))
        rows = [(m.idname, m.text, getattr(m, "source", "")) for m in made]
        self.assertEqual(rows[:4], [("bfacw.captions_import_srt", "Import SRT...", ""), ("bfacw.captions_export_srt", "Export SRT...", ""),
                                    ("bfacw.captions_export_srt", "Export SRT from Transcript...", "TRANSCRIPT")][:3] + rows[3:4])


# -- Where it sits ----------------------------------------------------------------------------------------

class TestPlace(unittest.TestCase):

    def setUp(self):
        self.seq = W._load_sequencer(W._fake_bpy(False))
        patch = mock.patch.object(self.seq, "_registered", return_value=True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_transcribe_is_first_of_the_text_tools_with_an_icon_and_a_fallback(self):
        made = []

        class Layout:
            operator_context = ""

            def separator(self):
                made.append("-")

            def operator(self, idname, **kw):
                made.append((idname, kw.get("text")))

            def menu(self, *a, **kw):
                pass
        self.seq._draw_strip_menu(SimpleNamespace(layout=Layout()), SimpleNamespace(space_data=SimpleNamespace(view_type="SEQUENCER")))
        names = [m[0] if m != "-" else "-" for m in made]
        at = names.index("bfacw.transcribe")
        self.assertEqual(names[at - 1], "-", "the group starts with it")
        self.assertEqual(names[at + 1], "bfacw.auto_captions")
        self.assertEqual(made[at], ("bfacw.transcribe", "Transcribe..."))
        entry = [e for e in self.seq._entries() if e is not self.seq.SEPARATOR and e.operator == "bfacw.transcribe"][0]
        self.assertEqual((entry.text, entry.icon, entry.fallback), ("Transcribe", "transcribe_sound", "SPEAKER"))
        edit = [e for e in self.seq._entries() if e is not self.seq.SEPARATOR and e.operator == "bfacw.open_transcript"][0]
        self.assertNotEqual(entry.icon, edit.icon, "its own picture, not Edit by Transcript's")
        for theme in ("dark", "light"):
            for size in (32, 64):
                self.assertTrue((_ADDON / "icons" / "wand" / "transcribe_sound_{:s}_{:d}.png".format(theme, size)).is_file())

    def test_the_tooltip_is_one_sentence_and_the_speech_line(self):
        ops = TC._ops()
        text = ops.BFACW_OT_transcribe.bl_description
        first, rest = text.split(chr(10), 1)
        self.assertEqual(first, "Transcribe the sound or movie strips: only the speech is read and saved, nothing is made on the timeline")
        self.assertIn("Works without the agent started.", rest)
        self.assertIn("Needs Speech set up once (Preferences) to transcribe.", rest)
        spec = (_ADDON / "wand" / "spec.py").read_text(encoding="utf-8")
        self.assertIn('"bfacw.transcribe"', spec)


if __name__ == "__main__":
    unittest.main()
