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
ME = _import("wand.marker_entries")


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


# key: (file, toolshelf class, sidebar class, views, (toolshelf category, order), (sidebar category, order)) as the
# expressions the classes assign
_PANELS = {
    "video": ("wand/sequencer.py", "COWORKER_PT_sequencer_toolshelf", "COWORKER_PT_sequencer_sidebar", VIEWS,
              ("SHELF_CATEGORY", "SHELF_ORDER['video']"), ("SIDEBAR_CATEGORY", "SIDEBAR_ORDER['video']")),
    "pan_zoom": ("reframe_layouts.py", "BFACW_PT_pan_zoom_toolshelf", "BFACW_PT_pan_zoom_sidebar", entries.PREVIEW_VIEWS,
                 ("SHELF_CATEGORY", "SHELF_ORDER['pan_zoom']"), ("TOOL_CATEGORY", "TOOL_ORDER['pan_zoom']")),
    "reframe": ("reframe_layouts.py", "BFACW_PT_reframe_toolshelf", "BFACW_PT_reframe_sidebar", entries.PREVIEW_VIEWS,
                ("SHELF_CATEGORY", "SHELF_ORDER['reframe']"), ("TOOL_CATEGORY", "TOOL_ORDER['reframe']")),
    "zoom_to": ("reframe_layouts.py", "BFACW_PT_zoom_to_toolshelf", "BFACW_PT_zoom_to_sidebar", entries.PREVIEW_VIEWS,
                ("SHELF_CATEGORY", "SHELF_ORDER['zoom_to']"), ("TOOL_CATEGORY", "TOOL_ORDER['zoom_to']")),
    "marker": ("highlight_picks_ops.py", "BFACW_PT_marker_toolshelf", "BFACW_PT_marker_sidebar", VIEWS,
               ("MARKER_CATEGORY", "MARKER_ORDER['buttons']"), ("MARKER_CATEGORY", "MARKER_ORDER['buttons']")),
}


def _ns(part=None):
    return {"places": places, "re_entries": entries, "VIEWS": VIEWS, "Any": object,
            "_active_part": lambda context: (None, part),
            "_seq": SimpleNamespace(sequencer_scene=lambda context: object())}


def _polls(key, view, tabs, part=None):
    relative, shelf, sidebar, _views = _PANELS[key][:4]
    ctx = _ctx(view, tabs)
    return (bool(_poll_of(relative, shelf, _ns(part))(None, ctx)), bool(_poll_of(relative, sidebar, _ns(part))(None, ctx)))


def _picks_poll(view, tabs):
    return bool(_poll_of("highlight_picks_ops.py", "BFACW_PT_highlights", _ns())(None, _ctx(view, tabs)))


class TestPlaces(unittest.TestCase):

    def test_the_tabs(self):
        self.assertEqual(places.SHELF_CATEGORY, "Strip")           # the toolshelf tab of what is done to strips
        self.assertEqual(places.SIDEBAR_CATEGORY, "Coworker")
        self.assertEqual(places.TOOL_CATEGORY, "Tool")             # Reframe's properties and Zoom To
        self.assertEqual(places.MARKER_CATEGORY, "Marker")         # the Marker menu's name, in the sidebar and the toolshelf
        self.assertTrue(all(v > 0 for v in places.TOOL_ORDER.values()))       # after the editor's own Active Tool panel
        self.assertLess(places.TOOL_ORDER["pan_zoom"], places.TOOL_ORDER["reframe"])     # #759: right above Reframe
        self.assertLess(places.TOOL_ORDER["reframe"], places.TOOL_ORDER["zoom_to"])
        self.assertNotIn("reframe", places.SIDEBAR_ORDER)
        self.assertLess(places.MARKER_ORDER["buttons"], places.MARKER_ORDER["highlights"])

    def test_every_panel_is_in_its_tab_after_bforartists_own_panels(self):
        for key, (relative, shelf, sidebar, _views, (shelf_cat, shelf_order), (side_cat, side_order)) in _PANELS.items():
            self.assertEqual(_attr(relative, shelf, "bl_region_type").strip("'\""), "TOOLS", key)
            self.assertEqual(_attr(relative, shelf, "bl_category"), "places." + shelf_cat, key)
            self.assertEqual(_attr(relative, shelf, "bl_order"), "places." + shelf_order, key)
            self.assertEqual(_attr(relative, sidebar, "bl_region_type").strip("'\""), "UI", key)
            self.assertEqual(_attr(relative, sidebar, "bl_category"), "places." + side_cat, key)
            self.assertEqual(_attr(relative, sidebar, "bl_order"), "places." + side_order, key)
        # the picks are in the sidebar's Marker tab, under the buttons
        self.assertEqual(_attr("highlight_picks_ops.py", "BFACW_PT_highlights", "bl_category"), "places.MARKER_CATEGORY")
        self.assertEqual(_attr("highlight_picks_ops.py", "BFACW_PT_highlights", "bl_order"), "places.MARKER_ORDER['highlights']")
        # Bforartists' own Strip-tab panels have order 0 and are registered first; ours come after, in this order
        orders = places.SHELF_ORDER
        self.assertTrue(all(v > 0 for v in orders.values()))
        self.assertEqual(sorted(orders, key=orders.get), ["video", "pan_zoom", "reframe", "zoom_to"])

    def test_tabs_on_the_buttons_are_in_the_toolshelf_in_the_views_of_each_panel(self):
        for key, spec in _PANELS.items():
            for view in ("SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW"):
                shelf, sidebar = _polls(key, view, True)
                self.assertEqual(shelf, view in spec[3], (key, view))
                self.assertFalse(sidebar, (key, view))

    def test_tabs_off_and_blender_everything_is_in_the_sidebar(self):
        for key, spec in _PANELS.items():
            for tabs in (False, None):            # None: Blender's space has no show_toolshelf_tabs
                for view in ("SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW", ""):
                    self.assertEqual(_polls(key, view, tabs), (False, view in spec[3]), (key, view, tabs))

    def test_the_picks_are_in_the_marker_tab_where_the_timeline_is_whatever_the_tabs(self):
        for tabs in (True, False, None):
            for view, shown in (("SEQUENCER", True), ("SEQUENCER_PREVIEW", True), ("PREVIEW", False), ("", False)):
                self.assertEqual(_picks_poll(view, tabs), shown, (view, tabs))

    def test_the_sliders_keep_the_sidebar_box_while_a_split_part_is_active(self):
        self.assertEqual(_polls("reframe", "SEQUENCER", True, part=object()), (True, True))
        self.assertEqual(_polls("reframe", "PREVIEW", True, part=object()), (True, True))
        self.assertEqual(_polls("zoom_to", "PREVIEW", True, part=object()), (True, False))

    def test_video_and_marker_stay_out_of_the_preview_alone_reframe_and_zoom_to_do_not(self):
        self.assertEqual(_polls("video", "PREVIEW", True), (False, False))
        self.assertEqual(_polls("marker", "PREVIEW", True), (False, False))         # they need a timeline
        self.assertEqual(_polls("marker", "PREVIEW", False), (False, False))
        self.assertEqual(_polls("reframe", "PREVIEW", True)[0], True)
        self.assertEqual(_polls("zoom_to", "PREVIEW", True)[0], True)

    def test_the_toolshelf_classes_are_only_registered_where_bforartists_has_tabs(self):
        for relative in ("reframe_layouts.py", "highlight_picks_ops.py", "wand/sequencer.py"):
            text = (_ADDON / relative).read_text(encoding="utf-8")
            self.assertIn("_has_toolshelf_tabs()", text, relative)


class TestZoomToSubPanels(unittest.TestCase):
    """Zoom To is a parent panel with one sub-panel per zoom, the pattern of Bforartists' UV toolshelf panels."""

    SOURCE = "reframe_layouts.py"

    def _zooms(self):
        tree = ast.parse((_ADDON / "reframe_zoom.py").read_text(encoding="utf-8"))
        node = next(n for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "ZOOMS")
        return [(z[0], z[1]) for z in ast.literal_eval(node.value)]

    def _children(self, region):
        tree = ast.parse((_ADDON / self.SOURCE).read_text(encoding="utf-8"))
        out = []
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name.startswith("BFACW_PT_zoom_to_") and node.name.endswith(region):
                attrs = {t.id: ast.unparse(s.value) for s in node.body if isinstance(s, ast.Assign)
                         for t in s.targets if isinstance(t, ast.Name)}
                out.append((node.name, attrs))
        return out

    def test_one_sub_panel_per_zoom_with_its_parent_and_label(self):
        zooms = self._zooms()
        for region, parent in (("sidebar", "BFACW_PT_zoom_to_sidebar"), ("toolshelf", "BFACW_PT_zoom_to_toolshelf")):
            children = [c for c in self._children(region) if c[0] != parent]
            self.assertEqual([a["zoom"] for _n, a in children], ["'{:s}'".format(z[0]) for z in zooms], region)
            self.assertEqual([a["bl_label"] for _n, a in children], ["'{:s}'".format(z[1]) for z in zooms], region)
            for _name, attrs in children:
                self.assertEqual(attrs["bl_parent_id"], "'{:s}'".format(parent))

    def test_options_follow_the_uv_toolshelf_and_the_last_sub_panel_starts_closed(self):
        shelf = {n: a for n, a in self._children("toolshelf")}
        self.assertEqual(shelf["BFACW_PT_zoom_to_toolshelf"]["bl_options"], "{'HIDE_BG'}")
        self.assertEqual(shelf["BFACW_PT_zoom_to_2x_toolshelf"]["bl_options"], "{'HIDE_BG'}")
        self.assertEqual(shelf["BFACW_PT_zoom_to_15x_toolshelf"]["bl_options"], "{'HIDE_BG', 'DEFAULT_CLOSED'}")
        side = {n: a for n, a in self._children("sidebar")}
        self.assertNotIn("bl_options", side["BFACW_PT_zoom_to_2x_sidebar"])
        self.assertEqual(side["BFACW_PT_zoom_to_15x_sidebar"]["bl_options"], "{'DEFAULT_CLOSED'}")

    def test_the_sub_panels_poll_like_their_parent_and_are_registered_after_it(self):
        for key, view_tabs in (("toolshelf", True), ("sidebar", False)):
            for view in ("SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW", ""):
                for tabs in (True, False, None):
                    ns = _ns()
                    ns.update({"_zoom_poll_shelf": lambda c: places.shelf_poll(c.space_data, entries.PREVIEW_VIEWS),
                               "_zoom_poll_sidebar": lambda c: places.sidebar_poll(c.space_data, entries.PREVIEW_VIEWS)})
                    parent = _poll_of(self.SOURCE, "BFACW_PT_zoom_to_" + key, dict(ns))(None, _ctx(view, tabs))
                    for name in ("BFACW_PT_zoom_to_2x_" + key, "BFACW_PT_zoom_to_15x_" + key):
                        self.assertEqual(bool(_poll_of(self.SOURCE, name, dict(ns))(None, _ctx(view, tabs))), bool(parent),
                                         (name, view, tabs))
        text = (_ADDON / self.SOURCE).read_text(encoding="utf-8")
        order = text[text.index("_CLASSES = ("):text.index("_DONE:")]
        for parent, child in (("BFACW_PT_zoom_to_sidebar", "BFACW_PT_zoom_to_2x_sidebar"),
                              ("BFACW_PT_zoom_to_toolshelf", "BFACW_PT_zoom_to_2x_toolshelf")):
            self.assertLess(order.index(parent), order.index(child))


class _Rec:
    """A UILayout stand-in recording operators (id, text, depress) and labels, through rows, columns and boxes."""

    def __init__(self, log=None):
        self.log = [] if log is None else log
        self.scale_y = 1.0

    def row(self, align=False):
        return _Rec(self.log)

    column = box = row

    def separator(self, **_kw):
        pass

    def label(self, text="", icon="NONE", **_kw):
        self.log.append(("label", text))

    def operator(self, idname, text="", icon="NONE", depress=False, icon_value=0, **_kw):
        self.log.append(("operator", idname, text, depress, icon_value or icon))
        return types.SimpleNamespace()


def _raw_pick(i):
    return {"id": "p%d" % i, "title": "Pick %d" % i, "start": 240 + 1000 * i, "end": 1500 + 1000 * i,
            "seconds": 50.0, "reason": "Because.", "first_word": {"media": "m", "i": 0},
            "last_word": {"media": "m", "i": 1}, "state": "ok"}


class TestMarkerEntries(unittest.TestCase):
    """The Marker entries (Make Chapters, Find Highlights..., Stop, Check Picks, Markers) are one list for the header's
    Marker menu, the toolshelf's Marker tab and the sidebar's Marker tab."""

    def setUp(self):
        import test_highlight_picks_614 as P614
        saved = ME.icons.icon_id, ME._blender_icon
        ME.icons.icon_id = lambda name: 0
        ME._blender_icon = lambda name: "B:" + name
        self.addCleanup(lambda: (setattr(ME.icons, "icon_id", saved[0]), setattr(ME, "_blender_icon", saved[1])))
        self.bpy = P614._fake_bpy()
        for name in ("BFACW_OT_make_chapters", "BFACW_OT_highlights_find", "BFACW_OT_highlights_stop",
                     "BFACW_OT_highlights_check", "BFACW_OT_highlights_markers"):
            setattr(self.bpy.types, name, type(name, (), {}))
        self.ops = P614._load_ops(self.bpy)
        self.scene = P614._Scene()
        self.bpy.data.scenes["Scene"] = self.scene

    def _ctx(self, tabs, view="SEQUENCER"):
        space = SimpleNamespace(view_type=view, show_toolshelf_tabs=tabs)
        return SimpleNamespace(sequencer_scene=self.scene, scene=self.scene, workspace=None, space_data=space,
                               region=SimpleNamespace(width=300))

    def _picks(self, n=2, markers=False):
        store = self.ops.hp.empty()
        store["picks"] = [self.ops.hp._pick(_raw_pick(i)) for i in range(n)]
        store["markers_on"] = markers
        store["found"] = {"edit": self.ops.edit_signature(self.scene)}
        self.ops.save(self.scene, store)

    def _ids(self, **kw):
        return [e.id for e in ME.rows(**kw)]

    def test_the_list_and_its_order(self):
        self.assertEqual(self._ids(), ["chapters", "find"])
        self.assertEqual(self._ids(running=True), ["chapters", "find", "stop"])
        self.assertEqual(self._ids(picks=True), ["chapters", "find", "check", "markers"])
        self.assertEqual(self._ids(running=True, picks=True), ["chapters", "find", "stop", "check", "markers"])
        self.assertEqual([e.label for e in ME.ENTRIES],
                         ["Make Chapters...", "Find Highlights...", "Stop Find Highlights", "Check Picks", "Markers"])
        self.assertEqual([e.operator for e in ME.ENTRIES], list(ME.OPERATORS))
        self.assertEqual(len({e.fallback for e in ME.ENTRIES}), len(ME.ENTRIES))      # one icon each, none repeated

    def test_an_entry_of_a_module_that_is_not_registered_is_left_out(self):
        self.assertEqual([e.id for e in ME.rows(picks=True, registered=lambda cls: cls != "BFACW_OT_make_chapters")],
                         ["find", "check", "markers"])

    def test_the_section_the_toolshelf_and_the_sidebar_draw_the_same_labels_icons_and_order(self):
        for running, picks in ((False, False), (True, False), (False, True), (True, True)):
            shown = ME.rows(running, picks)
            menu = _Rec()
            ME.draw_section(menu, shown, markers_on=True)
            shelf = _Rec()
            ME.draw_toolshelf(shelf, None, shown, True, tools=SimpleNamespace())           # the plain column
            self.assertEqual(menu.log, shelf.log)
            self.assertEqual([row[1] for row in menu.log], [e.operator for e in shown])
            self.assertEqual([row[2] for row in menu.log], [e.label for e in shown])
            self.assertEqual(len({row[1] for row in menu.log}), len(menu.log))             # each entry once

    def test_narrow_toolshelf_is_icons_only_and_markers_is_pressed_when_on(self):
        seen = []
        ME.draw_toolshelf(_Rec(), None, ME.rows(picks=True), True,
                          tools=SimpleNamespace(draw_entries=lambda layout, ctx, buttons: seen.extend(buttons)))
        narrow, wide = _Rec(), _Rec()
        for button in seen:
            button.draw(narrow, as_icon=True)
            button.draw(wide, as_icon=False)
        self.assertEqual([row[2] for row in narrow.log], [""] * 4)
        self.assertEqual([row[3] for row in wide.log], [False, False, False, True])        # only Markers is pressed

    def test_the_panels_draw_what_the_state_says(self):
        self._picks(markers=True)
        shelf = _Rec()
        self.ops.BFACW_PT_marker_toolshelf.draw(SimpleNamespace(layout=shelf), self._ctx(True))
        self.assertEqual([row[1] for row in shelf.log],
                         ["bfacw.make_chapters", "bfacw.highlights_find", "bfacw.highlights_check", "bfacw.highlights_markers"])
        side = _Rec()
        self.ops.BFACW_PT_marker_sidebar.draw(SimpleNamespace(layout=side), self._ctx(False))
        self.assertEqual(side.log, shelf.log)
        self.ops._JOB["running"] = True
        try:
            side = _Rec()
            self.ops.BFACW_PT_marker_sidebar.draw(SimpleNamespace(layout=side), self._ctx(False))
            self.assertEqual([row[1] for row in side.log][:3],
                             ["bfacw.make_chapters", "bfacw.highlights_find", "bfacw.highlights_stop"])
        finally:
            self.ops._reset_job()

    def test_the_picks_panel_has_the_list_and_its_buttons_and_none_of_the_marker_buttons(self):
        self._picks()
        for tabs in (True, False):
            rec = _Rec()
            self.ops.BFACW_PT_highlights.draw(SimpleNamespace(layout=rec), self._ctx(tabs))
            ids = [row[1] for row in rec.log if row[0] == "operator"]
            self.assertEqual(ids, ["bfacw.highlights_preview", "bfacw.highlights_make_short",
                                   "bfacw.highlights_dismiss"] * 2, tabs)

    def test_the_empty_picks_panel_says_where_the_button_is(self):
        for tabs, words in ((True, ("Marker menu", "Marker tab")), (False, ("above", "Marker menu"))):
            rec = _Rec()
            self.ops.BFACW_PT_highlights.draw(SimpleNamespace(layout=rec), self._ctx(tabs))
            text = " ".join(row[1] for row in rec.log if row[0] == "label")
            for word in words:
                self.assertIn(word, text, tabs)
            self.assertNotIn("Strip", text)
        self.scene.sequence_editor = None            # no strips: the picks panel says so, once
        rec = _Rec()
        self.ops.BFACW_PT_highlights.draw(SimpleNamespace(layout=rec), self._ctx(True))
        self.assertEqual([row[1] for row in rec.log], ["No strips in this scene yet"])

    def test_the_status_line_and_the_tools_point_to_the_marker_menu(self):
        self.assertEqual(self.ops._PROGRESS.hint, "Stop: Marker menu.")
        text = (_ADDON / "highlight_tools.py").read_text(encoding="utf-8")
        self.assertIn("Stop in the Marker menu.", text)


def _fake_types(bpy):
    for name in ("BFACW_OT_make_vertical", "BFACW_OT_transcribe", "BFACW_OT_auto_captions", "BFACW_OT_level_voice", "BFACW_OT_make_chapters",
                 "BFACW_OT_open_transcript", "BFACW_OT_level_remove", "BFACW_MT_captions", "BFACW_MT_reframe",
                 "BFACW_MT_reframe_layout", "BFACW_OT_highlights_find", "BFACW_OT_highlights_stop",
                 "BFACW_OT_highlights_check", "BFACW_OT_highlights_markers"):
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


class TestMenus(unittest.TestCase):

    def setUp(self):
        bpy = W._fake_bpy(True)
        _fake_types(bpy)
        bpy.types.SEQUENCER_MT_marker = type(bpy.types.SEQUENCER_MT_strip)()
        self.bpy = bpy
        self.seq = W._load_sequencer(bpy)
        self.module = self.seq.__package__.rpartition(".")[0] + ".highlight_picks_ops"

    def tearDown(self):
        sys.modules.pop(self.module, None)

    def _state(self, running=False, picks=False, markers=False):
        sys.modules[self.module] = SimpleNamespace(marker_state=lambda context: (running, picks, markers))

    def _strip(self, view):
        layout = _Layout()
        self.seq._draw_strip_menu(SimpleNamespace(layout=layout), _ctx(view, True))
        return [c for c in layout.calls if c[0] != "separator"]

    def _marker(self, view, **state):
        self._state(**state)
        layout = _Layout()
        self.seq._draw_marker_menu(SimpleNamespace(layout=layout), _ctx(view, True))
        return [c for c in layout.calls if c[0] != "separator"]

    def test_the_preview_alone_shows_make_vertical_and_the_two_reframe_menus(self):
        self.assertEqual(self._strip("PREVIEW"), [("operator", "bfacw.make_vertical", "Make Vertical..."),
                                                  ("menu", "BFACW_MT_reframe"), ("menu", "BFACW_MT_reframe_layout")])

    def test_the_strip_menu_has_what_is_done_to_strips_and_none_of_the_marker_entries(self):
        for view in ("SEQUENCER", "SEQUENCER_PREVIEW"):
            calls = self._strip(view)
            names = [c[1] for c in calls]
            for gone in ("bfacw.make_chapters", "bfacw.highlights_find", "bfacw.highlights_stop"):
                self.assertNotIn(gone, names, (view, gone))
            self.assertIn(("menu", "BFACW_MT_reframe"), calls)
            self.assertIn(("operator", "bfacw.make_vertical", "Make Vertical..."), calls)
            self.assertEqual(len(calls), len(set(calls)), view)
        self.assertNotIn("Make Chapters", [row[2] for row in self.seq.OTHERS])

    def test_the_marker_menu_section_is_in_both_timeline_views_only(self):
        for view in ("SEQUENCER", "SEQUENCER_PREVIEW"):
            calls = self._marker(view)
            self.assertEqual(calls, [("operator", "bfacw.make_chapters", "Make Chapters..."),
                                     ("operator", "bfacw.highlights_find", "Find Highlights...")], view)
        for view in ("PREVIEW", ""):
            self.assertEqual(self._marker(view), [], view)

    def test_the_marker_menu_shows_stop_while_running_and_check_and_markers_with_picks(self):
        names = [c[1] for c in self._marker("SEQUENCER", running=True, picks=True)]
        self.assertEqual(names, ["bfacw.make_chapters", "bfacw.highlights_find", "bfacw.highlights_stop",
                                 "bfacw.highlights_check", "bfacw.highlights_markers"])

    def test_the_marker_menu_is_hooked_and_unhooked(self):
        menu = self.bpy.types.SEQUENCER_MT_marker
        self.seq.register()
        self.assertEqual(menu.funcs, [self.seq._draw_marker_menu])
        self.seq.unregister()
        self.assertEqual(menu.funcs, [])

    def test_no_entry_is_in_two_menus(self):
        for view in ("SEQUENCER", "SEQUENCER_PREVIEW"):
            strip = {c[1] for c in self._strip(view)}
            marker = {c[1] for c in self._marker(view, running=True, picks=True)}
            self.assertEqual(strip & marker, set(), view)

    def test_other_views_show_nothing(self):
        layout = _Layout()
        self._state()
        self.seq._draw_strip_menu(SimpleNamespace(layout=layout), _ctx("", True))
        self.assertEqual(layout.calls, [])


if __name__ == "__main__":
    unittest.main()
