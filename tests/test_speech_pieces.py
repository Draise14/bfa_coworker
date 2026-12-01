# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Long audio in pieces that can't loop (#540), bpy-free, on generated sound and made-up words.

1. The loudness envelope and the piece plan: pieces cover the sound back to back, at most
   one whisper window long, cut in pauses (never mid-word); without a pause, at the quietest.
2. The no-speech gate: digital silence, a steady tone and a steady chord give no piece to
   send; speech does, also a quiet speaker (-20 dB).
3. The repeat check: a short sequence back to back many times, or too many words.
4. Time shifting: a piece's answer back in file time, the pieces joined.
5. Word ends: the cap per word, trimmed to the sound's end, words in silence dropped.
6. ``speech.transcribe_pieces`` against a stand-in server: one request per piece with the
   piece fields, the retry of a looping piece, a piece kept empty, the language kept,
   progress n of m, a Stop between pieces, no piece WAV left.
7. The job: progress in get_job_status and the job row; nothing cached after a Stop; a
   finished transcript cached once per file, plus its copy in the add-on's cache folder
   (#541: found after the .blend moves); an old whole-file transcript is not used.

Run with::

    python -m unittest tests.test_speech_pieces -v
"""

__all__ = ()

import importlib
import json
import math
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
import wave
from array import array
from pathlib import Path
from unittest import mock

_REPO = Path(__file__).resolve().parents[1]
_ADDON = _REPO / "addon" / "bfa_coworker"
_PKG = "bfacw_pieces_pkg"


def _load(name):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(_PKG + "." + name)


sp = _load("speech_pieces")
tr = _load("transcripts")
wm = _load("whisper_manager")
speech = _load("speech")
cache = _load("speech_cache")
long_jobs = _load("long_jobs")

RATE = 16000


# -- generated sound ------------------------------------------------------------------------

def _tone(seconds, amp, freq=220.0):
    n = int(round(seconds * RATE))
    return array("h", (int(amp * 32767 * math.sin(2 * math.pi * freq * i / RATE)) for i in range(n)))


def _silence(seconds):
    return array("h", bytes(2 * int(round(seconds * RATE))))


_SYLLABLE = _tone(0.16, 0.3) + _tone(0.06, 0.003)       # loud, then a 40 dB dip
_WORD = _SYLLABLE + _SYLLABLE
_GAP = _silence(0.08)


def _sentence(words=8, gain=1.0):
    """About 4.2 s of "speech": words of two syllables with short gaps."""
    out = array("h")
    for _ in range(words):
        out += _WORD + _GAP
    if gain != 1.0:
        out = array("h", (int(s * gain) for s in out))
    return out


def _speech(seconds, gain=1.0, pause=1.0):
    """Sentences with a *pause* after each, for about *seconds*; and where the pauses are."""
    out, pauses = array("h"), []
    sentence = _sentence(gain=gain)
    while len(out) / RATE < seconds:
        out += sentence
        start = len(out) / RATE
        out += _silence(pause)
        pauses.append((start, len(out) / RATE))
    return out, pauses


def _db(samples):
    return sp.envelope_db(samples.tobytes(), int(RATE * sp.HOP_S))


def _write(path, samples):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(samples.tobytes())
    return str(path)


# ---------------------------------------------------------------------------
# 1. The envelope and the piece plan

class TestPlan(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.samples, cls.pauses = _speech(130.0)
        cls.db = _db(cls.samples)

    def test_envelope_is_one_value_per_10_ms(self):
        self.assertEqual(len(self.db), math.ceil(len(self.samples) / 160))
        self.assertAlmostEqual(max(self.db), 20 * math.log10(0.3 / math.sqrt(2)), delta=0.5)
        self.assertEqual(min(self.db), sp.FLOOR_DB, "digital silence is the floor")

    def test_pieces_cover_the_sound_back_to_back_in_pauses(self):
        pieces = sp.plan_pieces(self.db)
        self.assertGreaterEqual(len(pieces), 3)
        self.assertEqual(pieces[0][0], 0.0)
        self.assertAlmostEqual(pieces[-1][1], len(self.db) * sp.HOP_S, places=3)
        for (a, b), (c, _d) in zip(pieces, pieces[1:]):
            self.assertEqual(b, c, "back to back")
        for a, b in pieces:
            self.assertLessEqual(b - a, sp.PIECE_MAX_S + 1e-6, "two whisper windows at most")
        for a, b in pieces[:-1]:
            self.assertGreaterEqual(b - a, sp.PIECE_MIN_S - 1e-6, "not cut shorter (but the last)")
        for _a, cut in pieces[:-1]:
            self.assertTrue(any(p0 < cut < p1 for p0, p1 in self.pauses), "cut {:.2f} s in a pause".format(cut))

    def test_the_latest_good_pause_wins(self):
        pieces = sp.plan_pieces(self.db)
        cut = pieces[0][1]
        later = [p for p in self.pauses if p[0] > cut and p[1] <= sp.PIECE_MAX_S]
        self.assertEqual(later, [], "no whole pause left between the cut and the window's end")

    def test_a_long_silence_beats_a_gap_between_two_words_later(self):
        # Speech, 30 s of silence, then speech up to the window's end: the cut goes in the
        # silence, not in the 0.14 s gap between two words near the end (found on a test file).
        a, _ = _speech(20.0)
        samples = a + _silence(30.0) + _speech(40.0)[0]
        db = _db(samples)
        cut = sp.plan_pieces(db)[0][1]
        speech_a = len(a) / RATE
        self.assertTrue(speech_a < cut < speech_a + 30.0, cut)

    def test_short_sound_is_one_piece(self):
        db = _db(_speech(45.0)[0])
        self.assertEqual(sp.plan_pieces(db), [(0.0, round(len(db) * sp.HOP_S, 3))])
        self.assertEqual(sp.plan_pieces([]), [(0.0, 0.0)])

    def test_without_a_pause_it_cuts_at_the_quietest(self):
        loud = [-10.0] * 13000
        for i in range(4400, 4420):
            loud[i] = -25.0               # a softer 0.2 s, not a pause (above -35 dB)
        pieces = sp.plan_pieces(loud)
        self.assertTrue(4400 * sp.HOP_S <= pieces[0][1] <= 4420 * sp.HOP_S, pieces)
        self.assertTrue(all(b - a <= sp.PIECE_MAX_S + 1e-6 for a, b in pieces))

    def test_speech_span_trims_the_silent_ends(self):
        samples = _silence(3.0) + _sentence() + _silence(5.0)
        db = _db(samples)
        a, b = sp.speech_span(db, 0.0, len(db) * sp.HOP_S)
        self.assertAlmostEqual(a, 3.0 - 0.3, delta=0.02)
        self.assertAlmostEqual(b, 3.0 + len(_sentence()) / RATE - 0.08 - 0.06 + 0.5, delta=0.05)


# ---------------------------------------------------------------------------
# 2. The no-speech gate

class TestNoSpeech(unittest.TestCase):

    def gate(self, samples, file_db=None):
        db = _db(samples)
        quiet = sp.quiet_level(file_db if file_db is not None else db)
        return sp.has_speech(db, 0.0, len(db) * sp.HOP_S, quiet=quiet)

    def test_digital_silence(self):
        self.assertFalse(self.gate(_silence(20.0)))

    def test_a_steady_tone(self):
        self.assertFalse(self.gate(_tone(20.0, 0.3, 440.0)))

    def test_a_steady_chord_with_a_slow_swell(self):
        n = 20 * RATE
        chord = array("h", (int(32767 * 0.1 * (0.8 + 0.2 * math.sin(2 * math.pi * 0.25 * i / RATE))
                                * sum(math.sin(2 * math.pi * f * i / RATE) for f in (220.0, 277.18, 329.63)) / 3)
                            for i in range(n)))
        self.assertFalse(self.gate(chord))

    def test_speech_and_a_quiet_speaker(self):
        self.assertTrue(self.gate(_speech(10.0)[0]))
        self.assertTrue(self.gate(_speech(10.0, gain=0.1)[0]), "-20 dB: the pause level follows the file")

    def test_a_quiet_speaker_in_a_loud_file(self):
        loud, _ = _speech(10.0)
        quiet, _ = _speech(10.0, gain=0.1)
        self.assertTrue(self.gate(quiet, file_db=_db(loud + quiet)))

    def test_one_word_is_speech(self):
        self.assertTrue(self.gate(_silence(5.0) + _WORD + _GAP + _WORD + _silence(5.0)))


# ---------------------------------------------------------------------------
# 3. The repeat check

class TestRepeats(unittest.TestCase):

    SPEECH = ("so today we look at the strips and how the cut works when you move the "
              "playhead to the next shot and press the key again").split()

    def test_normal_speech_passes(self):
        self.assertEqual(sp.degenerate(self.SPEECH, 10.0), "")
        self.assertEqual(sp.degenerate("it is very very very good".split(), 3.0), "", "a word said three times")
        self.assertEqual(sp.degenerate("no no no no".split(), 2.0), "")

    def test_a_short_sequence_back_to_back(self):
        loop = self.SPEECH[:6] + "alpha beta gamma delta".split() * 250
        self.assertEqual(sp.repeat_run(loop)[:2], (250, 4))
        self.assertIn("4-word sequence repeated", sp.degenerate(loop, 1e6))
        self.assertIn("1-word sequence repeated 12 times", sp.degenerate(self.SPEECH[:3] + ["la", "la"] * 6, 30.0))

    def test_too_many_words_for_the_length(self):
        self.assertIn("words in 10 s", sp.degenerate(self.SPEECH * 3, 10.0))
        self.assertEqual(sp.degenerate(self.SPEECH * 3, 30.0), "")

    def test_punctuation_and_case_do_not_hide_a_loop(self):
        loop = ["Thank", "you."] * 3 + ["thank", "you"] * 3
        self.assertEqual(sp.repeat_run(loop)[:2], (6, 2))

    def test_words_as_dicts(self):
        self.assertTrue(sp.degenerate([{"w": "again,"}] * 20, 30.0))


# ---------------------------------------------------------------------------
# 4. Time shifting

def _seg(text, start, dtw, p=0.9, nsp=0.0):
    return {"text": " " + text, "start": start, "end": start + 0.3, "no_speech_prob": nsp,
            "words": [{"word": " " + text, "start": start, "end": start + 0.3, "t_dtw": dtw, "probability": p}]}


class TestShift(unittest.TestCase):

    def test_a_piece_moves_to_file_time(self):
        vj = {"duration": 20.0, "segments": [_seg("hello", 1.0, 124), _seg("there", 1.5, 174),
                                             _seg("late", 20.9, 2114)]}
        segs = sp.shift_verbose_json(vj, 60.0, length_s=20.0)
        self.assertEqual([s["text"] for s in segs], [" hello", " there"], "past the piece's end: dropped")
        self.assertEqual(segs[0]["start"], 61.0)
        self.assertEqual(segs[0]["words"][0]["t_dtw"], 124 + 6000)
        self.assertEqual(segs[1]["words"][0]["end"], 61.8)
        self.assertEqual(vj["segments"][0]["start"], 1.0, "the piece's own answer is left alone")

    def test_merged_pieces_give_file_times(self):
        a = {"duration": 25.0, "language": "german", "language_probabilities": {"de": 0.9, "en": 0.1},
             "segments": [_seg("eins", 0.5, 74)]}
        b = {"duration": 20.0, "segments": [_seg("zwei", 0.5, 74), _seg("drei", 1.0, 124)]}
        merged = sp.merge_verbose_json([(2.0, 25.0, a), (40.0, 20.0, b)], 75.0)
        self.assertEqual(merged["duration"], 75.0)
        self.assertEqual(merged["language_probabilities"], {"de": 0.9, "en": 0.1})
        words, timing = tr.verbose_json_words(merged)
        self.assertEqual(timing, "dtw")
        self.assertEqual([(w["w"], w["start"]) for w in words],
                         [("eins", 2.5), ("zwei", 40.5), ("drei", 41.0)])     # t_dtw - 0.24 + offset
        doc = tr.from_verbose_json(merged, "a.wav", "0123456789abcdef", 1, "small")
        self.assertEqual((doc["language"], doc["media"]["duration_s"]), ("de", 75.0))


# ---------------------------------------------------------------------------
# 5. Word ends

class TestWordEnds(unittest.TestCase):

    def test_the_cap_per_word(self):
        self.assertAlmostEqual(tr.word_cap("a"), 0.34)
        self.assertAlmostEqual(tr.word_cap("the"), 0.52)
        self.assertAlmostEqual(tr.word_cap("world."), 0.70)
        self.assertEqual(tr.word_cap("everything"), tr.MAX_WORD_S)
        self.assertEqual(tr.MAX_WORD_S, 1.0)

    def test_the_last_word_of_a_phrase_is_not_stretched_to_the_next(self):
        vj = {"duration": 10.0, "segments": [_seg("go", 1.0, 124), _seg("on", 1.4, 164), _seg("next", 6.0, 624)]}
        words, _ = tr.verbose_json_words(vj)
        self.assertEqual([w["end"] for w in words], [1.4, 1.83, 6.61])

    def test_ends_follow_the_sound_and_words_in_silence_go(self):
        # 1 s silence, a word of 0.44 s, 2 s silence: the word ends where its sound ends.
        samples = _silence(1.0) + _WORD + _silence(2.0)
        db = _db(samples)
        words = [{"w": "hello", "start": 1.0, "end": 1.7}, {"w": "ghost", "start": 2.5, "end": 3.2}]
        out = sp.refine_words(words, db)
        self.assertEqual([w["w"] for w in out], ["hello"], "a word with no sound near it is dropped")
        self.assertAlmostEqual(out[0]["end"], 1.0 + len(_WORD) / RATE - 0.06 + 0.03, delta=0.02)
        self.assertEqual(sp.refine_words(words, []), words, "no envelope: as they were")

    def test_an_early_start_does_not_cut_the_word_short(self):
        samples = _silence(1.0) + _WORD + _silence(2.0)
        out = sp.refine_words([{"w": "hello", "start": 0.85, "end": 1.55}], _db(samples))
        self.assertGreater(out[0]["end"], 1.3)


# ---------------------------------------------------------------------------
# 6. transcribe_pieces against a stand-in server

class _Server:
    """A stand-in for whisper_manager.transcribe_wav: two words per piece at 0.5 s / 1.0 s of the
    piece; pieces listed in *loops* loop (all requests, or the first only for *loops_once*)."""

    def __init__(self, loops=(), loops_once=(), lang="de"):
        self.calls, self.loops, self.loops_once, self.lang = [], set(loops), set(loops_once), lang
        self.on_call = None

    def __call__(self, path, language="auto", prompt="", port=None, timeout=3600.0, extra=()):
        with wave.open(str(path), "rb") as w:
            length = w.getnframes() / float(w.getframerate())
        self.calls.append({"path": str(path), "language": language, "prompt": prompt, "extra": dict(extra),
                           "length": length})
        if self.on_call is not None:
            self.on_call(len(self.calls))
        n = len(self.calls)
        piece = sum(1 for c in self.calls if c["extra"].get("temperature") == "0.0")
        retry = dict(extra).get("temperature") == "0.4"
        if piece in self.loops or (piece in self.loops_once and not retry):
            segs = [_seg(w, 0.2 + 0.05 * i, 44 + 5 * i) for i, w in enumerate(["round", "and", "round", "again"] * 40)]
        else:
            segs = [_seg("word{:d}a".format(n), 0.5, 74), _seg("word{:d}b".format(n), 1.0, 124)]
        vj = {"duration": length, "segments": segs, "language": "german"}
        if language == "auto":
            vj["language_probabilities"] = {self.lang: 0.9, "en": 0.1}
        return vj


real_write_wav = speech._write_wav

PLAN = {"route": "local", "model": "small", "build": "cpu", "cache_model": "small", "language": "auto"}


class _Files(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        # speech 40 s, digital silence 60 s, speech 100 s: about 200 s.
        a, _ = _speech(40.0)
        b, _ = _speech(100.0)
        self.samples = a + _silence(60.0) + b
        self.wav = _write(self.tmp / "0123456789abcdef.1.16k.wav", self.samples)

    def pieces_left(self):
        return sorted(p.name for p in self.tmp.glob("*.p*.16k.wav"))


class TestTranscribePieces(_Files):

    def run_pieces(self, server, stop=None, prompt=""):
        notes = []
        with mock.patch.object(wm, "transcribe_wav", server):
            doc = speech.transcribe_pieces(self.wav, "0123456789abcdef", 5, dict(PLAN), prompt, media="C:/m/talk.mp4",
                                           progress=lambda n, m, text: notes.append((n, m, text)), stop=stop)
        return doc, notes

    def test_one_request_per_piece_in_file_time(self):
        server = _Server()
        doc, notes = self.run_pieces(server)
        db = sp.wav_envelope(self.wav)["db"]
        quiet = sp.quiet_level(db)
        plan = sp.plan_pieces(db)
        sent = [p for p in plan if sp.has_speech(db, p[0], p[1], quiet=quiet)]
        self.assertGreaterEqual(len(plan), 4)
        self.assertEqual(len(server.calls), len(sent), "the silent piece(s) aren't sent")
        self.assertEqual(doc["engine"]["pieces"], {"scheme": tr.PIECES_SCHEME, "count": len(plan), "sent": len(sent),
                                                   "no_speech": len(plan) - len(sent), "retried": 0, "failed": []})
        for call in server.calls:
            self.assertEqual((call["extra"].get("max_context"), call["extra"].get("temperature")), ("0", "0.0"),
                             "no text context carried into a piece")
            self.assertLessEqual(call["length"], sp.PIECE_MAX_S + 1e-6)
        starts = [round(sp.speech_span(db, a, b, quiet=quiet)[0] + 0.5, 2) for a, b in sent]
        firsts = [w["start"] for w in doc["words"] if w["w"].endswith("a")]
        self.assertEqual(firsts, starts, "each piece's words moved back to file time")
        self.assertEqual(len(doc["words"]), 2 * len(sent))
        self.assertTrue(all(w["end"] - w["start"] <= tr.word_cap(w["w"]) + 1e-6 for w in doc["words"]))
        self.assertEqual(doc["media"]["duration_s"], round(len(self.samples) / RATE, 3))
        self.assertEqual([(n, m) for n, m, _t in notes], [(n, len(plan)) for n in range(1, len(plan) + 1)])
        self.assertIn("piece 1 of {:d} (0:00-".format(len(plan)), notes[0][2])
        self.assertEqual(self.pieces_left(), [], "no piece WAV left")
        self.assertEqual(tr.validate(doc), [])
        self.assertTrue(tr.is_current(doc))

    def test_the_language_found_first_is_kept(self):
        server = _Server(lang="de")
        doc, _ = self.run_pieces(server)
        self.assertEqual([c["language"] for c in server.calls], ["auto"] + ["de"] * (len(server.calls) - 1))
        self.assertEqual(doc["language"], "de")

    def test_a_looping_piece_is_tried_again_with_other_settings(self):
        server = _Server(loops_once={2})
        doc, _ = self.run_pieces(server)
        retries = [c for c in server.calls if c["extra"].get("temperature") == "0.4"]
        self.assertEqual(len(retries), 1)
        self.assertEqual(retries[0]["extra"].get("best_of"), "5")
        self.assertEqual(doc["engine"]["pieces"]["retried"], 1)
        self.assertEqual(doc["engine"]["pieces"]["failed"], [])
        self.assertNotIn("round", [w["w"] for w in doc["words"]])

    def test_a_prompt_is_kept_and_the_retry_goes_without(self):
        # Probed (#540): max_context=0 drops the prompt too, so it isn't sent with one; the retry
        # of a looping piece drops the prompt (it can feed a loop) and the context.
        server = _Server(loops_once={1})
        self.run_pieces(server, prompt="Bforartists")
        first, retry = server.calls[0], server.calls[1]
        self.assertEqual((first["prompt"], "max_context" in first["extra"]), ("Bforartists", False))
        self.assertEqual((retry["prompt"], retry["extra"].get("max_context")), ("", "0"))
        self.assertEqual(wm.piece_fields(), wm.PIECE_FIELDS)
        self.assertEqual(wm.inference_fields("en", "", wm.piece_fields())[-3:],
                         [("max_context", "0"), ("temperature", "0.0"), ("temperature_inc", "0.2")])

    def test_a_piece_that_still_loops_is_kept_empty_and_said(self):
        server = _Server(loops={2})
        doc, _ = self.run_pieces(server)
        failed = doc["engine"]["pieces"]["failed"]
        self.assertEqual(len(failed), 1)
        self.assertRegex(failed[0][2], r"^(160 words in \d+ s|a 4-word sequence repeated 40 times)$")
        self.assertNotIn("round", [w["w"] for w in doc["words"]])
        self.assertGreater(len(doc["words"]), 0, "the other pieces keep their words")
        out = speech.shape_result(doc, {"content_start": 1.0, "left": 1.0, "right": 1e6, "fps": 24.0}, "talk")
        self.assertEqual(out["pieces"]["failed"], [failed[0][:2]])
        self.assertIn("1 piece kept repeating itself even when tried again", out["message"])

    def test_a_stop_ends_it_before_the_next_piece(self):
        server = _Server()
        stop = threading.Event()
        server.on_call = lambda n: stop.set()
        with self.assertRaises(speech._Stopped):
            self.run_pieces(server, stop=stop)
        self.assertEqual(len(server.calls), 1)
        self.assertEqual(self.pieces_left(), [])

    def test_a_wav_it_cannot_read_is_sent_whole_as_before(self):
        bad = self.tmp / "0123456789abcdef.2.16k.wav"
        bad.write_bytes(b"RIFF" + b"\0" * 64)
        calls = []

        def server(path, language="auto", prompt="", extra=()):
            calls.append((str(path), dict(extra)))
            return {"duration": 2.0, "segments": [_seg("hi", 0.5, 74)]}
        with mock.patch.object(wm, "transcribe_wav", server):
            doc = speech.transcribe_pieces(str(bad), "0123456789abcdef", 5, dict(PLAN))
        self.assertEqual([c[0] for c in calls], [str(bad)])
        self.assertEqual(calls[0][1].get("max_context"), "0")
        self.assertEqual([w["w"] for w in doc["words"]], ["hi"])
        self.assertEqual(doc["engine"]["pieces"]["count"], 1)


# ---------------------------------------------------------------------------
# 7. The job: progress, the cache, Stop

class TestJob(_Files):

    def setUp(self):
        super().setUp()
        wm.set_data_dir(self.tmp / "whisper")
        self.addCleanup(wm.set_data_dir, None)
        self.server = _Server()
        src = self.wav
        for p in (mock.patch.object(speech, "_write_wav",
                                    lambda media, out, stop=None, **_k: Path(out).write_bytes(Path(src).read_bytes())),
                  mock.patch.object(wm, "start_server", lambda *a, **k: ""),
                  mock.patch.object(wm, "stop_server", lambda: None),
                  mock.patch.object(wm, "is_ready", lambda: True),
                  mock.patch.object(wm, "build_info", lambda build: {}),
                  mock.patch.object(wm, "transcribe_wav", self.server)):
            p.start()
            self.addCleanup(p.stop)

    def work(self, blend=""):
        job = speech._Job()
        speech._work(job, str(self.tmp / "talk.mp4"), "0123456789abcdef", 5, dict(PLAN, language="en"),
                     {"port": 1}, blend, "")
        return job

    def test_cached_once_per_file_and_found_after_the_blend_moves(self):
        blend = self.tmp / "proj" / "edit.blend"
        job = self.work(str(blend))
        self.assertEqual(job.error, "")
        self.assertEqual(Path(job.path).parent, (self.tmp / "proj").resolve() / "coworker_transcripts")
        names = sorted(p.name for p in (self.tmp / "proj" / "coworker_transcripts").glob("*.json"))
        self.assertEqual(names, ["0123456789abcdef.small.en.json"], "one file per media file")
        moved = self.tmp / "elsewhere" / "edit.blend"
        self.assertIsNone(tr.find_cached("0123456789abcdef", "small", "en", str(moved)))
        found = tr.find_cached("0123456789abcdef", "small", "en", "", wm.data_dir())
        self.assertIsNotNone(found, "#541: the add-on's cache folder has it too")
        self.assertEqual(tr.read(found)["words"], job.doc["words"])

    def test_a_stop_between_pieces_caches_nothing(self):
        job = speech._Job()
        self.server.on_call = lambda n: job.stopped.set() if n == 2 else None
        speech._work(job, str(self.tmp / "talk.mp4"), "0123456789abcdef", 5, dict(PLAN), {"port": 1},
                     str(self.tmp / "proj" / "edit.blend"), "")
        self.assertEqual(job.error, speech.STOPPED)
        self.assertIsNone(job.doc)
        self.assertEqual(list(self.tmp.glob("**/*.json")), [], "no transcript, not even of the pieces done")
        self.assertEqual(list((wm.data_dir() / "sound_cache").glob("0123456789abcdef.*")), [])

    def test_progress_while_it_runs(self):
        job = speech._Job()
        seen = []
        self.server.on_call = lambda n: seen.append(job.progress_state())
        speech._work(job, str(self.tmp / "talk.mp4"), "0123456789abcdef", 5, dict(PLAN), {"port": 1}, "", "")
        m = job.doc["engine"]["pieces"]["count"]
        frac, text, short = seen[0]
        self.assertEqual((frac, short), (0.0, "piece 1 of {:d}".format(m)))
        self.assertIn("Transcribing piece 1 of {:d} (0:00-".format(m), text)
        self.assertIn("with small (CPU)", text)
        self.assertEqual(seen[-1][2], "piece {:d} of {:d}".format(m, m))
        self.assertAlmostEqual(seen[-1][0], (m - 1) / m)


class TestOldTranscripts(unittest.TestCase):

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def doc(self, engine):
        return {"schema": tr.SCHEMA, "media": {"path": "a.mp4", "key": "0123456789abcdef", "size": 1, "duration_s": 1.0},
                "engine": engine, "language": "en", "words": [{"w": "hi", "start": 0.1, "end": 0.4}]}

    def test_a_whole_file_local_transcript_is_transcribed_again(self):
        old = self.doc({"name": "whisper.cpp", "model": "small", "timing": "dtw"})
        new = self.doc({"name": "whisper.cpp", "model": "small", "timing": "dtw",
                        "pieces": {"scheme": tr.PIECES_SCHEME, "count": 1}})
        remote = self.doc({"name": "remote", "model": "whisper-1", "timing": "remote"})
        self.assertEqual([tr.is_current(d) for d in (old, new, remote)], [False, True, True])
        path = tr.cache_path("0123456789abcdef", "small", "en", "", self.tmp)
        tr.write(path, old)
        self.assertIsNone(tr.find_cached("0123456789abcdef", "small", "en", "", self.tmp))
        tr.write(path, new)
        self.assertEqual(tr.find_cached("0123456789abcdef", "small", "en", "", self.tmp), path)
        rpath = tr.cache_path("0123456789abcdef", "remote-whisper-1", "en", "", self.tmp)
        tr.write(rpath, remote)
        self.assertEqual(tr.find_cached("0123456789abcdef", "remote-whisper-1", "en", "", self.tmp), rpath)


class TestJobRow(unittest.TestCase):

    def setUp(self):
        long_jobs.clear()
        self.addCleanup(long_jobs.clear)

    def checker(self, state):
        def check():
            return None
        check.job_progress = lambda: state[0]
        return check

    def test_piece_n_of_m_in_the_status_and_the_row(self):
        a, b = [(None, "Starting whisper-server", "")], [(None, "", "")]
        ja = long_jobs.start("TRANSCRIBE", "Transcribe a", self.checker(a))
        jb = long_jobs.start("TRANSCRIBE", "Transcribe b", self.checker(b))
        self.assertNotIn("progress_percent", long_jobs.status(ja))
        self.assertEqual(long_jobs.status(ja)["progress_text"], "Starting whisper-server")
        a[0] = (0.4, "Transcribing piece 3 of 5 (0:58-1:27 of 2:20) with small (CPU)", "piece 3 of 5")
        st = long_jobs.status(ja)
        self.assertEqual((st["progress_percent"], st["progress_step"]), (40, "piece 3 of 5"))
        self.assertIn("piece 3 of 5", st["progress_text"])
        rows = {r["label"]: r for r in long_jobs.running()}
        self.assertEqual(rows["Transcribe a"]["text"], "Transcribing 40%, piece 3 of 5")
        self.assertTrue(rows["Transcribe b"]["text"].startswith("Transcribing, "), "b shows its own, not a's")
        self.assertNotIn("progress_step", long_jobs.status(jb))

    def test_auto_captions_status_line_reads_it(self):
        # captions_ops.job_status_text reads the first TRANSCRIBE row's progress_text.
        a = [(0.5, "Transcribing piece 2 of 4 (0:29-0:58 of 1:40) with small (CPU)", "piece 2 of 4")]
        long_jobs.start("TRANSCRIBE", "Transcribe a", self.checker(a))
        rows = [j for j in long_jobs.running() if j.get("kind") == "TRANSCRIBE"]
        self.assertIn("piece 2 of 4", rows[0]["progress_text"])

    def test_the_tool_hands_its_progress_to_the_job(self):
        src = (_ADDON / "speech.py").read_text(encoding="utf-8")
        self.assertIn("check_is_finished.job_progress = lambda: cur[\"job\"].progress_state()", src)


# ---------------------------------------------------------------------------
# 8. A long file on a slow disk (#693)

class _Sound:
    """A stand-in for aud.Sound: *seconds* long at 44.1 kHz stereo; every call is logged."""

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
        self.log.append(("data", start, seconds - (speech.PREROLL_S if start > 0 else 0.0)))    # the slice, less its pre-roll
        return array("h", bytes(int(round(seconds * 16000)) * 2))


class TestSlowReader(unittest.TestCase):
    """The reader of the sound: small pieces, progress and a Stop between them."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.log = []
        fake = types.ModuleType("aud")
        fake.CHANNELS_MONO = 1
        fake.Sound = types.SimpleNamespace(file=lambda path: _Sound(self.log, 7200.0 + 768.0))     # 2 h 9 min 28 s
        self.sleeps = []
        for p in (mock.patch.dict(sys.modules, {"aud": fake}),
                  mock.patch.object(speech, "_pcm16", lambda samples, frames: bytes(2 * (
                      frames if frames >= 0 else len(samples))))):
            p.start()
            self.addCleanup(p.stop)

    def read(self, **kw):
        out = self.tmp / "out.wav"
        seen = []
        with mock.patch.object(speech.time, "sleep", self.sleeps.append):
            speech._write_wav(str(self.tmp / "long.mp4"), str(out), progress=lambda a, b: seen.append((a, b)), **kw)
        return out, seen

    def test_every_call_into_the_sound_library_is_short(self):
        out, _seen = self.read()
        spans = [e[2] for e in self.log if e[0] == "data"]
        self.assertGreater(len(spans), 250, "a 2 h file is hundreds of small reads, not a few 5-minute ones")
        self.assertEqual(spans[0], speech.SLICE_START_S, "it starts at the smallest slice")
        self.assertLessEqual(max(spans[:-1]), speech.SLICE_MAX_S + 1e-6, "no read longer than the largest slice")
        self.assertLess(max(spans), speech.SLICE_MAX_S * 1.5, "the last one of a piece runs to its end, still short")
        self.assertEqual(len(self.sleeps), len(spans), "a pause after each slice gives the window the lock")
        with wave.open(str(out), "rb") as w:
            self.assertEqual(w.getnframes(), 7968 * 16000, "exactly the frames of the whole read: nothing lost or added at the joins")

    def test_every_slice_after_the_first_is_read_from_a_pre_roll_and_cut_to_its_frames(self):
        self.read()
        limits = [e for e in self.log if e[0] == "limit"]
        seen = []
        with mock.patch.object(speech.time, "sleep", lambda s: None):
            speech._write_wav(str(self.tmp / "long.mp4"), str(self.tmp / "o2.wav"), progress=lambda a, b: seen.append(a))
        self.assertGreater(len(limits), 100)
        for (_tag, first, cut), edge in zip(limits[1:], seen[:-1]):
            self.assertAlmostEqual(first, edge - speech.PREROLL_S, places=6, msg="a slice starts 0.1 s before its first sample")

    def test_a_clip_shorter_than_a_piece_is_one_call_as_before(self):
        fake = types.ModuleType("aud")
        fake.CHANNELS_MONO = 1
        fake.Sound = types.SimpleNamespace(file=lambda path: _Sound(self.log, 24.0))
        with mock.patch.dict(sys.modules, {"aud": fake}), mock.patch.object(speech.time, "sleep", lambda s: None):
            speech._write_wav(str(self.tmp / "short.mp4"), str(self.tmp / "s.wav"))
        self.assertEqual([e[0] for e in self.log], ["data"], "no limit, no join")

    def _timed(self, cost_for):
        clock = [0.0]
        calls = [0]
        orig = _Sound.data

        def data(sound):
            raw = orig(sound)
            clock[0] += len(raw) / 16000.0 * cost_for(calls[0])
            calls[0] += 1
            return raw
        return mock.patch.object(_Sound, "data", data), mock.patch.object(speech.time, "perf_counter", lambda: clock[0])

    def test_a_slow_disk_gets_short_slices_and_a_fast_one_long_slices(self):
        p1, p2 = self._timed(lambda n: 0.5)             # 0.5 s of disk per second of sound
        with p1, p2:
            self.read()
        slow = [e[2] for e in self.log if e[0] == "data"]
        self.assertEqual(slow[0], speech.SLICE_START_S)
        self.assertAlmostEqual(slow[len(slow) // 2], speech.SLICE_MIN_S, msg="a slow disk: the shortest slice")
        self.log.clear()
        p1, p2 = self._timed(lambda n: 0.0)
        with p1, p2:
            self.read()
        fast = [e[2] for e in self.log if e[0] == "data"]
        self.assertAlmostEqual(fast[len(fast) // 2], speech.SLICE_MAX_S, msg="a fast disk: the longest slice, fewer seeks")
        self.assertLess(len(fast), len(slow))
        self.assertLess(fast[4], 5.0, "it grows slowly: a quarter per step")

    def test_a_disk_that_turns_slow_shrinks_at_once_and_never_keeps_a_long_slice(self):
        p1, p2 = self._timed(lambda n: 0.0 if n < 40 else 0.5)
        with p1, p2:
            self.read()
        spans = [e[2] for e in self.log if e[0] == "data"]
        self.assertAlmostEqual(spans[39], speech.SLICE_MAX_S, msg="fast until then: the longest slice")
        self.assertLessEqual(spans[41], 0.1 * speech.SLICE_MAX_S + 1e-6, "one slow call shrinks it to a tenth")
        self.assertAlmostEqual(spans[44], speech.SLICE_MIN_S)

    def test_progress_moves_with_the_time_read_of_the_total(self):
        _out, seen = self.read()
        self.assertEqual({round(b, 1) for _a, b in seen}, {7968.0})
        times = [a for a, _b in seen]
        self.assertEqual(times, sorted(times))
        self.assertEqual(times[0], speech.SLICE_START_S)
        self.assertAlmostEqual(times[-1], 7968.0, delta=0.1)
        self.assertEqual(speech._clock_text(750.0) + " of " + speech._clock_text(7968.0), "12:30 of 2:12:48")

    def test_esc_between_slices_stops_the_read(self):
        stop = threading.Event()
        count = []

        def progress(a, b):
            count.append(a)
            if len(count) == 3:
                stop.set()
        with mock.patch.object(speech.time, "sleep", lambda s: None), self.assertRaises(speech._Stopped):
            speech._write_wav(str(self.tmp / "long.mp4"), str(self.tmp / "out.wav"), stop=stop, progress=progress)
        self.assertEqual(len([e for e in self.log if e[0] == "data"]), 3, "no slice is read after the Stop")


class _Proc:
    """A stand-in server process: alive until *exit_after* polls (None: never exits)."""

    def __init__(self, exit_after=None, code=3):
        self.polls, self.exit_after, self.returncode, self.pid = 0, exit_after, code, None
        self.ended = False

    def poll(self):
        self.polls += 1
        if self.ended:
            return -15
        return self.returncode if self.exit_after is not None and self.polls > self.exit_after else None

    def terminate(self):
        self.ended = True

    def kill(self):
        self.ended = True

    def wait(self, timeout=None):
        return 0


class TestServerWait(unittest.TestCase):
    """The wait for whisper-server follows what the server does (#693)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        wm.set_data_dir(self.tmp)
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(wm.set_data_dir, None)
        self.addCleanup(wm._set, proc=None, starting=False, ready=False, error="", status_text="")

    def start(self, proc):
        wm._set(proc=proc, port=1, build="cpu", model="small", starting=True, ready=False, error="",
                status_text="Starting whisper-server")

    def test_a_server_slow_to_load_is_waited_for_and_the_status_says_so(self):
        proc, texts, calls = _Proc(), [], []

        def health(port, timeout=2.0):
            calls.append(1)
            texts.append(wm.get_state().status_text)
            return len(calls) > 10
        self.start(proc)
        t0 = __import__("time").monotonic()
        with mock.patch.object(wm, "health", health), mock.patch.object(wm, "_READY_TIMEOUT", {"cpu": 0.2}), \
                mock.patch.object(wm, "_LOADING_NOTE_S", 0.0):
            wm._wait_ready(proc, 1, "cpu", "small", t0)
        st = wm.get_state()
        self.assertTrue(st.ready)
        self.assertEqual(st.error, "")
        self.assertGreater(__import__("time").monotonic() - t0, 0.5, "it waited past the usual start time")
        self.assertTrue(any(t.startswith("Starting the speech model: still loading, ") for t in texts), texts)
        self.assertFalse(proc.ended, "the server was not stopped for being slow")

    def test_a_server_that_exits_fails_at_once_with_its_last_log_line(self):
        proc = _Proc(exit_after=1, code=3)
        wm.log_path().write_text("loading model\nwhisper_init: failed to load model from ggml-small.bin\n",
                                 encoding="utf-8")
        self.start(proc)
        t0 = __import__("time").monotonic()
        with mock.patch.object(wm, "health", lambda port, timeout=2.0: False):
            wm._wait_ready(proc, 1, "cpu", "small", t0)
        st = wm.get_state()
        self.assertLess(__import__("time").monotonic() - t0, 2.0, "at once, not after a limit")
        self.assertFalse(st.starting)
        self.assertTrue(st.error.startswith("whisper-server stopped while starting (exit code 3). Its last log line: "
                                            "whisper_init: failed to load model"), st.error)

    def test_the_named_upper_limit_stops_a_server_that_never_answers(self):
        self.assertEqual(wm.READY_HARD_CAP, 15 * 60.0)
        proc = _Proc()
        self.start(proc)
        t0 = __import__("time").monotonic()
        with mock.patch.object(wm, "health", lambda port, timeout=2.0: False):
            wm._wait_ready(proc, 1, "cpu", "small", t0, hard_cap=0.6)
        st = wm.get_state()
        self.assertTrue(proc.ended)
        self.assertIn("still loading the speech model", st.error)
        self.assertFalse(st.starting)

    def test_the_job_follows_the_status_and_fails_with_the_servers_error(self):
        job = speech._Job()
        answers = iter([False, False, True])
        states = [types.SimpleNamespace(starting=True, ready=False, error="", status_text="Starting the speech model: still loading, %d s" % n)
                  for n in (5, 6, 7)]
        seen = []
        with mock.patch.object(wm, "wait_ready", lambda timeout=0: next(answers)), \
                mock.patch.object(wm, "get_state", lambda: states[len(seen)] if len(seen) < 3 else states[-1]):
            orig = speech._note

            def note(j, text, *a):
                seen.append(text)
                orig(j, text, *a)
            with mock.patch.object(speech, "_note", note):
                speech._wait_for_server(job)
        self.assertEqual(seen, ["Starting the speech model: still loading"] * 2, "one number: the bar adds the job's seconds")
        failed = types.SimpleNamespace(starting=False, ready=False, error="whisper-server stopped while starting (exit code 3)",
                                       status_text="")
        with mock.patch.object(wm, "wait_ready", lambda timeout=0: False), \
                mock.patch.object(wm, "get_state", lambda: failed):
            with self.assertRaises(RuntimeError) as cm:
                speech._wait_for_server(speech._Job())
        self.assertIn("exit code 3", str(cm.exception))
        # Live (#693): the server answered between the wait running out and the state being read: not a failure.
        late = types.SimpleNamespace(starting=False, ready=True, error="", status_text="Running")
        with mock.patch.object(wm, "wait_ready", lambda timeout=0: False), mock.patch.object(wm, "get_state", lambda: late):
            speech._wait_for_server(speech._Job())


class TestKeptWork(_Files):
    """A failure after the sound was read keeps the sound and the finished pieces (#693)."""

    def setUp(self):
        super().setUp()
        wm.set_data_dir(self.tmp / "whisper")
        self.addCleanup(wm.set_data_dir, None)
        self.media = self.tmp / "talk.mp4"
        self.media.write_bytes(b"x" * 100)
        self.reads = []
        src = self.wav

        def write_wav(media, out, stop=None, progress=None, room=None):
            if room is not None and not room(100):
                raise speech._NoRoom()
            self.reads.append(out)
            Path(out).write_bytes(Path(src).read_bytes())
            if progress is not None:
                progress(10.0, 20.0)
        self.server = _Server()
        for p in (mock.patch.object(speech, "_write_wav", write_wav),
                  mock.patch.object(wm, "start_server", lambda *a, **k: ""),
                  mock.patch.object(wm, "stop_server", lambda: None),
                  mock.patch.object(wm, "is_ready", lambda: True),
                  mock.patch.object(wm, "build_info", lambda build: {}),
                  mock.patch.object(wm, "transcribe_wav", self.server)):
            p.start()
            self.addCleanup(p.stop)
        self.base = cache.root(wm.data_dir())
        self.sound_log = []

    def work(self):
        job = speech._Job()
        speech._work(job, str(self.media), "0123456789abcdef", 5, dict(PLAN, language="en"), {"port": 1}, "", "")
        return job

    def test_a_failure_after_the_read_keeps_the_sound_and_a_retry_does_not_read_again(self):
        whole = self.work()
        self.assertEqual(whole.error, "")
        sent_all = len(self.server.calls)
        self.assertGreater(sent_all, 2)
        self.assertEqual(list(self.base.iterdir()), [], "a finished transcription leaves nothing in the cache")
        self.reads.clear()
        self.server.calls.clear()

        def die(n):
            if n == 3:
                raise ConnectionResetError(10054, "the server died")
        self.server.on_call = die
        failed = self.work()
        self.assertIn("died", failed.error)
        self.assertEqual(len(self.reads), 1)
        self.assertIn("the sound and 2 finished pieces are kept in " + str(self.base) + " for up to 7 days", failed.kept)
        self.assertIn("Stop removes them", failed.kept)
        self.assertEqual(len(list(self.base.glob("*.16k.wav"))), 1, "the read sound is kept")
        self.assertEqual(list(self.base.glob("*.part")), [], "no half-written file")
        self.server.on_call = None
        self.server.calls.clear()
        retry = self.work()
        self.assertEqual(retry.error, "")
        self.assertEqual(len(self.reads), 1, "the sound was not read again")
        self.assertEqual(len(self.server.calls), sent_all - 2, "the two finished pieces were not sent again")
        self.assertEqual(retry.doc["engine"]["pieces"]["sent"], whole.doc["engine"]["pieces"]["sent"])
        self.assertEqual(list(self.base.iterdir()), [], "and it cleans up after itself")

    def test_reused_pieces_give_the_same_words(self):
        whole = self.work()
        self.server.calls.clear()
        self.server.on_call = lambda n: (_ for _ in ()).throw(RuntimeError("boom")) if n == 3 else None
        self.work()
        self.server.on_call = None
        retry = self.work()
        self.assertEqual([(w["start"], w["end"]) for w in retry.doc["words"]][:2], [(w["start"], w["end"]) for w in whole.doc["words"]][:2])
        self.assertEqual(len(retry.doc["words"]), len(whole.doc["words"]))

    def test_a_half_written_sound_is_never_used(self):
        key = "0123456789abcdef." + cache.sound_key(str(self.media))
        good = Path(self.wav).read_bytes()
        final = cache.wav_path(self.base, key)
        for broken in (good[:len(good) // 2], b"RIFF" + b"\0" * 64, b"", good + b"\0" * 5000):
            final.write_bytes(broken)
            self.assertFalse(cache.valid_wav(final))
            self.assertIsNone(cache.reusable(self.base, key))
            self.assertFalse(final.exists(), "a bad file is removed")
        part = cache.part_path(self.base, key, "1")
        part.write_bytes(good)
        self.assertIsNone(cache.reusable(self.base, key), "a .part file is never a read sound")
        final.write_bytes(good[:len(good) // 2])
        job = self.work()                       # reads again instead of using it
        self.assertEqual((job.error, len(self.reads)), ("", 1))

    def test_another_file_or_time_is_another_sound(self):
        k1 = cache.sound_key(str(self.media))
        self.media.write_bytes(b"x" * 101)
        self.assertNotEqual(k1, cache.sound_key(str(self.media)))
        k2 = cache.sound_key(str(self.media))
        os.utime(self.media, (1_000_000, 1_000_000))
        self.assertNotEqual(k2, cache.sound_key(str(self.media)))

    def test_pieces_of_another_model_or_language_are_not_reused(self):
        store = cache.PieceStore(self.base, "k", "small|en||2")
        store.put(1, 0.0, 10.0, 0.5, 9.0, {"segments": []}, "", False)
        self.assertIsNotNone(store.get(1, 0.0, 10.0))
        self.assertIsNone(store.get(1, 0.0, 11.0), "another span is another piece")
        self.assertIsNone(cache.PieceStore(self.base, "k", "base|en||2").get(1, 0.0, 10.0))
        store.put(2, 0.0, 10.0, 0.5, 9.0, {}, "", False)
        (store.dir / "p00003.json").write_text("{\"n\": 3, \"a\": ", encoding="utf-8")
        self.assertIsNone(store.get(3, 0.0, 10.0), "a half-written record is not used")

    def test_the_cache_is_capped_by_age_and_size_and_keeps_the_one_in_use(self):
        import time
        now = time.time()
        old = self.base / "old.k.16k.wav"
        mid = self.base / "mid.k.16k.wav"
        new = self.base / "new.k.16k.wav"
        stale = self.base / "x.1.part"
        for f, age in ((old, 9 * 86400), (mid, 2 * 86400), (new, 100), (stale, 2 * 86400)):
            f.write_bytes(b"0" * 1000)
            os.utime(f, (now - age, now - age))
        self.assertEqual(sorted(cache.cleanup(self.base, now=now, min_free=0)), ["old.k.16k.wav", "x.1.part"])
        self.assertEqual(sorted(cache.cleanup(self.base, now=now, max_bytes=1500, min_free=0)), ["mid.k.16k.wav"])
        self.assertTrue(new.exists())
        self.assertEqual(cache.cleanup(self.base, protect=new, now=now, max_bytes=10, min_free=0), [], "the one in use stays")

    def _kept_state(self, fail_at=3):
        def die(n):
            if n == fail_at:
                raise ConnectionResetError(10054, "the server died")
        self.server.on_call = die
        job = self.work()
        self.server.on_call = None
        self.assertIn("kept in", job.kept)
        return job

    def test_esc_on_a_retry_that_reused_the_sound_removes_sound_and_pieces(self):
        self._kept_state()
        self.assertEqual(len(list(self.base.glob("*.16k.wav"))), 1)
        job = speech._Job()
        before = len(self.server.calls)
        self.server.on_call = lambda n: job.stopped.set() if n > before else None
        speech._work(job, str(self.media), "0123456789abcdef", 5, dict(PLAN, language="en"), {"port": 1}, "", "")
        self.assertEqual(job.error, speech.STOPPED)
        self.assertEqual(len(self.reads), 1, "it used the kept sound")
        self.assertEqual(list(self.base.iterdir()), [], "a Stop removes the kept sound and the pieces")
        self.assertEqual(job.kept, "")

    def test_stop_in_the_speech_tab_removes_them_too(self):
        def stopped(n):
            if n == 3:
                raise wm.Stopped()
        self.server.on_call = stopped
        job = self.work()
        self.assertEqual(job.error, wm.STOPPED)
        self.assertEqual(list(self.base.iterdir()), [])
        self.assertEqual(job.kept, "")

    def test_a_rename_that_fails_does_not_lose_the_read_sound(self):
        with mock.patch.object(cache, "keep", side_effect=OSError(13, "[WinError 5] Access is denied")), \
                mock.patch.object(speech.time, "sleep", lambda s: None):
            ok = self.work()
            self.assertEqual(ok.error, "", "the job goes on with the read as it is")
            self.assertEqual(list(self.base.iterdir()), [], "and cleans it up")
            before = len(self.server.calls)
            self.server.on_call = lambda n: (_ for _ in ()).throw(ConnectionResetError(10054, "died")) if n == before + 2 else None
            failed = self.work()
        parts = list(self.base.glob("*.part"))
        self.assertEqual(len(parts), 1, "a finished read of 2 hours is not deleted because a rename failed")
        self.assertIn("died", failed.error)
        self.assertNotIn("WinError 5", failed.error)

    def test_a_disk_without_room_reads_to_the_temp_folder_and_keeps_nothing(self):
        with mock.patch.object(cache, "room_for", lambda base, need, protect=None: False):
            job = self.work()
        self.assertEqual(job.error, "")
        self.assertEqual(len(self.reads), 1, "the read of the cache folder was refused, the one that went through was the temp folder's")
        self.assertIn("bfa_coworker_speech", self.reads[0])
        self.assertEqual(list(self.base.iterdir()), [])
        self.assertFalse(os.path.exists(self.reads[0]), "and it is gone afterwards")

    def test_another_window_using_the_sound_keeps_it_from_being_deleted(self):
        skey = "0123456789abcdef." + cache.sound_key(str(self.media))
        other = cache.mark_use(self.base, skey, "999-abc")          # another process, just now
        job = self.work()
        self.assertEqual(job.error, "")
        self.assertEqual(len(list(self.base.glob("*.16k.wav"))), 1, "the other window's sound stays")
        other.unlink()
        os.utime(cache.wav_path(self.base, skey), None)
        stale = cache.mark_use(self.base, skey, "999-old")
        os.utime(stale, (1_000_000, 1_000_000))                     # that one stopped long ago
        self.assertFalse(cache.others_using(self.base, skey, "me"))
        self.assertTrue(cache.others_using(self.base, skey, "me", now=1_000_000 + 60))
        self.assertEqual(self.work().error, "")
        self.assertEqual(len(self.reads), 1, "it used the kept one and then removed it")
        self.assertEqual(list(self.base.glob("*.16k.wav")), [])

    def test_cleanup_keeps_the_disk_from_filling_up(self):
        import time
        now = time.time()
        names = ["a.k.16k.wav", "b.k.16k.wav", "c.k.16k.wav"]
        for i, n in enumerate(names):
            (self.base / n).write_bytes(b"0" * 10)
            os.utime(self.base / n, (now - 300 + i, now - 300 + i))
        free = lambda base: 5 - len(list(self.base.glob("*.16k.wav")))      # noqa: E731
        with mock.patch.object(cache, "free_bytes", free):
            removed = cache.cleanup(self.base, protect=self.base / "c.k.16k.wav", now=now, min_free=4)
        self.assertEqual(removed, ["a.k.16k.wav", "b.k.16k.wav"][:len(removed)])
        self.assertEqual([p.name for p in self.base.glob("*.16k.wav")], ["c.k.16k.wav"][:1] if len(removed) == 2 else
                         ["b.k.16k.wav", "c.k.16k.wav"])
        self.assertEqual(cache.MAX_BYTES, 1024 ** 3)
        self.assertEqual(cache.MIN_FREE_BYTES, 2 * 1024 ** 3)

    def test_clear_removes_what_is_kept_but_not_what_a_running_job_uses(self):
        self._kept_state()
        skey = [p.name for p in self.base.glob("*.16k.wav")][0][:-len(".16k.wav")]
        marker = cache.mark_use(self.base, skey, "1-1")
        self.assertEqual(cache.clear(self.base), 0 + len([p for p in []]))
        self.assertTrue(list(self.base.glob("*.16k.wav")))
        marker.unlink()
        self.assertGreaterEqual(cache.clear(self.base), 2)
        self.assertEqual(list(self.base.iterdir()), [])
        self.assertEqual(cache.summary(self.base), (0, 0))

    def test_a_full_disk_while_writing_is_not_an_audio_track_problem(self):
        import errno
        with mock.patch.object(speech, "_pcm16", lambda samples, frames: bytes(2 * max(frames, 1))),                 mock.patch("wave.Wave_write.writeframes",
                                                                       side_effect=OSError(errno.ENOSPC, "No space left on device")):
            fake = types.ModuleType("aud")
            fake.CHANNELS_MONO = 1
            fake.Sound = types.SimpleNamespace(file=lambda path: _Sound(self.sound_log, 24.0))
            with mock.patch.dict(sys.modules, {"aud": fake}), self.assertRaises(RuntimeError) as cm:
                real_write_wav(str(self.media), str(self.tmp / "w.wav"))
        msg = str(cm.exception)
        self.assertTrue(msg.startswith("Could not write the sound to "), msg)
        self.assertIn("No space left on device", msg)
        self.assertIn("free space there", msg)
        self.assertNotIn("audio track", msg)
        text = speech.failure_message("Talk", msg)
        self.assertIn("What to do: Make room on that drive", text)

    def test_only_connection_errors_read_as_the_server_stopping(self):
        for err in ("[WinError 5] Access is denied: 'x.part' -> 'y.wav'", "[WinError 112] There is not enough space on the disk",
                    "[Errno 28] No space left on device"):
            msg = speech.failure_message("Talk", err)
            self.assertNotIn("speech server stopped answering", msg, err)
            self.assertIn("What to do: Try again.", msg)
        for err in ("[WinError 10054] An existing connection was forcibly closed", "<urlopen error [WinError 10061] refused>",
                    "Remote end closed connection without response"):
            self.assertIn("The speech server stopped answering", speech.failure_message("Talk", err), err)

    def test_the_time_limit_message_does_not_send_you_to_the_downloads(self):
        msg = speech.failure_message("Talk", "whisper-server was still loading the speech model after 15 minutes and was "
                                             "stopped (last log line: load)\nold1\nold2\nold3\nold4\nold5\nnew6\nnew7")
        self.assertIn("The speech model did not finish loading in 15 minutes: the disk or the graphics card may be busy; try again.", msg)
        self.assertNotIn("are downloaded", msg)
        self.assertTrue(msg.endswith("old3 | old4 | old5 | new6 | new7"), msg)
        self.assertNotIn("old1", msg, "the detail is the newest lines")

    def test_the_failure_message_says_what_went_wrong_and_what_to_do_first(self):
        msg = speech.failure_message(
            "Talk", "whisper-server did not answer\nerror: out of memory\nlast line", "the sound is kept and 2 finished pieces")
        self.assertTrue(msg.startswith("Transcribing 'Talk' failed: whisper-server did not answer. What to do: "), msg)
        self.assertLess(msg.index("What to do"), msg.index("Detail: error: out of memory | last line"))
        self.assertIn("The next try carries on from there", msg)
        self.assertNotIn("transcribe_strip", msg)
        cut = speech.failure_message("Talk", "[WinError 10054] An existing connection was forcibly closed by the remote host")
        self.assertTrue(cut.startswith("Transcribing 'Talk' failed: The speech server stopped answering ([WinError 10054]"), cut)
        self.assertIn("What to do: Try again: the speech server is started again by itself.", cut)


# ---------------------------------------------------------------------------
# 8. A piece the speech server did not take (#711)

def _connect_error(code=10060):
    return wm.ConnectError("[WinError {:d}] A connection attempt failed because the connected party did not "
                           "properly respond after a period of time".format(code))


class _Flaky:
    """Wraps a stand-in server: the calls listed in *fail_calls* (1-based, counted over every request) raise *error*;
    *always_from* fails every request from that one on."""

    def __init__(self, inner, fail_calls=(), always_from=0, error=None):
        self.inner, self.fail_calls, self.always_from = inner, set(fail_calls), always_from
        self.error = error or _connect_error()
        self.requests = 0

    def __call__(self, path, *a, **k):
        self.requests += 1
        if self.requests in self.fail_calls or (self.always_from and self.requests >= self.always_from):
            raise self.error
        return self.inner(path, *a, **k)


TIMING = {"content_start": 0.0, "fps": 25.0, "left": 0, "right": 100000}


class TestSendAgain(_Files):

    def setUp(self):
        super().setUp()
        self.pauses = []
        self.alive = [True]
        for p in (mock.patch.object(speech, "_pause", lambda stop, seconds: self.pauses.append(seconds)),
                  mock.patch.object(wm, "running_port", lambda: 8123 if self.alive[0] else 0)):
            p.start()
            self.addCleanup(p.stop)

    def run_pieces(self, server, stop=None, progress=None):
        with mock.patch.object(wm, "transcribe_wav", server):
            return speech.transcribe_pieces(self.wav, "0123456789abcdef", 5, dict(PLAN), "", media="C:/m/talk.mp4",
                                            stop=stop, progress=progress)

    def test_a_piece_that_cannot_be_connected_once_is_sent_again_and_not_duplicated(self):
        clean = self.run_pieces(_Server())
        inner = _Server()
        flaky = _Flaky(inner, fail_calls=(2,))
        doc = self.run_pieces(flaky)
        sent = clean["engine"]["pieces"]["sent"]
        self.assertEqual(flaky.requests, sent + 1, "one request more: the piece that was not taken")
        self.assertEqual(len(inner.calls), sent, "the server answered each piece once")
        self.assertEqual(doc["words"], clean["words"], "the same words, with the same start and end times")
        self.assertEqual(doc["engine"]["pieces"]["resent"], 1)
        self.assertNotIn("resent", clean["engine"]["pieces"], "nothing sent again: nothing said")
        self.assertEqual(self.pauses, [speech.SEND_PAUSES_S[0]], "a short pause before the second send")
        self.assertEqual(self.pieces_left(), [], "no piece WAV left")
        out = speech.shape_result(doc, TIMING, "talk", limit=5, seconds=3.0)
        self.assertEqual(out["pieces"]["resent"], 1)
        self.assertIn("1 piece had to be sent again because the speech server did not answer at first", out["message"])
        again = speech.shape_result(doc, TIMING, "talk", limit=5, cached=True)
        self.assertNotIn("sent again", again["message"], "a cached transcript is not news")
        self.assertEqual(speech.resent_text(2), "2 pieces had to be sent again because the speech server did not "
                                                "answer at first")

    def test_one_piece_sent_twice_another_three_times_counts_two_pieces(self):
        doc = self.run_pieces(_Flaky(_Server(), fail_calls=(1, 3, 4)))
        self.assertEqual(doc["engine"]["pieces"]["resent"], 2, "pieces, not sends")
        self.assertEqual(self.pauses, [2.0, 2.0, 6.0])

    def test_a_piece_resent_and_then_resent_in_its_repeat_retry_is_one_piece(self):
        # piece 1 loops on its first answer (so it is sent a third time with the retry fields); both sends need a resend
        doc = self.run_pieces(_Flaky(_Server(loops_once=(1,)), fail_calls=(1, 3)))
        self.assertEqual(doc["engine"]["pieces"]["retried"], 1)
        self.assertEqual(doc["engine"]["pieces"]["resent"], 1)

    def test_the_status_line_says_it_is_trying_again(self):
        notes = []
        self.run_pieces(_Flaky(_Server(), fail_calls=(1, 2)), progress=lambda n, m, t: notes.append(t))
        said = [t for t in notes if "sending it again" in t]
        self.assertEqual(len(said), 2)
        self.assertIn("the speech server did not answer, sending it again (2 of 3)", said[0])
        self.assertIn("(3 of 3)", said[1])
        self.assertTrue(said[0].startswith("piece 1 of "))

    def test_a_piece_that_is_never_taken_stops_the_job_after_the_tries(self):
        inner = _Server()
        flaky = _Flaky(inner, always_from=2)                            # piece 1 answers, then nothing
        with self.assertRaises(OSError) as cm:
            self.run_pieces(flaky)
        self.assertEqual(flaky.requests, 1 + len(speech.SEND_PAUSES_S) + 1, "3 sends of the piece, no more")
        self.assertEqual(len(inner.calls), 1)
        self.assertEqual(self.pauses, list(speech.SEND_PAUSES_S))
        self.assertIn("10060", str(cm.exception))
        self.assertIn("the piece was sent 3 times", str(cm.exception))
        msg = speech.failure_message("Talk", str(cm.exception), "the sound and 1 finished piece is kept in X")
        self.assertIn("The speech server stopped answering", msg)
        self.assertIn("Nothing is lost", msg)
        self.assertEqual(self.pieces_left(), [])

    def test_a_server_that_exited_fails_at_once(self):
        flaky = _Flaky(_Server(), always_from=1, error=ConnectionRefusedError(10061, "refused"))
        self.alive[0] = False                                           # the process is gone
        with self.assertRaises(ConnectionRefusedError):
            self.run_pieces(flaky)
        self.assertEqual(flaky.requests, 1, "not sent again")
        self.assertEqual(self.pauses, [], "and no wait")

    def test_a_server_that_exits_during_the_pause_fails_with_the_connection_error(self):
        flaky = _Flaky(_Server(), always_from=1)
        with mock.patch.object(speech, "_pause", lambda stop, seconds: (self.pauses.append(seconds),
                                                                         self.alive.__setitem__(0, False))):
            with self.assertRaises(wm.ConnectError) as cm:
                self.run_pieces(flaky)
        self.assertEqual(flaky.requests, 1, "not sent again once the process was gone")
        self.assertEqual(self.pauses, [2.0])
        self.assertNotIn("the piece was sent", str(cm.exception), "the connection error as it was")
        self.assertIn("The speech server stopped answering", speech.failure_message("Talk", str(cm.exception)))

    def test_a_read_that_timed_out_is_not_sent_again(self):
        flaky = _Flaky(_Server(), always_from=1, error=TimeoutError("timed out"))      # the server is still working on it
        with self.assertRaises(TimeoutError):
            self.run_pieces(flaky)
        self.assertEqual(flaky.requests, 1, "a second request would queue behind the first")
        self.assertEqual(self.pauses, [])

    def test_a_file_error_is_not_sent_again_or_called_the_servers_fault(self):
        flaky = _Flaky(_Server(), always_from=1, error=PermissionError(13, "Permission denied"))
        with self.assertRaises(PermissionError):
            self.run_pieces(flaky)
        self.assertEqual(flaky.requests, 1)
        self.assertEqual(self.pauses, [])
        self.assertNotIn("stopped answering", speech.failure_message("Talk", "[Errno 13] Permission denied"))

    def test_an_answer_that_is_an_error_is_not_sent_again(self):
        flaky = _Flaky(_Server(), always_from=1, error=RuntimeError("whisper-server answered HTTP 400: bad"))
        with self.assertRaises(RuntimeError):
            self.run_pieces(flaky)
        self.assertEqual(flaky.requests, 1)

    def test_a_connection_that_is_cut_is_sent_again_too(self):
        import http.client
        flaky = _Flaky(_Server(), fail_calls=(1,), error=http.client.RemoteDisconnected("Remote end closed connection"))
        self.assertEqual(self.run_pieces(flaky)["engine"]["pieces"]["resent"], 1)

    def test_stop_during_the_real_wait_ends_the_job(self):
        stop = threading.Event()
        flaky = _Flaky(_Server(), fail_calls=(1,))
        threading.Timer(0.2, stop.set).start()
        with mock.patch.object(speech, "_pause", self._real_pause):
            t0 = time.monotonic()
            with self.assertRaises(speech._Stopped):
                self.run_pieces(flaky, stop=stop)
        self.assertLess(time.monotonic() - t0, 1.5, "the 2 s pause ends when Stop comes")
        self.assertEqual(flaky.requests, 1, "not sent again after a Stop")

    @staticmethod
    def _real_pause(stop, seconds):
        stop.wait(seconds)

    def _job(self, server):
        wm.set_data_dir(self.tmp / "whisper")
        self.addCleanup(wm.set_data_dir, None)
        src = self.wav
        with mock.patch.object(speech, "_write_wav",
                               lambda media, out, stop=None, **_k: Path(out).write_bytes(Path(src).read_bytes())), \
                mock.patch.object(wm, "start_server", lambda *a, **k: ""), \
                mock.patch.object(wm, "is_ready", lambda: True), \
                mock.patch.object(wm, "build_info", lambda build: {}), \
                mock.patch.object(wm, "transcribe_wav", server):
            job = speech._Job()
            speech._work(job, str(self.tmp / "talk.mp4"), "0123456789abcdef", 5, dict(PLAN, language="en"),
                         {"port": 1}, "", "")
        return job

    def test_the_job_ends_with_the_message_and_keeps_the_sound_and_the_pieces(self):
        job = self._job(_Flaky(_Server(), always_from=3))
        self.assertIsNone(job.doc)
        self.assertIn("the piece was sent 3 times", job.error)
        base = cache.root(wm.data_dir())
        self.assertIn("the sound and 2 finished pieces are kept in " + str(base), job.kept)
        self.assertEqual(len(list(base.glob("*.16k.wav"))), 1, "the read sound")
        self.assertEqual(len([p for p in base.rglob("*") if p.is_file() and not p.name.endswith(".16k.wav")
                              and p.suffix != ".use"]), 2, "the two finished pieces")

    def test_a_job_with_one_resend_finishes_and_says_so(self):
        job = self._job(_Flaky(_Server(), fail_calls=(2,)))
        self.assertEqual(job.error, "")
        self.assertEqual(job.doc["engine"]["pieces"]["resent"], 1)


class TestRequestTimeout(unittest.TestCase):

    def test_derived_from_the_piece_and_the_queue_and_never_shorter_than_before(self):
        self.assertEqual(wm.READ_TIMEOUT_FLOOR_S, 3600.0)
        self.assertEqual(wm.request_timeout(54.0), 3600.0, "a normal piece: the hour it always was")
        self.assertEqual(wm.request_timeout(54.0, ahead=2), 3600.0)
        huge = 2 * (wm.REQUEST_BASE_S + wm.REQUEST_PER_AUDIO_S * 1000.0)
        self.assertEqual(wm.request_timeout(1000.0, ahead=1), huge, "a long piece or a long queue goes past the floor")
        self.assertGreater(wm.request_timeout(1000.0, ahead=1), wm.request_timeout(1000.0))

    def _wav(self, seconds):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "a.wav"
        path.write_bytes(b"RIFF" + b"\0" * 40 + b"\0" * int(32000 * seconds))
        return path

    def _serve(self, handler):
        """A stand-in server on a free port; *handler(conn)* serves one connection."""
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)
        self.addCleanup(srv.close)

        def run():
            while True:
                try:
                    conn, _a = srv.accept()
                except OSError:
                    return
                with conn:
                    handler(conn)
        threading.Thread(target=run, daemon=True).start()
        return srv.getsockname()[1]

    @staticmethod
    def _answer(conn, body=b"{}", status=b"200 OK"):
        conn.settimeout(5)
        data = b""
        while b"\r\n\r\n" not in data:
            data += conn.recv(65536)
        head, _, rest = data.partition(b"\r\n\r\n")
        need = int([ln.split(b":")[1] for ln in head.split(b"\r\n") if ln.lower().startswith(b"content-length")][0])
        while len(rest) < need:
            rest += conn.recv(65536)
        conn.sendall(b"HTTP/1.1 " + status + b"\r\nContent-Length: " + str(len(body)).encode() +
                     b"\r\nConnection: close\r\n\r\n" + body)

    def test_a_real_request_gets_its_answer_and_the_counter_comes_back(self):
        port = self._serve(lambda c: self._answer(c, b'{"text": "hi"}'))
        self.assertEqual(wm.transcribe_wav(self._wav(1), "en", port=port), {"text": "hi"})
        self.assertEqual(wm.requests_in_flight(), 0)

    def test_the_wait_for_the_answer_is_the_derived_one_and_a_callers_own_wins(self):
        seen = []
        real = socket.socket.settimeout

        def spy(sock, value):
            seen.append(value)
            return real(sock, value)
        port = self._serve(lambda c: self._answer(c))
        with mock.patch.object(socket.socket, "settimeout", spy):
            wm.transcribe_wav(self._wav(30), "en", port=port)
            wm.transcribe_wav(self._wav(30), "en", port=port, timeout=7.0)
        self.assertIn(wm.request_timeout(30.0), seen)
        self.assertIn(7.0, seen)
        self.assertIn(wm.CONNECT_TIMEOUT_S, seen, "the connection has its own, short wait")
        self.assertLess(wm.CONNECT_TIMEOUT_S, 21.0)

    def test_a_request_behind_another_waits_for_it(self):
        seen, gate, inside = [], threading.Event(), threading.Event()
        floor = wm.READ_TIMEOUT_FLOOR_S
        path = self._wav(2000)                          # long enough to be above the floor with a queue

        def handler(conn):
            seen.append(1)
            if len(seen) == 1:
                inside.set()
                gate.wait(5)
            self._answer(conn)
        port = self._serve(handler)
        timeouts = []
        real = socket.socket.settimeout

        def spy(sock, value):
            timeouts.append(value)
            return real(sock, value)
        with mock.patch.object(socket.socket, "settimeout", spy):
            first = threading.Thread(target=wm.transcribe_wav, args=(path, "en"), kwargs={"port": port}, daemon=True)
            first.start()
            self.assertTrue(inside.wait(5))
            threading.Timer(0.3, gate.set).start()
            wm.transcribe_wav(path, "en", port=port)
            first.join(5)
        reads = [t for t in timeouts if t != wm.CONNECT_TIMEOUT_S]
        self.assertEqual(sorted(reads), [wm.request_timeout(2000.0, 0), wm.request_timeout(2000.0, 1)])
        self.assertGreater(wm.request_timeout(2000.0, 1), floor)
        self.assertEqual(wm.requests_in_flight(), 0)

    def test_a_connect_that_is_dropped_gives_up_after_the_short_wait(self):
        calls = []

        class _Sock:
            def settimeout(self, v):
                calls.append(("timeout", v))

            def connect(self, addr):
                raise socket.timeout("timed out")

            def getsockname(self):
                return ("127.0.0.1", 50123)

            def close(self):
                calls.append("close")
        with mock.patch.object(wm.socket, "socket", lambda *a, **k: _Sock()), \
                mock.patch.object(wm, "_log_connect_failure", lambda *a: calls.append(("log", a))):
            with self.assertRaises(wm.ConnectError):
                wm.transcribe_wav(self._wav(1), "en", port=9)
        self.assertEqual(calls[0], ("timeout", wm.CONNECT_TIMEOUT_S))
        logged = [c for c in calls if isinstance(c, tuple) and c[0] == "log"]
        self.assertEqual(logged[0][1][:2], (9, 50123), "the server's port and the client's own port are logged")
        self.assertEqual(wm.requests_in_flight(), 0)

    def test_a_refused_connection_is_a_connect_error_and_a_read_timeout_is_not(self):
        free = socket.socket()
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
        free.close()
        with mock.patch.object(wm, "_log_connect_failure", lambda *a: None):
            with self.assertRaises(wm.ConnectError):
                wm.transcribe_wav(self._wav(1), "en", port=port)
        silent = self._serve(lambda c: time.sleep(1.5))
        with self.assertRaises(TimeoutError) as cm:
            wm.transcribe_wav(self._wav(1), "en", port=silent, timeout=0.3)
        self.assertNotIsInstance(cm.exception, wm.ConnectError)

    def test_an_http_error_answer_is_a_runtime_error(self):
        port = self._serve(lambda c: self._answer(c, b"nope", b"500 Internal Server Error"))
        with self.assertRaises(RuntimeError) as cm:
            wm.transcribe_wav(self._wav(1), "en", port=port)
        self.assertIn("HTTP 500", str(cm.exception))

    def test_a_server_starting_again_keeps_the_log_of_the_run_before(self):
        src = (_ADDON / "whisper_manager.py").read_text(encoding="utf-8")
        self.assertIn('whisper-server.prev.log', src)

    def test_the_connect_diagnostics_print_the_ports(self):
        out = []
        with mock.patch.object(sys, "platform", "linux"), mock.patch("builtins.print", lambda *a: out.append(" ".join(map(str, a)))):
            wm._log_connect_failure(8481, 50123, 5.0, "timed out")
        self.assertIn("port 8481 failed after 5.0 s from client port 50123", out[0])


if __name__ == "__main__":
    unittest.main()
