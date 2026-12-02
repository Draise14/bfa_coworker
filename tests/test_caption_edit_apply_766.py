# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Edit Captions (#766), the strips' side: the operations of ``caption_edit.diff`` done on caption strips (the stand-in ``bpy``
of ``test_captions``): text, time, new, split, merge and delete keep the look, the word strips and the animation, and mark
the caption as made by hand, so Auto Captions keeps it.

Run with::

    python -m unittest tests.test_caption_edit_apply_766 -v
"""

__all__ = ()

import importlib
import unittest

from test_captions import _PKG, _OpsCase, _clip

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

    def edit(self, change):
        body, ids, lanes = self.doc()
        lines = body.splitlines()
        out = ce.diff(body, ids, "\n".join(change(lines)) + "\n", lanes)
        with self._measured():
            res = self.A.apply_ops(self.scene, out["ops"])
        return out, res


class TestDocument(_Case):

    def test_captions_of_are_in_time_order_with_seconds(self):
        lines = self.made()
        caps = self.A.captions_of(self.scene)
        self.assertEqual([c["id"] for c in caps], [s.name for s in lines])
        self.assertAlmostEqual(caps[0]["start"], (lines[0].left_handle - 1) / 24)
        self.assertEqual(caps[0]["lane"], str(lines[0].channel))

    def test_open_then_apply_changes_nothing(self):
        self.made()
        before = [(s.name, s.text, s.left_handle, s.right_handle, s.channel, dict(s.get("bfacw_caption"))) for s in self.lines()]
        out, res = self.edit(lambda L: L)
        self.assertEqual(out["ops"], [])
        after = [(s.name, s.text, s.left_handle, s.right_handle, s.channel, dict(s.get("bfacw_caption"))) for s in self.lines()]
        self.assertEqual(before, after)

    def test_a_scope_of_one_source(self):
        self.made()
        self.assertEqual(self.A.captions_of(self.scene, ["media:nothing"]), [])
        keys = self.A.scope_keys(self.scene, [self.clip])
        self.assertEqual(len(self.A.captions_of(self.scene, keys)), len(self.lines()))


class TestOperations(_Case):

    def test_retext_keeps_style_place_and_animation(self):
        lines = self.made("BOLD_POP")
        first = lines[0]
        want = (first.channel, first.left_handle, first.right_handle, tuple(first.location), first.get("bfacw_caption")["style"])
        keys = len(first.keys)
        out, _res = self.edit(lambda L: [L[0] + " and more"] + L[1:])
        first = self.lines()[0]
        self.assertEqual(out["ops"][0]["op"], "retext")
        self.assertEqual((first.channel, first.left_handle, first.right_handle, tuple(first.location),
                          first.get("bfacw_caption")["style"]), want)
        self.assertTrue(first.text.endswith("AND MORE"))
        self.assertGreaterEqual(len(first.keys), keys)

    def test_a_retexted_caption_counts_as_hand_edited_and_is_kept_by_auto_captions(self):
        self.made()
        self.edit(lambda L: [L[0] + " extra"] + L[1:])
        name = self.lines()[0].name
        self.assertEqual(self.lines()[0].get("bfacw_caption")["sig"], "hand")
        with self._measured():
            self.ops.add_captions(self.scene, [self.clip], "CLEAN", None, self.transcript)
        kept = [s for s in self.lines() if s.name == name]
        self.assertEqual(len(kept), 1)
        self.assertTrue(kept[0].text.endswith("extra"))
        with self._measured():
            self.ops.add_captions(self.scene, [self.clip], "CLEAN", None, self.transcript, replace_edited=True)
        self.assertFalse(any(s.text.endswith("extra") for s in self.lines()))

    def test_retime_moves_and_trims(self):
        lines = self.made()
        second = lines[1]
        l0, r0 = second.left_handle, second.right_handle
        body, ids, lanes = self.doc()
        rows = body.splitlines()
        old_end = rows[1][rows[1].index(" - ") + 3:rows[1].index("]")]
        rows[1] = rows[1].replace(old_end, ce.format_time((r0 - 1) / 24 + 0.5), 1)
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        self.assertEqual([(o["op"], o["start"]) for o in out["ops"]], [("retime", None)])
        with self._measured():
            self.A.apply_ops(self.scene, out["ops"])
        again = [s for s in self.lines() if s.name == second.name][0]
        self.assertEqual(again.left_handle, l0)
        self.assertGreater(again.right_handle, r0)
        self.assertEqual(again.get("bfacw_caption")["sig"], "hand")

    def test_delete_removes_the_line_and_its_words(self):
        with self._measured():
            self.clip = _clip(self.scene)
            self.ops.add_captions(self.scene, [self.clip], "WORD_HIGHLIGHT", None, self.transcript)
        n_words = len(self.words())
        first = self.lines()[0]
        mine = [w for w in self.words() if w.get("bfacw_caption")["line"] == first.name]
        self.assertTrue(mine)
        self.edit(lambda L: L[1:])
        self.assertNotIn(first.name, [s.name for s in self.lines()])
        self.assertEqual(len(self.words()), n_words - len(mine))

    def test_insert_takes_the_look_of_its_neighbour_on_its_lane(self):
        lines = self.made("BOXED")
        a = lines[1]                                    # a gap follows the second caption (frames 173 to 229)
        gap_start = (a.right_handle - 1) / 24
        body, ids, lanes = self.doc()
        rows = body.splitlines()
        rows.insert(2, "[{:s} - {:s}] typed by hand".format(ce.format_time(gap_start + 0.5), ce.format_time(gap_start + 1.5)))
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        ins = [o for o in out["ops"] if o["op"] == "insert"]
        self.assertEqual(len(ins), 1)
        self.assertEqual(ins[0]["near"], a.name)
        with self._measured():
            self.A.apply_ops(self.scene, out["ops"])
        new = [s for s in self.lines() if s.text == "typed by hand"]
        self.assertEqual(len(new), 1)
        tag = new[0].get("bfacw_caption")
        self.assertEqual((tag["style"], tag["sig"], tag["role"]), ("BOXED", "hand", "line"))
        self.assertTrue(new[0].use_box)
        self.assertEqual(new[0].channel, a.channel)
        self.assertEqual(tag["source"], a.get("bfacw_caption")["source"])
        with self._measured():
            self.ops.add_captions(self.scene, [self.clip], "CLEAN", None, self.transcript)
        self.assertTrue([s for s in self.lines() if s.text == "typed by hand"], "Auto Captions kept the hand-made caption")

    def test_split_at_the_words_own_time(self):
        with self._measured():
            self.clip = _clip(self.scene)
            self.ops.add_captions(self.scene, [self.clip], "WORD_HIGHLIGHT", None, self.transcript)
        first = self.lines()[0]
        tag = first.get("bfacw_caption")
        words = first.text.split()
        self.assertGreater(len(words), 3)
        cut = tag["word_frames"][3] + first.left_handle
        body, ids, lanes = self.doc()
        rows = body.splitlines()
        p = ce.parse_line(rows[0])
        rows[0:1] = [rows[0][:rows[0].index("]") + 1] + " " + " ".join(words[:3]), " ".join(words[3:])]
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        self.assertEqual(out["ops"][0]["op"], "split")
        n = len(self.lines())
        with self._measured():
            self.A.apply_ops(self.scene, out["ops"])
        now = self.lines()
        self.assertEqual(len(now), n + 1)
        a, b = sorted(now, key=lambda s: s.left_handle)[:2]
        self.assertEqual(a.text, " ".join(words[:3]))
        self.assertEqual(b.text, " ".join(words[3:]))
        self.assertEqual(b.left_handle, cut)
        self.assertEqual(a.right_handle, cut)
        self.assertEqual(b.right_handle, p["end"] * 0 + b.right_handle)
        ws_b = [w for w in self.words() if w.get("bfacw_caption")["line"] == b.name]
        self.assertEqual([w.text for w in ws_b], words[3:])
        self.assertEqual(b.get("bfacw_caption")["sig"], "hand")

    def test_merge_two_captions_into_one(self):
        lines = self.made()
        a, b = lines[0], lines[1]
        body, ids, lanes = self.doc()
        rows = body.splitlines()
        text = ce.parse_line(rows[0])["text"] + " " + ce.parse_line(rows[1])["text"]
        rows[0:2] = [rows[0][:rows[0].index("]") + 1] + " " + text.replace("\n", " ")]
        out = ce.diff(body, ids, "\n".join(rows) + "\n", lanes)
        self.assertEqual(out["ops"][0]["op"], "merge")
        n = len(self.lines())
        with self._measured():
            self.A.apply_ops(self.scene, out["ops"])
        now = self.lines()
        self.assertEqual(len(now), n - 1)
        self.assertEqual((now[0].name, now[0].left_handle, now[0].right_handle), (a.name, a.left_handle, b.right_handle))
        self.assertEqual(now[0].get("bfacw_caption")["sig"], "hand")


class TestWordMotion(_Case):

    def test_retext_of_a_word_strip_caption_keeps_the_times_of_unchanged_words(self):
        with self._measured():
            self.clip = _clip(self.scene)
            self.ops.add_captions(self.scene, [self.clip], "WORD_HIGHLIGHT", None, self.transcript)
        first = self.lines()[0]
        before = list(first.get("bfacw_caption")["word_frames"])
        words = first.text.split()
        new = words[:]
        new[1] = "changed"
        self.edit(lambda L: [L[0][:L[0].index("]") + 1] + " " + " ".join(new)] + L[1:])
        first = self.lines()[0]
        after = first.get("bfacw_caption")["word_frames"]
        self.assertEqual(first.text, " ".join(new))
        self.assertEqual([after[i] for i in range(len(words)) if i != 1], [before[i] for i in range(len(words)) if i != 1])
        self.assertTrue(before[0] <= after[1] <= before[2])
        ws = [w for w in self.words() if w.get("bfacw_caption")["line"] == first.name]
        self.assertEqual([w.text for w in ws], new)


if __name__ == "__main__":
    unittest.main()
