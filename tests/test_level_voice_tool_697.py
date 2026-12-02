# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The ``level_voice`` tool through the real FastMCP schema (#697): a number target as a number or as text reaches the
call, a name does too, and the arguments the schema lists are the ones the tool-code takes.

Run with::

    python -m unittest discover -s tests -p "test_level_voice_tool_697.py" -v
"""

__all__ = ()

import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))

from mcp.server.fastmcp import FastMCP  # noqa: E402  # pylint: disable=wrong-import-position

from blmcp.tools import level_voice, level_voice_toolcode  # noqa: E402  # pylint: disable=wrong-import-position


def _call(arguments: dict) -> str:
    sent = []
    with mock.patch.object(level_voice, "send_code", side_effect=lambda code, **kw: sent.append(code) or {"status": "ok"}):
        server = FastMCP("t")
        level_voice.register(server)
        asyncio.run(server.call_tool("level_voice", arguments))
    return sent[0]


class TestTool(unittest.TestCase):

    def test_a_number_target_as_a_number(self):
        code = _call({"target": -18})
        self.assertIn("target=-18", code.replace(" ", ""))

    def test_a_number_target_as_text(self):
        self.assertIn("-18", _call({"target": "-18"}))

    def test_a_named_target_and_the_defaults(self):
        code = _call({"strips": ["voice"]})
        self.assertIn("podcast", code)
        self.assertIn("raise_to_target", code)

    def test_the_schema_matches_the_tool_code(self):
        server = FastMCP("t")
        level_voice.register(server)
        tool = asyncio.run(server.list_tools())[0]
        props = set(tool.inputSchema["properties"])
        self.assertEqual(props, set(level_voice_toolcode.Params._fields))
        self.assertEqual(props, {"strips", "target", "strength", "max_change", "raise_to_target", "action", "headroom_db", "scope"})


if __name__ == "__main__":
    unittest.main()
