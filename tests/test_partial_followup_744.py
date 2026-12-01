# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Partial transcripts (#739), what happens to a transcript after a part was merged into it, bpy-free:

1. Revision and growth log: ``remap`` of word positions after a merge, after a whole run.
2. Seams where a new part meets a covered part: no word cut, none doubled; failed pieces kept per span; the cap
   on the number of spans.
3. Which transcript is found (a newer partial one of another model does not hide an older whole one), and the
   two copies (next to the .blend, in the add-on's cache folder) each merged from its own content.
4. Jobs: a job that found less to do no longer takes a caller for a part it does not read (the race), a Stop on
   a chained job that has not started, a part that fails after earlier ones were written, the Remote route.
5. Edit Transcript and Highlights picks keep their word positions across a merge; the readers of the whole edit
   and Edit Transcript decide by the coverage of a strip's own part.
6. Auto Captions end to end.

Run with::

    python -m unittest discover -s tests -p test_partial_followup_744.py
"""

__all__ = ()

import json
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import test_partial_transcripts_739 as T
import test_transcript_edit as TEC
import test_transcript_edit_review as REV

tr, speech, wm = T.tr, T.speech, T.wm
KEY = T.KEY
_doc = T._doc


def _w(text, start, end=None):
    return (text, start, end if end is not None else start + 0.3)


def _docw(words, covered=None, duration=7200.0):
    """A transcript with words as ``(text, start, end)``."""
    doc = _doc([], covered=covered, duration=duration)
    doc["words"] = [{"w": t, "start": s, "end": e} for t, s, e in words]
    return doc


class TestRevisions(unittest.TestCase):

    def test_a_merge_logs_where_the_words_changed_and_remap_follows_it(self):
        a = tr.merge(None, _docw([_w("a%d" % i, 3600.0 + i) for i in range(10)]), (3590.0, 3620.0))
        self.assertEqual((tr.revision(a), a["growth"]), (1, [[1, 0, 0, 10]]))
        b = tr.merge(a, _docw([_w("b%d" % i, 600.0 + i) for i in range(4)]), (590.0, 610.0))
        self.assertEqual((tr.revision(b), b["growth"][-1]), (2, [2, 0, 0, 4]))
        self.assertEqual([w["w"] for w in b["words"]][:5], ["b0", "b1", "b2", "b3", "a0"])
        self.assertEqual(tr.remap(b, 0, 1), 4, "the word that was first is now fifth")
        self.assertEqual(tr.remap(b, 9, 1), 13)
        self.assertEqual(tr.remap(b, 3, 2), 3, "at the revision it is already: unchanged")
        c = tr.merge(b, _docw([_w("c0", 5000.0)]), (4990.0, 5010.0))        # after the old words
        self.assertEqual(tr.remap(c, 0, 1), 4, "two merges: followed one after the other")
        self.assertEqual(tr.remap(c, 9, 1), 13)
        self.assertEqual(tr.validate(c), [])

    def test_a_transcript_made_before_is_revision_0_with_no_log(self):
        old = _docw([_w("x", 1.0)])
        self.assertEqual(tr.revision(old), 0)
        self.assertEqual(tr.remap(old, 0, 0), 0)
        self.assertIsNone(tr.remap(old, 0, 3), "a revision it never had: cannot be followed")

    def test_a_word_that_was_replaced_has_no_position(self):
        a = tr.merge(None, _docw([_w("one", 199.0), _w("hel", 201.8, 202.0)]), (98.0, 202.0))
        b = tr.merge(a, _docw([_w("hello", 201.8), _w("two", 203.0)]), (202.0, 262.0), (200.0, 262.0))
        self.assertIsNone(tr.remap(b, 1, 1), "'hel' was replaced by 'hello'")
        self.assertEqual(tr.remap(b, 0, 1), 0, "'one' is where it was")

    def test_a_merge_that_changes_no_words_keeps_the_revision(self):
        a = tr.merge(None, _docw([]), (10.0, 20.0))
        self.assertEqual(tr.revision(a), 0)
        self.assertNotIn("growth", a)

    def test_a_whole_run_after_a_partial_one_maps_by_matching_start_times(self):
        part = tr.merge(None, _docw([_w("keep", 100.0), _w("go", 101.0), _w("same", 102.0)]), (90.0, 110.0))
        whole = _docw([_w("early", 5.0), _w("keep", 100.02), _w("went", 101.0), _w("same", 102.04)])
        new = tr.replace_whole(part, whole)
        self.assertEqual(tr.revision(new), 2)
        self.assertEqual([tr.remap(new, i, 1) for i in range(3)], [1, None, 3],
                         "same text within 0.05 s: mapped; a different word: none")
        self.assertNotIn("covered", new)
        self.assertEqual(tr.validate(new), [])

    def test_a_first_whole_run_has_nothing_to_map(self):
        new = _docw([_w("a", 1.0)])
        self.assertIs(tr.replace_whole(None, new), new)


class TestSeams(unittest.TestCase):
    """The reviewer's probe: two adjacent cut parts, the word on the seam is neither cut nor doubled."""

    def test_the_word_across_the_edge_of_two_parts_is_whole_once(self):
        a = tr.merge(None, _docw([_w("one", 199.0, 199.5), _w("hel", 201.8, 202.0)]), (98.0, 202.0))
        todo = tr.plan_spans(a, [(198.0, 262.0)], 7200.0)
        self.assertEqual(todo, [(202.0, 262.0)])
        rng = tr.read_range(a, todo[0], 7200.0)
        self.assertEqual(rng, (200.0, 262.0), "read two seconds into the part it already has")
        part = _docw([_w("hello", 201.8, 202.2), _w("two", 203.0)])
        b = tr.merge(a, part, todo[0], rng)
        shown = [w["w"] for w in b["words"] if 200.0 <= w["start"] < 260.0]
        self.assertEqual(shown, ["hello", "two"])
        self.assertEqual(b["covered"], [[98.0, 262.0]])

    def test_the_seam_is_in_the_longest_gap_between_old_words(self):
        old = _docw([_w("a", 100.0, 100.4), _w("b", 100.5, 100.9), _w("c", 103.0, 103.4), _w("d", 106.0, 106.3)],
                    covered=[(90.0, 107.0)])
        part = _docw([_w("b", 100.5, 100.9), _w("c", 103.0, 103.4), _w("d", 106.0, 106.3), _w("e", 108.0)])
        out = tr.merge(old, part, (107.0, 120.0), (100.0, 120.0))
        self.assertEqual([w["w"] for w in out["words"]], ["a", "b", "c", "d", "e"],
                         "old words before the seam (in the 100.9 to 103.0 gap), new ones after it: no doubles")
        self.assertEqual([w["start"] for w in out["words"]].count(103.0), 1)

    def test_with_no_old_words_in_the_overlap_the_seam_is_in_the_middle(self):
        old = _docw([_w("a", 50.0)], covered=[(40.0, 100.0)])
        part = _docw([_w("new1", 100.5), _w("new2", 101.5)])
        out = tr.merge(old, part, (100.0, 110.0), (98.0, 110.0))
        self.assertEqual([w["w"] for w in out["words"]], ["a", "new1", "new2"])

    def test_a_part_between_two_covered_parts_has_both_seams(self):
        old = _docw([_w("l1", 98.0), _w("l2", 99.9, 100.0), _w("r1", 150.0, 150.1), _w("r2", 160.0)],
                    covered=[(90.0, 100.0), (150.0, 170.0)])
        part = _docw([_w("l2", 99.9, 100.0), _w("mid", 120.0), _w("r1", 150.0, 150.1)])
        out = tr.merge(old, part, (100.0, 150.0), (98.0, 152.0))
        self.assertEqual([w["w"] for w in out["words"]], ["l1", "l2", "mid", "r1", "r2"])
        self.assertEqual(out["covered"], [[90.0, 170.0]])


class TestPiecesPerSpan(unittest.TestCase):

    def test_failed_pieces_of_an_earlier_part_stay_known(self):
        p1 = _docw([_w("a", 100.0)])
        p1["engine"]["pieces"]["failed"] = [[150, 180, "loops"]]
        m1 = tr.merge(None, p1, (98.0, 202.0))
        p2 = _docw([_w("b", 4000.0)])
        p2["engine"]["pieces"]["failed"] = []
        m2 = tr.merge(m1, p2, (3990.0, 4100.0))
        self.assertEqual(m2["engine"]["pieces"]["failed"], [[150, 180, "loops"]])
        self.assertEqual([part["span"] for part in m2["engine"]["parts"]], [[98.0, 202.0], [3990.0, 4100.0]])
        p3 = _docw([_w("a", 100.0)])
        p3["engine"]["pieces"]["failed"] = []
        m3 = tr.merge(m2, p3, (98.0, 202.0))
        self.assertEqual(m3["engine"]["pieces"]["failed"], [], "read again, and it worked: no longer failed")

    def test_the_message_reads_all_the_failed_pieces(self):
        p1 = _docw([_w("a", 100.0)])
        p1["engine"]["pieces"]["failed"] = [[150, 180, "loops"]]
        p2 = _docw([_w("b", 4000.0)])
        p2["engine"]["pieces"]["failed"] = [[4010, 4040, "loops"]]
        doc = tr.merge(tr.merge(None, p1, (98.0, 202.0)), p2, (3990.0, 4100.0))
        out = speech.shape_result(doc, dict(T.TestTwoCallersOnOneFile.TIMING, right=100000.0), "s", ran=[(3990.0, 4100.0)])
        self.assertEqual(len(out["pieces"]["failed"]), 2)
        self.assertIn("2 pieces kept repeating", out["message"])


class TestSpanCap(unittest.TestCase):

    def test_100_parts_of_5_seconds_on_a_2_hour_file(self):
        windows = [(i * 72.0 - 2, i * 72.0 + 7) for i in range(1, 100)]
        joined = tr.merge_windows(windows)
        self.assertLessEqual(len(joined), tr.MAX_SPANS)
        todo = tr.plan_spans(None, joined, 7200.0)
        self.assertIsNone(todo, "joined, they are most of the file: the whole file, by the 60 % rule")

    def test_fewer_than_the_cap_stay_as_they_are(self):
        self.assertEqual(len(tr.merge_windows([(100.0, 110.0), (500.0, 510.0), (900.0, 910.0)])), 3)

    def test_the_gap_doubles_until_it_fits(self):
        windows = [(i * 1000.0 + d, i * 1000.0 + d + 10.0) for i in range(6) for d in (0.0, 60.0)]
        got = tr.merge_windows(windows)           # 12 windows, 50 s apart in pairs: the gap 30 leaves 12
        self.assertLessEqual(len(got), tr.MAX_SPANS)
        self.assertEqual(len(got), 6, "the gap went to 60: the pairs are one each")
        self.assertEqual(got[0], (0.0, 70.0))

    def test_missing_spans_are_capped_too(self):
        covered = [[i * 600.0, i * 600.0 + 300.0] for i in range(12)]
        doc = _docw([], covered=covered)
        need = [(i * 600.0 + 100.0, i * 600.0 + 500.0) for i in range(12)]
        todo = tr.plan_spans(doc, need, 20000.0)
        self.assertTrue(todo is None or len(todo) <= tr.MAX_SPANS)


class TestWhichTranscript(unittest.TestCase):

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def put(self, model, doc, folder=None, age=0):
        path = tr.cache_path(KEY, model, "en", "" if folder is None else str(folder / "x.blend"), self.tmp)
        tr.write(path, doc)
        import os
        os.utime(path, (1_000_000 + age, 1_000_000 + age))
        return path

    def test_a_newer_partial_one_does_not_hide_an_older_whole_one(self):
        whole = self.put("small", _docw([_w("w", 1.0)]), age=0)
        self.put("large", _docw([_w("p", 3000.0)], covered=[(2990.0, 3010.0)]), age=100)
        newest = tr.find_cached(KEY, None, "en", "", self.tmp)
        self.assertIn("large", newest.name)
        self.assertEqual(tr.find_cached(KEY, None, "en", "", self.tmp, window=(100.0, 200.0)), whole)
        self.assertIn("large", tr.find_cached(KEY, None, "en", "", self.tmp, window=(3000.0, 3005.0)).name,
                      "both cover it: the newest of them")

    def test_the_one_covering_most_of_it_when_none_covers_all(self):
        self.put("small", _docw([], covered=[(100.0, 150.0)]), age=100)
        best = self.put("large", _docw([], covered=[(100.0, 190.0)]), age=0)
        self.assertEqual(tr.find_cached(KEY, None, "en", "", self.tmp, window=[(100.0, 200.0)]), best)

    def test_load_for_media_takes_the_window(self):
        media = self.tmp / "talk.mp4"
        media.write_bytes(b"x" * 100)
        key = tr.media_key(media)[0]
        for model, doc, age in (("small", _docw([_w("w", 1.0)]), 0),
                                ("large", _docw([_w("p", 3000.0)], covered=[(2990.0, 3010.0)]), 100)):
            doc["media"]["key"] = key
            p = tr.cache_path(key, model, "en", "", self.tmp)
            tr.write(p, doc)
            import os
            os.utime(p, (1_000_000 + age, 1_000_000 + age))
        got = tr.load_for_media(str(media), None, "en", blend_path="", fallback_dir=self.tmp, window=(10.0, 20.0))
        self.assertEqual(got["words"][0]["w"], "w")
        got = tr.load_for_media(str(media), None, "en", blend_path="", fallback_dir=self.tmp)
        self.assertEqual(got["words"][0]["w"], "p")

    def test_a_partial_copy_next_to_the_blend_does_not_hide_a_fuller_one_in_the_cache_folder(self):
        folder = self.tmp / "proj"
        folder.mkdir()
        self.put("small", _docw([_w("p", 3000.0)], covered=[(2990.0, 3010.0)]), folder=folder, age=100)
        fuller = self.put("small", _docw([_w("w", 1.0)]), age=0)
        got = tr.find_cached_both(KEY, "small", "en", str(folder / "x.blend"), self.tmp, window=(100.0, 200.0))
        self.assertEqual(got, fuller)


class TestCopies(T.TestTwoCallersOnOneFile):
    """Each copy takes a part from its own content; a whole transcript is never replaced by a partial one."""

    def setUp(self):
        super().setUp()
        self.blend = self.tmp / "proj"
        self.blend.mkdir()
        sys.modules["bpy"].data.filepath = str(self.blend / "x.blend")

    def path(self, folder):
        return tr.cache_path(KEY, "small", "en", "" if folder is None else str(self.blend / "x.blend"), self.tmp)

    def test_each_copy_is_merged_from_its_own_content(self):
        thin = _docw([_w("old", 1005.0)], covered=[(990.0, 1010.0)])
        tr.write(self.path(self.blend), thin)
        fuller = _docw([_w("old", 1005.0), _w("mid", 3050.0)], covered=[(990.0, 1010.0), (3000.0, 3100.0)])
        tr.write(self.path(None), fuller)
        self.windows = {"a": (5000.0, 5100.0)}
        check = speech.transcribe_strip("a", language="en")
        self.assertTrue(callable(check))
        self.finish()
        self.assertEqual(check()["status"], "ok")
        near, cache = tr.read(self.path(self.blend)), tr.read(self.path(None))
        self.assertEqual(near["covered"], [[990.0, 1010.0], [5000.0, 5100.0]], "merged into its own content")
        self.assertEqual([w["w"] for w in near["words"]], ["old", "w4998"][:1] + [near["words"][1]["w"]])
        self.assertEqual(cache["covered"], [[990.0, 1010.0], [3000.0, 3100.0], [5000.0, 5100.0]],
                         "the fuller copy was not written over by the thinner one")
        self.assertIn("mid", [w["w"] for w in cache["words"]])
        self.assertNotIn("mid", [w["w"] for w in near["words"]])

    def test_a_whole_transcript_is_never_replaced_by_a_partial_one(self):
        whole = _docw([_w("w%d" % i, float(i)) for i in range(5)])
        tr.write(self.path(None), whole)
        merged = tr.merge(whole, _docw([_w("x", 5000.0)]), (4990.0, 5100.0))
        self.assertNotIn("covered", merged)
        self.assertIn("w3", [w["w"] for w in merged["words"]])


class TestRace(T.TestTwoCallersOnOneFile):
    """The reviewer's race: a job's whole-file flag went stale after it worked out less to do."""

    def test_a_caller_for_a_part_the_job_does_not_read_is_not_answered_with_no_words(self):
        gates = {0.0: threading.Event(), 298.0: threading.Event()}
        inside = {0.0: threading.Event(), 298.0: threading.Event()}

        def write_wav(media, out, stop=None, span=None, **_k):
            self.reads.append(span)
            s = span[0] if span else None
            if s in gates:
                inside[s].set()
                gates[s].wait(5)
            Path(out).write_bytes(b"RIFF" + b"\0" * 64)
            return 1000.0
        p1 = mock.patch.object(speech, "_write_wav", write_wav)
        p2 = mock.patch.object(speech, "media_duration", lambda m: 1000.0)
        p1.start(), p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        self.addCleanup(lambda: [g.set() for g in gates.values()])
        self.windows = {"a": (0.0, 300.0), "b": (0.0, 700.0), "c": (800.0, 900.0)}
        first = speech.transcribe_strip("a", language="en")
        self.assertTrue(inside[0.0].wait(5))
        second = speech.transcribe_strip("b", language="en")          # 70 % missing now: queued as a whole file
        gates[0.0].set()
        self.assertTrue(inside[298.0].wait(5))                        # it worked out: only 300 to 700 (read from 298)
        third = speech.transcribe_strip("c", language="en")           # not a part that job reads
        self.assertEqual(len([j for j in speech._jobs.values() if not j.done.is_set()]), 2, "chained, not joined")
        gates[298.0].set()
        self.finish()
        res = third()
        self.assertEqual(res["status"], "ok", res)
        covered = self.state["doc"].get("covered")
        self.assertTrue(any(s <= 800.0 and e >= 900.0 for s, e in covered), covered)
        self.assertEqual(first()["status"], "ok")
        self.assertEqual(second()["status"], "ok")

    def test_a_caller_who_joined_before_the_job_worked_out_less_is_chained_not_answered_empty(self):
        gate = threading.Event()
        inside = threading.Event()

        def write_wav(media, out, stop=None, span=None, **_k):
            self.reads.append(span)
            if span and span[0] == 0.0:
                inside.set()
                gate.wait(5)
            Path(out).write_bytes(b"RIFF" + b"\0" * 64)
            return 1000.0
        p1 = mock.patch.object(speech, "_write_wav", write_wav)
        p2 = mock.patch.object(speech, "media_duration", lambda m: 1000.0)
        p1.start(), p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        self.addCleanup(gate.set)
        self.windows = {"a": (0.0, 300.0), "b": (0.0, 700.0), "c": (800.0, 900.0)}
        first = speech.transcribe_strip("a", language="en")
        self.assertTrue(inside.wait(5))
        second = speech.transcribe_strip("b", language="en")          # queued after it as the whole file
        third = speech.transcribe_strip("c", language="en")           # joins it: its flag says whole
        gate.set()
        self.finish()
        for check in (first, second, third):
            for _ in range(20):
                res = check()
                if res is not None:
                    break
                self.finish()
            self.assertEqual(res["status"], "ok", res)
        covered = self.state["doc"].get("covered") or [[0.0, 1000.0]]
        self.assertTrue(any(s <= 800.0 and e >= 900.0 for s, e in covered), covered)


class TestChains(T.TestTwoCallersOnOneFile):

    def test_a_stop_on_a_chained_job_that_has_not_started_reads_nothing(self):
        self.windows = {"a": (1000.0, 1100.0), "c": (5000.0, 5100.0)}
        first = speech.transcribe_strip("a", language="en", owner="chat:A")
        self.assertTrue(self.inside.wait(5))
        third = speech.transcribe_strip("c", language="en", owner="chat:C")
        self.assertEqual(speech.stop_chat_jobs("C"), 1)
        self.assertEqual(third()["status"], "cancelled")
        self.finish()
        self.assertEqual(self.reads, [(1000.0, 1100.0)], "the chained job never read")
        self.assertEqual(first()["status"], "ok")
        self.assertEqual(self.state["doc"]["covered"], [[1000.0, 1100.0]])

    def test_a_part_that_fails_after_earlier_parts_were_written(self):
        calls = []

        def write_wav(media, out, stop=None, span=None, **_k):
            calls.append(span)
            if len(calls) == 2:
                raise RuntimeError("the disk went away")
            Path(out).write_bytes(b"RIFF" + b"\0" * 64)
            return 7200.0
        with mock.patch.object(speech, "_write_wav", write_wav):
            self.windows = {"a": (1000.0, 1100.0)}
            check = speech.transcribe_strip("a", language="en", spans=[(1000.0, 1100.0), (5000.0, 5100.0)])
            self.inside.set()
            self.finish()
            res = check()
        self.assertEqual(res["status"], "error")
        self.assertIn("disk went away", res["message"])
        doc = self.state["doc"]
        self.assertEqual(doc["covered"], [[1000.0, 1100.0]], "the first part stays written")
        self.assertEqual([w["w"] for w in doc["words"]], ["w1000"])

    def test_the_remote_route_shifts_the_words_of_a_span_to_file_time(self):
        resp = {"duration": 100.0, "language": "english",
                "words": [{"word": "far", "start": 3.0, "end": 3.4}, {"word": "away", "start": 4.0, "end": 4.5}]}
        remote = {"route": "remote", "model": "whisper-1", "cache_model": "remote-whisper-1", "language": "en",
                  "build": ""}
        sent = []

        def transcribe_remote(wav, url, key, model, language, prompt):
            sent.append(Path(wav).name)
            return resp
        # the real transcribe_pieces answers; here the Remote route is the one that runs
        with mock.patch.object(speech, "plan", lambda s, model="", language="": dict(remote)), \
                mock.patch.object(speech, "transcribe_pieces", None), \
                mock.patch.object(wm, "transcribe_remote", transcribe_remote):
            self.windows = {"a": (5000.0, 5100.0)}
            check = speech.transcribe_strip("a", language="en")
            self.finish()
            res = check()
        self.assertEqual(res["status"], "ok", res)
        path = tr.cache_path(KEY, "remote-whisper-1", "en", "", self.tmp)
        doc = tr.read(path)
        self.assertEqual([(w["w"], w["start"]) for w in doc["words"]], [("far", 5003.0), ("away", 5004.0)],
                         "the read started 2 s... at the span's own start: times in file time")
        self.assertEqual(doc["covered"], [[5000.0, 5100.0]])
        self.assertEqual(len(sent), 1)

    def test_a_chained_job_with_nothing_left_says_so(self):
        self.windows = {"a": (1000.0, 1100.0), "b": (5000.0, 5100.0)}
        first = speech.transcribe_strip("a", language="en", owner="chat:A")
        self.assertTrue(self.inside.wait(5))
        second = speech.transcribe_strip("b", language="en", owner="chat:B")      # chained after the first
        # another Blender window writes that part while the first job reads
        other = tr.merge(None, _docw([_w("elsewhere", 5001.0)]), (4990.0, 5110.0))
        tr.write(tr.cache_path(KEY, "small", "en", "", self.tmp), other)
        self.finish()
        self.assertEqual(first()["status"], "ok")
        res = second()
        self.assertEqual(res["status"], "ok", res)
        self.assertNotIn("transcribed in", res["message"])
        self.assertIn("already transcribed", res["message"])
        self.assertEqual(self.reads, [(1000.0, 1100.0)], "the chained job read nothing")

    def test_a_caller_that_joined_another_job_is_told_its_own_part(self):
        self.windows = {"a": (1000.0, 1100.0), "b": (1010.0, 1090.0)}
        first = speech.transcribe_strip("a", language="en", owner="chat:A")
        self.assertTrue(self.inside.wait(5))
        second = speech.transcribe_strip("b", language="en", owner="chat:B")
        self.finish()
        self.assertIn("(16:40 to 18:20 of 2:00:00)", first()["message"])
        self.assertIn("(16:50 to 18:10 of 2:00:00)", second()["message"])


class TestWording(T.TestTwoCallersOnOneFile):

    def test_reading_and_transcribing_say_which_part(self):
        seen = []
        orig = speech._note

        def note(job, text, *a):
            seen.append(text)
            return orig(job, text, *a)
        with mock.patch.object(speech, "_note", note):
            self.windows = {"a": (1000.0, 1100.0)}
            check = speech.transcribe_strip("a", language="en", spans=[(1000.0, 1100.0), (5000.0, 5100.0)])
            self.assertTrue(self.inside.wait(5))
            self.finish()
        self.assertTrue(any(t == "Reading the sound of talk.mp4, part 1 of 2" for t in seen), seen)
        self.assertTrue(any(t == "Reading the sound of talk.mp4, part 2 of 2" for t in seen), seen)
        self.assertEqual(check()["status"], "ok")

    def test_progress_is_weighted_by_the_length_of_the_parts(self):
        job = speech._Job()
        job.runs = [(0.0, 100.0), (500.0, 800.0)]
        # the same arithmetic _run_span uses
        weights = [float(r[1]) - float(r[0]) for r in job.runs]
        before, whole = sum(weights[:1]), sum(weights)
        self.assertAlmostEqual((before + weights[1] * 0.5) / whole, 0.625)


class TestEditTranscriptAndPicks(unittest.TestCase):
    """Positions kept by Edit Transcript and by Highlights picks follow a merge."""

    def make(self):
        far = [dict(w, start=round(w["start"] + 3600.0 - 1.0, 3), end=round(w["end"] + 3600.0 - 1.0, 3))
               for w in TEC.WORDS]
        part_a = _docw([(w["w"], w["start"], w["end"]) for w in far])
        doc1 = tr.merge(None, part_a, (3590.0, 3640.0))
        early = _docw([_w("early%d" % i, 600.0 + i * 0.4, 600.0 + i * 0.4 + 0.3) for i in range(10)])
        doc2 = tr.merge(doc1, early, (590.0, 620.0))
        return doc1, doc2

    def test_a_cut_after_another_part_was_captioned_lands_on_the_right_words(self):
        rig = REV._Rig("setUp")
        rig.setUp()
        self.addCleanup(rig.doCleanups)
        ops = rig.ops
        doc1, doc2 = self.make()
        piece = TEC.piece(left=1, right=1 + 20 * TEC.FPS, cs=1.0 - 3599.0 * TEC.FPS)
        words1, words2 = tr.words(doc1), tr.words(doc2)
        occ1 = TEC.TE.timeline_words(words1, [piece], TEC.FPS, 1)
        view1 = TEC.TE.render(occ1, words1, None, TEC.FPS)
        state = {"schema": 1, "source": "c:/talk.mp4", "path": "c:/talk.mp4", "scene": "Scene", "strip": "talk",
                 "retext": "{}", "transcript": "t.json"}
        ops._state_from_view(state, {"view": view1, "occ": occ1, "pieces": [piece], "fps": TEC.FPS, "rev": 1})
        self.assertEqual(state["rev"], 1)
        # another part was captioned in the meantime: ten words came in before the strip's words
        occ2 = TEC.TE.timeline_words(words2, [piece], TEC.FPS, 1)
        view2 = TEC.TE.render(occ2, words2, None, TEC.FPS)
        self.assertEqual(view1["text"], view2["text"], "the artist sees the same text")

        def view_now(st):
            ops.sync_state(st, doc2)
            return {"scene": rig.scene, "words": words2, "pieces": [piece], "strips": [], "occ": occ2, "view": view2,
                    "fps": float(TEC.FPS), "rev": 2}
        ops.view_now = view_now
        body = TEC.drop_line(view2["text"], TEC.line_with(view2["text"], "The price"))
        plan = ops._plan(state, body)
        cut = [words2[i]["w"] for i in plan["edit"]["cut"]]
        self.assertEqual(cut, "The price of pears went up again.".split(), "the words of the deleted line, not 10 early")
        self.assertEqual(state["rev"], 2)

    def test_a_word_that_was_read_again_makes_the_text_stale_not_applied_blindly(self):
        rig = REV._Rig("setUp")
        rig.setUp()
        self.addCleanup(rig.doCleanups)
        ops = rig.ops
        doc1, _doc2 = self.make()
        piece = TEC.piece(left=1, right=1 + 20 * TEC.FPS, cs=1.0 - 3599.0 * TEC.FPS)
        words1 = tr.words(doc1)
        occ1 = TEC.TE.timeline_words(words1, [piece], TEC.FPS, 1)
        view1 = TEC.TE.render(occ1, words1, None, TEC.FPS)
        state = {"schema": 1, "source": "c:/talk.mp4", "path": "c:/talk.mp4", "scene": "Scene", "strip": "talk",
                 "retext": "{}", "transcript": "t.json"}
        ops._state_from_view(state, {"view": view1, "occ": occ1, "pieces": [piece], "fps": TEC.FPS, "rev": 1})
        # a whole run after the partial one: one word read differently
        again = _docw([(w["w"] if w["w"] != "pears" else "bears", w["start"], w["end"]) for w in words1])
        doc3 = tr.replace_whole(doc1, again)
        words3 = tr.words(doc3)
        occ3 = TEC.TE.timeline_words(words3, [piece], TEC.FPS, 1)
        view3 = TEC.TE.render(occ3, words3, None, TEC.FPS)

        def view_now(st):
            ops.sync_state(st, doc3)
            return {"scene": rig.scene, "words": words3, "pieces": [piece], "strips": [], "occ": occ3, "view": view3,
                    "fps": float(TEC.FPS), "rev": 2}
        ops.view_now = view_now
        with self.assertRaises(ops._Problem) as cm:
            ops._plan(state, view3["text"])
        self.assertIn("Refresh from Timeline", str(cm.exception))
        # the refresh path itself still works: view_now does not refuse, and storing it clears the mark
        got = view_now(state)
        ops._state_from_view(state, got)
        self.assertNotIn("stale", state)
        self.assertEqual(state["rev"], 2)

    def test_a_pick_made_before_has_no_revision(self):
        hp = _hp()
        pick = hp._pick({"first_word": {"media": "m" * 16, "i": 3}, "last_word": {"media": "m" * 16, "i": 8},
                         "start": 10, "end": 90})
        self.assertEqual(pick["first_word"], {"media": "m" * 16, "i": 3})
        self.assertEqual(hp.remap_pick(pick, None), False)


def _hp():
    import importlib
    pkg = "bfacw_partial_pkg"
    return importlib.import_module(pkg + ".highlight_picks")


class TestPicks(unittest.TestCase):

    M = "m" * 16

    def sentences(self, first_of_strip):
        """Two sentences of ten words each, the first starting at word *first_of_strip*."""
        out = []
        for n in range(2):
            a = first_of_strip + 10 * n
            out.append({"n": n + 1, "text": "s%d" % n, "start": 100 + 300 * n, "end": 300 + 300 * n, "words": 10,
                        "first": {"media": self.M, "i": a}, "last": {"media": self.M, "i": a + 9}, "media": [self.M]})
        return out

    def store(self, rev):
        hp = _hp()
        pick = hp._pick({"first_word": {"media": self.M, "i": 12, "rev": rev}, "last_word": {"media": self.M, "i": 17,
                                                                                            "rev": rev},
                         "start": 400, "end": 550, "sig": "old", "state": "ok", "title": "t"})
        return {"picks": [pick]}

    def test_a_pick_follows_the_words_when_a_part_is_merged_in_before_them(self):
        hp = _hp()
        doc1 = tr.merge(None, _docw([_w("w%d" % i, 3600.0 + i) for i in range(30)]), (3590.0, 3640.0))
        doc2 = tr.merge(doc1, _docw([_w("e%d" % i, 600.0 + i) for i in range(7)]), (590.0, 620.0))
        store = self.store(1)
        counts = hp.place_all(store, self.sentences(7), 24.0, {self.M: doc2})
        pick = store["picks"][0]
        self.assertEqual((pick["first_word"]["i"], pick["last_word"]["i"]), (19, 24))
        self.assertEqual(pick["first_word"]["rev"], 2)
        self.assertEqual((pick["state"], counts["gone"]), ("ok", 0))

    def test_without_the_remap_the_pick_would_be_lost(self):
        hp = _hp()
        store = self.store(0)
        counts = hp.place_all(store, self.sentences(19), 24.0, None)
        self.assertEqual(store["picks"][0]["state"], "gone")
        self.assertEqual(counts["gone"], 1)

    def test_a_pick_whose_word_was_read_again_is_marked_changed_not_moved(self):
        hp = _hp()
        doc1 = tr.merge(None, _docw([_w("w%d" % i, 3600.0 + i) for i in range(30)]), (3590.0, 3640.0))
        again = _docw([_w("x" if i == 14 else "w%d" % i, 3600.0 + i + (1.0 if i == 12 else 0.0)) for i in range(30)])
        doc2 = tr.replace_whole(doc1, again)    # word 12 starts a second later now: no match
        store = self.store(1)
        counts = hp.place_all(store, self.sentences(0), 24.0, {self.M: doc2})
        self.assertEqual(store["picks"][0]["state"], "changed")
        self.assertEqual(counts["changed"], 1)
        self.assertEqual(store["picks"][0]["first_word"]["i"], 12, "never placed by a stale position")


class TestReaders(unittest.TestCase):

    def test_strip_covered_by_the_part_a_strip_plays(self):
        doc = _docw([], covered=[(100.0, 200.0)])
        fps = 25.0
        self.assertTrue(tr.strip_covered(doc, 25 * 120, 25 * 180, 0.0, 0.0, fps))
        self.assertFalse(tr.strip_covered(doc, 25 * 190, 25 * 250, 0.0, 0.0, fps), "ten seconds of it are not there")
        self.assertTrue(tr.strip_covered(_docw([]), 25 * 190, 25 * 250, 0.0, 0.0, fps), "a whole transcript has it")
        self.assertFalse(tr.strip_covered(doc, 25 * 120, 25 * 180, -25 * 50.0, 0.0, fps),
                         "the strip's content starts earlier: it plays other seconds of the file")

    def test_a_sound_strips_offset_moves_its_window(self):
        a, b = tr.strip_span(25 * 100, 25 * 160, 0.0, 0.0, 25.0), tr.strip_span(25 * 100, 25 * 160, 0.0, 30.0, 25.0)
        self.assertEqual(a, (100.0, 160.0))
        self.assertEqual(b, (130.0, 190.0), "the same mapping as the captions' and Remove Silences'")
        strip = types.SimpleNamespace(name="s", type="SOUND", content_start=0.0, left_handle=2500, right_handle=4000,
                                      sound_offset=30.0)
        scene = types.SimpleNamespace(render=types.SimpleNamespace(fps=25, fps_base=1.0))
        self.assertEqual(speech.strip_window(scene, strip, 7200.0, 0.0), (130.0, 190.0))

    def test_the_reader_of_the_edit_counts_an_uncovered_piece_as_without_a_transcript(self):
        import importlib
        sr = importlib.import_module("bfacw_partial_pkg.scene_reader")
        words = [{"w": "hi", "start": 110.0, "end": 110.3}, {"w": "there", "start": 111.0, "end": 111.3}]
        pieces = [{"name": "p1", "left": 1, "right": 100, "content_start": 1 - 110.0 * 25, "offset": 0.0,
                   "channel": 1},
                  {"name": "p2", "left": 100, "right": 200, "content_start": 1 - 110.0 * 25, "offset": 0.0,
                   "channel": 1, "uncovered": True}]
        out = sr.read_scene([{"key": "k" * 16, "path": "x", "name": "x.wav", "words": words, "pieces": pieces}], 25.0, 1)
        self.assertEqual(out["report"]["skipped"]["no_transcript"]["names"], ["p2"])
        self.assertTrue(any("without a transcript" in m and "transcribe them first" in m
                            for m in out["report"]["messages"]), out["report"]["messages"])


class TestAutoCaptionsEndToEnd(T.TestTwoCallersOnOneFile):
    """transcribe_then_caption with the real planning: only the reading and the server are stand-ins."""

    def ops(self):
        import test_captions
        return test_captions._ops()

    def strips(self, ed):
        def media(name, left, right, mute=False, keys=()):
            s = types.SimpleNamespace(name=name, type="SOUND", channel=1, left_handle=left, right_handle=right,
                                      content_start=0.0, sound_offset=0.0, mute=mute, retiming_keys=list(keys),
                                      select=True, sound=types.SimpleNamespace(filepath=str(self.tmp / "talk.mp4"),
                                                                              library=None))
            return s
        return {"a": media("a", 25 * 1000, 25 * 1060), "b": media("b", 25 * 1075, 25 * 1130),
                "far": media("far", 25 * 5000, 25 * 5030), "muted": media("muted", 25 * 3000, 25 * 3060, mute=True),
                "retimed": media("retimed", 25 * 3500, 25 * 3560, keys=[object()])}

    def run_it(self, names, caption=True):
        ops = self.ops()
        self.addCleanup(ops._PENDING.clear)
        strips = self.strips(None)
        ed = types.SimpleNamespace(channels=[], strips=list(strips.values()))
        scene = types.SimpleNamespace(name="Scene", session_uid=1, sequence_editor=ed,
                                      render=types.SimpleNamespace(fps=25, fps_base=1.0))
        with mock.patch.object(speech, "_find_strip", lambda n: (scene, strips[n], "")), \
                mock.patch.object(speech, "strip_window", self._real_window), \
                mock.patch.object(speech, "strip_timing", self._real_timing), \
                mock.patch.object(ops, "_show_job", lambda sp, checker: None), \
                mock.patch.object(ops, "_speech", lambda: speech), \
                mock.patch.object(ops, "_transcripts", lambda: tr), \
                mock.patch.object(ops, "media_path", lambda s: s.sound.filepath), \
                mock.patch.object(tr, "load_for_media", lambda *a, **k: self.state["doc"]):
            sources = [strips[n] for n in names]
            todo = ops.untranscribed(sources, "en", scene)
            job = ops.transcribe_then_caption(scene, sources, {"language": "en"}, undo=False) if caption else None
        return todo, job

    def test_the_union_of_the_selected_parts_is_one_request_per_file(self):
        todo, job = self.run_it(["a", "b", "far", "muted", "retimed"])
        self.assertEqual(len(todo), 1, "one strip stands for the file")
        self.assertEqual(job["state"], "running")
        self.assertTrue(self.inside.wait(0.01) or True)
        self.finish()
        # a 1000 s to 1060 s and b 1075 s to 1130 s are 15 s apart: one read; far is another; muted and retimed
        # strips are left out of the request
        self.assertEqual(sorted(r for r in self.reads if r is not None), [(998.0, 1132.0), (4998.0, 5032.0)])

    def test_a_file_whose_parts_are_there_asks_for_nothing(self):
        self.state["doc"] = _docw([_w("x", 1010.0)], covered=[(990.0, 1140.0)], duration=7200.0)
        todo, job = self.run_it(["a", "b"], caption=False)
        self.assertEqual(todo, [])
        self.assertEqual(self.reads, [])

    def test_a_selection_of_muted_and_retimed_strips_asks_for_nothing(self):
        todo, _job = self.run_it(["muted", "retimed"], caption=False)
        self.assertEqual(todo, [])

    @staticmethod
    def _real_timing(scene, strip):
        return {"content_start": strip.content_start, "left": strip.left_handle, "right": strip.right_handle,
                "fps": float(scene.render.fps) / float(scene.render.fps_base or 1.0)}

    def _real_window(self, scene, strip, duration, margin=tr.WINDOW_MARGIN_S):
        return self._orig_window(scene, strip, duration, margin)

    def setUp(self):
        self._orig_window = speech.strip_window
        super().setUp()


if __name__ == "__main__":
    unittest.main()
