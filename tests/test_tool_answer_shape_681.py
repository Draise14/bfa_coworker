# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
#681: ``three_point_lighting_rig`` failed on every call with ``Error executing tool ...: "'status'"``.

Its Blender-side code went through ``str.format()`` with an undoubled ``{'status': ...}``, so
the tool died with a KeyError before anything was sent.  A test of the helper alone, or of
the answer the add-on gives, could not see it; these run the real path: the tool registered
on a FastMCP exactly as the server does (wrapper applied), the code it sends executed against a
stand-in ``bpy``, and the answer checked.

Run with::

    python -m unittest tests.test_tool_answer_shape_681 -v
"""

__all__ = ()

import asyncio
import importlib
import pkgutil
import sys
import types
import unittest
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "mcp"))

from mcp.server.fastmcp import FastMCP  # noqa: E402  pylint: disable=import-error,wrong-import-position
from mcp.server.fastmcp.exceptions import ToolError  # noqa: E402  pylint: disable=import-error,wrong-import-position

import blmcp.tools as tools_pkg  # noqa: E402  pylint: disable=wrong-import-position
from blmcp.tools_helpers import bounded_output  # noqa: E402  pylint: disable=wrong-import-position


def _server() -> tuple[FastMCP, list[types.ModuleType]]:
    """Every tool registered the way ``blmcp.main`` does it (bounded + off the loop)."""
    mcp = FastMCP("test")
    register_tool = mcp.tool

    def bounded_tool(*args, **kwargs):
        if len(args) == 1 and callable(args[0]) and not kwargs:
            return register_tool(bounded_output.bounded(bounded_output.off_the_loop(args[0])))
        decorate = register_tool(*args, **kwargs)
        return lambda fn: decorate(bounded_output.bounded(bounded_output.off_the_loop(fn)))

    mcp.tool = bounded_tool  # type: ignore[method-assign]
    mods = []
    for _imp, name, _pkg in pkgutil.iter_modules(tools_pkg.__path__):
        if name.endswith("_toolcode") or name.startswith("_template_"):
            continue
        mod = importlib.import_module("blmcp.tools." + name)
        if hasattr(mod, "register"):
            mod.register(mcp)
            mods.append(mod)
    return mcp, mods


class _Fake:
    """Patches ``send_code`` in every tool module (and the connection module)."""

    def __init__(self, mods, answer):
        self._mods = mods
        self._answer = answer
        self.sent: list[str] = []
        self._saved: list[tuple[object, object]] = []

    def __enter__(self):
        from blmcp.tools_helpers import connection

        def send_code(code, strict_json=True):  # pylint: disable=unused-argument
            self.sent.append(code)
            return self._answer(code) if callable(self._answer) else self._answer

        for mod in [connection, *self._mods]:
            if hasattr(mod, "send_code"):
                self._saved.append((mod, mod.send_code))
                mod.send_code = send_code
        return self

    def __exit__(self, *_exc):
        for mod, fn in self._saved:
            mod.send_code = fn


def _dummy(schema: dict):
    kind = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    if kind == "string":
        return "x"
    if kind in ("integer", "number"):
        return 1
    if kind == "boolean":
        return False
    if kind == "array":
        return []
    if kind == "object":
        return {}
    for option in schema.get("anyOf", []):
        if option.get("type") != "null":
            return _dummy(option)
    return None


class _FakeBpy:
    """Just enough ``bpy`` / ``math`` surface for the rig code, over plain Python objects."""

    class _Obj:
        def __init__(self, name, data=None):
            self.name = name
            self.data = data
            self.location = types.SimpleNamespace(x=0.0, y=0.0, z=0.0)
            self.constraints = self._Constraints()

        class _Constraints(dict):
            def new(self, type):  # pylint: disable=redefined-builtin
                self["Track To"] = types.SimpleNamespace(type=type, target=None)
                return self["Track To"]

    def __init__(self, with_objects: bool):
        self.objects: dict[str, object] = {}
        self.lights: list[object] = []
        linked = self.objects
        owner = self

        class Objects(dict):
            def new(self, name, object_data):
                obj = _FakeBpy._Obj(name, object_data)
                owner.created.append(obj)
                return obj

            def link(self, obj):
                linked[obj.name] = obj

        self.created: list[object] = []
        self.data = types.SimpleNamespace(
            objects=Objects(),
            lights=types.SimpleNamespace(
                new=lambda name, type: types.SimpleNamespace(name=name, type=type, energy=0.0, color=(0, 0, 0))),
        )
        self.context = types.SimpleNamespace(
            collection=types.SimpleNamespace(objects=types.SimpleNamespace(link=lambda o: linked.__setitem__(o.name, o))),
            view_layer=types.SimpleNamespace(objects=types.SimpleNamespace(active=None)),
        )
        if with_objects:
            suzanne = _FakeBpy._Obj("Suzanne")
            self.data.objects["Suzanne"] = suzanne
            self.context.view_layer.objects.active = suzanne
            linked["Suzanne"] = suzanne


def _run_in_fake_blender(code: str, with_objects: bool) -> dict:
    """What the add-on does: run *code*, answer ``{"status": "ok", "result": result}``."""
    fake = _FakeBpy(with_objects)
    scope = {"__builtins__": __builtins__}
    saved = sys.modules.get("bpy")
    sys.modules["bpy"] = fake  # type: ignore[assignment]
    try:
        exec(compile(code, "<rig>", "exec"), scope)  # pylint: disable=exec-used
    finally:
        if saved is None:
            sys.modules.pop("bpy", None)
        else:
            sys.modules["bpy"] = saved
    answer = {"status": "ok", "result": scope.get("result")}
    answer["_objects"] = sorted(fake.objects)  # type: ignore[assignment]
    return answer


class LightingRigRealPath(unittest.TestCase):
    """The model's arguments of the failing run: ``three_point_lighting_rig(target_object="Suzanne", distance=6)``."""

    @classmethod
    def setUpClass(cls):
        cls.mcp, cls.mods = _server()

    def _call(self, args, with_objects):
        seen = {}

        def answer(code):
            seen["answer"] = _run_in_fake_blender(code, with_objects)
            return {k: v for k, v in seen["answer"].items() if not k.startswith("_")}

        with _Fake(self.mods, answer):
            out = asyncio.run(self.mcp.call_tool("three_point_lighting_rig", args))
        return out, seen["answer"]

    @staticmethod
    def _structured(out):
        """The tool's dict from ``call_tool`` (content list, structured dict)."""
        return out[1]

    def test_model_arguments_make_the_rig(self):
        out, seen = self._call({"target_object": "Suzanne", "distance": 6}, with_objects=True)
        answer = self._structured(out)
        self.assertEqual(answer["status"], "ok")
        self.assertEqual(answer["result"]["status"], "ok")
        self.assertEqual(answer["result"]["lights"], ["Key_Light", "Fill_Light", "Rim_Light"])
        for name in ("Key_Light", "Fill_Light", "Rim_Light"):
            self.assertIn(name, seen["_objects"])

    def test_no_target_means_the_active_object(self):
        out, seen = self._call({}, with_objects=True)
        self.assertEqual(self._structured(out)["result"]["lights"], ["Key_Light", "Fill_Light", "Rim_Light"])
        self.assertIn("Rim_Light", seen["_objects"])

    def test_empty_scene_is_a_clear_answer_not_a_crash(self):
        out, seen = self._call({}, with_objects=False)
        result = self._structured(out)["result"]
        self.assertEqual(result["status"], "error")
        self.assertIn("No target", result["message"])
        self.assertNotIn("Key_Light", seen["_objects"])

    def test_missing_named_target_is_a_clear_answer(self):
        out, _seen = self._call({"target_object": "Nope"}, with_objects=True)
        self.assertEqual(self._structured(out)["result"]["status"], "error")

    def test_odd_target_name_and_colours_do_not_break_the_code(self):
        out, _seen = self._call({"target_object": "it's {x}", "key_color": "(1, 0.9, 0.8)"}, with_objects=True)
        self.assertEqual(self._structured(out)["result"]["status"], "error")     # not found, but ran
        with _Fake(self.mods, {"status": "ok", "result": {}}) as fake:
            out = self._structured(asyncio.run(self.mcp.call_tool(
                "three_point_lighting_rig", {"key_color": "__import__('os')"})))
        self.assertEqual(out["status"], "error")
        self.assertEqual(fake.sent, [])                    # nothing odd reached Blender


class EveryToolSurvivesAnAnswerWithoutStatus(unittest.TestCase):
    """No tool may die with a KeyError when Blender's answer lacks ``status`` / ``result`` (#681)."""

    # Not asked: tools that start a Blender process or reach the network, not Blender's answer.
    NOT_ASKED = ("_for_cli", "search_api_docs", "search_manual_docs", "polyhaven", "get_operation_history",
                 "get_python_api_docs")

    ANSWERS = ({}, {"result": {}}, {"status": "ok"}, {"status": "ok", "result": None},
               {"status": "ok", "result": "text"}, {"status": "ok", "result": {}})

    @classmethod
    def setUpClass(cls):
        cls.mcp, cls.mods = _server()
        cls.tools = asyncio.run(cls.mcp.list_tools())

    def test_no_keyerror_from_any_tool(self):
        self.assertGreater(len(self.tools), 50)
        bad = []
        for tool in self.tools:
            if any(part in tool.name for part in self.NOT_ASKED):
                continue
            props = tool.inputSchema.get("properties", {})
            args = {name: _dummy(props[name]) for name in tool.inputSchema.get("required", [])}
            for answer in self.ANSWERS:
                with _Fake(self.mods, answer):
                    try:
                        asyncio.run(asyncio.wait_for(self.mcp.call_tool(tool.name, args), 20))
                    except ToolError as ex:
                        if isinstance(ex.__cause__, KeyError):
                            bad.append("{:s} with {!r}: {!r}".format(tool.name, answer, ex.__cause__))
                    except Exception:  # pylint: disable=broad-except
                        pass        # another failure is not this test's question
        self.assertEqual(bad, [])


if __name__ == "__main__":
    unittest.main()
