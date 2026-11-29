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
from blmcp.tools.get_screenshot_of_area_as_image_toolcode import AreaUIType, Params
from mcp.server.fastmcp import FastMCP, Image  # pylint: disable=import-error,no-name-in-module
from mcp.types import ToolAnnotations  # pylint: disable=import-error,no-name-in-module

_TOOL_CALL = toolcode_wrap_with_calling_convention(toolcode_load_from_filepath(__file__))


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        annotations=ToolAnnotations(
            title="Get Area Screenshot",
            # Read-only for the scene (a temporary file in a temp folder, removed at once). The picture itself goes to the
            # model, which is why Coworker keeps its approval card for an External Agent (#694, #702).
            readOnlyHint=True,
        )
    )
    def get_screenshot_of_area_as_image(
        area_ui_type: AreaUIType,
        size_limit_in_bytes: int = 0,
    ) -> Image:
        """
        Take a screenshot of a single Blender area and return it as a PNG image.

        *area_ui_type* matches the area's ``ui_type``.

        *size_limit_in_bytes* caps the image size in bytes.
        Zero (the default) uses the MCP message size limit.
        """
        p = Params(area_ui_type=area_ui_type, size_limit_in_bytes=size_limit_in_bytes)
        response = send_code(toolcode_format_call(_TOOL_CALL, p), strict_json=True)
        if response.get("status") != "ok":
            raise RuntimeError(str(response.get("message", "Unknown error")))
        result = response.get("result")
        if not isinstance(result, dict):
            raise RuntimeError("Blender answered without a result; try again once, then tell the user the screenshot failed.")
        if result.get("status") != "ok":
            raise RuntimeError(str(result.get("message", "Unknown error")))
        image_b64 = result.get("image_base64")
        if not isinstance(image_b64, str) or not image_b64:
            raise RuntimeError("Blender answered without an image.")
        return Image(data=base64.b64decode(image_b64), format="png")
