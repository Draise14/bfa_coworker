# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Which tools ask for an approval card, tool by tool (#694).

Seen on 2026-11-28 (Local 27B, approval mode Ask): one request showed six cards, three of them for
``get_job_status`` polls and two more for reads.  A tool that only looks never asks.  This walks every
tool the MCP server registers and pins the table, so that

* a new tool must be put in the table (it fails until someone decides whether it asks),
* a tool that is read-only by its own declaration (``readOnlyHint``) cannot ask by accident,
* a tool that writes cannot stop asking by accident,
* what reads the web or sends data out keeps asking where it did.

Run with::

    python -m unittest tests.test_tool_cards_694 -v
"""

__all__ = ()

import asyncio
import importlib
import pkgutil
import sys
import unittest

import test_engine_acp as base

ea = base.ea
eng = base.eng
rs = importlib.import_module("bfacw_engine_acp_pkg.risky_steps")

# tool -> (what it changes, asks in our own loop in Ask mode, asks through an External Agent).
# The External Agent column is with *Ask before Coworker tools* on.
TABLE = {
    "add_captions": ("scene", True, True),
    "apply_transcript_edit": ("scene", True, True),
    "ask_user": ("nothing (asks you itself)", False, False),
    "assign_material_to_objects": ("scene", True, True),
    "bake_textures": ("scene + image pixels (a job)", True, True),
    "batch_keyframe_insert": ("scene", True, True),
    "build_node_tree_from_code": ("scene", True, True),
    "delegate_task": ("starts a helper chat (it asks for its own steps)", False, True),
    "download_polyhaven_asset": ("web + files + scene", True, True),
    "execute_blender_code": ("scene, files (whatever the code does)", True, True),
    "execute_blender_code_for_cli": ("opens a .blend by path in another Blender, runs code", True, True),
    "execute_blender_plan": ("scene", True, True),
    "get_active_node_tree": ("nothing", False, False),
    "get_asset_libraries": ("nothing", False, False),
    "get_asset_tags": ("nothing (no index: appends the asset to read it and removes it again)", False, True),
    "get_attached_image": ("nothing", False, False),
    "get_blendfile_summary_datablocks": ("nothing", False, False),
    "get_blendfile_summary_datablocks_for_cli": ("opens a .blend by path in another Blender", True, True),
    "get_blendfile_summary_missing_files": ("nothing", False, False),
    "get_blendfile_summary_missing_files_for_cli": ("opens a .blend by path in another Blender", True, True),
    "get_blendfile_summary_of_linked_libraries": ("nothing", False, False),
    "get_blendfile_summary_of_linked_libraries_for_cli": ("opens a .blend by path in another Blender", True, True),
    "get_blendfile_summary_path_info": ("nothing", False, False),
    "get_blendfile_summary_path_info_for_cli": ("opens a .blend by path in another Blender", True, True),
    "get_blendfile_summary_usage_guess": ("nothing", False, False),
    "get_blendfile_summary_usage_guess_for_cli": ("opens a .blend by path in another Blender", True, True),
    "get_job_status": ("nothing", False, False),
    "get_node_group_interface": ("nothing", False, False),
    "get_node_tree_as_code": ("nothing (a scratch node group, made and removed: stays card-free)", False, False),
    "get_object_detail_summary": ("nothing", False, False),
    "get_objects_summary": ("nothing", False, False),
    "get_operation_history": ("nothing", False, False),
    "get_polyhaven_status": ("nothing (reads the web)", False, True),
    "get_python_api_docs": ("nothing", False, False),
    "get_scene_digest": ("nothing", False, False),
    "get_screenshot_of_area_as_image": ("nothing in the scene (the picture goes to the agent's model)", False, True),
    "get_screenshot_of_window_as_image": ("nothing in the scene (the picture goes to the agent's model)", False, True),
    "get_screenshot_of_window_as_json": ("nothing", False, False),
    "get_transcript_text": ("nothing", False, False),
    "get_vse_strip_detail": ("nothing", False, False),
    "get_vse_strips_summary": ("nothing", False, False),
    "get_vse_timeline_overview": ("nothing", False, False),
    "jump_to_asset_browser": ("editor / workspace (may unhide)", True, True),
    "jump_to_tab_by_name": ("workspace", True, True),
    "jump_to_tab_by_space_type": ("workspace (may duplicate one)", True, True),
    "jump_to_view3d_object_by_name": ("viewport (may unhide)", True, True),
    "jump_to_view3d_object_data_by_name": ("viewport (may unhide)", True, True),
    "level_voice": ("scene", True, True),
    "list_asset_catalogs": ("may start a background Blender to build the index", False, True),
    "list_blender_templates": ("nothing", False, False),
    "load_asset_in_context": ("scene", True, True),
    "load_skill": ("nothing", False, False),
    "load_tools": ("nothing (the tool list)", False, False),
    "make_short": ("scene", True, True),
    "place_asset_in_scene": ("scene", True, True),
    "propose_highlights": ("scene (the picks list)", True, True),
    "read_edit_sentences": ("nothing", False, False),
    "read_tool_output": ("nothing", False, False),
    "read_web_page": ("nothing (reads the web)", True, True),
    "reframe_strips": ("scene", True, True),
    "reframe_vertical": ("scene", True, True),
    "remove_silences": ("scene", True, True),
    "render_thumbnail_to_path": ("an image file in temp, render settings for a moment", True, True),
    "render_viewport_to_path": ("an image file in temp, render settings for a moment", True, True),
    "render_vse_preview": ("an image file in temp, render settings for a moment", True, True),
    "search_api_docs": ("nothing", False, False),
    "search_assets": ("may start a background Blender for the index; fallback appends blocks and removes them", False, True),
    "search_manual_docs": ("nothing", False, False),
    "search_polyhaven_assets": ("nothing (reads the web)", False, True),
    "set_collection_color_tag": ("scene", True, True),
    "set_strip_frame_range": ("scene", True, True),
    "setup_pbr_material": ("scene (+ web with textures)", True, True),
    "suggest_highlights": ("starts a job that later writes the picks", True, True),
    "three_point_lighting_rig": ("scene", True, True),
    "transcribe_strip": ("a transcript file; may send the sound to the Remote speech provider", True, True),
    "update_plan": ("the Goal & Plan panel only", False, False),
    "wire_node_group": ("scene", True, True),
}

# Declared read-only, and still asking.  The declaration says "doesn't change the scene", which is true for these;
# the card stays for another reason (#702 took out the ones that really did more than read: the renders, the
# transcript, the five ``*_for_cli`` tools, ``search_assets`` and ``list_asset_catalogs``).
DECLARED_READ_ONLY_STILL_ASKS = {
    "get_screenshot_of_window_as_image": "read-only for the scene; the picture of the whole window would go to the agent's own model (External Agent)",
    "get_screenshot_of_area_as_image": "read-only for the scene; the picture of an editor would go to the agent's own model (External Agent)",
    "get_asset_tags": "read-only since #702 (its fallback removes what it appends); the card stays through an External Agent, not loosened",
    "read_web_page": "reads the web (asks per host)",
    "search_polyhaven_assets": "reads the web (openWorldHint; an External Agent asks, our own loop never did: follow-up)",
    "get_polyhaven_status": "reads the web (openWorldHint; an External Agent asks, our own loop never did: follow-up)",
}
# Never asks although not declared read-only.
NOT_DECLARED_BUT_NEVER_ASKS = {
    "update_plan": "only the Goal & Plan panel changes",
    "delegate_task": "our own loop: the helper chat asks for its own steps (an External Agent still asks)",
}
# Not declared read-only (they can start a background Blender and write the index into the user cache), and
# on PLAN_SAFE_TOOLS: our own loop never asked for them, an External Agent still does (#702).
NOT_DECLARED_ASKS_ONLY_THROUGH_AN_AGENT = {
    "search_assets": "may start a background Blender for the index (the fallback appends blocks, removed again)",
    "list_asset_catalogs": "may start a background Blender to build the index",
}
# What every tool declares (#702): pinned, so a changed hint is a decision, not an accident.
READ_ONLY_TOOLS = frozenset("""
    ask_user get_active_node_tree get_asset_libraries get_asset_tags get_attached_image
    get_blendfile_summary_datablocks get_blendfile_summary_missing_files get_blendfile_summary_of_linked_libraries
    get_blendfile_summary_path_info get_blendfile_summary_usage_guess get_job_status get_node_group_interface
    get_node_tree_as_code get_object_detail_summary get_objects_summary get_operation_history get_polyhaven_status
    get_python_api_docs get_scene_digest get_screenshot_of_area_as_image get_screenshot_of_window_as_image
    get_screenshot_of_window_as_json get_transcript_text get_vse_strip_detail get_vse_strips_summary
    get_vse_timeline_overview list_blender_templates load_skill load_tools read_edit_sentences read_tool_output
    read_web_page search_api_docs search_manual_docs search_polyhaven_assets
""".split())
# The ones that reach the web declare it (``openWorldHint``).  The unset ones keep the protocol's default (open).
OPEN_WORLD_DECLARED = frozenset({"read_web_page", "search_polyhaven_assets", "get_polyhaven_status", "transcribe_strip"})
# #702 listed these as wrongly read-only: now they say so.
NOT_READ_ONLY_SINCE_702 = frozenset({
    "render_viewport_to_path", "render_vse_preview", "transcribe_strip", "search_assets", "list_asset_catalogs",
    "get_blendfile_summary_datablocks_for_cli", "get_blendfile_summary_missing_files_for_cli",
    "get_blendfile_summary_of_linked_libraries_for_cli", "get_blendfile_summary_path_info_for_cli",
    "get_blendfile_summary_usage_guess_for_cli",
})
_OPTIONS = [{"optionId": "a1", "kind": "allow_once"}, {"optionId": "r1", "kind": "reject_once"}]


def _registered():
    """``{tool name: annotations}`` of every tool the MCP server registers."""
    from mcp.server.fastmcp import FastMCP
    import blmcp.tools as tools_pkg
    server = FastMCP("tool-cards-694")
    for _importer, name, _ispkg in pkgutil.iter_modules(tools_pkg.__path__):
        if name.endswith("_toolcode") or name.startswith("_template_"):
            continue
        module = importlib.import_module("blmcp.tools." + name)
        if hasattr(module, "register"):
            module.register(server)
    return {t.name: t.annotations for t in asyncio.run(server.list_tools())}


def _asks_in_our_loop(tool):
    code = "x = 1" if tool in rs.MODEL_CODE_TOOLS else "# blmcp-toolcode-skip-preflight\nx = 1"
    kind, why = rs.ask_kind(tool, code, "ASK", "LOCAL_LLM", "", inputs={"url": "https://example.com/"})
    return bool(kind or why)


def _asks_through_an_agent(tool):
    engine = ea.AcpEngine(base._state())
    engine._turn_id, engine.ask_coworker_tools = "t1", True
    answers = []
    engine._on_permission({"toolCall": {"title": "mcp__bfa-coworker__" + tool}, "options": _OPTIONS}, answers.append)
    return not answers


class TestEveryToolIsInTheTable(unittest.TestCase):
    registered = None

    @classmethod
    def setUpClass(cls):
        cls.registered = _registered()

    def test_table_lists_exactly_the_registered_tools(self):
        self.assertEqual(sorted(set(self.registered) - set(TABLE)), [],
                         "a new tool: add it to TABLE (does it ask? why?)")
        self.assertEqual(sorted(set(TABLE) - set(self.registered)), [], "a tool that is gone: drop it from TABLE")

    def test_every_tool_asks_as_the_table_says(self):
        for tool, (_changes, local, agent) in TABLE.items():
            with self.subTest(tool=tool):
                self.assertEqual(_asks_in_our_loop(tool), local, "our own loop, Ask mode")
                self.assertEqual(_asks_through_an_agent(tool), agent, "External Agent")

    def test_a_read_only_declaration_never_asks_unless_listed(self):
        for tool, annotations in self.registered.items():
            if getattr(annotations, "readOnlyHint", None) is not True:
                continue
            with self.subTest(tool=tool):
                if tool in DECLARED_READ_ONLY_STILL_ASKS:
                    self.assertTrue(TABLE[tool][1] or TABLE[tool][2], "listed as asking, but it never does")
                else:
                    self.assertEqual(TABLE[tool][1:], (False, False), "declared read-only and not on DECLARED_READ_ONLY_STILL_ASKS: "
                                 "check the code really changes nothing, or fix the hint")

    def test_a_tool_that_writes_asks(self):
        for tool, annotations in self.registered.items():
            if getattr(annotations, "readOnlyHint", None) is True or tool in NOT_DECLARED_BUT_NEVER_ASKS:
                continue
            if tool in NOT_DECLARED_ASKS_ONLY_THROUGH_AN_AGENT:
                continue
            with self.subTest(tool=tool):
                self.assertTrue(TABLE[tool][1], "not declared read-only, so it asks in our own loop")
                self.assertTrue(TABLE[tool][2], "not declared read-only, so it asks through an External Agent")

    def test_the_exception_lists_are_current(self):
        for tool in DECLARED_READ_ONLY_STILL_ASKS:
            self.assertIs(getattr(self.registered[tool], "readOnlyHint", None), True, tool)
        for tool in NOT_DECLARED_BUT_NEVER_ASKS:
            self.assertIsNot(getattr(self.registered[tool], "readOnlyHint", None), True, tool)
        for tool in NOT_DECLARED_ASKS_ONLY_THROUGH_AN_AGENT:
            self.assertIsNot(getattr(self.registered[tool], "readOnlyHint", None), True, tool)
            self.assertEqual(TABLE[tool][1:], (False, True), tool)

    def test_the_declared_hints_are_pinned(self):
        declared = {t for t, a in self.registered.items() if getattr(a, "readOnlyHint", None) is True}
        self.assertEqual(sorted(declared ^ READ_ONLY_TOOLS), [], "a read-only declaration changed (#702)")
        for tool in NOT_READ_ONLY_SINCE_702:
            self.assertIs(self.registered[tool].readOnlyHint, False, tool)
        open_world = {t for t, a in self.registered.items() if getattr(a, "openWorldHint", None) is True}
        self.assertEqual(sorted(open_world ^ OPEN_WORLD_DECLARED), [], "an openWorldHint changed (#702)")

    def test_the_kept_cards_are_named_sets(self):
        self.assertEqual(eng.SENDS_PICTURE, {"get_screenshot_of_window_as_image", "get_screenshot_of_area_as_image"})
        self.assertEqual(eng.NOT_QUITE_READ_ONLY, {"get_asset_tags", "search_assets", "list_asset_catalogs"})
        for tool in eng.SENDS_PICTURE | eng.NOT_QUITE_READ_ONLY | eng.WEB_READ_TOOLS:
            self.assertNotIn(tool, eng.NO_CARD_TOOLS, tool)
            self.assertTrue(TABLE[tool][2], tool)                  # an External Agent asks
        for tool in eng.SENDS_PICTURE | eng.NOT_QUITE_READ_ONLY:
            self.assertFalse(TABLE[tool][1], tool)                 # our own loop is as before

    def test_the_tools_that_never_ask_exist(self):
        self.assertEqual(sorted(eng.NO_CARD_TOOLS - set(self.registered)), [])
        self.assertEqual(sorted(eng.PLAN_SAFE_TOOLS - set(self.registered)), [])


class TestTheSixCardsOfOneRequest(unittest.TestCase):
    """The run of 2026-11-28: read_edit_sentences, suggest_highlights, three get_job_status polls, make_short."""

    def test_only_the_two_steps_that_write_ask(self):
        steps = ("read_edit_sentences", "suggest_highlights", "get_job_status", "get_job_status", "get_job_status",
                 "make_short")
        self.assertEqual([_asks_in_our_loop(t) for t in steps], [False, True, False, False, False, True])
        self.assertEqual([_asks_through_an_agent(t) for t in steps], [False, True, False, False, False, True])

    def test_the_web_reads_keep_asking(self):
        self.assertTrue(_asks_in_our_loop("read_web_page"))
        self.assertTrue(_asks_through_an_agent("read_web_page"))
        for tool in ("search_polyhaven_assets", "get_polyhaven_status"):
            self.assertTrue(_asks_through_an_agent(tool), tool)       # not loosened for an External Agent
            self.assertFalse(_asks_in_our_loop(tool), tool)           # as before

    def test_a_looking_tool_is_no_scene_change(self):
        from importlib import import_module
        turn_undo = import_module("bfacw_engine_acp_pkg.turn_undo")
        for tool in ("get_job_status", "read_edit_sentences", "get_transcript_text"):
            self.assertFalse(turn_undo.call_changes(tool, "", eng.PLAN_SAFE_TOOLS), tool)

    def test_risky_code_still_asks_whatever_the_tool(self):
        kind, why = rs.ask_kind("execute_blender_code", "import bpy\nbpy.ops.wm.save_mainfile()", "ASK", "LOCAL_LLM", "")
        self.assertTrue(kind.startswith("risky:") and why)


if __name__ == "__main__":
    unittest.main()
