# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #742: where Coworker's video panels sit, bpy-free.

1. Bforartists with its toolshelf tabs on: Video, Reframe, Zoom To and Highlights (the buttons) are in the left toolshelf,
   in the tab "Strip", after Bforartists' own panels; Blender and Bforartists with the tabs off keep them in the sidebar's
   Coworker tab.  The poll of each panel in each view type, tabs on / off / absent.
2. The Highlights buttons are one list for the toolshelf; the sidebar panel keeps the list of picks and says where the
   button is; Find Highlights (and Stop while a search runs) is in the Strip menu.
3. The Strip menu in the Preview alone shows what works there, no entry twice in one menu.

Run with::

    python -m unittest discover -s tests -p "test_video_places_742.py" -v
"""

__all__ = ()

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

import test_wand_remove_silences as W

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = "bfacw_places_742_pkg"
VIEWS = frozenset({"SEQUENCER", "SEQUENCER_PREVIEW"})


def _import(name: str):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(_PKG + "." + name)


places = _import("wand.panel_places")
entries = _import("wand.reframe_entries")


def _class_node(relative: str, name: str) -> ast.ClassDef:
    tree = ast.parse((_ADDON / relative).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == name)


def _attr(relative: str, name: str, attr: str) -> str:
    node = next(s for s in _class_node(relative, name).body
                if isinstance(s, ast.Assign) and any(getattr(t, "id", "") == attr for t in s.targets))
    return ast.unparse(node.value)


def _poll_of(relative: str, name: str, namespace: dict):
    node = next(n for n in _class_node(relative, name).body if isinstance(n, ast.FunctionDef) and n.name == "poll")
    node.decorator_list = []
    exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), relative, "exec"), namespace)  # pylint: disable=exec-used
    return namespace["poll"]


def _ctx(view, tabs):
    space = SimpleNamespace(view_type=view)
    if tabs is not None:
        space.show_toolshelf_tabs = tabs
    return SimpleNamespace(space_data=space)


# (file, toolshelf class, sidebar class, views of the panel)
_PANELS = {
    "video": ("wand/sequencer.py", "COWORKER_PT_sequencer_toolshelf", "COWORKER_PT_sequencer_sidebar", VIEWS),
    "reframe": ("reframe_layouts.py", "BFACW_PT_reframe_toolshelf", "BFACW_PT_reframe_sidebar", entries.PREVIEW_VIEWS),
    "zoom_to": ("reframe_layouts.py", "BFACW_PT_zoom_to_toolshelf", "BFACW_PT_zoom_to_sidebar", entries.PREVIEW_VIEWS),
    "highlights": ("highlight_picks_ops.py", "BFACW_PT_highlights_toolshelf", "BFACW_PT_highlights", VIEWS),
}


def _polls(key, view, tabs, part=None):
    relative, shelf, sidebar, views = _PANELS[key]
    ns = {"places": places, "re_entries": entries, "VIEWS": VIEWS, "Any": object,
          "_active_part": lambda context: (None, part),
          "_seq": SimpleNamespace(sequencer_scene=lambda context: object())}
    ctx = _ctx(view, tabs)
    return (bool(_poll_of(relative, shelf, dict(ns))(None, ctx)), bool(_poll_of(relative, sidebar, dict(ns))(None, ctx)))


class TestPlaces(unittest.TestCase):

    def test_the_tab_is_strip_and_the_sidebar_tab_is_coworker(self):
        self.assertEqual(places.SHELF_CATEGORY, "Strip")
        self.assertEqual(places.SIDEBAR_CATEGORY, "Coworker")

    def test_every_toolshelf_panel_is_in_the_strip_tab_after_bforartists_own_panels(self):
        for key, (relative, shelf, sidebar, _views) in _PANELS.items():
            self.assertEqual(_attr(relative, shelf, "bl_region_type").strip("'\""), "TOOLS", key)
            self.assertEqual(_attr(relative, shelf, "bl_category"), "places.SHELF_CATEGORY", key)
            self.assertEqual(_attr(relative, shelf, "bl_order"), "places.SHELF_ORDER['{:s}']".format(key), key)
            self.assertEqual(_attr(relative, sidebar, "bl_category"), "places.SIDEBAR_CATEGORY", key)
            self.assertEqual(_attr(relative, sidebar, "bl_region_type").strip("'\""), "UI", key)
        # Bforartists' own Strip-tab panels have order 0 and are registered first; ours come after, in this order
        orders = places.SHELF_ORDER
        self.assertTrue(all(v > 0 for v in orders.values()))
        self.assertEqual(sorted(orders, key=orders.get), ["video", "reframe", "zoom_to", "highlights"])

    def test_tabs_on_the_buttons_are_in_the_toolshelf_in_the_views_of_each_panel(self):
        for key, (_r, _s, _b, views) in _PANELS.items():
            for view in ("SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW"):
                shelf, sidebar = _polls(key, view, True)
                self.assertEqual(shelf, view in views, (key, view))
                if key == "highlights":
                    self.assertEqual(sidebar, view in views, "the list of picks stays in the sidebar")
                else:
                    self.assertFalse(sidebar, (key, view))

    def test_tabs_off_and_blender_everything_is_in_the_sidebar(self):
        for key, (_r, _s, _b, views) in _PANELS.items():
            for tabs in (False, None):            # None: Blender's space has no show_toolshelf_tabs
                for view in ("SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW", ""):
                    self.assertEqual(_polls(key, view, tabs), (False, view in views), (key, view, tabs))

    def test_the_sliders_keep_the_sidebar_box_while_a_split_part_is_active(self):
        self.assertEqual(_polls("reframe", "SEQUENCER", True, part=object()), (True, True))
        self.assertEqual(_polls("reframe", "PREVIEW", True, part=object()), (True, True))
        self.assertEqual(_polls("zoom_to", "PREVIEW", True, part=object()), (True, False))

    def test_the_video_panel_stays_out_of_the_preview_alone_the_others_do_not(self):
        self.assertEqual(_polls("video", "PREVIEW", True), (False, False))
        self.assertEqual(_polls("reframe", "PREVIEW", True)[0], True)
        self.assertEqual(_polls("zoom_to", "PREVIEW", True)[0], True)
        self.assertEqual(_polls("highlights", "PREVIEW", True), (False, False))      # it needs a timeline

    def test_the_toolshelf_classes_are_only_registered_where_bforartists_has_tabs(self):
        for relative in ("reframe_layouts.py", "highlight_picks_ops.py", "wand/sequencer.py"):
            text = (_ADDON / relative).read_text(encoding="utf-8")
            self.assertIn("_has_toolshelf_tabs()", text, relative)


class TestHighlights(unittest.TestCase):

    def _ns(self):
        ns = {"Any": object, "safe_icon": lambda name: "B:" + name}
        tree = ast.parse((_ADDON / "highlight_picks_ops.py").read_text(encoding="utf-8"))
        for node in tree.body:
            if getattr(node, "name", "") in ("HighlightButton", "action_buttons", "_hint"):
                exec(compile(ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[])), "hl", "exec"), ns)  # pylint: disable=exec-used
        return ns

    def test_the_action_buttons_in_order(self):
        make = self._ns()["action_buttons"]
        shown = lambda *a: [(b.text, b.operator) for b in make(*a) if b.poll]            # noqa: E731
        self.assertEqual(shown(False, False, False), [("Find Highlights...", "bfacw.highlights_find")])
        self.assertEqual([t for t, _o in shown(True, False, False)], ["Find Highlights...", "Stop"])
        self.assertEqual([t for t, _o in shown(False, True, False)], ["Find Highlights...", "Check Picks", "Markers"])
        self.assertEqual([t for t, _o in shown(True, True, True)], ["Find Highlights...", "Stop", "Check Picks", "Markers"])
        self.assertTrue(make(False, True, True)[3].depress)
        self.assertFalse(make(False, True, False)[3].depress)

    def test_the_buttons_draw_for_draw_entries_icon_only_when_narrow(self):
        ns = self._ns()
        log = []
        layout = SimpleNamespace(operator=lambda idname, **kw: log.append((idname, kw)))
        for button in ns["action_buttons"](False, True, True):
            button.draw(layout, as_icon=True)
        self.assertEqual([kw["text"] for _i, kw in log], ["", "", ""])
        self.assertEqual(log[0][1]["icon"], "B:VIEWZOOM")

    def test_the_empty_panel_says_where_the_button_is(self):
        hint = self._ns()["_hint"]
        self.assertIn("toolshelf", hint(True))
        self.assertIn("Strip", hint(True))
        self.assertNotIn("toolshelf", hint(False))
        self.assertLess(len(hint(True)), 200)               # short: where it is, and what it does

    def test_the_sidebar_panel_draws_no_buttons_when_the_toolshelf_has_them(self):
        text = (_ADDON / "highlight_picks_ops.py").read_text(encoding="utf-8")
        draw = text[text.index("def _draw_panel"):text.index("class BFACW_PT_highlights(Panel)")]
        self.assertEqual(draw.count("if buttons:"), 3)          # Find, Stop and Markers / Check
        self.assertIn("buttons=not places.tabs_on(context.space_data)", text)
        for op in ("highlights_preview", "highlights_make_short", "highlights_dismiss"):
            self.assertIn(op, text[text.index("def _draw_pick"):text.index("def _draw_panel")])
            self.assertNotIn(op, draw)       # the per-pick buttons are in _draw_pick, drawn in both modes


def _fake_types(bpy):
    for name in ("BFACW_OT_make_vertical", "BFACW_OT_auto_captions", "BFACW_OT_level_voice", "BFACW_OT_make_chapters",
                 "BFACW_OT_open_transcript", "BFACW_OT_level_remove", "BFACW_MT_captions", "BFACW_MT_reframe",
                 "BFACW_MT_reframe_layout", "BFACW_OT_highlights_find", "BFACW_OT_highlights_stop"):
        setattr(bpy.types, name, type(name, (), {}))


class _Layout:
    operator_context = ""

    def __init__(self):
        self.calls = []

    def separator(self, **_kw):
        self.calls.append(("separator", ""))

    def operator(self, idname, **kw):
        self.calls.append(("operator", idname, kw.get("text")))
        return SimpleNamespace()

    def menu(self, menu_id, **kw):
        self.calls.append(("menu", menu_id))


class TestStripMenu(unittest.TestCase):

    def setUp(self):
        bpy = W._fake_bpy(True)
        _fake_types(bpy)
        self.seq = W._load_sequencer(bpy)
        self.module = self.seq.__package__.rpartition(".")[0] + ".highlight_picks_ops"

    def tearDown(self):
        sys.modules.pop(self.module, None)

    def _draw(self, view, running=False):
        sys.modules[self.module] = SimpleNamespace(_JOB={"running": running})
        layout = _Layout()
        self.seq._draw_strip_menu(SimpleNamespace(layout=layout), _ctx(view, True))
        return [c for c in layout.calls if c[0] != "separator"]

    def test_the_preview_alone_shows_make_vertical_and_the_two_reframe_menus(self):
        calls = self._draw("PREVIEW")
        self.assertEqual(calls, [("operator", "bfacw.make_vertical", "Make Vertical..."),
                                 ("menu", "BFACW_MT_reframe"), ("menu", "BFACW_MT_reframe_layout")])

    def test_both_timeline_views_have_find_highlights_once(self):
        for view in ("SEQUENCER", "SEQUENCER_PREVIEW"):
            calls = self._draw(view)
            self.assertEqual([c for c in calls if c[1] == "bfacw.highlights_find"],
                             [("operator", "bfacw.highlights_find", "Find Highlights...")], view)
            self.assertNotIn("bfacw.highlights_stop", [c[1] for c in calls], "Stop only while a search runs")
            self.assertIn(("menu", "BFACW_MT_reframe"), calls)
            self.assertIn(("operator", "bfacw.make_vertical", "Make Vertical..."), calls)

    def test_stop_while_a_search_runs(self):
        calls = self._draw("SEQUENCER", running=True)
        names = [c[1] for c in calls]
        self.assertEqual(names.count("bfacw.highlights_stop"), 1)
        self.assertEqual(names.index("bfacw.highlights_stop"), names.index("bfacw.highlights_find") + 1)

    def test_no_entry_twice_in_one_menu(self):
        for view in ("SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW"):
            for running in (False, True):
                calls = self._draw(view, running)
                self.assertEqual(len(calls), len(set(calls)), (view, running))

    def test_other_views_show_nothing(self):
        layout = _Layout()
        sys.modules[self.module] = SimpleNamespace(_JOB={"running": False})
        self.seq._draw_strip_menu(SimpleNamespace(layout=layout), _ctx("", True))
        self.assertEqual(layout.calls, [])


if __name__ == "__main__":
    unittest.main()
