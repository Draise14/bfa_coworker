# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for the macOS path of llama-server (#684), all with a faked platform.

Nothing here runs on a Mac; every test fakes ``sys.platform`` (and the answers
of ``sysctl`` / ``lsof`` / the server binary) and reads no network.

1. The macOS pin and its asset names; Windows and Linux keep the old pin.
2. Intel Blender under Rosetta fetches the arm64 build.
3. Exit codes: signal names on macOS / Linux, the old hex text on Windows.
4. dyld "built for macOS 26" gets a plain message.
5. A cut-off or damaged download ends with an error, never an exception.
6. After unpacking, ``--version`` is run once; a binary that cannot start is not "installed".
7. The server gets the environment; ``lsof`` finds the port holder; SIGTERM escalates to SIGKILL.
8. Homebrew folders are searched; Update / Remove keep the logs; the panel never waits.

Run with::

    python -m unittest tests.test_llama_server_macos_684 -v
"""

__all__ = ()

import http.client
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.test_llm_manager import load_llm_manager_module

llm = load_llm_manager_module()
pg = llm._process_guard

# Release assets of llama.cpp b10268 (the macOS pin), from the GitHub API on 2026-11-28.
_B10268_ASSETS = {
    "llama-b10268-bin-macos-arm64.tar.gz",
    "llama-b10268-bin-macos-x64.tar.gz",
    "llama-b10268-bin-ubuntu-arm64.tar.gz",
    "llama-b10268-bin-ubuntu-vulkan-arm64.tar.gz",
    "llama-b10268-bin-ubuntu-vulkan-x64.tar.gz",
    "llama-b10268-bin-ubuntu-x64.tar.gz",
    "llama-b10268-bin-win-cpu-x64.zip",
    "llama-b10268-bin-win-cuda-12.4-x64.zip",
    "llama-b10268-bin-win-vulkan-x64.zip",
}

# What dyld prints for the b10154 arm64 binary on macOS 15 (from the report in #684).
_DYLD = ("dyld[1234]: Symbol not found: _posix_spawn_file_actions_addchdir\n"
         "  Referenced from: <ABC> /Users/x/.cache/bfa_coworker_llama/llama-cpu/libllama-server-impl.dylib "
         "(built for macOS 26.0 which is newer than running OS)\n"
         "  Expected in:     <DEF> /usr/lib/libSystem.B.dylib\n")


def _tar_bytes(top="llama-b10268", extra=()):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in ((top + "/llama-server", b"launcher"),
                           (top + "/libllama-server-impl.dylib", b"impl")) + tuple(extra):
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), 0o755
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class TestPin(unittest.TestCase):

    def test_macos_pin_is_after_the_upstream_fix(self):
        # b10268 is the merge commit of llama.cpp PR 26375 (2026-08-04); b10154 is inside the broken window.
        self.assertEqual(llm.llama_server_tag("darwin"), "b10268")
        self.assertGreaterEqual(int(llm.llama_server_tag("darwin")[1:]), 10268)

    def test_windows_and_linux_keep_their_pin(self):
        self.assertEqual(llm.llama_server_tag("win32"), llm._LLAMA_SERVER_VERSION)
        self.assertEqual(llm.llama_server_tag("linux"), llm._LLAMA_SERVER_VERSION)
        self.assertEqual(llm._LLAMA_SERVER_VERSION, "b10154")

    def test_default_follows_the_running_platform(self):
        with mock.patch.object(llm.sys, "platform", "darwin"):
            self.assertEqual(llm.llama_server_tag(), "b10268")
        with mock.patch.object(llm.sys, "platform", "win32"):
            self.assertEqual(llm.llama_server_tag(), "b10154")

    def test_macos_asset_names_exist_for_the_new_tag(self):
        for machine, expect in (("arm64", "llama-b10268-bin-macos-arm64.tar.gz"),
                                ("x86_64", "llama-b10268-bin-macos-x64.tar.gz")):
            for backend in ("cpu", "cuda", "vulkan"):
                with self.subTest(machine=machine, backend=backend):
                    parts = llm.llama_asset_parts("darwin", machine, backend)
                    name = llm.llama_asset_url("b10268", *parts).rsplit("/", 1)[1]
                    self.assertEqual(name, expect)
                    self.assertIn(name, _B10268_ASSETS)

    def test_url_uses_the_macos_tag_when_downloading(self):
        urls = []

        def fake_open(req, timeout=0):
            urls.append(req.full_url)
            raise OSError("stop here")

        with _download_env(self) as env, mock.patch.object(llm.urllib.request, "urlopen", fake_open):
            self.assertIsNone(llm.download_llama_server(backend="cpu"))
        self.assertEqual(urls, ["https://github.com/ggml-org/llama.cpp/releases/download/b10268/"
                                "llama-b10268-bin-macos-arm64.tar.gz"])
        del env


class TestRosetta(unittest.TestCase):

    def setUp(self):
        llm._rosetta_cache = None
        self.addCleanup(setattr, llm, "_rosetta_cache", None)

    def _uname(self, machine):
        return mock.patch.object(llm.os, "uname", lambda: mock.Mock(machine=machine), create=True)

    def _sysctl(self, out):
        return mock.patch.object(llm.subprocess, "run", lambda *a, **k: mock.Mock(stdout=out))

    def test_intel_blender_under_rosetta_gets_arm64(self):
        with mock.patch.object(llm.sys, "platform", "darwin"), self._uname("x86_64"), self._sysctl("1\n"):
            self.assertEqual(llm.host_machine(), "arm64")
            self.assertIn("Rosetta", llm.llama_machine_note())

    def test_real_intel_mac_stays_x64(self):
        with mock.patch.object(llm.sys, "platform", "darwin"), self._uname("x86_64"), self._sysctl("0\n"):
            self.assertEqual(llm.host_machine(), "x86_64")
            self.assertEqual(llm.llama_machine_note(), "")

    def test_apple_silicon_blender_is_untouched(self):
        with mock.patch.object(llm.sys, "platform", "darwin"), self._uname("arm64"), self._sysctl("0\n"):
            self.assertEqual(llm.host_machine(), "arm64")
            self.assertEqual(llm.llama_machine_note(), "")

    def test_sysctl_missing_means_not_translated(self):
        def boom(*a, **k):
            raise FileNotFoundError("sysctl")
        with mock.patch.object(llm.sys, "platform", "darwin"), self._uname("x86_64"), \
                mock.patch.object(llm.subprocess, "run", boom):
            self.assertEqual(llm.host_machine(), "x86_64")

    def test_linux_never_asks_sysctl(self):
        def boom(*a, **k):
            raise AssertionError("sysctl called")
        with mock.patch.object(llm.sys, "platform", "linux"), self._uname("x86_64"), \
                mock.patch.object(llm.subprocess, "run", boom):
            self.assertEqual(llm.host_machine(), "x86_64")


class TestExitCodes(unittest.TestCase):

    def test_signals_are_named_with_a_hint_on_macos_and_linux(self):
        for platform in ("darwin", "linux"):
            with mock.patch.object(llm.sys, "platform", platform):
                for rc, word in ((-6, "SIGABRT"), (-9, "SIGKILL"), (-4, "SIGILL"), (-11, "SIGSEGV")):
                    with self.subTest(platform=platform, rc=rc):
                        text = llm._describe_exit_code(rc)
                        self.assertIn(word, text)
                        self.assertNotIn("0x", text)
        with mock.patch.object(llm.sys, "platform", "darwin"):
            self.assertIn("library or symbol", llm._describe_exit_code(-6))
            self.assertIn("out of memory", llm._describe_exit_code(-9))
            self.assertIn("processor", llm._describe_exit_code(-4))
            self.assertIn("signal 31", llm._describe_exit_code(-31))
            self.assertEqual(llm._describe_exit_code(1), "")

    def test_windows_text_is_unchanged(self):
        with mock.patch.object(llm.sys, "platform", "win32"):
            self.assertEqual(llm._describe_exit_code(-6), " (0xFFFFFFFA)")
            self.assertIn("ACCESS_VIOLATION", llm._describe_exit_code(0xC0000005))


class TestNewerMacos(unittest.TestCase):

    def test_dyld_text_is_recognised(self):
        self.assertTrue(llm._log_needs_newer_macos(_DYLD))
        self.assertTrue(llm._log_needs_newer_macos("... which is newer than running OS"))
        self.assertTrue(llm._log_needs_newer_macos("Symbol not found: _x (built for macOS 26.0)"))
        # A plain missing symbol (a half-upgraded Homebrew install) is NOT "needs a newer macOS".
        self.assertFalse(llm._log_needs_newer_macos("dyld: Symbol not found: __ZN5ggml (expected in libggml.dylib)"))
        self.assertFalse(llm._log_needs_newer_macos("error: failed to load model"))
        self.assertFalse(llm._log_needs_newer_macos(""))

    def test_the_message_says_what_to_do(self):
        msg = llm.NEEDS_NEWER_MACOS_MESSAGE
        self.assertIn("needs a newer macOS", msg)
        self.assertIn("Update", msg)
        self.assertIn("brew install llama.cpp", msg)
        self.assertIn("Custom", msg)

    def _start_failure(self, platform, tail, rc=-6):
        class _Proc:
            returncode = rc
            args = ["/x/llama-server"]
            pid = 77

            def poll(self):
                return rc

        with mock.patch.object(llm.sys, "platform", platform), \
                mock.patch.object(llm, "get_llama_server_log_tail", lambda *a, **k: tail), \
                mock.patch.object(llm, "health_check", lambda *a, **k: False), \
                mock.patch.object(llm, "_abandon_launched_server", lambda p: None):
            self.assertFalse(llm.wait_until_ready(timeout=5.0, proc=_Proc()))
        return llm.get_state().error

    def test_start_failure_says_the_build_is_too_new(self):
        err = self._start_failure("darwin", _DYLD)
        self.assertIn("needs a newer macOS", err)
        self.assertIn("SIGABRT", err)
        self.assertNotIn("check the model file", err)       # the list of guesses is gone
        self.assertIn("Symbol not found", err)              # the log tail stays

    def test_other_mac_failures_keep_the_generic_text_without_hex(self):
        err = self._start_failure("darwin", "error: failed to load model")
        self.assertIn("check the model file", err)
        self.assertIn("SIGABRT", err)
        self.assertNotIn("0x", err)
        self.assertNotIn("needs a newer macOS", err)

    def test_mac_without_a_log_does_not_mention_a_console_window(self):
        err = self._start_failure("darwin", "")
        self.assertNotIn("console window", err)
        self.assertIn("Terminal", err)


class TestNarrowMarkers(unittest.TestCase):

    def setUp(self):
        llm._llama_probe_cache.clear()
        self.addCleanup(llm._llama_probe_cache.clear)

    def test_plain_symbol_not_found_gets_the_missing_library_text(self):
        err = "dyld: Symbol not found: __ZN5ggml\n  Expected in: libggml.dylib\n"
        run = lambda cmd, **k: subprocess.CompletedProcess(cmd, -6, stdout="", stderr=err)
        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", run):
            problem = llm.llama_server_problem("/opt/homebrew/bin/llama-server")
        self.assertIn("brew reinstall llama.cpp", problem)
        self.assertNotIn("newer macOS", problem)
        self.assertIn("Symbol not found", problem)


class TestPinnedBuildTooOld(unittest.TestCase):

    def setUp(self):
        llm._llama_probe_cache.clear()
        self.addCleanup(llm._llama_probe_cache.clear)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _problem(self, tag):
        folder = self.tmp / tag
        folder.mkdir()
        if tag != "none":
            (folder / ".llama_tag").write_text(tag)
        exe = str(folder / "llama-server")
        run = lambda cmd, **k: subprocess.CompletedProcess(cmd, -6, stdout="", stderr=_DYLD)
        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", run):
            return llm.llama_server_problem(exe)

    def test_the_pinned_build_failing_says_the_mac_is_too_old(self):
        problem = self._problem("b10268")
        self.assertIn("older than 13.3", problem)
        self.assertNotIn("Press Update", problem)

    def test_an_older_build_still_says_update(self):
        self.assertIn("Press Update", self._problem("b10154"))
        self.assertIn("Press Update", self._problem("none"))

    def test_download_of_the_pinned_build_that_cannot_start(self):
        def run(cmd, **k):
            return subprocess.CompletedProcess(cmd, -6, stdout="", stderr=_DYLD)
        with _download_env(self), _urlopen(_Resp(_tar_bytes())), mock.patch.object(llm.subprocess, "run", run):
            self.assertIsNone(llm.download_llama_server(backend="cpu"))
            err = llm.get_state().error
        self.assertIn("older than 13.3", err)
        self.assertNotIn("Press Update", err)


class TestTimeoutIsNotBroken(unittest.TestCase):

    def setUp(self):
        llm._llama_probe_cache.clear()
        self.addCleanup(llm._llama_probe_cache.clear)

    def test_slow_check_after_unpack_keeps_the_install(self):
        def run(cmd, **k):
            raise subprocess.TimeoutExpired(cmd, 30)
        with _download_env(self) as root, _urlopen(_Resp(_tar_bytes())), mock.patch.object(llm.subprocess, "run", run):
            path = llm.download_llama_server(backend="cpu")
            self.assertEqual(Path(path), root / "llama-cpu" / "llama-server")
            self.assertTrue(Path(path).is_file())
            self.assertEqual(llm.llama_install_problem(), "")

    def test_slow_version_is_no_problem_and_is_asked_again_later(self):
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(cmd, 10)
            return _run_ok(cmd)

        clock = [1000.0]
        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", run), \
                mock.patch.object(llm.time, "monotonic", lambda: clock[0]):
            self.assertEqual(llm.llama_server_problem("/x/llama-server"), "")
            self.assertEqual(llm._llama_server_version("/x/llama-server"), "unknown")
            self.assertEqual(len(calls), 1)                # not asked again at once
            clock[0] += llm._PROBE_RETRY_S + 1
            self.assertEqual(llm._llama_server_version("/x/llama-server"), "version: 10268 (abc)")
        self.assertEqual(len(calls), 2)


class TestNoOutputFailure(unittest.TestCase):

    def test_exit_code_is_named(self):
        llm._llama_probe_cache.clear()
        self.addCleanup(llm._llama_probe_cache.clear)
        run = lambda cmd, **k: subprocess.CompletedProcess(cmd, -9, stdout="", stderr="")
        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", run):
            problem = llm.llama_server_problem("/x/llama-server")
        self.assertIn("SIGKILL", problem)
        self.assertIn("out of memory", problem)


class TestCachePerPath(unittest.TestCase):

    def setUp(self):
        llm._llama_probe_cache.clear()
        llm._llama_version_thread = None
        self.addCleanup(llm._llama_probe_cache.clear)

    def _run(self, cmd, **k):
        if "bundled" in cmd[0]:
            return subprocess.CompletedProcess(cmd, -6, stdout="", stderr=_DYLD)
        return _run_ok(cmd)

    def test_broken_bundled_build_does_not_colour_a_custom_homebrew_path(self):
        bundled, brew = "/h/.cache/bundled/llama-server", "/opt/homebrew/bin/llama-server"
        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", self._run):
            self.assertTrue(llm.llama_server_problem(bundled))
            self.assertEqual(llm.llama_server_problem(brew), "")
            self.assertEqual(llm.llama_server_version_nowait(brew), "version: 10268 (abc)")
            self.assertTrue(llm.llama_server_problem(bundled))        # still remembered for its own path

    def test_invalidate_clears_the_answers(self):
        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", self._run):
            llm.llama_server_problem("/h/bundled/llama-server")
            self.assertTrue(llm._llama_probe_cache)
            llm.invalidate_llama_server_cache()
        self.assertFalse(llm._llama_probe_cache)

    def test_a_late_probe_of_the_old_path_does_not_answer_for_the_new_one(self):
        import threading
        release = threading.Event()

        def run(cmd, **k):
            if "bundled" in cmd[0]:
                release.wait(5)
                return subprocess.CompletedProcess(cmd, -6, stdout="", stderr=_DYLD)
            return _run_ok(cmd)

        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", run):
            self.assertIsNone(llm.llama_server_version_nowait("/h/bundled/llama-server"))   # probe A starts
            self.assertIsNone(llm.llama_server_version_nowait("/opt/homebrew/bin/llama-server"))   # A still runs
            release.set()
            llm._llama_version_thread.join(5)                                               # A ends late
            self.assertEqual(llm.llama_server_version_nowait("/opt/homebrew/bin/llama-server") or
                             (llm._llama_version_thread.join(5) or
                              llm.llama_server_version_nowait("/opt/homebrew/bin/llama-server")),
                             "version: 10268 (abc)")
            self.assertEqual(llm.llama_server_problem("/opt/homebrew/bin/llama-server"), "")
            self.assertTrue(llm.llama_server_problem("/h/bundled/llama-server"))


class TestOperatorAlwaysFinishes(unittest.TestCase):

    def _execute(self, download):
        import ast
        import textwrap
        import types
        src = (Path(llm.__file__).parent / "operators_llm.py").read_text(encoding="utf-8")
        cls = next(n for n in ast.parse(src).body
                   if isinstance(n, ast.ClassDef) and n.name == "_BFACW_OT_download_llama_server")
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "execute")
        fn.returns = None
        for a in fn.args.args:
            a.annotation = None
        ns = {}
        fake_llm = types.SimpleNamespace(download_llama_server=download, remove_llama_server=lambda: True,
                                         find_llama_server=lambda: None,
                                         get_state=lambda: types.SimpleNamespace(error=""))

        class _Thread:
            def __init__(self, target=None, daemon=None):
                self.target = target

            def start(self):
                self.target()

        bpy = types.SimpleNamespace(app=types.SimpleNamespace(timers=types.SimpleNamespace(
            register=lambda *a, **k: 1)))
        ns.update(get_llm_manager=lambda: fake_llm, threading=types.SimpleNamespace(Thread=_Thread), bpy=bpy,
                  _make_llama_download_poll=lambda op: None, __package__="pkg")
        exec(compile(ast.fix_missing_locations(ast.Module([fn], [])), "operators_llm", "exec"), ns)
        prefs = types.SimpleNamespace(llama_backend="auto")
        context = types.SimpleNamespace(
            preferences=types.SimpleNamespace(addons={"pkg": types.SimpleNamespace(preferences=prefs)}),
            window_manager=types.SimpleNamespace(modal_handler_add=lambda op: None))
        op = types.SimpleNamespace(force=False, _done=False, _error="", _latest_progress="", report=lambda *a: None)
        result = ns["execute"](op, context)
        return op, result

    def test_a_raising_download_still_sets_done(self):
        def boom(backend=None):
            raise tarfile.ReadError("not a gzip file")
        op, result = self._execute(boom)
        self.assertTrue(op._done)
        self.assertIn("not a gzip file", op._error)
        self.assertEqual(result, {"RUNNING_MODAL"})

    def test_a_failed_download_sets_done_with_the_error(self):
        op, _ = self._execute(lambda backend=None: None)
        self.assertTrue(op._done)
        self.assertEqual(op._error, "Download failed")


class TestPanelNeverBlocks(unittest.TestCase):

    def test_preferences_draw_only_uses_the_nowait_version_call(self):
        import ast
        src = (Path(llm.__file__).parent / "preferences.py").read_text(encoding="utf-8")
        called = [n.func.attr for n in ast.walk(ast.parse(src))
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
        self.assertNotIn("_llama_server_version", called)
        self.assertEqual(called.count("llama_server_version_nowait"), 2)

    def test_find_llama_server_path_never_probes_directly_on_macos(self):
        # _check_llama_version (called from find_llama_server) goes through the nowait call on macOS.
        import inspect
        src = inspect.getsource(llm._check_llama_version)
        self.assertIn("llama_server_version_nowait", src)


class TestKillReapsOurChild(unittest.TestCase):

    def test_waitpid_is_called_for_the_wait_loop(self):
        reaped = []
        alive = [True]

        def kill(pid, sig):
            if sig == 0 and not alive[0]:
                raise ProcessLookupError()

        def waitpid(pid, flags):
            reaped.append(pid)
            alive[0] = False            # reaping the zombie makes it vanish
            return (pid, 0)

        with mock.patch.object(pg.sys, "platform", "darwin"), mock.patch.object(pg.os, "kill", kill), \
                mock.patch.object(pg.os, "waitpid", waitpid), mock.patch.object(pg.os, "WNOHANG", 1, create=True):
            self.assertTrue(pg._wait_gone(4242, 1.0))
        self.assertEqual(reaped, [4242])


def _download_env(case, machine="arm64", platform="darwin"):
    """Context manager: a fresh bundled folder, a faked platform, no real network."""
    import contextlib

    @contextlib.contextmanager
    def cm():
        tmp = tempfile.mkdtemp()
        stack = contextlib.ExitStack()
        stack.callback(shutil.rmtree, tmp, True)
        stack.enter_context(mock.patch.object(llm.sys, "platform", platform))
        stack.enter_context(mock.patch.object(llm, "host_machine", lambda: machine))
        stack.enter_context(mock.patch.object(llm, "_get_bundled_llama_dir", lambda: Path(tmp)))
        stack.enter_context(mock.patch.object(llm, "_detect_gpu_backend", lambda: "cpu"))
        try:
            yield Path(tmp)
        finally:
            stack.close()
            llm._clear_download_state()
            llm._llama_install_problem = ""
    return cm()


class _Resp:
    """A urlopen response that hands out *data* and announces *length* bytes."""

    def __init__(self, data, length=None, fail_at_end=None):
        self._buf = io.BytesIO(data)
        self.headers = {"Content-Length": str(len(data) if length is None else length)}
        self._fail = fail_at_end

    def read(self, n=-1):
        chunk = self._buf.read(n)
        if not chunk and self._fail is not None:
            raise self._fail
        return chunk

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _urlopen(resp):
    return mock.patch.object(llm.urllib.request, "urlopen", lambda req, timeout=0: resp)


def _run_ok(*a, **k):
    return subprocess.CompletedProcess(a[0], 0, stdout="version: 10268 (abc)\n", stderr="")


class TestDownloadErrors(unittest.TestCase):

    def _fails(self, resp, expect):
        with _download_env(self) as root, _urlopen(resp), mock.patch.object(llm.subprocess, "run", _run_ok):
            self.assertIsNone(llm.download_llama_server(backend="cpu"))
            self.assertIn(expect, llm.get_state().error)
            self.assertFalse((root / "llama-cpu" / "llama-server").exists())   # nothing half-installed
            self.assertEqual(llm.get_state().download_progress, "")

    def test_short_read_against_content_length(self):
        data = _tar_bytes()
        self._fails(_Resp(data[:-100], length=len(data)), "cut off")

    def test_incomplete_read_exception(self):
        data = _tar_bytes()
        self._fails(_Resp(data[:50], fail_at_end=http.client.IncompleteRead(data[:50], 999)), "IncompleteRead")

    def test_not_a_tar_file(self):
        self._fails(_Resp(b"<html>rate limited</html>"), "not a gzip")

    def test_gzip_cut_off_inside_the_stream(self):
        data = _tar_bytes(extra=(("llama-b10268/big.dylib", os.urandom(200000)),))
        cut = data[:len(data) // 2]
        with _download_env(self) as root, _urlopen(_Resp(cut)):
            self.assertIsNone(llm.download_llama_server(backend="cpu"))
            self.assertTrue(llm.get_state().error)
            self.assertFalse((root / "llama-cpu" / "llama-server").exists())

    def test_filter_error_from_the_archive(self):
        def boom(*a, **k):
            raise tarfile.AbsoluteLinkError(tarfile.TarInfo("x"))
        with _download_env(self), _urlopen(_Resp(_tar_bytes())), \
                mock.patch.object(llm, "extract_llama_folder", boom):
            self.assertIsNone(llm.download_llama_server(backend="cpu"))
            self.assertTrue(llm.get_state().error)

    def test_archive_without_the_server(self):
        data = _tar_bytes(top="llama-b10268", extra=())
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            info = tarfile.TarInfo("llama-b10268/other")
            info.size = 1
            tf.addfile(info, io.BytesIO(b"x"))
        del data
        self._fails(_Resp(buf.getvalue()), "Could not find llama-server")

    def test_a_complete_download_installs_and_runs_version_once(self):
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            return _run_ok(cmd)

        with _download_env(self) as root, _urlopen(_Resp(_tar_bytes())), mock.patch.object(llm.subprocess, "run", run):
            path = llm.download_llama_server(backend="cpu")
            self.assertEqual(Path(path), root / "llama-cpu" / "llama-server")
            self.assertTrue((root / "llama-cpu" / "libllama-server-impl.dylib").is_file())
        self.assertEqual(calls, [[path, "--version"]])


class TestVerifyAfterUnpack(unittest.TestCase):

    def _download(self, run):
        with _download_env(self) as root, _urlopen(_Resp(_tar_bytes())), mock.patch.object(llm.subprocess, "run", run):
            result = llm.download_llama_server(backend="cpu")
            return result, (root / "llama-cpu").exists(), llm.get_state().error, llm.llama_install_problem()

    def test_binary_that_cannot_start_is_not_installed(self):
        def run(cmd, **k):
            return subprocess.CompletedProcess(cmd, -6, stdout="", stderr=_DYLD)
        result, folder_left, err, problem = self._download(run)
        self.assertIsNone(result)
        self.assertFalse(folder_left)                 # the broken build is gone: no "Installed"
        self.assertIn("cannot start", err)
        self.assertIn("older than 13.3", err)         # it is the pinned build: this Mac is too old
        self.assertIn("Symbol not found", err)        # the first line dyld printed
        self.assertEqual(problem, err)

    def test_other_failure_shows_the_first_line(self):
        def run(cmd, **k):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="\n\nbad CPU type in executable\nsecond\n")
        result, folder_left, err, _ = self._download(run)
        self.assertIsNone(result)
        self.assertFalse(folder_left)
        self.assertIn("bad CPU type in executable", err)
        self.assertNotIn("second", err)

    def test_cannot_be_run_at_all(self):
        def run(cmd, **k):
            raise PermissionError("Operation not permitted")
        result, folder_left, err, _ = self._download(run)
        self.assertIsNone(result)
        self.assertIn("Operation not permitted", err)

    def test_the_check_is_macos_only(self):
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            return _run_ok(cmd)

        with _download_env(self, machine="x86_64", platform="linux") as root, \
                _urlopen(_Resp(_tar_bytes(top="llama-b10154"))), mock.patch.object(llm.subprocess, "run", run):
            path = llm.download_llama_server(backend="cpu")
            self.assertEqual(Path(path), root / "llama-cpu" / "llama-server")
        self.assertEqual(calls, [])


class TestVersionProblem(unittest.TestCase):

    def setUp(self):
        self._reset()
        self.addCleanup(self._reset)

    @staticmethod
    def _reset():
        llm._llama_server_version_cache = ""
        llm._llama_probe_cache.clear()
        llm._llama_version_thread = None

    def test_an_existing_broken_install_is_reported(self):
        run = lambda cmd, **k: subprocess.CompletedProcess(cmd, -6, stdout="", stderr=_DYLD)
        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", run):
            self.assertTrue(llm.llama_server_problem("/x/llama-server").startswith(llm.NEEDS_NEWER_MACOS_MESSAGE))
            self.assertEqual(llm._llama_server_version("/x/llama-server"), "unknown")

    def test_a_working_binary_has_no_problem(self):
        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", _run_ok):
            self.assertEqual(llm.llama_server_problem("/x/llama-server"), "")
            self.assertEqual(llm._llama_server_version("/x/llama-server"), "version: 10268 (abc)")

    def test_other_platforms_report_no_problem(self):
        run = lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom")
        for platform in ("win32", "linux"):
            self._reset()
            with mock.patch.object(llm.sys, "platform", platform), mock.patch.object(llm.subprocess, "run", run):
                self.assertEqual(llm.llama_server_problem("/x/llama-server"), "")
                self.assertEqual(llm._llama_server_version("/x/llama-server"), "boom")

    def test_the_panel_call_does_not_wait_on_macos(self):
        started, release = [], __import__("threading").Event()

        def slow(cmd, **k):
            started.append(cmd)
            release.wait(5)
            return _run_ok(cmd)

        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", slow):
            t0 = time.monotonic()
            self.assertIsNone(llm.llama_server_version_nowait("/x/llama-server"))
            self.assertIsNone(llm.llama_server_version_nowait("/x/llama-server"))     # no second thread
            self.assertLess(time.monotonic() - t0, 1.0)
            release.set()
            llm._llama_version_thread.join(5)
            self.assertEqual(llm.llama_server_version_nowait("/x/llama-server"), "version: 10268 (abc)")
        self.assertEqual(len(started), 1)

    def test_find_llama_server_does_not_wait_on_macos(self):
        release = __import__("threading").Event()

        def slow(cmd, **k):
            release.wait(5)
            return _run_ok(cmd)

        with mock.patch.object(llm.sys, "platform", "darwin"), mock.patch.object(llm.subprocess, "run", slow):
            t0 = time.monotonic()
            llm._check_llama_version("/x/llama-server")
            self.assertLess(time.monotonic() - t0, 1.0)
            release.set()
            llm._llama_version_thread.join(5)

    def test_windows_still_asks_directly(self):
        with mock.patch.object(llm.sys, "platform", "win32"), mock.patch.object(llm.subprocess, "run", _run_ok):
            self.assertEqual(llm.llama_server_version_nowait("C:/x/llama-server.exe"), "version: 10268 (abc)")


class TestLaunchEnvironment(unittest.TestCase):

    def test_posix_launch_passes_env_and_windows_still_does(self):
        # The Popen call of start_local_llama, read from its source: the POSIX branch had no env=.
        import ast
        src = (Path(llm.__file__)).read_text(encoding="utf-8")
        calls = [n for n in ast.walk(ast.parse(src))
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "Popen"
                 and any(k.arg == "stdout" for k in n.keywords)]
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertIn("env", [k.arg for k in call.keywords])

    def test_started_with_the_token_and_cache_dirs_on_macos(self):
        from tests.test_local_server_543 import TestStartLocalLlama

        seen = {}

        class _Proc:
            pid = 4242
            returncode = None

            def __init__(self, args, **kw):
                seen.update(kw)
                self.args = list(args)

            def poll(self):
                return None

        case = TestStartLocalLlama("test_ticked_kv_quant_reaches_the_command_line")
        case.setUp()
        self.addCleanup(case.doCleanups)
        llm_m = case.llm
        cfg = llm_m.get_config()
        cfg.hf_token = "hf_secret"
        llm_m.set_config(cfg)
        with mock.patch.object(llm_m.sys, "platform", "darwin"), mock.patch.object(llm_m.subprocess, "Popen", _Proc):
            proc = llm_m.start_local_llama()
        self.assertIsNotNone(proc, llm_m.get_state().error)
        self.assertEqual(seen["env"]["HF_TOKEN"], "hf_secret")
        self.assertTrue(seen["start_new_session"])
        seen["stdout"].close()                  # the log file the fake server was handed
        llm_m._llama_process = None


class TestPortHolder(unittest.TestCase):

    def test_macos_uses_lsof(self):
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"4242\n4243\n4242\n", stderr=b"")

        with mock.patch.object(pg.sys, "platform", "darwin"), mock.patch.object(pg.subprocess, "run", run):
            self.assertEqual(pg.pids_listening(8080), [4242, 4243])
        self.assertEqual(calls[0][0], "lsof")
        self.assertIn("-iTCP:8080", calls[0])
        self.assertIn("-sTCP:LISTEN", calls[0])
        self.assertEqual(len(calls), 1)

    def test_macos_without_lsof_finds_nobody(self):
        def run(cmd, **k):
            raise FileNotFoundError("lsof")
        with mock.patch.object(pg.sys, "platform", "darwin"), mock.patch.object(pg.subprocess, "run", run):
            self.assertEqual(pg.pids_listening(8080), [])

    def test_linux_keeps_fuser(self):
        calls = []

        def run(cmd, **k):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=b"8080/tcp:  555 556\n", stderr=b"")

        with mock.patch.object(pg.sys, "platform", "linux"), mock.patch.object(pg.subprocess, "run", run):
            self.assertEqual(pg.pids_listening(8080), [555, 556])
        self.assertEqual(calls[0][0], "fuser")


class TestKillEscalation(unittest.TestCase):

    def _kill(self, alive_after_term):
        sent = []
        clock = [0.0]

        def kill(pid, sig):
            sent.append(sig)
            if sig == 0 and not alive_after_term(len(sent), clock[0]):
                raise ProcessLookupError()

        def mono():
            return clock[0]

        def sleep(s):
            clock[0] += s

        with mock.patch.object(pg.sys, "platform", "darwin"), mock.patch.object(pg.os, "kill", kill), \
                mock.patch("time.monotonic", mono), mock.patch("time.sleep", sleep):
            pg._kill(4242)
        return sent, clock[0]

    def test_a_server_that_ends_after_sigterm_is_not_killed(self):
        sent, _ = self._kill(lambda n, t: t < 0.5)
        self.assertEqual(sent[0], 15)
        self.assertNotIn(9, sent)

    def test_a_server_that_ignores_sigterm_gets_sigkill_after_the_wait(self):
        sent, waited = self._kill(lambda n, t: True)
        self.assertEqual(sent[0], 15)
        self.assertEqual(sent[-1], 9)
        self.assertGreaterEqual(waited, pg._TERM_GRACE_S)

    def test_windows_still_uses_taskkill(self):
        calls = []
        with mock.patch.object(pg.sys, "platform", "win32"), \
                mock.patch.object(pg.subprocess, "run", lambda cmd, **k: calls.append(cmd)), \
                mock.patch.object(pg.os, "kill", side_effect=AssertionError("os.kill on Windows")):
            pg._kill(4242)
        self.assertEqual(calls[0][:3], ["taskkill", "/f", "/t"])


class TestSearchFolders(unittest.TestCase):

    def setUp(self):
        llm._find_llama_server_checked = False
        llm._find_llama_server_cache = None
        self.addCleanup(llm.invalidate_llama_server_cache)
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), True)

    def _find(self, platform, present):
        cfg = llm.LLMConfig(llama_source="bundled", llama_backend="cpu")
        with mock.patch.object(llm.sys, "platform", platform), \
                mock.patch.object(llm, "_get_bundled_llama_dir", lambda: self.tmp), \
                mock.patch.object(llm.shutil, "which", lambda n: None), \
                mock.patch.object(llm.os.path, "isfile", lambda p: str(p).replace("\\", "/") in present), \
                mock.patch.object(llm, "_check_llama_version", lambda p: None), \
                mock.patch.object(llm, "get_config", lambda: cfg), \
                mock.patch.object(llm, "_config", cfg):
            llm.invalidate_llama_server_cache()
            return llm.find_llama_server()

    def test_homebrew_folders_on_macos(self):
        self.assertEqual(self._find("darwin", {"/opt/homebrew/bin/llama-server"}), "/opt/homebrew/bin/llama-server")
        self.assertEqual(self._find("darwin", {"/usr/local/bin/llama-server"}), "/usr/local/bin/llama-server")

    def test_apple_silicon_folder_wins(self):
        both = {"/opt/homebrew/bin/llama-server", "/usr/local/bin/llama-server"}
        self.assertEqual(self._find("darwin", both), "/opt/homebrew/bin/llama-server")

    def test_other_platforms_do_not_look_there(self):
        for platform in ("linux", "win32"):
            self.assertIsNone(self._find(platform, {"/opt/homebrew/bin/llama-server"}))


class TestKeepLogs(unittest.TestCase):

    def _remove(self, platform):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(tmp), True)
        for name in ("llama-server.log", "llama-server.prev.log", "other.txt"):
            (tmp / name).write_text("x")
        (tmp / "llama-cpu").mkdir()
        (tmp / "llama-cpu" / "llama-server").write_text("x")
        with mock.patch.object(llm.sys, "platform", platform), mock.patch.object(llm, "_get_bundled_llama_dir", lambda: tmp):
            llm.remove_llama_server()
        return sorted(p.name for p in tmp.iterdir())

    def test_macos_keeps_both_logs(self):
        self.assertEqual(self._remove("darwin"), ["llama-server.log", "llama-server.prev.log"])

    def test_windows_removes_everything_as_before(self):
        self.assertEqual(self._remove("win32"), [])


if __name__ == "__main__":
    unittest.main()
