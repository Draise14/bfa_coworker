# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The file path of a movie strip (#734).

Bforartists 5.2.3 reads ``strip.filepath`` two characters short when the movie lies directly in
the .blend's folder (``//clip60.m`` for ``clip60.mp4``); the folder part is right and
``strip.elements[0].filename`` holds the real name.  :func:`movie_filepath` takes the folder from
``filepath`` and the name from the first element, and returns ``filepath`` unchanged wherever
that is already right (Blender, sub-folders, absolute paths).  No ``bpy`` here.
"""

from __future__ import annotations

from typing import Any


def movie_filepath(strip: Any) -> str:
    """``strip.filepath`` with its file name taken from ``strip.elements[0].filename``."""
    raw = str(getattr(strip, "filepath", "") or "")
    if not raw:
        return raw
    try:
        name = str(strip.elements[0].filename or "")
    except (AttributeError, IndexError, TypeError, KeyError):
        return raw
    if not name:
        return raw
    cut = max(raw.rfind("/"), raw.rfind("\\")) + 1
    if raw[cut:] == name:
        return raw
    return raw[:cut] + name
