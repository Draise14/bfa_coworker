# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The asset fallback of ``search_assets`` and ``get_asset_tags`` on a library with no index (#706), with a stand-in
``bpy`` that behaves like Blender where it matters: inside a ``libraries.load`` block ``data_to.<kind>[0]`` is the
NAME; after the block it is the datablock; an asset already linked into the file appends as a copy with no asset
data; the asset's description is ``asset_data.description`` (a material has no ``.description``).

Run with::

    python -m unittest tests.test_asset_fallback_706 -v
"""

__all__ = ()

import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_asset_tools as _base  # noqa: E402

_KINDS = {
    "MATERIAL": "materials", "NODETREE": "node_groups", "OBJECT": "objects",
    "WORLD": "worlds", "COLLECTION": "collections", "ACTION": "actions",
}


class _Tag:
    def __init__(self, name):
        self.name = name


class _Asset:
    def __init__(self, tags, description):
        self.tags = [_Tag(t) for t in tags]
        self.description = description
        self.catalog_id = "00000000-0000-0000-0000-000000000000"


class _Block:
    """A datablock; no ``description`` of its own (like a material), only ``asset_data``."""

    def __init__(self, name, kind, asset_data, linked=False):
        self.name, self.kind, self.asset_data, self.linked = name, kind, asset_data, linked
        self.type = "SHADER"
        self.nodes = []
        self.objects = []
        self.children = []
        self.use_nodes = False
        self.node_tree = None
        self.interface = types.SimpleNamespace(items_tree=[])
        self.frame_range = (1.0, 2.0)
        self.layers = []

    def as_pointer(self):
        return id(self)


class _Data:
    def __init__(self, library_assets):
        self.blocks = []                    # what the open file holds
        self.library_assets = library_assets  # (path, kind, name) -> _Asset
        self.libraries = self
        self.removed_calls = 0

    # bpy.data.user_map / batch_remove, as the guard uses them
    def user_map(self):
        return {b: set() for b in self.blocks}

    def batch_remove(self, ids):
        self.removed_calls += 1
        self.blocks = [b for b in self.blocks if b not in list(ids)]

    def names(self):
        return sorted((b.kind, b.name, b.linked) for b in self.blocks)

    def load(self, path, link=False, **_kw):
        return _Load(self, path, link)


class _To:
    def __init__(self, data, path, link):
        object.__setattr__(self, "_s", (data, path, link, {}, [False]))

    def __setattr__(self, kind, names):
        self._s[3][kind] = list(names)

    def __getattr__(self, kind):
        data, path, link, req, done = self._s
        names = req.get(kind, [])
        if not done[0]:
            return list(names)              # inside the block: still the names
        out = []
        for name in names:
            asset = data.library_assets.get((path, kind, name))
            if asset is None and (path, kind, name) not in data.library_assets:
                out.append(None)
                continue
            existing = [b for b in data.blocks if b.linked and b.name == name and b.kind == kind]
            if link and existing:
                out.append(existing[0])      # already linked: the same datablock, nothing new
                continue
            block = _Block(name, kind, None if existing else asset, linked=link)
            data.blocks.append(block)
            out.append(block)
        return out


class _Load:
    def __init__(self, data, path, link):
        self.data, self.path = data, path
        self.to = _To(data, path, link)
        names = {k: [n for (p, kk, n) in data.library_assets if p == path and kk == k] for k in _KINDS.values()}
        self.src = types.SimpleNamespace(**names)

    def __enter__(self):
        return self.src, self.to

    def __exit__(self, *_a):
        self.to._s[4][0] = True
        return False


def _install(test, plan=False, mode_present=True):
    data = _Data({})
    props = types.SimpleNamespace(chat_mode="PLAN" if plan else "AGENT")
    wm = types.SimpleNamespace(bfacw_chat_props=props) if mode_present else types.SimpleNamespace()
    bpy = types.ModuleType("bpy")
    bpy.data = data
    bpy.context = types.SimpleNamespace(
        preferences=types.SimpleNamespace(filepaths=types.SimpleNamespace(asset_libraries=[])),
        window_manager=wm,
    )
    bpy.app = types.SimpleNamespace(binary_path="")
    bpy.utils = types.SimpleNamespace(cache_path=lambda user=False: test.cache)
    old = sys.modules.get("bpy")
    sys.modules["bpy"] = bpy
    test.addCleanup(lambda: sys.modules.__setitem__("bpy", old) if old is not None else sys.modules.pop("bpy", None))
    test.bpy, test.data = bpy, data
    return bpy


_ASSETS = [
    ("MATERIAL", "Shiny", ["metal"], "polished steel look"),
    ("NODETREE", "Wobble", ["deform"], "wobbles the mesh"),
    ("OBJECT", "Crate", ["furniture"], "a wooden crate"),
    ("COLLECTION", "Props_Set", ["set"], "set of props"),
    ("WORLD", "Dusk", ["sky"], "evening sky"),
    ("ACTION", "Walk", ["loop"], "a walk cycle"),
]


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cache = os.path.join(self._tmp.name, "cache")
        os.makedirs(self.cache)
        self.lib_dir = os.path.join(self._tmp.name, "lib")
        os.makedirs(self.lib_dir)
        self.blend = os.path.join(self.lib_dir, "assets.blend")
        with open(self.blend, "w", encoding="utf-8") as fh:
            fh.write("stub")
        os.environ["BFACW_ASSET_INDEX_DIR"] = os.path.join(self._tmp.name, "index")
        self.addCleanup(os.environ.pop, "BFACW_ASSET_INDEX_DIR", None)

    def library(self, plan=False, **kw):
        bpy = _install(self, plan=plan, **kw)
        for typ, name, tags, desc in _ASSETS:
            bpy.data.library_assets[(self.blend, _KINDS[typ], name)] = _Asset(tags, desc)
        bpy.context.preferences.filepaths.asset_libraries.append(
            types.SimpleNamespace(name="Lib", path=self.lib_dir))
        return bpy

    def call(self, name, **params):
        return _base._call(name, **params)


class TestSearchFallback(_Base):
    def test_tag_and_description_found_for_every_type(self):
        for typ, name, tags, desc in _ASSETS:
            self.library()
            by_tag = self.call("search_assets", query=tags[0])
            self.assertEqual([(m["name"], m["type"]) for m in by_tag["matches"]], [(name, typ)], typ)
            word = desc.split()[-1]
            by_desc = self.call("search_assets", query=word)
            self.assertIn((name, typ), [(m["name"], m["type"]) for m in by_desc["matches"]], typ)

    def test_a_tag_search_returns_the_right_asset_only(self):
        self.library()
        result = self.call("search_assets", query="metal")
        self.assertEqual(result["total_found"], 1)
        self.assertEqual(result["matches"][0]["name"], "Shiny")
        self.assertEqual(self.call("search_assets", query="metal", asset_type="OBJECT")["total_found"], 0)

    def test_nothing_is_left_in_the_open_file(self):
        bpy = self.library()
        user = _Block("Mine", "materials", None)
        bpy.data.blocks.append(user)
        for query in ("metal", "deform", "prop", "set", "sky", "loop", "crate", "zzz"):
            self.call("search_assets", query=query)
        self.assertEqual(bpy.data.blocks, [user])

    def test_an_asset_already_linked_still_matches_and_stays(self):
        bpy = self.library()
        bpy.data.blocks.append(_Block("Shiny", "materials", bpy.data.library_assets[(self.blend, "materials", "Shiny")], linked=True))
        before = bpy.data.names()
        result = self.call("search_assets", query="steel")
        self.assertEqual([m["name"] for m in result["matches"]], ["Shiny"])
        self.assertEqual(bpy.data.names(), before)


class TestAssetTagsFallback(_Base):
    def test_real_tags_and_description_for_every_type(self):
        for typ, name, tags, desc in _ASSETS:
            bpy = self.library()
            result = self.call("get_asset_tags", library_name="Lib", asset_name=name, asset_type=typ)
            self.assertEqual(result["status"], "ok", (typ, result))
            self.assertEqual(result["tags"], tags, typ)
            self.assertEqual(result["description"], desc, typ)
            self.assertEqual(bpy.data.blocks, [], typ)

    def test_auto_detected_type_has_the_description(self):
        self.library()
        result = self.call("get_asset_tags", library_name="Lib", asset_name="Shiny")
        self.assertEqual((result["asset_type"], result["tags"], result["description"]),
                         ("MATERIAL", ["metal"], "polished steel look"))

    def test_an_asset_already_linked_gives_its_real_tags_and_description(self):
        for typ, name, tags, desc in _ASSETS:
            bpy = self.library()
            kind = _KINDS[typ]
            bpy.data.blocks.append(_Block(name, kind, bpy.data.library_assets[(self.blend, kind, name)], linked=True))
            before = bpy.data.names()
            result = self.call("get_asset_tags", library_name="Lib", asset_name=name, asset_type=typ)
            self.assertEqual((result["tags"], result["description"]), (tags, desc), typ)
            self.assertEqual(bpy.data.names(), before, typ)


class TestPlanMode(_Base):
    def _shared(self):
        return _base._load_toolcode("search_assets")

    def test_plan_mode_does_not_start_the_build(self):
        bpy = self.library(plan=True)
        mod = self._shared()
        calls = []
        mod.subprocess = types.SimpleNamespace(Popen=lambda *a, **k: calls.append(a), DEVNULL=None)
        bpy.app.binary_path = sys.executable
        result = mod.main(mod.Params(query="metal"))
        self.assertEqual(calls, [])
        self.assertEqual([m["name"] for m in result["matches"]] if isinstance(result, dict)
                         else [m["name"] for m in result.matches], ["Shiny"])    # answered from the fallback
        started, why = mod._blmcp_trigger_index_build(self.lib_dir, bpy)
        self.assertFalse(started)
        self.assertIn("Plan mode", why)
        self.assertEqual(os.listdir(self.cache), [])
        self.assertFalse(os.path.exists(os.environ["BFACW_ASSET_INDEX_DIR"]) and os.listdir(os.environ["BFACW_ASSET_INDEX_DIR"]))

    def test_outside_plan_mode_the_build_starts(self):
        bpy = self.library(plan=False)
        mod = self._shared()
        calls = []
        mod.subprocess = types.SimpleNamespace(
            Popen=lambda *a, **k: calls.append(a), DEVNULL=None, CREATE_NO_WINDOW=0)
        bpy.app.binary_path = sys.executable
        mod.main(mod.Params(query="metal"))
        self.assertEqual(len(calls), 1)

    def test_a_missing_mode_is_not_plan(self):
        bpy = self.library(mode_present=False)
        self.assertFalse(self._shared()._blmcp_plan_mode(bpy))

    def test_list_asset_catalogs_does_not_build_in_plan_mode_either(self):
        bpy = self.library(plan=True)
        mod = _base._load_toolcode("list_asset_catalogs")
        calls = []
        mod.subprocess = types.SimpleNamespace(Popen=lambda *a, **k: calls.append(a), DEVNULL=None)
        bpy.app.binary_path = sys.executable
        mod.main(mod.Params())
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
