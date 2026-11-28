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
    """Just enough ``bpy`` surface for the rig code, over plain Python objects."""

    class _Obj:
        def __init__(self, name, data=None, at=(0.0, 0.0, 0.0)):
            self.name = name
            self.data = data
            self.location = types.SimpleNamespace(x=at[0], y=at[1], z=at[2])
            self.matrix_world = types.SimpleNamespace(translation=types.SimpleNamespace(x=at[0], y=at[1], z=at[2]))
            self.constraints = self._Constraints()

        class _Constraints(list):
            def new(self, type):  # pylint: disable=redefined-builtin
                con = types.SimpleNamespace(type=type, target=None)
                self.append(con)
                return con

    class _Pool(dict):
        """``bpy.data.objects``: names stay unique the way Blender does it (``Key_Light.001``)."""

        def new(self, name, object_data=None):
            unique, n = name, 0
            while unique in self:
                n += 1
                unique = "{:s}.{:03d}".format(name, n)
            obj = _FakeBpy._Obj(unique, object_data)
            self[unique] = obj
            return obj

    def __init__(self, objects: list[str], active: str | None, at=(0.0, 0.0, 0.0)):
        self.data = types.SimpleNamespace(
            objects=_FakeBpy._Pool(),
            lights=types.SimpleNamespace(
                new=lambda name, type: types.SimpleNamespace(name=name, type=type, energy=0.0, color=(0, 0, 0))),
        )
        for name in objects:
            self.data.objects[name] = _FakeBpy._Obj(name, at=at)
        self.context = types.SimpleNamespace(
            collection=types.SimpleNamespace(objects=types.SimpleNamespace(link=lambda o: None)),
            view_layer=types.SimpleNamespace(objects=types.SimpleNamespace(
                active=self.data.objects[active] if active else None)),
            scene=types.SimpleNamespace(objects=_SceneObjects(self.data.objects)),
        )


class _SceneObjects:
    """``scene.objects``: the objects present (the ones made by the rig count once linked)."""

    def __init__(self, pool):
        self._pool = pool

    def __len__(self):
        return len(self._pool)

    def __getitem__(self, index):
        return list(self._pool.values())[index]


def _run_in_fake_blender(code: str, scene) -> dict:
    """What the add-on does: run *code*, answer ``{"status": "ok", "result": result}``."""
    fake = _FakeBpy(**scene)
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
    answer["_objects"] = sorted(fake.data.objects)  # type: ignore[assignment]
    answer["_fake"] = fake  # type: ignore[assignment]
    return answer


_SUZANNE = {"objects": ["Suzanne"], "active": "Suzanne"}
_DEFAULT_BFA = {"objects": ["Cube"], "active": None}          # Bforartists default: one object, none active
_EMPTY = {"objects": [], "active": None}

class LightingRigRealPath(unittest.TestCase):
    """The model's arguments of the failing run: ``three_point_lighting_rig(target_object="Suzanne", distance=6)``."""

    @classmethod
    def setUpClass(cls):
        cls.mcp, cls.mods = _server()

    def _call(self, args, scene, fake_holder=None):
        seen = {}

        def answer(code):
            seen["answer"] = _run_in_fake_blender(code, fake_holder if fake_holder is not None else scene)
            return {k: v for k, v in seen["answer"].items() if not k.startswith("_")}

        with _Fake(self.mods, answer):
            out = asyncio.run(self.mcp.call_tool("three_point_lighting_rig", args))
        return out[1], seen.get("answer")

    def test_model_arguments_make_the_rig(self):
        answer, seen = self._call({"target_object": "Suzanne", "distance": 6}, _SUZANNE)
        self.assertEqual(answer["status"], "ok")
        self.assertEqual(answer["result"]["status"], "ok")
        self.assertEqual(answer["result"]["lights"], ["Key_Light", "Fill_Light", "Rim_Light"])
        for name in answer["result"]["lights"]:
            self.assertIn(name, seen["_objects"])
            self.assertEqual(seen["_fake"].data.objects[name].constraints[0].target.name, "Suzanne")

    def test_no_target_means_the_active_object(self):
        answer, _seen = self._call({}, {"objects": ["Cube", "Suzanne"], "active": "Suzanne"})
        self.assertIn("around Suzanne", answer["result"]["message"])

    def test_no_target_no_active_uses_the_only_object(self):
        answer, seen = self._call({}, _DEFAULT_BFA)
        self.assertEqual(answer["result"]["status"], "ok")
        self.assertEqual(seen["_fake"].data.objects["Key_Light"].constraints[0].target.name, "Cube")

    def test_no_target_no_active_two_objects_asks_for_a_name(self):
        answer, seen = self._call({}, {"objects": ["A", "B"], "active": None})
        self.assertEqual(answer["result"]["status"], "error")
        self.assertEqual(answer["result"]["message"], "No target: pass target_object, or select an object first.")
        self.assertNotIn("Key_Light", seen["_objects"])

    def test_empty_scene_is_the_clear_error_and_no_world_origin_rig(self):
        answer, seen = self._call({}, _EMPTY)
        self.assertEqual(answer["result"]["message"], "No target: pass target_object, or select an object first.")
        self.assertEqual(seen["_objects"], [])
        answer, seen = self._call({"target_object": "Suzanne"}, _EMPTY)
        self.assertEqual(answer["result"]["status"], "error")
        self.assertEqual(seen["_objects"], [])

    def test_wrong_name_says_what_to_do(self):
        answer, _seen = self._call({"target_object": "Nope"}, _SUZANNE)
        self.assertEqual(answer["result"]["message"], "No object named Nope. Pass target_object = an existing "
                         "object name (get_scene_digest lists them).")

    def test_odd_names_do_not_break_the_code(self):
        answer, _seen = self._call({"target_object": "it's {x}\"q"}, _SUZANNE)
        self.assertIn("No object named it's {x}\"q.", answer["result"]["message"])

    def test_second_call_reports_the_real_names(self):
        calls = []

        def answer(code):
            calls.append(_run_in_fake_blender(code, scene))
            return {"status": "ok", "result": calls[-1]["result"]}

        scene = dict(_SUZANNE)
        with _Fake(self.mods, answer):
            asyncio.run(self.mcp.call_tool("three_point_lighting_rig", {}))
            # a second run in the same scene: put the first rig's names in
            scene = {"objects": ["Suzanne", "Key_Light", "Fill_Light", "Rim_Light"], "active": "Suzanne"}
            out = asyncio.run(self.mcp.call_tool("three_point_lighting_rig", {}))[1]
        self.assertEqual(out["result"]["lights"], ["Key_Light.001", "Fill_Light.001", "Rim_Light.001"])

    def test_target_world_position_is_used(self):
        _answer, seen = self._call({}, {"objects": ["Suzanne"], "active": "Suzanne", "at": (10.0, 20.0, 30.0)})
        kx, _ky, kz = seen["_fake"].data.objects["Key_Light"].location
        self.assertAlmostEqual(kx, 10.0 + 5.0 * 0.7071067811865476)
        self.assertAlmostEqual(kz, 30.0 + 3.5)

    def test_numbers_that_are_not_numbers_are_refused(self):
        with _Fake(self.mods, {"status": "ok", "result": {}}) as fake:
            for args in ({"distance": float("nan")}, {"key_energy": float("inf")}):
                answer = asyncio.run(self.mcp.call_tool("three_point_lighting_rig", args))[1]
                self.assertEqual(answer["status"], "error")
        self.assertEqual(fake.sent, [])

    def test_colour_text_is_never_run_as_code(self):
        with _Fake(self.mods, {"status": "ok", "result": {}}) as fake:
            answer = asyncio.run(self.mcp.call_tool("three_point_lighting_rig", {"key_color": "__import__('os')"}))[1]
        self.assertEqual(answer["status"], "error")
        self.assertIn("key_color must be three numbers like 1.0, 0.9, 0.8", answer["message"])
        self.assertEqual(fake.sent, [])

    def test_colour_forms_models_send(self):
        parse = importlib.import_module("blmcp.tools.three_point_lighting_rig")._parse_color
        self.assertEqual(parse("c", "1, 0.5, 0.25"), ("1.0, 0.5, 0.25", False))
        self.assertEqual(parse("c", "0.1, 0.2, 0.3, 1.0")[0], "0.1, 0.2, 0.3")        # alpha dropped
        self.assertEqual(parse("c", "[0.1, 0.2, 0.3]")[0], "0.1, 0.2, 0.3")
        self.assertEqual(parse("c", "(0.1, 0.2, 0.3)")[0], "0.1, 0.2, 0.3")
        self.assertEqual(parse("c", "0.1 0.2 0.3")[0], "0.1, 0.2, 0.3")                # spaces only
        text, scaled = parse("c", "255, 255, 255")
        self.assertEqual((text, scaled), ("1.0, 1.0, 1.0", True))
        self.assertEqual(parse("c", "1, 255, 128")[1], False)                          # a 1 is not above 1
        for bad in ("1, 2", "a, b, c", "nan, 0, 0", "256, 300, 400", ""):
            if bad == "256, 300, 400":
                self.assertEqual(parse("c", bad)[1], False)                            # over 255: left alone
                continue
            with self.assertRaises(ValueError):
                parse("key_color", bad)

    def test_scaled_colour_is_said_in_the_answer(self):
        with _Fake(self.mods, {"status": "ok", "result": {}}):
            answer = asyncio.run(self.mcp.call_tool("three_point_lighting_rig", {"rim_color": "255, 200, 100"}))[1]
        self.assertIn("rim_color", answer["note"])
        self.assertIn("divided by 255", answer["note"])


class ImageToolsWithoutAnImage(unittest.TestCase):
    TOOLS = ("get_attached_image", "get_screenshot_of_area_as_image", "get_screenshot_of_window_as_image")

    @classmethod
    def setUpClass(cls):
        cls.mcp, cls.mods = _server()

    def _error(self, name, answer):
        with _Fake(self.mods, answer):
            with self.assertRaises(ToolError) as caught:
                asyncio.run(self.mcp.call_tool(name, {"area_ui_type": "VIEW_3D"} if "area" in name else {}))
        return str(caught.exception)

    def test_no_result_says_what_to_do(self):
        for name in self.TOOLS:
            for answer in ({"status": "ok"}, {"status": "ok", "result": "text"}):
                self.assertIn("Blender answered without a result; try again once, then tell the user the "
                              "screenshot failed.", self._error(name, answer))

    def test_no_image_is_an_error_not_an_empty_picture(self):
        for name in self.TOOLS:
            for result in ({"status": "ok"}, {"status": "ok", "image_base64": ""}, {"status": "ok", "image_base64": None}):
                self.assertIn("Blender answered without an image.", self._error(name, {"status": "ok", "result": result}))


class EveryToolSurvivesAnAnswerWithoutStatus(unittest.TestCase):
    """No tool may die with a code fault when Blender's answer lacks ``status`` / ``result`` (#681),
    and every piece of code a tool sends must at least compile."""

    # Not asked: tools that start a Blender process (they look for an executable) or send no
    # code at all (the docs searches and the operation history read local files / the web).
    NOT_ASKED = ("_for_cli", "search_api_docs", "search_manual_docs", "polyhaven", "get_operation_history",
                 "get_python_api_docs")

    # Known faults of another issue (#691: names and paths pasted into Blender code unescaped),
    # checked here and expected to fail until that is fixed: (tool, kind of call).
    KNOWN_691: set[tuple[str, str]] = set()

    # A plain error text from a tool is a clear answer; these are the faults of a code mistake.
    CODE_FAULTS = (KeyError, IndexError, TypeError, AttributeError, NameError)

    ANSWERS = ({}, {"result": {}}, {"status": "ok"}, {"status": "ok", "result": None},
               {"status": "ok", "result": "text"}, {"status": "ok", "result": {}})

    @classmethod
    def setUpClass(cls):
        cls.mcp, cls.mods = _server()
        cls.tools = asyncio.run(cls.mcp.list_tools())

    @staticmethod
    def _args(tool, optional: bool) -> dict:
        props = tool.inputSchema.get("properties", {})
        names = list(props) if optional else tool.inputSchema.get("required", [])
        args = {}
        for name in names:
            value = _dummy(props[name])
            if value is not None or name in tool.inputSchema.get("required", []):
                args[name] = value
        return args

    def _run(self, tool, args, answer, sent):
        def record(code):
            sent.append(code)
            return answer

        with _Fake(self.mods, record):
            try:
                asyncio.run(asyncio.wait_for(self.mcp.call_tool(tool.name, args), 20))
            except ToolError as ex:
                cause = ex.__cause__
                if isinstance(cause, self.CODE_FAULTS):
                    return "{:s} {!r}: {!r}".format(tool.name, answer, cause)
        return None

    def test_no_code_fault_from_any_tool_and_all_sent_code_compiles(self):
        self.assertGreater(len(self.tools), 50)
        bad = []
        for tool in self.tools:
            if any(part in tool.name for part in self.NOT_ASKED):
                continue
            for kind, optional in (("required only", False), ("all arguments", True)):
                args = self._args(tool, optional)
                for answer in self.ANSWERS:
                    sent: list[str] = []
                    fault = self._run(tool, args, answer, sent)
                    for code in sent:
                        try:
                            compile(code, "<{:s}>".format(tool.name), "exec")
                        except (SyntaxError, ValueError) as ex:
                            fault = "{:s} sent code that does not compile: {!r}".format(tool.name, ex)
                    if fault and (tool.name, kind) not in self.KNOWN_691:
                        bad.append("[{:s}] {:s}".format(kind, fault))
        self.assertEqual(sorted(set(bad)), [])


class EveryCodeTemplateFormats(unittest.TestCase):
    """Static: a ``"...".format(...)`` on a constant string must name only fields it is given."""

    def test_every_constant_format_call_has_its_fields(self):
        import ast
        import string
        problems = []
        for path in sorted((_REPO / "mcp" / "blmcp").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "format"):
                    continue
                text = self._constant_text(node.func.value)
                if text is None:
                    continue
                if any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords):
                    continue                                 # *args / **kwargs: not knowable here
                given = {k.arg for k in node.keywords}
                try:
                    fields = list(string.Formatter().parse(text))
                except ValueError as ex:
                    problems.append("{:s}:{:d}: {!r}".format(path.name, node.lineno, ex))
                    continue
                auto = 0
                for _lit, field, _spec, _conv in fields:
                    if field is None:
                        continue
                    head = field.replace("[", ".").split(".")[0]
                    if head == "":
                        auto += 1
                    elif head.isdigit():
                        auto = max(auto, int(head) + 1)
                    elif head not in given:
                        problems.append("{:s}:{:d}: field {{{:s}}} is not passed".format(path.name, node.lineno, field))
                if auto > len(node.args):
                    problems.append("{:s}:{:d}: {:d} positional fields, {:d} given".format(
                        path.name, node.lineno, auto, len(node.args)))
        self.assertEqual(problems, [])

    @classmethod
    def _constant_text(cls, node):
        import ast
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = cls._constant_text(node.left), cls._constant_text(node.right)
            return left + right if left is not None and right is not None else None
        return None

    def test_the_check_would_have_caught_the_rig(self):
        import string
        old = "result = {'status': 'ok', 'lights': []}"          # the line the rig had
        fields = [f for _lit, f, _spec, _conv in string.Formatter().parse(old) if f is not None]
        self.assertEqual(fields, ["'status'"])                  # a field no call passes


if __name__ == "__main__":
    unittest.main()
