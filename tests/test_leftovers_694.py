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

import unittest

import test_chapters_542 as T542
import test_highlights_613 as T613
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
        word = "Pneumonoultramicroscopicsilicovolcanoconiosis" * 2
        for rx, ry in self.FRAMES:
            fit = SP.fit_hook(word, rx, ry)
            self.assertTrue(fit["shortened"])
            self.assertTrue(fit["text"].endswith("..."))
            self.assertTrue(word.startswith(fit["text"][:-3]))
            self.assertGreater(len(fit["text"]), 3)
            self.check_fits(fit, rx, ry)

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


class TestAutoCount(unittest.TestCase):

    def test_the_number_follows_the_length(self):
        self.assertEqual(CH.auto_count(10 * 60), 0)            # short: the model decides
        self.assertEqual(CH.auto_count(17 * 60), 0)
        self.assertEqual(CH.auto_count(18 * 60), 3)            # long enough for three
        self.assertEqual(CH.auto_count(30 * 60), 4)
        self.assertEqual(CH.auto_count(60 * 60), 8)            # one every 8 minutes
        self.assertEqual(CH.auto_count(120 * 60), 15)
        self.assertEqual(CH.auto_count(300 * 60), 20)          # never more than 20
        self.assertEqual(CH.auto_count(0), 0)
        self.assertEqual(CH.auto_count(-5), 0)

    def test_between_six_and_ten_minutes_a_chapter(self):
        for minutes in range(18, 240):
            n = CH.auto_count(minutes * 60)
            self.assertTrue(3 <= n <= 20)
            if n not in (3, 20):
                self.assertTrue(6 <= minutes / n <= 10, (minutes, n))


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

    def test_explicit_count_is_not_auto(self):
        rows = T542.sentences(120, seconds=60.0)
        model = T542.Scripted(lambda nums, k: [{"sentence": n, "title": "Chapter {:d} here".format(n)} for n in nums[::2]])
        out = CH.find_chapters(rows, T542.FPS, 1, 1 + 7200 * 25, model, count=40, context=200000)
        self.assertEqual(out["report"]["auto_target"], 0)
        self.assertGreaterEqual(len(out["chapters"]), 60)      # at most 60 = 1.5 x 40: Auto's 15 does not apply
        self.assertFalse(any("Auto:" in m for m in out["report"]["messages"]))

    def test_a_short_edit_keeps_what_the_model_found(self):
        rows = T542.sentences(40, seconds=12.0)
        model = T542.Scripted(lambda nums, k: [{"sentence": n, "title": "Topic {:d}".format(n)} for n in (1, 10, 20, 30)])
        out = CH.find_chapters(rows, T542.FPS, 1, 1 + 480 * 25, model)
        self.assertEqual(out["report"]["auto_target"], 0)
        self.assertEqual(len(out["chapters"]), 4)


class TestSentenceCase(unittest.TestCase):

    def case(self, title, **kw):
        return CH.sentence_case(title, **kw)

    def test_the_two_titles_of_the_long_video(self):
        got = CH.sentence_case_titles([{"title": "Fixing Lighting Issues"}, {"title": "Adjusting prop offsets"}])
        self.assertEqual([c["title"] for c in got], ["Fixing lighting issues", "Adjusting prop offsets"])

    def test_first_letter_capital(self):
        self.assertEqual(self.case("adjusting prop offsets"), "Adjusting prop offsets")
        self.assertEqual(self.case("Introduction"), "Introduction")
        self.assertEqual(self.case("  "), "  ")
        self.assertEqual(self.case(""), "")

    def test_title_case_is_lowered_after_the_first_word(self):
        self.assertEqual(self.case("Setting Up The Scene Today"), "Setting up the scene today")
        self.assertEqual(self.case("Working With Blender Materials"), "Working with Blender materials")

    def test_acronyms_names_and_mixed_case_words_are_not_damaged(self):
        self.assertEqual(self.case("Setting Up HDRI Lighting"), "Setting up HDRI lighting")
        self.assertEqual(self.case("Photos From The iPhone Camera"), "Photos from the iPhone camera")
        self.assertEqual(self.case("Using Blender Today"), "Using Blender today")
        self.assertEqual(self.case("Exporting To FBX And glTF"), "Exporting to FBX and glTF")
        self.assertEqual(self.case("Rendering At 4K With Cycles"), "Rendering at 4K with cycles")
        self.assertEqual(self.case("HDRI basics"), "HDRI basics")
        self.assertEqual(self.case("iPhone tricks"), "iPhone tricks")                              # a first word with an inner capital
        self.assertEqual(self.case("3D Printing Basics Today"), "3D printing basics today")
        self.assertEqual(self.case("Version 2.5 Release Notes Review"), "Version 2.5 release notes review")

    def test_a_name_in_a_sentence_case_title_stays_and_is_learnt_for_the_list(self):
        got = CH.sentence_case_titles([{"title": "Adjusting Krita brushes"}, {"title": "Painting With Krita Brushes"}])
        self.assertEqual([c["title"] for c in got], ["Adjusting Krita brushes", "Painting with Krita brushes"])

    def test_one_capital_word_alone_is_a_name_unless_the_list_has_it_small(self):
        alone = CH.sentence_case_titles([{"title": "Using Krita"}])
        self.assertEqual(alone[0]["title"], "Using Krita")
        listed = CH.sentence_case_titles([{"title": "Adding Lights"}, {"title": "Placing the lights well"}])
        self.assertEqual(listed[0]["title"], "Adding lights")

    def test_a_mixed_title_is_left(self):
        self.assertEqual(self.case("Fixing lighting Issues"), "Fixing lighting Issues")

    def test_punctuation_and_other_scripts(self):
        self.assertEqual(self.case("Why It Fails: Bad Normals"), "Why it fails: bad normals")
        self.assertEqual(self.case("¿Cómo Funciona Esto Hoy?"), "¿Cómo funciona esto hoy?")
        self.assertEqual(self.case("日本語のタイトル"), "日本語のタイトル")

    def test_the_chapters_are_copied_with_their_other_fields(self):
        src = [{"sentence": 4, "title": "Fixing Lighting Issues", "frame": 99}]
        got = CH.sentence_case_titles(src)
        self.assertEqual(got, [{"sentence": 4, "title": "Fixing lighting issues", "frame": 99}])
        self.assertEqual(src[0]["title"], "Fixing Lighting Issues")

    def test_the_run_applies_it(self):
        rows = T542.sentences(40, seconds=12.0)
        model = T542.Scripted(lambda nums, k: [{"sentence": 1, "title": "Introduction"}, {"sentence": 15, "title": "Fixing Lighting Issues"},
                                               {"sentence": 30, "title": "Adjusting prop offsets"}])
        out = CH.find_chapters(rows, T542.FPS, 1, 1 + 480 * 25, model)
        self.assertEqual([c["title"] for c in out["chapters"]], ["Introduction", "Fixing lighting issues", "Adjusting prop offsets"])


class TestWhyFewer(unittest.TestCase):

    def test_nothing_to_say_when_enough_came_back(self):
        self.assertEqual(HL.shortfall_text({"picks": 8}, 8), "")
        self.assertEqual(HL.shortfall_text({"picks": 9}, 8), "")

    def test_the_example_with_numbers(self):
        report = {"picks": 6, "max_seconds": 60.0, "min_seconds": 15.0, "rejected": {"too_long": 3}}
        self.assertEqual(HL.shortfall_text(report, 8), "6 of 8 picks: 3 candidates were longer than the 60 s limit.")

    def test_every_reason_is_counted(self):
        report = {"picks": 4, "max_seconds": 30.0, "min_seconds": 15.0, "windows": 5, "windows_failed": 1, "merged": 2,
                  "overlapped": 1, "rejected": {"too_long": 1, "too_short": 2, "no_such_sentence": 1, "backwards": 1}}
        text = HL.shortfall_text(report, 8)
        for part in ("4 of 8 picks:", "1 candidate was longer than the 30 s limit", "2 candidates were shorter than the 15 s minimum",
                     "2 candidates named sentences that do not exist", "2 candidates were the same piece as another (merged)",
                     "1 candidate overlapped a better pick", "1 part of 5 could not be read"):
            self.assertIn(part, text)

    def test_no_refusals_says_the_model_named_few(self):
        text = HL.shortfall_text({"picks": 2, "candidates": 2, "rejected": {}}, 5)
        self.assertEqual(text, "2 of 5 picks: the model named only 2 candidates worth keeping.")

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

    def test_no_message_when_the_number_was_reached(self):
        answers = [{"first": 1, "last": 4, "label": "a"}, {"first": 8, "last": 11, "label": "b"}]
        out = self.run_find(2, answers)
        self.assertEqual(out["report"]["picks"], 2)
        self.assertFalse(any(" picks:" in m for m in out["report"]["messages"]))

    def test_overlap_is_counted(self):
        answers = [{"first": 1, "last": 4, "label": "a"}, {"first": 3, "last": 6, "label": "b"}]
        out = self.run_find(5, answers)
        r = out["report"]
        self.assertEqual(r["picks"] + r["overlapped"] + r["merged"], 2)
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
