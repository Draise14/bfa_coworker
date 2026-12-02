# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Edit Captions (#766), the Text Editor's header, menu and sidebar by mode, the badge layout, and the text tools in the
Sequencer's Strip menu and toolshelf list.

Run with::

    python -m unittest tests.test_edit_captions_ui_766 -v
"""

__all__ = ()

import types
import unittest

import test_transcript_edit_ops as FB
import test_wand_remove_silences as W
from test_wand_remove_silences import _fake_bpy, _load_sequencer

import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "bfacw_badges_766", Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker" / "text_badges.py")
B = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = B
_spec.loader.exec_module(B)


def _contrast(a, b):
    la, lb = B.luminance(a), B.luminance(b)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


class TestBadgeLayout(unittest.TestCase):

    def test_tags_run_from_the_right_edge_leftwards_without_overlap(self):
        tags = B.layout(["edited", "time", "new"], 1000.0, 20.0, 1.0, lambda s: 6.0 * len(s))
        self.assertEqual([t["kind"] for t in tags], ["edited", "time", "new"])
        self.assertEqual(tags[0]["x1"], 1000.0)
        for a, b in zip(tags, tags[1:]):
            self.assertLess(b["x1"], a["x0"])
        for t in tags:
            self.assertAlmostEqual(t["x1"] - t["x0"], 6.0 * len(t["label"]) + 2 * (t["text_x"] - t["x0"]))

    def test_sizes_follow_the_ui_scale_and_the_line_height(self):
        one = B.layout(["cut"], 500.0, 20.0, 1.0, lambda s: 10.0)[0]
        two = B.layout(["cut"], 500.0, 40.0, 2.0, lambda s: 10.0)[0]
        self.assertGreater(two["height"], one["height"])
        self.assertGreater(two["text_x"] - two["x0"], one["text_x"] - one["x0"])

    def test_unknown_kinds_and_repeats_are_dropped(self):
        tags = B.layout(["cut", "cut", "nonsense"], 500.0, 20.0, 1.0, lambda s: 10.0)
        self.assertEqual([t["kind"] for t in tags], ["cut"])

    def test_every_kind_reads_on_its_fill(self):
        for kind, (label, fill) in B.KINDS.items():
            self.assertTrue(label, kind)
            self.assertGreaterEqual(_contrast(B.text_color(fill), fill), 4.5, kind)

    def test_text_colour_follows_the_fill(self):
        self.assertEqual(B.text_color((0.05, 0.05, 0.05, 1))[:3], (1.0, 1.0, 1.0))
        self.assertEqual(B.text_color((0.95, 0.9, 0.5, 1))[:3], (0.05, 0.05, 0.05))

    def test_rounded_rect_stays_inside_its_box(self):
        pts = B.rounded_rect(10, 20, 110, 40, 10)
        self.assertTrue(all(10 - 1e-6 <= x <= 110 + 1e-6 and 20 - 1e-6 <= y <= 40 + 1e-6 for x, y in pts))
        self.assertGreater(len(pts), 12)

    def test_the_kinds_of_both_modes_are_there(self):
        for kind in ("cut", "no_audio", "ambiguous", "no_match", "new", "edited", "time", "split", "merged", "bad_time",
                     "overlap"):
            self.assertIn(kind, B.KINDS)
        self.assertIn("Edit Captions", B.KINDS["no_audio"][0])


class _Layout:
    def __init__(self):
        self.calls = []

    def operator(self, idname, text="", **kw):
        self.calls.append(("operator", idname, kw))
        return types.SimpleNamespace()

    def menu(self, idname, **kw):
        self.calls.append(("menu", idname, kw))

    def __getattr__(self, name):
        return lambda *a, **k: self


class TestHeaderByMode(unittest.TestCase):

    def setUp(self):
        self.ops = FB._load(FB._fake_bpy())
        self.text = types.SimpleNamespace(name="t")
        self.ops._context_text = lambda ctx: self.text
        self.ctx = types.SimpleNamespace(region=None, screen=types.SimpleNamespace(is_animation_playing=False))

    def _header(self, mode):
        self.ops.state_of = lambda text: {"scene": "S", "source": "x", "mode": mode}
        layout = _Layout()
        self.ops._draw_header(types.SimpleNamespace(layout=layout), self.ctx)
        return [c[1] for c in layout.calls if c[0] == "operator"], layout

    def test_captions_mode_has_insert_caption_and_transcript_mode_not(self):
        ids, _ = self._header("captions")
        self.assertIn("bfacw.captions_insert_at_playhead", ids)
        ids, _ = self._header(None)
        self.assertNotIn("bfacw.captions_insert_at_playhead", ids)

    def test_each_operator_once_in_the_row_and_the_mode_switch_marks_the_active_mode(self):
        ids, layout = self._header("captions")
        rest = [i for i in ids if i != "bfacw.text_mode"]
        self.assertEqual(len(rest), len(set(rest)))
        modes = [c for c in layout.calls if c[0] == "operator" and c[1] == "bfacw.text_mode"]
        self.assertEqual([c[2]["depress"] for c in modes], [False, True])
        ids, layout = self._header(None)
        modes = [c for c in layout.calls if c[0] == "operator" and c[1] == "bfacw.text_mode"]
        self.assertEqual([c[2]["depress"] for c in modes], [True, False])

    def test_the_menu_is_labelled_by_mode_and_holds_the_insert_entry_in_captions_mode(self):
        _ids, layout = self._header("captions")
        self.assertEqual([c[2]["text"] for c in layout.calls if c[0] == "menu"], ["Captions"])
        _ids, layout = self._header(None)
        self.assertEqual([c[2]["text"] for c in layout.calls if c[0] == "menu"], ["Transcript"])
        self.ops.state_of = lambda text: {"scene": "S", "source": "x", "mode": "captions"}
        menu = _Layout()
        self.ops.BFACW_MT_text_document.draw(types.SimpleNamespace(layout=menu), self.ctx)
        named = [c[1] for c in menu.calls if c[0] == "operator"]
        self.assertIn("bfacw.captions_insert_at_playhead", named)
        self.assertNotIn("bfacw.transcript_make_captions", named)

    def test_a_narrow_header_keeps_apply_and_the_menu_only(self):
        self.ctx.region = types.SimpleNamespace(width=500)
        self.ctx.preferences = types.SimpleNamespace(system=types.SimpleNamespace(ui_scale=1.0))
        ids, layout = self._header("captions")
        self.assertEqual(ids, ["bfacw.transcript_apply"])
        self.assertEqual(len([c for c in layout.calls if c[0] == "menu"]), 1)

    def test_the_sidebar_in_captions_mode_draws_no_operator_but_the_toggles(self):
        self.ops.state_of = lambda text: {"scene": "S", "source": "x", "mode": "captions", "path": "S"}
        self.ops._is_pending = lambda text, state=None: False
        layout = _Layout()
        self.ops.BFACW_PT_transcript.draw(types.SimpleNamespace(layout=layout), self.ctx)
        self.assertEqual({c[1] for c in layout.calls if c[0] == "operator"}, {"bfacw.transcript_toggle"})


class TestTextToolsInTheSequencer(unittest.TestCase):

    NAMES = ("BFACW_OT_level_voice", "BFACW_OT_level_remove", "BFACW_OT_auto_captions", "BFACW_OT_open_transcript",
             "BFACW_OT_open_captions", "BFACW_OT_transcript_remove_fillers", "BFACW_OT_make_vertical")

    def setUp(self):
        bpy = _fake_bpy(False)
        for name in self.NAMES:
            setattr(bpy.types, name, type(name, (), {}))
        self.seq = _load_sequencer(bpy)

    def test_the_text_tools_are_one_group_between_separators(self):
        ids = [None if r is None else r[0] for r in self.seq._rows()]
        self.assertEqual(ids, [None, "bfacw.level_voice", "bfacw.level_remove",
                               None, "bfacw.auto_captions", "bfacw.open_transcript", "bfacw.open_captions",
                               "bfacw.transcript_remove_fillers", None, "bfacw.make_vertical"])

    def test_the_toolshelf_list_and_the_menu_draw_remove_filler_words_once_with_one_label_and_icon(self):
        entries = [e for e in self.seq._entries() if e is not self.seq.SEPARATOR]
        mine = [e for e in entries if e.operator == "bfacw.transcript_remove_fillers"]
        self.assertEqual(len(mine), 1)
        self.assertEqual((mine[0].text, mine[0].icon), ("Remove Filler Words", "remove_silences"))
        labels = {r[0]: r[2] for r in self.seq._rows() if r}
        self.assertEqual(labels["bfacw.open_transcript"], "Edit by Transcript")
        self.assertEqual(labels["bfacw.open_captions"], "Edit Captions")
        self.assertIn("bfacw.open_captions", self.seq.NO_DIALOG)
        self.assertNotIn("bfacw.transcript_remove_fillers", self.seq.NO_DIALOG)         # it opens its list: "..."


if __name__ == "__main__":
    unittest.main()
