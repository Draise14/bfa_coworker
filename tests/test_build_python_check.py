# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Issue #683: the build must not ship packages for the wrong Python.

* ``check_zip_tags`` -- the wheel / binary tags inside a built zip against the target
  Python, on made-up zip listings (no real build).
* ``_select_python`` -- no silent fall-back to another interpreter; one retry for the
  pip check; the explicit ``allow_other`` path.

Run with::

    python -m unittest tests.test_build_python_check -v
"""

__all__ = ()

import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location("build_addon_under_test", os.path.join(_ROOT, "build_addon.py"))
build_addon = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_addon)

PREFIX = "bfa_coworker/vendor/deps/"


def _wheel(tag: str) -> bytes:
    return "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: false\nTag: {:s}\n".format(tag).encode()


def _make_zip(tmp: str, wheels: dict, files=()) -> str:
    """wheels: {"pkg-1.0": "cp313-cp313-win_amd64"}; files: extra member names."""
    path = os.path.join(tmp, "x.zip")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("bfa_coworker/blender_manifest.toml", "id = \"bfa_coworker\"\n")
        for dist, tag in wheels.items():
            z.writestr("{:s}{:s}.dist-info/WHEEL".format(PREFIX, dist), _wheel(tag))
        for name in files:
            z.writestr(name, b"x")
    return path


class TagCheckTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name

    def check(self, wheels, files=(), target=(3, 13), plat="win32"):
        return build_addon.check_zip_tags(_make_zip(self.tmp, wheels, files), target, plat)

    def test_good_zip_passes(self):
        summary, problems = self.check(
            {"yaml-6": "cp313-cp313-win_amd64", "x-1": "py3-none-any", "o-1": "py2.py3-none-any"},
            [PREFIX + "yaml/_yaml.cp313-win_amd64.pyd", PREFIX + "pywin32_system32/pythoncom313.dll"])
        self.assertEqual(problems, [])
        self.assertEqual(summary["cp313-cp313-win_amd64"], 1)

    def test_wrong_python_wheel_fails_and_names_the_file(self):
        _s, problems = self.check({"yaml-6": "cp311-cp311-win_amd64"})
        self.assertEqual(len(problems), 1)
        self.assertIn("yaml-6.dist-info/WHEEL", problems[0])
        self.assertIn("cp311", problems[0])

    def test_wrong_binary_and_pywin32_dll_fail(self):
        _s, problems = self.check(
            {"x-1": "py3-none-any"},
            [PREFIX + "rpds/rpds.cp311-win_amd64.pyd", PREFIX + "pywin32_system32/pywintypes311.dll"])
        self.assertEqual(len(problems), 2)
        self.assertTrue(any("rpds.cp311" in p for p in problems))
        self.assertTrue(any("pywintypes311" in p for p in problems))

    def test_abi3_and_pure_python_are_fine(self):
        _s, problems = self.check({"c-1": "cp311-abi3-win_amd64", "p-1": "py3-none-any"},
                                  [PREFIX + "c/_c.abi3.so"])
        self.assertEqual(problems, [])

    def test_abi3_for_a_newer_python_fails(self):
        _s, problems = self.check({"c-1": "cp314-abi3-win_amd64"})
        self.assertEqual(len(problems), 1)

    def test_wrong_platform_fails(self):
        _s, problems = self.check({"c-1": "cp313-cp313-manylinux_2_17_x86_64"})
        self.assertEqual(len(problems), 1)
        self.assertIn("platform", problems[0])
        _s, problems = self.check({"c-1": "cp313-cp313-manylinux_2_17_x86_64"}, plat="linux")
        self.assertEqual(problems, [])

    def test_target_is_a_parameter(self):
        _s, problems = self.check({"c-1": "cp311-cp311-win_amd64"}, target=(3, 11))
        self.assertEqual(problems, [])

    def test_zip_without_wheel_metadata_fails(self):
        _s, problems = self.check({})
        self.assertEqual(len(problems), 1)
        self.assertIn("no wheel metadata", problems[0])


def _ok(stdout=""):
    return subprocess.CompletedProcess([], 0, stdout, "")


class SelectPythonTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.bpy = os.path.join(self._tmp.name, "python.exe")
        open(self.bpy, "w").close()
        self.env = {"BLENDER_PYTHON": self.bpy}

    def runner(self, blender_pip_results):
        """Fake subprocess.run: Blender's pip answers from the list; others have pip."""
        calls = []
        results = list(blender_pip_results)

        def run(cmd, **kw):
            calls.append(cmd)
            if cmd[0] == self.bpy and "pip" in cmd:
                r = results.pop(0)
                if isinstance(r, BaseException):
                    raise r
                return r
            if "-c" in cmd:
                return _ok("3.13\n")
            return _ok("pip 1")
        return run, calls

    def timeout(self):
        return subprocess.TimeoutExpired("pip", 60)

    def test_blender_python_is_used_and_its_version_read(self):
        run, _ = self.runner([_ok("pip 25")])
        py, version, is_blender = build_addon._select_python(self.env, run=run)
        self.assertEqual((py, version, is_blender), (self.bpy, (3, 13), True))

    def test_one_timeout_is_retried(self):
        run, calls = self.runner([self.timeout(), _ok("pip 25")])
        py, _v, is_blender = build_addon._select_python(self.env, run=run)
        self.assertTrue(is_blender)
        self.assertEqual(sum(1 for c in calls if c[0] == self.bpy and "pip" in c), 2)

    def test_two_timeouts_stop_the_build_with_a_message(self):
        run, calls = self.runner([self.timeout(), self.timeout()])
        with self.assertRaises(build_addon.BuildPythonError) as cm:
            build_addon._select_python(self.env, run=run)
        msg = str(cm.exception)
        self.assertIn("no answer within", msg)
        self.assertIn("--allow-other-python", msg)
        self.assertIn(self.bpy, msg)
        # No other interpreter was even tried.
        self.assertTrue(all(c[0] == self.bpy for c in calls))

    def test_no_blender_python_stops_the_build(self):
        with self.assertRaises(build_addon.BuildPythonError) as cm:
            build_addon._select_python({}, run=lambda *a, **k: _ok("pip 1"))
        self.assertIn("not found", str(cm.exception))

    def test_flag_allows_another_interpreter_for_the_target_python(self):
        run, _ = self.runner([self.timeout(), self.timeout()])
        py, version, is_blender = build_addon._select_python(
            self.env, run=run, allow_other=True, other_candidates=["other-python"])
        self.assertEqual((py, version, is_blender), ("other-python", (3, 13), False))

    def test_flag_without_any_other_python_still_fails(self):
        run, _ = self.runner([self.timeout(), self.timeout()])
        with self.assertRaises(build_addon.BuildPythonError):
            build_addon._select_python(self.env, run=run, allow_other=True,
                                       other_candidates=[], which=lambda n: None)

    def test_other_interpreter_asks_for_target_wheels_blender_does_not(self):
        self.assertEqual(build_addon._pip_target_args(self.bpy, (3, 13), True), [])
        args = build_addon._pip_target_args("py", (3, 13), False, "win32")
        self.assertIn("3.13", args)
        self.assertIn("win_amd64", args)
        self.assertIn("--only-binary=:all:", args)


if __name__ == "__main__":
    unittest.main()
