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
    target: str = "podcast"
    strength: float = 100.0
    max_boost: float = 12.0
    action: str = "level"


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
    max_boost: float | None = None
    loudness_before: dict[str, Any] | None = None
    loudness_planned: dict[str, Any] | None = None
    largest_boost: float | None = None
    limited_by_peak: int | None = None
    held_by_boost_limit: int | None = None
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
    out = wand.tool_level_voice(list(strips or ()), params.target, params.strength, params.max_boost, params.action)
    return Result(**{k: v for k, v in out.items() if k in Result._fields})
