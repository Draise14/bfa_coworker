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


def _match(name, query):
    """The host's rule: a bare query is one piece inside the name; a quoted one is words in any order."""
    if query.startswith('"'):
        return all(w in name.lower() for w in query[1:].lower().split())
    return query.lower() in name.lower()


def _provider(query):
    out = []
    for name in NAMES:
        if _match(name, query):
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

    def test_editing_back_into_a_finished_mention_opens_it_again(self):
        box = self.box()
        _type(box, "@key li")
        box.handle_key(K("TAB"))                    # @"Key Light" |
        box.handle_key(K("BACK_SPACE"))
        box.handle_key(K("BACK_SPACE"))             # the closing quote is gone: @"Key Light|
        self.assertEqual([s.label for s in box.suggestions], ["Key Light"])

    def test_moving_the_caret_never_opens_a_closed_list(self):
        box = self.box()
        _type(box, "@key li")
        box.handle_key(K("TAB"))
        for key in ("LEFT_ARROW", "LEFT_ARROW", "RIGHT_ARROW", "HOME", "END"):
            box.handle_key(K(key))
            self.assertEqual(box.suggestions, [], key)
        box = self.box()
        _type(box, "@key")
        box.handle_key(K("ESC"))
        for key in ("LEFT_ARROW", "RIGHT_ARROW", "RIGHT_ARROW"):
            box.handle_key(K(key))
            self.assertEqual(box.suggestions, [], key)

    def test_text_typed_before_a_finished_mention_does_not_reopen_it(self):
        for pick in ("TAB", "ESC"):
            box = self.box()
            _type(box, "rotate @cub")
            box.handle_key(K(pick))
            box.handle_key(K("HOME"))
            _type(box, "Please ")
            self.assertEqual(box.suggestions, [], pick)
            box.handle_key(K("END"))
            self.assertEqual(box.suggestions, [], pick)
            box.handle_key(K("RET"))
            self.assertEqual(box.actions[-1][0], "send", "Enter sends, it does not accept a pick")
            self.assertTrue(box.actions[-1][1].startswith("Please rotate @"), box.actions)

    def test_a_finished_prefix_name_stays_finished_while_typing_after_it(self):
        box = self.box()
        _type(box, "@key")
        self.assertEqual([s.label for s in box.suggestions], ["Key Light", "Key"])
        box.handle_key(K("DOWN_ARROW"))
        box.handle_key(K("TAB"))                    # the shorter name, which is the start of the longer one
        self.assertEqual(box.model.text, "@Key ")
        _type(box, "light")                         # "Key l" would match "Key Light"
        self.assertEqual(box.suggestions, [])

    def test_the_same_draft_in_a_second_chat(self):
        first = self.box()
        _type(first, "rotate @cub")
        first.handle_key(K("TAB"))
        second = self.box()                         # no memory of the pick
        second.model.set_text(first.model.text)
        second.model.cursor = 0
        _type(second, "Please ")
        second.handle_key(K("END"))
        self.assertEqual(second.suggestions, [])
        second.handle_key(K("RET"))
        self.assertEqual(second.actions[-1][0], "send")

    def test_up_and_down_move_the_caret_in_a_multi_line_draft_once_the_list_is_closed(self):
        box = self.box()
        box.model.set_text("first line\nsecond @cub")
        box.model.cursor = len(box.model.text)
        _type(box, "e")
        box.handle_key(K("ESC"))
        self.assertEqual(box.suggestions, [])
        before = box.model.cursor
        box.handle_key(K("UP_ARROW"))
        self.assertLess(box.model.cursor, before)
        box.handle_key(K("DOWN_ARROW"))
        self.assertGreater(box.model.cursor, before - 5, "back on the last line")
        self.assertEqual(box.suggestions, [])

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


class TestWordsAfterAMention(unittest.TestCase):
    """The rule for a bare query that has a space: the whole of it inside one name."""

    def box(self):
        names = ["Camera", "Key Light", "Fill Light", "Cube"]

        def provider(query):
            if query.startswith('"'):
                words = query[1:].lower().split()
                hits = [n for n in names if all(w in n.lower() for w in words)]
            else:
                hits = [n for n in names if query.lower() in n.lower()]
            return [ib.Suggestion(n, '@"{:s}"'.format(n) if " " in n else "@" + n, "object") for n in hits]
        return ib.InputBox(focused=True, provider=provider)

    def test_words_that_are_not_a_name_close_the_list_and_enter_sends(self):
        box = self.box()
        _type(box, "Hide @Camera")
        self.assertEqual([s.label for s in box.suggestions], ["Camera"])
        _type(box, " me")
        self.assertEqual(box.suggestions, [])
        box.handle_key(K("RET"))
        self.assertEqual(box.actions, [("send", "Hide @Camera me")])

    def test_a_piece_of_a_name_keeps_it_open(self):
        box = self.box()
        _type(box, "@key li")
        self.assertEqual([s.label for s in box.suggestions], ["Key Light"])
        _type(box, "ght")
        self.assertEqual([s.label for s in box.suggestions], ["Key Light"])

    def test_words_in_another_order_only_inside_quotes(self):
        box = self.box()
        _type(box, "@light key")
        self.assertEqual(box.suggestions, [])
        box = self.box()
        _type(box, '@"light key')
        self.assertEqual([s.label for s in box.suggestions], ["Key Light"])

    def test_no_space_in_the_query_is_as_before(self):
        box = self.box()
        _type(box, "@ligh")
        self.assertEqual([s.label for s in box.suggestions], ["Key Light", "Fill Light"])


class TestOneCollectPerAt(unittest.TestCase):

    def box(self):
        self.calls = []
        pool = [ib.Suggestion(n, "@" + n, "object") for n in ("Cube", "Camera", "Cone")]

        def collect():
            self.calls.append(1)
            return pool

        def narrow(items, query):
            return [s for s in items if query.lower() in s.label.lower()]
        return ib.InputBox(focused=True, provider=lambda q: narrow(pool, q), collect=collect, narrow=narrow)

    def test_typing_and_moving_collect_once(self):
        box = self.box()
        _type(box, "look @cam")
        _type(box, "er")
        box.handle_key(K("LEFT_ARROW"))
        box.handle_key(K("RIGHT_ARROW"))
        box.handle_key(K("BACK_SPACE"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual([s.label for s in box.suggestions], ["Camera"])

    def test_a_closed_list_collects_again_for_the_next_at(self):
        box = self.box()
        _type(box, "@c")
        box.handle_key(K("TAB"))
        _type(box, "see @c")
        self.assertEqual(len(self.calls), 2)

    def test_losing_the_keyboard_drops_the_pool(self):
        box = self.box()
        _type(box, "@c")
        box.close_list()
        _type(box, "a")
        self.assertEqual(len(self.calls), 2)

    def test_no_collect_without_an_at(self):
        box = self.box()
        _type(box, "hello there")
        self.assertEqual(self.calls, [])

    def test_the_editor_wires_one_pool_per_at(self):
        body = _slice(_EDITOR, "def _surface(", "def _image_size(")
        self.assertIn("collect=_mention_pool", body)
        self.assertIn("narrow=_narrow_mentions", body)


class TestFilter(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        src = _slice(_CHAT, "def _filter_mentionables(", "\n\n\nclass BFACW_OT_mention_search")
        cls.ns = {}
        exec(compile(src, "ui_chat.py", "exec"), cls.ns)  # noqa: S102

    def names(self, text):
        items = [{"name": n} for n in NAMES]
        return [i["name"] for i in self.ns["_filter_mentionables"](items, text)]

    def test_a_bare_query_with_a_space_is_one_piece_inside_a_name(self):
        self.assertEqual(self.names("Key Li"), ["Key Light"])
        self.assertEqual(self.names("principled bsdf"), ["Principled BSDF"])
        self.assertEqual(self.names("light key"), [], "words in another order do not match a bare query")
        self.assertEqual(self.names("camera me"), [])

    def test_a_quoted_query_takes_the_words_in_any_order(self):
        self.assertEqual(self.names('"light key'), ["Key Light"])
        self.assertEqual(self.names('"key li'), ["Key Light"])
        self.assertEqual(self.names('"key zzz'), [])
        self.assertEqual(self.names('"'), NAMES)

    def test_one_word_and_none(self):
        self.assertEqual(self.names("light"), ["Key Light", "Fill Light"])
        self.assertEqual(self.names(""), NAMES)
        self.assertEqual(self.names("key zzz"), [])
        self.assertEqual(self.names("light"), ["Key Light", "Fill Light"])

    def test_the_editor_quotes_names_with_a_space(self):
        body = _slice(_EDITOR, "def _mention_pool(", "def _narrow_mentions(")
        self.assertIn("'@\"{:s}\"'.format(name)", body)


class TestEditorInputRow(unittest.TestCase):

    def test_the_tools_are_set_for_every_surface(self):
        body = _slice(_EDITOR, "def _sync_box(", "def _view_zoom(")
        self.assertNotIn("if surface.compact:", body)
        for tool in ("mention", "stop", "revert_turn", "attach_menu", "attach_render", "attach_screen"):
            self.assertIn('"{:s}"'.format(tool), body)
        self.assertIn("box.attach_buttons = False", body)
        self.assertIn("surface.tools, box.row_tools = (tools, ()) if surface.compact else ((), tools)", body)

    TOOLS = (("mention", "OUTLINER_OB_MESH"), ("stop", "PAUSE"), ("", ""),
             ("attach_menu", "IMAGE_DATA"), ("attach_render", "RENDER_STILL"), ("attach_screen", "MAKE_SCREENSHOT"))

    def _draw(self, compact, notice=None, width=900):
        surface = sf.ChatSurface(compact=compact, box=ib.InputBox())
        if compact:
            surface.tools = self.TOOLS
        else:
            surface.box.row_tools = self.TOOLS
        surface.box.attach_buttons = False
        canvas = lay.Canvas(st.Style(), lay.fixed_measure(0.55), surface.interaction())
        surface.draw(canvas, lay.Rect(0, 0, width, 600), [], notice=notice)
        return surface, canvas

    def test_the_editor_draws_the_buttons_inside_the_box_left_of_the_hint(self):
        surface, canvas = self._draw(compact=False)
        box = surface.box.rect
        rects = {w: r for r, w in canvas.hit_areas if w.startswith("tool:")}
        self.assertEqual(sorted(rects), sorted("tool:" + t for t in ("mention", "stop", "attach_menu",
                                                                      "attach_render", "attach_screen")))
        for rect in rects.values():
            self.assertGreaterEqual(rect.y, box.y, "no row under the box")
            self.assertLessEqual(rect.top, box.top)
            self.assertGreaterEqual(rect.x, box.x)
        self.assertLess(rects["tool:mention"].x, rects["tool:attach_menu"].x)
        hint = next(c for c in canvas.commands if c.kind == "text" and "Enter to send" in c.text)
        self.assertGreaterEqual(hint.rect.x, max(r.right for r in rects.values()), "the hint starts after the buttons")
        self.assertNotIn("attach_menu", [w for _r, w in canvas.hit_areas], "the old attach buttons are not drawn twice")

    def test_the_buttons_are_as_big_as_the_old_attach_buttons(self):
        surface, canvas = self._draw(compact=False)
        old = sf.ChatSurface(box=ib.InputBox())
        old_canvas = lay.Canvas(st.Style(), lay.fixed_measure(0.55), old.interaction())
        old.draw(old_canvas, lay.Rect(0, 0, 900, 600), [])
        was = next(r for r, w in old_canvas.hit_areas if w == "attach_menu")
        now = next(r for r, w in canvas.hit_areas if w == "tool:mention")
        self.assertEqual((round(now.w, 3), round(now.h, 3)), (round(was.w, 3), round(was.h, 3)))

    def test_a_click_gives_the_action(self):
        for widget, action in (("tool:mention", "mention"), ("tool:stop", "stop"), ("tool:attach_screen", "attach_screen")):
            surface, canvas = self._draw(compact=False)
            rect = next(r for r, w in surface._hits if w == widget)
            surface.mouse = (rect.x + rect.w / 2, rect.y + rect.h / 2)
            surface._clicked = widget
            canvas = lay.Canvas(st.Style(), lay.fixed_measure(0.55), surface.interaction())
            actions = surface.draw(canvas, lay.Rect(0, 0, 900, 600), [])
            self.assertIn((action, ""), actions)

    def test_the_sidebar_keeps_its_row_under_the_input(self):
        surface, canvas = self._draw(compact=True, width=300)
        ids = [w for _r, w in canvas.hit_areas]
        for tool in ("mention", "stop", "attach_menu", "attach_render", "attach_screen"):
            self.assertIn("tool:" + tool, ids)
        box = surface.box.rect
        self.assertTrue(all(r.top <= box.y + 1 for r, w in canvas.hit_areas if w.startswith("tool:")))

    def test_the_two_surfaces_draw_the_same_tools(self):
        editor = sorted(w for _r, w in self._draw(compact=False)[1].hit_areas if w.startswith("tool:"))
        sidebar = sorted(w for _r, w in self._draw(compact=True, width=300)[1].hit_areas if w.startswith("tool:"))
        self.assertEqual(editor, sidebar)

    def test_a_narrow_box_keeps_what_fits_in_order(self):
        _surface, canvas = self._draw(compact=False, width=150)
        ids = [w for _r, w in canvas.hit_areas if w.startswith("tool:")]
        self.assertTrue(ids)
        self.assertEqual(ids, [t for t in ("tool:mention", "tool:stop", "tool:attach_menu", "tool:attach_render",
                                           "tool:attach_screen") if t in ids])

    def test_no_row_where_a_notice_replaces_the_chat(self):
        notice = sf.Notice("External Harness", "WORLD", ("The chat runs in your client.",), ())
        self.assertFalse([w for _r, w in self._draw(compact=False, notice=notice)[1].hit_areas if w.startswith("tool:")])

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
        self.assertIn("_toolbar_off(area.spaces.active)", _slice(_EDITOR, "class BFACW_OT_open_coworker_editor(",
                                                                "class BFACW_OT_editor_zoom("))
        self.assertIn("_sync_toolbar(context.space_data)", _slice(_EDITOR, "def _draw_editor(", "def _sidebar_tab_active("))
        self.assertIn("_restore_toolbars()", _slice(_EDITOR, "def _give_back(", "# -- Registration"))

    def test_the_old_popup_is_gone(self):
        self.assertNotIn("popup_menu", _slice(_CHAT, "class BFACW_OT_mention_search(", "# Project Rules (Tier 2)"))
        for gone in ("BFACW_OT_mention_insert", "_open_mention_for_at", "_mention_popup_open"):
            self.assertNotIn(gone, _CHAT)
        self.assertNotIn("draft_from_gpu", _EDITOR)
        self.assertIn('bl_idname = "bfacw.mention_search"', _CHAT)       # keymaps and menus stay valid


class TestToolbarPerSpace(unittest.TestCase):
    """The node editors share one space type: only what we switched off is put back."""

    def setUp(self):
        code = _slice(_EDITOR, "_TOOLBAR_OFF: dict", "def _draw_editor(")
        self.timers = []
        timers = types.SimpleNamespace(register=lambda fn, first_interval=0.0: self.timers.append(fn))
        self.ns = {"Any": object, "bpy": types.SimpleNamespace(app=types.SimpleNamespace(timers=timers)),
                   "is_coworker_space": lambda space: space.tree_type == "COWORKER"}
        exec(compile("from __future__ import annotations\n" + code, "chat_editor.py", "exec"), self.ns)  # noqa: S102

    def space(self, tree, toolbar):
        return types.SimpleNamespace(tree_type=tree, show_region_toolbar=toolbar, as_pointer=lambda t=[object()]: id(t))

    def run_timers(self):
        pending, self.timers[:] = list(self.timers), []
        for fn in pending:
            fn()

    def draw(self, space):
        self.ns["_sync_toolbar"](space)
        self.run_timers()

    def test_a_coworker_editor_loses_its_toolbar_and_gets_it_back_as_a_shader_editor(self):
        space = self.space("COWORKER", True)
        self.draw(space)
        self.assertFalse(space.show_region_toolbar)
        space.tree_type = "ShaderNodeTree"
        self.draw(space)
        self.assertTrue(space.show_region_toolbar, "put back as it was")
        space.tree_type = "COWORKER"
        self.draw(space)
        self.assertFalse(space.show_region_toolbar, "and off again when it is Coworker again")

    def test_a_toolbar_that_was_off_stays_off(self):
        space = self.space("COWORKER", False)
        self.draw(space)
        space.tree_type = "GeometryNodeTree"
        self.draw(space)
        self.assertFalse(space.show_region_toolbar)

    def test_a_space_we_never_touched_is_left_alone(self):
        for toolbar in (True, False):
            space = self.space("CompositorNodeTree", toolbar)
            self.draw(space)
            self.assertEqual(space.show_region_toolbar, toolbar)
            self.assertEqual(self.timers, [])

    def test_the_t_key_in_a_coworker_editor_is_undone(self):
        space = self.space("COWORKER", False)
        self.draw(space)
        space.show_region_toolbar = True
        self.draw(space)
        self.assertFalse(space.show_region_toolbar)

    def test_it_is_not_changed_during_the_draw(self):
        space = self.space("COWORKER", True)
        self.ns["_sync_toolbar"](space)
        self.assertTrue(space.show_region_toolbar, "only a timer changes it")
        self.assertEqual(len(self.timers), 1)
        self.ns["_sync_toolbar"](space)
        self.assertEqual(len(self.timers), 1, "one timer per space at a time")

    def test_opening_the_editor_remembers_too(self):
        space = self.space("COWORKER", True)
        self.ns["_toolbar_off"](space)
        space.tree_type = "ShaderNodeTree"
        self.draw(space)
        self.assertTrue(space.show_region_toolbar)

    def test_unregister_gives_everything_back(self):
        one, two = self.space("COWORKER", True), self.space("COWORKER", True)
        for sp in (one, two):
            self.ns["_toolbar_off"](sp)
        self.ns["_restore_toolbars"]()
        self.assertTrue(one.show_region_toolbar and two.show_region_toolbar)
        self.ns["_restore_toolbars"]()          # nothing left to do

    def test_a_space_that_is_gone_does_not_break_it(self):
        space = self.space("COWORKER", True)
        self.ns["_toolbar_off"](space)

        class Gone:
            tree_type = "COWORKER"

            def as_pointer(self):
                raise ReferenceError("gone")
        self.ns["_sync_toolbar"](Gone())
        space.tree_type = "ShaderNodeTree"
        self.ns["_restore_toolbars"]()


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
        region = types.SimpleNamespace(as_pointer=lambda n=name: hash(n), tag_redraw=lambda: None,
                                       width=300, height=500)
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

    def test_a_closed_sidebar_with_stale_bounds_is_skipped(self):
        w = self.window()
        hidden = self.add(w, "hidden")
        hidden[1].width = 1                         # the closed sidebar: a region of one pixel
        shown = self.add(w, "shown")
        ctx = types.SimpleNamespace(window=w, area=hidden[2])
        self.assertIs(self.ns["pick_surface"](ctx)[0], shown[0], "not the one of its own area")
        hidden[1].height = 1
        shown[1].width = 1
        self.assertIsNone(self.ns["pick_surface"](ctx))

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
