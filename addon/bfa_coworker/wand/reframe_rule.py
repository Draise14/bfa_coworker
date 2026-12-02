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

With Auto Keying off a nudge never adds a key.  Zoom To (``SET_FRAMING``, #769) sets an absolute framing: on keys the preset at the
current frame, off sets an unkeyed framing and refuses a keyed one (``REFUSE``: :func:`refusal` says what to do).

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
    "SET_FRAMING",
    "REFUSE",
    "refusal",
    "Rule",
    "KEY_NOTE",
    "ZOOM_TO_NOTE",
    "STEP_NOTE",
    "ZOOM_LIMIT",
    "edge_note",
    "FINE",
    "COARSE",
    "is_zoom",
    "modified_step",
    "step_label",
    "key_note",
    "rule",
)

from typing import NamedTuple

PAN_ACTIONS = frozenset({"LEFT", "RIGHT", "UP", "DOWN"})
ZOOM_ACTIONS = frozenset({"ZOOM_IN", "ZOOM_OUT"})

SET_FRAMING = "SET_FRAMING"      # Zoom To (#769): the framing is set to a preset's, by the same rule as a pan or zoom
REFUSE = "refuse"    # Zoom To with Auto Keying off on a keyed framing: nothing changes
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
    if action not in PAN_ACTIONS and action not in ZOOM_ACTIONS and action != SET_FRAMING:
        raise ValueError("not a pan, zoom or Zoom To action: {!r}".format(action))
    if auto_key:
        return Rule(True, FRAME)
    if not keyed:
        return Rule(False, STATIC)
    if action == SET_FRAMING:
        return Rule(False, REFUSE)
    return Rule(True, ALL)


def refusal(name: str) -> str:
    """Zoom To on a keyed framing with Auto Keying off (one text for the operator, the dialog and the chat tool)."""
    return "'{:s}' has framing keys: turn Auto Keying on to key this framing at the current frame, or Reset Framing first.".format(name)


KEY_NOTE = "Auto Keying on: keys this frame; off: moves the whole keyed framing."
ZOOM_TO_NOTE = "With Auto Keying on, keys this framing at the current frame; a keyed framing needs Auto Keying on."


def key_note(action: str) -> str:
    """The tooltip sentence of a pan or zoom entry: when a key is written (one sentence for all six)."""
    if action not in PAN_ACTIONS and action not in ZOOM_ACTIONS:
        raise ValueError("not a pan or zoom action: {!r}".format(action))
    return KEY_NOTE


# Shift and Ctrl on a Pan or Zoom button (#759): the step the button has (0.1: a pan moves 0.1 of the room the picture leaves,
# a zoom multiplies by 1.1) times FINE with Shift, times COARSE with Ctrl.  Pan 0.025 / 0.1 / 0.4 of the room, zoom 1.025 / 1.1
# / 1.4: the large step stays under half the room and a zoom of 1.4 is a visible jump, the small one a fine adjustment
# (measured: 29 pixels on the 1080 x 1920 frame of the strip tried); all three are inside the property's 0.01 to 1.0.  The
# limits are not out of reach: a pan stops at the edge of the room (a keyed framing with Auto Keying off stops each key at
# its own edge), a zoom stops at 1 and 10 on a strip and at 1 and 4 on a part of a split (three large zooms from 2.0 reach the
# 4).  Then the report line says so (:func:`edge_note`, :data:`ZOOM_LIMIT`).
FINE = 0.25
COARSE = 4.0
STEP_NOTE = "Shift: finer, Ctrl: coarser."
ZOOM_LIMIT = {"ZOOM_IN": "already at the largest zoom", "ZOOM_OUT": "already at the smallest zoom"}


def edge_note(count: int) -> str:
    """The report words when *count* keys of a framing were stopped by the edge of the room in a pan."""
    return "{:d} key{:s} stopped at the edge".format(count, "" if count == 1 else "s")


def modified_step(step: float, shift: bool = False, ctrl: bool = False) -> float:
    """*step* changed by the keys held.  Both held: Shift wins (the careful one)."""
    if shift:
        return step * FINE
    if ctrl:
        return step * COARSE
    return step


def step_label(shift: bool = False, ctrl: bool = False) -> str:
    """The word the report line puts after the action: ``"small step"``, ``"large step"`` or ``""``."""
    if shift:
        return "small step"
    if ctrl:
        return "large step"
    return ""
