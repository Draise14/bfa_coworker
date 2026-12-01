# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
A transcript of a part of a file (#739), bpy-free.

1. ``transcripts``: ``covered`` spans: covers, missing, merge, windows, the whole-file rule, validation, and
   transcripts made before (no field = the whole file).
2. Reading only a span: the pieces, the seek, the length, word times in file time, cache keys per span.
3. Jobs: two callers on one file (covered one waits, an uncovered one runs after).
4. Auto Captions: one request per file for the union of its strips' windows; ``untranscribed`` by coverage.

Run with::

    python -m unittest discover -s tests -p test_partial_transcripts_739.py
"""

__all__ = ()

import importlib
import os
import sys
import tempfile
import threading
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

_REPO = Path(__file__).resolve().parents[1]
_ADDON = _REPO / "addon" / "bfa_coworker"
_PKG = "bfacw_partial_pkg"


def _load(name):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(_PKG + "." + name)


tr = _load("transcripts")
cache = _load("speech_cache")
speech = _load("speech")
wm = _load("whisper_manager")

HOUR = 3600.0


def R(a, b):
    """What is read for a part that has no neighbour: EDGE_S more on each side."""
    return (a - tr.EDGE_S, b + tr.EDGE_S)


def C(a, b):
    """What that read is trusted for: the read less GUARD_S at each edge."""
    return (a - tr.EDGE_S + tr.GUARD_S, b + tr.EDGE_S - tr.GUARD_S)
KEY = "0123456789abcdef"


def _doc(words, covered=None, duration=2 * HOUR):
    doc = {"schema": tr.SCHEMA, "media": {"path": "C:/m/talk.mp4", "key": KEY, "size": 5, "duration_s": duration},
           "engine": {"name": "whisper.cpp", "model": "small", "timing": "dtw",
                      "pieces": {"scheme": tr.PIECES_SCHEME, "count": 1, "sent": 1, "no_speech": 0, "retried": 0,
                                 "failed": []}},
           "language": "en", "words": [{"w": w, "start": s, "end": s + 0.3} for w, s in words]}
    if covered is not None:
        doc["covered"] = [list(c) for c in covered]
    return doc


class TestSpans(unittest.TestCase):

    def test_an_old_transcript_without_covered_is_the_whole_file(self):
        doc = _doc([("a", 1.0)])
        self.assertEqual(tr.validate(doc), [])
        self.assertTrue(tr.is_current(doc))
        self.assertTrue(tr.covers(doc, 0.0, 2 * HOUR))
        self.assertEqual(tr.missing(doc, 100.0, 5000.0), [])
        self.assertIsNone(tr.doc_spans(doc))

    def test_covers_and_missing_on_a_partial_one(self):
        doc = _doc([], covered=[(100.0, 200.0), (300.0, 400.0)])
        self.assertEqual(tr.validate(doc), [])
        self.assertTrue(tr.covers(doc, 120.0, 180.0))
        self.assertTrue(tr.covers(doc, 100.0, 200.0))
        self.assertFalse(tr.covers(doc, 150.0, 350.0), "the gap between them is not covered")
        self.assertFalse(tr.covers(None, 0.0, 1.0))
        self.assertEqual(tr.missing(doc, 150.0, 350.0), [(200.0, 300.0)])
        self.assertEqual(tr.missing(doc, 0.0, 450.0), [(0.0, 100.0), (200.0, 300.0), (400.0, 450.0)])
        self.assertEqual(tr.missing(doc, 120.0, 180.0), [])
        self.assertEqual(tr.missing(None, 5.0, 9.0), [(5.0, 9.0)])
        self.assertEqual(tr.missing(doc, 9.0, 9.0), [])

    def test_a_malformed_covered_is_invalid(self):
        for bad in ("x", [[1]], [[2, 1]], [["a", "b"]], [[-1, 5]]):
            self.assertTrue(tr.validate(_doc([], covered=bad)), bad)

    def test_merge_replaces_the_words_in_the_span_and_keeps_the_others(self):
        old = _doc([("keep1", 10.0), ("old", 105.0), ("keep2", 500.0)], covered=[(100.0, 110.0)])
        part = _doc([("new1", 120.0), ("new2", 130.0)], duration=300.0)
        merged = tr.merge(old, part, (115.0, 140.0))
        self.assertEqual([w["w"] for w in merged["words"]], ["keep1", "old", "new1", "new2", "keep2"])
        self.assertEqual(merged["covered"], [[100.0, 110.0], [115.0, 140.0]])
        self.assertEqual(merged["media"]["duration_s"], 2 * HOUR, "the file's length, not the part's")
        self.assertEqual(tr.validate(merged), [])
        again = tr.merge(merged, _doc([("redo", 125.0)]), (115.0, 140.0))
        self.assertEqual([w["w"] for w in again["words"]], ["keep1", "old", "redo", "keep2"])

    def test_merge_into_nothing_starts_a_partial_transcript(self):
        merged = tr.merge(None, _doc([("w", 50.0)]), (40.0, 60.0))
        self.assertEqual(merged["covered"], [[40.0, 60.0]])
        self.assertEqual([w["w"] for w in merged["words"]], ["w"])
        self.assertEqual(tr.validate(merged), [])

    def test_adjacent_spans_merge_into_one(self):
        doc = tr.merge(_doc([], covered=[(100.0, 200.0)]), _doc([("x", 210.0)]), (200.0, 300.0))
        self.assertEqual(doc["covered"], [[100.0, 300.0]])

    def test_a_span_at_the_file_start_and_end_keeps_a_word_at_its_very_edges(self):
        d = 1000.0
        start = tr.merge(None, _doc([("first", 0.0)], duration=d), (0.0, 50.0))
        self.assertEqual(start["covered"], [[0.0, 50.0]])
        end = tr.merge(start, _doc([("last", 999.9)], duration=d), (900.0, d))
        self.assertEqual([w["w"] for w in end["words"]], ["first", "last"])
        self.assertEqual(end["covered"], [[0.0, 50.0], [900.0, 1000.0]])

    def test_covered_goes_when_the_spans_reach_the_whole_file(self):
        d = 1000.0
        doc = tr.merge(None, _doc([("a", 1.0)], duration=d), (0.0, 400.0))
        doc = tr.merge(doc, _doc([("b", 500.0)], duration=d), (400.0, 700.0))
        self.assertIn("covered", doc)
        doc = tr.merge(doc, _doc([("c", 800.0)], duration=d), (700.0, 999.8))
        self.assertNotIn("covered", doc, "within the tolerance of the end: the whole file")
        self.assertEqual([w["w"] for w in doc["words"]], ["a", "b", "c"])
        self.assertTrue(tr.covers(doc, 0.0, d))

    def test_merge_into_a_whole_transcript_stays_whole(self):
        old = _doc([("a", 10.0), ("b", 20.0)])
        merged = tr.merge(old, _doc([("b2", 20.0)]), (15.0, 30.0))
        self.assertNotIn("covered", merged)
        self.assertEqual([w["w"] for w in merged["words"]], ["a", "b2"])

    def test_words_shift_to_file_time(self):
        doc = tr.shift_words(_doc([("a", 1.0), ("b", 2.5)]), 100.0)
        self.assertEqual([(w["start"], w["end"]) for w in doc["words"]], [(101.0, 101.3), (102.5, 102.8)])

    def test_windows_closer_than_30_seconds_are_one(self):
        got = tr.merge_windows([(100.0, 130.0), (150.0, 200.0), (231.0, 260.0), (100.0, 110.0)])
        self.assertEqual(got, [(100.0, 200.0), (231.0, 260.0)])
        self.assertEqual(tr.merge_windows([(100.0, 130.0), (161.0, 200.0)]), [(100.0, 130.0), (161.0, 200.0)])
        self.assertEqual(tr.merge_windows([(100.0, 130.0), (159.9, 200.0)]), [(100.0, 200.0)])
        self.assertEqual(tr.merge_windows([]), [])


class TestWholeFileRule(unittest.TestCase):

    def test_numbers_are_named(self):
        self.assertEqual((tr.WHOLE_FILE_BELOW_S, tr.WHOLE_FILE_MISSING_FRACTION), (600.0, 0.6))

    def test_a_short_file_is_transcribed_whole(self):
        self.assertIsNone(tr.plan_spans(None, [(100.0, 160.0)], 599.0))
        self.assertEqual(tr.plan_spans(None, [(100.0, 160.0)], 600.0), [(100.0, 160.0)])

    def test_a_request_for_most_of_the_file_is_transcribed_whole(self):
        d = 2 * HOUR
        self.assertIsNone(tr.plan_spans(None, [(0.0, 0.6 * d)], d))
        self.assertEqual(tr.plan_spans(None, [(0.0, 0.6 * d - 1)], d), [(0.0, 0.6 * d - 1)])
        doc = _doc([], covered=[(0.0, 0.5 * d)])
        self.assertEqual(tr.plan_spans(doc, [(0.0, 0.7 * d)], d), [(0.5 * d, 0.7 * d)], "only what is missing counts")

    def test_a_part_of_a_long_file_reads_only_that_part(self):
        self.assertEqual(tr.plan_spans(None, [(4500.0, 4600.0)], 2 * HOUR), [(4500.0, 4600.0)])
        self.assertEqual(tr.plan_spans(_doc([], covered=[(4500.0, 4600.0)]), [(4510.0, 4590.0)], 2 * HOUR), [])
        self.assertEqual(tr.plan_spans(_doc([]), [(4510.0, 4590.0)], 2 * HOUR), [], "a whole transcript has it")

    def test_an_unknown_length_or_no_window_is_the_whole_file(self):
        self.assertIsNone(tr.plan_spans(None, [(1.0, 2.0)], 0.0))
        self.assertIsNone(tr.plan_spans(None, None, 2 * HOUR))
        self.assertEqual(tr.plan_spans(_doc([]), None, 2 * HOUR), [])
        self.assertIsNone(tr.plan_spans(_doc([], covered=[(0, 10)]), None, 2 * HOUR))

    def test_the_words_for_the_message(self):
        self.assertEqual(tr.spans_text([(750.0, 885.0)], 7270.0), "12:30 to 14:45 of 2:01:10")


class _Sound:
    """aud.Sound stand-in: *seconds* long at 44.1 kHz; every call is logged."""

    def __init__(self, log, seconds, span=None):
        self.log, self.rate, self.length = log, 44100.0, int(seconds * 44100)
        self.specs = (44100.0, 2)
        self.span = span or (0.0, -1.0)

    def limit(self, start, end):
        self.log.append(("limit", start, end))
        other = _Sound(self.log, 0)
        other.length, other.span = self.length, (start, end)
        return other

    def rechannel(self, _c):
        return self

    def resample(self, _r, _q):
        return self

    def data(self):
        start, end = self.span
        seconds = (self.length / self.rate if end < 0 else end) - start
        self.log.append(("data", start, seconds))
        import array
        return array.array("h", bytes(int(round(seconds * 16000)) * 2))


class TestReadASpan(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.log = []
        fake = types.ModuleType("aud")
        fake.CHANNELS_MONO = 1
        fake.Sound = types.SimpleNamespace(file=lambda path: _Sound(self.log, 7200.0))
        for p in (mock.patch.dict(sys.modules, {"aud": fake}),
                  mock.patch.object(speech.time, "sleep", lambda s: None),
                  mock.patch.object(speech, "_pcm16", lambda samples, frames: bytes(2 * (
                      frames if frames >= 0 else len(samples))))):
            p.start()
            self.addCleanup(p.stop)

    def read(self, span):
        out = self.tmp / "span.wav"
        seen = []
        total = speech._write_wav(str(self.tmp / "long.mp4"), str(out), span=span,
                                  progress=lambda a, b: seen.append((a, b)))
        return out, seen, total

    def test_pieces_of_a_span_keep_file_times(self):
        pieces = speech.wav_pieces(7200 * 44100, 44100.0, start_s=1000.0, end_s=1100.0)
        self.assertEqual(pieces[0][0], 1000.0)
        self.assertEqual(pieces[-1][1], 1100.0)
        self.assertEqual(sum(f for _a, _b, f in pieces), 100 * 16000)
        whole = speech.wav_pieces(7200 * 44100, 44100.0)
        self.assertEqual(speech.wav_pieces(7200 * 44100, 44100.0, start_s=0.0, end_s=None), whole)
        tail = speech.wav_pieces(7200 * 44100, 44100.0, start_s=7100.0, end_s=7200.0)
        self.assertEqual(tail[-1], (tail[-1][0], -1.0, -1), "a span to the file's end ends in the open piece")

    def test_only_the_span_is_read_from_a_seek_with_a_pre_roll(self):
        out, seen, total = self.read((3000.0, 3120.0))
        self.assertEqual(total, 7200.0)
        reads = [e for e in self.log if e[0] == "limit"]
        self.assertAlmostEqual(reads[0][1], 3000.0 - speech.PREROLL_S, places=6, msg="starts at the span, less the pre-roll")
        self.assertLessEqual(max(e[2] for e in reads), 3120.0 + 1e-6, "never reads past the span's end")
        self.assertLess(len(reads), 120, "two minutes, not two hours")
        with wave.open(str(out), "rb") as w:
            self.assertEqual(w.getnframes(), 120 * 16000, "the WAV is the span: its time 0 is the span's start")
        self.assertEqual(seen[-1], (120.0, 120.0), "progress is of the span")

    def test_a_span_at_the_very_start_has_no_pre_roll_before_zero(self):
        out, _seen, _total = self.read((0.0, 60.0))
        self.assertEqual(min(e[1] for e in self.log if e[0] in ("limit", "data")), 0.0)
        with wave.open(str(out), "rb") as w:
            self.assertEqual(w.getnframes(), 60 * 16000)

    def test_a_span_to_the_end_reads_to_the_end(self):
        out, _seen, _total = self.read((7100.0, 7300.0))
        with wave.open(str(out), "rb") as w:
            self.assertEqual(w.getnframes(), 100 * 16000)

    def test_the_whole_file_read_is_unchanged(self):
        out = self.tmp / "whole.wav"
        total = speech._write_wav(str(self.tmp / "long.mp4"), str(out))
        self.assertEqual(total, 7200.0)
        with wave.open(str(out), "rb") as w:
            self.assertEqual(w.getnframes(), 7200 * 16000)

    def test_cache_keys_differ_per_span_and_the_whole_file_keeps_its_own(self):
        media = str(self.tmp / "long.mp4")
        Path(media).write_bytes(b"x")
        whole = cache.sound_key(media)
        a = cache.sound_key(media, (100.0, 200.0))
        b = cache.sound_key(media, (100.0, 201.0))
        self.assertEqual(len({whole, a, b}), 3)
        self.assertEqual(cache.sound_key(media, (100.0, 200.0)), a, "the same span, the same key")
        self.assertEqual(cache.sound_key(media, None), whole)
        base = Path(self.tmp)
        self.assertNotEqual(cache.PieceStore(base, "k." + a, "s").dir, cache.PieceStore(base, "k." + b, "s").dir)
        self.assertNotEqual(cache.wav_path(base, "k." + a), cache.wav_path(base, "k." + whole))


class TestPiecesOfASpan(unittest.TestCase):
    """The words of a span read come back in file time (the DTW offset, the trimmed ends and the failed spans too)."""

    def test_word_times_in_a_span_read_are_file_times(self):
        import test_speech_pieces as tsp
        case = tsp.TestTranscribePieces("test_one_request_per_piece_in_file_time")
        case.setUp()
        self.addCleanup(case.doCleanups)
        server = tsp._Server()
        notes = []
        with mock.patch.object(tsp.wm, "transcribe_wav", server):
            plain = tsp.speech.transcribe_pieces(case.wav, "0123456789abcdef", 5, dict(tsp.PLAN), "",
                                                 media="C:/m/talk.mp4")
        server2 = tsp._Server()
        with mock.patch.object(tsp.wm, "transcribe_wav", server2):
            shifted = tsp.speech.transcribe_pieces(case.wav, "0123456789abcdef", 5, dict(tsp.PLAN), "",
                                                   media="C:/m/talk.mp4", offset=4000.0, of_total=7270.0,
                                                   progress=lambda n, m, text: notes.append(text))
        self.assertEqual(len(plain["words"]), len(shifted["words"]))
        for a, b in zip(plain["words"], shifted["words"]):
            self.assertAlmostEqual(b["start"], a["start"] + 4000.0, places=2)
            self.assertAlmostEqual(b["end"], a["end"] + 4000.0, places=2)
        self.assertIn("(1:06:40-", notes[0], "the status says where in the file, not in the part")
        self.assertIn("of 2:01:10)", notes[0])
        self.assertEqual(len(shifted["engine"]["pieces"]["failed"]), 0)


class _State:
    """The transcript of the test file as it is on disk (the real cache folder of the test)."""

    def __init__(self, case):
        self.case = case

    def _path(self):
        return tr.cache_path(KEY, "small", "en", "", self.case.tmp)

    def __getitem__(self, name):
        assert name == "doc"
        try:
            return tr.read(self._path())
        except OSError:
            return None

    def __setitem__(self, name, doc):
        assert name == "doc"
        tr.write(self._path(), doc)


class TestTwoCallersOnOneFile(unittest.TestCase):
    """transcribe_strip: a caller whose part the running job reads waits for it; another runs after it."""

    TIMING = {"content_start": 0.0, "left": 0.0, "right": 0.0, "fps": 25.0}

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.windows = {}
        self.reads = []
        self.gate = threading.Event()
        self.inside = threading.Event()
        self.state = _State(self)
        gate, inside = self.gate, self.inside

        def write_wav(media, out, stop=None, span=None, **_k):
            self.reads.append(span)
            if span is not None and span[0] == 1000.0 - tr.EDGE_S:
                inside.set()
                gate.wait(5)
            Path(out).write_bytes(b"RIFF" + b"\0" * 64)
            return 7200.0

        def from_pieces(*_a, offset=0.0, **_k):
            return _doc([("w{:d}".format(int(offset) + 5), offset + 10.0)], duration=100.0)

        bpy = types.ModuleType("bpy")
        bpy.data = types.SimpleNamespace(filepath="")
        bpy.app = types.SimpleNamespace(background=False)
        wmod = wm
        self.window_of = lambda scene, strip, duration: self.windows[strip.name]
        for p in (mock.patch.dict(sys.modules, {"bpy": bpy}),
                  mock.patch.object(speech, "_find_strip", lambda n: (None, types.SimpleNamespace(name=n), "")),
                  mock.patch.object(speech, "strip_media", lambda st: (str(self.tmp / "talk.mp4"), "")),
                  mock.patch.object(speech, "strip_timing", lambda sc, st: dict(self.TIMING)),
                  mock.patch.object(speech, "strip_window", lambda sc, st, d: self.windows[st.name]),
                  mock.patch.object(speech, "media_duration", lambda m: 7200.0),
                  mock.patch.object(speech, "_prefs", lambda: None),
                  mock.patch.object(speech, "plan", lambda s, model="", language="": {
                      "route": "local", "model": "small", "build": "cpu", "cache_model": "small", "language": "en"}),
                  mock.patch.object(speech, "setup_problem", lambda p, s: ""),
                  mock.patch.object(speech, "_write_wav", write_wav),
                  mock.patch.object(speech, "transcribe_pieces", from_pieces),
                  mock.patch.object(tr, "media_key", lambda path: (KEY, 10)),
                  mock.patch.object(wmod, "start_server", lambda *a, **k: ""),
                  mock.patch.object(wmod, "is_ready", lambda: True),
                  mock.patch.object(wmod, "stop_server", lambda: None),
                  mock.patch.object(wmod, "build_info", lambda b: {}),
                  mock.patch.object(wmod, "data_dir", lambda: self.tmp)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self._end)

    def _end(self):
        self.gate.set()
        for t in [t for t in threading.enumerate() if t.name == "bfacw-transcribe"]:
            t.join(5)
        speech._jobs.clear()

    def finish(self):
        self.gate.set()
        for t in [t for t in threading.enumerate() if t.name == "bfacw-transcribe"]:
            t.join(5)

    def test_a_covered_caller_waits_on_the_running_job_and_an_uncovered_one_runs_after_it(self):
        self.windows = {"a": (1000.0, 1100.0), "b": (1010.0, 1090.0), "c": (5000.0, 5100.0)}
        first = speech.transcribe_strip("a", language="en", owner="chat:A")
        self.assertTrue(self.inside.wait(5))
        self.assertEqual(self.reads, [R(1000.0, 1100.0)], "only the part the strip shows is read")
        second = speech.transcribe_strip("b", language="en", owner="chat:B")
        self.assertEqual(len(speech._jobs), 1, "inside the running job's part: one job for both")
        third = speech.transcribe_strip("c", language="en", owner="chat:C")
        self.assertEqual(len(speech._jobs), 2, "outside it: a second job, chained")
        self.assertEqual(self.reads, [R(1000.0, 1100.0)], "the second job does not read while the first does")
        self.finish()
        self.assertEqual(self.reads, [R(1000.0, 1100.0), R(5000.0, 5100.0)], "one read of the file at a time, in order")
        for check in (first, second, third):
            res = check()
            self.assertEqual(res["status"], "ok", res)
        self.assertIn("Transcribed the part the strip shows (16:40 to 18:20 of 2:00:00)", first()["message"])
        self.assertEqual(sorted(self.state["doc"]["covered"]), [list(C(1000.0, 1100.0)), list(C(5000.0, 5100.0))])

    def test_a_caller_with_the_part_already_in_the_transcript_is_answered_from_it(self):
        self.state["doc"] = _doc([("hello", 1005.0)], covered=[(990.0, 1110.0)], duration=7200.0)
        self.windows = {"a": (1000.0, 1100.0)}
        res = speech.transcribe_strip("a", language="en")
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["cached"])
        self.assertEqual(self.reads, [])

    def test_several_strips_ask_once_for_their_union(self):
        self.windows = {"a": (1000.0, 1100.0)}
        spans = [(1000.0, 1100.0), (1120.0, 1200.0)]
        check = speech.transcribe_strip("a", language="en", spans=tr.merge_windows(spans))
        self.assertTrue(self.inside.wait(5))
        self.finish()
        self.assertEqual(self.reads, [R(1000.0, 1200.0)], "windows 20 s apart are one read")
        self.assertEqual(check()["status"], "ok")

    def test_a_job_with_several_missing_spans_runs_them_one_after_the_other(self):
        self.windows = {"a": (1000.0, 1100.0)}
        check = speech.transcribe_strip("a", language="en", spans=[(1000.0, 1100.0), (5000.0, 5100.0)])
        self.assertTrue(self.inside.wait(5))
        job = next(iter(speech._jobs.values()))
        self.finish()
        self.assertEqual(self.reads, [R(1000.0, 1100.0), R(5000.0, 5100.0)])
        self.assertEqual(check()["status"], "ok")
        self.assertEqual(job.runs, [(1000.0, 1100.0), (5000.0, 5100.0)])

    def test_a_short_file_is_transcribed_whole_with_no_covered_field(self):
        with mock.patch.object(speech, "media_duration", lambda m: 500.0):
            self.windows = {"a": (100.0, 200.0)}
            check = speech.transcribe_strip("a", language="en")
            self.finish()
        self.assertEqual(self.reads, [None], "no span: the whole file, as before")
        self.assertEqual(check()["status"], "ok")
        self.assertNotIn("covered", self.state["doc"])

    def test_a_strip_with_no_window_asks_for_the_whole_file(self):
        self.windows = {"a": None}
        check = speech.transcribe_strip("a", language="en")
        self.finish()
        self.assertEqual(self.reads, [None])
        self.assertEqual(check()["status"], "ok")


class TestStripWindow(unittest.TestCase):

    def scene(self, fps=25.0):
        return types.SimpleNamespace(render=types.SimpleNamespace(fps=fps, fps_base=1.0))

    def strip(self, left, right, start=0.0, **kw):
        return types.SimpleNamespace(name="s", type="SOUND", content_start=start, left_handle=left,
                                     right_handle=right, **kw)

    def test_the_shown_part_with_a_margin_in_file_seconds(self):
        w = speech.strip_window(self.scene(), self.strip(25.0 * 1000, 25.0 * 1100, start=0.0), 7200.0)
        self.assertEqual(w, (998.0, 1102.0))

    def test_the_strip_does_not_start_at_the_files_start(self):
        w = speech.strip_window(self.scene(), self.strip(500.0 + 25.0 * 100, 500.0 + 25.0 * 160, start=500.0), 7200.0)
        self.assertEqual(w, (98.0, 162.0))

    def test_clamped_to_the_file(self):
        self.assertEqual(speech.strip_window(self.scene(), self.strip(0.0, 25.0 * 10), 7200.0), (0.0, 12.0))
        self.assertEqual(speech.strip_window(self.scene(), self.strip(25.0 * 7190, 25.0 * 7210), 7200.0),
                         (7188.0, 7200.0))

    def test_a_retimed_sped_up_or_unmeasured_strip_has_no_window(self):
        scene = self.scene()
        self.assertIsNone(speech.strip_window(scene, self.strip(0, 100, retiming_keys=[object()]), 7200.0))
        self.assertIsNone(speech.strip_window(scene, self.strip(0, 100, speed_factor=2.0), 7200.0))
        self.assertIsNone(speech.strip_window(scene, self.strip(0, 100), 0.0))
        movie = self.strip(0, 100)
        movie.type, movie.fps = "MOVIE", 30.0
        self.assertIsNone(speech.strip_window(scene, movie, 7200.0), "a 30 fps movie in a 25 fps scene plays frame for frame")
        movie.fps = 25.0
        self.assertIsNotNone(speech.strip_window(scene, movie, 7200.0))


class TestAutoCaptions(unittest.TestCase):
    """captions_ops: by coverage of each strip's own window; one request per file for the union."""

    def load(self):
        import test_captions
        return test_captions._ops()

    def test_untranscribed_by_the_coverage_of_each_strips_window(self):
        ops = self.load()
        strips = [types.SimpleNamespace(name="a", type="SOUND"), types.SimpleNamespace(name="b", type="SOUND")]
        windows = {"a": (1000.0, 1100.0), "b": (5000.0, 5100.0)}
        doc = _doc([], covered=[(990.0, 1110.0)])
        fake_sp = types.SimpleNamespace(
            media_duration=lambda p: 7200.0,
            strip_window=lambda sc, s, d, margin=2.0: windows[s.name],
            strip_covered=lambda sc, s, d: tr.covers(d, *windows[s.name]))
        with mock.patch.object(ops, "_speech", lambda: fake_sp), \
                mock.patch.object(ops, "media_path", lambda s: "C:/m/talk.mp4"), \
                mock.patch.object(tr, "load_for_media", lambda *a, **k: doc), \
                mock.patch.object(ops, "_transcripts", lambda: tr):
            self.assertEqual([s.name for s in ops.untranscribed(strips[:1], "en", object())], [], "its part is there")
            self.assertEqual([s.name for s in ops.untranscribed(strips, "en", object())], ["b"],
                             "one of two parts is missing: the strip that is really missing is the one named")
            self.assertEqual([s.name for s in ops.untranscribed(strips, "en")], [],
                             "no scene: a transcript that exists is enough, as before")
            need, duration = ops._file_need(object(), "C:/m/talk.mp4", strips)
            self.assertEqual((need, duration), ([(1000.0, 1100.0), (5000.0, 5100.0)], 7200.0))
            near = {"a": (1000.0, 1100.0), "b": (1120.0, 1180.0)}
            windows.update(near)
            self.assertEqual(ops._file_need(object(), "C:/m/talk.mp4", strips)[0], [(1000.0, 1180.0)],
                             "windows closer than 30 s are one")
            windows["b"] = None
            self.assertIsNone(ops._file_need(object(), "C:/m/talk.mp4", strips)[0], "one has no window: the whole file")

    def test_a_missing_transcript_is_untranscribed(self):
        ops = self.load()
        strips = [types.SimpleNamespace(name="a", type="SOUND")]
        with mock.patch.object(ops, "media_path", lambda s: "C:/m/talk.mp4"), \
                mock.patch.object(tr, "load_for_media", lambda *a, **k: None), \
                mock.patch.object(ops, "_transcripts", lambda: tr):
            self.assertEqual([s.name for s in ops.untranscribed(strips, "en", object())], ["a"])


if __name__ == "__main__":
    unittest.main()
