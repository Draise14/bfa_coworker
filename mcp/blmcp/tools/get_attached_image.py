# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

# pylint: disable=C0114  # See tool doc-string.

__all__ = (
    "register",
)

import base64

from blmcp.tools_helpers import (
    toolcode_format_call,
    toolcode_load_from_filepath,
    toolcode_wrap_with_calling_convention,
)
from blmcp.tools_helpers.connection import send_code
from blmcp.tools.get_attached_image_toolcode import Params
from mcp.server.fastmcp import FastMCP, Image  # pylint: disable=import-error,no-name-in-module
from mcp.types import ToolAnnotations  # pylint: disable=import-error,no-name-in-module

_TOOL_CALL = toolcode_wrap_with_calling_convention(toolcode_load_from_filepath(__file__))


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        annotations=ToolAnnotations(
            title="Get Attached Image",
            readOnlyHint=True,
        )
    )
    def get_attached_image() -> Image:
        """
        The image the user attached in Coworker's chat in Blender (dropped, picked, a render or a screen).

        Call it when the user says they attached, dropped or captured an image in Blender
        and asks you to look at it.
        """
        response = send_code(toolcode_format_call(_TOOL_CALL, Params()), strict_json=True)
        if response.get("status") != "ok":
            raise RuntimeError(str(response.get("message", "Unknown error")))
        result = response.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("Blender answered without a result; try again once, then tell the user the screenshot failed.")
        if result.get("status") != "ok":
            raise RuntimeError(str(result.get("message", "Unknown error")))
        fmt = str(result.get("mime", "image/png")).split("/", 1)[-1]
        image_b64 = result.get("image_base64")
        if not isinstance(image_b64, str) or not image_b64:
            raise RuntimeError("Blender answered without an image.")
        return Image(data=base64.b64decode(image_b64), format=fmt)
