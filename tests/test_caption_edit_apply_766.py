# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Edit Captions (#766), the strips' side: the operations of ``caption_edit.diff`` done on caption strips (the stand-in ``bpy``
of ``test_captions``): text, time, new, split, merge and delete keep the look, the word strips and the animation; every caption
touched is kept by Auto Captions (``hand``) and is still moved and trimmed by the cuts (its signature is what it is now);
captions are found by their own id, never by name; one Apply is one batch (final layout checked first, moves that never put a
strip over another on the way).

Run with::

    python -m unittest tests.test_caption_edit_apply_766 -v
"""

__all__ = ()

import importlib
import unittest

import test_wand_remove_silences as W
from test_captions import _PKG, _OpsCase, _Strip, _clip

ce = None


def _apply():
    return importlib.import_module(_PKG + ".caption_edit_apply")


class _Case(_OpsCase):

    def setUp(self):
        super().setUp()
        self.A = _apply()
        global ce
        ce = importlib.import_module(_PKG + ".caption_edit")

    def made(self, style="CLEAN"):
        self.clip = _clip(self.scene)
        with self._measured():
            self.ops.add_captions(self.scene, [self.clip], style, None, self.transcript)
        return self.lines()

    def doc(self):
        caps = self.A.captions_of(self.scene)
        body, ids = ce.make_document(caps)
        return body, ids, [c["lane"] for c in caps]

    def edit(self, change, keys=None):
        body, ids, lanes = self.doc()
        lines = body.split("\n")[:-1]
        out = ce.diff(body, ids, "\n".join(change(lines)) + "\n", lanes)
        with self._measured():
            res = self.A.apply_ops(self.scene, out["ops"], keys)
        return out, res

    def cid(self, strip):
        return strip.get("bfacw_cid")

    def tag(self, strip):
        return strip.get("bfacw_caption")


class TestDocument(_Case):

    def test_captions_of_are_in_time_order_with_seconds_and_their_own_ids(self):
        lines = self.made()
        caps = self.A.captions_of(self.scene)
        self.assertEqual([c["id"] for c in caps], [self.cid(s) for s in lines])
        self.assertTrue(all(c["id"] and not c["id"].startswith("cap_") for c in caps))
        self.assertAlmostEqual(caps[0]["start"], (lines[0].left_handle - 1) / 24)
        self.assertEqual(caps[0]["lane"], str(lines[0].channel))

    def test_auto_captions_gives_every_caption_an_id_and_a_caption_seen_first_gets_one(self):
        lines = self.made()
        self.assertTrue(all(self.cid(s) for s in lines))
        del lines[0]._props["bfacw_cid"]
        self.assertTrue(self.A.captions_of(self.scene, None, False)[0]["id"].startswith("?"))      # a look writes nothing
        self.assertIsNone(self.cid(lines[0]))
        self.A.captions_of(self.scene)
        self.assertTrue(self.cid(lines[0]))

    def test_a_copy_of_a_caption_gets_a_new_id(self):
        lines = self.made()
        lines[1]._props["bfacw_cid"] = self.cid(lines[0])
        caps = self.A.captions_of(self.scene)
        self.assertEqual(len({c["id"] for c in caps}), len(caps))

    def test_open_then_apply_changes_nothing(self):
        self.made()
        before = [(s.name, s.text, s.left_handle, s.right_handle, s.channel, dict(self.tag(s)), self.cid(s)) for s in self.lines()]
        out, res = self.edit(lambda L: L)
        self.assertEqual(out["ops"], [])
        after = [(s.name, s.text, s.left_handle, s.right_handle, s.channel, dict(self.tag(s)), self.cid(s)) for s in self.lines()]
        self.assertEqual(before, after)

    def test_a_scope_of_one_source(self):
        self.made()
        self.assertEqual(self.A.captions_of(self.scene, ["media:nothing"]), [])
        keys = self.A.scope_keys(self.scene, [self.clip])
        self.assertEqual(len(self.A.captions_of(self.scene, keys)), len(self.lines()))

    def test_the_timeline_state_holds_the_scene_start_and_rate_and_follows_every_caption(self):
        lines = self.made()
        a = self.A.timeline_state(self.scene)
        self.assertEqual(a[:2], [1, 24.0])
        self.scene.frame_start = 5
        self.assertNotEqual(self.A.timeline_state(self.scene), a)
        self.scene.frame_start = 1
        self.assertEqual(self.A.timeline_state(self.scene), a)
        lines[0].text = "changed"
        self.assertNotEqual(self.A.timeline_state(self.scene), a)


class TestIdentity(_Case):

    def test_a_rerun_of_auto_captions_makes_the_old_ids_unknown_so_nothing_is_applied(self):
        self.made()
        body, ids, lanes = self.doc()
        rows = body.split("\n")[:-1]
        rows[0] = rows[0] + " more"
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        names = [s.name for s in self.lines()]
        with self._measured():
            self.ops.add_captions(self.scene, [self.clip], "CLEAN", None, self.transcript, replace_edited=True)
        self.assertEqual([s.name for s in self.lines()], names)           # the same names: cap_0001 ... for other captions
        before = [(s.name, s.text) for s in self.lines()]
        with self._measured():
            res = self.A.apply_ops(self.scene, out["ops"])
        self.assertEqual([p["reason"] for p in res["problems"]], ["stale"])
        self.assertEqual([(s.name, s.text) for s in self.lines()], before)
        self.assertNotEqual(self.A.timeline_state(self.scene)[2][0][0], ids[0])

    def test_a_caption_deleted_in_the_sequencer_is_refused(self):
        lines = self.made()
        body, ids, lanes = self.doc()
        rows = body.split("\n")[:-1]
        out = ce.diff(body, ids, "\n".join([rows[0] + " more"] + rows[1:]) + "\n", lanes)
        self.scene.sequence_editor.strips.remove(lines[0])
        res = self.A.apply_ops(self.scene, out["ops"])
        self.assertEqual([p["reason"] for p in res["problems"]], ["stale"])


class TestOperations(_Case):

    def test_retext_keeps_style_place_and_animation(self):
        lines = self.made("BOLD_POP")
        first = lines[0]
        want = (first.channel, first.left_handle, first.right_handle, tuple(first.location), self.tag(first)["style"])
        keys = len(first.keys)
        out, _res = self.edit(lambda L: [L[0] + " and more"] + L[1:])
        first = self.lines()[0]
        self.assertEqual(out["ops"][0]["op"], "retext")
        self.assertEqual((first.channel, first.left_handle, first.right_handle, tuple(first.location),
                          self.tag(first)["style"]), want)
        self.assertTrue(first.text.endswith("AND MORE"))
        self.assertGreaterEqual(len(first.keys), keys)

    def test_a_retexted_caption_is_kept_by_auto_captions_unless_replace_edited(self):
        self.made()
        self.edit(lambda L: [L[0] + " extra"] + L[1:])
        name = self.lines()[0].name
        self.assertTrue(self.tag(self.lines()[0])["hand"])
        with self._measured():
            self.ops.add_captions(self.scene, [self.clip], "CLEAN", None, self.transcript)
        kept = [s for s in self.lines() if s.name == name]
        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0].text.endswith("extra"))
        with self._measured():
            self.ops.add_captions(self.scene, [self.clip], "CLEAN", None, self.transcript, replace_edited=True)
        self.assertFalse(any(s.text.endswith("extra") for s in self.lines()))

    def test_a_time_change_alone_is_kept_by_auto_captions_too(self):
        lines = self.made()
        second = lines[1]
        body, ids, lanes = self.doc()
        rows = body.split("\n")[:-1]
        old_end = rows[1][rows[1].index(" - ") + 3:rows[1].index("]")]
        rows[1] = rows[1].replace(old_end, ce.format_time((second.right_handle - 1) / 24 - 0.5), 1)
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        self.assertEqual([o["op"] for o in out["ops"]], ["retime"])
        with self._measured():
            self.A.apply_ops(self.scene, out["ops"])
        self.assertTrue(self.tag([s for s in self.lines() if s.name == second.name][0])["hand"])
        self.assertTrue(self.ops._edited([s for s in self.lines() if s.name == second.name][0]))

    def test_a_hand_edited_caption_is_still_a_caption_the_cuts_move_and_trim(self):
        """Remove Silences, Speed Up and a transcript cut look at "does the signature match what is there": it does."""
        self.made()
        self.edit(lambda L: [L[0] + " extra"] + L[1:])
        edited = self.lines()[0]
        seq = W._load_sequencer(W._fake_bpy(False))
        self.assertTrue(seq._unedited(edited))                       # pylint: disable=protected-access
        edited.right_handle -= 3                                      # a cut trims it
        self.assertFalse(seq._unedited(edited))                       # pylint: disable=protected-access
        seq._resign(edited)                                           # pylint: disable=protected-access
        self.assertTrue(seq._unedited(edited))                        # pylint: disable=protected-access
        self.assertTrue(self.ops._edited(edited))                     # ... and Auto Captions still keeps it

    def test_retime_moves_and_trims(self):
        lines = self.made()
        second = lines[1]
        l0, r0 = second.left_handle, second.right_handle
        body, ids, lanes = self.doc()
        rows = body.split("\n")[:-1]
        old_end = rows[1][rows[1].index(" - ") + 3:rows[1].index("]")]
        rows[1] = rows[1].replace(old_end, ce.format_time((r0 - 1) / 24 + 0.5), 1)
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        self.assertEqual([(o["op"], o["start"]) for o in out["ops"]], [("retime", None)])
        with self._measured():
            res = self.A.apply_ops(self.scene, out["ops"])
        self.assertEqual(res["problems"], [])
        again = [s for s in self.lines() if s.name == second.name][0]
        self.assertEqual(again.left_handle, l0)
        self.assertGreater(again.right_handle, r0)

    def test_delete_removes_the_line_and_its_words(self):
        with self._measured():
            self.clip = _clip(self.scene)
            self.ops.add_captions(self.scene, [self.clip], "WORD_HIGHLIGHT", None, self.transcript)
        n_words = len(self.words())
        first = self.lines()[0]
        mine = [w for w in self.words() if self.tag(w)["line"] == first.name]
        self.assertTrue(mine)
        self.edit(lambda L: L[1:])
        self.assertNotIn(first.name, [s.name for s in self.lines()])
        self.assertEqual(len(self.words()), n_words - len(mine))

    def test_insert_takes_the_look_of_its_neighbour_on_its_lane(self):
        lines = self.made("BOXED")
        a = lines[1]                                    # a gap follows the second caption (frames 173 to 229)
        gap_start = (a.right_handle - 1) / 24
        body, ids, lanes = self.doc()
        rows = body.split("\n")[:-1]
        rows.insert(2, "[{:s} - {:s}] typed by hand".format(ce.format_time(gap_start + 0.5), ce.format_time(gap_start + 1.5)))
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        ins = [o for o in out["ops"] if o["op"] == "insert"]
        self.assertEqual(len(ins), 1)
        self.assertEqual(ins[0]["near"], self.cid(a))
        with self._measured():
            self.A.apply_ops(self.scene, out["ops"])
        new = [s for s in self.lines() if s.text == "typed by hand"]
        self.assertEqual(len(new), 1)
        tag = self.tag(new[0])
        self.assertEqual((tag["style"], tag["hand"], tag["role"]), ("BOXED", True, "line"))
        self.assertTrue(new[0].use_box)
        self.assertEqual(new[0].channel, a.channel)
        self.assertEqual(tag["source"], self.tag(a)["source"])
        self.assertTrue(self.cid(new[0]))
        with self._measured():
            self.ops.add_captions(self.scene, [self.clip], "CLEAN", None, self.transcript)
        self.assertTrue([s for s in self.lines() if s.text == "typed by hand"], "Auto Captions kept the hand-made caption")

    def test_split_at_the_words_own_time_and_it_counts_once(self):
        with self._measured():
            self.clip = _clip(self.scene)
            self.ops.add_captions(self.scene, [self.clip], "WORD_HIGHLIGHT", None, self.transcript)
        first = self.lines()[0]
        tag = self.tag(first)
        words = first.text.split()
        self.assertGreater(len(words), 3)
        cut = tag["word_frames"][3] + first.left_handle
        body, ids, lanes = self.doc()
        rows = body.split("\n")[:-1]
        rows[0:1] = [rows[0][:rows[0].index("]") + 1] + " " + " ".join(words[:3]), " ".join(words[3:])]
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        self.assertEqual(out["ops"][0]["op"], "split")
        n = len(self.lines())
        with self._measured():
            res = self.A.apply_ops(self.scene, out["ops"])
        self.assertEqual(res["done"]["split"], 1)
        now = self.lines()
        self.assertEqual(len(now), n + 1)
        a, b = sorted(now, key=lambda s: s.left_handle)[:2]
        self.assertEqual(a.text, " ".join(words[:3]))
        self.assertEqual(b.text, " ".join(words[3:]))
        self.assertEqual((b.left_handle, a.right_handle), (cut, cut))
        ws_b = [w for w in self.words() if self.tag(w)["line"] == b.name]
        self.assertEqual([w.text for w in ws_b], words[3:])
        self.assertTrue(self.tag(b)["hand"])
        self.assertNotEqual(self.cid(a), self.cid(b))                # the piece has its own id

    def test_merge_two_captions_into_one(self):
        lines = self.made()
        a, b = lines[0], lines[1]
        body, ids, lanes = self.doc()
        rows = body.split("\n")[:-1]
        text = ce.parse_line(rows[0])["text"] + " " + ce.parse_line(rows[1])["text"]
        rows[0:2] = [rows[0][:rows[0].index("]") + 1] + " " + text.replace("\n", " ")]
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        self.assertEqual(out["ops"][0]["op"], "merge")
        n = len(self.lines())
        with self._measured():
            res = self.A.apply_ops(self.scene, out["ops"])
        self.assertEqual(res["done"]["merge"], 1)
        now = self.lines()
        self.assertEqual(len(now), n - 1)
        self.assertEqual((now[0].name, now[0].left_handle, now[0].right_handle), (a.name, a.left_handle, b.right_handle))
        self.assertTrue(self.tag(now[0])["hand"])

    def test_a_line_break_the_user_did_not_touch_is_laid_out_by_the_style_again(self):
        lines = self.made()
        two = [s for s in lines if "\n" in s.text][0]
        words = two.text.split()
        body, ids, lanes = self.doc()
        rows = body.split("\n")[:-1]
        k = [i for i, ln in enumerate(rows) if ce.BREAK in ln][0]
        rows[k] = rows[k].replace(words[0], "XX" + words[0], 1)        # another word edited, the mark left alone
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        with self._measured():
            self.A.apply_ops(self.scene, out["ops"])
        got = [s for s in self.lines() if s.name == two.name][0].text
        self.assertTrue(got.startswith("XX" + words[0]))
        self.assertEqual(got.count("\n"), 1)

    def test_a_break_mark_the_user_removed_is_theirs_and_stays_removed(self):
        lines = self.made()
        two = [s for s in lines if "\n" in s.text][0]
        body, ids, lanes = self.doc()
        rows = body.split("\n")[:-1]
        k = [i for i, ln in enumerate(rows) if ce.BREAK in ln][0]
        rows[k] = rows[k].replace(" " + ce.BREAK + " ", " ")
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        with self._measured():
            self.A.apply_ops(self.scene, out["ops"])
        got = [s for s in self.lines() if s.name == two.name][0].text
        self.assertNotIn("\n", got)


class TestOneBatch(_Case):

    @staticmethod
    def _s(frame):
        return (frame - 1) / 24.0

    def test_a_run_shifted_earlier_by_more_than_the_gap_stays_on_its_channel(self):
        lines = self.made()
        channels = [s.channel for s in lines]
        gap = lines[2].left_handle - lines[1].right_handle
        self.assertGreater(gap, 20)
        shift = (gap - 4) / 24.0                         # the run's first caption fits the gap; the next lands on the old first
        for order in (False, True):
            lines = self.lines()
            ops = [{"op": "retime", "id": self.cid(lines[i]), "start": self._s(lines[i].left_handle) - shift,
                    "end": self._s(lines[i].right_handle) - shift, "line": i} for i in (2, 3, 4)]
            if order:
                ops.reverse()
            with self._measured():
                res = self.A.apply_ops(self.scene, ops)
            self.assertEqual(res["problems"], [])
            self.assertEqual([s.channel for s in self.lines()], channels)
            self.assertEqual(res["done"]["retime"], 3)
            shift = -shift                                # and back, later: the same in the other direction

    def test_a_swap_of_two_captions_keeps_both_on_their_channel(self):
        lines = self.made()
        a, b = lines[0], lines[1]
        channels = (a.channel, b.channel)
        la, rb, lb = a.left_handle, b.right_handle, b.left_handle
        # b first, a after it: the two swap places, each over the other's old frames
        ops = [{"op": "retime", "id": self.cid(a), "start": self._s(la + (rb - lb)), "end": self._s(rb), "line": 0},
               {"op": "retime", "id": self.cid(b), "start": self._s(la), "end": self._s(la + (rb - lb)), "line": 1}]
        with self._measured():
            res = self.A.apply_ops(self.scene, ops)
        self.assertEqual(res["problems"], [])
        self.assertEqual((a.channel, b.channel), channels)
        self.assertEqual((a.left_handle, a.right_handle, b.left_handle, b.right_handle), (la + (rb - lb), rb, la, la + (rb - lb)))

    def test_a_retime_onto_a_foreign_strip_changes_nothing(self):
        lines = self.made()
        s = lines[0]
        title = _Strip("Title", "TEXT", s.channel, 700, 760)           # another strip on the captions' channel
        title.text = "a title"
        self.scene.sequence_editor.strips.append(title)
        before = [(x.name, x.left_handle, x.right_handle, x.channel, x.text) for x in self.scene.sequence_editor.strips]
        ops = [{"op": "retime", "id": self.cid(s), "start": self._s(710), "end": self._s(720), "line": 0},
               {"op": "retext", "id": self.cid(lines[1]), "text": "also edited", "line": 1}]
        res = self.A.apply_ops(self.scene, ops)
        self.assertEqual([p["reason"] for p in res["problems"]], ["no_strip_room"])
        self.assertEqual(res["problems"][0]["line"], 0)
        self.assertEqual(before, [(x.name, x.left_handle, x.right_handle, x.channel, x.text) for x in self.scene.sequence_editor.strips])

    def test_check_says_what_would_refuse_and_touches_nothing(self):
        lines = self.made()
        ops = [{"op": "retime", "id": "nobody", "start": 1.0, "end": 2.0, "line": 4}]
        self.assertEqual([p["reason"] for p in self.A.check(self.scene, ops)], ["stale"])
        ops = [{"op": "retext", "id": self.cid(lines[0]), "text": "x", "line": 0}]
        self.assertEqual(self.A.check(self.scene, ops), [])
        self.assertNotEqual(lines[0].text, "x")


class TestNewCaptionBelongsToItsClip(_Case):

    @staticmethod
    def _s(frame):
        return (frame - 1) / 24.0

    def test_with_no_neighbour_it_belongs_to_the_clip_under_it_not_another_clips_caption(self):
        a = _clip(self.scene, "a", "//a.wav", left=1, right=400)
        _clip(self.scene, "b", "//b.wav", left=401, right=900, channel=2)
        with self._measured():
            self.ops.add_captions(self.scene, [a], "CLEAN", None, self.transcript)
        key_b = self.ops.source_key("//b.wav")
        ops = [{"op": "insert", "near": None, "start": self._s(500), "end": self._s(560), "text": "for clip b", "line": 0}]
        with self._measured():
            res = self.A.apply_ops(self.scene, ops, [key_b])
        self.assertEqual(res["problems"], [])
        new = [s for s in self.lines() if s.text == "for clip b"][0]
        self.assertEqual(self.tag(new)["source"], key_b)
        self.assertEqual([c["text"] for c in self.A.captions_of(self.scene, [key_b])], ["for clip b"])      # in its document
        self.assertNotIn("for clip b", [c["text"] for c in self.A.captions_of(self.scene, [self.ops.source_key("//a.wav")])])

    def test_with_no_clip_under_it_the_insert_is_refused(self):
        a = _clip(self.scene, "a", "//a.wav", left=1, right=400)
        with self._measured():
            self.ops.add_captions(self.scene, [a], "CLEAN", None, self.transcript)
        before = len(self.lines())
        ops = [{"op": "insert", "near": None, "start": self._s(1500), "end": self._s(1560), "text": "nowhere", "line": 3}]
        res = self.A.apply_ops(self.scene, ops, None)
        self.assertEqual([(p["reason"], p["line"]) for p in res["problems"]], [("no_clip", 3)])
        self.assertEqual(len(self.lines()), before)


class TestWordMotion(_Case):

    def test_retext_of_a_word_strip_caption_keeps_the_times_of_unchanged_words(self):
        with self._measured():
            self.clip = _clip(self.scene)
            self.ops.add_captions(self.scene, [self.clip], "WORD_HIGHLIGHT", None, self.transcript)
        first = self.lines()[0]
        before = list(self.tag(first)["word_frames"])
        words = first.text.split()
        new = words[:]
        new[1] = "changed"
        self.edit(lambda L: [L[0][:L[0].index("]") + 1] + " " + " ".join(new)] + L[1:])
        first = self.lines()[0]
        after = self.tag(first)["word_frames"]
        self.assertEqual(first.text, " ".join(new))
        self.assertEqual([after[i] for i in range(len(words)) if i != 1], [before[i] for i in range(len(words)) if i != 1])
        self.assertTrue(before[0] <= after[1] <= before[2])
        ws = [w for w in self.words() if self.tag(w)["line"] == first.name]
        self.assertEqual([w.text for w in ws], new)

    def test_a_retimed_word_strip_caption_gets_its_word_strips_over_its_new_frames(self):
        with self._measured():
            self.clip = _clip(self.scene)
            self.ops.add_captions(self.scene, [self.clip], "WORD_HIGHLIGHT", None, self.transcript)
        first = self.lines()[0]
        old_right = first.right_handle
        n = len([w for w in self.words() if self.tag(w)["line"] == first.name])
        ops = [{"op": "retime", "id": self.cid(first), "start": None, "end": (first.right_handle - 1) / 24 - 0.2, "line": 0}]
        with self._measured():
            res = self.A.apply_ops(self.scene, ops)
        self.assertEqual(res["problems"], [])
        mine = [w for w in self.words() if self.tag(w)["line"] == first.name]
        self.assertEqual(len(mine), n)
        self.assertEqual(max(w.right_handle for w in mine), first.right_handle)
        self.assertLess(first.right_handle, old_right)


if __name__ == "__main__":
    unittest.main()
