# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The Coworker entries for the whole timeline (#742), bpy-free: Make Chapters, Find Highlights..., Stop while a search runs,
Check Picks and Markers.

One list, ``ENTRIES``.  The header's **Marker** menu (a Coworker section drawn like the one in the Strip menu), the
toolshelf's **Marker** tab (Bforartists with its toolshelf tabs on) and the sidebar's **Marker** tab (Blender, and
Bforartists with the tabs off) draw from it, so the same entry has the same label, icon and order everywhere.  The rule:
the operators are in the header, the sidebar tab and the toolshelf tab carry the menu's name, and the toolshelf is a
shorthand of the menu.
"""

from __future__ import annotations

__all__ = (
    "ENTRIES",
    "Entry",
    "MarkerButton",
    "OPERATORS",
    "draw_entry",
    "draw_section",
    "draw_toolshelf",
    "rows",
)

from dataclasses import dataclass
from typing import Any, Callable

from . import icons

# The operators the entries run (a table the wand tests read: each must be a registered wand with a tooltip).
OPERATORS = ("bfacw.make_chapters", "bfacw.highlights_find", "bfacw.highlights_stop", "bfacw.highlights_check",
             "bfacw.highlights_markers")


@dataclass(frozen=True)
class Entry:
    """One entry: *icon* names Coworker's own PNG (``""`` for none), *fallback* the Blender icon used without it; *cls*
    the operator's class in ``bpy.types`` (the entry is left out where it is not registered); *when*: ``""`` always,
    ``"running"`` only while a search runs, ``"picks"`` only once there are picks; *toggle*: drawn pressed when *on*."""

    id: str
    label: str
    operator: str
    cls: str
    fallback: str
    icon: str = ""
    when: str = ""
    toggle: bool = False


ENTRIES: tuple[Entry, ...] = (
    Entry("chapters", "Make Chapters...", "bfacw.make_chapters", "BFACW_OT_make_chapters", "MARKER_HLT", "chapters"),
    Entry("find", "Find Highlights...", "bfacw.highlights_find", "BFACW_OT_highlights_find", "VIEWZOOM"),
    Entry("stop", "Stop Find Highlights", "bfacw.highlights_stop", "BFACW_OT_highlights_stop", "CANCEL", when="running"),
    Entry("check", "Check Picks", "bfacw.highlights_check", "BFACW_OT_highlights_check", "FILE_REFRESH", when="picks"),
    Entry("markers", "Markers", "bfacw.highlights_markers", "BFACW_OT_highlights_markers", "MARKER", when="picks",
          toggle=True),
)


def rows(running: bool = False, picks: bool = False, registered: Callable[[str], bool] = lambda cls: True) -> list[Entry]:
    """The entries to show, in order: *registered* says whether an operator class exists (Make Chapters is its own module)."""
    shown = {"": True, "running": bool(running), "picks": bool(picks)}
    return [e for e in ENTRIES if shown[e.when] and registered(e.cls)]


def _blender_icon(name: str) -> str:
    from ..shared import icon as safe_icon
    return safe_icon(name)


def draw_entry(layout: Any, entry: Entry, *, text: str | None = None, on: bool = False) -> Any:
    """One entry as a button: its icon (Coworker's PNG, else the Blender fallback), pressed for a toggle that is *on*."""
    value = icons.icon_id(entry.icon) if entry.icon else 0
    kwargs: dict[str, Any] = {"text": entry.label if text is None else text}
    kwargs.update({"icon_value": value} if value else {"icon": _blender_icon(entry.fallback)})
    if entry.toggle:
        kwargs["depress"] = bool(on)
    return layout.operator(entry.operator, **kwargs)


def draw_section(layout: Any, shown: list[Entry], markers_on: bool = False) -> None:
    """The section of the Marker menu (and the sidebar's buttons): the entries one under the other."""
    for entry in shown:
        draw_entry(layout, entry, on=markers_on)


class MarkerButton:
    """One entry for Bforartists' ``draw_entries`` (icon only when the region is narrow, with its name at four columns)."""

    __slots__ = ("entry", "on", "poll")

    def __init__(self, entry: Entry, on: bool = False):
        self.entry, self.on, self.poll = entry, on, True

    def draw(self, layout: Any, *, as_icon: bool) -> None:
        draw_entry(layout, self.entry, text="" if as_icon else None, on=self.on)


def draw_toolshelf(layout: Any, context: Any, shown: list[Entry], markers_on: bool = False, tools: Any = None) -> None:
    """The Marker tab's panel: Bforartists' own grid, else a plain column (as the Reframe panel)."""
    if tools is None:
        try:
            from bl_ui import space_toolsystem_common as tools  # pylint: disable=import-error
        except ImportError:
            tools = None
    draw = getattr(tools, "draw_entries", None)
    buttons = [MarkerButton(e, markers_on) for e in shown]
    if draw is not None:
        try:
            draw(layout, context, buttons)
            return
        except Exception:  # pylint: disable=broad-exception-caught
            pass
    col = layout.column(align=True)
    for button in buttons:
        button.draw(col, as_icon=False)
