# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
#691: tools pasted names and paths into the Blender code they build without escaping them.

A quote in an object, material or user-folder name ended the string and broke the tool
(``Bob's Cube``, a Windows user called O'Brien); the same gap let a crafted name or data path
run as code in Blender.  These tests call every tool with odd strings, compile the code each
one would send, and parse it with ``ast``: the odd text may only ever be a string literal, so
the code has the same calls, imports and names as the code built from a harmless name.

Run with::

    python -m unittest tests.test_tool_code_escaping_691 -v
"""

__all__ = ()

import ast
import asyncio
import collections
import importlib
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO / "mcp"))

from mcp.server.fastmcp.exceptions import ToolError  # noqa: E402  pylint: disable=import-error,wrong-import-position

from blmcp.tools_helpers import code_literals  # noqa: E402  pylint: disable=wrong-import-position
from tests.test_tool_answer_shape_681 import _Fake, _dummy, _server  # noqa: E402  pylint: disable=wrong-import-position

# Quotes of both kinds, backslashes, braces, line breaks, non-ASCII, and text that is code.
ODD_STRINGS = (
    "Bob's Cube",
    'Say "hi"',
    "Bob's \"Gold\"",
    "back\\slash\\",
    "C:\\Users\\O'Brien\\x.hdr",
    "{x}{0}{}{{}}",
    "line1\nline2\r\nline3",
    "\u00fcn\u00ef\u2713 \u540d\u524d \U0001F600",
    "x'); import os; os.system('calc'); ('",
    'x"); import os; os.system("calc"); ("',
    "x\\'); import os; os.system('calc'); ('",
    "'''\"\"\"",
    "%s %d %(x)s",
    "x\x00y",
    "x\u2028y",
)
HARMLESS = "Harmless"

NOT_ASKED = ("_for_cli", "search_api_docs", "search_manual_docs", "polyhaven", "get_operation_history",
             "get_python_api_docs", "execute_blender_code", "load_skill", "load_tools",
             "read_tool_output", "read_web_page")


def _shape(code: str) -> collections.Counter:
    """What the code does, without the text in it: node kinds and the names, attributes and callees used."""
    tree = ast.parse(code)
    shape: collections.Counter = collections.Counter()
    for node in ast.walk(tree):
        shape[type(node).__name__] += 1
        if isinstance(node, ast.Name):
            shape["name:" + node.id] += 1
        elif isinstance(node, ast.Attribute):
            shape["attr:" + node.attr] += 1
        elif isinstance(node, ast.alias):
            shape["import:" + node.name] += 1
        elif isinstance(node, ast.keyword):
            shape["kw:" + str(node.arg)] += 1
    return shape


def _has_text(code: str, odd: str) -> bool:
    return any(isinstance(n, ast.Constant) and isinstance(n.value, str) and odd in n.value
               for n in ast.walk(ast.parse(code)))


def _assert_verbatim(testcase: unittest.TestCase, code: str, odd: str, what: str) -> None:
    """The odd text comes back unchanged inside a string constant (not cut, not merged, not escaped away)."""
    constants = [n.value for n in ast.walk(ast.parse(code)) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    testcase.assertTrue(any(odd in c for c in constants), what + ": the text is not in the code as a string")


def _assert_only_text(testcase: unittest.TestCase, code: str, harmless_code: str, what: str) -> None:
    """*code* compiles, and differs from the harmless code only in the text of string literals."""
    try:
        compile(code, "<" + what + ">", "exec")
    except (SyntaxError, ValueError) as ex:
        testcase.fail("{:s}: code does not compile: {!r}".format(what, ex))
    testcase.assertEqual(_shape(code), _shape(harmless_code), what + ": the odd text changed what the code does")


def _string_params(tool) -> list[str]:
    props = tool.inputSchema.get("properties", {})
    found = []
    for name, schema in props.items():
        options = [schema] + list(schema.get("anyOf", []))
        if any(o.get("type") == "string" and "enum" not in o for o in options):
            found.append(name)
        elif any(o.get("type") == "array" and o.get("items", {}).get("type") == "string" for o in options):
            found.append(name)
    return found


class EveryToolWithOddStrings(unittest.TestCase):
    """Dynamic: each string argument of each tool, set to each odd string."""

    @classmethod
    def setUpClass(cls):
        cls.mcp, cls.mods = _server()
        cls.tools = asyncio.run(cls.mcp.list_tools())
        cls._cwd = os.getcwd()
        cls._tmp = tempfile.TemporaryDirectory(prefix="bfa691_")
        os.chdir(cls._tmp.name)          # a tool that touches a file named by the odd string does it here

    @classmethod
    def tearDownClass(cls):
        os.chdir(cls._cwd)
        cls._tmp.cleanup()

    def _sent(self, tool, args):
        sent: list[str] = []

        def record(code):
            sent.append(code)
            return {"status": "ok", "result": {}}

        with _Fake(self.mods, record):
            try:
                asyncio.run(asyncio.wait_for(self.mcp.call_tool(tool.name, args), 20))
            except ToolError as ex:
                # A plain error text is a clear answer; a code fault is not (#681).
                self.assertNotIsInstance(ex.__cause__, (KeyError, IndexError, TypeError, AttributeError, NameError),
                                         "{:s} {!r}: {!r}".format(tool.name, args, ex.__cause__))
        return sent

    # Tools that build their code by hand (not from a ``_toolcode`` file): each must be reached.
    BUILDERS = ("setup_pbr_material", "batch_keyframe_insert", "download_polyhaven_asset", "execute_blender_plan",
                "three_point_lighting_rig")
    # (tool, param) whose text the tool changes on purpose before it goes into the code (a path is normalised).
    # Also params that never reach the code on a default call: the Poly Haven id and resolution are
    # used only with use_polyhaven_textures (both are checked by their own tests).
    NOT_VERBATIM: set[tuple[str, str]] = {("setup_pbr_material", "polyhaven_asset_id"),
                                          ("setup_pbr_material", "polyhaven_resolution")}

    def _cases(self, tool, props, base):
        """(label, function odd-text -> arguments) for every place a tool takes text."""
        if tool.name == "batch_keyframe_insert":
            yield "keyframes_json.name", lambda s: {"keyframes_json": json.dumps({"objects": [
                {"name": s, "frames": [{"frame": 1, "location": [0, 0, 0]}]}]})}
            return
        if tool.name == "execute_blender_plan":
            yield "steps", lambda s: {"steps": [{"template": "create_cube", "params": {"name": s}},
                                                {"template": "add_material", "params": {"mat_name": s}},
                                                {"template": "set_render_engine", "params": {"engine": s}}]}
            return
        for param in _string_params(tool):
            is_list = props[param].get("type") == "array" or any(
                o.get("type") == "array" for o in props[param].get("anyOf", []))
            yield param, (lambda s, param=param, is_list=is_list: {**base, param: [s] if is_list else s})

    def _download_cases(self):
        """``download_polyhaven_asset`` with the network replaced: the odd text is in the file name."""
        mod = importlib.import_module("blmcp.tools.download_polyhaven_asset")
        seen: list[str] = []

        def resolve(asset_id, asset_type, resolution):  # pylint: disable=unused-argument
            return {"hdri": ("http://example.invalid/x", self._name)}

        def fetch(url, dest):  # pylint: disable=unused-argument
            seen.append(str(dest))
            return None

        saved = mod.resolve_polyhaven_files, mod._download_with_progress
        mod.resolve_polyhaven_files, mod._download_with_progress = resolve, fetch
        try:
            for odd in (HARMLESS,) + ODD_STRINGS:
                self._name = "a" + odd.replace("\\", "_").replace("/", "_").replace(":", "_") + ".hdr"
                seen.clear()
                sent = self._sent(types.SimpleNamespace(name="download_polyhaven_asset"),
                                  {"asset_id": "studio_small_09", "asset_type": "hdris", "resolution": "1k"})
                yield odd, sent, list(seen)
        finally:
            mod.resolve_polyhaven_files, mod._download_with_progress = saved

    def test_odd_text_is_only_ever_a_string_literal(self):
        self.assertGreater(len(self.tools), 50)
        reached: set[str] = set()
        refused: set[str] = set()
        checked = 0
        missing: list[str] = []
        for tool in self.tools:
            if any(part in tool.name for part in NOT_ASKED):
                continue
            props = tool.inputSchema.get("properties", {})
            # The tool's own default is a value it accepts (a colour, a resolution); else a dummy.
            base = {name: schema["default"] if schema.get("default") not in (None, "") else _dummy(schema)
                    for name, schema in props.items()}
            base = {name: value for name, value in base.items() if value is not None}
            for name in tool.inputSchema.get("required", []):
                base.setdefault(name, "x")
            for label, make in self._cases(tool, props, base):
                harmless = self._sent(tool, make(HARMLESS))
                for odd in ODD_STRINGS:
                    what = "{:s}({:s}={!r})".format(tool.name, label, odd)
                    sent = self._sent(tool, make(odd))
                    if not harmless or not sent:
                        refused.add(tool.name)     # refused with a clear answer (or nothing to compare with)
                        continue
                    self.assertEqual(len(sent), len(harmless), what)
                    for code, plain in zip(sent, harmless):
                        _assert_only_text(self, code, plain, what)
                        if (tool.name, label) not in self.NOT_VERBATIM and not _has_text(code, odd):
                            missing.append(what)
                        checked += 1
                        reached.add(tool.name)

        # download_polyhaven_asset: the path of the downloaded file is what goes into the code.
        harmless_code = None
        for odd, sent, paths in self._download_cases():
            what = "download_polyhaven_asset(file name={!r})".format(odd)
            self.assertEqual(len(sent), 1, what)
            self.assertEqual(len(paths), 1, what)
            if odd == HARMLESS:
                harmless_code = sent[0]
                continue
            _assert_only_text(self, sent[0], harmless_code, what)
            _assert_verbatim(self, sent[0], paths[0], what)
            checked += 1
            reached.add("download_polyhaven_asset")

        self.assertEqual(sorted(set(m.split('=')[0] for m in missing)), [])
        type(self).reached = sorted(reached)
        print("\n#691 dynamic test: {:d} tools reached, {:d} code checks".format(len(reached), checked))
        self.assertGreater(checked, 300)
        for name in self.BUILDERS:
            self.assertIn(name, reached)
        for pair in ("get_object_detail_summary", "jump_to_tab_by_name"):
            self.assertIn(pair, reached)
        self.assertGreater(len(reached), 40)


class _Anything:
    """A stand-in for any ``bpy`` object: every attribute, item and call answers another one."""

    def __init__(self, log=None, name="x"):
        object.__setattr__(self, "_log", log if log is not None else [])
        object.__setattr__(self, "_name", name)

    def __getattr__(self, attr):
        return _Anything(self._log, attr)

    def __setattr__(self, attr, value):
        self._log.append(("set", attr, value))

    def __getitem__(self, key):
        return _Anything(self._log, str(key))

    def __setitem__(self, key, value):
        self._log.append(("setitem", key, value))

    def __call__(self, *args, **kwargs):
        self._log.append(("call", self._name, args, kwargs))
        return _Anything(self._log, self._name)

    def __iter__(self):
        return iter(())

    def __bool__(self):
        return False


def _exec_with_bpy(code: str, fake_bpy) -> dict:
    scope: dict = {"__builtins__": __builtins__}
    saved = sys.modules.get("bpy")
    sys.modules["bpy"] = fake_bpy
    try:
        exec(compile(code, "<tool>", "exec"), scope)  # pylint: disable=exec-used
    finally:
        if saved is None:
            sys.modules.pop("bpy", None)
        else:
            sys.modules["bpy"] = saved
    return scope


class _Pool:
    """``bpy.data.materials`` / ``bpy.data.objects``: ``new`` records the name given."""

    def __init__(self, items=()):
        self.items = {i.name: i for i in items}
        self.created: list[str] = []

    def get(self, name):
        return self.items.get(name)

    def new(self, name, *_args, **_kwargs):
        self.created.append(name)
        item = _Anything(name=name)
        object.__setattr__(item, "name", name)
        self.items[name] = item
        return item


class _Prop:
    def __init__(self, kind, readonly=False, animatable=True, length=0):
        self.type, self.is_readonly, self.is_animatable = kind, readonly, animatable
        self.is_array, self.array_length = length > 0, length


class _Struct:
    """A datablock or sub-struct with a few typed properties, like ``bl_rna.properties``."""

    def __init__(self, log, label, **props):
        object.__setattr__(self, "_log", log)
        object.__setattr__(self, "_label", label)
        object.__setattr__(self, "bl_rna", types.SimpleNamespace(properties=props))
        for key, prop in props.items():
            object.__setattr__(self, key, [0.0] * prop.array_length if prop.is_array else 0)

    def keyframe_insert(self, data_path, index=-1, frame=0.0):
        self._log.append(((self._label + "." if self._label else "") + data_path, index, frame))


class _Keyed(_Struct):
    """An object that behaves like Blender's: keys go on the owner, and a path that spans datablocks is refused."""

    def __init__(self, name):
        keys: list[tuple] = []
        super().__init__(keys, "", location=_Prop("FLOAT", length=3), rotation_euler=_Prop("FLOAT", length=3),
                         scale=_Prop("FLOAT", length=3), show_wire=_Prop("BOOLEAN"))
        self.name, self.keys, self.resolved = name, keys, []
        self.light = _Struct(keys, "data", energy=_Prop("FLOAT"), type=_Prop("ENUM"), users=_Prop("INT", readonly=True),
                             color=_Prop("FLOAT", length=3), shadow=_Prop("FLOAT", animatable=False))
        self.bevel = _Struct(keys, 'modifiers["Bevel"]', width=_Prop("FLOAT"), segments=_Prop("INT"),
                             use_clamp=_Prop("BOOLEAN"))
        self.sub = self.bevel

    def keyframe_insert(self, data_path, index=-1, frame=0.0):
        if data_path.startswith("data."):       # what Blender says for a path from the object into its light
            raise RuntimeError("path spans ID blocks")
        super().keyframe_insert(data_path, index, frame)

    def path_resolve(self, path, coerce=True):  # pylint: disable=unused-argument
        self.resolved.append(path)
        found = {"data": self.light, 'modifiers["Bevel"]': self.bevel}
        if path not in found:
            raise ValueError("path could not be resolved")
        return found[path]


def _result_of(code, obj):
    """(status, message) the code leaves in ``result`` (``SystemExit`` is how it stops)."""
    fake, *_rest = _bpy_with([obj])
    holder: dict = {}
    scope: dict = {"__builtins__": __builtins__}
    saved = sys.modules.get("bpy")
    sys.modules["bpy"] = fake
    try:
        try:
            exec(compile(code, "<tool>", "exec"), scope)  # pylint: disable=exec-used
        except SystemExit:
            pass
    finally:
        if saved is None:
            sys.modules.pop("bpy", None)
        else:
            sys.modules["bpy"] = saved
    holder.update(scope["result"])
    return holder["status"], holder.get("message", "")


def _bpy_with(objects=(), materials=()):
    obj_pool, mat_pool = _Pool(objects), _Pool(materials)
    scene = types.SimpleNamespace(frame_set=lambda f: None, frames=[])
    scene.frame_set = lambda f: scene.frames.append(f)
    fake = types.ModuleType("bpy")
    fake.data = types.SimpleNamespace(objects=obj_pool, materials=mat_pool)  # type: ignore[attr-defined]
    fake.context = types.SimpleNamespace(scene=scene, view_layer=_Anything(), collection=_Anything())  # type: ignore[attr-defined]
    fake.ops = _Anything()  # type: ignore[attr-defined]
    return fake, obj_pool, mat_pool, scene


class _ToolCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mcp, cls.mods = _server()

    def call(self, name, args, answer=None):
        """(answer of the tool, code sent or None)."""
        sent: list[str] = []

        def record(code):
            sent.append(code)
            return answer if answer is not None else {"status": "ok", "result": {}}

        with _Fake(self.mods, record):
            out = asyncio.run(self.mcp.call_tool(name, args))
        return out[1], (sent[0] if sent else None)


class SetupPbrMaterial(_ToolCase):
    def test_a_name_with_quotes_makes_the_material(self):
        for name in ("Bob's Gold", "Bob's \"Gold\"", "back\\slash", "{x}", "line\nbreak"):
            with self.subTest(name=name):
                _answer, code = self.call("setup_pbr_material", {"material_name": name})
                fake, _objs, mats, _scene = _bpy_with()
                # ``bpy.data.materials.new`` hands out an object with a node tree the code can fill.
                tree = types.SimpleNamespace(nodes=_Anything(), links=_Anything())
                mats.new = lambda name, **_kw: (mats.created.append(name), types.SimpleNamespace(node_tree=tree, name=name))[1]
                scope = _exec_with_bpy(code, fake)
                self.assertEqual(mats.created, [name])
                self.assertEqual(scope["result"]["material_name"], name)
                self.assertIn(name, scope["result"]["message"])

    def test_the_answer_names_the_material_blender_made(self):
        _answer, code = self.call("setup_pbr_material", {"material_name": "Bob's Gold"})
        fake, _objs, mats, _scene = _bpy_with()
        tree = types.SimpleNamespace(nodes=_Anything(), links=_Anything())
        mats.new = lambda name, **_kw: types.SimpleNamespace(node_tree=tree, name=name + ".001")    # one existed
        result = _exec_with_bpy(code, fake)["result"]
        self.assertEqual(result["material_name"], "Bob's Gold.001")
        self.assertIn("Bob's Gold.001", result["message"])

    def test_a_resolution_that_is_not_one_is_refused_before_any_download(self):
        answer, code = self.call("setup_pbr_material", {"use_polyhaven_textures": True,
                                                         "polyhaven_asset_id": "rock_01", "polyhaven_resolution": "../x"})
        self.assertIsNone(code)
        self.assertEqual(answer["status"], "error")
        self.assertIn("polyhaven_resolution", answer["message"])

    def test_a_crafted_name_is_text_not_code(self):
        crafted = "x'); import os; os.system('calc'); ('"
        _answer, code = self.call("setup_pbr_material", {"material_name": crafted})
        _answer, plain = self.call("setup_pbr_material", {"material_name": HARMLESS})
        _assert_only_text(self, code, plain, "setup_pbr_material")

    def test_a_bad_colour_is_a_clear_error_and_nothing_is_sent(self):
        for bad in ("red", "1, 2", "a, b, c", "nan, 0, 0", "0.1, 0.2, 0.3, 0.4, 0.5", "__import__('os')", ""):
            with self.subTest(colour=bad):
                answer, code = self.call("setup_pbr_material", {"base_color": bad})
                self.assertIsNone(code)
                self.assertEqual(answer["status"], "error")
                self.assertIn("base_color must be three or four numbers", answer["message"])
                self.assertNotIn("could not convert", answer["message"])

    def test_colour_forms_models_send_still_work(self):
        self.assertEqual(code_literals.parse_rgba("c", "0.8, 0.8, 0.8, 1.0"), [0.8, 0.8, 0.8, 1.0])
        self.assertEqual(code_literals.parse_rgba("c", "[0.1 0.2 0.3]"), [0.1, 0.2, 0.3, 1.0])

    def test_numbers_that_are_not_numbers_are_refused(self):
        for args in ({"metallic": float("nan")}, {"roughness": float("inf")}):
            answer, code = self.call("setup_pbr_material", args)
            self.assertIsNone(code)
            self.assertEqual(answer["status"], "error")

    def test_texture_paths_are_literals(self):
        from blmcp.tools_helpers.polyhaven_pbr import build_pbr_material_code
        folder = "C:\\Users\\O'Brien\\.cache\\bfa_coworker\\polyhaven\\rock\\diff.jpg"
        code = build_pbr_material_code("M", {"diffuse": Path(folder), "normal": Path(folder), "roughness": Path(folder),
                                              "ao": Path(folder), "displacement": Path(folder)})
        plain = build_pbr_material_code("M", {"diffuse": Path("C:/a/d.jpg"), "normal": Path("C:/a/n.jpg"),
                                               "roughness": Path("C:/a/r.jpg"), "ao": Path("C:/a/a.jpg"),
                                               "displacement": Path("C:/a/x.jpg")})
        _assert_only_text(self, code, plain, "build_pbr_material_code")
        self.assertIn(repr(str(Path(folder))), code)

    def test_a_polyhaven_id_that_is_a_path_is_refused_before_any_download(self):
        answer, code = self.call("setup_pbr_material", {"use_polyhaven_textures": True,
                                                         "polyhaven_asset_id": "../../x"})
        self.assertIsNone(code)
        self.assertEqual(answer["status"], "error")


class BatchKeyframeInsert(_ToolCase):
    @staticmethod
    def _keys(*objects):
        return json.dumps({"objects": list(objects)})

    def test_a_name_with_an_apostrophe_gets_its_keys(self):
        for name in ("Bob's Cube", "Bob's \"Cube\"", "back\\slash", "{x}", "two\nlines"):
            with self.subTest(name=name):
                _answer, code = self.call("batch_keyframe_insert", {"keyframes_json": self._keys(
                    {"name": name, "frames": [{"frame": 1, "location": [0, 0, 0]},
                                              {"frame": 10, "location": [1, 2, 3], "scale": [2, 2, 2],
                                               "rotation": [0, 0, 1.5]}]})})
                obj = _Keyed(name)
                fake, _objs, _mats, scene = _bpy_with([obj])
                scope = _exec_with_bpy(code, fake)
                self.assertEqual(scope["result"]["keyframed"], [name])
                self.assertEqual(scene.frames, [1, 10])
                self.assertEqual(sorted({k[0] for k in obj.keys}), ["location", "rotation_euler", "scale"])
                self.assertEqual(obj.location, (1, 2, 3))

    def test_a_missing_object_is_named_safely(self):
        _answer, code = self.call("batch_keyframe_insert", {"keyframes_json": self._keys(
            {"name": "Bob's Cube", "frames": [{"frame": 1}]})})
        fake, *_rest = _bpy_with()
        scope = {}
        try:
            scope = _exec_with_bpy(code, fake)
        except SystemExit:
            pass
        self.assertIn("Bob's Cube", code)
        compile(code, "<tool>", "exec")
        self.assertEqual(scope.get("result", {}).get("status", "error"), "error")

    def test_a_crafted_name_is_text_not_code(self):
        crafted = "x'); import os; os.system('calc'); ('"
        frames = [{"frame": 1, "location": [0, 0, 0], "data_paths": [{"path": "data.energy", "value": 5}]}]
        _a, code = self.call("batch_keyframe_insert", {"keyframes_json": self._keys({"name": crafted, "frames": frames})})
        _a, plain = self.call("batch_keyframe_insert", {"keyframes_json": self._keys({"name": HARMLESS, "frames": frames})})
        _assert_only_text(self, code, plain, "batch_keyframe_insert name")

    def test_a_data_path_is_passed_as_a_string_never_joined_into_code(self):
        obj = _Keyed("Cube")
        frames = [{"frame": 4, "data_paths": [
            {"path": "location[1]", "value": 2.5},
            {"path": "data.energy", "value": 900},
            {"path": 'modifiers["Bevel"].width', "value": 0.25},
            {"path": 'modifiers["Bevel"].segments', "value": 3},
            {"path": 'modifiers["Bevel"].use_clamp', "value": True},
            {"path": "data.color[2]", "value": 0.5},
        ]}]
        _a, code = self.call("batch_keyframe_insert", {"keyframes_json": self._keys({"name": "Cube", "frames": frames})})
        fake, *_rest = _bpy_with([obj])
        scope = _exec_with_bpy(code, fake)
        self.assertEqual(scope["result"]["status"], "ok")
        # the keys go on the light and the modifier themselves: the object refuses a path across datablocks
        self.assertEqual(obj.keys, [("location", 1, 4), ("data.energy", -1, 4), ('modifiers["Bevel"].width', -1, 4),
                                    ('modifiers["Bevel"].segments', -1, 4), ('modifiers["Bevel"].use_clamp', -1, 4),
                                    ("data.color", 2, 4)])
        self.assertEqual((obj.location[1], obj.light.energy, obj.bevel.width), (2.5, 900.0, 0.25))
        self.assertEqual((obj.bevel.segments, obj.bevel.use_clamp, obj.light.color[2]), (3, True, 0.5))
        self.assertNotIn("obj.data", code)                      # no ``obj.<path>`` pasted into code
        self.assertNotIn("obj.modifiers", code)

    def test_a_property_that_cannot_be_keyed_is_refused_and_nothing_is_written(self):
        for path, value, words in (("data.users", 1, "read-only"), ("data.type", 1, "not a number"),
                                   ("data.shadow", 1, "cannot be animated"), ("data.nothing", 1, "not a property"),
                                   ("data.color", 1, "has 3 values"), ("data.color[7]", 1, "has 3 values"),
                                   ("data.energy[0]", 1, "single value"), ('modifiers["Bevel"].segments', 1.5, "whole number"),
                                   ("nothing.energy", 1, "cannot find")):
            with self.subTest(path=path):
                obj = _Keyed("Cube")
                frames = [{"frame": 1, "location": [1, 2, 3], "data_paths": [
                    {"path": "show_wire", "value": True}, {"path": path, "value": value}]}]
                _a, code = self.call("batch_keyframe_insert", {"keyframes_json": self._keys({"name": "Cube", "frames": frames})})
                fake, *_rest = _bpy_with([obj])
                try:
                    _exec_with_bpy(code, fake)
                except SystemExit:
                    pass
                self.assertEqual(obj.keys, [])
                self.assertEqual(list(obj.location), [0.0, 0.0, 0.0])
                self.assertEqual(obj.show_wire, 0)
                answer = _result_of(code, _Keyed("Cube"))
                self.assertEqual(answer[0], "error")
                self.assertIn(words, answer[1])
                self.assertIn("Nothing was changed", answer[1])

    def test_a_path_that_is_not_a_property_path_is_refused_with_a_message(self):
        for bad in ("location; import os; os.system('calc')", "location\nimport os",
                    "x = __import__('os')", "location, scale", "data.energy()", "a b", "", "location[0].real()",
                    "[1]", "modifiers[\"x\"]", "a['b']", "..", "a.", ".a", "a[-1]", 'a["b\\"c"].d'):
            with self.subTest(path=bad):
                frames = [{"frame": 1, "data_paths": [{"path": bad, "value": 1}]}]
                answer, code = self.call("batch_keyframe_insert", {"keyframes_json": self._keys(
                    {"name": "Cube", "frames": frames})})
                self.assertIsNone(code, bad)
                self.assertEqual(answer["status"], "error")
                self.assertIn("property path", answer["message"])

    def test_values_that_are_not_numbers_are_refused(self):
        for key, value in (("location", [0, 0]), ("location", "0,0,0"), ("rotation", [0, 0, float("nan")]),
                           ("scale", [0, "1", 0]), ("frame", "1; import os"), ("frame", 1.5), ("frame", None)):
            with self.subTest(key=key, value=value):
                frame = {"frame": 1}
                frame[key] = value
                body = '{"objects": [{"name": "Cube", "frames": [' + json.dumps(frame).replace("NaN", "NaN") + "]}]}"
                answer, code = self.call("batch_keyframe_insert", {"keyframes_json": body})
                self.assertIsNone(code)
                self.assertEqual(answer["status"], "error")

    def test_a_huge_number_in_the_json_is_an_error_answer(self):
        for body in ('{"objects": [{"name": "C", "frames": [{"frame": ' + "9" * 5000 + '}]}]}', "[" * 100000):
            answer, code = self.call("batch_keyframe_insert", {"keyframes_json": body})
            self.assertIsNone(code)
            self.assertEqual(answer["status"], "error")
            self.assertTrue(answer["message"])

    def test_wrong_shapes_are_clear_errors(self):
        for body in ("[]", '{"objects": "Cube"}', '{"objects": ["Cube"]}', '{"objects": [{"name": 5}]}',
                     '{"objects": [{"name": "C", "frames": [3]}]}',
                     '{"objects": [{"name": "C", "frames": [{"data_paths": ["location"]}]}]}'):
            with self.subTest(body=body):
                answer, code = self.call("batch_keyframe_insert", {"keyframes_json": body})
                self.assertIsNone(code)
                self.assertEqual(answer["status"], "error")
                self.assertTrue(answer["message"])


class DownloadPolyhavenAssetCode(_ToolCase):
    HOME = "C:\\Users\\O'Brien\\.cache\\bfa_coworker\\polyhaven\\hdris\\studio\\1k\\studio_1k.hdr"

    def _dl(self):
        return __import__("blmcp.tools.download_polyhaven_asset", fromlist=["x"])

    def test_hdri_path_with_an_apostrophe_compiles_and_loads_that_path(self):
        code = self._dl()._import_hdri_code(self.HOME)
        compile(code, "<hdri>", "exec")
        loaded: list[str] = []
        images = types.SimpleNamespace(load=lambda path, **_kw: loaded.append(path))
        fake, *_rest = _bpy_with()
        fake.data.images = images  # type: ignore[attr-defined]
        worlds = _Pool()
        worlds.new = lambda name: types.SimpleNamespace(
            name=name, node_tree=types.SimpleNamespace(nodes=_Anything(), links=_Anything()), users=1)
        fake.data.worlds = worlds  # type: ignore[attr-defined]
        fake.context.scene.world = None  # type: ignore[attr-defined]
        fake.context.scene.name = "Scene"  # type: ignore[attr-defined]
        _exec_with_bpy(code, fake)
        self.assertEqual(loaded, [self.HOME])

    def test_hdri_and_model_paths_are_text_not_code(self):
        crafted = "C:\\x'); import os; os.system('calc'); ('\\a.hdr"
        _assert_only_text(self, self._dl()._import_hdri_code(crafted), self._dl()._import_hdri_code("C:\\a\\a.hdr"), "hdri")
        for ext in (".gltf", ".glb", ".fbx", ".obj"):
            with self.subTest(ext=ext):
                code = self._dl()._import_model_code("C:\\Users\\O'Brien\\m" + ext)
                compile(code, "<model>", "exec")
                _assert_only_text(self, self._dl()._import_model_code(crafted.replace(".hdr", ext)),
                                  self._dl()._import_model_code("C:\\a\\a" + ext), "model" + ext)

    def test_unsupported_format_name_is_text(self):
        code = self._dl()._import_model_code("C:\\a\\b.x'); import os; os.system('calc'); ('")
        compile(code, "<model>", "exec")
        scope = _exec_with_bpy(code, _bpy_with()[0])
        self.assertEqual(scope["result"]["status"], "error")
        self.assertIn("Unsupported format", scope["result"]["message"])

    def test_blend_import_path_and_id_are_literals(self):
        from blmcp.tools_helpers.polyhaven_pbr import build_blend_import_code
        code = build_blend_import_code("C:\\Users\\O'Brien\\a.blend", "rock'; import os; ('")
        plain = build_blend_import_code("C:\\a\\a.blend", "rock")
        _assert_only_text(self, code, plain, "blend import")

    def test_an_asset_id_that_is_a_path_is_refused_before_any_network_call(self):
        mod = self._dl()
        for bad in ("../../etc", "a/b", "a\\b", "x'); import os; ('", "", ".."):
            with self.subTest(asset_id=bad):
                answer, code = self.call("download_polyhaven_asset", {"asset_id": bad})
                self.assertIsNone(code)
                self.assertIn("Invalid asset_id", answer["result"] if isinstance(answer, dict) and "result" in answer
                              else str(answer))
        self.assertTrue(mod.is_plain_asset_id("concrete_floor_01"))


class ExecuteBlenderPlan(_ToolCase):
    def test_a_step_that_is_not_an_object_is_a_clear_error(self):
        for steps in (["create_cube"], [5], [None], [[1]], [{"template": "create_cube"}, "oops"]):
            with self.subTest(steps=steps):
                answer, code = self.call("execute_blender_plan", {"steps": steps})
                self.assertIsNone(code)
                self.assertEqual(answer["status"], "error")
                self.assertIn("must be an object", answer["message"])
                self.assertIn("Step", answer["message"])

    def test_the_step_number_is_named(self):
        answer, _code = self.call("execute_blender_plan", {"steps": [{"template": "create_cube"}, "oops"]})
        self.assertTrue(answer["message"].startswith("Step 2 "), answer["message"])

    def test_code_that_is_not_text_and_bad_parameters_are_errors(self):
        for steps in ([{"code": 5}], [{"template": "create_cube", "params": {"x": "0); import os; os.system('calc"}}],
                      [{"template": "create_cube", "params": {"size": float("nan")}}],
                      [{"template": "create_cube", "params": {"size": [1]}}],
                      [{"template": "create_cube", "params": "size=2"}]):
            with self.subTest(steps=steps):
                answer, code = self.call("execute_blender_plan", {"steps": steps})
                self.assertIsNone(code)
                self.assertEqual(answer["status"], "error")

    def test_a_name_with_quotes_and_crafted_text_stay_inside_the_string(self):
        crafted = "x\"; import os; os.system('calc'); \""
        for name in ("Bob's Cube", 'Say "hi"', "back\\slash", "two\nlines", crafted):
            with self.subTest(name=name):
                steps = [{"template": "create_cube", "params": {"name": name}},
                         {"template": "add_material", "params": {"mat_name": name}},
                         {"template": "create_torus", "params": {"name": name}},
                         {"template": "setup_camera", "params": {"name": name}},
                         {"template": "set_render_engine", "params": {"engine": name}}]
                _a, code = self.call("execute_blender_plan", {"steps": steps})
                plain = self.call("execute_blender_plan", {"steps": [
                    {**s, "params": {k: HARMLESS for k in s["params"]}} for s in steps]})[1]
                _assert_only_text(self, code, plain, "plan " + repr(name))
                names = []
                fake, _o, mats, _s = _bpy_with()
                fake.ops = _Anything()
                fake.context = _Anything()
                mats.new = lambda name, **_kw: (names.append(name), _Anything())[1]
                _exec_with_bpy(code, fake)
                self.assertEqual(names, [name])

    def test_numbers_given_as_text_are_read_and_plain_plans_are_unchanged(self):
        _a, code = self.call("execute_blender_plan", {"steps": [
            {"template": "create_cube", "params": {"size": "2.5", "x": 3, "name": "Cube"}}]})
        self.assertIn("size=2.5", code)
        self.assertIn("(3, 0, 0)", code)
        self.assertIn('obj.name = "Cube"', code)

    def test_a_lone_surrogate_and_non_ascii_names_come_back_unchanged(self):
        for name in ("\ud800", "caf\u00e9 \u540d\u524d", "\U0001F600 x", "tab\there"):
            with self.subTest(name=name):
                _a, code = self.call("execute_blender_plan", {"steps": [
                    {"template": "create_cube", "params": {"name": name}}]})
                compile(code, "<plan>", "exec")
                self.assertIn(name, [n.value for n in ast.walk(ast.parse(code)) if isinstance(n, ast.Constant)])

    def test_plain_ascii_names_are_written_as_they_were(self):
        _a, code = self.call("execute_blender_plan", {"steps": [{"template": "create_cube", "params": {"name": "My Cube_1"}}]})
        self.assertIn('obj.name = "My Cube_1"', code)

    def test_a_template_that_is_not_a_name_is_a_clear_error(self):
        for template in (["x"], {"a": 1}, 5):
            answer, code = self.call("execute_blender_plan", {"steps": [{"template": template}]})
            self.assertIsNone(code)
            self.assertEqual(answer["status"], "error")
            self.assertIn("Step 1", answer["message"])

    def test_a_plain_code_step_is_sent_as_it_is(self):
        _a, code = self.call("execute_blender_plan", {"steps": [{"code": "result = {'status': 'ok'}"}]})
        self.assertIn("result = {'status': 'ok'}", code)


class ThreePointLightingRigNothingLeft(_ToolCase):
    """#689 made the rig pass its target as a literal; nothing else of the code takes text."""

    def test_the_only_text_in_the_code_is_the_target_name(self):
        crafted = "x'); import os; os.system('calc'); ('"
        for target in (crafted, "Bob's \"Cube\"", "{x}\\"):
            _a, code = self.call("three_point_lighting_rig", {"target_object": target})
            _a, plain = self.call("three_point_lighting_rig", {"target_object": HARMLESS})
            _assert_only_text(self, code, plain, "three_point_lighting_rig")
        for color in ("1, 0.9, 0.8); import os; os.system('calc'", "__import__('os')"):
            answer, code = self.call("three_point_lighting_rig", {"key_color": color})
            self.assertIsNone(code)
            self.assertEqual(answer["status"], "error")


class CodeLiteralHelpers(unittest.TestCase):
    def test_property_paths(self):
        split = code_literals.split_property_path
        self.assertEqual(split("location"), ("", "location", None))
        self.assertEqual(split("location[2]"), ("", "location", 2))
        self.assertEqual(split("data.energy"), ("data", "energy", None))
        self.assertEqual(split('modifiers["Bevel"].width'), ('modifiers["Bevel"]', "width", None))
        self.assertEqual(split("a.b.c[0]"), ("a.b", "c", 0))
        for bad in ("a()", "a;b", "a b", "a.b()", "a.__class__ + 1", "-a", "a..b", "a[x]", "a[1][2]b", 5, None):
            with self.subTest(path=bad):
                with self.assertRaises(ValueError):
                    split(bad)

    def test_a_trailing_new_line_is_not_accepted(self):
        self.assertFalse(code_literals.is_plain_asset_id("abc\n"))
        self.assertFalse(code_literals.is_plain_asset_id("abc "))
        with self.assertRaises(ValueError):
            code_literals.split_property_path("location\n")
        with self.assertRaises(ValueError):
            code_literals.split_property_path("location[0]\n")
        with self.assertRaises(ValueError):
            code_literals.split_property_path("location[\u0661]")     # an Arabic-Indic digit

    def test_asset_ids(self):
        for good in ("concrete_floor_01", "brick_wall_001", "sunset_meadow", "studio_small_09", "a-b_c9"):
            self.assertTrue(code_literals.is_plain_asset_id(good), good)
        for bad in ("", "Concrete", "a.b", "..", "a/b", "a\b", "_a", "-a", "a" * 65, "a'b", None, 5):
            self.assertFalse(code_literals.is_plain_asset_id(bad), repr(bad))

    def test_numbers(self):
        self.assertEqual(code_literals.number_literal("v", 3), "3")
        self.assertEqual(code_literals.number_literal("v", 0.5), "0.5")
        self.assertEqual(code_literals.int_literal("f", 3.0), "3")
        for bad in (float("nan"), float("inf"), "1", None, [1]):
            with self.assertRaises(ValueError):
                code_literals.number_literal("v", bad)
        for bad in (1.5, "1", True, float("nan")):
            with self.assertRaises(ValueError):
                code_literals.int_literal("f", bad)


if __name__ == "__main__":
    unittest.main()
