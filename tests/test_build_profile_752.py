# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Issue #752: building and testing must never reset or write the user's real preferences.

* ``build_addon.py``: the install step runs without ``--factory-startup`` (the user's own
  preferences are loaded, so what is saved is theirs), a copy of ``userpref.blend`` is made before
  it, a loud warning fires when the file shrank, the build step keeps its user files in a throwaway
  folder, and the stale installed extension is removed only in the target version.
* ``tests/utils/blender_profile.py``: the one helper that moves Blender's user files.
* A scan: every file under ``tests/`` and ``_misc/`` that starts Blender passes that environment.

``subprocess.run`` is stubbed; no Blender starts.

Run with::

    python -m unittest tests.test_build_profile_752 -v
"""

__all__ = ()

import ast
import contextlib
import datetime
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest
import warnings
from types import SimpleNamespace
from unittest import mock

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


build_addon = _load("build_addon_752", "build_addon.py")
blender_profile = _load("blender_profile_752", os.path.join("tests", "utils", "blender_profile.py"))




class FakeProc:
    """A ``Popen`` stand-in: the output is bytes; ``hang`` makes ``wait`` time out until killed."""

    def __init__(self, output=b"", code=0, hang=False):
        self.stdout = io.BytesIO(output)
        self.returncode = code
        self.hang = hang
        self.killed = False

    def wait(self, timeout=None):
        if self.hang and not self.killed:
            raise subprocess.TimeoutExpired("x", timeout)
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


class FakeBlender:
    """Stand-ins for ``subprocess.run`` (the profile question) and ``subprocess.Popen`` (the install)."""

    def __init__(self, config_dir=None, extensions_dir=None, install_code=0, install_output=b"STATUS ok\n",
                 on_install=None, hang=False, query_error=None):
        self.config_dir = config_dir
        self.extensions_dir = extensions_dir
        self.install_code = install_code
        self.install_output = install_output
        self.on_install = on_install
        self.hang = hang
        self.query_error = query_error
        self.calls = []             # (cmd, env, kwargs)
        self.procs = []

    def run(self, cmd, env=None, **kwargs):
        self.calls.append((list(cmd), env, kwargs))
        if self.query_error:
            raise self.query_error
        out = ""
        if self.config_dir:
            out += "Blender 5.2\n" + build_addon.CONFIG_MARK + self.config_dir + "\n"
        if self.extensions_dir:
            out += build_addon.EXTENSIONS_MARK + self.extensions_dir + "\n"
        return SimpleNamespace(returncode=0, stdout=out, stderr="")

    def popen(self, cmd, env=None, **kwargs):
        self.calls.append((list(cmd), env, kwargs))
        if self.on_install:
            self.on_install()
        proc = FakeProc(self.install_output, self.install_code, self.hang)
        self.procs.append(proc)
        return proc

    def install_call(self):
        return next(c for c in self.calls if "install-file" in c[0])


STAMP = "20261202-101500"


class ProfileCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = self._tmp.name
        # Two version folders of one profile: the one installed into and an older one.
        self.root = os.path.join(self.tmp, "Bforartists")
        self.v53 = os.path.join(self.root, "5.3")
        self.v52 = os.path.join(self.root, "5.2")
        for ver in (self.v53, self.v52):
            os.makedirs(os.path.join(ver, "config"))
            os.makedirs(os.path.join(ver, "extensions", "user_default", "bfa_coworker"))
            with open(os.path.join(ver, "extensions", "user_default", "bfa_coworker", "x.py"), "w") as fh:
                fh.write("old")
        self.config = os.path.join(self.v53, "config")
        self.extensions = os.path.join(self.v53, "extensions")
        self.userpref = os.path.join(self.config, "userpref.blend")
        self.copy = os.path.join(self.config, "userpref.blend.before-coworker-install." + STAMP)
        self.write(self.userpref, b"U" * 1000)
        self.env = {"PATH": "x", "BLENDER_USER_CONFIG": "should-stay-in-the-users-env"}

    @staticmethod
    def write(path, data):
        with open(path, "wb") as fh:
            fh.write(data)

    def install(self, fake, enable=True, **kw):
        out = io.StringIO()
        kw.setdefault("stamp", STAMP)
        with contextlib.redirect_stdout(out):
            code = build_addon._install_extension("blender", "x.zip", "bfa_coworker", enable,
                                                  environ=self.env, run=fake.run, popen=fake.popen, **kw)
        return code, out.getvalue()

    def fake(self, **kw):
        return FakeBlender(self.config, self.extensions, **kw)


class InstallCommandTests(ProfileCase):
    def test_install_has_no_factory_startup_and_no_online_mode(self):
        fake = self.fake()
        code, _ = self.install(fake)
        self.assertEqual(code, 0)
        cmd, env, _kw = fake.install_call()
        self.assertNotIn("--factory-startup", cmd)
        self.assertNotIn("--online-mode", cmd)
        self.assertIn("--background", cmd)
        self.assertIn("--enable", cmd)
        self.assertEqual(cmd[cmd.index("--repo") + 1], "user_default")

    def test_install_without_enable(self):
        fake = self.fake()
        self.install(fake, enable=False)
        self.assertNotIn("--enable", fake.install_call()[0])

    def test_install_runs_in_the_users_own_environment(self):
        fake = self.fake()
        self.install(fake)
        env = fake.install_call()[1]
        self.assertIs(env, self.env)
        self.assertNotIn("BLENDER_USER_RESOURCES", env)

    def test_the_profile_question_is_read_only_and_read_as_utf8(self):
        fake = self.fake()
        self.install(fake)
        query, _env, kw = fake.calls[0]
        self.assertIn("--python-expr", query)
        self.assertIn("--factory-startup", query)     # no add-on of the user's starts for the question
        self.assertNotIn("install-file", query)
        self.assertNotIn("save_userpref", " ".join(query))
        self.assertEqual(kw["encoding"], "utf-8")
        self.assertEqual(kw["errors"], "replace")
        self.assertTrue(kw["timeout"])

    def test_failure_reports_exit_code_and_last_lines(self):
        lines = ["line {:d}".format(i) for i in range(40)] + ["Error: the repo is broken"]
        fake = self.fake(install_code=3, install_output=("\n".join(lines) + "\n").encode())
        code, out = self.install(fake)
        self.assertEqual(code, 3)
        self.assertIn("Install failed with exit code 3", out)
        tail = out.split("Last lines of Blender's output:")[1]
        self.assertIn("  Error: the repo is broken", tail)
        self.assertIn("  line 39", tail)
        self.assertNotIn("  line 5\n", tail)
        self.assertEqual(len([ln for ln in tail.splitlines() if ln.strip()]), build_addon.OUTPUT_TAIL_LINES)

    def test_a_bad_extension_id_stops_everything(self):
        fake = self.fake()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = build_addon._install_extension("blender", "x.zip", "..\\evil", True, environ=self.env,
                                                  run=fake.run, popen=fake.popen, stamp=STAMP)
        self.assertEqual(code, 1)
        self.assertEqual(fake.calls, [])


class StreamingTests(ProfileCase):
    def test_undecodable_bytes_and_a_cp1252_stdout_never_raise(self):
        fake = self.fake(install_output=b"ok line\nbad \xff\xfe bytes\nchinese \xe4\xb8\xad end\n")
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict", write_through=True)
        with contextlib.redirect_stdout(stream):
            code = build_addon._install_extension("blender", "x.zip", "bfa_coworker", True, environ=self.env,
                                                  run=fake.run, popen=fake.popen, stamp=STAMP)
        self.assertEqual(code, 0)
        text = raw.getvalue().decode("cp1252", "replace")
        self.assertIn("ok line", text)
        self.assertIn("chinese ? end", text)

    def test_nothing_raises_when_every_write_fails(self):
        class Broken(io.StringIO):
            def write(self, text):
                raise OSError("closed pipe")
        fake = self.fake(on_install=lambda: self.write(self.userpref, b"F" * 100))
        with contextlib.redirect_stdout(Broken()):
            code = build_addon._install_extension("blender", "x.zip", "bfa_coworker", True, environ=self.env,
                                                  run=fake.run, popen=fake.popen, stamp=STAMP)
        self.assertEqual(code, 0)

    def test_the_size_check_is_in_a_finally(self):
        with open(os.path.join(_ROOT, "build_addon.py"), encoding="utf-8") as fh:
            src = fh.read()
        body = src[src.index("def _install_extension"):]
        i = body.index("_run_streaming(install_cmd")
        self.assertIn("finally:", body[i:i + 200])
        self.assertIn("_check_userpref_size(saved)", body[i:i + 300])

    def test_lines_are_written_one_by_one(self):
        order = []
        fake = self.fake(install_output=b"first\nsecond\n")
        real = build_addon._say
        with mock.patch.object(build_addon, "_say", side_effect=lambda t, *a: order.append(t) or real(t)):
            with contextlib.redirect_stdout(io.StringIO()):
                build_addon._install_extension("blender", "x.zip", "bfa_coworker", True, environ=self.env,
                                               run=fake.run, popen=fake.popen, stamp=STAMP)
        self.assertLess(order.index("first"), order.index("second"))

    def test_timeout_kills_the_child_and_still_checks_the_size(self):
        fake = self.fake(hang=True, on_install=lambda: self.write(self.userpref, b"F" * 100))
        code, out = self.install(fake, timeout=0.1)
        self.assertEqual(code, build_addon.EXIT_TIMEOUT)
        self.assertTrue(fake.procs[0].killed)
        self.assertIn("did not finish within", out)
        self.assertIn("shrank", out)

    def test_the_timeout_is_ten_minutes(self):
        self.assertEqual(build_addon.INSTALL_TIMEOUT, 600)


class QueryTests(ProfileCase):
    def test_a_non_ascii_path_comes_back_whole(self):
        base = os.path.join(self.tmp, "Jos\u00e9")
        cfg = os.path.join(base, "config")
        os.makedirs(cfg)
        self.write(os.path.join(cfg, "userpref.blend"), b"U" * 400)
        fake = FakeBlender(cfg, os.path.join(base, "extensions"))
        code, out = self.install(fake)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isfile(os.path.join(cfg, "userpref.blend.before-coworker-install." + STAMP)))

    def test_a_config_folder_that_is_no_folder_is_reported_as_unusable(self):
        fake = FakeBlender(os.path.join(self.tmp, "Jos\u00c3\u00a9", "config"), self.extensions)
        code, out = self.install(fake)
        self.assertEqual(code, build_addon.EXIT_NO_COPY)
        self.assertIn("the answer could not be used", out)
        self.assertNotIn("nothing to copy", out)
        self.assertEqual([c for c in fake.calls if "install-file" in c[0]], [])


class NoCopyTests(ProfileCase):
    def test_no_answer_means_no_install(self):
        fake = FakeBlender(None, None)
        code, out = self.install(fake)
        self.assertEqual(code, build_addon.EXIT_NO_COPY)
        self.assertIn("--install-without-copy", out)
        self.assertIn("NOT run", out)
        self.assertEqual(fake.procs, [])
        for ver in (self.v53, self.v52):         # and nothing was removed
            self.assertTrue(os.path.isdir(os.path.join(ver, "extensions", "user_default", "bfa_coworker")))

    def test_a_timed_out_question_means_no_install(self):
        fake = FakeBlender(query_error=subprocess.TimeoutExpired("blender", 300))
        code, out = self.install(fake)
        self.assertEqual(code, build_addon.EXIT_NO_COPY)
        self.assertIn("timed out", out)

    def test_a_binary_that_cannot_start_means_no_install(self):
        fake = FakeBlender(query_error=FileNotFoundError("nope"))
        code, out = self.install(fake)
        self.assertEqual(code, build_addon.EXIT_NO_COPY)
        self.assertIn("could not be started", out)

    def test_a_copy_that_raises_means_no_install(self):
        fake = self.fake()
        with mock.patch.object(build_addon.shutil, "copy2", side_effect=PermissionError("denied")):
            code, out = self.install(fake)
        self.assertEqual(code, build_addon.EXIT_NO_COPY)
        self.assertIn("denied", out)
        self.assertEqual(fake.procs, [])

    def test_the_flag_goes_ahead_without_a_copy(self):
        fake = FakeBlender(None, None)
        code, out = self.install(fake, allow_no_copy=True)
        self.assertEqual(code, 0)
        self.assertIn("going on because of --install-without-copy", out)
        self.assertEqual(len(fake.procs), 1)

    def test_a_fresh_profile_without_a_preferences_file_is_no_failure(self):
        os.remove(self.userpref)
        fake = self.fake()
        code, out = self.install(fake)
        self.assertEqual(code, 0)
        self.assertIn("No preferences file yet", out)
        self.assertEqual(len(fake.procs), 1)
        self.assertEqual(os.listdir(self.config), [])

    def test_main_has_the_flag(self):
        with open(os.path.join(_ROOT, "build_addon.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('"--install-without-copy"', src)
        self.assertIn("allow_no_copy=args.install_without_copy", src)


class SafetyCopyTests(ProfileCase):
    def test_dated_copy_is_made_before_the_install_and_announced(self):
        seen = {}
        fake = self.fake(on_install=lambda: seen.update(exists=os.path.isfile(self.copy)))
        _code, out = self.install(fake)
        self.assertTrue(seen["exists"])
        with open(self.copy, "rb") as fh:
            self.assertEqual(fh.read(), b"U" * 1000)
        self.assertIn(self.copy, out)

    def test_the_stamp_comes_from_one_call(self):
        fixed = datetime.datetime(2026, 12, 2, 10, 15, 0)
        with mock.patch.object(build_addon.datetime, "datetime") as dt:
            dt.now.return_value = fixed
            self.install(self.fake(), stamp=None)
        self.assertTrue(os.path.isfile(self.copy))
        self.assertEqual(dt.now.call_count, 1)

    def test_five_are_kept_after_seven_runs(self):
        for n in range(7):
            self.install(self.fake(), stamp="20261202-10150{:d}".format(n))
        left = sorted(n for n in os.listdir(self.config) if n.startswith("userpref.blend.before"))
        self.assertEqual(left, ["userpref.blend.before-coworker-install.20261202-10150{:d}".format(n)
                                for n in range(2, 7)])

    def test_pruning_touches_only_files_of_exactly_that_name(self):
        survivors = ["userpref.blend", "userpref.blend1", "userpref.blend.before-coworker-install",
                     "userpref.blend.before-coworker-install.20261202-1015", "other.blend",
                     "userpref.blend.before-coworker-install.20261202-101500.bak",
                     "xuserpref.blend.before-coworker-install.20261202-101500",
                     "userpref.blend.before-coworker-install.2026120a-101500"]
        for name in survivors[1:]:
            self.write(os.path.join(self.config, name), b"keep")
        folder = "userpref.blend.before-coworker-install.20200101-000000"
        os.makedirs(os.path.join(self.config, folder))           # a folder of that name is not a copy
        for n in range(8):
            self.write(os.path.join(self.config, "userpref.blend.before-coworker-install.2026110{:d}-000000".format(n)), b"o")
        self.install(self.fake())
        names = set(os.listdir(self.config))
        for name in survivors:
            self.assertIn(name, names)
        self.assertIn(folder, names)
        dated = sorted(n for n in names if build_addon.SAFETY_COPY_RE.fullmatch(n)
                       and os.path.isfile(os.path.join(self.config, n)))
        self.assertEqual(len(dated), 5)
        self.assertIn("userpref.blend.before-coworker-install." + STAMP, dated)

    def test_shrunk_file_warns_loudly_and_names_the_copy_just_made(self):
        fake = self.fake(on_install=lambda: self.write(self.userpref, b"F" * 300))
        code, out = self.install(fake)
        self.assertEqual(code, 0)
        self.assertIn("WARNING: your preferences file shrank from 1000 to 300 bytes", out)
        self.assertIn("To put it back", out)
        for line in build_addon._restore_lines(self.copy, self.userpref):
            self.assertIn(line, out)
        self.assertTrue(os.path.isfile(self.copy))
        with open(self.copy, "rb") as fh:
            self.assertEqual(fh.read(), b"U" * 1000)

    def test_a_small_change_is_no_warning(self):
        fake = self.fake(on_install=lambda: self.write(self.userpref, b"U" * 1010))
        _code, out = self.install(fake)
        self.assertNotIn("shrank", out)

    def test_exactly_half_is_no_warning(self):
        fake = self.fake(on_install=lambda: self.write(self.userpref, b"U" * 500))
        _code, out = self.install(fake)
        self.assertNotIn("shrank", out)

    def test_warning_also_when_the_install_fails(self):
        fake = self.fake(install_code=1, on_install=lambda: os.remove(self.userpref))
        code, out = self.install(fake)
        self.assertEqual(code, 1)
        self.assertIn("shrank", out)

    def test_restore_text_windows_has_both_shells(self):
        lines = build_addon._restore_lines("C:\\c\\copy", "C:\\c\\userpref.blend", platform="win32")
        self.assertEqual(lines, ['PowerShell:  Copy-Item -Force "C:\\c\\copy" "C:\\c\\userpref.blend"',
                                 'cmd:         copy /Y "C:\\c\\copy" "C:\\c\\userpref.blend"'])

    def test_restore_text_elsewhere_is_cp(self):
        self.assertEqual(build_addon._restore_lines("/a/copy", "/a/userpref.blend", platform="linux"),
                         ['cp "/a/copy" "/a/userpref.blend"'])


class StaleExtensionTests(ProfileCase):
    def stale(self, ver):
        return os.path.join(ver, "extensions", "user_default", "bfa_coworker")

    def test_only_the_target_version_is_touched(self):
        _code, out = self.install(self.fake())
        self.assertFalse(os.path.exists(self.stale(self.v53)))
        self.assertTrue(os.path.isfile(os.path.join(self.stale(self.v52), "x.py")))
        self.assertIn("Removing stale installed extension: " + self.stale(self.v53), out)
        self.assertNotIn(self.v52, out)

    def test_other_extensions_stay(self):
        other = os.path.join(self.extensions, "user_default", "another_extension")
        os.makedirs(other)
        self.install(self.fake())
        self.assertTrue(os.path.isdir(other))

    def test_a_link_is_left_alone_and_stops_the_install(self):
        fake = self.fake()
        with mock.patch.object(build_addon, "_is_link", return_value=True), \
                mock.patch.object(build_addon.shutil, "rmtree") as rmtree:
            code, out = self.install(fake)
        rmtree.assert_not_called()
        self.assertEqual(code, build_addon.EXIT_STALE)
        self.assertIn("is a link", out)
        self.assertIn("left alone", out)
        self.assertEqual(fake.procs, [])
        self.assertTrue(os.path.isdir(self.stale(self.v53)))

    def test_a_dir_that_cannot_be_removed_stops_the_install(self):
        fake = self.fake()
        with mock.patch.object(build_addon.shutil, "rmtree"):         # removes nothing
            code, out = self.install(fake)
        self.assertEqual(code, build_addon.EXIT_STALE)
        self.assertIn("could not be removed completely: is Bforartists open?", out)
        self.assertEqual(fake.procs, [])
        self.assertTrue(os.path.isfile(self.copy))                    # the copy was made before

    def test_main_no_longer_walks_the_appdata_folders(self):
        with open(os.path.join(_ROOT, "build_addon.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("os.listdir(bf_root)", src)
        self.assertNotIn('"APPDATA"', src)


class BuildStepTests(unittest.TestCase):
    def test_build_keeps_factory_startup_and_isolates_the_profile(self):
        seen = {}

        def run(cmd, env=None, **kw):
            seen["cmd"] = list(cmd)
            seen["env"] = dict(env)
            seen["existed"] = os.path.isdir(env["BLENDER_USER_RESOURCES"])
            return SimpleNamespace(returncode=0)

        user_env = {"PATH": "x", "BLENDER_USER_CONFIG": "c", "BLENDER_USER_SCRIPTS": "s",
                    "BLENDER_USER_EXTENSIONS": "e", "BLENDER_USER_DATAFILES": "d"}
        code = build_addon._build_extension("blender", "src", "out", environ=user_env, run=run)
        self.assertEqual(code, 0)
        self.assertIn("--factory-startup", seen["cmd"])
        self.assertEqual(seen["cmd"][seen["cmd"].index("--command") + 1:seen["cmd"].index("--command") + 3],
                         ["extension", "build"])
        res = seen["env"]["BLENDER_USER_RESOURCES"]
        self.assertTrue(seen["existed"])
        self.assertFalse(os.path.exists(res), "the throwaway profile is removed afterwards")
        for name in build_addon.PROFILE_ENV_VARS:
            self.assertNotIn(name, seen["env"])
        self.assertEqual(seen["env"]["PATH"], "x")
        self.assertEqual(user_env["BLENDER_USER_CONFIG"], "c", "the caller's environment is not changed")

    def test_the_profile_is_removed_when_the_build_fails(self):
        seen = {}

        def run(cmd, env=None, **kw):
            seen["res"] = env["BLENDER_USER_RESOURCES"]
            return SimpleNamespace(returncode=7)

        self.assertEqual(build_addon._build_extension("blender", "src", "out", environ={}, run=run), 7)
        self.assertFalse(os.path.exists(seen["res"]))

    def test_main_builds_through_the_isolated_step(self):
        with open(os.path.join(_ROOT, "build_addon.py"), encoding="utf-8") as fh:
            src = fh.read()
        main = src[src.index("def main()"):]
        self.assertIn("_build_extension(", main)
        self.assertIn("_install_extension(", main)
        self.assertNotIn("--factory-startup", main)


class HelperTests(unittest.TestCase):
    def test_helper_points_every_user_folder_at_the_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"BLENDER_USER_CONFIG": "c", "BLENDER_USER_SCRIPTS": "s", "BLENDER_USER_EXTENSIONS": "e",
                   "BLENDER_USER_DATAFILES": "d", "KEEP": "1"}
            out = blender_profile.isolate_blender_profile(env, tmp)
            self.assertIs(out, env)
            self.assertEqual(env["BLENDER_USER_RESOURCES"], os.path.join(tmp, "blender_user"))
            self.assertTrue(os.path.isdir(env["BLENDER_USER_RESOURCES"]))
            for name in blender_profile.PROFILE_ENV_VARS:
                self.assertNotIn(name, env)
            self.assertEqual(env["KEEP"], "1")


# ---------------------------------------------------------------------------------------------
# The scan: a launcher without the isolation fails the suite.  It judges every call that
# starts a program, by its syntax tree: a comment or a string cannot satisfy it.

_SCAN_DIRS = ("tests", "_misc")
_SUBPROCESS_FUNCS = {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
_WRAPPERS = {"_run_blender"}            # local helpers that pass their ``env=`` to subprocess.run
_BIN_NAMES = {"blender_bin", "blender", "bforartists", "blender_exe", "blender_path", "blender_binary"}
_BLENDER_FLAGS = {"-b", "-P", "--background", "--factory-startup", "--command", "--python", "--python-expr",
                  "--python-text"}
_MARKER = re.compile(r"#\s*no-blender-launch:\s*\S")


def _call_name(node):
    func = node.func
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id, func.attr
    if isinstance(func, ast.Name):
        return "", func.id
    return "", ""


def _is_launch_call(node):
    mod, name = _call_name(node)
    if mod == "subprocess" and name in _SUBPROCESS_FUNCS:
        return True
    if mod == "os" and (name in ("system", "popen") or name.startswith("spawn")):
        return True
    if mod == "asyncio" and name in ("create_subprocess_exec", "create_subprocess_shell"):
        return True
    return mod == "" and name in _WRAPPERS


def _is_bin(node):
    if isinstance(node, ast.Name):
        return node.id.lower() in _BIN_NAMES or node.id == "BLENDER_BIN"
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        base = os.path.basename(node.value.replace("\\", "/")).lower()
        return base in ("blender", "bforartists", "blender.exe", "bforartists.exe")
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("get", "getenv"):
        return bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "BLENDER_BIN"
    if isinstance(node, ast.Subscript):
        return isinstance(node.slice, ast.Constant) and node.slice.value == "BLENDER_BIN"
    return False


class _Scope:
    """All the assignments of a source file by name, to follow ``cmd = [...]`` and ``env = f(...)``."""

    def __init__(self, tree):
        self.values = {}
        for node in ast.walk(tree):
            targets, value = [], None
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value is not None:
                targets, value = [node.target], node.value
            for target in targets:
                key = self.key(target)
                if key:
                    self.values.setdefault(key, []).append(value)
        self.isolating = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
                    isinstance(n, ast.Call) and _call_name(n)[1] == "isolate_blender_profile"
                    for n in ast.walk(node)):
                self.isolating.add(node.name)

    @staticmethod
    def key(node):
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        return None

    def command_is_blender(self, node, depth=0):
        if depth > 4 or node is None:
            return False
        if isinstance(node, (ast.List, ast.Tuple)):
            elts = node.elts
            if any(_is_bin(e) for e in elts):
                return True
            if any(isinstance(e, ast.Starred) and self.command_is_blender(e.value, depth + 1) for e in elts):
                return True
            # An unknown program (not a literal, not sys.executable) given Blender's own flags.
            first = elts[0] if elts else None
            flags = any(isinstance(e, ast.Constant) and e.value in _BLENDER_FLAGS for e in elts)
            return bool(flags and first is not None and isinstance(first, (ast.Name, ast.Call)))
        if _is_bin(node):
            return True
        key = self.key(node)
        if key and key in self.values:
            return any(self.command_is_blender(v, depth + 1) for v in self.values[key])
        return False

    def env_is_isolated(self, node, depth=0):
        if depth > 5 or node is None:
            return False
        if isinstance(node, ast.Call):
            _mod, name = _call_name(node)
            if name == "isolate_blender_profile" or name in self.isolating:
                return True
            if isinstance(node.func, ast.Attribute) and node.func.attr == "copy":
                return self.env_is_isolated(node.func.value, depth + 1)
            return False
        key = self.key(node)
        if key and key in self.values:
            return any(self.env_is_isolated(v, depth + 1) for v in self.values[key])
        return False


def find_launches(source: str):
    """``[(line, isolated)]`` for every call in ``source`` that starts Blender (or may, for os.system)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")        # old sources with a bad escape in a string
            tree = ast.parse(source)
    except SyntaxError:
        return []
    scope = _Scope(tree)
    lines = source.splitlines()
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not _is_launch_call(node) or not node.args:
            continue
        mod, name = _call_name(node)
        first = node.args[0]
        if mod == "os" and name in ("system", "popen"):
            text = ast.unparse(first).lower()
            launches = "blender" in text or "bforartists" in text or any(f in text for f in _BLENDER_FLAGS)
        elif mod == "asyncio":
            launches = scope.command_is_blender(ast.List(elts=list(node.args), ctx=ast.Load()))
        else:
            launches = scope.command_is_blender(first)
        if not launches:
            continue
        lo = max(node.lineno - 2, 0)
        hi = getattr(node, "end_lineno", node.lineno)
        if any(_MARKER.search(lines[i]) for i in range(lo, min(hi, len(lines)))):
            continue            # an allowed false alarm: `# no-blender-launch: <reason>`
        env = next((k.value for k in node.keywords if k.arg == "env"), None)
        found.append((node.lineno, scope.env_is_isolated(env)))
    return found


def scan_repo():
    """``{relative path: [(line, isolated)]}`` of the files that start Blender."""
    result = {}
    skip = {os.path.abspath(__file__), os.path.join(_ROOT, "tests", "utils", "blender_profile.py")}
    for sub in _SCAN_DIRS:
        for dirpath, dirnames, filenames in os.walk(os.path.join(_ROOT, sub)):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".test_venv", "logs")]
            for name in filenames:
                path = os.path.join(dirpath, name)
                if not name.endswith(".py") or os.path.abspath(path) in skip:
                    continue
                with open(path, encoding="utf-8", errors="replace") as fh:
                    launches = find_launches(fh.read())
                if launches:
                    result[os.path.relpath(path, _ROOT).replace("\\", "/")] = launches
    return result


class LauncherScanTests(unittest.TestCase):
    def test_every_launch_call_isolates_the_profile(self):
        found = scan_repo()
        self.assertTrue(found, "the scan found no launcher at all: its rule is broken")
        bad = ["{:s}:{:d}".format(rel, line) for rel, calls in sorted(found.items())
               for line, ok in calls if not ok]
        self.assertEqual(bad, [], "these start Blender without an env from "
                                  "tests.utils.blender_profile.isolate_blender_profile (#752); a rare false "
                                  "alarm takes a `# no-blender-launch: <reason>` comment")

    def test_the_known_launchers_are_found(self):
        names = set(scan_repo())
        for rel in ("tests/test_blender_mcp_with_blender.py", "tests/integration/test_asset_browser.py",
                    "tests/integration/test_blender_mcp_with_llm.py", "tests/utils/blender_headless.py"):
            self.assertIn(rel, names)

    def test_blender_headless_uses_the_shared_helper(self):
        with open(os.path.join(_ROOT, "tests", "utils", "blender_headless.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertEqual(src.count("isolate_blender_profile({"), 2)
        self.assertNotIn('"BLENDER_USER_RESOURCES"', src)

    def test_no_env_is_not_isolated(self):
        self.assertEqual(find_launches("import subprocess\nsubprocess.run([blender_bin, '--version'])\n"),
                         [(2, False)])

    def test_a_comment_or_string_does_not_satisfy_the_rule(self):
        src = ("import subprocess\n# isolate_blender_profile BLENDER_USER_RESOURCES\n"
               "note = 'isolate_blender_profile'\nsubprocess.run([blender_bin], env=env)\n")
        self.assertEqual(find_launches(src), [(4, False)])

    def test_an_inline_resources_dict_is_not_the_helper(self):
        src = ("import subprocess\nsubprocess.Popen([blender_bin], env={**os.environ, 'BLENDER_USER_RESOURCES': d})\n")
        self.assertEqual(find_launches(src), [(2, False)])

    def test_the_helper_directly_or_through_a_variable_or_wrapper_is_isolated(self):
        direct = "import subprocess\nsubprocess.run([blender_bin], env=isolate_blender_profile(os.environ.copy(), d))\n"
        var = "import subprocess\nenv = isolate_blender_profile({}, d)\nsubprocess.Popen([blender_bin, '-b'], env=env)\n"
        wrapped = ("import subprocess\ndef _blender_env(d):\n    e = {}\n    isolate_blender_profile(e, d)\n"
                   "    return e\nenv = _blender_env(t)\nenv2 = env.copy()\nsubprocess.run([blender_bin], env=env2)\n"
                   "_run_blender([blender_bin, '--background'], env=env)\n")
        self.assertEqual(find_launches(direct), [(2, True)])
        self.assertEqual(find_launches(var), [(3, True)])
        self.assertEqual([ok for _l, ok in find_launches(wrapped)], [True, True])

    def test_other_ways_to_start_a_program_are_seen(self):
        self.assertEqual(find_launches("import os\nos.system('blender --background x.blend')\n"), [(2, False)])
        self.assertEqual(find_launches("import asyncio\nasync def f():\n    await asyncio.create_subprocess_exec(blender_bin, '-b')\n"),
                         [(3, False)])
        self.assertEqual(find_launches("import subprocess\nsubprocess.run([exe, '-b', 'x.blend'])\n"), [(2, False)])
        self.assertEqual(find_launches("import subprocess\nsubprocess.run([exe, '-P', 'x.py'])\n"), [(2, False)])

    def test_a_fake_command_in_a_unit_test_is_no_launch(self):
        src = ("import subprocess\ndef test():\n    cmd = ['x', '--background']\n    assert '--background' in cmd\n"
               "    subprocess.run([sys.executable, '-c', 'pass'])\n    subprocess.run(['inkscape', '-b'])\n")
        self.assertEqual(find_launches(src), [])

    def test_the_marker_allows_a_false_alarm_but_needs_a_reason(self):
        ok = "import subprocess\nsubprocess.run([blender_bin, '--version'])  # no-blender-launch: prints the version\n"
        above = "import subprocess\n# no-blender-launch: prints the version\nsubprocess.run([blender_bin, '--version'])\n"
        bare = "import subprocess\nsubprocess.run([blender_bin, '--version'])  # no-blender-launch:\n"
        self.assertEqual(find_launches(ok), [])
        self.assertEqual(find_launches(above), [])
        self.assertEqual(find_launches(bare), [(2, False)])

    def test_a_command_variable_is_followed(self):
        src = ("import subprocess\ncmd = [BLENDER_BIN, *args]\nif debug:\n    cmd = ['gdb', BLENDER_BIN, *cmd]\n"
               "subprocess.Popen(cmd, env=blender_env)\n")
        self.assertEqual(find_launches(src), [(5, False)])


if __name__ == "__main__":
    unittest.main()
