# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The Reframe entries, once (#622, #742), bpy-free.

One list, ``ENTRIES``, says what Reframe offers: pan and zoom (a panel of their own, #759), Centre Crop, Blur Fill, Zoom To, Follow Subject (and
Stop while it runs), the split layouts with Swap, and Reset Framing.  Each entry has an id, an operator with its
properties, one label, one icon (Coworker's own PNG, else a Blender icon) and a group.  The Strip > Reframe menu, the
Reframe Layout menu, Bforartists' toolshelf panel and the Blender sidebar box are all drawn from it, so they cannot drift
apart: the same name and the same icon wherever an action appears.

Bforartists' ``bl_ui.space_toolsystem_common.draw_entries(layout, context, entries)`` snaps icon buttons into a grid by
the region's width (icon only when narrow, with names at four columns).  An entry only needs ``poll`` and
``draw(layout, as_icon=...)``; :class:`ReframeButton` is that.

An entry always names the same operator, on a plain strip and on a part of a split alike: ``bfacw.reframe`` handles a
part of a split itself (#746).
"""

from __future__ import annotations

__all__ = (
    "ENTRIES",
    "Entry",
    "OPERATORS",
    "PREVIEW_VIEWS",
    "ReframeButton",
    "SECTIONS",
    "PAN_PANEL",
    "SEPARATOR",
    "draw_entry",
    "draw_menu",
    "draw_toolshelf",
    "entries",
    "rows",
    "shows_in",
)

from dataclasses import dataclass
from typing import Any

from . import icons
from . import reframe_layout as rl

# Where the Reframe panels show: both views with a timeline, and the Preview alone (it works on the
# picture; the Video panel stays out of the Preview alone, #504).
PREVIEW_VIEWS = frozenset({"SEQUENCER", "SEQUENCER_PREVIEW", "PREVIEW"})

# Between groups of buttons.  ``draw_entries`` compares with its own ``Separator``; the panel swaps it in.
SEPARATOR = object()

ZOOM_TO_MENU = "BFACW_MT_reframe_zoom_to"

PAN_PANEL = "pan"          # the place of the Pan and Zoom panel (toolshelf Strip tab, sidebar Tool tab): its own panel (#759)

# The operators the entries run (a table the wand tests read: each must be a registered wand with a tooltip).
OPERATORS = ("bfacw.reframe", "bfacw.reframe_layout", "bfacw.reframe_follow_subject", "bfacw.reframe_frame_subject", "bfacw.reframe_follow_stop",
             "bfacw.reframe_swap", "bfacw.reframe_reset")


@dataclass(frozen=True)
class Entry:
    """One Reframe action.  *icon* names Coworker's own PNG (``wand/icons.py``, ``""`` for none), *fallback* the Blender
    icon used without it.  *layout* is the layout id the button shows pressed for.  *menu*: a submenu instead of an operator.  *where*:
    the places that draw it (``"reframe"`` the Strip > Reframe menu, ``"layout"`` the Reframe Layout menu, ``"panel"``
    the Reframe toolshelf panel and the Blender sidebar box, ``"pan"`` the Pan and Zoom panel of both).  *running*: only while Follow Subject runs."""

    id: str
    label: str
    group: str
    operator: str = ""
    props: tuple = ()
    icon: str = ""
    fallback: str = "NONE"
    layout: str = ""
    menu: str = ""
    where: tuple = ("reframe", "panel")
    running: bool = False
    enabled: bool = True


def _move(ident: str, label: str, icon: str) -> Entry:
    return Entry("move_" + ident.lower(), label, "move", "bfacw.reframe", (("action", ident),), "", icon,
                 where=("reframe", PAN_PANEL))


def _layouts() -> tuple[Entry, ...]:
    out = []
    for item in rl.LAYOUTS:
        if len(item.parts) > 1:
            out.append(Entry(item.id, item.short or item.label, "layout", "bfacw.reframe_layout",
                             (("layout", item.id),), item.icon, item.fallback, item.id,
                             where=("layout", "panel"), enabled=item.ready))
    return tuple(out)


def _build() -> tuple[Entry, ...]:
    by_id = {item.id: item for item in rl.LAYOUTS}
    full, blur, tracked = by_id["full"], by_id["full_blur"], by_id["full_tracked"]
    return (
        _move("LEFT", "Pan Left", "TRIA_LEFT"), _move("RIGHT", "Pan Right", "TRIA_RIGHT"),
        _move("UP", "Pan Up", "TRIA_UP"), _move("DOWN", "Pan Down", "TRIA_DOWN"),
        _move("ZOOM_IN", "Zoom In", "ZOOM_IN"), _move("ZOOM_OUT", "Zoom Out", "ZOOM_OUT"),
        Entry(full.id, full.short, "frame", "bfacw.reframe", (("action", "CROP"),), full.icon, full.fallback, full.id),
        Entry(blur.id, blur.short, "frame", "bfacw.reframe", (("action", "BLUR_FILL"),), blur.icon, blur.fallback, blur.id),
        Entry("zoom_to", "Zoom To", "frame", icon="", fallback="ZOOM_IN", menu=ZOOM_TO_MENU, where=("reframe",)),
        Entry(tracked.id, tracked.short, "follow", "bfacw.reframe_follow_subject", (), tracked.icon, tracked.fallback,
              tracked.id),
        Entry("frame_subject", "Frame Subject", "follow", "bfacw.reframe_frame_subject", (), "reframe_frame_subject", "VIEWZOOM"),
        Entry("follow_stop", "Stop Follow Subject", "follow", "bfacw.reframe_follow_stop", (), "", "CANCEL",
              running=True),
        *_layouts(),
        Entry("swap", "Swap", "layout", "bfacw.reframe_swap", (), "", "ARROW_LEFTRIGHT", where=("layout", "panel")),
        # the one that throws framing away goes last (wand rules, #610)
        Entry("reset", "Reset Framing", "reset", "bfacw.reframe", (("action", "RESET_FRAMING"),), "", "LOOP_BACK"),
    )


ENTRIES: tuple[Entry, ...] = _build()

# The Blender sidebar box of Reframe: (title, groups).  The toolshelf has no titles (its grid is icons and names).  Pan and
# Zoom is a panel of its own (``PAN_PANEL``).
SECTIONS = (("One picture", ("frame", "follow")), ("Split in two", ("layout",)),
            ("", ("reset",)))


def shows_in(view_type: Any) -> bool:
    """Whether the Reframe panels show in a Sequencer area of this view type."""
    return view_type in PREVIEW_VIEWS


def _blender_icon(name: str) -> str:
    from ..shared import icon as safe_icon
    return safe_icon(name)


def rows(where: str, running: str = "", scope: tuple = ()) -> list[Any]:
    """The entries of one place, in order, with ``SEPARATOR`` between groups.  *running* is Follow Subject's progress
    text ("" when it is not running: its Stop entry is left out).  *scope*: only these groups (all when empty)."""
    out: list[Any] = []
    last = ""
    for entry in ENTRIES:
        if where not in entry.where or (entry.running and not running) or (scope and entry.group not in scope):
            continue
        if last and entry.group != last:
            out.append(SEPARATOR)
        out.append(entry)
        last = entry.group
    return out


def _text(entry: Entry, running: str = "") -> str:
    if entry.running and running:
        return "{:s} ({:s})".format(entry.label, running)
    return entry.label


def draw_entry(layout: Any, entry: Entry, *, text: str | None = None, current: str = "",
               running: str = "", previews: bool = True) -> Any:
    """Draw *entry* as one button (or submenu) in *layout*: its icon (Coworker's PNG, else the Blender fallback; with
    *previews* False the Blender icon only, see ``reframe_layouts._draw_buttons``), pressed when it is *current*,
    greyed out when it is not buildable yet."""
    text = _text(entry, running) if text is None else text
    value = icons.icon_id(entry.icon) if entry.icon and previews else 0
    icon_args: dict[str, Any] = {"icon_value": value} if value else {"icon": _blender_icon(entry.fallback)}
    if entry.menu:
        return layout.menu(entry.menu, text=text, **icon_args)
    host = layout
    if not entry.enabled:
        host = layout.row(align=True)
        host.enabled = False
    kwargs: dict[str, Any] = dict(icon_args, text=text)
    if entry.layout:
        kwargs["depress"] = current == entry.layout
    op = host.operator(entry.operator, **kwargs)
    for name, value_ in entry.props:
        setattr(op, name, value_)
    return op


class ReframeButton:
    """One entry for Bforartists' ``draw_entries`` (icon only when the region is narrow, with its name at four columns)."""

    __slots__ = ("entry", "current", "running", "previews", "poll")

    def __init__(self, entry: Entry, current: str = "", running: str = "", previews: bool = True):
        self.entry, self.current, self.running, self.previews = entry, current, running, previews
        self.poll = True

    def draw(self, layout: Any, *, as_icon: bool) -> None:
        if self.poll:
            draw_entry(layout, self.entry, text="" if as_icon else _text(self.entry, self.running),
                       current=self.current, running=self.running, previews=self.previews)


def entries(current: str = "", separator: Any = SEPARATOR, running: str = "", previews: bool = True,
            where: str = "panel") -> list[Any]:
    """The toolshelf's entries (everything of the panel *where*, in order), buttons for ``draw_entries``; *separator*
    between the groups (Bforartists' own ``Separator``)."""
    out: list[Any] = []
    for row in rows(where, running):
        out.append(separator if row is SEPARATOR else ReframeButton(row, current, running, previews))
    return out


def draw_menu(layout: Any, where: str, current: str = "", running: str = "") -> None:
    """A menu's entries (``where``: ``"reframe"`` or ``"layout"``), named and iconed as in the toolshelf."""
    for row in rows(where, running):
        if row is SEPARATOR:
            layout.separator()
        else:
            draw_entry(layout, row, current=current, running=running)


def draw_toolshelf(layout: Any, context: Any, current: str, tools: Any = None, running: str = "",
                   where: str = "panel") -> None:
    """The toolshelf panel's drawing: Bforartists' own grid (icon buttons by the region's width, names at four
    columns, as the Video panel), else a plain column.  *tools* is ``bl_ui.space_toolsystem_common`` (found
    when ``None``).  An exception from the helper (Bforartists changed it) falls back to the column too."""
    if tools is None:
        try:
            from bl_ui import space_toolsystem_common as tools  # pylint: disable=import-error
        except ImportError:
            tools = None
    draw = getattr(tools, "draw_entries", None)
    separator = getattr(tools, "Separator", None)
    if draw is not None and separator is not None:
        try:
            draw(layout, context, entries(current, separator, running, where=where))
            return
        except Exception:  # pylint: disable=broad-exception-caught
            pass                      # a half-drawn grid may be in the layout; the column follows it
    col = layout.column(align=True)
    for entry in entries(current, SEPARATOR, running, where=where):
        if entry is not SEPARATOR:
            entry.draw(col, as_icon=False)
