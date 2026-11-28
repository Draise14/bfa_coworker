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

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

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
        return build_addon.check_zip_tags(_make_zip(self.tmp, wheels, files), target, plat, "AMD64")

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

    def test_linux_and_macos_binary_names_are_checked(self):
        _s, problems = self.check({"x-1": "py3-none-any"},
                                  [PREFIX + "x/_x.cpython-311-x86_64-linux-gnu.so",
                                   PREFIX + "x/_y.cpython-311-darwin.so"], plat="linux")
        self.assertEqual(len(problems), 2)
        _s, problems = self.check({"x-1": "py3-none-any"},
                                  [PREFIX + "x/_x.cpython-313-x86_64-linux-gnu.so",
                                   PREFIX + "x/_y.cpython-313-darwin.so"], plat="linux")
        self.assertEqual(problems, [])

    def test_platform_wheel_without_extension_modules_is_fine(self):
        _s, problems = self.check({"a-1": "py3-none-win_amd64", "b-1": "cp311-none-win_amd64"})
        self.assertEqual(problems, [])
        _s, problems = self.check({"a-1": "cp314-none-win_amd64"})
        self.assertEqual(len(problems), 1)
        _s, problems = self.check({"a-1": "py3-none-manylinux_2_17_x86_64"})
        self.assertEqual(len(problems), 1)

    def test_arm_platforms(self):
        _s, problems = build_addon.check_zip_tags(
            _make_zip(self.tmp, {"a-1": "cp313-cp313-win_arm64"}), (3, 13), "win32", "ARM64")
        self.assertEqual(problems, [])
        _s, problems = build_addon.check_zip_tags(
            _make_zip(self.tmp, {"a-1": "cp313-cp313-win_amd64"}), (3, 13), "win32", "ARM64")
        self.assertEqual(len(problems), 1)
        _s, problems = build_addon.check_zip_tags(
            _make_zip(self.tmp, {"a-1": "cp313-cp313-manylinux_2_28_aarch64"}), (3, 13), "linux", "aarch64")
        self.assertEqual(problems, [])
        _s, problems = build_addon.check_zip_tags(
            _make_zip(self.tmp, {"a-1": "cp313-cp313-macosx_11_0_arm64"}), (3, 13), "darwin", "arm64")
        self.assertEqual(problems, [])

    def test_zip_without_wheel_metadata_fails(self):
        _s, problems = self.check({})
        self.assertEqual(len(problems), 1)
        self.assertIn("no wheel metadata", problems[0])


def _ok(stdout=""):
    return subprocess.CompletedProcess([], 0, stdout, "")


def _fail(code=1):
    return subprocess.CompletedProcess([], code, "", "No module named pip")


class SelectPythonTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.bpy = os.path.join(self._tmp.name, "python.exe")
        open(self.bpy, "w").close()
        self.env = {"BLENDER_PYTHON": self.bpy}

    def runner(self, blender_pip_results, version="3.13"):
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
                return _ok(version + "\n")
            return _ok("pip 1")
        return run, calls

    def timeout(self):
        return subprocess.TimeoutExpired("pip", 60)

    def select(self, env=None, **kw):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            try:
                return build_addon._select_python(self.env if env is None else env, **kw), out.getvalue()
            except build_addon.BuildPythonError as exc:
                exc.printed = out.getvalue()
                raise

    def test_blender_python_is_used_and_its_version_read(self):
        run, _ = self.runner([_ok("pip 25")])
        (res, out) = self.select(run=run)
        self.assertEqual(res, (self.bpy, (3, 13), False))
        self.assertIn("Checking pip on", out)
        self.assertIn("attempt 1 of 2", out)

    def test_one_timeout_is_retried_and_announced(self):
        run, calls = self.runner([self.timeout(), _ok("pip 25")])
        (res, out) = self.select(run=run)
        self.assertFalse(res[2])
        self.assertIn("attempt 2 of 2", out)
        self.assertEqual(sum(1 for c in calls if c[0] == self.bpy and "pip" in c), 2)

    def test_two_timeouts_stop_the_build_with_a_message(self):
        run, calls = self.runner([self.timeout(), self.timeout()])
        with self.assertRaises(build_addon.BuildPythonError) as cm:
            self.select(run=run)
        msg = str(cm.exception)
        self.assertIn("no answer within", msg)
        self.assertIn("--allow-other-python", msg)
        self.assertIn(self.bpy, msg)
        self.assertTrue(all(c[0] == self.bpy for c in calls))

    def test_blender_python_without_pip_and_uv_on_path_still_stops(self):
        run, _ = self.runner([_fail(1), _fail(1)])
        with self.assertRaises(build_addon.BuildPythonError) as cm:
            self.select(run=run, which=lambda n: "uv")
        self.assertIn("exited with code 1", str(cm.exception))

    def test_other_version_of_blender_python_stops_without_the_flag(self):
        run, _ = self.runner([_ok("pip 25")], version="3.11")
        with self.assertRaises(build_addon.BuildPythonError) as cm:
            self.select(run=run)
        self.assertIn("Python 3.11", str(cm.exception))
        self.assertIn("3.13", str(cm.exception))

    def test_other_version_with_the_flag_installs_for_the_target(self):
        run, _ = self.runner([_ok("pip 25")], version="3.14")
        (res, _out) = self.select(run=run, allow_other=True, which=lambda n: "uv")
        self.assertEqual(res, ("uv", (3, 13), True))

    def test_no_blender_python_stops_the_build(self):
        with self.assertRaises(build_addon.BuildPythonError) as cm:
            self.select({}, run=lambda *a, **k: _ok("pip 1"))
        self.assertIn("not found", str(cm.exception))

    def test_stale_blender_python_is_named(self):
        gone = os.path.join(self._tmp.name, "gone", "python.exe")
        with self.assertRaises(build_addon.BuildPythonError) as cm:
            self.select({"BLENDER_PYTHON": gone}, run=lambda *a, **k: _ok("pip 1"))
        msg = str(cm.exception)
        self.assertIn("BLENDER_PYTHON points to " + gone, msg)
        self.assertIn("does not exist; unset it or fix it", msg)

    def test_stale_blender_python_does_not_hide_a_valid_blender_bin(self):
        gone = os.path.join(self._tmp.name, "gone", "python.exe")
        root = os.path.join(self._tmp.name, "blender")
        os.makedirs(os.path.join(root, "5.2", "python", "bin"))
        py = os.path.join(root, "5.2", "python", "bin", "python.exe")
        open(py, "w").close()
        run = lambda cmd, **kw: _ok("3.13\n" if "-c" in cmd else "pip 1")
        (res, out) = self.select({"BLENDER_PYTHON": gone, "BLENDER_BIN": os.path.join(root, "blender.exe")},
                                 run=run)
        self.assertEqual(res[0], py)
        self.assertIn("WARNING: BLENDER_PYTHON points to " + gone, out)

    def test_flag_without_uv_uses_another_interpreter_with_pip(self):
        run, _ = self.runner([self.timeout(), self.timeout()])
        (res, _o) = self.select(run=run, allow_other=True, other_candidates=["other-python"],
                                which=lambda n: None)
        self.assertEqual(res, ("other-python", (3, 13), True))

    def test_flag_without_any_other_python_still_fails(self):
        run, _ = self.runner([self.timeout(), self.timeout()])
        with self.assertRaises(build_addon.BuildPythonError):
            self.select(run=run, allow_other=True, other_candidates=[], which=lambda n: None)

    def test_install_arguments(self):
        self.assertEqual(build_addon._pip_target_args(self.bpy, (3, 13), False), [])
        args = build_addon._pip_target_args("py", (3, 13), True, "win32", "AMD64")
        self.assertEqual(args, ["--python-version", "3.13", "--only-binary=:all:", "--platform", "win_amd64"])
        uv = build_addon._pip_target_args("uv", (3, 13), True, "win32", "AMD64")
        self.assertEqual(uv, ["--no-build", "--python-version", "3.13",
                              "--python-platform", "x86_64-pc-windows-msvc"])
        self.assertIn("win_arm64", build_addon._pip_target_args("py", (3, 13), True, "win32", "ARM64"))

    def test_macos_app_bundle_python_is_probed(self):
        root = os.path.join(self._tmp.name, "Blender.app", "Contents")
        os.makedirs(os.path.join(root, "MacOS"))
        os.makedirs(os.path.join(root, "Resources", "5.2", "python", "bin"))
        py = os.path.join(root, "Resources", "5.2", "python", "bin", "python3.13")
        open(py, "w").close()
        self.assertEqual(build_addon._blender_python_candidates(os.path.join(root, "MacOS", "Blender")), [py])


class MainWiringTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.out = os.path.join(self._tmp.name, "out")

    def main(self, bundle, run=None):
        argv = ["build_addon.py", "--output-dir", self.out, "--blender", "blender-that-is-not-there",
                "--no-installer"]
        runs = []

        def fake_run(cmd, **kw):
            runs.append(cmd)
            return run(cmd) if run else subprocess.CompletedProcess(cmd, 0)
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(build_addon, "_bundle_deps_and_source", bundle), \
                mock.patch.object(build_addon.subprocess, "run", fake_run), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            code = build_addon.main()
        return code, runs, out.getvalue()

    def test_refused_python_gives_exit_2_and_blender_is_not_started(self):
        def bundle(allow):
            raise build_addon.BuildPythonError("ERROR: no python")
        code, runs, out = self.main(bundle)
        self.assertEqual(code, 2)
        self.assertEqual(runs, [])
        self.assertIn("ERROR: no python", out)

    def test_failed_tag_check_gives_exit_3_and_removes_the_zip(self):
        zip_path = os.path.join(self.out, "bfa_coworker-9.zip")

        def fake_blender(cmd):
            with zipfile.ZipFile(zip_path, "w") as z:
                z.writestr("blender_manifest.toml", 'id = "bfa_coworker"\nversion = "9"\n')
                z.writestr("vendor/deps/y-1.dist-info/WHEEL", _wheel("cp311-cp311-win_amd64"))
            return subprocess.CompletedProcess(cmd, 0)
        code, runs, out = self.main(lambda allow: ("python", (3, 13)), run=fake_blender)
        self.assertEqual(code, 3)
        self.assertEqual(len(runs), 1)
        self.assertFalse(os.path.exists(zip_path))
        self.assertIn("y-1.dist-info/WHEEL", out)

    def test_refused_build_leaves_vendor_as_it_was(self):
        vendor = os.path.join(self._tmp.name, "vendor")
        deps, blmcp = os.path.join(vendor, "deps"), os.path.join(vendor, "blmcp")
        os.makedirs(deps)
        os.makedirs(blmcp)
        with mock.patch.object(build_addon, "VENDOR_DEPS_DIR", deps), \
                mock.patch.object(build_addon, "VENDOR_BLMCP_DIR", blmcp), \
                mock.patch.object(build_addon, "_select_python",
                                  side_effect=build_addon.BuildPythonError("no")), \
                contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(build_addon.BuildPythonError):
                build_addon._bundle_deps_and_source()
        self.assertTrue(os.path.isdir(deps))
        self.assertTrue(os.path.isdir(blmcp))


if __name__ == "__main__":
    unittest.main()
