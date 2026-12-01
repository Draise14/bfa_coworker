# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The settings a dialog remembers (#748, #749): kept on the scene as one JSON custom property (saved with the file), with
a copy for this session that carries the time of the run.

* The scene property is part of the run's undo step, so Ctrl+Z takes it back; the session copy is newer and wins, so an
  undo does not roll the remembered settings back.
* A scene property from a later session (a file saved by it) is newer than the copy and wins.
* A file load forgets the copy: it belongs to the scenes of the file before.
* A property that can't be read is no memory at all.

One :class:`Memory` per dialog (Level Voice, Auto Captions), each with its own property name.
"""

from __future__ import annotations

__all__ = ("Memory",)

import json
import time
from typing import Any


class Memory:
    """What one dialog remembers, on the scene's custom property *prop*."""

    def __init__(self, prop: str) -> None:
        self.prop = prop
        self._last_run = 0.0
        self._session: dict[str, tuple[float, dict[str, Any]]] = {}      # scene name: (time of the run, settings)

    def forget_session(self, *_args: Any) -> None:
        """A file was loaded: the session copy belongs to the scenes of the file before."""
        self._session.clear()

    def remember(self, scene: Any, values: dict[str, Any]) -> None:
        """Keep the settings of a run on the scene and in this session (see the module text)."""
        stamp = max(time.time(), self._last_run + 1e-3)          # strictly later than the run before
        self._last_run = stamp
        self._session[getattr(scene, "name", "")] = (stamp, dict(values))
        try:
            scene[self.prop] = json.dumps(dict(values, _at=stamp), sort_keys=True)
        except (TypeError, AttributeError):
            pass

    def recall(self, scene: Any) -> dict[str, Any]:
        """The settings the scene remembers (the newer of the scene property and this session's copy), ``{}`` when it
        has none or they can't be read."""
        data: dict[str, Any] = {}
        try:
            raw = scene.get(self.prop)
            loaded = json.loads(str(raw)) if raw else {}
            data = loaded if isinstance(loaded, dict) else {}
        except (AttributeError, TypeError, ValueError):
            data = {}
        stamp = data.pop("_at", 0.0)
        mine = self._session.get(getattr(scene, "name", ""))
        if mine is not None and (not data or not isinstance(stamp, (int, float)) or mine[0] >= stamp):
            return dict(mine[1])
        return data
