# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The guard that removes what an asset fallback appends (#702), with a fake ``bpy.data``.

Run with::

    python -m unittest tests.test_remove_appended_702 -v
"""

__all__ = ()

import os
import types
import unittest

_TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "mcp", "blmcp", "tools")


def _shared():
    path = os.path.join(_TOOLS, "_asset_index_shared.py")
    with open(path, "r", encoding="utf-8") as fh:
        source = fh.read()
    module = types.ModuleType("shared702")
    exec(compile(source, path, "exec"), module.__dict__)
    return module


class _ID:
    def __init__(self, name):
        self.name = name

    def as_pointer(self):
        return id(self)


class _Data:
    def __init__(self, names, fail_batch=False, fail_user_map=False, fail_single=()):
        self.ids = [_ID(n) for n in names]
        self.batch_calls = []
        self.fail_batch, self.fail_user_map, self.fail_single = fail_batch, fail_user_map, fail_single

    def user_map(self):
        if self.fail_user_map:
            raise RuntimeError("no user map")
        return {i: set() for i in self.ids}

    def batch_remove(self, ids):
        ids = list(ids)
        self.batch_calls.append([i.name for i in ids])
        if self.fail_batch and len(ids) != 1:
            raise RuntimeError("batch refused")
        if any(i.name in self.fail_single for i in ids):
            raise RuntimeError("one refused")
        self.ids = [i for i in self.ids if i not in ids]

    def append(self, name):
        self.ids.append(_ID(name))

    def names(self):
        return sorted(i.name for i in self.ids)


def _bpy(data):
    return types.SimpleNamespace(data=data)


class TestRemoveAppended(unittest.TestCase):
    def setUp(self):
        self.guard = _shared()._blmcp_remove_appended

    def test_only_the_new_ids_go(self):
        data = _Data(["mine", "mine2"])
        with self.guard(_bpy(data)):
            data.append("asset")
            data.append("asset_mesh")
        self.assertEqual(data.names(), ["mine", "mine2"])
        self.assertEqual(len(data.batch_calls), 1)

    def test_nothing_new_nothing_removed(self):
        data = _Data(["mine"])
        with self.guard(_bpy(data)):
            pass
        self.assertEqual(data.batch_calls, [])
        self.assertEqual(data.names(), ["mine"])

    def test_cleanup_runs_on_an_exception_and_it_still_propagates(self):
        data = _Data(["mine"])
        with self.assertRaises(ValueError):
            with self.guard(_bpy(data)):
                data.append("asset")
                raise ValueError("boom")
        self.assertEqual(data.names(), ["mine"])

    def test_cleanup_runs_on_return(self):
        data = _Data(["mine"])

        def work():
            with self.guard(_bpy(data)):
                data.append("asset")
                return "tags"
        self.assertEqual(work(), "tags")
        self.assertEqual(data.names(), ["mine"])

    def test_the_one_by_one_fallback(self):
        data = _Data(["mine"], fail_batch=True)
        with self.guard(_bpy(data)):
            data.append("a")
            data.append("b")
        self.assertEqual(data.names(), ["mine"])
        self.assertEqual(data.batch_calls, [["a", "b"], ["a"], ["b"]])

    def test_a_block_that_cannot_go_does_not_stop_the_rest(self):
        data = _Data(["mine"], fail_batch=True, fail_single=("a",))
        with self.guard(_bpy(data)):
            data.append("a")
            data.append("b")
        self.assertEqual(data.names(), ["a", "mine"])

    def test_it_never_raises(self):
        data = _Data(["mine"], fail_user_map=True)
        with self.guard(_bpy(data)):
            data.append("asset")
        self.assertEqual(data.names(), ["asset", "mine"])        # no snapshot: nothing is removed
        broken = types.SimpleNamespace(data=types.SimpleNamespace(user_map=lambda: {_ID("x"): set()}))
        with self.guard(broken):                                    # no batch_remove at all
            pass

    def test_the_fallbacks_use_it(self):
        for name in ("get_asset_tags_toolcode.py", "search_assets_toolcode.py"):
            with open(os.path.join(_TOOLS, name), "r", encoding="utf-8") as fh:
                self.assertIn("_blmcp_remove_appended(", fh.read(), name)


if __name__ == "__main__":
    unittest.main()
