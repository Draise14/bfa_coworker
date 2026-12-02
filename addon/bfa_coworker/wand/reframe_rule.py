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
off            yes         no key is added: every key moves by the same step (a pan shifts the whole track, a zoom
                           zooms every key)
=============  ==========  =========================================================================

With Auto Keying off a nudge never adds a key.

*keyed* means the strip (or part) already carries framing keys: Follow Subject's, Key Framing's, or the ones this rule wrote.

A plain strip and a part of a split follow this rule through :func:`rule`.  The Blur Fill modifier reads it per input (its
inputs are independent of each other: the offsets are fractions of the pan range, whatever the zoom): an input that has a
curve is *keyed* for the rule, so with Auto Keying off every key of that input moves by the step.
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
ALL = "all"          # the change is applied to every key, none is added (Auto Keying off on a keyed framing)
STATIC = "static"    # no keys: the framing's one value changes


class Rule(NamedTuple):
    """What to do: *key* True works on keys, *scope* says where: ``FRAME`` adds a key at the current frame, ``ALL`` moves every
    key by the step, ``STATIC`` changes the one value."""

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
    return Rule(True, ALL)


KEY_NOTE = "With Auto Keying on, keys the framing at the current frame; with it off, a keyed framing moves as a whole."


def key_note(action: str) -> str:
    """The tooltip sentence of a pan or zoom entry: when a key is written (one sentence for all six)."""
    if action not in PAN_ACTIONS and action not in ZOOM_ACTIONS:
        raise ValueError("not a pan or zoom action: {!r}".format(action))
    return KEY_NOTE
