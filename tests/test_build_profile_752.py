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

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


build_addon = _load("build_addon_752", "build_addon.py")
blender_profile = _load("blender_profile_752", os.path.join("tests", "utils", "blender_profile.py"))


class FakeBlender:
    """A stand-in for ``subprocess.run``: answers the profile query and the install."""

    def __init__(self, config_dir=None, extensions_dir=None, install_code=0, install_output="STATUS ok\n",
                 on_install=None):
        self.config_dir = config_dir
        self.extensions_dir = extensions_dir
        self.install_code = install_code
        self.install_output = install_output
        self.on_install = on_install
        self.calls = []             # (cmd, env, kwargs)

    def __call__(self, cmd, env=None, **kwargs):
        self.calls.append((list(cmd), env, kwargs))
        if "--python-expr" in cmd:
            out = ""
            if self.config_dir:
                out += "Blender 5.2\n" + build_addon.CONFIG_MARK + self.config_dir + "\n"
            if self.extensions_dir:
                out += build_addon.EXTENSIONS_MARK + self.extensions_dir + "\n"
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        if "install-file" in cmd:
            if self.on_install:
                self.on_install()
            return SimpleNamespace(returncode=self.install_code, stdout=self.install_output, stderr="")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def install_call(self):
        return next(c for c in self.calls if "install-file" in c[0])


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
        self.copy = os.path.join(self.config, "userpref.blend.before-coworker-install")
        self.write(self.userpref, b"U" * 1000)
        self.env = {"PATH": "x", "BLENDER_USER_CONFIG": "should-stay-in-the-users-env"}

    @staticmethod
    def write(path, data):
        with open(path, "wb") as fh:
            fh.write(data)

    def install(self, fake, enable=True):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = build_addon._install_extension("blender", "x.zip", "bfa_coworker", enable,
                                                  environ=self.env, run=fake)
        return code, out.getvalue()

    def fake(self, **kw):
        return FakeBlender(self.config, self.extensions, **kw)


class InstallCommandTests(ProfileCase):
    def test_install_has_no_factory_startup(self):
        fake = self.fake()
        code, _ = self.install(fake)
        self.assertEqual(code, 0)
        cmd, env, _kw = fake.install_call()
        self.assertNotIn("--factory-startup", cmd)
        self.assertIn("--background", cmd)
        self.assertIn("--online-mode", cmd)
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

    def test_the_profile_question_is_read_only(self):
        fake = self.fake()
        self.install(fake)
        query = fake.calls[0][0]
        self.assertIn("--python-expr", query)
        self.assertIn("--factory-startup", query)     # no add-on of the user's starts for the question
        self.assertNotIn("install-file", query)
        self.assertNotIn("save_userpref", " ".join(query))

    def test_failure_reports_exit_code_and_last_lines(self):
        lines = ["line {:d}".format(i) for i in range(40)] + ["Error: the repo is broken"]
        fake = self.fake(install_code=3, install_output="\n".join(lines) + "\n")
        code, out = self.install(fake)
        self.assertEqual(code, 3)
        self.assertIn("Install failed with exit code 3", out)
        self.assertIn("Last lines of Blender's output", out)
        self.assertIn("  Error: the repo is broken", out)
        self.assertIn("  line 39", out)
        self.assertNotIn("  line 5\n", out.split("Last lines")[1])

    def test_unanswered_question_still_installs_but_removes_nothing(self):
        fake = FakeBlender(None, None)
        code, out = self.install(fake)
        self.assertEqual(code, 0)
        self.assertIn("no copy of your preferences is made", out)
        for ver in (self.v53, self.v52):
            self.assertTrue(os.path.isdir(os.path.join(ver, "extensions", "user_default", "bfa_coworker")))
        self.assertFalse(os.path.exists(self.copy))


class SafetyCopyTests(ProfileCase):
    def test_copy_is_made_before_the_install_and_announced(self):
        seen = {}
        fake = self.fake(on_install=lambda: seen.update(exists=os.path.isfile(self.copy)))
        _code, out = self.install(fake)
        self.assertTrue(seen["exists"])
        with open(self.copy, "rb") as fh:
            self.assertEqual(fh.read(), b"U" * 1000)
        self.assertIn(self.copy, out)

    def test_copy_is_overwritten_on_the_next_run(self):
        self.write(self.copy, b"old copy of the same size")
        self.install(self.fake())
        with open(self.copy, "rb") as fh:
            self.assertEqual(fh.read(), b"U" * 1000)

    def test_shrunk_file_warns_loudly_with_the_restore_command(self):
        fake = self.fake(on_install=lambda: self.write(self.userpref, b"F" * 300))
        code, out = self.install(fake)
        self.assertEqual(code, 0)
        self.assertIn("WARNING: your preferences file shrank from 1000 to 300 bytes", out)
        self.assertIn("To put it back", out)
        self.assertIn(self.copy, out)
        self.assertTrue(os.path.isfile(self.copy))          # never deleted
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

    def test_a_good_copy_is_not_replaced_by_a_damaged_file(self):
        self.write(self.copy, b"G" * 5000)
        _code, out = self.install(self.fake())              # the file is 1000 bytes: under half of 5000
        with open(self.copy, "rb") as fh:
            self.assertEqual(fh.read(), b"G" * 5000)
        self.assertIn("less than half the size of the earlier copy", out)

    def test_no_userpref_file_no_copy(self):
        os.remove(self.userpref)
        code, out = self.install(self.fake())
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(self.copy))
        self.assertIn("nothing to copy", out)


class StaleExtensionTests(ProfileCase):
    def test_only_the_target_version_is_touched(self):
        _code, out = self.install(self.fake())
        self.assertFalse(os.path.exists(os.path.join(self.v53, "extensions", "user_default", "bfa_coworker")))
        self.assertTrue(os.path.isfile(os.path.join(self.v52, "extensions", "user_default", "bfa_coworker", "x.py")))
        self.assertIn("Removing stale installed extension: " + os.path.join(
            self.v53, "extensions", "user_default", "bfa_coworker"), out)
        self.assertNotIn(self.v52, out)

    def test_other_extensions_stay(self):
        other = os.path.join(self.extensions, "user_default", "another_extension")
        os.makedirs(other)
        self.install(self.fake())
        self.assertTrue(os.path.isdir(other))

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
# The scan: a launcher without the isolation fails the suite.

_SCAN_DIRS = ("tests", "_misc")
_ISOLATED = re.compile(r"isolate_blender_profile\(|BLENDER_USER_RESOURCES")
_ENV_BIN = re.compile(r"""environ(?:\.get\(|\[)\s*["']BLENDER_BIN["']""")
_BLENDER_ARGS = ("--background", "--factory-startup", "--command", "--python-expr")


def _docstring_nodes(tree):
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(getattr(body[0], "value", None), ast.Constant):
                skip.add(id(body[0].value))
    return skip


def starts_blender(source: str) -> bool:
    """True when the file calls ``subprocess`` and builds a Blender command line (not just docs)."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")        # old sources with a bad escape in a string
            tree = ast.parse(source)
    except SyntaxError:
        return False
    uses_subprocess = any(
        (isinstance(n, ast.Import) and any(a.name == "subprocess" for a in n.names))
        or (isinstance(n, ast.ImportFrom) and n.module == "subprocess")
        for n in ast.walk(tree))
    if not uses_subprocess:
        return False
    if _ENV_BIN.search(source):
        return True
    docs = _docstring_nodes(tree)
    return any(isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in _BLENDER_ARGS
               and id(n) not in docs for n in ast.walk(tree))


def launcher_files():
    here = os.path.abspath(__file__)
    for sub in _SCAN_DIRS:
        for dirpath, dirnames, filenames in os.walk(os.path.join(_ROOT, sub)):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".test_venv", "logs")]
            for name in filenames:
                path = os.path.join(dirpath, name)
                if not name.endswith(".py") or os.path.abspath(path) in (here, os.path.join(_ROOT, "tests", "utils", "blender_profile.py")):
                    continue
                with open(path, encoding="utf-8", errors="replace") as fh:
                    source = fh.read()
                if starts_blender(source):
                    yield os.path.relpath(path, _ROOT).replace("\\", "/"), source


class LauncherScanTests(unittest.TestCase):
    def test_every_launcher_isolates_the_profile(self):
        found = list(launcher_files())
        self.assertTrue(found, "the scan found no launcher at all: its rule is broken")
        missing = [rel for rel, src in found if not _ISOLATED.search(src)]
        self.assertEqual(missing, [], "these start Blender without BLENDER_USER_RESOURCES at a temporary folder "
                                      "(use tests.utils.blender_profile.isolate_blender_profile, #752)")

    def test_the_known_launchers_are_found(self):
        names = {rel for rel, _ in launcher_files()}
        for rel in ("tests/test_blender_mcp_with_blender.py", "tests/integration/test_asset_browser.py",
                    "tests/integration/test_blender_mcp_with_llm.py", "tests/utils/blender_headless.py"):
            self.assertIn(rel, names)

    def test_the_rule_catches_a_launcher_without_isolation(self):
        bad = "import subprocess\nsubprocess.run(['blender', '--background', '--factory-startup'])\n"
        good = bad + "env = isolate_blender_profile(env, tmp)\n"
        self.assertTrue(starts_blender(bad))
        self.assertFalse(_ISOLATED.search(bad))
        self.assertTrue(_ISOLATED.search(good))
        bin_only = "import subprocess, os\nb = os.environ.get('BLENDER_BIN')\nsubprocess.Popen([b])\n"
        self.assertTrue(starts_blender(bin_only))

    def test_documentation_is_not_a_launcher(self):
        doc = '"""Run: blender --background"""\nimport subprocess\nsubprocess.run(["inkscape"])\n'
        self.assertFalse(starts_blender(doc))

    def test_the_integration_environments_are_isolated(self):
        for rel in ("tests/test_blender_mcp_with_blender.py", "tests/integration/test_asset_browser.py",
                    "tests/integration/test_blender_mcp_with_llm.py"):
            with open(os.path.join(_ROOT, rel), encoding="utf-8") as fh:
                src = fh.read()
            env_fn = src[src.index("def _blender_env"):]
            env_fn = env_fn[:env_fn.index("return env")]
            self.assertIn("isolate_blender_profile(env, tmpdir)", env_fn, rel)


if __name__ == "__main__":
    unittest.main()
