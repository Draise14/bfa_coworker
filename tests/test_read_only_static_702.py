# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
A tool that declares ``readOnlyHint`` must not contain code that writes, renders, starts a process or reaches
the network (#702).

An external client may run a read-only tool without asking, so a wrong declaration is a hole.  Whether a code
path really changes nothing cannot be proved by a test; these are the cheap static checks that can be made:
the tool's own file, its ``*_toolcode.py`` and the shared helper files it includes must not contain

* ``bpy.ops.render``, ``.save(``, ``save_as_mainfile``,
* ``subprocess`` / ``Popen``, ``urllib``,  (the ``*_for_cli`` tools start Blender through a helper, so no pattern
  sees them: ``test_the_tools_that_did_more_than_read_are_not_read_only`` pins that none is read-only)
* ``libraries.load`` (it appends when ``data_to`` is set), ``bpy.data.<collection>.new(``,
* a call that starts the asset index build (``_blmcp_index_ensure``, ``_blmcp_trigger_index_build``),

unless the (tool, pattern) pair is on ``EXCEPTIONS`` with the reason.  Add a new tool that trips this one only
after checking the code really leaves everything as it was, else declare ``readOnlyHint=False``.

Run with::

    python -m unittest tests.test_read_only_static_702 -v
"""

__all__ = ()

import importlib
import os
import pkgutil
import re
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TOOLS = os.path.join(_REPO, "mcp", "blmcp", "tools")

PATTERNS = {
    "bpy.ops.render": re.compile(r"bpy\.ops\.render"),
    ".save(": re.compile(r"\.save\("),
    "save_as_mainfile": re.compile(r"save_as_mainfile|save_mainfile"),
    "subprocess": re.compile(r"subprocess|\bPopen\b"),
    "urllib": re.compile(r"\burllib\b"),
    "libraries.load": re.compile(r"libraries\.load"),
    "bpy.data.*.new(": re.compile(r"bpy\.data\.\w+\.new\("),
    "asset index build": re.compile(r"(?<!def )_blmcp_(?:index_ensure|trigger_index_build)\("),
}

# Looked for in the tool's own files only: the shared helper that defines the build calls it by design.
OWN_FILES_ONLY = frozenset({"asset index build"})

# (tool, pattern) -> why it is still read-only.  The file name is not part of the key: a tool's own file, its
# toolcode and the helper files it includes are read together.
EXCEPTIONS = {
    ("get_asset_tags", "libraries.load"): "reads the names of an asset file without appending; the fallback that "
                                          "appends runs under _blmcp_remove_appended and leaves nothing behind (#702)",
    ("get_asset_tags", "subprocess"): "the index builder lives in the shared helper file it includes; the tool only "
                                      "calls _blmcp_index_lookup, never the build (the 'asset index build' pattern "
                                      "checks that in the tool's own files)",
    ("get_node_tree_as_code", "bpy.data.*.new("): "makes a scratch node group in the open file and removes it before "
                                                  "returning (#694)",
    ("get_polyhaven_status", "urllib"): "reads the web (openWorldHint=True); nothing is written",
    ("search_polyhaven_assets", "urllib"): "reads the web (openWorldHint=True); nothing is written",
}


def _read(name):
    path = os.path.join(_TOOLS, name + ".py")
    if not os.path.isfile(path):
        return ""
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _sources(module_name, own_only=False):
    """The text of the tool's file, its toolcode and (not ``own_only``) the helper files they include or import."""
    seen, queue, text = set(), [module_name, module_name + "_toolcode"], []
    while queue:
        name = queue.pop()
        if name in seen:
            continue
        seen.add(name)
        source = _read(name)
        text.append(source)
        if own_only:
            continue
        for helper in re.findall(r"@include_begin:\s*(\w+)\.py|blmcp\.tools\.(_\w+)\s+import", source):
            queue.extend(h for h in helper if h)
    return "\n".join(text)


def _read_only_tools():
    """``{tool name: module name}`` of every tool declaring ``readOnlyHint=True``."""
    import asyncio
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
            if getattr(tool.annotations, "readOnlyHint", None) is True:
                found[tool.name] = name
    return found


class TestReadOnlyToolsAreClean(unittest.TestCase):
    tools = None

    @classmethod
    def setUpClass(cls):
        cls.tools = _read_only_tools()

    def test_found_the_read_only_tools(self):
        self.assertGreater(len(self.tools), 25)

    def test_a_read_only_tool_has_none_of_the_patterns(self):
        for tool, module in sorted(self.tools.items()):
            for label, pattern in PATTERNS.items():
                if (tool, label) in EXCEPTIONS:
                    continue
                with self.subTest(tool=tool, pattern=label):
                    text = _sources(module, label in OWN_FILES_ONLY)
                    self.assertIsNone(pattern.search(text), "{:s} declares readOnlyHint=True but its code has {:s}: fix "
                                      "the hint, or name it on EXCEPTIONS with the reason".format(tool, label))

    def test_the_exceptions_are_current(self):
        for tool, label in EXCEPTIONS:
            with self.subTest(tool=tool, pattern=label):
                self.assertIn(tool, self.tools, "no longer read-only: drop it from EXCEPTIONS")
                self.assertIsNotNone(PATTERNS[label].search(_sources(self.tools[tool])),
                                     "the pattern is gone: drop it from EXCEPTIONS")

    def test_the_tools_that_did_more_than_read_are_not_read_only(self):
        for tool in ("render_viewport_to_path", "render_vse_preview", "transcribe_strip", "search_assets",
                     "list_asset_catalogs"):
            self.assertNotIn(tool, self.tools)
        self.assertEqual([t for t in self.tools if t.endswith("_for_cli")], [])


class TestThePatternsSeeWhatTheyShould(unittest.TestCase):
    """The check only helps if it can fail: the wrong declarations #702 fixed would have been caught."""

    def test_the_old_wrong_tools_trip_it(self):
        for module, label in (("render_viewport_to_path", "bpy.ops.render"), ("render_vse_preview", "bpy.ops.render"),
                              ("search_assets", "asset index build"), ("list_asset_catalogs", "asset index build"),
                              ("search_assets", "libraries.load"), ("get_polyhaven_status", "urllib")):
            with self.subTest(module=module, pattern=label):
                self.assertIsNotNone(PATTERNS[label].search(_sources(module, label in OWN_FILES_ONLY)),
                                     module + " " + label)


if __name__ == "__main__":
    unittest.main()
