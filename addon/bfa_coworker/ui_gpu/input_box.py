# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The input box of the GPU chat (Tier 4, task "GPU 3").

* :class:`TextModel` -- multi-line text with cursor, selection, word jumps,
  undo / redo.  Pure Python.
* :class:`InputBox` -- the box itself: key handling (**Enter sends,
  Shift+Enter adds a line**), ``@`` suggestions, and drawing onto a
  :class:`layout.Canvas` pinned at the bottom of the chat (grows up to a few
  lines, caret in the theme's cursor colour, selection highlight,
  placeholder, Send / Stop, attachment chip, "edit in a native box" for IME).

Keys come in as :class:`Key` values (``type``/``value``/``unicode`` plus
modifiers, like a Blender event), so everything here is unit-tested without
Blender.  :meth:`InputBox.handle_key` returns whether the key was used and
fills :attr:`InputBox.actions` with requests for the host: ``("send", text)``,
``("stop", "")``, ``("copy", text)``, ``("paste", "")`` (the host answers with
:meth:`InputBox.paste`, or attaches the clipboard's image instead, #450),
``("native_edit", text)`` and ``("blur", "")``.

Long messages (#389): the box grows with its text up to :attr:`InputBox.max_lines`
(the host remembers it; dragging the box's top edge or Ctrl+Up / Ctrl+Down sets
it, never past :attr:`InputBox.line_cap`, about half the chat).  Once the
size was set by hand (a drag or Ctrl+Up / Ctrl+Down, :attr:`InputBox.sized`, #626) the box
keeps exactly that many lines whatever the text's length; a double-click on the top edge
goes back to growing with the text.  Past the size the
text scrolls inside the box (:attr:`InputBox.scroll`, the wheel), and the caret
stays in view whenever it moves or the text changes.
Free of ``bpy``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .layout import Canvas, row_corners, Rect, wrap_offsets
from .selection import word_bounds

__all__ = (
    "InputBox",
    "Key",
    "Suggestion",
    "TextModel",
)

_MAX_UNDO = 200
_MAX_VISIBLE_LINES = 6            # the default most text lines shown (#389: the user can change it)
_MIN_VISIBLE_LINES = 2
_MAX_LINES_LIMIT = 60             # the most anyone can ask for (the surface caps it lower: half the chat)
_MAX_SUGGESTIONS = 8


# -- Text model ----------------------------------------------------------------------

@dataclass
class TextModel:
    """Text, cursor and selection anchor (character offsets), with undo."""

    text: str = ""
    cursor: int = 0
    anchor: int | None = None          # selection = [min(anchor, cursor), max(...)]
    _undo: list[tuple[str, int]] = field(default_factory=list)
    _redo: list[tuple[str, int]] = field(default_factory=list)

    # selection
    @property
    def selection(self) -> tuple[int, int] | None:
        if self.anchor is None or self.anchor == self.cursor:
            return None
        return (min(self.anchor, self.cursor), max(self.anchor, self.cursor))

    def selected_text(self) -> str:
        sel = self.selection
        return self.text[sel[0]:sel[1]] if sel else ""

    def select_all(self) -> None:
        self.anchor, self.cursor = 0, len(self.text)

    def select_word(self, pos: int) -> None:
        """Select the word at *pos* (a double-click, #451)."""
        self.anchor, self.cursor = word_bounds(self.text, pos)

    # editing
    def _snapshot(self) -> None:
        self._undo.append((self.text, self.cursor))
        del self._undo[:-_MAX_UNDO]
        self._redo.clear()

    def insert(self, chars: str) -> None:
        self._snapshot()
        sel = self.selection
        start, end = sel if sel else (self.cursor, self.cursor)
        self.text = self.text[:start] + chars + self.text[end:]
        self.cursor, self.anchor = start + len(chars), None

    def delete(self, forward: bool = False, word: bool = False) -> None:
        sel = self.selection
        if sel:
            self._snapshot()
            self.text = self.text[:sel[0]] + self.text[sel[1]:]
            self.cursor, self.anchor = sel[0], None
            return
        if forward:
            end = self._word_end(self.cursor) if word else min(len(self.text), self.cursor + 1)
            if end == self.cursor:
                return
            self._snapshot()
            self.text = self.text[:self.cursor] + self.text[end:]
        else:
            start = self._word_start(self.cursor) if word else max(0, self.cursor - 1)
            if start == self.cursor:
                return
            self._snapshot()
            self.text = self.text[:start] + self.text[self.cursor:]
            self.cursor = start
        self.anchor = None

    def set_text(self, text: str) -> None:
        if text != self.text:
            self._snapshot()
        self.text, self.cursor, self.anchor = text, len(text), None

    def clear(self) -> None:
        self.set_text("")

    def undo(self) -> None:
        if self._undo:
            self._redo.append((self.text, self.cursor))
            self.text, self.cursor = self._undo.pop()
            self.anchor = None

    def redo(self) -> None:
        if self._redo:
            self._undo.append((self.text, self.cursor))
            self.text, self.cursor = self._redo.pop()
            self.anchor = None

    # movement
    def _word_start(self, pos: int) -> int:
        while pos > 0 and self.text[pos - 1].isspace():
            pos -= 1
        while pos > 0 and not self.text[pos - 1].isspace():
            pos -= 1
        return pos

    def _word_end(self, pos: int) -> int:
        n = len(self.text)
        while pos < n and self.text[pos].isspace():
            pos += 1
        while pos < n and not self.text[pos].isspace():
            pos += 1
        return pos

    def _line_bounds(self, pos: int) -> tuple[int, int]:
        start = self.text.rfind("\n", 0, pos) + 1
        end = self.text.find("\n", pos)
        return start, (len(self.text) if end < 0 else end)

    def move(self, where: str, select: bool = False) -> None:
        """Move the cursor: left, right, word_left, word_right, home, end, up, down, start, end_all."""
        if select and self.anchor is None:
            self.anchor = self.cursor
        sel = self.selection
        if not select and sel and where in ("left", "right"):
            self.cursor, self.anchor = (sel[0] if where == "left" else sel[1]), None
            return
        pos = self.cursor
        if where == "left":
            pos = max(0, pos - 1)
        elif where == "right":
            pos = min(len(self.text), pos + 1)
        elif where == "word_left":
            pos = self._word_start(pos)
        elif where == "word_right":
            pos = self._word_end(pos)
        elif where == "home":
            pos = self._line_bounds(pos)[0]
        elif where == "end":
            pos = self._line_bounds(pos)[1]
        elif where == "start":
            pos = 0
        elif where == "end_all":
            pos = len(self.text)
        elif where in ("up", "down"):
            start, end = self._line_bounds(pos)
            column = pos - start
            if where == "up" and start > 0:
                p_start, p_end = self._line_bounds(start - 1)
                pos = min(p_start + column, p_end)
            elif where == "down" and end < len(self.text):
                n_start, n_end = self._line_bounds(end + 1)
                pos = min(n_start + column, n_end)
        self.cursor = pos
        if not select:
            self.anchor = None


# -- Keys and suggestions ------------------------------------------------------------

@dataclass(frozen=True)
class Key:
    """A key press, shaped like a Blender event."""

    type: str
    value: str = "PRESS"
    unicode: str = ""
    shift: bool = False
    ctrl: bool = False
    alt: bool = False
    oskey: bool = False


@dataclass(frozen=True)
class Suggestion:
    """One ``@`` suggestion: what the list shows and what gets inserted."""

    label: str
    insert: str
    kind: str = ""          # category, e.g. "object", "material" (the list's filter)
    icon: str = ""          # Blender icon name, e.g. "OUTLINER_OB_CAMERA"
    detail: str = ""        # shown dimmed on the right, e.g. "Camera"


# provider(query) -> suggestions; the host supplies one that searches the scene.
Provider = Callable[[str], list[Suggestion]]

_MOVES = {"LEFT_ARROW": "left", "RIGHT_ARROW": "right", "HOME": "home", "END": "end",
          "UP_ARROW": "up", "DOWN_ARROW": "down"}


@dataclass
class InputBox:
    """The chat's input box: editing, ``@`` suggestions, drawing."""

    model: TextModel = field(default_factory=TextModel)
    provider: Provider | None = None
    # "/" at the start of the message: the agent's own commands (Agent 8b), or None.
    command_provider: Provider | None = None
    placeholder: str = "Ask Coworker..."
    focused: bool = False
    busy: bool = False                     # a turn is running: show Stop
    attachment: str = ""                   # attached image name, if any
    actions: list[tuple[str, str]] = field(default_factory=list)
    suggestions: list[Suggestion] = field(default_factory=list)
    suggestion_index: int = 0
    # The @ list's filter row, like the native mention popup: (id, label, icon).
    categories: tuple[tuple[str, str, str], ...] = ()
    category: str = ""                     # "" = all
    match_count: int = 0
    _mention_start: int | None = None      # offset of the "@" being completed
    _slash: bool = False                   # completing a "/command" rather than an "@"
    # The mention that is finished (a pick was accepted, or Esc closed its list), as its text
    # ("@Key"): it stays closed while the caret is past it, wherever the text moved to (#740).
    _mention_done: str | None = None
    # What the @ list draws from: *collect* is called once per "@" (not on every key) and
    # *narrow* picks from its result for the typed text; without them *provider* is asked each time.
    collect: Callable[[], list] | None = None
    narrow: Callable[[list, str], list] | None = None
    _pool: list | None = None
    _pool_start: int = -1
    blink_phase: bool = True               # the host toggles this for the caret blink
    big_buttons: bool = False              # double-height buttons (the editor's full chat)
    attach_buttons: bool = True            # image picker / render / screen on the button row (#213)
    # The Coworker editor's own icon buttons in the box, left of the hint (#740): (action, icon),
    # ("", "") = a gap.  They replace the attach buttons.
    row_tools: tuple[tuple[str, str], ...] = ()
    approval: tuple[str, str] = ("", "")   # (label, icon) of the approval button left of Send (#240)
    _narrow: bool = False                  # set by draw(): the box is too thin for labelled buttons
    rect: Rect | None = None               # where the box was last drawn (for clicks)
    # Last drawn lines: (top, bottom, x0, start offset, text) and the measure used.
    _drawn: list[tuple[float, float, float, int, str]] = field(default_factory=list)
    _measure: Callable[[str, str, float], float] | None = None
    _size: float = 11.0
    # Long messages (#389): at most *max_lines* text lines show (the host keeps the user's
    # choice and hears of a change through *on_lines*), never more than *line_cap* (set by
    # the surface: about half the chat; 0 = no cap).  *scroll* is the first line shown.
    max_lines: int = _MAX_VISIBLE_LINES
    line_cap: int = 0
    scroll: int = 0
    on_lines: Callable[[int], None] | None = None
    # #626: the size was set by hand -- the box then shows exactly *max_lines* (within the cap)
    # instead of growing with its text; the host keeps it with the size (*on_sized* hears of it).
    sized: bool = False
    on_sized: Callable[[bool], None] | None = None
    resizing: bool = False                 # the top edge is being dragged
    _drag_lines: int = 0                   # ... and the lines it shows meanwhile
    # The last draw: every visual line, how many showed, where they start (x), the line
    # height, the box's height without its text, and (text, cursor, rows, width) -- when that
    # changes the caret is brought into view.
    _layout: list[tuple[int, str]] = field(default_factory=list)
    _visible: int = 0
    _x0: float = 0.0
    _line_h: float = 0.0
    _chrome_h: float = 0.0
    _seen: tuple = ()

    # -- suggestions -------------------------------------------------------------
    def _mention_query(self) -> str | None:
        """The text after an "@" (or a leading "/") the cursor is still in, or None."""
        text, pos = self.model.text, self.model.cursor
        self._slash = False
        if self.command_provider is not None and text.startswith("/") and pos >= 1                 and not any(ch.isspace() for ch in text[1:pos]):
            self._mention_start, self._slash = 0, True
            return text[1:pos]
        if self.provider is None:
            return None
        at = text.rfind("@", 0, pos)
        if at < 0 or (at > 0 and not text[at - 1].isspace()):
            return None
        done = self._mention_done
        if done is not None:
            if text.startswith(done + " ", at) and pos > at + len(done):
                return None             # a finished mention: the words after it are no query
            self._mention_done = None   # the caret went back into it, or the text changed
        query = text[at + 1:pos]
        if query.startswith('"'):       # @"Key Light": quoted, up to a closing quote (#740)
            query = query[1:]
            if '"' in query:
                return None
            query = '"' + query         # the provider is told it is quoted
        # Spaces are part of the name being looked for (#740): the host's provider says
        # whether anything still matches; the list is just empty (closed) when nothing does.
        if len(query) > 40:
            return None
        self._mention_start = at
        return query

    def close_list(self) -> None:
        """Close the @ list and forget what it was drawn from."""
        self.suggestions, self._mention_start = [], None
        self._pool = None

    def _refresh_suggestions(self, moved: bool = False) -> None:
        """Bring the list in step with the text.  *moved*: only the caret moved (arrows, Home,
        End): a list that is closed stays closed, so moving through a finished mention or past
        an Esc does not open it again (#740)."""
        if moved and not self.suggestions:
            return
        query = self._mention_query() if (self.provider or self.command_provider) is not None else None
        if query is None:
            self.close_list()
            return
        if self._slash:
            matches = list(self.command_provider(query))      # type: ignore[misc]
        elif self.collect is not None and self.narrow is not None:
            if self._pool is None or self._pool_start != self._mention_start:
                self._pool, self._pool_start = list(self.collect()), self._mention_start
            matches = [m for m in self.narrow(self._pool, query) if not self.category or m.kind == self.category]
        else:
            matches = [m for m in self.provider(query) if not self.category or m.kind == self.category]
        self.match_count = len(matches)
        self.suggestions = matches[:_MAX_SUGGESTIONS]
        self.suggestion_index = min(self.suggestion_index, max(0, len(self.suggestions) - 1))

    def set_category(self, category: str) -> None:
        """Filter the @ list to one category ("" = all)."""
        self.category = category
        self.suggestion_index = 0
        self._refresh_suggestions()

    def insert_mention(self) -> None:
        """What the @ Mention button does (#740): an "@" at the caret, with a space before it
        unless the caret is at the start or after whitespace, and the list opens as it does
        for a typed "@".  A selection is replaced, as typing would."""
        m = self.model
        sel = m.selection
        at = sel[0] if sel else m.cursor
        before = m.text[at - 1] if at > 0 else ""
        m.insert(("" if not before or before.isspace() else " ") + "@")
        self.suggestion_index = 0
        self._mention_done = None
        self._refresh_suggestions()

    def accept_suggestion(self, index: int | None = None) -> None:
        if not self.suggestions or self._mention_start is None:
            return
        pick = self.suggestions[self.suggestion_index if index is None else index]
        start = self._mention_start
        self.model.anchor = start       # the whole typed query, an opening quote too
        self.model.insert(pick.insert + " ")
        done = None if self._slash else pick.insert
        self.close_list()
        self._mention_done = done

    # -- host calls -----------------------------------------------------------------
    def paste(self, text: str) -> None:
        """The host's answer to a ``("paste", "")`` action."""
        if text:
            self.model.insert(text.replace("\r\n", "\n"))
            self._refresh_suggestions()

    def send(self) -> None:
        text = self.model.text.strip()
        if text:
            self.actions.append(("send", text))
            self.model.clear()
            self.model._undo.clear()  # a sent message isn't undone back into the box
        self.suggestions = []

    def place_cursor(self, x: float, y: float, select: bool = False, drag: bool = False) -> None:
        """Move the cursor to the character nearest (x, y) in the last drawn lines.

        *drag*: a drag past the top or bottom of the text reaches the lines scrolled out of
        view (one line a move, more the farther away), and the box scrolls to follow (#389)."""
        if not self._drawn or self._measure is None:
            return
        row = next((r for r in self._drawn if r[1] <= y <= r[0]), None)
        if row is None and drag:
            row = self._row_beyond(y)
        if row is None:
            row = self._drawn[0] if y > self._drawn[0][0] else self._drawn[-1]
        _top, _bottom, x0, start, piece = row
        best, best_dx = 0, abs(x - x0)
        for i in range(1, len(piece) + 1):
            dx = abs(x - (x0 + self._measure(piece[:i], "ui", self._size)))
            if dx < best_dx:
                best, best_dx = i, dx
        if select and self.model.anchor is None:
            self.model.anchor = self.model.cursor
        elif not select:
            self.model.anchor = None
        self.model.cursor = start + best
        self._refresh_suggestions()

    def _row_beyond(self, y: float) -> tuple[float, float, float, int, str] | None:
        """The hidden line a drag at *y* (above or below the shown text) reaches, or None."""
        if not self._layout or self._line_h <= 0 or not self._visible:
            return None
        top, bottom = self._drawn[0][0], self._drawn[-1][1]
        if y > top and self.scroll > 0:
            index = max(0, self.scroll - 1 - int((y - top) // self._line_h))
        elif y < bottom and self.scroll + self._visible < len(self._layout):
            index = min(len(self._layout) - 1, self.scroll + self._visible + int((bottom - y) // self._line_h))
        else:
            return None
        start, piece = self._layout[index]
        return (top, bottom, self._x0, start, piece)

    # -- long messages (#389) -----------------------------------------------------------
    def line_limit(self) -> int:
        """The most text lines the box shows now: the user's choice within the cap."""
        limit = max(_MIN_VISIBLE_LINES, int(self.max_lines))
        if self.line_cap > 0:
            limit = min(limit, max(_MIN_VISIBLE_LINES, self.line_cap))
        return limit

    def visible_lines(self, count: int) -> int:
        """Text lines shown for *count* lines of text: as many as it has, within the limit
        (while the top edge is dragged: the dragged size, so you see what you set).  A size set
        by hand (#626) is shown whatever the text's length."""
        if self.resizing:
            return max(_MIN_VISIBLE_LINES, self._drag_lines)
        if self.sized:
            return self.line_limit()
        return max(_MIN_VISIBLE_LINES, min(count, self.line_limit()))

    def set_max_lines(self, lines: int) -> int:
        """Set the most text lines (kept between the minimum and the cap); tell the host when
        it changed.  Returns the value set."""
        upper = self.line_cap if self.line_cap > 0 else _MAX_LINES_LIMIT
        lines = max(_MIN_VISIBLE_LINES, min(int(lines), max(_MIN_VISIBLE_LINES, upper), _MAX_LINES_LIMIT))
        if lines != self.max_lines:
            self.max_lines = lines
            if self.on_lines is not None:
                self.on_lines(lines)
        return lines

    def set_sized(self, sized: bool) -> None:
        """Size by hand (True) or grow with the text (False); tell the host when it changed (#626)."""
        if bool(sized) != self.sized:
            self.sized = bool(sized)
            if self.on_sized is not None:
                self.on_sized(self.sized)

    def reset_size(self) -> None:
        """Back to growing with the text (a double-click on the top edge, #626)."""
        self.set_sized(False)

    def lines_fitting(self, canvas: Canvas, height: float) -> int:
        """How many text lines fit in a box *height* tall (for the surface's cap)."""
        style = canvas.style
        return max(_MIN_VISIBLE_LINES, int((height - self._chrome(canvas)) // style.line_height))

    def begin_resize(self) -> None:
        """The top edge is pressed: a drag sizes the box from what it shows now."""
        self.resizing, self._drag_lines = True, max(_MIN_VISIBLE_LINES, self._visible)

    def drag_top(self, y: float) -> None:
        """The top edge is dragged to *y* (the box's bottom stays where it is)."""
        if not self.resizing or self.rect is None or self._line_h <= 0:
            return
        self._drag_lines = self.set_max_lines(round((y - self.rect.y - self._chrome_h) / self._line_h))
        self.set_sized(True)

    def end_resize(self) -> None:
        self.resizing = False

    def can_scroll(self) -> bool:
        """Is the text taller than the box (last draw)?"""
        return len(self._layout) > self._visible > 0

    def scroll_by(self, lines: int) -> bool:
        """Scroll the text *lines* down (negative: up); True when the text is taller than the
        box (then the wheel is the box's, even at an end)."""
        if not self.can_scroll():
            return False
        self.scroll = max(0, min(len(self._layout) - self._visible, self.scroll + int(lines)))
        return True

    def select_word_at(self, x: float, y: float) -> None:
        """Select the word at (x, y) in the last drawn lines (a double-click, #451)."""
        self.place_cursor(x, y)
        if self._drawn:
            self.model.select_word(self.model.cursor)

    # -- keys -------------------------------------------------------------------------
    def handle_key(self, key: Key) -> bool:
        """Apply *key*; return True when the box used it (the host then blocks it)."""
        if not self.focused:
            return False
        if key.value != "PRESS":
            return key.type not in ("LEFTMOUSE", "RIGHTMOUSE", "MIDDLEMOUSE")
        m, ctrl = self.model, key.ctrl or key.oskey
        # Ctrl+Up / Ctrl+Down: a taller or shorter box (#389); from what shows now, so a short
        # draft in a tall box shrinks at once.
        if key.ctrl and not (key.shift or key.alt or key.oskey) and key.type in ("UP_ARROW", "DOWN_ARROW"):
            shown = self.line_limit() if self.sized else min(self.line_limit(), max(_MIN_VISIBLE_LINES, len(self._layout)))
            self.set_max_lines(shown + 1 if key.type == "UP_ARROW" else shown - 1)
            self.set_sized(True)
            return True
        if self.suggestions:
            if key.type == "UP_ARROW":
                self.suggestion_index = (self.suggestion_index - 1) % len(self.suggestions)
                return True
            if key.type == "DOWN_ARROW":
                self.suggestion_index = (self.suggestion_index + 1) % len(self.suggestions)
                return True
            if key.type in ("TAB", "RET", "NUMPAD_ENTER"):
                self.accept_suggestion()
                return True
            if key.type == "ESC":
                if self._mention_start is not None and not self._slash:
                    self._mention_done = m.text[self._mention_start:m.cursor]
                self.close_list()
                return True
        if key.type in ("RET", "NUMPAD_ENTER"):
            if key.shift:
                m.insert("\n")
            else:
                self.send()
            return True
        if key.type == "ESC":
            self.focused = False
            self.actions.append(("blur", ""))
            return True
        # AltGr reported as Ctrl+Alt (other platforms / layouts) types characters too.
        if key.ctrl and key.alt and key.unicode and key.unicode.isprintable():
            m.insert(key.unicode)
            self._refresh_suggestions()
            return True
        if ctrl and key.type in ("A", "C", "X", "V", "Z", "Y"):
            if key.type == "A":
                m.select_all()
            elif key.type == "C" and m.selected_text():
                self.actions.append(("copy", m.selected_text()))
            elif key.type == "X" and m.selected_text():
                self.actions.append(("copy", m.selected_text()))
                m.delete()
            elif key.type == "V":
                self.actions.append(("paste", ""))
            elif key.type == "Z" and key.shift:
                m.redo()
            elif key.type == "Z":
                m.undo()
            elif key.type == "Y":
                m.redo()
            self._refresh_suggestions()
            return True
        if key.type in _MOVES:
            where = _MOVES[key.type]
            if ctrl and where in ("left", "right"):
                where = "word_" + where
            elif ctrl and where in ("home", "end"):
                where = "start" if where == "home" else "end_all"
            m.move(where, select=key.shift)
            self._refresh_suggestions(moved=True)
            return True
        if key.type == "BACK_SPACE":
            m.delete(word=ctrl)
            self._refresh_suggestions()
            return True
        if key.type == "DEL":
            m.delete(forward=True, word=ctrl)
            self._refresh_suggestions()
            return True
        # Typed characters, like Blender's text fields: Alt is fine (Blender reports
        # AltGr as Alt on Windows, so @ on a Spanish keyboard is Alt + "@"); Ctrl isn't.
        if key.unicode and not ctrl and key.unicode.isprintable():
            m.insert(key.unicode)
            self._refresh_suggestions()
            return True
        # Any other key while focused: swallow it, so editor shortcuts never fire.
        return key.type not in ("LEFTMOUSE", "RIGHTMOUSE", "MIDDLEMOUSE", "WHEELUPMOUSE", "WHEELDOWNMOUSE")

    # -- drawing ------------------------------------------------------------------------
    def height(self, canvas: Canvas, width: float) -> float:
        """Height the box needs at *width*: text lines (2 up to :meth:`line_limit`), then the
        button row."""
        visible = self.visible_lines(len(self._lines(canvas, width)))
        return self._chrome(canvas) + visible * canvas.style.line_height

    def _chrome(self, canvas: Canvas) -> float:
        """The box's height without its text lines: padding and the button row."""
        style = canvas.style
        margin, _gap, button_h = self._button_metrics(canvas)
        return style.pad + style.pad * 0.5 + button_h + margin

    # -- buttons -----------------------------------------------------------------------
    def _button_metrics(self, canvas: Canvas) -> tuple[float, float, float]:
        """(edge margin, gap between buttons, button height)."""
        style = canvas.style
        return style.pad * 0.75, style.pad * 0.5, style.unit * (1.6 if self.big_buttons else 1.0)

    def _buttons(self, canvas: Canvas) -> list[tuple[str, str, str, bool, float]]:
        """(id, label, icon, active, width), right to left, like the panel chat:
        Send, or Stop (+ Queue when there is text) while a turn runs."""
        style = canvas.style
        has_text = bool(self.model.text.strip())
        if self.busy:
            specs = [("stop", "Stop", "PAUSE", False)]
            if has_text:
                specs.append(("queue", "Queue", "ADD", False))
        else:
            specs = [("send", "Send", "PLAY", has_text)]
        if self.approval[1]:
            specs.append(("approval_menu", self.approval[0], self.approval[1], False))
        out = []
        for widget_id, label, icon, active in specs:
            # A thin sidebar: square icon buttons (#238). Permissions always: it changes rarely,
            # its icon and tooltip say which one, the dropdown switches it.
            if self._narrow or widget_id == "approval_menu":
                out.append((widget_id, "", icon, active, self._button_metrics(canvas)[2]))
                continue
            content = canvas.measure(label, "ui", style.font_size)
            if icon:
                content += canvas.icon_size() + style.pad * 0.5
            out.append((widget_id, label, icon, active, max(style.unit * 2.4, content + style.pad * 2.5)))
        return out

    def _text_width(self, canvas: Canvas, width: float) -> float:
        return width - 2 * canvas.style.pad

    def _lines(self, canvas: Canvas, width: float) -> list[tuple[int, str]]:
        """Visual lines as (start offset, text), wrapping by words like the view."""
        text_w = self._text_width(canvas, width)
        return wrap_offsets(self.model.text, text_w, canvas.measure, "ui", canvas.style.font_size) or [(0, "")]

    @staticmethod
    def _fit(canvas: Canvas, text: str, width: float) -> str:
        """*text* cut with an ellipsis to fit *width*."""
        size = canvas.style.font_size
        if canvas.measure(text, "ui", size) <= width:
            return text
        while text and canvas.measure(text + "\u2026", "ui", size) > width:
            text = text[:-1]
        return text + "\u2026" if text else ""

    def draw(self, canvas: Canvas, rect: Rect) -> list[tuple[str, str]]:
        """Draw the box into *rect* (its bottom part is used).

        Button clicks (from ``canvas.state``) land in :attr:`actions` like keys
        do; the return value is just the actions added by this draw.
        """
        style = canvas.style
        pad, u = style.pad, style.unit
        before = len(self.actions)
        self._narrow = rect.w < u * 8
        h = min(rect.h, self.height(canvas, rect.w))
        box = Rect(rect.x, rect.y, rect.w, h)
        self.rect, self._measure, self._size, self._drawn = box, canvas.measure, style.font_size, []
        # While its top edge is dragged the box counts as hovered (#532): the mouse rides the edge
        # and the box's height snaps to whole lines, so the mouse was in the box on one frame and
        # just above it on the next -- the ring (and the scroll hint) flickered on and off.
        hovered = canvas.state.hovered(box) or self.resizing
        canvas.box(box, colors=style.text_field, selected=self.focused)
        if self.focused or hovered:          # ready to type: the theme's text-cursor colour
            ring = style.cursor if self.focused else (style.cursor[0], style.cursor[1], style.cursor[2], 0.45)
            canvas.stroke(box, ring, style.radius(style.text_field))
        canvas.hit_areas.append((box, "input"))
        # The top edge: drag it to make the box taller or shorter (#389).  A few pixels each
        # side of the edge, over the text field (it wins there: it is added later).
        grip = max(3.0, 3.0 * style.scale)
        edge = Rect(box.x, box.top - grip, box.w, grip * 2)
        canvas.hit_areas.append((edge, "input_resize"))
        if self.resizing or canvas.state.hovered(edge):
            inset = style.radius(style.text_field)
            canvas.fill(Rect(box.x + inset, box.top - style.scale * 1.5, max(0.0, box.w - 2 * inset),
                             style.scale * 1.5), style.cursor)
        # The button row along the bottom: a shortcut hint on the left, buttons on the right.
        margin, gap, button_h = self._button_metrics(canvas)
        right = box.right - margin
        for widget_id, label, icon, active, button_w in self._buttons(canvas):
            button = Rect(right - button_w, box.y + margin, button_w, button_h)
            if canvas.button(button, widget_id, label, active=active, icon=icon):
                if widget_id in ("stop", "approval_menu"):     # the permissions dropdown is no Send
                    self.actions.append((widget_id, ""))
                else:
                    self.send()      # Send, or Queue (the host queues a send while a turn runs)
            right = button.x - gap
        # Attach, on the left of the row (#213): the image picker, a render, part of the screen.
        left = box.x + margin
        if self.row_tools:
            groups: list[list[tuple[str, str]]] = [[]]
            for action, icon in self.row_tools:
                if action:
                    groups[-1].append((action, icon))
                elif groups[-1]:
                    groups.append([])
            for group in groups:                    # each group one joined row of squares
                fits = [t for i, t in enumerate(group) if left + (i + 1) * button_h <= right - gap]
                if not fits:
                    break
                for i, (action, icon) in enumerate(fits):
                    button = Rect(left, box.y + margin, button_h, button_h)
                    if canvas.button(button, "tool:" + action, "", icon=icon, corners=row_corners(i, len(fits))):
                        self.actions.append((action, ""))
                    left = button.right
                left += gap * 1.5
        elif self.attach_buttons:
            attach = [("attach_menu", "IMAGE_DATA")]
            if not self._narrow:
                attach += [("attach_render", "RENDER_STILL"), ("attach_screen", "MAKE_SCREENSHOT")]
            fits = [a for i, a in enumerate(attach) if left + (i + 1) * button_h <= right - gap]
            for i, (widget_id, icon) in enumerate(fits):       # one joined row of squares (#269)
                button = Rect(left, box.y + margin, button_h, button_h)
                if canvas.button(button, widget_id, "", icon=icon, corners=row_corners(i, len(fits))):
                    self.actions.append((widget_id, ""))
                left = button.right
            left += gap * 0.5
        # The text colour of the field's current state: light on the normal field,
        # the selected-text colour on the focused (often light) field.
        hint_base = style.text_field.text_sel if self.focused else style.text_field.text
        hint_color = (hint_base[0], hint_base[1], hint_base[2], 0.55)
        hint = self._fit(canvas, "Enter to send  \u00b7  Shift+Enter: new line  \u00b7  @ to mention",
                         right - left - 2 * pad)
        if hint:
            canvas.label(Rect(left + pad * 0.5, box.y + margin, right - left - pad, button_h), hint, hint_color)
        top = box.top - pad
        text_color = style.text_field.text_sel if self.focused else style.text_field.text
        lines = self._lines(canvas, rect.w)
        text_area = Rect(box.x + pad * 0.25, box.y + margin + button_h, box.w - pad * 0.5,
                         max(0.0, top - box.y - margin - button_h + pad * 0.75))
        canvas.push_clip(text_area)
        size = style.font_size
        if not self.model.text:
            hint_text = self._fit(canvas, self.placeholder, self._text_width(canvas, rect.w))
            canvas.label(Rect(box.x + pad, top - style.line_height, box.w, style.line_height),
                         hint_text, (text_color[0], text_color[1], text_color[2], 0.5))
            if self.focused and self.blink_phase:     # the caret, ready at the start
                canvas.fill(Rect(box.x + pad, top - style.line_height * 0.9,
                                 max(1.0, style.scale * 1.5), style.line_height * 0.8), style.cursor)
            self._drawn.append((top, top - style.line_height, box.x + pad, 0, ""))
            lines = []
        # Text taller than the box scrolls (#389).  When the caret moved or the text changed
        # (typing, keys, paste, a click or drag), scroll just enough to show the caret's line;
        # otherwise keep where the wheel left it.
        visible = self.visible_lines(len(lines))
        cur_line = max((i for i, (start, _) in enumerate(lines) if start <= self.model.cursor), default=0)
        seen = (self.model.text, self.model.cursor, visible, round(rect.w))
        if seen != self._seen:
            self._seen = seen
            if cur_line < self.scroll:
                self.scroll = cur_line
            elif cur_line >= self.scroll + visible:
                self.scroll = cur_line - visible + 1
        self.scroll = max(0, min(self.scroll, len(lines) - visible))
        first = self.scroll
        self._layout, self._visible, self._x0 = lines, visible, box.x + pad
        self._line_h, self._chrome_h = style.line_height, self._chrome(canvas)
        sel = self.model.selection
        for row, (start, piece) in enumerate(lines[first:first + visible]):
            line_top = top - row * style.line_height
            base = line_top - style.line_height + (style.line_height - size) / 2 + size * 0.2
            x0 = box.x + pad
            end = start + len(piece)
            if sel and sel[0] < end + 1 and sel[1] > start:
                a, b = max(sel[0], start), min(sel[1], end)
                xa = x0 + canvas.measure(piece[:a - start], "ui", size)
                xb = x0 + canvas.measure(piece[:b - start], "ui", size) + (4 if sel[1] > end else 0)
                canvas.fill(Rect(xa, line_top - style.line_height, max(2.0, xb - xa), style.line_height),
                            style.selection)
            canvas.text(x0, base, piece, text_color)
            self._drawn.append((line_top, line_top - style.line_height, x0, start, piece))
            is_cursor_line = start <= self.model.cursor <= end and (row + first) == cur_line
            if self.focused and self.blink_phase and is_cursor_line:
                cx = x0 + canvas.measure(piece[:self.model.cursor - start], "ui", size)
                canvas.fill(Rect(cx, line_top - style.line_height * 0.9,
                                 max(1.0, style.scale * 1.5), style.line_height * 0.8), style.cursor)
        if len(lines) > visible:
            self._draw_scroll_hint(canvas, box, top, visible, len(lines), hovered or self.focused)
        canvas.pop_clip()
        if self.suggestions:
            # Commands carry a description: give their list more room.
            self._draw_suggestions(canvas, Rect(box.x, box.top, min(box.w, u * (24 if self._slash else 14)), 0))
        return self.actions[before:]

    def _draw_scroll_hint(self, canvas: Canvas, box: Rect, top: float, visible: int, total: int,
                          near: bool) -> None:
        """A thin handle along the right of the text: where the shown lines are in the
        message (like the chat's scrollbar with the mouse away; not draggable)."""
        style = canvas.style
        track_h = visible * style.line_height
        handle_h = max(style.line_height * 0.75, track_h * visible / total)
        travel = track_h - handle_h
        y = top - handle_h - (self.scroll / max(1, total - visible)) * travel
        width = 3.0 * style.ui_scale
        item = style.scroll.item
        alpha = item[3] * (0.8 if near else 0.45)
        canvas.fill(Rect(box.right - style.pad * 0.5 - width, y, width, handle_h),
                    (item[0], item[1], item[2], alpha), width / 2)

    def _draw_suggestions(self, canvas: Canvas, anchor: Rect) -> None:
        """The @ list above the box: a filter row (All + one icon per category),
        the match count, then one row per match led by its type icon."""
        style = canvas.style
        u, pad = style.unit, style.pad
        row_h = u
        header = 2 if self.categories and not self._slash else 0
        rows = len(self.suggestions) or 1
        h = row_h * (rows + header) + pad
        panel = Rect(anchor.x, anchor.y + pad * 0.5, anchor.w, h)
        canvas.box(panel, colors=style.tooltip)
        side = canvas.icon_size()
        top = panel.top - pad * 0.5
        soft = (style.tooltip.text[0], style.tooltip.text[1], style.tooltip.text[2], 0.6)
        if self.categories and not self._slash:
            frow = Rect(panel.x + pad * 0.5, top - row_h, panel.w - pad, row_h)
            canvas.icon(Rect(frow.x, frow.y + (row_h - side) / 2, side, side), "VIEWZOOM", soft)
            bx = frow.x + side + pad * 0.5
            all_w = u * 1.8
            if canvas.button(Rect(bx, frow.y, all_w, row_h), "mcat:", "All", active=not self.category):
                self.set_category("")
            bx += all_w
            for cat_id, label, icon in self.categories:
                if bx + u * 1.15 > frow.right:
                    break
                if canvas.button(Rect(bx, frow.y, u * 1.15, row_h), "mcat:" + cat_id, "", icon=icon,
                                 active=self.category == cat_id):
                    self.set_category(cat_id)
                bx += u * 1.15
            top -= row_h
            count = Rect(panel.x + pad * 0.5, top - row_h, panel.w - pad, row_h)
            canvas.icon(Rect(count.x, count.y + (row_h - side) / 2, side, side), "SORTBYEXT", soft)
            canvas.label(Rect(count.x + side + pad * 0.5, count.y, count.w, row_h),
                         "{:d} match{:s}".format(self.match_count, "" if self.match_count == 1 else "es"), soft)
            top -= row_h
        if not self.suggestions:
            canvas.label(Rect(panel.x + pad, top - row_h, panel.w - 2 * pad, row_h), "Nothing matches", soft)
        for i, sug in enumerate(self.suggestions):
            r = Rect(panel.x + pad * 0.25, top - (i + 1) * row_h, panel.w - pad * 0.5, row_h)
            widget_id = "mention:{:d}".format(i)     # not "suggest:": the reply's buttons use that (#268)
            current = i == self.suggestion_index
            if current or canvas.state.hovered(r):
                canvas.fill(r, style.button.inner_sel if current else style.tooltip.inner_sel,
                            style.radius(style.button))
            text = style.button.text_sel if current else style.tooltip.text
            x = r.x + pad * 0.5
            if sug.icon:
                canvas.icon(Rect(x, r.y + (row_h - side) / 2, side, side), sug.icon, text)
                x += side + pad * 0.5
            canvas.label(Rect(x, r.y, r.right - x, row_h), sug.label, text)
            if sug.detail:
                # Right-aligned in the room after the name, cut with "..." -- never over it.
                room = r.right - pad * 1.5 - (x + canvas.measure(sug.label, "ui", style.font_size) + pad)
                detail = sug.detail
                while detail and canvas.measure(detail + "...", "ui", style.font_size) > room:
                    detail = detail[:-1]
                if detail != sug.detail:
                    detail = detail.rstrip() + "..." if len(detail) > 2 else ""
                if detail:
                    canvas.label(Rect(r.x, r.y, r.w - pad * 0.5, row_h), detail,
                                 (text[0], text[1], text[2], 0.55), align="right")
            canvas.hit_areas.append((r, widget_id))
            if canvas.state.clicked == widget_id:
                self.accept_suggestion(i)
