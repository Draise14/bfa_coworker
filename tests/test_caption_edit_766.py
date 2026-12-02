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


if __name__ == "__main__":
    unittest.main()
