# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

__all__ = (
    "register",
)

from blmcp.tools_helpers import (
    toolcode_format_call,
    toolcode_load_from_filepath,
    toolcode_wrap_with_calling_convention,
)
from blmcp.tools_helpers.connection import send_code
from blmcp.tools.level_voice_toolcode import Params
from mcp.server.fastmcp import FastMCP  # pylint: disable=import-error,no-name-in-module
from mcp.types import ToolAnnotations  # pylint: disable=import-error,no-name-in-module

_TOOL_CALL = toolcode_wrap_with_calling_convention(toolcode_load_from_filepath(__file__))


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        annotations=ToolAnnotations(
            title="Level Voice",
            readOnlyHint=False,
        )
    )
    def level_voice(
        strips: list[str] | None = None,
        target: str = "podcast",
        strength: float = 100.0,
        max_boost: float = 12.0,
        action: str = "level",
    ) -> dict[str, object]:
        """
        Even out the voice (Level Voice): a volume curve on the sound strip, quiet sentences up, loud ones down. One undo step.

        Each sentence (the transcript's; else phrases found in the sound) goes towards ``target``; ramps sit in
        the pauses, pauses are not boosted, a boost never clips. Volume riding: no compressor, no noise reduction.
        A strip with volume keys of its own or sped up by Speed Up is left alone (``refused``).
        ``action="remove"`` takes the curve off and restores the volume.

        Args:
            strips: Sound or movie strips (empty: the selected ones, else every sound strip).
            target: ``"video"`` (-14 dB), ``"podcast"`` (-16) or ``"quiet"`` (-20), or a number of dB (-30..-6).
            strength: 0..100, how far each sentence goes towards the target.
            max_boost: Most a sentence is turned up (dB, 0..30).
            action: ``"level"`` or ``"remove"``.

        Returns:
            ``status`` (ok / refused / error), ``message``, ``levelled``, ``keys``, ``sentences``,
            ``loudness_before`` / ``loudness_planned`` (dB: min, p10, median, p90, max), ``largest_boost``,
            ``limited_by_peak``, ``held_by_boost_limit``, ``source``, ``refused``, ``problems``.
        """
        p = Params(strips=tuple(strips or ()), target=target, strength=strength, max_boost=max_boost, action=action)
        return send_code(toolcode_format_call(_TOOL_CALL, p), strict_json=True)
