# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for the three leftovers of #694 (found on a real 2-hour video), made-up data, a scripted model, no Blender:

A. The hook title of a short fits the frame: at most three lines, inside the width with a margin, at most a fifth of
   the height, shortened at a word with an ellipsis when it still does not fit (``short_plan.fit_hook``).
B. Make Chapters: Auto aims for a number that fits a description, one letter case for the whole list.
C. Find Highlights says why fewer picks came back, with numbers.

Run with::

    python -m unittest discover -s tests -p "test_leftovers_694.py" -v
"""

__all__ = ()

import importlib
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

import test_chapters_542 as T542
import test_highlights_613 as T613
import test_short_615 as T615
import test_wand_remove_silences as W

SP = W._import("short_plan")
CH = T542.CH
HL = T613.HL
AJ = T613.AJ

LONG14 = "We deleted the whole project and then rebuilt it in one single afternoon without any help"   # 15 words
FOURTEEN = "Why every beginner should stop using the default cube and start here instead today"          # 14 words


def widest(fit, res_x):
    return fit["width"] / res_x


class TestFitHook(unittest.TestCase):
    """Both frames, estimated widths and a measured font (here a stand-in with a different width per character)."""

    FRAMES = ((1080, 1920), (1920, 1080))

    def check_fits(self, fit, rx, ry):
        self.assertLessEqual(len(fit["lines"]), SP.HOOK_MAX_LINES)
        self.assertLessEqual(fit["width"], rx * (1 - 2 * SP.HOOK_MARGIN) + 1e-6)         # inside, with the margin
        self.assertLessEqual(fit["height"], ry * SP.HOOK_MAX_HEIGHT + 1e-6)              # a fifth of the height at most
        self.assertLessEqual(fit["size"], ry * SP.HOOK_MAX_SIZE + 1)
        self.assertEqual(fit["text"], "\n".join(fit["lines"]))

    def test_a_short_title_is_one_line_at_the_largest_size(self):
        for rx, ry in self.FRAMES:
            fit = SP.fit_hook("We deleted it", rx, ry)
            self.assertEqual(fit["lines"], ["We deleted it"])
            self.assertEqual(fit["size"], int(round(ry * SP.HOOK_MAX_SIZE)))
            self.assertFalse(fit["shortened"])
            self.check_fits(fit, rx, ry)

    def test_a_fourteen_word_title_is_three_lines_at_most_in_both_frames(self):
        for text in (FOURTEEN, LONG14):
            for rx, ry in self.FRAMES:
                fit = SP.fit_hook(text, rx, ry)
                self.check_fits(fit, rx, ry)
                self.assertTrue(fit["estimated"])
                self.assertEqual(" ".join(fit["lines"]).replace("...", ""), " ".join(fit["lines"]).replace("...", ""))
                if not fit["shortened"]:
                    self.assertEqual(" ".join(fit["lines"]), text)                       # nothing lost

    def test_the_old_look_was_six_lines_and_this_is_not(self):
        fit = SP.fit_hook(SP.hook_text({"hook": FOURTEEN + " " + FOURTEEN}), 1080, 1920)     # the 80 characters the cut allows
        self.assertLessEqual(len(fit["lines"]), 3)
        self.assertTrue(fit["shortened"] or len(fit["lines"]) <= 3)

    def test_a_title_that_needs_more_than_three_lines_is_shortened_at_a_word_with_an_ellipsis(self):
        text = " ".join(["constellation"] * 40)
        for rx, ry in self.FRAMES:
            fit = SP.fit_hook(text, rx, ry)
            self.assertTrue(fit["shortened"])
            self.assertTrue(fit["text"].endswith("..."))
            self.assertNotIn("....", fit["text"])
            kept = fit["text"].replace("\n", " ")[:-3].split()
            self.assertTrue(all(w == "constellation" for w in kept), kept)                # cut between words, not in one
            self.check_fits(fit, rx, ry)

    def test_one_very_long_word_is_cut_with_an_ellipsis_and_fits(self):
        word = "Pneumonoultramicroscopicsilicovolcanoconiosis" * 8
        for rx, ry in self.FRAMES:
            fit = SP.fit_hook(word, rx, ry)
            self.assertTrue(fit["shortened"])
            self.assertTrue(fit["text"].endswith("..."))
            self.assertTrue(word.startswith("".join(fit["lines"])[:-3]))
            self.assertGreater(len(fit["text"]), 3)
            self.check_fits(fit, rx, ry)

    def test_cjk_without_spaces_wraps_into_up_to_three_lines_and_is_not_shortened_when_it_fits(self):
        text = "我们在一个下午重新建立了整个项目然后又重新开始制作它"          # 25 wide characters, no spaces
        for rx, ry in self.FRAMES:
            fit = SP.fit_hook(text, rx, ry)
            self.assertFalse(fit["shortened"], (rx, ry))
            self.assertEqual("".join(fit["lines"]), text)
            self.assertLessEqual(len(fit["lines"]), 3)
            self.check_fits(fit, rx, ry)
        vertical = SP.fit_hook(text, 1080, 1920)
        self.assertGreater(len(vertical["lines"]), 1)                 # one line would not fit a 1080 wide frame at that size

    def test_cjk_that_needs_more_than_three_lines_is_shortened(self):
        fit = SP.fit_hook("我们在一个下午重新建立了整个项目" * 8, 1080, 1920)
        self.assertTrue(fit["shortened"])
        self.assertTrue(fit["text"].endswith("..."))
        self.check_fits(fit, 1080, 1920)

    def test_an_emoji_in_a_latin_title(self):
        fit = SP.fit_hook("We rebuilt it in one afternoon \U0001F525 and it worked", 1080, 1920)
        self.assertFalse(fit["shortened"])
        self.check_fits(fit, 1080, 1920)
        self.assertGreater(SP.estimate_width("\U0001F525", 100), SP.estimate_width("a", 100))       # an emoji is about an em
        self.assertEqual(SP.estimate_width("我", 100, bold=False), 100.0)
        self.assertAlmostEqual(SP.estimate_width("我", 100), 115.0)

    def test_the_estimate_does_not_shorten_the_example_title(self):
        title = "I'm using a trick I learned from Iris and Alan: having multiple fog boxes."
        for rx, ry in self.FRAMES:
            fit = SP.fit_hook(title, rx, ry)
            self.assertFalse(fit["shortened"], (rx, ry, fit["lines"]))
            self.assertEqual(" ".join(fit["lines"]), title)

    def test_the_lines_are_balanced_no_one_word_last_line(self):
        title = "I'm using a trick I learned from Iris and Alan: having multiple fog boxes."
        for rx, ry in self.FRAMES:
            fit = SP.fit_hook(title, rx, ry)
            if len(fit["lines"]) > 1:
                self.assertGreater(len(fit["lines"][-1].split()), 1, fit["lines"])
        fit = SP.fit_hook("aaa bbb ccc ddd eee fff", 1080, 1920, lambda t, px: len(t) * px * 0.55)
        self.assertEqual(len(fit["lines"]), 2)
        self.assertEqual(fit["lines"], ["aaa bbb ccc", "ddd eee fff"])

    def test_a_long_word_after_short_ones_is_cut_when_it_alone_is_too_wide(self):
        fit = SP.fit_hook("Look " + "x" * 200, 1080, 1920)
        self.assertTrue(fit["text"].endswith("..."))
        self.assertTrue(fit["text"].startswith("Look"))
        self.check_fits(fit, 1080, 1920)

    def test_a_measured_font_decides_not_the_estimate(self):
        def narrow(text, px):                       # a font half as wide as the estimate
            return len(text) * px * 0.28
        def wide(text, px):
            return len(text) * px * 0.9
        for rx, ry in self.FRAMES:
            a = SP.fit_hook(FOURTEEN, rx, ry, narrow)
            b = SP.fit_hook(FOURTEEN, rx, ry, wide)
            self.assertFalse(a["estimated"])
            self.assertGreaterEqual(a["size"], b["size"])
            self.assertLessEqual(len(a["lines"]), len(b["lines"]) + 3)
            for fit, measure in ((a, narrow), (b, wide)):
                self.check_fits(fit, rx, ry)
                self.assertAlmostEqual(fit["width"], max(measure(ln, fit["size"]) for ln in fit["lines"]))

    def test_the_largest_size_that_fits_is_chosen(self):
        fit = SP.fit_hook(FOURTEEN, 1080, 1920)
        if fit["size"] > round(1920 * SP.HOOK_MIN_SIZE):
            bigger = SP.fit_hook(FOURTEEN, 1080, 1920, lambda t, px: SP.estimate_width(t, px * 1.0) * 1.0)
            self.assertEqual(bigger["size"], fit["size"])

    def test_empty_and_blank(self):
        for text in ("", "   ", None):
            fit = SP.fit_hook(text, 1080, 1920)
            self.assertEqual(fit["lines"], [])
            self.assertEqual(fit["text"], "")

    def test_white_space_is_one_space(self):
        self.assertEqual(SP.fit_hook("a\n  b\tc", 1080, 1920)["lines"], ["a b c"])

    def test_the_estimate_is_wider_than_inters_average(self):
        self.assertAlmostEqual(SP.estimate_width("abcd", 100, bold=False), 4 * 100 * 0.56)
        self.assertGreater(SP.estimate_width("abcd", 100, bold=True), SP.estimate_width("abcd", 100, bold=False))


class TestFontCoverage(unittest.TestCase):

    def test_what_inter_surely_covers(self):
        for text in ("Plain English: it's 5 o'clock!", "Configurar la iluminaci\u00f3n", "\u00dcber den Wolken", "Za\u017c\u00f3\u0142\u0107",
                     "\u0395\u03bb\u03bb\u03b7\u03bd\u03b9\u03ba\u03ac", "\u041f\u0440\u0438\u0432\u0435\u0442", "\u201cQuoted\u201d \u2014 and\u2026", "  "):
            self.assertTrue(SP.font_covers(text), text)

    def test_what_it_may_not(self):
        for text in ("\u6211\u4eec", "x \U0001F525", "\u0645\u0631\u062d\u0628\u0627", "\u05e9\u05dc\u05d5\u05dd", "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35", "\u65e5\u672c\u8a9e", "a \u2192 b", "\u2605"):
            self.assertFalse(SP.font_covers(text), text)


class TestAutoCount(unittest.TestCase):

    def test_the_number_follows_the_length(self):
        self.assertEqual(CH.auto_count(10 * 60), 0)            # short: the model decides
        self.assertEqual(CH.auto_count(18 * 60), 0)            # an 18 to 39 minute edit is as it was on main
        self.assertEqual(CH.auto_count(39 * 60), 0)
        self.assertEqual(CH.auto_count(40 * 60), 5)
        self.assertEqual(CH.auto_count(60 * 60), 8)            # one every 8 minutes
        self.assertEqual(CH.auto_count(120 * 60), 15)
        self.assertEqual(CH.auto_count(300 * 60), 20)          # never more than 20
        self.assertEqual(CH.auto_count(0), 0)
        self.assertEqual(CH.auto_count(-5), 0)

    def test_between_six_and_ten_minutes_a_chapter(self):
        for minutes in range(40, 400):
            n = CH.auto_count(minutes * 60)
            self.assertTrue(5 <= n <= 20)
            if n not in (5, 20):
                self.assertTrue(6 <= minutes / n <= 10, (minutes, n))

    def test_the_length_is_the_longer_of_the_range_and_the_speech(self):
        rows = T542.sentences(120, seconds=60.0)               # 2 hours of speech
        self.assertEqual(CH.span_seconds(rows, 1, 251, 25.0), (rows[-1]["end"] - rows[0]["start"]) / 25.0)
        self.assertEqual(CH.auto_count(CH.span_seconds(rows, 1, 251, 25.0)), 15)
        self.assertEqual(CH.span_seconds(rows, 1, 1 + 20000 * 25, 25.0), 20000.0)     # the range is longer
        self.assertEqual(CH.span_seconds([], 1, 251, 25.0), 10.0)


def rows_of(n, gap_s=100.0):
    """*n* sentences every *gap_s* seconds (so each is a chapter candidate), at 25 fps."""
    rows = T542.sentences(n, seconds=gap_s)
    return rows


class TestSettleKeep(unittest.TestCase):

    def chapters(self, n):
        rows = rows_of(n)
        by = T542.by_n(rows)
        found = [{"sentence": r["n"], "title": "T{:d}".format(r["n"]), "frame": r["start"]} for r in rows]
        return rows, by, found

    def test_keep_drops_the_closest_down_to_the_number(self):
        rows, by, found = self.chapters(67)
        end = rows[-1]["end"]
        out = CH.settle(found, by, 1, 1, end, T542.FPS, 10.0, 0, {}, keep=15)
        self.assertEqual(len(out), 15)
        self.assertEqual(out[0]["frame"], 1)

    def test_an_explicit_count_is_as_before(self):
        rows, by, found = self.chapters(67)
        end = rows[-1]["end"]
        a = CH.settle(found, by, 1, 1, end, T542.FPS, 10.0, 6, {})
        self.assertEqual(len(a), 9)                            # one and a half times 6
        b = CH.settle(found, by, 1, 1, end, T542.FPS, 10.0, 0, {})
        self.assertEqual(len(b), 67)                           # no number: nothing dropped by settle itself

    def test_whole_run_two_hours_auto(self):
        rows = T542.sentences(120, seconds=60.0)               # 2 hours
        model = T542.Scripted(lambda nums, k: [{"sentence": n, "title": "Chapter {:d} here".format(n)} for n in nums[::2]])
        out = CH.find_chapters(rows, T542.FPS, 1, 1 + 7200 * 25, model, context=200000)
        self.assertEqual(out["report"]["auto_target"], 15)
        self.assertEqual(out["report"]["kept"], len(out["chapters"]))
        self.assertLessEqual(len(out["chapters"]), 15)
        found = out["report"]["found"]
        self.assertGreater(found, 15)
        self.assertEqual(found, 15 + out["report"]["capped"])
        self.assertIn("Auto: {:d} found, 15 kept".format(found), " ".join(out["report"]["messages"]))

    def test_end_frame_250_does_not_switch_auto_off(self):
        rows = T542.sentences(120, seconds=60.0)
        model = T542.Scripted(lambda nums, k: [{"sentence": n, "title": "Chapter {:d} here".format(n)} for n in nums[::2]])
        out = CH.find_chapters(rows, T542.FPS, 1, 251, model, context=200000)
        self.assertEqual(out["report"]["auto_target"], 15)
        self.assertLessEqual(len(out["chapters"]), 15)

    def test_the_model_is_told_the_auto_target_and_an_explicit_count_is_as_before(self):
        rows = T542.sentences(120, seconds=60.0)
        model = T542.Scripted(lambda nums, k: [{"sentence": 1, "title": "A"}])
        CH.find_chapters(rows, T542.FPS, 1, 1 + 7200 * 25, model, context=200000)
        self.assertIn("Give about", model.requests[0]["system"])
        model2 = T542.Scripted(lambda nums, k: [{"sentence": 1, "title": "A"}])
        CH.find_chapters(rows, T542.FPS, 1, 1 + 7200 * 25, model2, count=6, context=200000)
        self.assertIn("Give about", model2.requests[0]["system"])
        short = T542.Scripted(lambda nums, k: [{"sentence": 1, "title": "A"}])
        CH.find_chapters(T542.sentences(60), T542.FPS, 1, 1 + 720 * 25, short)              # 12 minutes
        self.assertNotIn("Give about", short.requests[0]["system"])

    def test_the_prompt_asks_for_sentence_case(self):
        self.assertIn("sentence case", CH._PROMPT)

    def test_explicit_count_is_not_auto(self):
        rows = T542.sentences(120, seconds=60.0)
        model = T542.Scripted(lambda nums, k: [{"sentence": n, "title": "Chapter {:d} here".format(n)} for n in nums[::2]])
        out = CH.find_chapters(rows, T542.FPS, 1, 1 + 7200 * 25, model, count=40, context=200000)
        self.assertEqual(out["report"]["auto_target"], 0)
        self.assertGreaterEqual(len(out["chapters"]), 60)      # at most 60 = 1.5 x 40: Auto's 15 does not apply
        self.assertFalse(any("Auto:" in m for m in out["report"]["messages"]))

    def test_a_mid_length_edit_is_as_on_main(self):
        rows = T542.sentences(150, seconds=12.0)               # 30 minutes
        model = T542.Scripted(lambda nums, k: [{"sentence": n, "title": "Topic {:d} here".format(n)} for n in range(1, 150, 6)])
        out = CH.find_chapters(rows, T542.FPS, 1, 1 + 1800 * 25, model)
        self.assertEqual(out["report"]["auto_target"], 0)
        self.assertEqual(out["report"]["capped"], 0)

    def test_a_short_edit_keeps_what_the_model_found(self):
        rows = T542.sentences(40, seconds=12.0)
        model = T542.Scripted(lambda nums, k: [{"sentence": n, "title": "Topic {:d}".format(n)} for n in (1, 10, 20, 30)])
        out = CH.find_chapters(rows, T542.FPS, 1, 1 + 480 * 25, model)
        self.assertEqual(out["report"]["auto_target"], 0)
        self.assertEqual(len(out["chapters"]), 4)


def evidence(*texts):
    return CH.lowerable_words(texts)


def titled(title, *texts):
    return CH.sentence_case(title, evidence(*texts))


class TestSentenceCase(unittest.TestCase):
    """Titles are lowered only where the transcript shows the word in small letters and never capitalised inside a sentence."""

    def test_the_two_titles_of_the_long_video(self):
        sents = [{"text": "Now we are fixing lighting issues in the scene."}, {"text": "Then adjusting prop offsets."}]
        got = CH.sentence_case_titles([{"title": "Fixing Lighting Issues"}, {"title": "Adjusting prop offsets"}], sents)
        self.assertEqual([c["title"] for c in got], ["Fixing lighting issues", "Adjusting prop offsets"])

    def test_names_are_left(self):
        t = "We met Iris and Alan at the studio. Iris likes it."
        self.assertEqual(titled("Meet Iris And Alan", t), "Meet Iris and Alan")        # "and" is a common word, "Iris" and "Alan" are not lowered

    def test_a_word_not_in_the_transcript_is_left(self):
        self.assertEqual(titled("Rendering In Cycles", "Rendering in Cycles is fast. Cycles is good."), "Rendering in Cycles")
        self.assertEqual(titled("Rendering In Cycles", "Nothing about it."), "Rendering In Cycles")

    def test_spring_lowercase_in_the_transcript_or_absent(self):
        t = "The making of the film took until spring."
        self.assertEqual(titled("The Making Of Spring", t), "The making of spring")
        self.assertEqual(titled("The Making Of Spring", "The making of the film took long."), "The making of Spring")

    def test_german_nouns_stay_capitalised(self):
        t = ["Wir pr\u00fcfen die Beleuchtung. Dann stellen wir das Licht richtig ein.",
             "Die Schatten und die Farben m\u00fcssen stimmen. Wir m\u00fcssen alles einstellen.",
             "Eine gute Kamera ist wichtig. Wir nutzen die Kamera und das Stativ."]
        cases = {"Die Beleuchtung Richtig Einstellen": "Die Beleuchtung richtig einstellen",
                 "Das Licht Und Die Schatten": "Das Licht und die Schatten",
                 "Eine Gute Kamera": "Eine gute Kamera",
                 "Wir Nutzen Das Stativ": "Wir nutzen das Stativ"}
        for title, want in cases.items():
            self.assertEqual(titled(title, *t), want)

    def test_wrapping_up_list(self):
        t = ["We are wrapping up now.", "Setting up the rig takes a minute."]
        got = CH.sentence_case_titles([{"title": "Wrapping Up"}, {"title": "Setting up the rig"}], [{"text": x} for x in t])
        self.assertEqual([c["title"] for c in got], ["Wrapping up", "Setting up the rig"])

    def test_spanish(self):
        t = "Vamos a configurar la iluminaci\u00f3n de la escena."
        self.assertEqual(titled("Configurar La Iluminaci\u00f3n", t), "Configurar la iluminaci\u00f3n")

    def test_all_lowercase_input_only_gets_its_first_letter(self):
        self.assertEqual(titled("adjusting prop offsets", "adjusting prop offsets"), "Adjusting prop offsets")
        self.assertEqual(CH.sentence_case("adjusting prop offsets"), "Adjusting prop offsets")

    def test_acronyms_inner_capitals_and_digits_are_left(self):
        t = "setting up hdri lighting for the iphone camera in 4k with the rig"
        self.assertEqual(titled("Setting Up HDRI Lighting", t), "Setting up HDRI lighting")
        self.assertEqual(titled("Photos From The iPhone Camera", t), "Photos From the iPhone camera")   # "from" is not in this transcript
        self.assertEqual(titled("Rendering At 4K With Cycles", t + " Cycles"), "Rendering At 4K with Cycles")
        self.assertEqual(titled("iPhone tricks", t), "iPhone tricks")
        self.assertEqual(titled("HDRI basics", t), "HDRI basics")

    def test_the_word_after_a_colon_is_left(self):
        t = "the rig and the camera"
        self.assertEqual(titled("Part 2: The Rig", t), "Part 2: The rig")           # "The" follows the colon, "Rig" is a common word
        self.assertEqual(titled("Part 2: The Rig", "the camera"), "Part 2: The Rig")

    def test_a_word_capitalised_inside_a_sentence_is_never_lowered(self):
        t = "We like the Lights here. Then the lights go out."
        self.assertEqual(titled("Adding Lights", t), "Adding Lights")

    def test_other_scripts_and_blank(self):
        self.assertEqual(titled("\u65e5\u672c\u8a9e\u306e\u30bf\u30a4\u30c8\u30eb", "\u65e5\u672c\u8a9e"), "\u65e5\u672c\u8a9e\u306e\u30bf\u30a4\u30c8\u30eb")
        self.assertEqual(CH.sentence_case("  "), "  ")
        self.assertEqual(CH.sentence_case(""), "")

    def test_the_chapters_are_copied_with_their_other_fields(self):
        src = [{"sentence": 4, "title": "Fixing Lighting Issues", "frame": 99}]
        got = CH.sentence_case_titles(src, [{"text": "fixing lighting issues"}])
        self.assertEqual(got, [{"sentence": 4, "title": "Fixing lighting issues", "frame": 99}])
        self.assertEqual(src[0]["title"], "Fixing Lighting Issues")

    def test_a_list_can_stay_mixed(self):
        got = CH.sentence_case_titles([{"title": "Fixing Lighting Issues"}, {"title": "Adjusting Cycles Settings"}],
                                      [{"text": "fixing lighting issues"}, {"text": "adjusting cycles settings in Cycles"}])
        self.assertEqual([c["title"] for c in got], ["Fixing lighting issues", "Adjusting Cycles settings"])

    def test_the_run_applies_it(self):
        rows = T542.sentences(40, seconds=12.0)
        for r in rows:
            r["text"] = "We are fixing lighting issues and adjusting prop offsets."
        model = T542.Scripted(lambda nums, k: [{"sentence": 1, "title": "Introduction"}, {"sentence": 15, "title": "Fixing Lighting Issues"},
                                               {"sentence": 30, "title": "Adjusting prop offsets"}])
        out = CH.find_chapters(rows, T542.FPS, 1, 1 + 480 * 25, model)
        self.assertEqual([c["title"] for c in out["chapters"]], ["Introduction", "Fixing lighting issues", "Adjusting prop offsets"])


class _Strips(list):
    def new_effect(self, name, kind, channel, frame, length=1):
        strip = SimpleNamespace(name=name, type=kind, channel=channel, select=True, frame=frame, length=length)
        self.append(strip)
        return strip


def _caption(name, font, bold=False, **kw):
    return SimpleNamespace(name=name, type="TEXT", channel=5, font=font, use_bold=bold, use_italic=False, use_outline=True,
                           outline_width=0.07, use_shadow=True, shadow_offset=0.03, use_box=False, **kw)


class TestHookStrip(unittest.TestCase):
    """highlight_short._hook with stand-in strips: what it copies from the captions and when it sets no font."""

    def setUp(self):
        self.pkg, self.stubs = T615.TestBuildFailureRemovesTheCopy._module([])
        self.inter = SimpleNamespace(filepath="<builtin>", name="Inter")
        self.georgia = SimpleNamespace(filepath="F:/fonts/georgia.ttf", name="Georgia")
        self.missing = SimpleNamespace(filepath="F:/fonts/not_there_at_all.ttf", name="Gone")
        self.captions = []
        self.stubs[self.pkg + ".captions_ops"] = SimpleNamespace(
            caption_lines=lambda scene: list(self.captions), _measure=lambda font: None, _font=lambda: self.inter)
        self.stubs["bpy"].path = SimpleNamespace(abspath=lambda p: p)

    def run_hook(self, text, captions=None, with_captions=True, exclude=frozenset(), rx=1080, ry=1920, files=()):
        self.captions = list(captions or [])
        with mock.patch.dict(sys.modules, self.stubs):
            sys.modules.pop(self.pkg + ".highlight_short", None)
            hs = importlib.import_module(self.pkg + ".highlight_short")
            short = SimpleNamespace(render=SimpleNamespace(fps=24, fps_base=1.0, resolution_x=rx, resolution_y=ry),
                                    sequence_editor=SimpleNamespace(strips=_Strips([SimpleNamespace(channel=1)])))
            with mock.patch.object(hs.os.path, "isfile", lambda p: p in files):
                line = hs._hook(short, {"hook": text}, 1, 100, with_captions, exclude)
            sys.modules.pop(self.pkg + ".highlight_short", None)
        return line, short.sequence_editor.strips[-1]

    def test_it_copies_the_captions_font_and_look(self):
        line, strip = self.run_hook("We deleted it", [_caption("c1", self.georgia)], files=("F:/fonts/georgia.ttf",))
        self.assertIs(strip.font, self.georgia)
        self.assertFalse(strip.use_bold)                           # the caption's, not the title's own
        self.assertTrue(strip.use_shadow)
        self.assertEqual(strip.outline_width, 0.07)
        self.assertEqual(strip.wrap_width, 1.0)
        self.assertIn("in the font of the captions", line)

    def test_without_captions_it_is_the_bundled_font_and_the_old_look(self):
        line, strip = self.run_hook("We deleted it")
        self.assertIs(strip.font, self.inter)
        self.assertTrue(strip.use_bold)
        self.assertEqual(strip.outline_width, 0.12)
        self.assertIn("bundled font", line)
        line, strip = self.run_hook("We deleted it", [_caption("c1", self.georgia)], with_captions=False)
        self.assertIs(strip.font, self.inter)

    def test_a_caption_that_was_there_before_is_not_the_shorts(self):
        line, strip = self.run_hook("We deleted it", [_caption("old", self.georgia)], exclude=frozenset({"old"}),
                                    files=("F:/fonts/georgia.ttf",))
        self.assertIs(strip.font, self.inter)
        self.assertNotIn("font of the captions", line)

    def test_a_missing_caption_font_is_not_claimed(self):
        line, strip = self.run_hook("We deleted it", [_caption("c1", self.missing)])
        self.assertIs(strip.font, self.inter)
        self.assertNotIn("font of the captions", line)

    def test_a_cjk_title_gets_no_explicit_font_and_up_to_three_lines(self):
        text = "我们在一个下午重新建立了整个项目然后又重新开始"
        line, strip = self.run_hook(text, [_caption("c1", self.georgia)], files=("F:/fonts/georgia.ttf",))
        self.assertFalse(hasattr(strip, "font"))
        self.assertLessEqual(len(strip.text.split("\n")), 3)
        self.assertEqual(strip.text.replace("\n", ""), text)
        self.assertIn("no explicit font", line)
        self.assertNotIn("shortened", line)

    def test_an_emoji_in_a_latin_title_gets_no_explicit_font(self):
        line, strip = self.run_hook("We did it 🔥 today")
        self.assertFalse(hasattr(strip, "font"))

    def test_the_title_fits_and_is_on_its_own_channel(self):
        _line, strip = self.run_hook("I'm using a trick I learned from Iris and Alan: having multiple fog boxes.")
        self.assertLessEqual(len(strip.text.split("\n")), 3)
        self.assertEqual(strip.channel, 2)


class TestAutoText(unittest.TestCase):

    def setUp(self):
        self.bpy, self.ops = T542._load_ops()

    def scene(self, end, strip_ends=()):
        sc = T542._Scene()
        sc.frame_start, sc.frame_end = 1, end
        sc.sequence_editor = SimpleNamespace(meta_stack=[], strips=[
            SimpleNamespace(type="SOUND", mute=False, frame_final_end=e) for e in strip_ends])
        return sc

    def test_a_short_edit_says_the_model_decides(self):
        text = self.ops._auto_text(self.scene(250 * 4))
        self.assertIn("the model decides", text)
        self.assertIn("40 minutes", text)

    def test_a_two_hour_edit_says_fifteen(self):
        text = self.ops._auto_text(self.scene(7200 * 25))
        self.assertIn("about 15 chapters", text)
        self.assertIn("2:00:00", text)

    def test_end_frame_250_after_add_movie_uses_the_strip(self):
        text = self.ops._auto_text(self.scene(250, strip_ends=(7200 * 25 + 1,)))
        self.assertIn("about 15 chapters", text)


class TestWhyFewer(unittest.TestCase):

    def test_nothing_to_say_when_enough_came_back(self):
        self.assertEqual(HL.shortfall_text({"picks": 8}, 8), "")
        self.assertEqual(HL.shortfall_text({"picks": 9}, 8), "")

    def test_the_example_with_numbers(self):
        report = {"picks": 6, "max_seconds": 60.0, "min_seconds": 15.0, "rejected": {"too_long": 3}}
        self.assertEqual(HL.shortfall_text(report, 8), "6 of 8 picks: 3 candidates were longer than the 60 s limit.")

    def test_every_reason_is_counted(self):
        report = {"picks": 4, "raw": 12, "max_seconds": 30.0, "min_seconds": 15.0, "windows": 5, "windows_failed": 1, "merged": 2,
                  "overlapped": 1, "rejected": {"too_long": 1, "too_short": 2, "no_such_sentence": 1, "backwards": 1}}
        text = HL.shortfall_text(report, 8)
        for part in ("4 of 8 picks:", "1 candidate was longer than the 30 s limit", "2 candidates were shorter than the 15 s minimum",
                     "2 candidates named sentences that do not exist", "2 candidates were the same piece as another (merged)",
                     "1 candidate overlapped a better pick"):
            self.assertIn(part, text)
        self.assertNotIn("could not be read", text)                 # a failed part is said once, by the run's own message
        self.assertNotIn("named only", text)                        # 4 + 7 explained is 11, not below 8

    def test_the_main_cause_is_said_when_the_counts_do_not_add_up(self):
        report = {"picks": 3, "raw": 4, "max_seconds": 30.0, "rejected": {"too_long": 1}}
        text = HL.shortfall_text(report, 8)
        self.assertEqual(text, "3 of 8 picks: 1 candidate was longer than the 30 s limit, the model named only 4 candidates in all.")

    def test_no_refusals_says_the_model_named_few(self):
        text = HL.shortfall_text({"picks": 2, "raw": 2, "rejected": {}}, 5)
        self.assertEqual(text, "2 of 5 picks: the model named only 2 candidates in all.")

    def test_the_numbers_add_up_in_every_branch(self):
        import itertools
        for picks, long_, short_, bad, merged, overlap in itertools.product((0, 3), (0, 2), (0, 1), (0, 1), (0, 2), (0, 1)):
            raw = picks + long_ + short_ + bad + merged + overlap + 1
            report = {"picks": picks, "raw": raw, "max_seconds": 60.0, "min_seconds": 15.0, "merged": merged, "overlapped": overlap,
                      "rejected": {k: v for k, v in (("too_long", long_), ("too_short", short_), ("backwards", bad)) if v}}
            text = HL.shortfall_text(report, 8)
            self.assertTrue(text.startswith("{:d} of 8 picks: ".format(picks)), text)
            said = {"longer": long_, "shorter": short_, "named sentences": bad, "merged": merged, "overlapped": overlap}
            for key, n in said.items():
                self.assertEqual(key in text, bool(n), (key, text))
            if picks + long_ + short_ + bad + merged + overlap < 8:
                self.assertIn("the model named only {:d} candidate".format(raw), text)

    def run_find(self, count, answers, sentences=30):
        ss = T613.simple_sentences(sentences)

        def transport(url, messages, tools, key, model, **kw):
            if messages[1]["content"].startswith("Transcript part:"):
                return T613.reply({"candidates": answers})
            letters = [line[5] for line in messages[1]["content"].splitlines() if line.startswith("Clip ")]
            return T613.reply({"picks": [{"id": c, "scores": {"hook": 2, "alone": 2, "complete": 2, "one_idea": 2, "energy": 2, "tease": 2}}
                                         for c in letters], "kind": "podcast"})
        ask = AJ.make_asker(("http://127.0.0.1:1/v1/chat/completions", "", ""), transport)
        return HL.find_highlights(ss, T613.FPS, ask, count=count, max_seconds=30.0)

    def test_the_run_says_why_with_the_numbers(self):
        # sentences of 5 s: 3 of them are 15 s (fits 15..30); 20 sentences are 119 s (too long, over 1.25 x 30)
        answers = [{"first": 1, "last": 4, "label": "a"}, {"first": 8, "last": 11, "label": "b"},
                   {"first": 1, "last": 20, "label": "c"}, {"first": 2, "last": 25, "label": "d"}]
        out = self.run_find(8, answers)
        report = out["report"]
        self.assertEqual(report["rejected"]["too_long"], 2)
        self.assertLess(report["picks"], 8)
        text = " ".join(report["messages"])
        self.assertIn("{:d} of 8 picks:".format(report["picks"]), text)
        self.assertIn("2 candidates were longer than the 30 s limit", text)

    def test_a_failed_part_is_said_once_in_one_done_message(self):
        ss = T613.simple_sentences(30)

        def transport(url, messages, tools, key, model, **kw):
            return {"choices": [{"message": {"content": "not json"}}]}
        ask = AJ.make_asker(("http://127.0.0.1:1/v1/chat/completions", "", ""), transport)
        out = HL.find_highlights(ss, T613.FPS, ask, count=5)
        text = " ".join(out["report"]["messages"])
        self.assertLessEqual(text.count("could not be read"), 1)

    def test_no_message_when_the_number_was_reached(self):
        answers = [{"first": 1, "last": 4, "label": "a"}, {"first": 8, "last": 11, "label": "b"}]
        out = self.run_find(2, answers)
        self.assertEqual(out["report"]["picks"], 2)
        self.assertFalse(any(" picks:" in m for m in out["report"]["messages"]))

    def test_overlap_is_counted(self):
        answers = [{"first": 1, "last": 4, "label": "a"}, {"first": 3, "last": 6, "label": "b"}]
        out = self.run_find(5, answers)
        r = out["report"]
        self.assertEqual(r["picks"] + r["overlapped"] + r["merged"] + sum(r["rejected"].values()), r["raw"])
        self.assertIn("of 5 picks:", " ".join(r["messages"]))


class TestAskForMore(unittest.TestCase):

    def test_three_unless_the_wanted_number_needs_more(self):
        self.assertEqual(HL.candidates_per_window(5, 4), 3)
        self.assertEqual(HL.candidates_per_window(8, 4), 4)           # the long test: 8 asked, 4 parts
        self.assertEqual(HL.candidates_per_window(10, 1), HL.MAX_CANDIDATES_CAP)
        self.assertEqual(HL.candidates_per_window(3, 1), HL.MAX_CANDIDATES_CAP)
        self.assertEqual(HL.candidates_per_window(1, 9), 3)

    def test_the_prompt_and_the_answer_room_follow(self):
        chapter = HL.load_chapter()
        three = HL._find_messages(chapter, T613.simple_sentences(5), 60, 15, 3)[0]["content"]
        five = HL._find_messages(chapter, T613.simple_sentences(5), 60, 15, 5)[0]["content"]
        self.assertIn("up to three stretches", three)
        self.assertIn("up to five stretches", five)
        self.assertNotIn("{max_candidates}", five)

    def test_the_request_asks_for_the_number_and_more_room(self):
        seen = []

        def transport(url, messages, tools, key, model, **kw):
            seen.append((messages[0]["content"], kw))
            return T613.reply({"candidates": []})
        ask = AJ.make_asker(("http://127.0.0.1:1/v1/chat/completions", "", ""), transport)
        HL.find_highlights(T613.simple_sentences(30), T613.FPS, ask, count=8)
        self.assertIn("up to six stretches", seen[0][0])


if __name__ == "__main__":
    unittest.main()
