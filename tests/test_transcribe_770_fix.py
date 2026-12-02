# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The fix round of Transcribe (#770): a file in several pieces is transcribed and exported whole, clips that are only left out
(muted, retimed) are named with the reason, the result line says what was read and what the clips have, one Esc ends one tool's
wait, the mode switch and the header export follow the same paths, the subtitle cues for offsets, ripples, movies and ranges.

Run with::

    python -m unittest discover -s tests -p test_transcribe_770_fix.py
"""

__all__ = ()

import json
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

import test_caption_edit_ops_766 as CE
import test_captions as TC
import test_transcribe_770 as T
import test_wand_remove_silences as W
from test_captions import _OpsCase, _clip, _STATE, cap

TICK = SimpleNamespace(type='TIMER', value='NOTHING')
ESC = SimpleNamespace(type='ESC', value='PRESS')


class _FakeSpeech:
    """A speech module of its own: one request per file with its own answer and waiter (the real checkers have both)."""

    CAPTIONS = "captions"
    JOB_KIND = "TRANSCRIBE"

    def __init__(self, extra_waiters=()):
        self.requests, self.stopped, self.done = [], [], set()
        self.extra = set(extra_waiters)             # files another request still waits for
        self.sp = types.ModuleType("speech")
        sp = self.sp
        sp.JOB_KIND, sp.CAPTIONS, sp.WHOLE = "TRANSCRIBE", "captions", "whole"
        sp._prefs = lambda: None
        sp.settings_from_prefs = lambda prefs: {}
        sp.plan = lambda settings, model="", language="": {"route": "local"}
        sp.setup_problem = lambda p, settings: ""
        sp.transcribe_strip = self.transcribe_strip
        sp.stop_waiters = self.stop_waiters
        sp.stop_jobs = lambda owner=None: self.fail("the per-tool stop must not use the per-owner one")
        sp.was_stopped = lambda r: isinstance(r, dict) and r.get("status") == "cancelled"
        sp.resent_text = lambda n: ""

    def fail(self, text):
        raise AssertionError(text)

    def transcribe_strip(self, strip, language="", owner="", spans=None, **_kw):
        state = {"strip": strip, "stopped": False}
        self.requests.append((strip, owner, spans))

        def check():
            if state["stopped"]:
                return {"status": "cancelled", "message": "Transcription stopped."}
            return {"status": "ok", "message": "words"} if strip in self.done else None
        check.waiter = lambda: state
        check.state = state
        return check

    def stop_waiters(self, checkers):
        touched = ended = 0
        for c in checkers:
            c.state["stopped"] = True
            self.stopped.append(c.state["strip"])
            touched += 1
            ended += 0 if c.state["strip"] in self.extra else 1
        return touched, ended


class Stubs:
    """A transcripts / speech of their own for captions_ops: a file's doc is there once its name is in ``self.have``."""

    def install_stubs(self):
        self.addCleanup(self.ops.cm.MEMORY.forget_session)
        self.ops.cm.MEMORY.forget_session()
        app = self.ops.bpy.app
        self.addCleanup(setattr, self.ops.bpy, "app", app)
        self.timers = []
        self.ops.bpy.app = SimpleNamespace(background=False, timers=SimpleNamespace(
            register=lambda fn, first_interval=0.0: self.timers.append(fn), is_registered=lambda fn: fn in self.timers,
            unregister=lambda fn: self.timers.remove(fn)))
        self.addCleanup(self.ops._PENDING.clear)
        self.addCleanup(self.ops._DIALOG.clear)
        self.fake = _FakeSpeech()
        self.have = set()                            # media files (by name) whose transcript is cached
        self.covered = None                          # strip names the cached transcript covers (None: all of it)
        self.words = {}                              # file name -> words
        tx = types.ModuleType(TC._PKG + ".transcripts")
        tx.load_for_media = lambda path, model=None, language=None, **kw: self._doc(path)
        tx.words = lambda t: t["words"]
        tx.plan_spans = lambda doc, need, duration: [(0.0, 30.0)] if doc is None or self.covered is not None else []
        self.saved = {k: TC.sys.modules.get(k, "unset") for k in (TC._PKG + ".speech", TC._PKG + ".transcripts", TC._PKG + ".long_jobs")}
        TC.sys.modules[TC._PKG + ".transcripts"] = tx
        TC.sys.modules[TC._PKG + ".speech"] = self.fake.sp
        lj = types.ModuleType(TC._PKG + ".long_jobs")
        lj.start = lambda *a, **k: None
        lj.running = lambda: []
        TC.sys.modules[TC._PKG + ".long_jobs"] = lj
        self.fake.sp.strip_covered = lambda scene, s, doc, **k: self.covered is None or s.name in self.covered
        self.addCleanup(self._restore_modules)
        patch = mock.patch.object(self.ops, "_file_need", lambda scene, path, strips, join=True, frame_range=None:
                                  ([(0.0, 30.0)], 120.0))
        patch.start()
        self.addCleanup(patch.stop)

    def _restore_modules(self):
        for k, v in self.saved.items():
            if v == "unset":
                TC.sys.modules.pop(k, None)
            else:
                TC.sys.modules[k] = v

    def _doc(self, path):
        name = path.replace("\\", "/").rsplit("/", 1)[-1]
        if name not in self.have:
            return None
        return {"words": self.words.get(name) or T._run("one two three four", start=1.0)}

    def window(self):
        return TC.TestCaptionStrips._window(self)


class _Base(Stubs, _OpsCase):

    def setUp(self):
        super().setUp()
        self.install_stubs()

    def transcribe_op(self, scope="SELECTED", language="auto"):
        op = self.ops.BFACW_OT_transcribe()
        op.scope, op.language, op.clips, op.scene_name = scope, language, "", ""
        op.reports = []
        op.report = lambda kind, msg: op.reports.append((sorted(kind)[0], msg))
        return op


# -- 2: clips that are only left out ---------------------------------------------------------------------

class TestLeftOut(_Base):

    def labels(self, op, ctx):
        op.layout = TC._Layout()
        op.draw(ctx)
        return [" ".join(" ".join(row[1] for row in op.layout.log if row[0] == "label").split())]

    def test_one_function_names_the_clips_and_the_reason(self):
        a = _clip(self.scene, "P5")
        a.retiming_keys = [object()]
        b = _clip(self.scene, "P6", "//media/b.wav", channel=2)
        b.mute = True
        c = _clip(self.scene, "P7", "//media/c.wav", channel=3)
        self.assertEqual(self.ops.left_out_lines(self.scene, [a, b, c]), [
            "'P5' is retimed: its speech cannot be mapped to the timeline; it is left out", "'P6' is muted: it is left out"])
        self.assertTrue(self.ops.counts(self.scene, [a, b, c]))
        self.assertFalse(self.ops.counts(self.scene, [a, b]))

    def test_a_retimed_clip_is_named_in_the_dialog_and_is_not_already_transcribed(self):
        clip = _clip(self.scene, "P5")
        clip.retiming_keys = [object()]
        ctx, _calls = self.window()
        op = self.transcribe_op()
        lines = self.labels(op, ctx)
        text = lines[0]
        self.assertIn("'P5' is retimed: its speech cannot be mapped to the timeline; it is left out.", text)
        self.assertNotIn("Already transcribed", text)
        self.assertIn("every clip here is left out", text)

    def test_with_a_clip_that_counts_beside_it_already_transcribed_shows_and_the_left_out_clip_is_named(self):
        _clip(self.scene, "P4")
        muted = _clip(self.scene, "P5", "//media/b.wav", channel=2)
        muted.mute = True
        self.have.add("talk.wav")
        ctx, _calls = self.window()
        lines = self.labels(self.transcribe_op(), ctx)
        self.assertIn("'P5' is muted: it is left out.", lines[0])
        self.assertIn("Already transcribed: nothing to do.", lines[0])

    def test_a_selection_of_only_left_out_clips_has_no_dialog_and_the_run_refuses_with_the_reason(self):
        clip = _clip(self.scene, "P5")
        clip.mute = True
        ctx, _calls = self.window()
        op = self.transcribe_op()
        op.invoke_props_dialog = None
        ctx.window_manager.invoke_props_dialog = lambda *a, **k: self.fail_dialog()
        self.assertEqual(op.invoke(ctx, None), {'CANCELLED'})
        self.assertEqual(op.reports[-1], ('WARNING', "Nothing to transcribe: 'P5' is muted: it is left out"))
        self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'CANCELLED'})
        self.assertEqual(op.reports[-1], ('ERROR', "Nothing to transcribe: 'P5' is muted: it is left out"))
        self.assertEqual(self.fake.requests, [])

    def fail_dialog(self):
        raise AssertionError("no dialog for clips that are all left out")

    def test_the_result_line_names_what_was_left_out(self):
        _clip(self.scene, "P4")
        muted = _clip(self.scene, "P5", "//media/b.wav", channel=2)
        muted.mute = True
        ctx, _calls = self.window()
        op = self.transcribe_op()
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.fake.done.add("P4")
        self.have.add("talk.wav")
        self.timers[0]()
        self.assertEqual(op.modal(ctx, TICK), {'FINISHED'})
        kind, text = op.reports[-1]
        self.assertEqual(kind, 'WARNING')
        self.assertTrue(text.endswith("Left out: 'P5' is muted: it is left out"), text)

    def test_the_transcript_subtitles_keep_the_skip_reasons_and_refuse_when_every_clip_is_left_out(self):
        self.have.add("talk.wav")
        a = _clip(self.scene, "P4", left=1, right=3001)
        b = _clip(self.scene, "P5", "//media/b.wav", channel=2)
        b.mute = True
        got = self.ops.transcript_subtitles(self.scene, [a, b], None)
        self.assertEqual(got["skipped"], [{"strip": "P5", "reason": "muted"}])
        with self.assertRaises(self.ops.CaptionsError) as ctx:
            self.ops.transcript_subtitles(self.scene, [b], None)
        self.assertIn("'P5' is muted: it is left out", str(ctx.exception))

    def test_the_export_report_names_what_was_left_out(self):
        self.have.add("talk.wav")
        a = _clip(self.scene, "P4", left=1, right=3001)
        b = _clip(self.scene, "P5", "//media/b.wav", channel=2)
        b.mute = True
        op = self.ops.BFACW_OT_captions_export_srt()
        reports = []
        op.report = lambda kind, msg: reports.append((sorted(kind)[0], msg))
        import os
        import tempfile
        with tempfile.TemporaryDirectory(dir=os.environ.get("TEMP") or None) as tmp:
            op.filepath, op.source, op.selected_only, op.scope, op.media, op.scene_name = (
                os.path.join(tmp, "x.srt"), "TRANSCRIPT", False, "EDIT", "", "")
            self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'FINISHED'})
        self.assertEqual(reports[-1][0], 'WARNING')
        self.assertIn("'P5' is muted: it is left out", reports[-1][1])
        self.assertIsNotNone(a)


# -- 1: a file in two pieces ---------------------------------------------------------------------------------

class TestPieces(_Base):

    def two_pieces(self):
        p1 = _clip(self.scene, "P1", "//media/talk.wav", left=1, right=1001)
        p2 = _clip(self.scene, "P2", "//media/talk.wav", left=1001, right=2001)
        return p1, p2

    def test_a_file_in_two_pieces_neither_transcribed_is_one_request_for_both(self):
        p1, p2 = self.two_pieces()
        job = self.ops.transcribe_job(self.scene, [p1, p2], None, None, self.ops._transcribe_finish, what="Transcribe")
        self.assertEqual([r[0] for r in self.fake.requests], ["P1"], "one request for the file")
        self.assertEqual(sorted(job["missing"]), ["P1", "P2"])
        self.assertEqual(job["sources"], ["P1", "P2"])

    def test_only_one_piece_transcribed_asks_for_the_other(self):
        p1, p2 = self.two_pieces()
        self.have.add("talk.wav")
        self.covered = {"P1"}
        job = self.ops.transcribe_job(self.scene, [p1, p2], None, None, self.ops._transcribe_finish, what="Transcribe")
        self.assertEqual(job["missing"], ["P2"])
        self.assertEqual([r[0] for r in self.fake.requests], ["P2"])

    def test_the_transcribe_dialog_for_those_clips_works_on_them_not_on_the_selection(self):
        p1, p2 = self.two_pieces()
        other = _clip(self.scene, "Other", "//media/o.wav", channel=3)
        other.select = True
        op = self.transcribe_op()
        op.clips = "P1\nP2"
        op.execute(SimpleNamespace(scene=self.scene, window=None, window_manager=None))
        self.assertEqual([r[0] for r in self.fake.requests], ["P1"], "the file of P1 and P2, not Other")


class TestPiecesEdit(Stubs, CE._Env):
    """Edit by Transcript, and the export for its document, on a file cut into two pieces."""

    def setUp(self):
        super().setUp()
        self.install_stubs()
        self.addCleanup(setattr, self.ops.bpy, "ops", self.ops.bpy.ops)
        self.p1 = _clip(self.scene, "P1", "//media/talk.wav", left=1, right=1001)
        self.p2 = _clip(self.scene, "P2", "//media/talk.wav", left=1001, right=2001)
        self.opened, self.shown = [], []
        self.text = CE._Text("talk transcript")
        self.tops.open_transcript = lambda scene, strip, path="": self.opened.append(strip.name) or (self.text, "")
        self.tops.show_text = lambda ctx, text: self.shown.append(text.name) or True

    def test_edit_by_transcript_on_the_first_piece_transcribes_the_whole_file(self):
        ctx, _calls = self.window()
        op = self.op(self.tops.BFACW_OT_open_transcript, strip="P1", transcript_path="")
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(sorted(self.ops._PENDING[0]["sources"]), ["P1", "P2"], "both pieces' parts are asked for")
        self.assertEqual([r[0] for r in self.fake.requests], ["P1"], "one request for the file")

    def test_edit_by_transcript_with_one_piece_there_asks_for_the_other(self):
        self.have.add("talk.wav")
        self.covered = {"P1"}
        ctx, _calls = self.window()
        op = self.op(self.tops.BFACW_OT_open_transcript, strip="P1", transcript_path="")
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(self.ops._PENDING[0]["missing"], ["P2"])

    def test_with_both_pieces_there_it_opens_at_once(self):
        self.have.add("talk.wav")
        ctx, _calls = self.window()
        op = self.op(self.tops.BFACW_OT_open_transcript, strip="P1", transcript_path="")
        self.assertEqual(op.execute(ctx), {'FINISHED'})
        self.assertEqual((self.fake.requests, self.opened), ([], ["P1"]))

    def test_the_export_asks_for_its_own_clips_and_never_the_selection(self):
        self.have.add("talk.wav")
        self.covered = {"P1"}
        self.p1.select, self.p2.select = True, False        # the selection is P1: the document's clips are both pieces
        asked = []
        self.bpy.ops = SimpleNamespace(bfacw=SimpleNamespace(transcribe=lambda *a, **k: asked.append((a, k))))
        self.ops.bpy.ops = self.bpy.ops
        op = self.ops.BFACW_OT_captions_export_srt()
        reports = []
        op.report = lambda kind, msg: reports.append((sorted(kind)[0], msg))
        op.source, op.scope, op.media, op.scene_name = "TRANSCRIPT", "SELECTED", self.tops._norm(self.tops.strip_path(self.p1)), "Scene"
        op.properties = SimpleNamespace(is_property_set=lambda n: n in ("source", "scope"))
        ctx = SimpleNamespace(scene=self.scene, workspace=None, sequencer_scene=self.scene)
        self.assertEqual(op.invoke(ctx, None), {'CANCELLED'})
        self.assertEqual(len(asked), 1)
        (args, kwargs), = asked
        self.assertEqual(kwargs["scene_name"], "Scene")
        self.assertIn("P2", kwargs["clips"].split(chr(10)))
        self.assertIn("Transcribe first: P2 isn't transcribed yet", reports[-1][1])

    def test_the_header_export_uses_the_documents_own_scene(self):
        tops = self.tops
        entry = [e for e in tops._entries(False) if e.get("idname") == "bfacw.captions_export_srt"][0]
        made = []
        layout = SimpleNamespace(operator=lambda idname, **kw: made.append(SimpleNamespace(idname=idname, **kw)) or made[-1])
        tops._draw_entry(layout, entry, {"source": "c:/m/a.wav", "scene": "Other"}, SimpleNamespace(), True, True)
        self.assertEqual((made[0].media, made[0].scene_name), ("c:/m/a.wav", "Other"))


# -- 3: the result line --------------------------------------------------------------------------------------------

class TestResultLine(_Base):

    def item(self, **kw):
        return dict({"path": "//media/talk.wav", "name": "P3", "seconds": 66.0, "need": None, "before": 0}, **kw)

    def test_everything_new_says_the_words_of_the_clip(self):
        self.have.add("talk.wav")
        self.words["talk.wav"] = T._run(" ".join("w%d" % i for i in range(90)), step=0.5)
        self.assertEqual(self.ops.transcribe_result_text([self.item()], None, [""]), "Transcribed 1:06 of 'P3' (90 words)")

    def test_a_part_added_says_more_and_what_the_clip_has_now(self):
        self.have.add("talk.wav")
        self.words["talk.wav"] = T._run(" ".join("w%d" % i for i in range(180)), step=0.25)
        text = self.ops.transcribe_result_text([self.item(seconds=60.0, before=90)], None, [""])
        self.assertEqual(text, "Transcribed 1:00 more of 'P3' (the clip now has 180 words)")

    def test_several_clips_say_the_clips_have_words(self):
        self.have.add("talk.wav")
        self.words["talk.wav"] = T._run("one two three")
        text = self.ops.transcribe_result_text([self.item(many=True, before=1, seconds=64.0, name="PC and PD")], None, [""])
        self.assertEqual(text, "Transcribed 1:04 more of 'PC and PD' (the clips now have 3 words)")

    def test_the_words_are_counted_over_the_parts_the_clips_show(self):
        self.have.add("talk.wav")
        self.words["talk.wav"] = T._run(" ".join("w%d" % i for i in range(40)), step=0.5)        # 0 to 20 s
        text = self.ops.transcribe_result_text([self.item(need=[(0.0, 10.0)])], None, [""])
        self.assertIn("(20 words)", text)

    def test_a_failed_file_has_only_its_failure_and_the_others_keep_their_line(self):
        self.have.update({"a.wav", "b.wav"})
        self.words["a.wav"] = T._run("one two three")
        good = self.item(path="//media/a.wav", name="A")
        bad = self.item(path="//media/b.wav", name="B")
        text = self.ops.transcribe_result_text([good, bad], None, ["", "The speech server did not answer."])
        self.assertEqual(text, "Transcribed 1:06 of 'A' (3 words). The speech server did not answer.")
        self.assertNotIn("'B'", text)

    def test_when_every_file_failed_it_is_an_error_with_the_failures_alone(self):
        with self.assertRaises(self.ops.CaptionsError) as ctx:
            self.ops.transcribe_result_text([self.item()], None, ["Transcribing P3 failed."])
        self.assertEqual(str(ctx.exception), "Transcribing P3 failed.")

    def test_the_finish_matches_each_answer_to_its_file(self):
        self.have.update({"a.wav", "b.wav"})
        self.words["a.wav"] = T._run("one two")
        job = {"read": [self.item(path="//media/a.wav", name="A"), self.item(path="//media/b.wav", name="B")],
               "file_refs": [{"checker": 0, "error": ""}, {"checker": 1, "error": ""}], "errors": [], "language": None,
               "left_out": []}
        text = self.ops._transcribe_finish(job, [{"status": "ok"}, {"status": "error", "message": "B failed."}])
        self.assertEqual(text, "Transcribed 1:06 of 'A' (2 words). B failed.")
        self.assertTrue(job["warn"])

    def test_a_movie_and_its_sound_overlapping_but_not_equal_are_one_clip_named_by_the_first_selected(self):
        sound = _clip(self.scene, "P3 audio", "//media/talk.wav", left=10, right=3000)
        movie = _clip(self.scene, "P3", "//media/talk.wav", channel=2, type_="MOVIE", left=1, right=3001)
        rows = [{"path": "//media/talk.wav", "strips": [movie, sound], "missing": [movie, sound], "doc": None}]
        plan = self.ops._read_plan(rows, self.scene, None)
        self.assertEqual(plan[0]["name"], "P3", "by the strip the user selected, not by the file")

    def test_several_clips_of_one_file_are_named_by_their_strips(self):
        a = _clip(self.scene, "P1", "//media/talk.wav", left=1, right=1001)
        b = _clip(self.scene, "P2", "//media/talk.wav", left=1001, right=2001)
        rows = [{"path": "//media/talk.wav", "strips": [a, b], "missing": [a, b], "doc": None}]
        self.assertEqual(self.ops._read_plan(rows, self.scene, None)[0]["name"], "P1 and P2")


# -- 4: Esc ends one tool's wait ------------------------------------------------------------------------------

class TestEsc(_Base):

    def test_esc_in_auto_captions_leaves_edit_by_transcript_on_another_file_waiting(self):
        a = _clip(self.scene, "A", "//media/a.wav")
        b = _clip(self.scene, "B", "//media/b.wav", channel=2)
        ctx, calls = self.window()
        op_a = self.ops.BFACW_OT_transcribe()
        op_a.scope, op_a.language, op_a.clips, op_a.scene_name = "SELECTED", "auto", "", ""
        op_a.report = lambda *a_: None
        b.select = False
        self.assertEqual(op_a.execute(ctx), {'RUNNING_MODAL'})
        job_b = self.ops.transcribe_job(self.scene, [b], None, None, lambda j, r: "opened", what="Edit by Transcript",
                                        stopped="Edit by Transcript stopped: nothing was opened.")
        job_a = self.ops._PENDING[0]
        self.assertEqual({j["what"] for j in self.ops._PENDING}, {"Transcribe", "Edit by Transcript"})
        self.assertEqual(op_a.modal(ctx, ESC), {'CANCELLED'})
        self.assertEqual(job_a["state"], "stopped")
        self.assertEqual(job_b["state"], "running", "the other tool's wait goes on")
        self.assertEqual(self.ops._PENDING, [job_b])
        self.assertEqual(self.fake.stopped, ["A"], "only A's request was stopped")
        self.assertTrue(self.timers, "the timer waits for B still")
        self.fake.done.add("B")
        self.timers[0]()
        self.assertEqual((job_b["state"], job_b["message"]), ("done", "opened"))

    def test_a_cancelled_modal_ends_only_its_own_job(self):
        a = _clip(self.scene, "A", "//media/a.wav")
        b = _clip(self.scene, "B", "//media/b.wav", channel=2)
        ctx, _calls = self.window()
        job_a = self.ops.transcribe_job(self.scene, [a], None, None, lambda j, r: "x", what="Auto Captions")
        job_b = self.ops.transcribe_job(self.scene, [b], None, None, lambda j, r: "y", what="Transcribe")
        op = SimpleNamespace(_job=job_a, _timer=None)
        self.ops.wait_cancel(op, ctx)
        self.assertEqual((job_a["state"], job_b["state"]), ("stopped", "running"))

    def test_when_another_request_keeps_the_speech_job_alive_transcribe_says_so(self):
        a = _clip(self.scene, "A", "//media/a.wav")
        self.fake.extra.add("A")
        ctx, _calls = self.window()
        op = self.transcribe_op()
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(op.modal(ctx, ESC), {'CANCELLED'})
        self.assertEqual(op.reports[-1], ('WARNING', "Transcribe stopped waiting; the transcription goes on for another request."))
        self.assertIsNotNone(a)

    def test_when_nobody_else_waits_the_stop_is_total_and_says_nothing_was_saved(self):
        _clip(self.scene, "A", "//media/a.wav")
        ctx, _calls = self.window()
        op = self.transcribe_op()
        op.execute(ctx)
        self.assertEqual(op.modal(ctx, ESC), {'CANCELLED'})
        self.assertEqual(op.reports[-1], ('WARNING', "Transcribe stopped: nothing was saved."))


class TestEditEsc(CE._Env):
    """Esc in Edit by Transcript opens nothing: the real open_transcript is not reached (a spy, not a stub)."""

    _speech_stand_ins = TC.TestCaptionStrips._speech_stand_ins
    _window = TC.TestCaptionStrips._window

    def test_esc_never_reaches_open_transcript(self):
        app = self.ops.bpy.app
        self.addCleanup(setattr, self.ops.bpy, "app", app)
        flags, timers, lj = self._speech_stand_ins(background=False)
        lj.running = lambda: []
        clip = _clip(self.scene)
        reached = []
        real = self.tops.open_transcript
        self.tops.open_transcript = lambda *a, **k: reached.append(a) or real(*a, **k)
        ctx, _calls = self._window()
        op = self.op(self.tops.BFACW_OT_open_transcript, strip=clip.name, transcript_path="")
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(op.modal(ctx, ESC), {'CANCELLED'})
        flags["done"] = True
        self.assertEqual((reached, len(self.bpy.data.texts), self.ops._PENDING), ([], 0, []))

    def test_the_finish_when_the_clip_is_gone_raises_instead_of_opening(self):
        job = {"scene": "Scene", "uid": None, "params": {"strip": "gone"}, "errors": [], "undo": False}
        with self.assertRaises(self.ops.CaptionsError) as ctx:
            self.tops._finish_open(job, [])
        self.assertIn("The clip is gone", str(ctx.exception))
        gone = dict(job, scene="No such scene")
        with self.assertRaises(self.ops.CaptionsError):
            self.tops._finish_open(gone, [])

    def test_a_retimed_clip_refuses_with_the_reason_not_with_transcribes_it_first(self):
        app = self.ops.bpy.app
        self.addCleanup(setattr, self.ops.bpy, "app", app)
        flags, _timers, lj = self._speech_stand_ins(background=False)
        clip = _clip(self.scene)
        clip.retiming_keys = [object()]
        ctx, _calls = self._window()
        op = self.op(self.tops.BFACW_OT_open_transcript, strip=clip.name, transcript_path="")
        self.assertEqual(op.execute(ctx), {'CANCELLED'})
        kind, text = self.reports[-1]
        self.assertIn("'speech' is retimed: its speech cannot be mapped to the timeline; it is left out", text)
        self.assertNotIn("transcribes", text)
        self.assertEqual(flags["started"], [])

    def test_a_muted_piece_of_a_file_whose_other_piece_counts_still_refuses_for_the_muted_one(self):
        app = self.ops.bpy.app
        self.addCleanup(setattr, self.ops.bpy, "app", app)
        flags, _timers, _lj = self._speech_stand_ins(background=False)
        _clip(self.scene, "P1", left=1, right=1001)
        muted = _clip(self.scene, "P2", left=1001, right=2001)
        muted.mute = True
        ctx, _calls = self._window()
        op = self.op(self.tops.BFACW_OT_open_transcript, strip="P2", transcript_path="")
        self.assertEqual(op.execute(ctx), {'CANCELLED'})
        self.assertIn("'P2' is muted", self.reports[-1][1])
        self.assertEqual(flags["started"], [])

    def test_the_mode_switch_from_edit_captions_transcribes_first_like_the_button(self):
        app = self.ops.bpy.app
        self.addCleanup(setattr, self.ops.bpy, "app", app)
        text = self.opened()                                 # captions of the clip, from a transcript file
        flags, timers, lj = self._speech_stand_ins(background=False)
        lj.running = lambda: []
        ctx, calls = self._window()
        ctx.space_data = SimpleNamespace(type='TEXT_EDITOR', text=text)
        ctx.scene = self.scene
        ctx.sequencer_scene = self.scene
        op = self.op(self.cops.BFACW_OT_text_mode, mode="TRANSCRIPT")
        self.tops.open_transcript = mock.Mock(return_value=(text, ""))
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(flags["started"][0][0], self.clip.name)
        self.tops.open_transcript.assert_not_called()


# -- 5: small things ----------------------------------------------------------------------------------------------

class TestSmall(_Base):

    def test_the_chat_tools_say_it_short_for_a_model(self):
        import test_transcript_edit_dead_strips as D
        tops = D.sys.modules.get(TC._PKG + ".transcript_edit_ops") or None
        if tops is None:
            self.skipTest("transcript_edit_ops is not loaded in this run")
        self.assertEqual(tops.NOT_TRANSCRIBED_TOOL.format("speech"), "“speech” isn't transcribed yet: call transcribe_strip first")
        strip = SimpleNamespace(name="speech")
        self.assertEqual(tops.covered_problem(None, strip, "no/such/file.json", tool=True),
                         tops.NOT_TRANSCRIBED_TOOL.format("speech"))
        self.assertEqual(tops.covered_problem(None, strip, "no/such/file.json"), tops.NOT_TRANSCRIBED.format("speech"))

    def test_the_stale_poll_message_does_not_say_that_has_been_transcribed(self):
        source = (TC._ADDON / "transcript_edit_ops.py").read_text(encoding="utf-8")
        self.assertNotIn('poll_message_set("Select a sound or movie strip that has been transcribed")', source)

    def test_the_language_is_remembered_only_by_a_run_that_transcribed(self):
        _clip(self.scene)
        self.have.add("talk.wav")
        op = self.transcribe_op(language="es")
        self.assertEqual(op.execute(SimpleNamespace(scene=self.scene)), {'FINISHED'})
        self.assertEqual(op.reports[-1], ('INFO', "Already transcribed"))
        self.assertIsNone(self.ops.cm.MEMORY.recall(self.scene).get("language"))
        self.have.clear()
        op = self.transcribe_op(language="es")
        op.execute(SimpleNamespace(scene=self.scene))
        self.assertEqual(self.ops.cm.MEMORY.recall(self.scene).get("language"), "es")

    def test_the_srt_line_count_follows_the_style_when_the_saved_lines_say_as_the_style(self):
        self.have.add("talk.wav")
        clip = _clip(self.scene, left=1, right=3001)
        self.ops.cm.MEMORY.remember(self.scene, {"style": "BOLD_POP", "lines": "STYLE"})
        self.assertEqual(self.ops.transcript_subtitles(self.scene, [clip], None)["max_lines"], 1, "Bold Pop is one line")
        self.ops.cm.MEMORY.remember(self.scene, {"style": "BOLD_POP", "lines": "2"})
        self.assertEqual(self.ops.transcript_subtitles(self.scene, [clip], None)["max_lines"], 2)
        self.ops.cm.MEMORY.remember(self.scene, {"style": "CLEAN", "lines": "STYLE"})
        self.assertEqual(self.ops.transcript_subtitles(self.scene, [clip], None)["max_lines"], 2)

    def test_the_export_uses_that_scene_not_the_sequencers(self):
        other = TC._Scene()
        other.name = "Other"
        self.ops.bpy.data.scenes["Other"] = other
        self.addCleanup(self.ops.bpy.data.scenes.pop, "Other", None)
        op = self.ops.BFACW_OT_captions_export_srt()
        op.scene_name = "Other"
        self.assertIs(op._scene(SimpleNamespace(scene=self.scene, workspace=None, sequencer_scene=self.scene)), other)

    def test_the_export_invoke_chooses_the_source(self):
        helper = self.ops.ExportHelper
        with mock.patch.object(helper, "invoke", lambda self, ctx, ev: {'RUNNING_MODAL'}, create=True):
            self.have.add("talk.wav")
            _clip(self.scene, left=1, right=3001)
            ctx = SimpleNamespace(scene=self.scene, workspace=None, sequencer_scene=self.scene)
            op = self.ops.BFACW_OT_captions_export_srt()
            op.scope, op.source, op.media, op.scene_name, op.selected_only = "SELECTED", "CAPTIONS", "", "", False
            op.properties = SimpleNamespace(is_property_set=lambda n: False)
            op.report = lambda *a: None
            self.assertEqual(op.invoke(ctx, None), {'RUNNING_MODAL'})
            self.assertEqual(op.source, "TRANSCRIPT", "no captions: the transcript")
            # captions on the timeline: the captions are the default
            cap_strip = _clip(self.scene, "cap", "//x.wav", channel=5, type_="SOUND")
            with mock.patch.object(self.ops, "caption_lines", lambda scene, selected_only=False: [cap_strip]):
                op.source = "TRANSCRIPT"
                self.assertEqual(op.invoke(ctx, None), {'RUNNING_MODAL'})
                self.assertEqual(op.source, "CAPTIONS")
            # a source the caller passed is kept
            op.properties = SimpleNamespace(is_property_set=lambda n: n == "source")
            op.source = "TRANSCRIPT"
            with mock.patch.object(self.ops, "caption_lines", lambda scene, selected_only=False: [cap_strip]):
                op.invoke(ctx, None)
            self.assertEqual(op.source, "TRANSCRIPT")


# -- Ranges over several files -------------------------------------------------------------------------------------

class TestRanges(_Base):

    def three_files(self):
        a = _clip(self.scene, "A", "//media/a.wav", left=1, right=500)
        b = _clip(self.scene, "B", "//media/b.wav", channel=2, left=2000, right=2500)
        c = _clip(self.scene, "C", "//media/c.wav", channel=3, left=1, right=400)
        for s in (a, b, c):
            s.select = False
        return a, b, c

    def test_whole_edit_transcribes_every_file(self):
        a, b, c = self.three_files()
        self.scene.frame_end = 3000
        ctx, _calls = self.window()
        op = self.transcribe_op(scope="EDIT")
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(sorted(r[0] for r in self.fake.requests), ["A", "B", "C"])

    def test_scene_frame_range_reads_only_the_clips_inside_it(self):
        a, b, c = self.three_files()
        self.scene.frame_end = 600
        self.scene.use_preview_range = False
        ctx, _calls = self.window()
        op = self.transcribe_op(scope="SCENE")
        self.assertEqual(op.execute(ctx), {'RUNNING_MODAL'})
        self.assertEqual(sorted(r[0] for r in self.fake.requests), ["A", "C"], "B is outside frames 1 to 600")

    def test_the_result_has_a_line_per_file(self):
        a, b, c = self.three_files()
        self.scene.frame_end = 3000
        ctx, _calls = self.window()
        op = self.transcribe_op(scope="EDIT")
        op.execute(ctx)
        for name in ("A", "B", "C"):
            self.fake.done.add(name)
        self.have.update({"a.wav", "b.wav", "c.wav"})
        self.timers[0]()
        self.assertEqual(op.modal(ctx, TICK), {'FINISHED'})
        text = op.reports[-1][1]
        self.assertEqual(text.count("Transcribed 0:30 of"), 3, text)
        for name in ("'A'", "'B'", "'C'"):
            self.assertIn(name, text)


# -- the cues ---------------------------------------------------------------------------------------------------------

class TestCuesFromClips(_Base):

    def setUp(self):
        super().setUp()
        self.have.add("talk.wav")
        self.words["talk.wav"] = T._run("alpha beta gamma delta", start=10.0)         # 10.0 10.5 11.0 11.5 s of the file

    def cues(self, clips, **kw):
        return self.ops.transcript_subtitles(self.scene, clips, None, **kw)["cues"]

    def test_a_sound_offset_slips_the_words_on_the_timeline(self):
        clip = _clip(self.scene, left=1, right=3001)
        clip.sound_offset = 2.0                               # the sound plays 2 s earlier than its content says
        (start, _end, text), = self.cues([clip])
        self.assertAlmostEqual(start, 8.0, places=2)
        self.assertEqual(text, "alpha beta gamma delta")

    def test_a_ripple_piece_shifts_its_words_to_where_it_plays(self):
        # two pieces of one file: media 0 to 10.8 s at the start, then media 10.8 s onward moved 5 s later by an edit
        one = _clip(self.scene, "A", left=1, right=1 + int(24 * 10.8))
        two = _clip(self.scene, "B", channel=2, left=1 + int(24 * 10.8) + 120, right=3001)
        two.content_start = float(two.left_handle) - 24 * 10.8
        two.select = True
        cues = self.cues([one, two])
        starts = [round(c[0], 1) for c in cues]
        self.assertEqual(starts[0], 10.0, "alpha, in the first piece")
        self.assertAlmostEqual(cues[-1][0], (two.left_handle + 24 * (11.0 - 10.8) - 1) / 24.0, places=1)
        self.assertGreater(cues[-1][0], 15.0, "the second piece plays 5 s later")

    def test_a_movie_with_its_sound_is_written_once(self):
        sound = _clip(self.scene, "S", left=1, right=3001)
        movie = _clip(self.scene, "M", channel=2, type_="MOVIE", left=1, right=3001)
        got = self.ops.transcript_subtitles(self.scene, [movie, sound], None)
        self.assertEqual(len(got["cues"]), 1)
        self.assertEqual(got["captioned"], ["S"])

    def test_scene_frame_range_limits_the_cues_to_its_frames(self):
        clip = _clip(self.scene, left=1, right=3001)
        # the frames of the first half second of speech only: the words that start before frame 1 + 24 * 11
        got = self.ops.transcript_subtitles(self.scene, [clip], None, frame_range=(1, 1 + 24 * 11))
        self.assertEqual([c[2] for c in got["cues"]], ["alpha beta"])
        self.assertLessEqual(got["cues"][0][1], 10.0 + 1.0 + 1e-6)


if __name__ == "__main__":
    unittest.main()
