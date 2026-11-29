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

    def __init__(self, name, kind, asset_data, linked=False, library=None, own_description=None):
        self.name, self.kind, self.asset_data, self.linked = name, kind, asset_data, linked
        self.library = library
        if own_description is not None:
            self.description = own_description        # a node group has one of its own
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


class _Libs:
    def __init__(self, data):
        self.data = data

    def __iter__(self):
        return iter(self.data.linked_libs)

    def load(self, path, link=False, assets_only=False, **_kw):
        self.data.load_calls.append((path, link, assets_only))
        return _Load(self.data, path, link, assets_only)


class _Data:
    def __init__(self, library_assets):
        self.blocks = []                    # what the open file holds
        self.library_assets = library_assets  # (path, kind, name) -> _Asset
        self.linked_libs = []               # the libraries the open file links (objects with .filepath)
        self.libraries = _Libs(self)
        self.load_calls = []                # (path, link, assets_only) of every libraries.load
        self.removed_calls = 0

    def __getattr__(self, kind):
        if kind in _KINDS.values():
            return [b for b in self.__dict__["blocks"] if b.kind == kind]
        raise AttributeError(kind)

    # bpy.data.user_map / batch_remove, as the guard uses them
    def user_map(self):
        return {b: set() for b in self.blocks}

    def batch_remove(self, ids):
        self.removed_calls += 1
        self.blocks = [b for b in self.blocks if b not in list(ids)]

    def names(self):
        return sorted((b.kind, b.name, b.linked) for b in self.blocks)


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
            if (path, kind, name) not in data.library_assets:
                out.append(None)
                continue
            existing = [b for b in data.blocks if b.linked and b.name == name and b.kind == kind]
            block = _Block(name, kind, None if existing else asset, linked=link)
            data.blocks.append(block)
            out.append(block)
        return out


class _Load:
    def __init__(self, data, path, link, assets_only=False):
        self.data, self.path = data, path
        self.to = _To(data, path, link)
        names = {k: [n for (p, kk, n), a in data.library_assets.items()
                     if p == path and kk == k and (a is not None or not assets_only)] for k in _KINDS.values()}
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
    bpy.path = types.SimpleNamespace(abspath=lambda p: p)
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

    def link(self, bpy, name, kind):
        """The open file already links *name* from the library file."""
        lib = next((l for l in bpy.data.linked_libs), None)
        if lib is None:
            lib = types.SimpleNamespace(filepath=self.blend)
            bpy.data.linked_libs.append(lib)
        bpy.data.blocks.append(_Block(name, kind, bpy.data.library_assets[(self.blend, kind, name)],
                                      linked=True, library=lib))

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
        self.link(bpy, "Shiny", "materials")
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
            self.link(bpy, name, kind)
            before = bpy.data.names()
            result = self.call("get_asset_tags", library_name="Lib", asset_name=name, asset_type=typ)
            self.assertEqual((result["tags"], result["description"]), (tags, desc), typ)
            self.assertEqual(bpy.data.names(), before, typ)


class TestNotAssetsAndCost(_Base):
    def library_with_helper(self):
        bpy = self.library()
        bpy.data.library_assets[(self.blend, "node_groups", "Helper_NG")] = None     # in the file, not an asset
        return bpy

    def test_a_node_group_that_is_not_an_asset_does_not_match_by_its_own_description(self):
        self.library_with_helper()
        mod = _base._load_toolcode("search_assets")
        real = mod._blmcp_load_asset

        def with_own_description(bpy, path, attr, name):
            block, asset = real(bpy, path, attr, name)
            if block is not None:
                block.description = "secret deform helper"
            return block, asset
        mod._blmcp_load_asset = with_own_description
        names = [m["name"] for m in mod.main(mod.Params(query="deform")).matches]
        self.assertEqual(names, ["Wobble"])

    def test_matches_query_is_false_without_asset_data_after_both_loads(self):
        bpy = self.library_with_helper()
        mod = _base._load_toolcode("search_assets")
        self.assertFalse(mod._matches_query(self.blend, "Helper_NG", "NODETREE", "deform"))
        self.assertEqual(bpy.data.blocks, [])

    def test_get_asset_tags_on_a_non_asset_is_an_error(self):
        self.library_with_helper()
        result = self.call("get_asset_tags", library_name="Lib", asset_name="Helper_NG", asset_type="NODETREE")
        self.assertTrue(result["status"].startswith("error:"), result["status"])
        self.assertIn("not an asset", result["status"])
        self.assertEqual(result["tags"], [])

    def test_the_listing_is_assets_only_and_non_assets_are_never_opened(self):
        bpy = self.library_with_helper()
        self.call("search_assets", query="zzz_no_match")
        calls = bpy.data.load_calls
        self.assertEqual(calls[0][2], True)                       # the listing: assets_only
        self.assertEqual(sum(1 for c in calls if c[2]), 1)
        self.assertEqual(len(calls), 1 + len(_ASSETS))            # one load per asset, none for Helper_NG
        self.assertFalse(any(c[1] for c in calls), "no link=True load")

    def test_a_linked_asset_is_found_without_a_second_load(self):
        bpy = self.library()
        self.link(bpy, "Shiny", "materials")
        self.call("search_assets", query="steel")
        self.assertFalse(any(c[1] for c in bpy.data.load_calls))

    def test_a_huge_library_search_is_cut_short_and_says_so(self):
        self.library()
        mod = _base._load_toolcode("search_assets")
        mod._BLMCP_SEARCH_BUDGET_S = -1.0
        result = mod.main(mod.Params(query="metal"))
        self.assertTrue(result.status.startswith("ok"), result.status)
        self.assertIn("cut short", result.status)
        self.assertIn("index", result.status)
        self.assertEqual(result.matches, [])
        full = _base._load_toolcode("search_assets").main(mod.Params(query="metal"))
        self.assertEqual(full.status, "ok")


class TestIndexDescription(unittest.TestCase):
    def setUp(self):
        saved = sys.modules.get("bpy")
        sys.modules["bpy"] = types.ModuleType("bpy")
        self.addCleanup(lambda: sys.modules.__setitem__("bpy", saved) if saved else sys.modules.pop("bpy", None))
        self.shared = _base._load_toolcode("get_asset_tags")
        script = self.shared._BLMCP_INDEXER_SCRIPT.rstrip()
        self.ix = types.ModuleType("indexer")
        exec(compile(script[:-len("main()")], "<indexer>", "exec"), self.ix.__dict__)  # pylint: disable=exec-used

    def test_the_indexer_stores_the_assets_description(self):
        asset = types.SimpleNamespace(tags=[], description="shiny metal", catalog_id="")
        entry = self.ix._entry(types.SimpleNamespace(name="A", asset_data=asset), "MATERIAL", "a.blend")
        self.assertEqual(entry["description"], "shiny metal")

    def test_the_datablocks_own_description_is_the_fallback(self):
        asset = types.SimpleNamespace(tags=[], description="", catalog_id="")
        block = types.SimpleNamespace(name="A", asset_data=asset, description="own")
        self.assertEqual(self.ix._entry(block, "ACTION", "a.blend")["description"], "own")

    def test_schema_four_and_a_schema_three_cache_is_ignored(self):
        self.assertEqual(self.shared._BLMCP_INDEX_SCHEMA, 4)
        self.assertIn('"schema": 4,', self.shared._BLMCP_INDEXER_SCRIPT)
        tmp = tempfile.mkdtemp(prefix="t706_idx_")
        self.addCleanup(__import__("shutil").rmtree, tmp, True)
        os.environ["BFACW_ASSET_INDEX_DIR"] = tmp
        self.addCleanup(os.environ.pop, "BFACW_ASSET_INDEX_DIR", None)
        lib = os.path.join(tmp, "lib")
        os.makedirs(lib)
        bpy = types.SimpleNamespace(utils=types.SimpleNamespace(cache_path=lambda user=False: tmp))
        index = {"schema": 3, "library_path": os.path.normpath(lib), "built_at": 1.0, "files": {},
                 "assets": {"A": {"name": "A", "type": "MATERIAL", "description": ""}}}
        import json
        path = self.shared._blmcp_index_path(lib, bpy)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(index, fh)
        self.assertIsNone(self.shared._blmcp_index_read(lib, bpy))
        index["schema"] = 4
        index["assets"]["A"]["description"] = "shiny metal"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(index, fh)
        self.assertEqual(self.shared._blmcp_index_lookup(lib, "A", bpy)["description"], "shiny metal")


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
