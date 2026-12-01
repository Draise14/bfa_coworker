# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Operator panels live in one place, and no panel header carries an icon but the Coworker Chat's
(asked for by the maintainer, 2026-11-30; Refs #610).  bpy-free: sources are read with ``ast``.

* Bforartists with its toolshelf tabs on: the Reframe buttons are in the toolshelf only; the sidebar box
  stays only for the Frame Inside sliders (which have no place in the toolshelf).
* Blender (no ``show_toolshelf_tabs``) and Bforartists with the tabs off: the sidebar has everything.
* No panel class defines a ``draw_header`` that draws an icon, except ``BFACW_PT_chat_compact``.

Run with::

    python -m unittest tests.test_operator_panels_left -v
"""

__all__ = ()

import ast
import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace

_REPO = Path(__file__).resolve().parents[1]
_ADDON = _REPO / "addon" / "bfa_coworker"
_PKG = "bfa_coworker"

_KEEPS_ITS_ICON = {"BFACW_PT_chat_compact"}      # the Coworker Chat panel itself (a GPU panel)


def _class_node(relative: str, name: str) -> ast.ClassDef:
    tree = ast.parse((_ADDON / relative).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == name)


def _poll_of(relative: str, name: str, namespace: dict):
    """The class's ``poll`` compiled alone (the module needs bpy), with *namespace* for its globals."""
    node = next(n for n in _class_node(relative, name).body if isinstance(n, ast.FunctionDef) and n.name == "poll")
    node.decorator_list = []
    module = ast.fix_missing_locations(ast.Module(body=[node], type_ignores=[]))
    exec(compile(module, relative, "exec"), namespace)      # pylint: disable=exec-used
    return namespace["poll"]


def _import_entries(name: str = "reframe_entries"):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(_PKG + ".wand." + name)


def _ctx(view="SEQUENCER", tabs=None):
    space = SimpleNamespace(view_type=view)
    if tabs is not None:
        space.show_toolshelf_tabs = tabs
    return SimpleNamespace(space_data=space)


class ReframePolls(unittest.TestCase):

    def _polls(self, view, tabs, part):
        entries = _import_entries()
        ns = {"re_entries": entries, "places": _import_entries("panel_places"), "Any": object,
              "_active_part": lambda context: (None, part)}
        sidebar = _poll_of("reframe_layouts.py", "BFACW_PT_reframe_sidebar", ns)
        toolshelf = _poll_of("reframe_layouts.py", "BFACW_PT_reframe_toolshelf", dict(ns))
        ctx = _ctx(view, tabs)
        return bool(toolshelf(None, ctx)), bool(sidebar(None, ctx))

    def test_tabs_on_the_buttons_are_in_the_toolshelf_only(self):
        for view in ("SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW"):
            self.assertEqual(self._polls(view, True, None), (True, False), view)

    def test_tabs_on_the_sidebar_keeps_only_the_sliders_for_a_split_part(self):
        self.assertEqual(self._polls("SEQUENCER", True, object()), (True, True))
        body = ast.get_source_segment((_ADDON / "reframe_layouts.py").read_text(encoding="utf-8"),
                                      _class_node("reframe_layouts.py", "BFACW_PT_reframe_sidebar"))
        self.assertIn("_draw_inside(self.layout, context)", body)

    def test_tabs_off_and_blender_the_sidebar_has_everything(self):
        for tabs in (False, None):          # None: Blender's space has no show_toolshelf_tabs
            for part in (None, object()):
                for view in ("SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW"):
                    self.assertEqual(self._polls(view, tabs, part), (False, True), (view, tabs))

    def test_other_views_show_neither(self):
        for tabs in (True, False, None):
            self.assertEqual(self._polls("", tabs, object()), (False, False))

    def test_the_sidebar_copy_has_nothing_the_toolshelf_lacks_but_the_sliders(self):
        text = (_ADDON / "reframe_layouts.py").read_text(encoding="utf-8")
        body = text[text.index("def _draw_buttons"):text.index("class BFACW_PT_reframe_sidebar")]
        entries = _import_entries()
        # #742: both are drawn from the one list; the sidebar box's sections cover every group of the toolshelf
        shelf = {e.id for e in entries.rows("panel", "running") if e is not entries.SEPARATOR}
        sections = {e.id for _title, groups in entries.SECTIONS
                    for e in entries.rows("panel", "running", groups) if e is not entries.SEPARATOR}
        self.assertEqual(sections, shelf)
        for layout_id in ("full", "full_blur", "full_tracked", "split_half", "split_top", "split_bottom", "track_all",
                          "swap", "reset"):
            self.assertIn(layout_id, shelf)
        self.assertIn('re_entries.rows("panel", running, groups)', body)
        # the one sidebar-only part: _draw_inside (sliders and Key)
        self.assertEqual(body.count("_draw_inside("), 1)


class NoHeaderIcons(unittest.TestCase):

    def _offenders(self):
        out = []
        for path in sorted(_ADDON.rglob("*.py")):
            if "vendor" in path.relative_to(_ADDON).parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
                for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "draw_header"):
                    icons = [c for c in ast.walk(fn) if isinstance(c, ast.Call)
                             and any(k.arg in ("icon", "icon_value") for k in c.keywords)]
                    if icons and cls.name not in _KEEPS_ITS_ICON:
                        out.append("{}:{}".format(cls.name, fn.lineno))
        return out

    def test_no_panel_header_but_the_chats_draws_an_icon(self):
        self.assertEqual(self._offenders(), [])

    def test_the_chat_panel_keeps_its_icon(self):
        fn = next(n for n in _class_node("ui_chat.py", "BFACW_PT_chat_compact").body
                  if isinstance(n, ast.FunctionDef) and n.name == "draw_header")
        self.assertIn("agent_icon_args", ast.unparse(fn))

    def test_the_plan_header_keeps_its_progress_bar(self):
        fn = next(n for n in _class_node("ui_chat.py", "BFACW_PT_chat_plan").body
                  if isinstance(n, ast.FunctionDef) and n.name == "draw_header")
        self.assertIn("progress(", ast.unparse(fn))

    def test_the_unused_constant_is_gone(self):
        self.assertNotIn("HEADER_ICON", (_ADDON / "wand" / "sequencer.py").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
