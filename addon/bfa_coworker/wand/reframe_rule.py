# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
When does a Reframe pan or zoom write a key (#745), bpy-free.  One rule for a plain strip, a part of a split and the Blur
Fill modifier, so the three agree:

=============  ==========  =========================================================================
Auto Keying    keyed?      what a pan or zoom does
=============  ==========  =========================================================================
on             either      keys what it changed at the current frame (the other frames stay)
off            no          nothing is keyed: the framing is one static value (as before)
off            yes         a pan keys the current frame; a zoom is applied to every key (as before)
=============  ==========  =========================================================================

*keyed* means the strip (or part) already carries framing keys: Follow Subject's, Key Framing's, or the ones this rule wrote.
"""

from __future__ import annotations

__all__ = (
    "FRAME",
    "ALL",
    "STATIC",
    "PAN_ACTIONS",
    "ZOOM_ACTIONS",
    "Rule",
    "KEY_NOTE",
    "is_zoom",
    "key_note",
    "rule",
)

from typing import NamedTuple

PAN_ACTIONS = frozenset({"LEFT", "RIGHT", "UP", "DOWN"})
ZOOM_ACTIONS = frozenset({"ZOOM_IN", "ZOOM_OUT"})

FRAME = "frame"      # the change is keyed at the current frame only
ALL = "all"          # the change is applied to every key (a zoom with Auto Keying off)
STATIC = "static"    # no keys: the framing's one value changes


class Rule(NamedTuple):
    """What to do: *key* True writes keys, *scope* says where (``FRAME`` / ``ALL`` / ``STATIC``)."""

    key: bool
    scope: str


def is_zoom(action: str) -> bool:
    return action in ZOOM_ACTIONS


def rule(action: str, auto_key: bool, keyed: bool) -> Rule:
    """The rule for one pan or zoom *action* with Auto Keying *auto_key* on a strip or part that is *keyed* or not.
    ``ValueError`` for another action."""
    if action not in PAN_ACTIONS and action not in ZOOM_ACTIONS:
        raise ValueError("not a pan or zoom action: {!r}".format(action))
    if auto_key:
        return Rule(True, FRAME)
    if not keyed:
        return Rule(False, STATIC)
    return Rule(True, ALL if action in ZOOM_ACTIONS else FRAME)


KEY_NOTE = ("With Auto Keying on, or on a strip that is already keyed, a key is added at the current frame")


def key_note(action: str) -> str:
    """The tooltip sentence of a pan or zoom entry: when a key is written."""
    if action in ZOOM_ACTIONS:
        return KEY_NOTE + " (with Auto Keying off, a zoom on a keyed strip moves every key)"
    return KEY_NOTE
