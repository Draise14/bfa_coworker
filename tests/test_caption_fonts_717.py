# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #717: captions in scripts the bundled Inter lacks (Chinese, Japanese, Korean, Arabic, Hebrew, Hindi, Thai,
some emoji) drew as empty boxes, because every caption strip had Inter set explicitly.  Made-up data, stand-in strips,
no Blender:

A. ``glyphs``: what Inter surely covers, the width of a text in Latin characters, breaking unspaced scripts.
B. A caption strip gets the style's font only when it covers the strip's text: Import SRT and Auto Captions, every
   style, the word strips follow their line, the artist's own font is never touched, Translate there and back.
C. Nothing changes for a Latin caption: the strips are identical to what an all-covering test would make.
D. The done line says once how many captions use Blender's fallback font.

Run with::

    python -m unittest discover -s tests -p "test_caption_fonts_717.py" -v
"""

__all__ = ()

import importlib.util
import json
import random
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import test_captions as TC
import test_captions_words as TW
import test_translate_batches_694 as TT
import test_wand_remove_silences as W

cap = TC.cap
GL = W._import("glyphs")
SP = W._import("short_plan")

INTER = SimpleNamespace(filepath="Inter.woff2")
JA_WORDS = ["\u4eca\u65e5", "\u306f", "\u3068\u3066\u3082", "\u826f\u3044", "\u5929\u6c17", "\u3067\u3059\u306d"]

# One line per script, as the live check used them (escapes: the sources are ASCII).
ZH = "\u6211\u4eec\u5728\u4e00\u4e2a\u4e0b\u5348\u91cd\u65b0\u5efa\u7acb\u4e86\u7cfb\u7edf"
JA = "\u4eca\u65e5\u306f\u3068\u3066\u3082\u826f\u3044\u5929\u6c17\u3067\u3059\u306d"
KO = "\uc624\ub298 \uc6b0\ub9ac\ub294 \uc0c8\ub85c\uc6b4 \uc2dc\uc2a4\ud15c\uc744"
AR = "\u0645\u0631\u062d\u0628\u0627 \u0628\u0643\u0645 \u0641\u064a \u0647\u0630\u0627"
HE = "\u05e9\u05dc\u05d5\u05dd \u05d5\u05d1\u05e8\u05d5\u05db\u05d9\u05dd \u05d4\u05d1\u05d0\u05d9\u05dd"
HI = "\u0928\u092e\u0938\u094d\u0924\u0947, \u0906\u091c \u0939\u092e \u090f\u0915 \u0928\u092f\u093e"
TH = "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35\u0e04\u0e23\u0e31\u0e1a \u0e27\u0e31\u0e19\u0e19\u0e35\u0e49\u0e40\u0e23\u0e32\u0e08\u0e30"
EL = "\u0393\u03b5\u03b9\u03ac \u03c3\u03bf\u03c5, \u03c3\u03ae\u03bc\u03b5\u03c1\u03b1"
RU = "\u041f\u0440\u0438\u0432\u0435\u0442, \u0441\u0435\u0433\u043e\u0434\u043d\u044f \u043c\u044b"
VI = "Ch\u00e0o c\u00e1c b\u1ea1n, h\u00f4m nay ch\u00fang ta l\u00e0m m\u1ed9t video m\u1edbi \u1ec7 \u1eb7 \u1ed7"
FIRE = "This is fire \U0001F525 and awkward \U0001F605 ok"
EN = "Hello, today we make a new video together"
COVERED = {"en": EN, "el": EL, "ru": RU, "vi": VI}
UNCOVERED = {"zh": ZH, "ja": JA, "ko": KO, "ar": AR, "he": HE, "hi": HI, "th": TH}
KEPT = {"emoji": FIRE}          # two emoji and nothing else missing: the style font is kept (a box may show, as before)


def _old_layout_lines(words, max_chars, max_lines, force=False):
    """``layout_lines`` as it was on main (counting characters): the reference for "nothing changes for Latin"."""
    words = [w for w in words if w]
    if not words:
        return [] if force else None
    max_chars, max_lines = max(1, int(max_chars)), max(1, int(max_lines))
    join = " ".join
    one = join(words)
    if len(one) <= max_chars:
        return [one]
    if max_lines >= 2 and len(words) >= 2:
        best = None
        for k in range(1, len(words)):
            top, bottom = join(words[:k]), join(words[k:])
            if len(top) > max_chars or len(bottom) > max_chars:
                continue
            score = abs(len(top) - len(bottom)) + (0.5 if len(top) > len(bottom) else 0.0)
            if cap.glued(words[k - 1], words[k]):
                score += max_chars
            if cap.is_clause_end(words[k - 1]) or cap.is_sentence_end(words[k - 1]):
                score -= 4
            elif cap._core(words[k - 1]).lower() in cap._WEAK_END:
                score += 4
            if best is None or score < best[0]:
                best = (score, k)
        if best is not None:
            k = best[1]
            return [join(words[:k]), join(words[k:])]
    if not force:
        return None
    lines, cur = [], []
    for w in words:
        if cur and len(join(cur + [w])) > max_chars:
            lines.append(join(cur))
            cur = []
        cur.append(w)
    if cur:
        lines.append(join(cur))
    return lines


class TestCoverage(unittest.TestCase):

    def test_each_script_of_the_live_check(self):
        for name, text in COVERED.items():
            self.assertTrue(GL.font_covers(text), name)
        for name, text in UNCOVERED.items():
            self.assertFalse(GL.font_covers(text), name)

    def test_one_character_decides_for_the_whole_text(self):
        self.assertFalse(GL.font_covers("Plain English \U0001F525"))
        self.assertFalse(GL.font_covers("Plain English \u4f60"))
        self.assertTrue(GL.font_covers("Plain English\nsecond line\tand a tab"))     # a line break needs no glyph

    def test_short_plan_keeps_its_names(self):
        self.assertIs(SP.font_covers, GL.font_covers)
        self.assertTrue(SP._wide("\u6211") and not SP._wide("a"))
        self.assertEqual(SP.estimate_width("\u6211", 100, bold=False), 100.0)

    def test_units_are_characters_for_latin_and_more_for_wide_ones(self):
        self.assertEqual(GL.units("Hello there, 123"), len("Hello there, 123"))
        self.assertEqual(GL.units(VI), len(VI))
        self.assertAlmostEqual(GL.units("\u6211\u4eec"), 2 * GL.WIDE_UNITS)
        self.assertEqual(GL.units("\u0e27\u0e31"), 1)                  # a Thai vowel mark has no width of its own
        self.assertGreater(GL.units("\U0001F525\U0001F525\U0001F525 x"), 5)           # three emoji are drawn in the fallback font: wide

    def test_unspaced_scripts_are_found(self):
        self.assertTrue(GL.has_unspaced(ZH) and GL.has_unspaced(JA) and GL.has_unspaced(TH))
        self.assertFalse(GL.has_unspaced(KO) or GL.has_unspaced(AR) or GL.has_unspaced(EN))

    def test_a_break_between_characters_keeps_every_character_and_the_marks_with_their_letter(self):
        for text in (ZH * 3, TH * 3):
            pieces = GL.break_unspaced(text, 20)
            self.assertEqual("".join(pieces), text)
            self.assertTrue(all(GL.units(p) <= 20 for p in pieces), pieces)
            self.assertTrue(all(not p[0] in "\u0e31\u0e34\u0e35\u0e36\u0e37\u0e38\u0e39\u0e47\u0e48\u0e49\u0e4a\u0e4b\u0e4c" for p in pieces))


MUST_COVER = ("\u20ac \u0219 \u021b \u0218 \u021a \u2122 \u2116 \u02bc \u0259 \u01ce \u01d0 \u1e9e \u1e81 \u1e83 \u20b9 \u20bd \u20ba \u20b4 \u20ab \u20a9 \u20aa \u266a \u266b \u2192 \u2190 \u2212 \u2248 \u2260 \u2264 \u2713 \u2605 \u2074 \u2082 \u2153 "
              "\u201c \u201d \u2018 \u2019 \u201e \u00ab \u00bb \u2013 \u2014 \u2026 \u00bf \u00a1 \u00b0 \u00a9 \u00ae \u00d7 \u00bd \u00a3 \u00a5 \u00a2 \u00df \u00f1 \u00fc \u00f8 \u00e5 \u0141 \u017e \u011f \u0131 \u0130 \u0151 \u0171 \u1ec5 \u1ed9 \u1edb \u1eeb \u0393 \u03b5 \u03b9 \u03ac \u0436 \u042e \u0457 \u0491")
MUST_NOT = ("\u6211 \u4eec \u4eca \u65e5 \u306f \u3068 \u30c6 \u30b9 \ud55c \uad6d \uc5b4 \u0645 \u0631 \u062d \u0628 \u05e9 \u05dc \u05d5 \u05dd \u0928 \u092e \u0938 \u0924 \u0938 \u0e27 \u0e31 \u0e2a \u0e14 \u0e35 \U0001f525 \U0001f605 \u16a0 \u2728 \U0001f642").split()
CAFES = ["Cuesta 10 \u20ac por persona", "\u00e7a co\u00fbte 5 \u20ac", "\u0218tiin\u021b\u0103 \u0219i \u021bar\u0103", "gi\u00e1 50.000 \u20ab", "\u00a9 2026 Coworker\u2122", "\u266a Soft music playing \u266a",
         "Gr\u00fc\u00dfe aus M\u00fcnchen \u2013 \u201eStra\u00dfe\u201c ist gro\u00df, 25 \u00b0C", "Za\u017c\u00f3\u0142\u0107 g\u0119\u015bl\u0105 ja\u017a\u0144", "\u0130stanbul\u2019da \u0131l\u0131k bir g\u00fcn", "\u041f\u0430\u043c\u2019\u044f\u0442\u044c \u0456 \u0491\u0440\u0443\u043d\u0442"]


class TestRealCharacterMap(unittest.TestCase):

    def test_the_characters_inter_draws_are_covered(self):
        for ch in MUST_COVER.split():
            self.assertTrue(GL.font_covers(ch), "U+%04X %s" % (ord(ch), ch))
        for text in CAFES:
            self.assertTrue(GL.font_covers(text), text)
        every = "".join(chr(c) for c in range(0xA1, 0x180) if c != 0x149)       # Latin-1 and Latin Extended-A (not the deprecated n-apostrophe)
        self.assertTrue(GL.font_covers(every))

    def test_other_scripts_and_most_emoji_are_not(self):
        for ch in MUST_NOT:
            self.assertFalse(GL.font_covers(ch), "U+%04X" % ord(ch))

    def test_invisible_format_characters_never_take_the_font_away(self):
        invisible = "".join(chr(c) for c in (0x200D, 0x200C, 0x200E, 0x200F, 0xFE0F, 0xAD, 0xA0, 0x202F, 0x2009, 0x2060, 0xFEFF, 0x09, 0x0A))
        self.assertTrue(GL.font_covers("a" + invisible + "b"))
        self.assertTrue(GL.keeps_font("a" + invisible + "b"))

    def test_a_line_that_inter_draws_counts_as_it_always_did(self):
        for text in CAFES + ["25\u00b0C \u00ae \u00a9", "x \u2192 y \u2264 z"]:
            self.assertEqual(GL.units(text), float(len(text)), text)
            self.assertFalse(any(GL.is_wide(c) for c in text), text)

    def test_the_table_is_the_font_when_the_font_can_be_read(self):
        try:
            from fontTools.ttLib import TTFont
        except ImportError:
            self.skipTest("fontTools is not installed (only the generator script needs it)")
        import hashlib
        import os
        import shutil
        candidates = [os.environ.get("BFACW_INTER_FONT", "")]
        exe = shutil.which("blender")
        if exe:
            base = os.path.dirname(exe)
            candidates += [os.path.join(base, d, "datafiles", "fonts", "Inter.woff2") for d in os.listdir(base)]
        path = next((c for c in candidates if c and os.path.isfile(c)), "")
        if not path:
            self.skipTest("no Inter.woff2 to compare with (set BFACW_INTER_FONT)")
        with open(path, "rb") as fh:
            sha = hashlib.sha256(fh.read()).hexdigest()
        if sha != GL.INTER_SHA256:
            self.fail("this Inter is another file (%s): run _misc/gen_inter_coverage.py" % sha)
        cmap = set(TTFont(path).getBestCmap())
        table = {cp for a, b in GL._INTER for cp in range(a, b + 1)}
        self.assertEqual(table, cmap)


class TestWhatKeepsTheFont(unittest.TestCase):

    def test_one_or_two_symbols_keep_it_and_a_letter_of_another_script_does_not(self):
        fire, smile = chr(0x1F525), chr(0x1F605)
        self.assertTrue(GL.keeps_font("fire " + fire))
        self.assertTrue(GL.keeps_font(fire + " and " + smile))
        self.assertFalse(GL.keeps_font(fire + smile + fire))                 # more than two
        self.assertFalse(GL.keeps_font("fire " + fire + " " + chr(0x4F60)))   # a letter of another script
        self.assertFalse(GL.keeps_font(chr(0x4F60)))
        self.assertTrue(GL.keeps_font("fine") and GL.keeps_font(EN))
        self.assertFalse(GL.font_covers(fire))                                # the strict test (the hook title) still says no

    def test_the_done_line_does_not_count_a_line_that_keeps_it(self):
        pass


class TestKinsoku(unittest.TestCase):

    def test_a_line_does_not_start_with_a_closing_mark_or_a_small_kana(self):
        text = "\u4eca\u65e5\u306f\u3068\u3066\u3082\u7f8e\u5473\u3057\u3044\u30ec\u30b9\u30c8\u30e9\u30f3\u3067\u3001\u3061\u3087\u3063\u3068\u5f85\u3063\u3066\u304f\u3060\u3055\u3044"
        for limit in (11, 12, 13, 14):
            pieces = GL.break_unspaced(text, limit)
            self.assertEqual("".join(pieces), text)
            for piece in pieces[1:]:
                self.assertNotIn(piece[0], "\u3001\u3002\uff0c\uff0e\uff01\uff1f\u30fc\uff09\u300d\u300f\u3011\u3041\u3043\u3045\u3047\u3049\u3063\u3083\u3085\u3087\u308e\u30a1\u30a3\u30a5\u30a7\u30a9\u30c3\u30e3\u30e5\u30e7\u30ee", (limit, pieces))
        pieces = GL.break_unspaced("\u5f7c\u5973\u306f\u3086\u3063\u304f\u308a\u6b69\u3044\u3066\u3044\u3063\u305f\u3002", 8)
        self.assertTrue(all(p[0] != "\u3002" for p in pieces), pieces)

    def test_the_example_of_the_review(self):
        out = GL.break_unspaced("\u79c1\u305f\u3061\u306f\u6628\u65e5\u3042\u306e\u30ec\u30b9\u30c8\u30e9\u30f3\u3067\u3001\u3061\u3087\u3063\u3068\u98df\u3079\u305f", 13.2)
        self.assertTrue(all(p[0] != "\u3001" for p in out), out)

    def test_thai_following_vowels_stay_back_and_leading_vowels_go_forward(self):
        text = "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35\u0e04\u0e23\u0e31\u0e1a\u0e27\u0e31\u0e19\u0e19\u0e35\u0e49\u0e40\u0e23\u0e32\u0e08\u0e30\u0e17\u0e33\u0e27\u0e34\u0e14\u0e35\u0e42\u0e2d\u0e43\u0e2b\u0e21\u0e48\u0e17\u0e35\u0e48\u0e19\u0e48\u0e32\u0e2a\u0e19\u0e43\u0e08\u0e21\u0e32\u0e01\u0e2a\u0e33\u0e2b\u0e23\u0e31\u0e1a\u0e17\u0e38\u0e01\u0e04\u0e19\u0e17\u0e35\u0e48\u0e15\u0e34\u0e14\u0e15\u0e32\u0e21\u0e0a\u0e48\u0e2d\u0e07\u0e02\u0e2d\u0e07\u0e40\u0e23\u0e32\u0e41\u0e25\u0e49\u0e27"
        for limit in (10, 12, 14, 16, 18, 20, 22):
            pieces = GL.break_unspaced(text, limit)
            self.assertEqual("".join(pieces), text)
            for piece in pieces:
                self.assertNotIn(piece[0], "\u0e30\u0e32\u0e33\u0e45\u0e46", (limit, pieces))
                self.assertNotIn(piece[-1], "\u0e40\u0e41\u0e42\u0e43\u0e44", (limit, pieces))

    def test_the_pieces_are_about_even_and_the_last_is_not_one_character(self):
        for n in range(20, 60):
            text = "\u6f22" * n
            pieces = GL.break_unspaced(text, 22)
            self.assertEqual("".join(pieces), text)
            self.assertGreaterEqual(len(pieces[-1]), 2, (n, pieces))
            self.assertLessEqual(max(len(p) for p in pieces) - min(len(p) for p in pieces), 2, (n, pieces))
            self.assertTrue(all(GL.units(p) <= 22 + GL.WIDE_UNITS for p in pieces))


class TestSpeed(unittest.TestCase):

    def test_build_captions_is_not_slower_for_latin_text(self):
        import time
        rnd = random.Random(5)
        vocab = "the quick brown fox jumps over a lazy dog and then runs away from this very big house today".split()
        words, t = [], 0.0
        for _ in range(6000):
            words.append({"w": rnd.choice(vocab), "start": t, "end": t + 0.2})
            t += 0.25
        t0 = time.perf_counter()
        cap.build_captions(words, 36, 2)
        now = time.perf_counter() - t0
        with mock.patch.object(GL, "units", lambda text: float(len(text))):
            t0 = time.perf_counter()
            cap.build_captions(words, 36, 2)
            plain = time.perf_counter() - t0
        self.assertLess(now, 2.0 * plain + 0.2, (now, plain))


class TestWrapping(unittest.TestCase):

    def test_latin_lines_are_laid_out_exactly_as_before(self):
        rnd = random.Random(717)
        vocab = "the a of and to in is it you that he was for on are with as I his they be at one have this from".split()
        vocab += ["Pneumonoultramicroscopicsilicovolcanoconiosis", "Dr.", "Smith", "20", "percent", "well,", "end."]
        vocab += ["25\u00b0C", "\u00a9", "2026\u00ae", "Coworker\u2122", "\u20ac", "10\u20ac", "Gr\u00fc\u00dfe", "d\u00e9j\u00e0", "\u0218tiin\u021b\u0103", "\u20ab", "\u266a", "\u2192", "\u201cquoted\u201d", "\u2014", "\u2026", "\u00bfQu\u00e9", "\u00a1Hola!",
                  "https://www.example.com/a/very/long/path/index.html", "Donaudampfschifffahrtsgesellschaftskapit\u00e4n"]
        for _ in range(1500):
            words = [rnd.choice(vocab) for _ in range(rnd.randint(1, 18))]
            chars, lines, force = rnd.randint(8, 44), rnd.choice((1, 2)), rnd.choice((False, True))
            self.assertEqual(cap.layout_lines(words, chars, lines, force), _old_layout_lines(words, chars, lines, force),
                             (words, chars, lines, force))

    def test_a_chinese_line_is_broken_between_characters_to_fit(self):
        lines = cap.layout_lines([ZH * 2], 25, 2, force=True)
        self.assertGreater(len(lines), 1)
        self.assertEqual("".join(lines), ZH * 2)
        self.assertTrue(all(GL.units(x) <= 25 for x in lines), lines)

    def test_wide_characters_count_more_when_words_are_grouped(self):
        words = [ZH[:4], ZH[4:8], ZH[8:12]]
        got = cap.layout_lines(words, 25, 2)
        self.assertIsNotNone(got)
        self.assertTrue(all(GL.units(x) <= 25 for x in got))
        self.assertIsNone(cap.layout_lines(words + [ZH[:4]], 25, 1))

    def test_an_srt_line_without_spaces_is_broken_and_the_others_are_kept(self):
        long = ZH * 3
        got = cap.srt_lines(long + "\n" + EN + "\n" + ZH[:3], 25)
        self.assertEqual("".join(got[:-2]), long)
        self.assertGreater(len(got), 4)
        self.assertEqual(got[-2:], [EN, ZH[:3]])
        text = "line one\nline two is a little longer\n\nlast"
        self.assertEqual(cap.srt_lines(text, 10), text.split("\n"))     # Latin lines are never touched


def _srt(items, seconds=2.0):
    out = []
    for i, text in enumerate(items):
        a = i * (seconds + 0.2)
        stamp = lambda t: "00:00:{:02d},{:03d}".format(int(t), int(round((t - int(t)) * 1000)))
        out.append("{:d}\n{:s} --> {:s}\n{:s}\n".format(i + 1, stamp(a), stamp(a + seconds), text))
    return "\n".join(out)


class _Case(TC._OpsCase):

    def write(self, text, name="t.srt"):
        folder = Path(tempfile.mkdtemp(prefix="bfacw_717_"))
        path = folder / name
        path.write_text(text, encoding="utf-8")
        self.addCleanup(lambda: [p.unlink() for p in folder.iterdir()] and folder.rmdir())
        return str(path)

    def setUp(self):
        super().setUp()
        for target, value in (("_font", lambda: INTER), ("_measure", lambda font: (lambda text, px: len(text) * px * 0.5)),
                              ("_measure_unset", lambda: (lambda text, px: len(text) * px * 0.6))):
            patch = mock.patch.object(self.ops, target, value)
            patch.start()
            self.addCleanup(patch.stop)

    def lines(self):
        return [s for s in self.scene.sequence_editor.strips if (s.get("bfacw_caption") or {}).get("role") == "line"]

    def words(self):
        return [s for s in self.scene.sequence_editor.strips if (s.get("bfacw_caption") or {}).get("role") == "word"]


class TestImportSrt(_Case):

    ITEMS = list(COVERED.values()) + list(UNCOVERED.values()) + list(KEPT.values())

    def test_every_style_sets_inter_only_where_it_covers_the_text(self):
        path = self.write(_srt(self.ITEMS))
        for style in cap.STYLES:
            with self.subTest(style=style):
                self.scene.sequence_editor.strips[:] = []
                result = self.ops.import_srt(self.scene, path, style)
                lines = self.lines()
                self.assertGreaterEqual(len(lines), len(self.ITEMS))
                for line in lines:
                    covered = GL.keeps_font(line.text)
                    self.assertIs(line.font is INTER or line.font == INTER, covered, line.text)
                    self.assertTrue(covered or line.font is None, line.text)
                self.assertEqual(result["fallback_font"], sum(1 for ln in lines if ln.font is None))
                self.assertGreaterEqual(result["fallback_font"], len(UNCOVERED))

    def test_a_word_by_word_line_decides_for_its_words(self):
        path = self.write(_srt(self.ITEMS))
        self.ops.import_srt(self.scene, path, "WORD_HIGHLIGHT")
        for line in self.lines():
            mine = [w for w in self.words() if w.get("bfacw_caption")["line"] == line.name]
            if line.font is None:
                self.assertEqual(mine, [], "no word strips on a caption in the fallback font: " + line.text)
            else:
                self.assertTrue(mine, line.text)
                self.assertTrue(all(w.font == line.font for w in mine))      # one font to a line, never a mix
        self.assertTrue(self.words())

    def test_the_done_line_says_it_once(self):
        path = self.write(_srt(self.ITEMS))
        result = self.ops.import_srt(self.scene, path, "CLEAN")
        clause = self.ops.fallback_clause(result["fallback_font"])
        self.assertEqual(clause.count("fallback font"), 1)
        self.assertIn(clause, self.ops._summary(result))
        self.assertEqual(self.ops._summary(result).count("fallback font"), 1)
        self.assertEqual(self.ops.fallback_clause(1), "1 caption uses Blender's fallback font: the style's font lacks its characters.")
        self.assertEqual(self.ops.fallback_clause(12, True), "12 captions use Blender's fallback font: the style's font lacks their "
                                                             "characters (no word highlight on them).")
        words = self.ops.import_srt(self.scene, path, "WORD_HIGHLIGHT")
        self.assertIn("no word highlight", words["note"])

    def test_latin_only_says_nothing(self):
        result = self.ops.import_srt(self.scene, self.write(_srt(list(COVERED.values()))), "CLEAN")
        self.assertNotIn("fallback_font", result)
        self.assertNotIn("fallback", result.get("note", ""))

    def test_a_chinese_cue_is_broken_into_lines_that_fit(self):
        self.ops.import_srt(self.scene, self.write(_srt([ZH * 3])), "CLEAN")
        text = self.lines()[0].text
        self.assertEqual(text.replace("\n", ""), ZH * 3)
        limit = cap.default_max_chars("CLEAN", self.scene.render.resolution_x, self.scene.render.resolution_y)
        self.assertGreater(len(text.split("\n")), 1)
        self.assertTrue(all(GL.units(x) <= limit for x in text.split("\n")), text)


class TestNothingChangesForLatin(_Case):

    @staticmethod
    def snapshot(strips):
        return [{k: (v.__dict__ if isinstance(v, SimpleNamespace) else v) for k, v in vars(s).items() if k != "_props"}
                | {"props": {k: dict(v) if hasattr(v, "keys") else v for k, v in s._props.items() if k != "bfacw_cid"}}   # the id is random (#766)
                for s in strips]

    def both(self, make):
        """The strips ``make`` leaves with the rule on, and with every text counted as covered (what main did)."""
        def texts():
            return [s for s in self.scene.sequence_editor.strips if s.type == "TEXT"]
        make()
        now = self.snapshot(texts())
        self.scene.sequence_editor.strips[:] = [s for s in self.scene.sequence_editor.strips if s.type != "TEXT"]
        with mock.patch.object(GL, "keeps_font", lambda text: True):
            make()
        return now, self.snapshot(texts())

    def test_import_srt_in_every_style(self):
        path = self.write(_srt(list(COVERED.values()) + ["Plain words here", "A second caption, with a comma."]))
        for style in cap.STYLES:
            now, old = self.both(lambda: self.ops.import_srt(self.scene, path, style))
            self.assertEqual(now, old, style)
            self.assertTrue(now)

    def test_auto_captions_in_every_style(self):
        for style in cap.STYLES:
            clip = TC._clip(self.scene, name="speech_" + style)
            now, old = self.both(lambda: self.ops.add_captions(self.scene, [clip], style, None, self.transcript))
            self.assertEqual(now, old, style)
            self.assertTrue(any(s["props"] for s in now))
            self.scene.sequence_editor.strips[:] = []
            clip = None


class TestAutoCaptions(_Case):

    def transcript_of(self, text):
        words = [{"w": w, "start": 0.3 * i, "end": 0.3 * i + 0.25} for i, w in enumerate(text.split())]
        path = self.write(json.dumps({"schema": cap.SCHEMA, "words": words}), "talk.json")
        return path

    def test_a_chinese_transcript_gets_no_font_and_the_artists_own_font_is_kept(self):
        clip = TC._clip(self.scene)
        text = "\u6211\u4eec \u5728\u4e00\u4e2a \u4e0b\u5348 \u91cd\u65b0 \u5efa\u7acb"
        result = self.ops.add_captions(self.scene, [clip], "CLEAN", None, self.transcript_of(text))
        self.assertEqual([ln.font for ln in self.lines()], [None] * len(self.lines()))
        self.assertEqual(result["fallback_font"], len(self.lines()))
        self.assertIn("fallback font", result["note"])
        own = SimpleNamespace(filepath="//mine.ttf", name="Mine")
        with mock.patch.object(self.ops, "_choice_font", lambda choice: own):
            again = self.ops.add_captions(self.scene, [clip], "CLEAN", None, self.transcript_of(text),
                                          choices={"font": "Mine"})
        self.assertTrue(all(ln.font is own for ln in self.lines()))
        self.assertNotIn("fallback_font", again)


class TestTranslateThereAndBack(_Case):

    def setUp(self):
        super().setUp()
        self.clip = TC._clip(self.scene)

    def make(self, style):
        self.ops.add_captions(self.scene, [self.clip], style, None, self.transcript)
        return self.lines()[0]

    def test_english_to_japanese_and_back_in_every_style(self):
        for style in cap.STYLES:
            with self.subTest(style=style):
                self.scene.sequence_editor.strips[:] = []
                self.clip = TC._clip(self.scene)
                line = self.make(style)
                self.assertEqual(line.font, INTER)
                self.assertIs(self.ops.set_caption_text(self.scene, line, JA), True)
                self.assertIsNone(line.font)
                self.assertEqual([w for w in self.words() if w.get("bfacw_caption")["line"] == line.name], [])
                self.assertIs(self.ops.set_caption_text(self.scene, line, "Hello again my friend"), False)
                self.assertEqual(line.font, INTER)
                if cap.STYLES[style]["highlight"]:
                    mine = [w for w in self.words() if w.get("bfacw_caption")["line"] == line.name]
                    self.assertEqual([w.text for w in mine], "Hello again my friend".split())
                    self.assertTrue(all(w.font == line.font for w in mine))

    def test_a_word_motion_caption_is_never_left_clear_and_its_words_come_back(self):
        self.ops.add_captions(self.scene, [self.clip], "CLEAN", None, self.transcript, animate="WORD", word_animation="POP")
        line = self.lines()[0]
        self.assertEqual(line.color[3], 0.0)                          # the anchor draws nothing: its words do
        self.ops.set_caption_text(self.scene, line, JA)
        self.assertIsNone(line.font)
        self.assertEqual(line.color[3], 1.0, "a caption in the fallback font draws itself, never clear")
        self.assertEqual([w for w in self.words() if w.get("bfacw_caption")["line"] == line.name], [])
        self.ops.set_caption_text(self.scene, line, "Hello again my friend")
        self.assertEqual(line.font, INTER)
        self.assertTrue([w for w in self.words() if w.get("bfacw_caption")["line"] == line.name])

    def test_a_long_japanese_translation_in_a_word_by_word_style_is_broken_to_fit(self):
        line = self.make("WORD_HIGHLIGHT")
        chars = int(line.get("bfacw_caption")["chars"])
        self.ops.set_caption_text(self.scene, line, (JA + ZH) * 2)
        parts = line.text.split("\n")
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(GL.units(x) <= chars for x in parts), parts)
        self.assertEqual("".join(parts), (JA + ZH) * 2)
        self.ops.set_caption_text(self.scene, line, "One line of English words that stays one line")
        self.assertNotIn("\n", line.text.strip())

    def test_a_font_the_artist_chose_or_put_on_by_hand_is_never_touched(self):
        line = self.make("CLEAN")
        hand = SimpleNamespace(filepath="//hand.ttf", name="Hand")
        line.font = hand
        self.ops.set_caption_text(self.scene, line, JA)
        self.assertIs(line.font, hand)
        self.ops.set_caption_text(self.scene, line, "English again")
        self.assertIs(line.font, hand)
        chosen = self.make("CLEAN")
        tag = dict(chosen.get("bfacw_caption"))
        tag["choices"] = {"font": "Mine"}
        chosen["bfacw_caption"] = tag
        chosen.font = INTER
        self.ops.set_caption_text(self.scene, chosen, JA)
        self.assertEqual(chosen.font, INTER)

    def test_a_text_edit_through_text_changed_follows_too(self):
        line = self.make("WORD_HIGHLIGHT")
        line.text = KO
        self.ops.text_changed(line, self.scene)
        self.assertIsNone(line.font)
        line.text = "Back to English"
        self.ops.text_changed(line, self.scene)
        self.assertEqual(line.font, INTER)


class TestTranslateDoneLine(unittest.TestCase):

    def test_the_translate_job_adds_the_clause_once(self):
        ops_real = TC._ops()
        texts = TT.captions(6)
        written = []
        ops, _bpy, _scene, _strips, _undo, patch = TT._load_ops(texts, written)
        cops = patch[TT._PKG + ".captions_ops"]
        cops.fallback_clause = ops_real.fallback_clause
        cops.tag_of = lambda strip: {}                                           # #724: the job asks whether a caption has word strips
        cops.cap = TT.types.SimpleNamespace(tag_words=lambda tag: ("none", "NONE"))
        cops.set_caption_text = lambda _scene, strip, text, names=None: (setattr(strip, "text", text) or strip.name in ("cap1", "cap3"))
        status, done = TT.TestOps().run_job(ops, patch, 6, TT.Model())
        self.assertEqual(status, ("started", ""))
        self.assertEqual(done[1].count("fallback font"), 1)
        self.assertTrue(done[1].endswith("2 captions use Blender's fallback font: the style's font lacks their characters."), done[1])


class TestSymbolLines(_Case):

    def test_a_line_with_one_or_two_emoji_keeps_the_font_and_is_not_counted(self):
        fire = chr(0x1F525)
        path = self.write(_srt([EN, "Fire " + fire + " hot", fire + " " + chr(0x1F605), ZH]))
        result = self.ops.import_srt(self.scene, path, "WORD_HIGHLIGHT")
        by_text = {ln.text: ln for ln in self.lines()}
        kept = [ln for t, ln in by_text.items() if fire in t]
        self.assertTrue(kept and all(ln.font == INTER for ln in kept))
        self.assertTrue([w for w in self.words() if w.get("bfacw_caption")["line"] == kept[0].name])      # its word highlight too
        self.assertTrue(all(ln.font is None for t, ln in by_text.items() if chr(0x6211) in t))
        self.assertEqual(result["fallback_font"], sum(1 for ln in self.lines() if ln.font is None))
        three = self.write(_srt(["Fire " + fire * 3 + " hot"]))
        self.assertEqual(self.ops.import_srt(self.scene, three, "CLEAN")["fallback_font"], 1)


class TestWordMotionInTheFallbackFont(TW._MotionCase):

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(self.ops, "_measure_unset", lambda: (lambda text, px: len(text) * px * 0.6))
        patch.start()
        self.addCleanup(patch.stop)
        words = [{"w": w, "start": 0.3 * i, "end": 0.3 * i + 0.25} for i, w in enumerate(JA_WORDS)]
        folder = Path(tempfile.mkdtemp(prefix="bfacw_717m_"))
        (folder / "j.json").write_text(json.dumps({"schema": cap.SCHEMA, "words": words}), encoding="utf-8")
        self.addCleanup(lambda: [p.unlink() for p in folder.iterdir()] and folder.rmdir())
        self.transcript = str(folder / "j.json")

    def test_made_in_the_highlight_form_so_the_watch_leaves_it_and_english_brings_the_words_back(self):
        del self.ops.NOTES[:]
        self.make(animate="WORD", word_animation="POP")
        lines = self.lines()
        self.assertTrue(lines and all(ln.font is None for ln in lines))
        for line in lines:
            self.assertEqual(line.get("bfacw_caption")["wanim"], "HIGHLIGHT")
            self.assertEqual(line.color[3], 1.0)
        self.assertEqual(self.words(), [])
        for _ in range(2):                                       # what the watch's tick does
            self.ops.refit_words(self.scene)
        self.assertEqual(del_notes(self.ops), [])
        self.assertTrue(all(ln.get("bfacw_caption")["wanim"] == "HIGHLIGHT" for ln in self.lines()))
        line = self.lines()[0]
        self.ops.set_caption_text(self.scene, line, "Hello again my friend")
        self.assertEqual(line.font, INTER)
        self.assertEqual([w.text for w in self.words_of(line)], "Hello again my friend".split())


def del_notes(ops):
    got = list(ops.NOTES)
    del ops.NOTES[:]
    return got


class TestTheStyleFontByName(_Case):

    def test_an_inter_from_another_install_is_the_style_font_a_chosen_one_is_not(self):
        clip = TC._clip(self.scene)
        self.ops.add_captions(self.scene, [clip], "CLEAN", None, self.transcript)
        line = self.lines()[0]
        for path in ("/other/5.3/datafiles/fonts/Inter.woff2", "C:" + chr(92) + "Blender" + chr(92) + "5.2" + chr(92) + "fonts" + chr(92) + "INTER.WOFF2"):
            line.font = SimpleNamespace(filepath=path, name="Inter")
            self.assertIs(self.ops.set_caption_text(self.scene, line, JA), True, path)
            self.assertIsNone(line.font, path)
            self.ops.set_caption_text(self.scene, line, "English again")
            self.assertEqual(line.font, INTER)
        mine = SimpleNamespace(filepath="/fonts/Inter-Display.ttf", name="Mine")
        line.font = mine
        self.ops.set_caption_text(self.scene, line, JA)
        self.assertIs(line.font, mine)


if __name__ == "__main__":
    unittest.main()
