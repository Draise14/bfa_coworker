# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Where Coworker's video panels sit (#742), bpy-free.

* Bforartists with its toolshelf tabs on: the plain operator buttons are in the left toolshelf, in the tab called
  **Strip** (the tab of Bforartists' own Transform, Split, Retiming and Connect panels, and the name of the header's
  Strip menu); lists and properties stay in the right sidebar, tab **Coworker**.
* Blender, and Bforartists with the tabs off: everything is in the sidebar's **Coworker** tab.

The poll rules of the panels read these helpers, so every panel of a place follows the same rule.
"""

from __future__ import annotations

__all__ = (
    "SHELF_CATEGORY",
    "SIDEBAR_CATEGORY",
    "SHELF_ORDER",
    "SIDEBAR_ORDER",
    "shelf_poll",
    "sidebar_poll",
    "tabs_on",
)

from typing import Any

SHELF_CATEGORY = "Strip"
SIDEBAR_CATEGORY = "Coworker"

# After Bforartists' own panels of the Strip tab (those have order 0 and are registered first).
SHELF_ORDER = {"video": 10, "reframe": 11, "zoom_to": 12, "highlights": 13}
# The sidebar: the Video panel first, then the rest in the order they are registered (equal numbers).
SIDEBAR_ORDER = {"video": 0, "reframe": 1, "zoom_to": 1, "highlights": 1}


def tabs_on(space: Any) -> bool:
    """Bforartists' toolshelf tabs are on (Blender's space has no such property)."""
    return bool(getattr(space, "show_toolshelf_tabs", False))


def shelf_poll(space: Any, views: Any) -> bool:
    """The toolshelf copy of a panel: tabs on, in one of *views*."""
    return tabs_on(space) and getattr(space, "view_type", "") in views


def sidebar_poll(space: Any, views: Any) -> bool:
    """The sidebar copy of a panel that has a toolshelf copy: in one of *views*, tabs off or no tabs at all."""
    return getattr(space, "view_type", "") in views and not tabs_on(space)
