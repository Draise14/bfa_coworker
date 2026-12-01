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
        target: str | float = "podcast",
        strength: float = 100.0,
        max_change: float = 12.0,
        raise_to_target: bool = True,
        action: str = "level",
        headroom_db: float = 1.0,
        scope: str = "",
    ) -> dict[str, object]:
        """
        Level the voice (Level Voice): volume keys on the sound strip. One undo step.

        First the whole strip goes to ``target`` loudness (it raises room noise by the same), then each sentence is
        evened out around that by at most ``max_change`` dB. Changes sit beside the words, a pause takes the lower
        gain of its neighbours, loud sounds dip to stay under full scale (per strip; several strips can still add up
        past it). Not a compressor. Strips with their own volume keys or sped up by Speed Up are left alone
        (``refused``). ``action="remove"`` takes it off.

        Args:
            strips: Sound or movie strips (empty: the selected ones, else every sound strip).
            target: ``"video"`` (-14 dB), ``"podcast"`` (-16), ``"quiet"`` (-20) or a number of dB (-30..-6).
            strength: 0..100, how far each sentence goes towards the strip's level.
            max_change: Most a sentence moves around the strip's level (dB, 0..30).
            raise_to_target: False: no whole-strip gain, only the sentences evened out.
            action: ``"level"`` or ``"remove"``.
            headroom_db: No sound is raised past this far under full scale (0.5..12; 3 or 6 for more room).
            scope: ``selected``, ``scene_range`` (the scene's frame range, or the preview range) or ``whole_edit``. None: as before.

        Returns:
            ``status`` (ok / refused / error), ``message``, ``preview``, ``levelled``, ``keys``, ``overall_gain_db``,
            ``loudness_before`` / ``loudness_planned`` (dB: min, p10, median, p90, max), ``held_at_limit``,
            ``limited_by_peak``, ``dips``, ``source``, ``refused``, ``problems``.
        """
        p = Params(strips=tuple(strips or ()), target=target, strength=strength, max_change=max_change,
                   raise_to_target=raise_to_target, action=action, headroom_db=headroom_db, scope=scope)
        return send_code(toolcode_format_call(_TOOL_CALL, p), strict_json=True)
