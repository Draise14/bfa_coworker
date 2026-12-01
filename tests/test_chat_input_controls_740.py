# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
#740: one @ picker, the Coworker editor's input row, no toolshelf in the editor.

1. The @ Mention action puts an "@" at the caret (a space before it unless the caret is at the
   start or after whitespace) and opens the inline list, as a typed "@" does.
2. Names with spaces: a space in the query keeps the list open while something matches, ``@"``
   starts a quoted mention, a name with a space is inserted in quotes, a finished mention is
   not reopened by the words after it.
3. The editor's surface has the same icon row (``surface.tools``) as the sidebar chat's.
4. The Chat menu holds every action of the former toolshelf; no panel is registered in the
   TOOLS region for the Coworker editor; the old popup and what only it used are gone.

Run with::

    python -m unittest tests.test_chat_input_controls_740 -v
"""

__all__ = ()

import importlib
import sys
import types
import unittest
from pathlib import Path

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_NAME = "bfacw_input740_pkg"


def _load():
    if _NAME not in sys.modules:
        pkg = types.ModuleType(_NAME)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_NAME] = pkg
    return [importlib.import_module(_NAME + ".ui_gpu." + m) for m in ("input_box", "layout", "style", "surface")]


ib, lay, st, sf = _load()
K = ib.Key
_EDITOR = (_ADDON / "chat_editor.py").read_text(encoding="utf-8")
_CHAT = (_ADDON / "ui_chat.py").read_text(encoding="utf-8")


def _slice(src, start_marker, end_marker):
    start = src.index(start_marker)
    return src[start:src.index(end_marker, start)]


def _type(box, text):
    for ch in text:
        box.handle_key(K("SPACE" if ch == " " else ch.upper(), unicode=ch))


NAMES = ["Key Light", "Fill Light", "Cube", "Principled BSDF", "Key"]


def _provider(query):
    words = query.lower().split()
    out = []
    for name in NAMES:
        if all(w in name.lower() for w in words):
            insert = '@"{:s}"'.format(name) if " " in name else "@" + name
            out.append(ib.Suggestion(name, insert, "object"))
    return out


class TestMentionAction(unittest.TestCase):

    def box(self, text="", cursor=None):
        box = ib.InputBox(focused=True, provider=_provider)
        box.model.set_text(text)
        if cursor is not None:
            box.model.cursor = cursor
        return box

    def test_empty_box_gets_an_at_and_the_list(self):
        box = self.box()
        box.insert_mention()
        self.assertEqual(box.model.text, "@")
        self.assertEqual(len(box.suggestions), len(NAMES))

    def test_a_space_before_it_after_a_word(self):
        box = self.box("make the")
        box.insert_mention()
        self.assertEqual(box.model.text, "make the @")
        self.assertTrue(box.suggestions)

    def test_no_second_space_after_whitespace(self):
        for text in ("make ", "make\n"):
            box = self.box(text)
            box.insert_mention()
            self.assertEqual(box.model.text, text + "@")
            self.assertTrue(box.suggestions)

    def test_at_the_caret_in_the_middle(self):
        box = self.box("lightbright", cursor=5)
        box.insert_mention()
        self.assertEqual(box.model.text, "light @bright")
        self.assertEqual(box.model.cursor, 7)

    def test_it_is_the_same_list_as_a_typed_at(self):
        typed, button = self.box(), self.box()
        _type(typed, "@")
        button.insert_mention()
        self.assertEqual([s.label for s in typed.suggestions], [s.label for s in button.suggestions])

    def test_picking_from_it(self):
        box = self.box("see")
        box.insert_mention()
        _type(box, "cu")
        box.handle_key(K("TAB"))
        self.assertEqual(box.model.text, "see @Cube ")


class TestNamesWithSpaces(unittest.TestCase):

    def box(self):
        return ib.InputBox(focused=True, provider=_provider)

    def test_a_space_keeps_the_list_open_while_something_matches(self):
        box = self.box()
        _type(box, "@key")
        self.assertEqual([s.label for s in box.suggestions], ["Key Light", "Key"])
        _type(box, " li")
        self.assertEqual([s.label for s in box.suggestions], ["Key Light"])

    def test_nothing_matching_closes_it(self):
        box = self.box()
        _type(box, "@key ")
        self.assertTrue(box.suggestions)
        _type(box, "zzz")
        self.assertEqual(box.suggestions, [])

    def test_the_forty_character_cap_stays(self):
        box = self.box()
        _type(box, "@" + "k" * 41)
        self.assertEqual(box.suggestions, [])

    def test_a_picked_name_with_a_space_is_quoted(self):
        box = self.box()
        _type(box, "use @key li")
        box.handle_key(K("TAB"))
        self.assertEqual(box.model.text, 'use @"Key Light" ')

    def test_a_name_without_a_space_is_as_before(self):
        box = self.box()
        _type(box, "@cub")
        box.handle_key(K("RET"))
        self.assertEqual(box.model.text, "@Cube ")

    def test_a_quoted_start_filters_with_spaces(self):
        box = self.box()
        _type(box, '@"fill li')
        self.assertEqual([s.label for s in box.suggestions], ["Fill Light"])
        box.handle_key(K("TAB"))
        self.assertEqual(box.model.text, '@"Fill Light" ', "the opening quote is replaced too")

    def test_a_closing_quote_ends_the_mention(self):
        box = self.box()
        _type(box, '@"Key Light"')
        self.assertEqual(box.suggestions, [])
        _type(box, " key")
        self.assertEqual(box.suggestions, [])

    def test_words_after_an_accepted_mention_do_not_reopen_the_list(self):
        box = self.box()
        _type(box, "@key li")
        box.handle_key(K("TAB"))
        _type(box, "light")             # would match "Key Light" as a query of its own
        self.assertEqual(box.suggestions, [])
        _type(box, " from the key")
        self.assertEqual(box.suggestions, [])

    def test_after_esc_the_at_is_done(self):
        box = self.box()
        _type(box, "@key")
        box.handle_key(K("ESC"))
        self.assertEqual(box.suggestions, [])
        _type(box, " li")
        self.assertEqual(box.suggestions, [])

    def test_the_caret_back_in_the_mention_opens_it_again(self):
        box = self.box()
        _type(box, "@key li")
        box.handle_key(K("TAB"))
        for _ in range(4):
            box.handle_key(K("LEFT_ARROW"))
        self.assertTrue(box.suggestions)

    def test_a_new_at_is_a_new_mention(self):
        box = self.box()
        _type(box, "@cub")
        box.handle_key(K("TAB"))
        _type(box, "and @fi")
        self.assertEqual([s.label for s in box.suggestions], ["Fill Light"])

    def test_the_mention_button_after_a_finished_one(self):
        box = self.box()
        _type(box, "@cub")
        box.handle_key(K("TAB"))
        box.insert_mention()
        self.assertEqual(box.model.text, "@Cube @")
        self.assertTrue(box.suggestions)


class TestFilter(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        src = _slice(_CHAT, "def _filter_mentionables(", "\n\n\nclass BFACW_OT_mention_search")
        cls.ns = {}
        exec(compile(src, "ui_chat.py", "exec"), cls.ns)  # noqa: S102

    def names(self, text):
        items = [{"name": n} for n in NAMES]
        return [i["name"] for i in self.ns["_filter_mentionables"](items, text)]

    def test_several_words_match_the_names_holding_each(self):
        self.assertEqual(self.names("Key Li"), ["Key Light"])
        self.assertEqual(self.names("light key"), ["Key Light"])
        self.assertEqual(self.names("principled bsdf"), ["Principled BSDF"])

    def test_one_word_and_none(self):
        self.assertEqual(self.names("light"), ["Key Light", "Fill Light"])
        self.assertEqual(self.names(""), NAMES)
        self.assertEqual(self.names("  "), NAMES)
        self.assertEqual(self.names("key zzz"), [])

    def test_the_editor_quotes_names_with_a_space(self):
        body = _slice(_EDITOR, "def _mentions(", "def _commands(")
        self.assertIn("'@\"{:s}\"'.format(name)", body)


class TestEditorInputRow(unittest.TestCase):

    def test_the_tools_are_set_for_every_surface(self):
        body = _slice(_EDITOR, "def _sync_box(", "def _view_zoom(")
        self.assertNotIn("if surface.compact", body)
        for tool in ("mention", "stop", "revert_turn", "attach_menu", "attach_render", "attach_screen"):
            self.assertIn('"{:s}"'.format(tool), body)
        self.assertIn("box.attach_buttons = False", body)

    def _draw(self, compact, notice=None):
        surface = sf.ChatSurface(compact=compact, box=ib.InputBox())
        surface.tools = (("mention", "OUTLINER_OB_MESH"), ("stop", "PAUSE"), ("", ""),
                         ("attach_menu", "IMAGE_DATA"), ("attach_render", "RENDER_STILL"),
                         ("attach_screen", "MAKE_SCREENSHOT"))
        surface.box.attach_buttons = False
        canvas = lay.Canvas(st.Style(), lay.fixed_measure(0.55), surface.interaction())
        surface.draw(canvas, lay.Rect(0, 0, 900, 600), [], notice=notice)
        return [w for _r, w in canvas.hit_areas]

    def test_the_editor_draws_the_icon_row_under_its_input(self):
        ids = self._draw(compact=False)
        for tool in ("mention", "stop", "attach_menu", "attach_render", "attach_screen"):
            self.assertIn("tool:" + tool, ids)
        self.assertNotIn("attach_menu", ids, "the box's own attach buttons are off")

    def test_the_editor_and_the_sidebar_draw_the_same_tools(self):
        editor = [w for w in self._draw(compact=False) if w.startswith("tool:")]
        sidebar = [w for w in self._draw(compact=True) if w.startswith("tool:")]
        self.assertEqual(editor, sidebar)

    def test_no_row_where_a_notice_replaces_the_chat(self):
        notice = sf.Notice("External Harness", "WORLD", ("The chat runs in your client.",), ())
        self.assertFalse([w for w in self._draw(compact=False, notice=notice) if w.startswith("tool:")])

    def test_tooltips_for_the_tools(self):
        for tool in ("mention", "stop", "revert_turn", "attach_menu", "attach_render", "attach_screen"):
            self.assertIn("tool:" + tool, sf.TIPS)


class TestNoToolshelf(unittest.TestCase):

    def test_no_panel_in_the_tools_region(self):
        self.assertNotIn("bl_region_type = \"TOOLS\"", _EDITOR)
        for gone in ("_ToolPanel", "BFACW_PT_editor_tools", "_draw_tool_entries", "_column_count", "_SEPARATOR"):
            self.assertNotIn(gone, _EDITOR)

    def test_the_chat_menu_has_every_former_toolshelf_action(self):
        menu = _slice(_EDITOR, "class BFACW_MT_editor_chat(", "class BFACW_MT_editor_view(")
        for op in ("bfacw.chat_stop", "bfacw.mention_search", "bfacw.chat_attach_image", "bfacw.chat_paste_image",
                   "bfacw.chat_capture_render", "bfacw.chat_capture_screen", "bfacw.plan_open", "bfacw.edit_rules",
                   "bfacw.copy_session_log", "bfacw.export_session_log"):
            self.assertIn('"{:s}"'.format(op), menu, op)
        self.assertGreaterEqual(menu.count("layout.separator()"), 4, "grouped")

    def test_the_view_menu_has_no_toolbar_entry_and_the_region_is_switched_off(self):
        view = _slice(_EDITOR, "class BFACW_MT_editor_view(", "# -- The right-click menu")
        self.assertNotIn("show_region_toolbar", view)
        self.assertIn("show_region_toolbar = False", _slice(_EDITOR, "class BFACW_OT_open_coworker_editor(",
                                                           "class BFACW_OT_editor_zoom("))
        hide = _slice(_EDITOR, "def _hide_toolbar(", "def _draw_editor(")
        self.assertIn("is_coworker_space(space)", hide)          # this editor only
        self.assertIn("_hide_toolbar(context.space_data)", _slice(_EDITOR, "def _draw_editor(", "def _sidebar_tab_active("))

    def test_the_old_popup_is_gone(self):
        self.assertNotIn("popup_menu", _slice(_CHAT, "class BFACW_OT_mention_search(", "# Project Rules (Tier 2)"))
        for gone in ("BFACW_OT_mention_insert", "_open_mention_for_at", "_mention_popup_open"):
            self.assertNotIn(gone, _CHAT)
        self.assertNotIn("draft_from_gpu", _EDITOR)
        self.assertIn('bl_idname = "bfacw.mention_search"', _CHAT)       # keymaps and menus stay valid


class TestPickingTheSurface(unittest.TestCase):
    """``pick_surface`` / ``mention_here``: the area it was called from, else the chat with the
    keyboard, else the first one drawn."""

    def setUp(self):
        code = _slice(_EDITOR, "def _mention_at_caret(", "def _flush(")
        self.focused, self.after = [], []
        self.windows = []
        wm = types.SimpleNamespace(windows=self.windows)
        self.ns = {"Any": object, "ChatSurface": object, "_SURFACES": {},
                   "input_capture": types.SimpleNamespace(focus=lambda box, region: self.focused.append((box, region))),
                   "_after_key": lambda box: self.after.append(box),
                   "bpy": types.SimpleNamespace(context=types.SimpleNamespace(window_manager=wm))}
        exec(compile("from __future__ import annotations\n" + code, "chat_editor.py", "exec"), self.ns)  # noqa: S102

    def add(self, window, name, bounds=True, focused=False):
        box = ib.InputBox(provider=_provider, focused=focused)
        surface = types.SimpleNamespace(box=box, bounds=object() if bounds else None, name=name)
        region = types.SimpleNamespace(as_pointer=lambda n=name: hash(n), tag_redraw=lambda: None)
        area = types.SimpleNamespace(regions=[region], name=name)
        window.screen.areas.append(area)
        self.ns["_SURFACES"][region.as_pointer()] = (surface, region)
        return surface, region, area

    def window(self):
        window = types.SimpleNamespace(screen=types.SimpleNamespace(areas=[]))
        self.windows.append(window)
        return window

    def test_the_area_it_was_called_from(self):
        w = self.window()
        first = self.add(w, "a")
        second = self.add(w, "b")
        ctx = types.SimpleNamespace(window=w, area=second[2])
        self.assertIs(self.ns["pick_surface"](ctx)[0], second[0])
        ctx.area = first[2]
        self.assertIs(self.ns["pick_surface"](ctx)[0], first[0])

    def test_else_the_one_with_the_keyboard_else_the_first(self):
        w = self.window()
        first = self.add(w, "a")
        second = self.add(w, "b", focused=True)
        ctx = types.SimpleNamespace(window=w, area=object())
        self.assertIs(self.ns["pick_surface"](ctx)[0], second[0])
        second[0].box.focused = False
        self.assertIs(self.ns["pick_surface"](ctx)[0], first[0])

    def test_a_chat_that_is_not_drawn_is_skipped(self):
        w = self.window()
        self.add(w, "a", bounds=False)
        shown = self.add(w, "b")
        self.assertIs(self.ns["pick_surface"](types.SimpleNamespace(window=w, area=None))[0], shown[0])

    def test_no_chat_on_screen(self):
        w = self.window()
        self.add(w, "a", bounds=False)
        self.assertIsNone(self.ns["pick_surface"](types.SimpleNamespace(window=w, area=None)))
        self.assertFalse(self.ns["mention_here"](types.SimpleNamespace(window=w, area=None)))

    def test_mention_here_focuses_inserts_and_shares_the_draft(self):
        w = self.window()
        surface, region, area = self.add(w, "a")
        surface.box.model.set_text("hello")
        self.assertTrue(self.ns["mention_here"](types.SimpleNamespace(window=w, area=area)))
        self.assertEqual(self.focused, [(surface.box, region)])
        self.assertEqual(surface.box.model.text, "hello @")
        self.assertTrue(surface.box.suggestions)
        self.assertEqual(self.after, [surface.box])


if __name__ == "__main__":
    unittest.main()
