# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Safe values for code a tool builds and sends to Blender (#691).

A tool that formats text into Python code must put every model- or user-supplied value in
as a literal (``repr()``), never as raw text: a quote in an object name then cannot end the
string and start code.  These helpers refuse what is not a plain value, with a message
naming the argument, so the tool can answer with a clear error instead of a syntax error
in Blender.
"""

__all__ = (
    "number_literal",
    "int_literal",
    "number_list_literal",
    "parse_rgba",
    "split_property_path",
    "is_plain_asset_id",
)

import math
import re


def number_literal(label: str, value: object) -> str:
    """``repr`` of a number (a bool stays a bool); ``ValueError`` for anything else, ``nan`` and ``inf`` too."""
    if isinstance(value, bool):
        return repr(value)
    if isinstance(value, int):
        return repr(value)
    if isinstance(value, float) and math.isfinite(value):
        return repr(value)
    raise ValueError("{:s} must be a number, got {!r}.".format(label, value))


def int_literal(label: str, value: object) -> str:
    """``repr`` of a whole number (``3`` and ``3.0`` pass; ``3.5``, text, ``nan`` do not)."""
    if isinstance(value, float) and math.isfinite(value) and value == int(value):
        value = int(value)
    if isinstance(value, int) and not isinstance(value, bool):
        return repr(value)
    raise ValueError("{:s} must be a whole number, got {!r}.".format(label, value))


def number_list_literal(label: str, value: object, count: int) -> str:
    """``"(1.0, 2.0, 3.0)"`` for *count* numbers; ``ValueError`` otherwise."""
    if not isinstance(value, (list, tuple)) or len(value) != count:
        raise ValueError("{:s} must be a list of {:d} numbers, got {!r}.".format(label, count, value))
    return "(" + ", ".join(number_literal(label, v) for v in value) + ")"


def parse_rgba(label: str, text: object) -> list[float]:
    """``"0.9, 0.5, 0.1, 1.0"`` -> four finite floats (alpha 1.0 when only three are given).

    Commas and/or spaces separate, ``()`` or ``[]`` around are fine.  Anything else is a
    ``ValueError`` naming *label*: the text must never reach the code Blender runs as text.
    """
    bad = ValueError("{:s} must be three or four numbers like 0.8, 0.5, 0.1 or 0.8, 0.5, 0.1, 1.0 (got {!r}).".format(
        label, text))
    cleaned = str(text)
    for ch in "()[]":
        cleaned = cleaned.replace(ch, " ")
    try:
        parts = [float(p) for p in cleaned.replace(",", " ").split()]
    except ValueError:
        raise bad from None
    if len(parts) not in (3, 4) or not all(math.isfinite(p) for p in parts):
        raise bad
    return (parts + [1.0])[:4]


# A plain Blender data path: ``location``, ``location[1]``, ``modifiers["Bevel"].width``,
# ``data.energy``, ``["my_prop"]``-style custom properties are not plain and are refused.
_IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
_KEY = r'\[(?:\d{1,6}|"[^"\\[\]\x00-\x1f]{1,64}")\]'
_PATH_RE = re.compile(r"^{0}(?:{1})?(?:\.{0}(?:{1})?)*$".format(_IDENT, _KEY))
_LAST_INDEX_RE = re.compile(r"^(.*)\[(\d{1,6})\]$")


def split_property_path(path: object) -> tuple[str, str, int | None]:
    """Split a plain data path into (owner path, property name, index).

    ``"location[1]"`` -> ``("", "location", 1)``; ``"modifiers[\\"Bevel\\"].width"`` ->
    ``("modifiers[\\"Bevel\\"]", "width", None)``.  A path that is not a plain property path
    (calls, operators, spaces, a trailing name key, anything but identifiers, dots and
    ``[n]`` / ``["name"]``) is a ``ValueError``: it is only ever handed to Blender as a
    string for ``path_resolve``, never run as code.
    """
    if not isinstance(path, str) or not _PATH_RE.match(path):
        raise ValueError(
            "path {!r} is not a plain property path; use names joined by dots, e.g. location, "
            "location[0], data.energy or modifiers[\"Bevel\"].width.".format(path))
    index: int | None = None
    match = _LAST_INDEX_RE.match(path)
    if match:
        path, index = match.group(1), int(match.group(2))
    owner, _dot, name = path.rpartition(".")
    if not name or name.endswith("]"):
        raise ValueError("path {!r} is not a plain property path: it must end in a property, e.g. "
                         "modifiers[\"Bevel\"].width.".format(path))
    return owner, name, index


_ASSET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}$")


def is_plain_asset_id(value: object) -> bool:
    """A Poly Haven id (``concrete_floor_01``): letters, digits, ``_ - .``; never a path (no ``..`` and no slashes)."""
    return isinstance(value, str) and bool(_ASSET_ID_RE.match(value)) and ".." not in value
