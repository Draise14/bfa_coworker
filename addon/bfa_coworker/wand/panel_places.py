# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Where Coworker's video panels sit (#742), bpy-free.

The rule (the maintainer's, 2026-12-01): the operators are in the header, the properties are in the sidebar tabs that
connect the tool to the header, and the left toolshelf is a shorthand of those operators; the tab names are the menus' names.

* Bforartists with its toolshelf tabs on: the plain operator buttons are in the left toolshelf: tab **Strip** for what is
  done to strips (the tab of Bforartists' own Transform, Split, Retiming and Connect panels, and the name of the header's
  Strip menu: Video, Reframe, Zoom To), tab **Marker** for what works on the whole timeline (the header's Marker menu:
  Make Chapters, Find Highlights...).  Lists and properties are in the right sidebar: **Tool** (Reframe's Frame Inside
  sliders), **Marker** (the Highlights picks), **Coworker** (the chat).
* Blender, and Bforartists with the tabs off: the buttons are in the sidebar too: Pan and Zoom, Reframe and Zoom To in **Tool**, the
  Marker entries above the picks in **Marker**, the Video panel in **Coworker**.

The poll rules of the panels read these helpers, so every panel of a place follows the same rule.
"""

from __future__ import annotations

__all__ = (
    "SHELF_CATEGORY",
    "MARKER_CATEGORY",
    "MARKER_ORDER",
    "SIDEBAR_CATEGORY",
    "TOOL_CATEGORY",
    "TOOL_ORDER",
    "SHELF_ORDER",
    "SIDEBAR_ORDER",
    "shelf_poll",
    "sidebar_poll",
    "tabs_on",
)

from typing import Any

SHELF_CATEGORY = "Strip"
SIDEBAR_CATEGORY = "Coworker"
MARKER_CATEGORY = "Marker"        # the header's Marker menu, its sidebar tab and its toolshelf tab (#742)
TOOL_CATEGORY = "Tool"            # the sidebar's tab of the active tool: Reframe's properties and Zoom To are tools (#742)

# After Bforartists' own panels of the Strip tab (those have order 0 and are registered first).
SHELF_ORDER = {"video": 10, "pan_zoom": 11, "reframe": 12, "zoom_to": 13}
# The sidebar: the Video panel first, then the rest in the order they are registered (equal numbers).
SIDEBAR_ORDER = {"video": 0}
# The Marker tab (the sidebar's, and the toolshelf's): the buttons first, then the picks.
MARKER_ORDER = {"buttons": 0, "highlights": 1}
# The Tool tab: after the editor's own Active Tool panel (order 0, registered first).
TOOL_ORDER = {"pan_zoom": 10, "reframe": 11, "zoom_to": 12}


def tabs_on(space: Any) -> bool:
    """Bforartists' toolshelf tabs are on (Blender's space has no such property)."""
    return bool(getattr(space, "show_toolshelf_tabs", False))


def shelf_poll(space: Any, views: Any) -> bool:
    """The toolshelf copy of a panel: tabs on, in one of *views*."""
    return tabs_on(space) and getattr(space, "view_type", "") in views


def sidebar_poll(space: Any, views: Any) -> bool:
    """The sidebar copy of a panel that has a toolshelf copy: in one of *views*, tabs off or no tabs at all."""
    return getattr(space, "view_type", "") in views and not tabs_on(space)
