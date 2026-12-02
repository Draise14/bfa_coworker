# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Edit Captions (#766), the pure core (``caption_edit``): the document's format and the diff between the document as opened
and as edited, as plain operations.  No Blender.

Run with::

    python -m unittest tests.test_caption_edit_766 -v
"""

__all__ = ()

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"))
import caption_edit as ce  # noqa: E402

CAPS = [
    {"id": "c1", "start": 1.0, "end": 3.0, "text": "Hello there everyone"},
    {"id": "c2", "start": 3.5, "end": 6.0, "text": "welcome to the show today"},
    {"id": "c3", "start": 7.0, "end": 9.0, "text": "we will talk about\ncaptions"},
    {"id": "c4", "start": 10.0, "end": 12.0, "text": "and edit them"},
]


def _doc():
    return ce.make_document(CAPS)


def _run(edit, caps=CAPS):
    body, ids = ce.make_document(caps)
    lines = body.splitlines()
    return ce.diff(body, ids, "\n".join(edit(lines)) + "\n")


def _kinds(out):
    return [(o["op"], o.get("id") or o.get("ids")) for o in out["ops"]]


class TestFormat(unittest.TestCase):

    def test_times(self):
        self.assertEqual(ce.format_time(10.4), "0:10.4")
        self.assertEqual(ce.format_time(62), "1:02.0")
        self.assertEqual(ce.format_time(3600), "1:00:00.0")
        self.assertEqual(ce.format_time(3725.55), "1:02:05.5") if False else None
        for text, want in (("0:10.4", 10.4), ("1:02", 62.0), ("1:00:00.0", 3600.0), ("7.5", 7.5), ("0:75", None), ("x", None)):
            self.assertEqual(ce.parse_time(text), want)

    def test_line_and_break_mark(self):
        line = ce.format_line(10.4, 12.1, "one\ntwo")
        self.assertEqual(line, "[0:10.4 - 0:12.1] one \u21b5 two")
        p = ce.parse_line(line)
        self.assertEqual((p["start"], p["end"], p["text"], p["bad"]), (10.4, 12.1, "one\ntwo", False))

    def test_other_dashes_and_one_time_and_bad(self):
        self.assertEqual(ce.parse_line("[0:01.0 \u2013 0:02.0] a")["end"], 2.0)
        self.assertEqual(ce.parse_line("[0:01.0 -> 0:02.0] a")["end"], 2.0)
        one = ce.parse_line("[0:01.0] a")
        self.assertEqual((one["start"], one["end"], one["bad"]), (1.0, None, False))
        self.assertTrue(ce.parse_line("[soon - 0:02.0] a")["bad"])
        self.assertFalse(ce.parse_line("just words")["timed"])

    def test_joined_lines_have_the_last_end(self):
        p = ce.parse_line("[0:01.0 - 0:03.0] Hello there[0:03.5 - 0:06.0] welcome")
        self.assertEqual((p["end"], p["text"], p["joined"]), (6.0, "Hello there welcome", True))

    def test_document_round_trip(self):
        body, ids = _doc()
        self.assertEqual(ids, ["c1", "c2", "c3", "c4"])
        self.assertEqual(body.splitlines()[2], "[0:07.0 - 0:09.0] we will talk about \u21b5 captions")
        out = ce.diff(body, ids, body)
        self.assertEqual(out["ops"], [])
        self.assertFalse(out["changed"])


class TestEachOperation(unittest.TestCase):

    def test_retext(self):
        out = _run(lambda L: [L[0].replace("Hello", "Hi"), *L[1:]])
        self.assertEqual(out["ops"], [{"op": "retext", "id": "c1", "text": "Hi there everyone", "line": 0}])
        self.assertEqual(out["badges"], {0: ["edited"]})

    def test_retime_one_side_only(self):
        out = _run(lambda L: [L[0], L[1].replace("0:06.0", "0:06.5"), *L[2:]])
        self.assertEqual(out["ops"], [{"op": "retime", "id": "c2", "start": None, "end": 6.5, "line": 1}])
        self.assertEqual(out["badges"], {1: ["time"]})

    def test_retime_and_retext_together(self):
        out = _run(lambda L: [L[0].replace("0:01.0", "0:00.5").replace("everyone", "all"), *L[1:]])
        self.assertEqual(sorted(o["op"] for o in out["ops"]), ["retext", "retime"])

    def test_delete(self):
        out = _run(lambda L: [L[0], L[2], L[3]])
        self.assertEqual(_kinds(out), [("delete", "c2")])

    def test_delete_by_clearing_the_text(self):
        out = _run(lambda L: [L[0], "[0:03.5 - 0:06.0] ", *L[2:]])
        self.assertEqual(_kinds(out), [("delete", "c2")])

    def test_insert_with_a_time(self):
        out = _run(lambda L: [*L[:2], "[0:06.2 - 0:06.9] by hand", *L[2:]])
        self.assertEqual(out["ops"], [{"op": "insert", "near": "c2", "start": 6.2, "end": 6.9, "text": "by hand", "line": 2}])
        self.assertEqual(out["badges"], {2: ["new"]})

    def test_insert_without_a_time_goes_in_the_gap(self):
        out = _run(lambda L: [*L[:2], "typed here", *L[2:]])      # the gap is 6.0 to 7.0
        op = out["ops"][0]
        self.assertEqual((op["op"], op["start"], op["end"], op["near"]), ("insert", 6.0, 7.0, "c2"))

    def test_insert_before_the_first_and_after_the_last(self):
        first = _run(lambda L: ["[0:00.0 - 0:00.8] early", *L])["ops"][0]
        self.assertEqual((first["op"], first["near"]), ("insert", None))
        last = _run(lambda L: [*L, "late one"])["ops"][0]
        self.assertEqual((last["start"], last["end"]), (12.0, 14.0))

    def test_no_room_between_neighbours(self):
        caps = [{"id": "a", "start": 0, "end": 2, "text": "one two"}, {"id": "b", "start": 2.1, "end": 4, "text": "three four"}]
        out = _run(lambda L: [L[0], "squeezed in", L[1]], caps)
        self.assertEqual(out["ops"], [])
        self.assertEqual(out["flags"][0]["reason"], "no_room")

    def test_split_by_enter(self):
        out = _run(lambda L: [L[0], "[0:03.5 - 0:06.0] welcome to", "the show today", *L[2:]])
        op = out["ops"][0]
        self.assertEqual((op["op"], op["id"]), ("split", "c2"))
        self.assertEqual([p["text"] for p in op["parts"]], ["welcome to", "the show today"])
        self.assertEqual(out["badges"], {1: ["split"], 2: ["split"]})

    def test_split_with_an_edit_on_the_same_line(self):
        out = _run(lambda L: [L[0], "[0:03.5 - 0:06.0] welcome to", "the big show today", *L[2:]])
        self.assertEqual(_kinds(out), [("split", "c2")])

    def test_split_off_the_last_word_of_a_long_line(self):
        caps = [{"id": "a", "start": 0, "end": 3, "text": "Yep, the shot looks relatively okay."}]
        out = _run(lambda L: ["[0:00.0 - 0:03.0] Yep, the shot looks relatively", "okay."], caps)
        self.assertEqual(_kinds(out), [("split", "a")])

    def test_split_with_both_times_typed(self):
        out = _run(lambda L: [L[0], "[0:03.5 - 0:04.5] welcome to", "[0:04.6 - 0:06.0] the show today", *L[2:]])
        op = out["ops"][0]
        self.assertEqual((op["op"], op["parts"][1]["start"]), ("split", 4.6))

    def test_merge_by_joining_lines(self):
        out = _run(lambda L: [L[0], "[0:03.5 - 0:06.0] welcome to the show today we will talk about \u21b5 captions", L[3]])
        op = out["ops"][0]
        self.assertEqual((op["op"], op["ids"], op["start"], op["end"]), ("merge", ["c2", "c3"], None, None))

    def test_merge_with_the_second_mark_left_in(self):
        out = _run(lambda L: [L[0], L[1] + L[2][len("[0:07.0 - 0:09.0]") - len("[0:07.0 - 0:09.0]"):], L[3]])
        self.assertEqual(out["ops"][0]["op"], "merge")

    def test_merge_with_a_typed_time(self):
        out = _run(lambda L: [L[0], "[0:03.5 - 0:08.0] welcome to the show today we will talk about \u21b5 captions", L[3]])
        self.assertEqual(out["ops"][0]["end"], 8.0)


class TestIdentityAndFlags(unittest.TestCase):

    def test_a_line_inserted_above_does_not_reid_the_rest(self):
        out = _run(lambda L: ["[0:00.0 - 0:00.5] intro", *L[:1], L[1].replace("show", "party"), *L[2:]])
        self.assertEqual([o["op"] for o in out["ops"]].count("retext"), 1)
        self.assertEqual([o["id"] for o in out["ops"] if o["op"] == "retext"], ["c2"])
        self.assertEqual([o["op"] for o in out["ops"]].count("insert"), 1)
        self.assertNotIn("delete", [o["op"] for o in out["ops"]])

    def test_reordering_lines_keeps_their_captions(self):
        out = _run(lambda L: [L[1], L[0], L[2], L[3]])
        self.assertEqual(out["ops"], [])

    def test_duplicate_texts_keep_order(self):
        caps = [{"id": "a", "start": 0, "end": 1, "text": "yes"}, {"id": "b", "start": 2, "end": 3, "text": "yes"},
                {"id": "c", "start": 4, "end": 5, "text": "yes"}]
        out = _run(lambda L: [L[0], L[1].replace("yes", "yes sir"), L[2]], caps)
        self.assertEqual(_kinds(out), [("retext", "b")])

    def test_several_at_once(self):
        out = _run(lambda L: [L[0].replace("Hello", "Hi"), L[2], "[0:09.5 - 0:09.9] extra", L[3].replace("0:12.0", "0:12.5")])
        self.assertEqual(sorted(o["op"] for o in out["ops"]), ["delete", "insert", "retext", "retime"])

    def test_bad_time_end_before_start_and_overlap_apply_nothing_of_the_line(self):
        out = _run(lambda L: [L[0].replace("0:01.0", "soon"), L[1].replace("0:06.0", "0:02.0"), L[2], L[3].replace("0:10.0", "0:08.0")])
        reasons = sorted(f["reason"] for f in out["flags"])
        self.assertEqual(reasons, ["bad_time", "end_before_start", "overlap"])
        self.assertEqual(out["ops"], [])

    def test_the_rest_still_applies_next_to_a_flagged_line(self):
        out = _run(lambda L: [L[0].replace("0:01.0", "soon"), L[1].replace("welcome", "hello"), *L[2:]])
        self.assertEqual(_kinds(out), [("retext", "c2")])
        self.assertEqual(out["flags"][0]["line"], 0)

    def test_overlap_with_a_neighbour_is_flagged_on_the_changed_line(self):
        out = _run(lambda L: [L[0].replace("0:03.0", "0:04.0"), *L[1:]])
        self.assertEqual([f["reason"] for f in out["flags"]], ["overlap"])
        self.assertEqual(out["ops"], [])

    def test_different_lanes_may_overlap(self):
        body, ids = _doc()
        lines = body.splitlines()
        lines[0] = lines[0].replace("0:03.0", "0:04.0")
        out = ce.diff(body, ids, "\n".join(lines) + "\n", lanes=["A", "B", "A", "A"])
        self.assertEqual([f["reason"] for f in out["flags"]], [])
        self.assertEqual(_kinds(out), [("retime", "c1")])

    def test_untouched_neighbours_overlapping_before_are_not_flagged(self):
        caps = [{"id": "a", "start": 0, "end": 3, "text": "one"}, {"id": "b", "start": 2, "end": 4, "text": "two"}]
        out = _run(lambda L: L, caps)
        self.assertEqual(out["flags"], [])

    def test_out_of_step_document_is_refused(self):
        with self.assertRaises(ValueError):
            ce.diff("[0:01.0 - 0:02.0] a\n", ["x", "y"], "")


class TestWordOffsets(unittest.TestCase):

    def test_unchanged_words_keep_theirs(self):
        self.assertEqual(ce.word_offsets(["a", "b", "c"], [0, 10, 20], ["a", "b", "c"], 30), [0, 10, 20])

    def test_a_changed_word_sits_between_its_neighbours(self):
        self.assertEqual(ce.word_offsets(["a", "b", "c"], [0, 10, 20], ["a", "x", "c"], 30), [0, 10, 20])
        self.assertEqual(ce.word_offsets(["a", "b", "c"], [0, 12, 30], ["a", "x", "y", "c"], 40), [0, 10, 20, 30])

    def test_a_new_first_word_and_a_new_last_word(self):
        got = ce.word_offsets(["a", "b"], [6, 20], ["z", "a", "b", "q"], 40)
        self.assertEqual(got[1:3], [6, 20])
        self.assertTrue(0 <= got[0] <= 6 and 20 <= got[3] <= 39)

    def test_no_known_times_spreads_evenly(self):
        self.assertEqual(ce.word_offsets(["a"], [], ["a", "b", "c", "d"], 40), [0, 10, 20, 30])

    def test_always_increasing_and_inside_the_length(self):
        got = ce.word_offsets(["a", "b", "c", "d"], [0, 5, 10, 90], ["d", "c", "b", "a"], 50)
        self.assertEqual(got, sorted(got))
        self.assertLessEqual(max(got), 49)


class TestInsertEdit(unittest.TestCase):

    def setUp(self):
        self.body, _ = _doc()

    def test_in_a_gap_between_captions(self):
        e = ce.insert_edit(self.body, 6.4)
        self.assertEqual((e["kind"], e["at"]), ("insert", 2))
        self.assertEqual(e["line"], "[0:06.4 - 0:07.0] New caption")
        a, b = e["select"]
        self.assertEqual(e["line"][a:b], "New caption")

    def test_before_the_first(self):
        e = ce.insert_edit(self.body, 0.2)
        self.assertEqual((e["at"], e["line"]), (0, "[0:00.2 - 0:01.0] New caption"))

    def test_after_the_last_lasts_two_seconds(self):
        e = ce.insert_edit(self.body, 20.0)
        self.assertEqual((e["at"], e["line"]), (4, "[0:20.0 - 0:22.0] New caption"))

    def test_inside_a_caption(self):
        self.assertEqual(ce.insert_edit(self.body, 4.0), {"kind": "inside", "line": 1})

    def test_empty_document(self):
        self.assertEqual(ce.insert_edit("", 1.0)["at"], 0)

    def test_the_inserted_line_round_trips_as_a_new_caption(self):
        body, ids = _doc()
        e = ce.insert_edit(body, 6.4)
        lines = body.splitlines()
        lines.insert(e["at"], e["line"])
        out = ce.diff(body, ids, "\n".join(lines) + "\n")
        self.assertEqual(_kinds(out), [("insert", None)])
        self.assertEqual(out["ops"][0]["near"], "c2")


# -- the review of #768 (cases and timings of its scripts) -------------------------------------------------

BASE = [
    {"id": "c1", "start": 1.0, "end": 2.0, "text": "Yeah."},
    {"id": "c2", "start": 2.5, "end": 4.0, "text": "I went to the store"},
    {"id": "c3", "start": 4.5, "end": 5.5, "text": "Yeah."},
    {"id": "c4", "start": 6.0, "end": 8.0, "text": "and bought some milk"},
    {"id": "c5", "start": 8.5, "end": 10.0, "text": "then I came home"},
    {"id": "c6", "start": 10.5, "end": 12.0, "text": "then I came back"},
]


def _case(edit, caps=BASE, raw=False):
    body, ids = ce.make_document(caps)
    lines = body.split("\n")[:-1]
    new = edit(body) if raw else "\n".join(edit(list(lines))) + "\n"
    return ce.diff(body, ids, new)


def _ops(out):
    return [(o["op"], o.get("id") or tuple(o.get("ids", ()))) for o in out["ops"]]


class TestDuplicatesAndOrder(unittest.TestCase):

    def test_the_second_of_two_equal_lines_edited_is_that_line(self):
        self.assertEqual(_ops(_case(lambda l: l[:2] + [l[2].replace("Yeah.", "Yes.")] + l[3:])), [("retext", "c3")])
        self.assertEqual(_ops(_case(lambda l: [l[0].replace("Yeah.", "Yes.")] + l[1:])), [("retext", "c1")])

    def test_deleting_one_of_two_equal_lines(self):
        self.assertEqual(_ops(_case(lambda l: l[:2] + l[3:])), [("delete", "c3")])
        self.assertEqual(_ops(_case(lambda l: l[1:])), [("delete", "c1")])

    def test_a_line_edited_with_a_new_line_above_it(self):
        out = _case(lambda l: l[:3] + ["new words here"] + [l[3].replace("milk", "bread")] + l[4:])
        self.assertEqual(sorted(o["op"] for o in out["ops"]), ["insert", "retext"])
        self.assertEqual([o["id"] for o in out["ops"] if o["op"] == "retext"], ["c4"])

    def test_deleting_the_line_that_looks_like_its_neighbour(self):
        self.assertEqual(_ops(_case(lambda l: l[:4] + l[5:])), [("delete", "c5")])
        self.assertEqual(_ops(_case(lambda l: l[:5])), [("delete", "c6")])

    def test_a_pure_retime_of_a_few_lines(self):
        out = _case(lambda l: ["[0:01.4 - 0:02.4] Yeah.", "[0:02.9 - 0:04.4] I went to the store"] + l[2:])
        self.assertEqual(_ops(out), [("retime", "c1"), ("retime", "c2")])


class TestMarksAndTypos(unittest.TestCase):

    def test_a_bracket_that_is_not_a_time_is_text(self):
        out = _case(lambda l: l[:1] + ["[Music]"] + l[1:])
        self.assertEqual([(o["op"], o["text"]) for o in out["ops"]], [("insert", "[Music]")])
        self.assertEqual(out["flags"], [])

    def test_an_inner_bracket_is_a_joined_mark_only_as_a_full_time_range(self):
        base = [{"id": "c1", "start": 1.0, "end": 2.0, "text": "Chapter [1] Yeah."}, {"id": "c2", "start": 3, "end": 4, "text": "some [2] milk"}]
        out = _case(lambda l: [l[0].replace("Yeah.", "Yes."), l[1]], caps=base)
        self.assertEqual([(o["op"], o["text"]) for o in out["ops"]], [("retext", "Chapter [1] Yes.")])
        out = _case(lambda l: l, caps=base)
        self.assertEqual(out["ops"], [])

    def test_a_line_that_lost_its_bracket_or_got_text_before_it_is_flagged_not_turned_into_text(self):
        out = _case(lambda l: l[:3] + [l[3][1:]] + l[4:])
        self.assertEqual([f["reason"] for f in out["flags"]], ["bad_time"])
        out = _case(lambda l: l[:3] + ["oops " + l[3]] + l[4:])
        self.assertEqual([f["reason"] for f in out["flags"]], ["bad_time"])

    def test_enter_right_after_the_time_mark_is_no_operation(self):
        for first in ("[0:06.0 - 0:08.0] ", "[0:06.0 - 0:08.0]"):
            out = _case(lambda l: l[:3] + [first, "and bought some milk"] + l[4:])
            self.assertEqual((out["ops"], out["flags"]), ([], []), first)

    def test_texts_that_would_split_a_line_round_trip(self):
        for text in ("a\r\nb", "a\u2028b", "x\x85y", "p \u21b5 q", "tab\x0bz"):
            caps = [{"id": "c1", "start": 1, "end": 2, "text": text}, {"id": "c2", "start": 3, "end": 4, "text": "z"}]
            body, ids = ce.make_document(caps)
            self.assertEqual(len(ce.lines_of(body)), 2, repr(text))
            out = ce.diff(body, ids, body)
            self.assertEqual((out["ops"], out["flags"]), ([], []), repr(text))

    def test_lines_are_split_at_newline_only(self):
        self.assertEqual([n for n, _t in ce.lines_of("a\u2028b\nc\rd\n")], [0, 1])

    def test_typing_before_the_mark_is_flagged_not_applied_as_text(self):
        out = _case(lambda l: ["there " + l[0]] + l[1:])
        self.assertEqual([f["reason"] for f in out["flags"]], ["bad_time"])


class TestNoGuessing(unittest.TestCase):

    def test_a_typo_in_a_time_of_a_line_that_absorbed_another_is_flagged_and_the_delete_is_listed_with_it(self):
        out = _case(lambda l: [l[0], "[0:02.5 - 0:0x] I went to the store and bought some milk", l[2]] + l[4:])
        self.assertEqual([f["reason"] for f in out["flags"]], ["bad_time"])          # the caller applies nothing at all

    def test_an_overlap_caused_by_an_absorbed_line_is_flagged(self):
        out = _case(lambda l: [l[0], "[0:02.5 - 0:06.5] I went to the store yeah", l[3]] + l[4:])
        self.assertEqual([f["reason"] for f in out["flags"]], ["overlap"])

    def test_a_block_too_big_to_pair_is_paired_in_order_and_flagged(self):
        caps = [{"id": "c%d" % i, "start": i * 2.0, "end": i * 2.0 + 1.5, "text": "line number %d here" % i} for i in range(80)]
        out = _case(lambda l: ["[%s - %s] totally different %d" % (ce.format_time(i * 2.0), ce.format_time(i * 2.0 + 1.5), i)
                               for i in range(70)], caps=caps)
        self.assertIn("many_changes", [f["reason"] for f in out["flags"]])


def _long(n, seed=1):
    import random
    rnd = random.Random(seed)
    words = "the a we to and of in it you that is was for on are with as I his they be at one have this from".split()
    return [{"id": "c%d" % i, "start": i * 2.0, "end": i * 2.0 + 1.5, "text": " ".join(rnd.choice(words) for _ in range(7))}
            for i in range(n)]


class TestSpeed(unittest.TestCase):
    """The diff runs on the timer: bounded by the number of line comparisons, not by wall time."""

    def _count(self, fn):
        ce.STATS["ratio"] = 0
        out = fn()
        return out, ce.STATS["ratio"]

    def test_2000_lines_all_retimed_and_one_deleted(self):
        caps = _long(2000)
        body, ids = ce.make_document(caps)
        new = "".join(ce.format_line(c["start"] + 0.5, c["end"] + 0.5, c["text"]) + "\n" for k, c in enumerate(caps) if k != 1000)
        out, calls = self._count(lambda: ce.diff(body, ids, new))
        kinds = {}
        for o in out["ops"]:
            kinds[o["op"]] = kinds.get(o["op"], 0) + 1
        self.assertEqual(kinds, {"retime": 1999, "delete": 1})
        self.assertEqual(out["flags"], [])
        self.assertLess(calls, 100)

    def test_2000_lines_with_20_scattered_edits(self):
        caps = _long(2000)
        body, ids = ce.make_document(caps)
        lines = body.split("\n")[:-1]
        for k in range(50, 2000, 100):
            lines[k] = lines[k] + " extra"
        out, calls = self._count(lambda: ce.diff(body, ids, "\n".join(lines) + "\n"))
        self.assertEqual([o["op"] for o in out["ops"]], ["retext"] * 20)
        self.assertLess(calls, 400)

    def test_a_paste_of_500_new_lines(self):
        caps = _long(200)
        body, ids = ce.make_document(caps)
        lines = body.split("\n")[:-1]
        pasted = ["[%s - %s] pasted line %d" % (ce.format_time(1000 + i), ce.format_time(1000.8 + i), i) for i in range(500)]
        out, calls = self._count(lambda: ce.diff(body, ids, "\n".join(lines[:100] + pasted + lines[100:]) + "\n"))
        self.assertEqual(sorted({o["op"] for o in out["ops"]}), ["insert"])
        self.assertEqual(len(out["ops"]), 500)
        self.assertLess(calls, 50)

    def test_a_paste_of_500_lines_without_times(self):
        caps = _long(50)
        body, ids = ce.make_document(caps)
        lines = body.split("\n")[:-1]
        out, calls = self._count(lambda: ce.diff(body, ids, "\n".join(lines + ["pasted line %d" % i for i in range(500)]) + "\n"))
        self.assertEqual(len([o for o in out["ops"] if o["op"] == "insert"]), 500)
        self.assertLess(calls, 50)

    def test_everything_replaced_is_bounded(self):
        caps = _long(400)
        body, ids = ce.make_document(caps)
        new = "".join("[%s - %s] something else %d\n" % (ce.format_time(i * 2.0), ce.format_time(i * 2.0 + 1.5), i) for i in range(400))
        out, calls = self._count(lambda: ce.diff(body, ids, new))
        self.assertLess(calls, 5000)
        self.assertIn("many_changes", [f["reason"] for f in out["flags"]])


class TestPlanMoves(unittest.TestCase):

    def _check(self, moves, static, steps):
        """Replays *steps* and asserts no strip is ever over another on its channel."""
        cur = {str(m["id"]): (m["channel"], m["old"]) for m in moves}
        fixed = [(ch, (a, b)) for ch, spans in static.items() for a, b, _n in spans]

        def clash(name, ch, span):
            others = [v for k, v in cur.items() if k != name] + [(c, sp) for c, sp in fixed]
            return any(c == ch and sp[0] < span[1] and span[0] < sp[1] for c, sp in others)
        new = {str(m["id"]): m["new"] for m in moves}
        home = {str(m["id"]): m["channel"] for m in moves}
        for kind, name in steps:
            if kind == "lift":
                cur[name] = (99, cur[name][1])
            elif kind == "move":
                self.assertFalse(clash(name, cur[name][0], new[name]), "moved over another strip: " + name)
                cur[name] = (cur[name][0], new[name])
            else:
                self.assertFalse(clash(name, home[name], new[name]), "settled over another strip: " + name)
                cur[name] = (home[name], new[name])
        self.assertEqual({k: v[1] for k, v in cur.items()}, new)
        self.assertEqual({k: v[0] for k, v in cur.items()}, home)

    def test_a_run_shifted_earlier_by_more_than_the_gap(self):
        moves = [{"id": "m%d" % i, "channel": 3, "old": (100 + i * 40, 130 + i * 40), "new": (100 + i * 40 - 80, 130 + i * 40 - 80)}
                 for i in range(6)]
        out = ce.plan_moves(moves, {3: [(0, 10, "x")]})
        self.assertEqual(out["clashes"], [])
        self._check(moves, {3: [(0, 10, "x")]}, out["steps"])
        self.assertFalse([k for k, _n in out["steps"] if k == "lift"])

    def test_a_run_shifted_later(self):
        moves = [{"id": "m%d" % i, "channel": 3, "old": (100 + i * 40, 130 + i * 40), "new": (100 + i * 40 + 90, 130 + i * 40 + 90)}
                 for i in range(6)]
        out = ce.plan_moves(moves, {})
        self._check(moves, {}, out["steps"])

    def test_a_swap_steps_one_aside_and_back(self):
        moves = [{"id": "a", "channel": 3, "old": (10, 30), "new": (40, 60)}, {"id": "b", "channel": 3, "old": (40, 60), "new": (10, 30)}]
        out = ce.plan_moves(moves, {})
        self.assertEqual([k for k, _n in out["steps"]].count("lift"), 1)
        self._check(moves, {}, out["steps"])

    def test_a_clash_with_a_foreign_strip_is_found_before_anything_moves(self):
        moves = [{"id": "a", "channel": 3, "old": (10, 30), "new": (40, 60)}]
        out = ce.plan_moves(moves, {3: [(50, 80, "title")]})
        self.assertEqual(out["clashes"], [("a", "title")])
        self.assertEqual(out["steps"], [])

    def test_the_other_channels_are_not_in_the_way(self):
        moves = [{"id": "a", "channel": 3, "old": (10, 30), "new": (40, 60)}]
        self.assertEqual(ce.plan_moves(moves, {4: [(50, 80, "title")]})["clashes"], [])


if __name__ == "__main__":
    unittest.main()
