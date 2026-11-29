# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Restart pressed during a Start never launches a second Local server (#712).

Before: Restart pressed between "Start pressed" and "llama-server launched" started a
second server (a crashed server's handle made Restart start one itself, #670), and two
launches raced for the port and the graphics memory.  Now

1. ``llm_manager.start_local_llama`` runs one launch at a time: a call while another is
   under way launches nothing and returns ``None`` with ``START_BUSY_ERROR``; the mark is
   cleared on every way out (success, failure, exception).
2. Restart refuses while a launch is under way (one line, nothing stopped, status kept);
   once the server has launched (loading), Restart works as before: one stop, one start.
3. A start that finds another start busy does not show an error: the other one ends the status.

Stand-ins only: no llama-server, no model, no Blender.  Run with::

    python -m unittest tests.test_restart_during_start_712 -v
"""

__all__ = ()

import importlib.util
import os
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_restart_564 as _base  # noqa: E402

_LLM = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker" / "llm_manager.py"


def _load_manager() -> types.ModuleType:
    spec = importlib.util.spec_from_file_location("llm_manager_712", _LLM)
    module = importlib.util.module_from_spec(spec)
    sys.modules["llm_manager_712"] = module
    spec.loader.exec_module(module)
    return module


class _FakePopen:
    made: list = []

    def __init__(self, *args, **kwargs) -> None:
        self.pid = 5000 + len(_FakePopen.made)
        if args and "--port" in args[0]:      # a server launch, not the "--help" probe
            _FakePopen.made.append(self)

    def poll(self):
        return None


class TestOneLaunchAtATime(unittest.TestCase):
    """The real ``start_local_llama`` with stand-ins for the binary, the model and the process."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.model = Path(tmp.name) / "m.gguf"
        self.model.write_bytes(b"GGUF")
        self.m = _load_manager()
        _FakePopen.made = []
        self.gate = threading.Event()       # holds the first launch before its Popen
        self.inside = threading.Event()
        self.block = True

        def find_exe():
            if self.block:
                self.inside.set()
                self.assertTrue(self.gate.wait(10))
            return "llama-server.exe"

        patches = [
            mock.patch.object(self.m, "find_llama_server", find_exe),
            mock.patch.object(self.m.subprocess, "Popen", _FakePopen),
            mock.patch.object(self.m, "_find_free_port", lambda port, *a, **k: port),
            mock.patch.object(self.m, "_llama_server_version", lambda exe: "test"),
            mock.patch.object(self.m, "check_model_file_integrity", lambda p: ""),
            mock.patch.object(self.m, "_detect_gpu_backend", lambda: "cpu"),
            mock.patch.object(self.m, "_process_guard", mock.MagicMock()),
            mock.patch.object(self.m, "_llama_server_log_path", lambda: Path(tmp.name) / "log.txt"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _first_start_in_a_thread(self) -> threading.Thread:
        result: list = []
        t = threading.Thread(target=lambda: result.append(self.m.start_local_llama(model_path=str(self.model))))
        t.result = result       # type: ignore[attr-defined]
        t.start()
        self.assertTrue(self.inside.wait(10))
        return t

    def test_a_second_start_during_the_first_launches_nothing(self):
        first = self._first_start_in_a_thread()
        try:
            self.assertTrue(self.m.start_in_progress())
            self.assertIsNone(self.m.start_local_llama(model_path=str(self.model)))
            self.assertEqual(self.m.get_state().error, self.m.START_BUSY_ERROR)
        finally:
            self.gate.set()
            first.join(10)
        self.assertEqual(len(_FakePopen.made), 1)       # one server, not two
        self.assertIs(first.result[0], _FakePopen.made[0])
        self.assertFalse(self.m.start_in_progress())

    def test_the_mark_is_gone_after_a_launch_and_a_running_server_is_still_refused(self):
        self.block = False
        proc = self.m.start_local_llama(model_path=str(self.model))
        self.assertIsNotNone(proc)
        self.assertFalse(self.m.start_in_progress())
        self.assertIsNone(self.m.start_local_llama(model_path=str(self.model)))
        self.assertEqual(self.m.get_state().error, "llama-server is already running")
        self.assertEqual(len(_FakePopen.made), 1)

    def test_a_failed_start_leaves_no_mark_and_the_next_start_works(self):
        self.block = False
        with mock.patch.object(self.m, "find_llama_server", lambda: ""), \
                mock.patch.object(self.m, "invalidate_llama_server_cache", lambda: None):
            self.assertIsNone(self.m.start_local_llama(model_path=str(self.model)))
        self.assertFalse(self.m.start_in_progress())
        self.assertIsNotNone(self.m.start_local_llama(model_path=str(self.model)))

    def test_a_start_that_raises_leaves_no_mark(self):
        self.block = False
        with mock.patch.object(self.m, "_start_local_llama", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.m.start_local_llama()
        self.assertFalse(self.m.start_in_progress())
        self.assertIsNotNone(self.m.start_local_llama(model_path=str(self.model)))

    def test_a_start_stopped_before_it_launched_leaves_no_mark(self):
        """Stop while a launch is under way: the launch ends, the mark goes, Start works again."""
        first = self._first_start_in_a_thread()
        self.m.stop_local_llama()
        self.gate.set()
        first.join(10)
        self.assertFalse(self.m.start_in_progress())
        self.m.stop_local_llama()
        self.block = False
        self.assertIsNotNone(self.m.start_local_llama(model_path=str(self.model)))


class _Fake(_base._FakeLlm):
    """The stand-in manager of the restart tests, with the launch mark and the one-at-a-time rule."""
    START_BUSY_ERROR = "llama-server is already starting"

    def __init__(self) -> None:
        super().__init__()
        self.launching = False
        self.error = ""
        self.double_launches = 0
        self.stops = 0

    def start_in_progress(self) -> bool:
        return self.launching

    def get_state(self):
        st = super().get_state()
        st.error = self.error
        return st

    def stop_local_llama(self) -> None:
        self.stops += 1
        super().stop_local_llama()

    def start_local_llama(self, model_path=None, port=None, allow_download=False):
        alive = self.proc is not None and self.proc.poll() is None
        if self.launching:
            self.error = self.START_BUSY_ERROR
            return None
        if alive:
            self.double_launches += 1       # a second live server: what must never happen
            self.error = "llama-server is already running"
            return None
        self.error = ""
        return super().start_local_llama(model_path, port, allow_download)


class _Case(_base._RestartCase):

    def blender(self, mode: str = "LOCAL_LLM") -> _base._Blender:
        orig = _base._FakeLlm
        _base._FakeLlm = _Fake          # the harness builds its manager stand-in by this name
        try:
            return super().blender(mode)
        finally:
            _base._FakeLlm = orig


class TestRestartDuringStart(_Case):

    def _crashed_and_starting(self) -> _base._Blender:
        """A crashed server's handle is kept (#670), and a Start is before its launch."""
        b = self.blender("LOCAL_LLM")
        b.start()
        b.run_timers()                  # the start's own status updates
        b.llm.proc.alive = False
        b.llm.launching = True
        b.props.chat_status = "Starting LLM backend..."
        return b

    def test_restart_before_the_launch_is_refused_and_starts_nothing(self):
        b = self._crashed_and_starting()
        starts = len(b.llm.starts)
        b.reports.clear()
        b._run_op("BFACW_OT_agent_restart", {})
        b.run_timers()
        self.assertEqual(len(b.llm.starts), starts)
        self.assertEqual(b.llm.stops, 0)                    # nothing was stopped either
        self.assertEqual(b.ops_calls.count("BFACW_OT_agent_start"), 1)     # only the first Start
        self.assertFalse(b.timers.is_registered(b.ns["_restart_timer"]))
        self.assertTrue(b.ac._agent_state.mcp_server_running)
        self.assertEqual(b.props.chat_status, "Starting LLM backend...")   # still true
        self.assertEqual(len(b.reports), 1)                 # one line
        self.assertIn("still starting", b.reports[0][1])
        self.assertEqual(b.llm.double_launches, 0)

    def test_restart_pressed_twice_is_refused_twice_without_leaving_anything(self):
        b = self._crashed_and_starting()
        for _ in range(2):
            b._run_op("BFACW_OT_agent_restart", {})
        self.assertEqual(b.timers.queue.count(b.ns["_restart_timer"]), 0)
        self.assertEqual(b.llm.stops, 0)

    def test_restart_works_again_once_the_launch_ended(self):
        b = self._crashed_and_starting()
        b._run_op("BFACW_OT_agent_restart", {})             # refused
        b.llm.launching = False                             # the Start failed or was stopped
        b.restart()                                         # nothing left over: the #670 path
        self.assertEqual(len(b.llm.starts), 2)
        self.assertTrue(b.llm.proc.alive)
        self.assertEqual(b.props.chat_status, "Connected")
        b.restart()                                         # and once more
        self.assertEqual(len(b.llm.starts), 3)
        self.assertEqual(b.llm.double_launches, 0)

    def test_restart_while_the_server_loads_stops_it_once_and_starts_one(self):
        b = self.blender("LOCAL_LLM")
        b.start()                       # launched; the server is alive (loading, not ready)
        b.restart()
        self.assertEqual(b.llm.stops, 1)                    # Restart's one stop
        self.assertEqual(len(b.llm.starts), 2)
        self.assertEqual(b.llm.double_launches, 0)
        self.assertTrue(b.llm.proc.alive)
        self.assertEqual(b.props.chat_status, "Connected")
        self.assertNotIn("already running", b.props.chat_status)

    def test_a_start_that_finds_another_start_busy_shows_no_error(self):
        """Start pressed while a Restart's start (or a Start) launches: the other one owns the status."""
        b = self.blender("LOCAL_LLM")
        b.llm.launching = True
        b.start()
        b.run_timers()
        self.assertEqual(b.llm.starts, [])
        self.assertFalse(b.props.chat_status.startswith("Error"))
        self.assertNotIn("already", b.props.chat_status)
        self.assertEqual(b.props.chat_status, "Starting LLM backend...")

    def test_a_start_that_finds_the_server_running_shows_no_error_either(self):
        b = self.blender("LOCAL_LLM")
        b.start()
        b.llm.proc.alive = True
        with mock.patch.object(b.llm, "get_state", lambda: types.SimpleNamespace(
                is_running=False, error="llama-server is already running", download_active=False)):
            b.start()
        self.assertFalse(b.props.chat_status.startswith("Error"))

    def test_a_real_start_error_is_still_shown(self):
        b = self.blender("LOCAL_LLM")
        b.llm.start_local_llama = lambda **kw: setattr(b.llm, "error", "llama-server not found") or None
        b.start()
        b.run_timers()
        self.assertEqual(b.props.chat_status, "Error: llama-server not found")


class TestSource(unittest.TestCase):

    def test_the_hot_file_hunks_are_the_two_guards(self):
        src = (_base._ADDON / "ui_chat.py").read_text(encoding="utf-8")
        self.assertEqual(src.count("start_in_progress()"), 1)
        self.assertEqual(src.count("START_BUSY_ERROR"), 1)


if __name__ == "__main__":
    unittest.main()
