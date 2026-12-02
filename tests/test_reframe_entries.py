# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #622 and #742: the Reframe entries are one list (bpy-free); the Strip > Reframe menu, the Reframe Layout menu,
the toolshelf panel and the Blender sidebar box draw from it, so the same action has the same name, icon and order
everywhere, and no entry is twice in one place.

Run with::

    python -m unittest tests.test_reframe_entries -v
"""

__all__ = ()

import importlib
import sys
import types
import unittest
from pathlib import Path

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = "bfacw_entries_pkg"


def _import(name: str):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(_PKG + "." + name)


E = _import("wand.reframe_entries")
rl = _import("wand.reframe_layout")


class _Op:
    pass


class _Layout:
    """A UILayout stand-in recording every operator and submenu drawn (through nested rows too)."""

    def __init__(self, log=None, enabled=True):
        self.log = [] if log is None else log
        self.enabled = enabled

    def row(self, align=False):
        return _Layout(self.log, self.enabled)

    def column(self, align=False):
        return self

    def separator(self):
        self.log.append(("--", {}, None, True))

    def operator(self, idname, **kwargs):
        op = _Op()
        self.log.append((idname, kwargs, op, self.enabled))
        return op

    def menu(self, idname, **kwargs):
        self.log.append((idname, kwargs, None, self.enabled))


class _Base(unittest.TestCase):

    def setUp(self):
        self.saved = E.icons.icon_id, E._blender_icon
        E.icons.icon_id = lambda name: 7 if name else 0
        E._blender_icon = lambda name: "B:" + name

    def tearDown(self):
        E.icons.icon_id, E._blender_icon = self.saved


def _ids(rows):
    return [r.id for r in rows if r is not E.SEPARATOR]


class TestTheList(_Base):

    def test_one_name_and_one_icon_per_action(self):
        by_id = {e.id: e for e in E.ENTRIES}
        self.assertEqual(by_id["full"].label, "Centre Crop")
        self.assertEqual(by_id["full_blur"].label, "Blur Fill")
        self.assertEqual(by_id["full_tracked"].label, "Follow Subject")
        self.assertEqual(by_id["reset"].label, "Reset Framing")
        for old in ("Full Frame", "Tracked", "Reset"):
            self.assertNotIn(old, [e.label for e in E.ENTRIES], old)
        # the layouts' own words follow (the chat's summaries and the tool read them)
        self.assertEqual([rl.layout(i).label for i in ("full", "full_blur", "full_tracked")],
                         ["Centre Crop", "Blur Fill", "Follow Subject"])
        self.assertEqual([rl.layout(i).short for i in ("full", "full_blur", "full_tracked")],
                         ["Centre Crop", "Blur Fill", "Follow Subject"])
        # Coworker's colour PNG of the layout, with the Blender icon as the fallback
        for ident in ("full", "full_blur", "full_tracked"):
            self.assertEqual(by_id[ident].icon, rl.layout(ident).icon)
            self.assertEqual(by_id[ident].fallback, rl.layout(ident).fallback)

    def test_every_entry_is_an_operator_or_a_submenu_with_an_icon_to_draw(self):
        for entry in E.ENTRIES:
            self.assertTrue(bool(entry.operator) != bool(entry.menu), entry.id)
            self.assertTrue(entry.fallback and entry.fallback != "NONE", entry.id)
            self.assertTrue(entry.label, entry.id)
        self.assertEqual(len({e.id for e in E.ENTRIES}), len(E.ENTRIES))

    def test_the_order(self):
        # #759: Pan and Zoom is a panel of its own, drawn right above Reframe from the same list
        self.assertEqual(_ids(E.rows("pan", "running")),
                         ["move_left", "move_right", "move_up", "move_down", "move_zoom_in", "move_zoom_out"])
        self.assertEqual(_ids(E.rows("panel", "running")),
                         ["full", "full_blur", "full_tracked", "frame_subject", "follow_stop",
                          "split_half", "split_top", "split_bottom", "track_all", "swap", "reset"])
        self.assertEqual(_ids(E.rows("reframe", "running")),
                         ["move_left", "move_right", "move_up", "move_down", "move_zoom_in", "move_zoom_out",
                          "full", "full_blur", "zoom_to", "full_tracked", "frame_subject", "follow_stop", "reset"])
        self.assertEqual(_ids(E.rows("layout")), ["split_half", "split_top", "split_bottom", "track_all", "swap"])
        self.assertEqual(_ids(E.rows("panel"))[-1], "reset", "Reset Framing last")
        self.assertEqual(_ids(E.rows("reframe"))[-1], "reset", "Reset Framing last")

    def test_groups_are_apart_by_a_separator(self):
        rows = E.rows("reframe", "x")
        self.assertEqual(rows.count(E.SEPARATOR), 3)             # move | frame | follow | reset
        rows = E.rows("panel", "x")
        self.assertEqual(rows.count(E.SEPARATOR), 3)             # frame | follow | layout | reset (pan and zoom: own panel)
        self.assertEqual(E.rows("pan").count(E.SEPARATOR), 0)
        for place in ("reframe", "layout", "panel", "pan"):
            rows = E.rows(place, "x")
            self.assertIsNot(rows[0], E.SEPARATOR)
            self.assertIsNot(rows[-1], E.SEPARATOR)

    def test_stop_follow_subject_only_while_it_runs(self):
        for place in ("reframe", "panel"):
            self.assertNotIn("follow_stop", _ids(E.rows(place)))
            self.assertIn("follow_stop", _ids(E.rows(place, "3 of 20")))
        self.assertNotIn("follow_stop", _ids(E.rows("layout", "3 of 20")))

    def test_the_menu_is_the_panel_without_the_layouts_and_with_zoom_to(self):
        panel = {e.id: e for e in E.rows("panel", "x") + E.rows("pan", "x") if e is not E.SEPARATOR}
        menu = [e for e in E.rows("reframe", "x") if e is not E.SEPARATOR]
        for entry in menu:
            if entry.id == "zoom_to":
                self.assertNotIn(entry.id, panel)            # Zoom To has its own panel
                continue
            self.assertIs(panel[entry.id], entry)            # the very same entry: same label, icon, operator
        order = [e.id for e in E.rows("pan", "x") + E.rows("panel", "x") if e is not E.SEPARATOR]
        self.assertEqual([i for i in order if i in {e.id for e in menu}], [e.id for e in menu if e.id != "zoom_to"])

    def test_no_entry_twice_in_one_place_or_in_the_strip_menu(self):
        for place in ("reframe", "layout", "panel", "pan"):
            ids = _ids(E.rows(place, "x"))
            self.assertEqual(len(ids), len(set(ids)), place)
        # each entry once per place, and the two toolshelf panels share none (#759)
        self.assertEqual(set(_ids(E.rows("pan", "x"))) & set(_ids(E.rows("panel", "x"))), set())
        # the menu has every entry of both panels except the layouts, in the same order: pan first, then the rest
        menu = _ids(E.rows("reframe", "x"))
        self.assertEqual(menu[:6], _ids(E.rows("pan", "x")))
        self.assertTrue(all(i in menu or i in _ids(E.rows("layout")) for i in _ids(E.rows("panel", "x"))))
        self.assertEqual(set(_ids(E.rows("reframe", "x"))) & set(_ids(E.rows("layout", "x"))), set())
        # a name is not used by two actions
        labels = [e.label for e in E.ENTRIES]
        self.assertEqual(len(labels), len(set(labels)))

    def test_every_buildable_layout_is_reachable(self):
        reachable = {e.layout for e in E.ENTRIES if e.layout}
        self.assertEqual(reachable, {i.id for i in rl.LAYOUTS})
        self.assertEqual({e.id for e in E.ENTRIES if e.layout and e.operator == "bfacw.reframe_layout"},
                         {i.id for i in rl.LAYOUTS if len(i.parts) > 1})

    def test_track_all_is_enabled_now_that_subjects_are_found(self):
        track = next(e for e in E.ENTRIES if e.id == "track_all")
        self.assertTrue(track.enabled)


class TestDrawing(_Base):

    def _menu(self, where, **kw):
        layout = _Layout()
        E.draw_menu(layout, where, **kw)
        return layout.log

    def _shelf(self, as_icon=False, **kw):
        layout = _Layout()
        for entry in E.entries(**kw):
            if entry is not E.SEPARATOR:
                entry.draw(layout, as_icon=as_icon)
        return layout.log

    def test_the_menu_and_the_panel_draw_the_same_name_icon_and_operator(self):
        shelf = {(row[1].get("text"), row[0]): row[1]
                 for where in ("pan", "panel") for row in self._shelf(running="1 of 9", where=where)}
        menu = [row for row in self._menu("reframe", running="1 of 9") if row[0] != "--"]
        self.assertTrue(menu)
        for idname, kwargs, _op, _enabled in menu:
            if idname == E.ZOOM_TO_MENU:
                continue
            twin = next(v for (text, name), v in shelf.items() if text == kwargs["text"] and name == idname)
            self.assertEqual(twin.get("icon_value"), kwargs.get("icon_value"), kwargs["text"])
            self.assertEqual(twin.get("icon"), kwargs.get("icon"), kwargs["text"])

    def test_the_layout_menu_draws_the_panels_layout_buttons(self):
        menu = [r for r in self._menu("layout") if r[0] != "--"]
        self.assertEqual([r[1]["text"] for r in menu], ["Half and Half", "Top Bias", "Bottom Bias", "Track All", "Swap"])
        self.assertEqual([getattr(r[2], "layout", None) for r in menu],
                         ["split_half", "split_top", "split_bottom", "track_all", None])

    def test_each_button_sets_its_properties(self):
        got = {r[1]["text"]: r for r in self._menu("reframe", running="2 of 9") if r[0] != "--"}
        self.assertEqual(got["Centre Crop"][0], "bfacw.reframe")
        self.assertEqual(got["Centre Crop"][2].action, "CROP")
        self.assertEqual(got["Blur Fill"][2].action, "BLUR_FILL")
        self.assertEqual(got["Pan Left"][2].action, "LEFT")
        self.assertEqual(got["Reset Framing"][2].action, "RESET_FRAMING")
        self.assertEqual(got["Follow Subject"][0], "bfacw.reframe_follow_subject")
        self.assertEqual(got["Stop Follow Subject (2 of 9)"][0], "bfacw.reframe_follow_stop")
        self.assertEqual(got["Zoom To"][0], E.ZOOM_TO_MENU)

    def test_centre_crop_blur_fill_and_reset_framing_always_name_bfacw_reframe(self):
        # #746: the operator handles a part of a split itself, so the entry is the same on every strip
        # and in every place (the menu and the panel)
        want = {"Centre Crop": "CROP", "Blur Fill": "BLUR_FILL", "Reset Framing": "RESET_FRAMING"}
        for log in (self._menu("reframe"), self._shelf()):
            got = {r[1]["text"]: r for r in log if r[0] != "--"}
            for text, action in want.items():
                self.assertEqual((got[text][0], got[text][2].action), ("bfacw.reframe", action), text)
        for entry in E.ENTRIES:
            self.assertFalse(hasattr(entry, "on_split"), entry.id)
        self.assertFalse(hasattr(E, "target"))

    def test_only_the_current_layout_is_pressed(self):
        for item in rl.LAYOUTS:
            pressed = [r[1]["text"] for r in self._shelf(current=item.id) if r[1].get("depress")]
            self.assertEqual(pressed, [item.short], item.id)
        self.assertFalse(any(r[1].get("depress") for r in self._shelf(current="")))

    def test_icons_are_pngs_with_the_blender_fallback(self):
        for row in self._shelf():
            self.assertTrue(row[1].get("icon_value", row[1].get("icon")))
        full = next(r for r in self._shelf() if r[1]["text"] == "Centre Crop")
        self.assertEqual(full[1]["icon_value"], 7)
        E.icons.icon_id = lambda name: 0
        full = next(r for r in self._shelf() if r[1]["text"] == "Centre Crop")
        self.assertNotIn("icon_value", full[1])
        self.assertEqual(full[1]["icon"], "B:FULLSCREEN_ENTER")

    def test_previews_off_draws_the_blender_icon_only(self):
        layout = _Layout()
        E.draw_entry(layout, next(e for e in E.ENTRIES if e.id == "full_tracked"), previews=False)
        self.assertEqual(layout.log[0][1]["icon"], "B:TRACKER")
        self.assertNotIn("icon_value", layout.log[0][1])

    def test_narrow_toolshelf_is_icons_only(self):
        for row in self._shelf(as_icon=True):
            self.assertEqual(row[1]["text"], "")
        self.assertTrue(all(r[1]["text"] for r in self._shelf(as_icon=False)))

    def test_an_entry_works_for_bforartists_draw_entries(self):
        for entry in E.entries():
            if entry is E.SEPARATOR:
                continue
            self.assertTrue(entry.poll)
            self.assertTrue(callable(entry.draw))


class TestToolshelfDraw(_Base):

    def test_it_draws_through_draw_entries_with_its_separator(self):
        seen = []
        sep = object()
        tools = types.SimpleNamespace(Separator=sep, draw_entries=lambda layout, ctx, ents: seen.append(ents))
        layout = _Layout()
        E.draw_toolshelf(layout, None, "full", tools)
        self.assertEqual(layout.log, [])
        self.assertEqual(seen[0].count(sep), 3)
        self.assertEqual(len([e for e in seen[0] if e is not sep]), len(_ids(E.rows("panel"))))
        seen.clear()
        E.draw_toolshelf(_Layout(), None, "", tools, "", "pan")                  # #759: the Pan and Zoom panel
        self.assertEqual([e.entry.id for e in seen[0]], _ids(E.rows("pan")))

    def test_an_exception_in_draw_entries_falls_back_to_the_plain_column(self):
        def boom(*_a):
            raise RuntimeError("changed")
        layout = _Layout()
        E.draw_toolshelf(layout, None, "full", types.SimpleNamespace(Separator=object(), draw_entries=boom))
        ids = [row[0] for row in layout.log]
        self.assertEqual(ids.count("bfacw.reframe_layout"), 4)
        self.assertEqual(layout.log[-1][1]["text"], "Reset Framing")

    def test_without_the_helper_it_is_the_plain_column_too(self):
        for tools in (types.SimpleNamespace(), types.SimpleNamespace(draw_entries=None, Separator=None)):
            layout = _Layout()
            E.draw_toolshelf(layout, None, "", tools)
            self.assertEqual(len(layout.log), len(_ids(E.rows("panel"))))


class TestViews(unittest.TestCase):

    def test_the_preview_alone_is_included(self):
        for view in ("SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW"):
            self.assertTrue(E.shows_in(view), view)
        for view in ("", None, "OTHER"):
            self.assertFalse(E.shows_in(view), view)

    def test_the_video_panel_stays_out_of_the_preview_alone(self):
        text = (_ADDON / "wand" / "sequencer.py").read_text(encoding="utf-8")
        self.assertIn('VIEWS = frozenset({"SEQUENCER", "SEQUENCER_PREVIEW"})', text)

    def test_the_toolshelf_draws_through_the_list(self):
        text = (_ADDON / "reframe_layouts.py").read_text(encoding="utf-8")
        self.assertIn("re_entries.draw_toolshelf(self.layout, context, current, None, running)", text)
        self.assertNotIn("wide=", text)
        self.assertNotIn(chr(92) + "n", text)      # a lost line continuation (#628 review)

    def test_the_menus_draw_through_the_list_not_their_own_buttons(self):
        reframe = (_ADDON / "reframe.py").read_text(encoding="utf-8")
        body = reframe[reframe.index("class BFACW_MT_reframe(Menu)"):reframe.index("_CLASSES = (BFACW_OT_make_vertical")]
        self.assertIn('reframe_layouts.draw_menu(self.layout, context, "reframe")', body)
        self.assertNotIn(".operator(", body)
        text = (_ADDON / "reframe_layouts.py").read_text(encoding="utf-8")
        body = text[text.index("class BFACW_MT_reframe_layout(Menu)"):text.index("# -- the agent's tool")]
        self.assertIn('draw_menu(self.layout, context, "layout")', body)
        self.assertNotIn(".operator(", body)


if __name__ == "__main__":
    unittest.main()
