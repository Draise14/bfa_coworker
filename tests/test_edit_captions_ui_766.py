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


class _Rec:
    """A row or the layout: records the operators and menus drawn in it, each row with its own ``enabled``."""

    def __init__(self, log=None):
        self.enabled = True
        self.log = log if log is not None else []

    def operator(self, idname, text="", **kw):
        self.log.append(("operator", idname, dict(kw, text=text), self.enabled))
        return types.SimpleNamespace()

    def menu(self, idname, **kw):
        self.log.append(("menu", idname, kw, self.enabled))

    def row(self, **_kw):
        return _Rec(self.log)

    column = box = row

    def separator(self):
        self.log.append(("separator",))

    def __getattr__(self, name):
        return lambda *a, **k: _Rec(self.log)


class TestHeaderByMode(unittest.TestCase):

    def setUp(self):
        self.ops = FB._load(FB._fake_bpy())
        self.text = types.SimpleNamespace(name="t")
        self.ops._context_text = lambda ctx: self.text
        self.ctx = types.SimpleNamespace(region=None, screen=types.SimpleNamespace(is_animation_playing=False),
                                         preferences=types.SimpleNamespace(system=types.SimpleNamespace(ui_scale=1.0)))

    def _header(self, mode, width=None):
        self.ops.state_of = lambda text: {"scene": "S", "source": "x", "mode": mode}
        self.ctx.region = None if width is None else types.SimpleNamespace(width=width)
        layout = _Rec()
        self.ops._draw_header(types.SimpleNamespace(layout=layout), self.ctx)
        return [c for c in layout.log if c[0] == "operator"], layout.log

    def test_captions_mode_has_insert_caption_and_transcript_mode_not(self):
        ids = [c[1] for c in self._header("captions")[0]]
        self.assertIn("bfacw.captions_insert_at_playhead", ids)
        ids = [c[1] for c in self._header(None)[0]]
        self.assertNotIn("bfacw.captions_insert_at_playhead", ids)

    def test_the_mode_switch_is_first_at_every_width_and_the_active_mode_is_pressed(self):
        for width in (None, 500, 1000, 2000):
            for mode, pressed in ((None, [True, False]), ("captions", [False, True])):
                ops, log = self._header(mode, width)
                self.assertEqual([c[1] for c in ops[:2]], ["bfacw.text_mode", "bfacw.text_mode"], (width, mode))
                self.assertEqual([c[2]["depress"] for c in ops[:2]], pressed)
                self.assertEqual(ops[2][1], "bfacw.transcript_apply")
                self.assertEqual(log[-1][0], "menu")

    def test_the_row_drops_out_by_width_but_never_the_switch_apply_and_the_menu(self):
        narrow = [c[1] for c in self._header("captions", 500)[0]]
        self.assertEqual(narrow, ["bfacw.text_mode", "bfacw.text_mode", "bfacw.transcript_apply"])
        medium = [c[1] for c in self._header("captions", 1000)[0]]
        self.assertGreater(len(medium), len(narrow))
        self.assertTrue(set(narrow) <= set(medium))
        labels = [c[2]["text"] for c in self._header(None, 2000)[0][:2]]
        self.assertEqual(labels, ["Edit by Transcript", "Edit Captions"])
        self.assertEqual([c[2]["text"] for c in self._header(None, 500)[0][:2]], ["", ""])

    def test_every_operator_is_in_the_row_at_most_once(self):
        for mode in (None, "captions"):
            ids = [c[1] for c in self._header(mode, 2000)[0] if c[1] != "bfacw.text_mode"]
            toggles = [c[2] for c in self._header(mode, 2000)[0] if c[1] == "bfacw.transcript_toggle"]
            self.assertEqual(len(ids), len(set(ids)) + len(toggles) - (1 if toggles else 0))

    def test_the_two_modes_have_their_own_icons(self):
        entries = [e for e in self.ops._entries(False) if e["kind"] == "mode"]
        self.assertEqual({e["wand"] for e in entries}, {"transcribe", "edit_captions"})
        self.assertEqual(len({e["icon"] for e in entries}), 2)

    def test_the_menu_is_labelled_by_mode(self):
        self.assertEqual([c[2]["text"] for c in self._header("captions")[1] if c[0] == "menu"], ["Captions"])
        self.assertEqual([c[2]["text"] for c in self._header(None)[1] if c[0] == "menu"], ["Transcript"])

    def _toggles(self, log):
        return [c[2].get("text") for c in log if c[0] == "operator" and c[1] == "bfacw.transcript_toggle"]

    def test_live_is_not_drawn_in_captions_mode_at_all_and_not_in_the_row_in_transcript_mode(self):
        """#770: Edit Captions has no Live (not greyed: hidden) in the header, the menu and the sidebar; in Edit by Transcript
        it is in the menu and the sidebar, not in the header's row."""
        for width in (2000, 1200, 700):
            ops, _ = self._header("captions", width)
            self.assertEqual([c for c in ops if c[1] == "bfacw.transcript_toggle"], [], width)
            ops, _ = self._header(None, width)
            self.assertEqual([c for c in ops if c[1] == "bfacw.transcript_toggle"], [], "no toggle button in the row")
        self.assertEqual([e["label"] for e in self.ops._entries(True) if e["kind"] == "toggle"], ["Follow"])
        self.assertEqual([e["label"] for e in self.ops._entries(False) if e["kind"] == "toggle"], ["Live", "Follow"])
        self.assertTrue(all(e["tier"] is None for e in self.ops._entries(False) if e["kind"] == "toggle"))
        for mode, expect in (("captions", ["Follow: on"]), (None, ["Live: off", "Follow: on"])):
            self.ops.state_of = lambda text, m=mode: {"scene": "S", "source": "x", "mode": m}
            menu = _Rec()
            self.ops.BFACW_MT_text_document.draw(types.SimpleNamespace(layout=menu), self.ctx)
            self.assertEqual(self._toggles(menu.log), expect, mode)
            self.assertFalse([c for c in menu.log if LIVE in str(c)], mode)
        for mode, expect in (("captions", ["Follow"]), (None, ["Live", "Follow"])):
            self.ops.state_of = lambda text, m=mode: {"scene": "S", "source": "x", "mode": m, "path": "S"}
            self.ops._is_pending = lambda text, state=None: False
            side = _Rec()
            self.ops.BFACW_PT_transcript.draw(types.SimpleNamespace(layout=side), self.ctx)
            self.assertEqual(self._toggles(side.log), expect, mode)
            self.assertFalse([c for c in side.log if LIVE in str(c)], mode)

    def test_the_row_of_each_mode_is_the_list_without_the_menu_only_entries(self):
        for mode, groups in (("captions", [["bfacw.text_mode", "bfacw.text_mode"],
                                           ["bfacw.transcript_apply", "bfacw.transcript_refresh"],
                                           ["bfacw.transcript_seek", "bfacw.transcript_jump_to_playhead"],
                                           ["bfacw.captions_insert_at_playhead"]]),
                             (None, [["bfacw.text_mode", "bfacw.text_mode"],
                                     ["bfacw.transcript_apply", "bfacw.transcript_refresh"],
                                     ["bfacw.transcript_seek", "bfacw.transcript_jump_to_playhead"]])):
            ids = [c[1] for c in self._header(mode, 2000)[0]]
            self.assertEqual(ids, [i for g in groups for i in g], mode)

    def test_the_menu_holds_every_entry_of_the_row_and_starts_with_the_two_modes_checked(self):
        for mode in (None, "captions"):
            self.ops.state_of = lambda text, m=mode: {"scene": "S", "source": "x", "mode": m}
            menu = _Rec()
            self.ops.BFACW_MT_text_document.draw(types.SimpleNamespace(layout=menu), self.ctx)
            ops = [c for c in menu.log if c[0] == "operator"]
            self.assertEqual([c[1] for c in ops[:2]], ["bfacw.text_mode", "bfacw.text_mode"])
            row = {c[1] for c in self._header(mode, 2000)[0]}
            self.assertTrue(row <= {c[1] for c in ops}, row - {c[1] for c in ops})
            entries = self.ops._entries(mode == "captions")
            self.assertEqual(len([c for c in ops]), len(entries))
            active = ops[1][2]["icon"] if mode == "captions" else ops[0][2]["icon"]
            other = ops[0][2]["icon"] if mode == "captions" else ops[1][2]["icon"]
            self.assertNotEqual(active, other)                          # the active one shows a checked box

    def test_the_sidebar_in_captions_mode_draws_no_operator_but_the_toggles(self):
        self.ops.state_of = lambda text: {"scene": "S", "source": "x", "mode": "captions", "path": "S"}
        self.ops._is_pending = lambda text, state=None: False
        side = _Rec()
        self.ops.BFACW_PT_transcript.draw(types.SimpleNamespace(layout=side), self.ctx)
        self.assertEqual({c[1] for c in side.log if c[0] == "operator"}, {"bfacw.transcript_toggle"})


LIVE = "Live is for Edit by Transcript; in Edit Captions press Apply"


class TestBadgePlacement(unittest.TestCase):

    def test_tags_sit_after_the_text_and_never_cover_it(self):
        tags = B.layout(["edited", "time"], 1000.0, 20.0, 1.0, lambda s: 6.0 * len(s))
        near = B.place(tags, 300.0, 1000.0, 8.0)
        self.assertAlmostEqual(near[-1]["x0"], 308.0)
        self.assertEqual([t["kind"] for t in near], ["edited", "time"])
        self.assertGreater(near[0]["x0"], near[-1]["x1"] - 1)           # still side by side, first kind rightmost
        width_one = tags[0]["x1"] - tags[0]["x0"]
        some = B.place(tags, 1000.0 - width_one - 8.0 - 1, 1000.0, 8.0)       # room for the first kind only
        self.assertEqual([t["kind"] for t in some], ["edited"])
        self.assertLessEqual(some[0]["x1"], 1000.0)
        self.assertEqual(B.place(tags, 990.0, 1000.0, 8.0), [])         # no room: none, rather than over the words
        self.assertEqual(B.place([], 10, 100, 5), [])

    def test_only_what_stops_apply_gets_the_red_edge_mark(self):
        for kind in ("bad_time", "end_before_start", "overlap", "no_room", "no_strip_room", "no_clip", "stale", "many_changes",
                     "no_audio"):
            self.assertIn(kind, B.BLOCKING, kind)
        for kind in ("new", "edited", "time", "split", "merged", "cut"):
            self.assertNotIn(kind, B.BLOCKING, kind)
        for kind in B.BLOCKING:
            self.assertIn(kind, B.KINDS)


class TestTextToolsInTheSequencer(unittest.TestCase):

    NAMES = ("BFACW_OT_level_voice", "BFACW_OT_level_remove", "BFACW_OT_transcribe", "BFACW_OT_auto_captions", "BFACW_OT_open_transcript",
             "BFACW_OT_open_captions", "BFACW_OT_transcript_remove_fillers", "BFACW_OT_make_vertical")

    def setUp(self):
        bpy = _fake_bpy(False)
        for name in self.NAMES:
            setattr(bpy.types, name, type(name, (), {}))
        self.seq = _load_sequencer(bpy)

    def test_the_text_tools_are_one_group_between_separators(self):
        ids = [None if r is None else r[0] for r in self.seq._rows()]
        self.assertEqual(ids, [None, "bfacw.level_voice", "bfacw.level_remove",
                               None, "bfacw.transcribe", "bfacw.auto_captions", "bfacw.open_transcript", "bfacw.open_captions",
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
