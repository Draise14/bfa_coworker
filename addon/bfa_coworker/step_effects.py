# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
What a step that ran and returned nothing did to the scene (#682).

A plan or a script that ends without an error and without anything to print answered
``"result": {}``.  A small model cannot tell that from "it did not run" and sends the same step
again (ten cubes instead of five).  The bridge now looks at the scene's *names* before and after a
step the model wrote: objects, collections, materials and sequencer strips added, removed or
renamed, and the totals, and answers that in one short sentence.

Cheap by design: one pass over the names (``session_uid`` -> name, no property is read), so a
rename is told from a removal plus an addition, and nothing is hashed twice.  Measured in
Blender 5.2.4 on 5,000 objects: see the pull request.

:func:`snapshot` needs ``bpy`` (None without it); the rest is plain Python.
"""

from __future__ import annotations

__all__ = (
    "Effects",
    "counts_text",
    "describe",
    "diff",
    "fingerprint",
    "ran_text",
    "snapshot",
)

from typing import Any, NamedTuple

# (key in a snapshot, singular, plural)
_KINDS = (
    ("objects", "object", "objects"),
    ("collections", "collection", "collections"),
    ("materials", "material", "materials"),
    ("strips", "strip", "strips"),
)
NAMES_SHOWN = 5

Snapshot = dict[str, dict[Any, str]]


class Effects(NamedTuple):
    """What changed between two snapshots: per kind, names added / removed / ``(old, new)`` renamed."""

    added: dict[str, list[str]]
    removed: dict[str, list[str]]
    renamed: dict[str, list[tuple[str, str]]]
    totals: dict[str, int]

    @property
    def changed(self) -> bool:
        return bool(any(self.added.values()) or any(self.removed.values()) or any(self.renamed.values()))


def snapshot() -> Snapshot | None:
    """The names of the file's objects, collections and materials (by ``session_uid``, so a rename is not
    a removal) and of every scene's strips; None when there is no Blender or it can't be read."""
    try:
        import bpy  # pylint: disable=import-error,import-outside-toplevel
        data = bpy.data
        out: Snapshot = {
            "objects": {i.session_uid: i.name for i in data.objects},
            "collections": {i.session_uid: i.name for i in data.collections},
            "materials": {i.session_uid: i.name for i in data.materials},
        }
        strips: dict[Any, str] = {}
        for scene in data.scenes:
            editor = scene.sequence_editor
            if editor is not None:
                for strip in editor.strips_all:
                    strips[scene.name + "/" + strip.name] = strip.name
        out["strips"] = strips
        return out
    except Exception:  # pylint: disable=broad-exception-caught  # no bpy, or a state it can't read: say less
        return None


def fingerprint(snap: Snapshot | None) -> int:
    """One number for the names in *snap* (0 for None): equal while no name was added, removed or changed."""
    if snap is None:
        return 0
    return hash(tuple(hash(frozenset(snap.get(key, {}).items())) for key, _one, _many in _KINDS))


def diff(before: Snapshot, after: Snapshot) -> Effects:
    """What the step added, removed and renamed, names in the order the scene lists them."""
    added: dict[str, list[str]] = {}
    removed: dict[str, list[str]] = {}
    renamed: dict[str, list[tuple[str, str]]] = {}
    totals: dict[str, int] = {}
    for key, _one, _many in _KINDS:
        old, new = before.get(key, {}), after.get(key, {})
        totals[key] = len(new)
        added[key] = [name for uid, name in new.items() if uid not in old]
        removed[key] = [name for uid, name in old.items() if uid not in new]
        renamed[key] = [(old[uid], name) for uid, name in new.items() if uid in old and old[uid] != name]
    return Effects(added, removed, renamed, totals)


def _names(names: list[str]) -> str:
    shown = ", ".join(names[:NAMES_SHOWN])
    return shown + (", +{:d} more".format(len(names) - NAMES_SHOWN) if len(names) > NAMES_SHOWN else "")


def _noun(count: int, kind: tuple[str, str, str]) -> str:
    return "{:d} {:s}".format(count, kind[1] if count == 1 else kind[2])


def counts_text(totals: dict[str, int]) -> str:
    """``12 objects, 2 collections, 4 materials`` (strips only when there are some)."""
    return ", ".join(_noun(totals.get(key, 0), (key, one, many)) for key, one, many in _KINDS
                     if totals.get(key, 0) or key == "objects")


def describe(fx: Effects, totals: bool = True) -> str:
    """The change as one sentence: ``Added 5 objects (Cube, ...), 1 material (Mat). The file now has 12 objects.``
    ``Nothing was added, removed or renamed.`` when nothing is.  *totals* False: without the last sentence."""
    if not fx.changed:
        return "Nothing was added, removed or renamed."
    parts: list[str] = []
    for verb, found in (("Added", fx.added), ("Removed", fx.removed)):
        items = ["{:s} ({:s})".format(_noun(len(found[key]), (key, one, many)), _names(found[key]))
                 for key, one, many in _KINDS if found[key]]
        if items:
            parts.append("{:s} {:s}.".format(verb, ", ".join(items)))
    renames = ["{:s} ({:s})".format(_noun(len(fx.renamed[key]), (key, one, many)),
                                    _names(["{:s} -> {:s}".format(a, b) for a, b in fx.renamed[key]]))
               for key, one, many in _KINDS if fx.renamed[key]]
    if renames:
        parts.append("Renamed {:s}.".format(", ".join(renames)))
    if totals:
        parts.append("The file now has {:s}.".format(counts_text(fx.totals)))
    return " ".join(parts)


def ran_text(fx: Effects | None) -> str:
    """The answer of a step that ran without error and returned nothing."""
    if fx is None:
        return "It ran without error and returned nothing. print() or result = {...} reads values back."
    if fx.changed:
        return "It ran without error and returned nothing. " + describe(fx)
    return ("It ran without error and returned nothing. Nothing was added, removed or renamed (edits to existing "
            "things are not listed). print() or result = {...} reads values back.")
