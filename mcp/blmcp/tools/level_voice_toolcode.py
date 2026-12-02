# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tool-code for level_voice (#697): the add-on's Level Voice (``wand/level.py``) does the work, the same code as the
Sequencer's Level Voice and Remove Levelling wands, without a UI.
"""

__all__ = (
    "Params",
    "Result",
    "main",
)

from typing import Any, NamedTuple


class Params(NamedTuple):
    strips: tuple[str, ...] = ()
    target: str | float = "podcast"
    strength: float = 100.0
    max_change: float = 12.0
    raise_to_target: bool = True
    action: str = "level"
    headroom_db: float = 1.0
    scope: str = ""


class Result(NamedTuple):
    status: str
    message: str
    levelled: list[str] | None = None
    unchanged: list[str] | None = None
    removed: list[str] | None = None
    keys: int | None = None
    sentences: int | None = None
    target: float | None = None
    strength: float | None = None
    max_change: float | None = None
    raise_to_target: bool | None = None
    headroom_db: float | None = None
    overall_gain_db: dict[str, Any] | None = None
    loudness_before: dict[str, Any] | None = None
    loudness_planned: dict[str, Any] | None = None
    largest_boost: float | None = None
    limited_by_peak: int | None = None
    held_at_limit: int | None = None
    dips: int | None = None
    preview: list[str] | None = None
    source: str | None = None
    refused: list[Any] | None = None
    problems: list[str] | None = None
    scene: str | None = None


def _level_wand() -> Any:
    import sys
    for name, module in list(sys.modules.items()):
        if name == "bfa_coworker.wand.level" or name.endswith(".bfa_coworker.wand.level"):
            return module
    return None


def main(params: Params) -> Result:
    wand = _level_wand()
    if wand is None or not hasattr(wand, "tool_level_voice"):
        return Result(status="error", message="Coworker's Level Voice isn't loaded in this Blender.")
    strips = params.strips
    if isinstance(strips, str):
        strips = [strips] if strips else []
    out = wand.tool_level_voice(list(strips or ()), params.target, params.strength, params.max_change,
                                params.raise_to_target, params.action, params.headroom_db, params.scope or None)
    return Result(**{k: v for k, v in out.items() if k in Result._fields})
