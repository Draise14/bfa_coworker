# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
A tool that declares ``readOnlyHint`` must not contain code that writes, renders, starts a process or reaches
the network (#702).

An external client may run a read-only tool without asking, so a wrong declaration is a hole.  Whether a code
path really changes nothing cannot be proved by a test; these are the cheap static checks that can be made.
Per tool, the text looked at is the tool's own function in ``tools/<name>.py`` (not the other tools in the
same file) plus ``tools/<name>_toolcode.py``, with comments and docstrings taken out.  It must not contain

* ``bpy.ops.render``, ``.save(``, ``save_as_mainfile``,
* ``subprocess`` / ``Popen``, a call of ``run_blender_cli`` / ``synced_blend_for_cli`` (the ``*_for_cli``
  launcher of ``tools_helpers``),
* ``urllib``, ``requests``, ``http.client``, ``socket``, ``web_page.`` (the web reader of ``tools_helpers``),
* ``libraries.load`` (it appends when ``data_to`` is set), ``bpy.data.<collection>.new(``,
* a call that starts the asset index build (``_blmcp_index_ensure``, ``_blmcp_trigger_index_build``),

unless the (tool, pattern) pair is on ``EXCEPTIONS`` with the reason.  The shared helper files (``tools/_*.py``)
and the ``tools_helpers`` package are not read: a helper that does harm is found by the call of it in the
tool's own files.  The add-on's own code is not seen at all (the transcription lives there), so the tools that
work through it are pinned by name in ``test_tool_cards_694.py``.

Run with::

    python -m unittest tests.test_read_only_static_702 -v
"""

__all__ = ()

import ast
import asyncio
import importlib
import io
import os
import pkgutil
import re
import tokenize
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS = os.path.join(_REPO, "mcp", "blmcp", "tools")

PATTERNS = {
    "bpy.ops.render": re.compile(r"bpy\.ops\.render"),
    ".save(": re.compile(r"\.save\("),
    "save_as_mainfile": re.compile(r"save_as_mainfile|save_mainfile"),
    "subprocess": re.compile(r"subprocess|\bPopen\b"),
    "starts Blender": re.compile(r"\b(?:run_blender_cli|synced_blend_for_cli)\b"),
    "network": re.compile(r"\burllib\b|\brequests\b|http\.client|\bsocket\b|\bweb_page\."),
    "libraries.load": re.compile(r"libraries\.load"),
    "bpy.data.*.new(": re.compile(r"bpy\.data\.\w+\.new\("),
    "asset index build": re.compile(r"(?<!def )_blmcp_(?:index_ensure|trigger_index_build)\("),
}

# (tool, pattern) -> why it is still read-only.
EXCEPTIONS = {
    ("get_asset_tags", "libraries.load"): "reads the names of an asset file without appending; the fallback that "
                                          "appends runs under _blmcp_remove_appended and leaves nothing behind (#702)",
    ("get_polyhaven_status", "network"): "reads the web (openWorldHint=True); nothing is written",
    ("search_polyhaven_assets", "network"): "reads the web (openWorldHint=True); nothing is written",
    ("read_web_page", "network"): "reads the web (openWorldHint=True); asks per host in our own loop; nothing is written",
}


def _blank(lines, first, last):
    for i in range(first - 1, last):
        lines[i] = ""


def _clean(source, drop_other_tools_of=None):
    """*source* without comments, docstrings and (with *drop_other_tools_of*) the other tools' functions."""
    tree = ast.parse(source)
    lines = source.splitlines()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                _blank(lines, first.lineno, first.end_lineno)
        if isinstance(node, (ast.Import, ast.ImportFrom)) and not isinstance(node, ast.Module):
            _blank(lines, node.lineno, node.end_lineno)     # an import is not a call
        if (drop_other_tools_of and isinstance(node, ast.FunctionDef) and node.decorator_list
                and node.name != drop_other_tools_of):
            _blank(lines, node.decorator_list[0].lineno, node.end_lineno)
    text = "\n".join(lines) + "\n"
    out = text.splitlines()
    for tok in tokenize.generate_tokens(io.StringIO(text).readline):
        if tok.type == tokenize.COMMENT:
            row, col = tok.start
            out[row - 1] = out[row - 1][:col]
    return "\n".join(out)


def _read(name):
    path = os.path.join(_TOOLS, name + ".py")
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def own_text(module_name, tool):
    """The tool's own code: its function in its module, and its toolcode file."""
    parts = []
    source = _read(module_name)
    if source:
        parts.append(_clean(source, drop_other_tools_of=tool))
    toolcode = _read(module_name + "_toolcode")
    if toolcode:
        parts.append(_clean(toolcode))
    return "\n".join(parts)


def _tools():
    """``{tool name: (module name, annotations)}`` of every registered tool."""
    from mcp.server.fastmcp import FastMCP
    import blmcp.tools as tools_pkg
    found = {}
    for _importer, name, _ispkg in pkgutil.iter_modules(tools_pkg.__path__):
        if name.endswith("_toolcode") or name.startswith("_"):
            continue
        module = importlib.import_module("blmcp.tools." + name)
        if not hasattr(module, "register"):
            continue
        server = FastMCP("static-702")
        module.register(server)
        for tool in asyncio.run(server.list_tools()):
            found[tool.name] = (name, tool.annotations)
    return found


class TestReadOnlyToolsAreClean(unittest.TestCase):
    tools = None
    read_only = None

    @classmethod
    def setUpClass(cls):
        cls.tools = _tools()
        cls.read_only = {t: m for t, (m, a) in cls.tools.items() if getattr(a, "readOnlyHint", None) is True}

    def test_found_the_read_only_tools(self):
        self.assertGreater(len(self.read_only), 25)

    def test_a_read_only_tool_has_none_of_the_patterns(self):
        for tool, module in sorted(self.read_only.items()):
            text = own_text(module, tool)
            for label, pattern in PATTERNS.items():
                if (tool, label) in EXCEPTIONS:
                    continue
                with self.subTest(tool=tool, pattern=label):
                    self.assertIsNone(pattern.search(text), "{:s} declares readOnlyHint=True but its code has {:s}: fix "
                                      "the hint, or name it on EXCEPTIONS with the reason".format(tool, label))

    def test_the_exceptions_are_current(self):
        for tool, label in EXCEPTIONS:
            with self.subTest(tool=tool, pattern=label):
                self.assertIn(tool, self.read_only, "no longer read-only: drop it from EXCEPTIONS")
                self.assertIsNotNone(PATTERNS[label].search(own_text(self.read_only[tool], tool)),
                                     "the pattern is gone: drop it from EXCEPTIONS")

    def test_the_tools_that_did_more_than_read_are_not_read_only(self):
        for tool in ("render_viewport_to_path", "render_vse_preview", "transcribe_strip", "search_assets",
                     "list_asset_catalogs"):
            self.assertNotIn(tool, self.read_only)
        self.assertEqual([t for t in self.read_only if t.endswith("_for_cli")], [])


class TestThePatternsSeeWhatTheyShould(unittest.TestCase):
    """The check only helps if it can fail: the wrong declarations #702 fixed would have been caught."""

    @classmethod
    def setUpClass(cls):
        cls.tools = _tools()

    def _hit(self, tool, label):
        return PATTERNS[label].search(own_text(self.tools[tool][0], tool)) is not None

    def test_the_old_wrong_tools_trip_it(self):
        for tool, label in (("render_viewport_to_path", "bpy.ops.render"), ("render_vse_preview", "bpy.ops.render"),
                            ("search_assets", "asset index build"), ("list_asset_catalogs", "asset index build"),
                            ("search_assets", "libraries.load"), ("get_polyhaven_status", "network"),
                            ("read_web_page", "network"),
                            ("get_blendfile_summary_datablocks_for_cli", "starts Blender"),
                            ("get_blendfile_summary_missing_files_for_cli", "starts Blender"),
                            ("get_blendfile_summary_of_linked_libraries_for_cli", "starts Blender"),
                            ("get_blendfile_summary_path_info_for_cli", "starts Blender"),
                            ("get_blendfile_summary_usage_guess_for_cli", "starts Blender")):
            with self.subTest(tool=tool, pattern=label):
                self.assertTrue(self._hit(tool, label))

    def test_a_tool_is_read_apart_from_the_others_of_its_file(self):
        self.assertFalse(self._hit("get_blendfile_summary_datablocks", "starts Blender"))

    def test_comments_and_docstrings_do_not_count(self):
        text = _clean('"""Uses subprocess."""\n\ndef f():\n    """urllib"""\n    x = 1  # bpy.ops.render\n    return x\n')
        for pattern in PATTERNS.values():
            self.assertIsNone(pattern.search(text))


if __name__ == "__main__":
    unittest.main()
