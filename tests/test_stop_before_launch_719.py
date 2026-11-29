# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Stop Coworker pressed before llama-server has launched cancels that start (#719).

Before: Stop pressed in a Start's first phase (the version, help and graphics probes, up to ~45 s
cold) had no process to stop, so the start carried on, launched the server, and the status went
"Stopped" -> "Loading model..." -> "Connected" with the bridge and MCP down.  Now

1. ``llm_manager.stop_local_llama`` counts every Stop under the manager's lock; a start remembers the
   count it began under and, under the same lock just before the Popen, launches nothing if it moved
   (a count, not a flag: there is nothing to clear, so a Start after a Stop is never cancelled).
2. A start on a thread takes its count on the button's thread (``stop_token()``), so a Stop that lands
   before the thread reaches the launch still cancels it.
3. The check, the Popen and the storing of the handle are one step under the lock: a Stop that lands
   in between finds the process and stops it.
4. A cancelled start sets no error and no status; a chat Start following another start ends quietly
   when that start was cancelled.

Stand-ins only: no llama-server, no model, no Blender.  Run with::

    python -m unittest tests.test_stop_before_launch_719 -v
"""

__all__ = ()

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
import test_restart_during_start_712 as _t712  # noqa: E402


class _Proc:
    made: list = []

    def __init__(self, args, **kwargs) -> None:
        self.pid = 8000 + len(_Proc.made)
        self.alive = True
        self.args = args
        if "--port" in args:      # a server launch, not the "--help" probe
            _Proc.made.append(self)
        if _Proc.in_popen is not None:
            _Proc.in_popen()

    in_popen = None

    def poll(self):
        return None if self.alive else 1

    def terminate(self) -> None:
        self.alive = False

    def kill(self) -> None:
        self.alive = False

    def wait(self, timeout=None) -> int:
        return 0


class _Real(unittest.TestCase):
    """The real ``llm_manager`` with stand-ins for the binary, the model and the process."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.model = self.tmp / "m.gguf"
        self.model.write_bytes(b"GGUF")
        self.m = _t712._load_manager()
        _Proc.made = []
        _Proc.in_popen = None
        self.gate = threading.Event()
        self.inside = threading.Event()
        self.block = True

        def find_exe():
            if self.block:
                self.inside.set()
                self.assertTrue(self.gate.wait(10))
            return "llama-server.exe"

        sub = types.SimpleNamespace(**{k: getattr(__import__("subprocess"), k) for k in
                                       ("DEVNULL", "TimeoutExpired", "run", "PIPE")}, Popen=_Proc)
        for p in [
            mock.patch.object(self.m, "find_llama_server", find_exe),
            mock.patch.object(self.m, "subprocess", sub),
            mock.patch.object(self.m, "_find_free_port", lambda port, *a, **k: port),
            mock.patch.object(self.m, "_llama_server_version", lambda exe: "test"),
            mock.patch.object(self.m, "_server_supported_flags", lambda exe: None),
            mock.patch.object(self.m, "check_model_file_integrity", lambda p: ""),
            mock.patch.object(self.m, "_detect_gpu_backend", lambda: "cpu"),
            mock.patch.object(self.m, "_process_guard", mock.MagicMock(kill_own=lambda *a: 0,
                                                                       reap_orphans=lambda: 0)),
            mock.patch.object(self.m, "_llama_server_log_path", lambda: self.tmp / "log.txt"),
        ]:
            p.start()
            self.addCleanup(p.stop)

    def _start_in_thread(self, **kw) -> threading.Thread:
        result: list = []
        t = threading.Thread(target=lambda: result.append(
            (self.m.start_local_llama(model_path=str(self.model), **kw), self.m.last_start_was_cancelled())))
        t.result = result       # type: ignore[attr-defined]
        t.start()
        return t

    def _start_now(self, **kw):
        self.block = False
        return self.m.start_local_llama(model_path=str(self.model), **kw)


class TestStopCancelsAStartThatHasNotLaunched(_Real):

    def test_stop_in_the_first_phase_launches_nothing_and_leaves_no_mark_or_error(self):
        t = self._start_in_thread()
        self.assertTrue(self.inside.wait(10))
        self.assertTrue(self.m.start_in_progress())
        self.m.stop_local_llama()
        self.gate.set()
        t.join(10)
        self.assertEqual(_Proc.made, [])                    # no server
        self.assertEqual(t.result, [(None, True)])          # cancelled, not failed
        self.assertFalse(self.m.start_in_progress())
        self.assertEqual(self.m.get_state().error, "")
        self.assertFalse(self.m.get_state().is_running)
        self.assertIsNone(self.m.get_llama_process())

    def test_a_start_pressed_after_that_stop_works(self):
        t = self._start_in_thread()
        self.assertTrue(self.inside.wait(10))
        self.m.stop_local_llama()
        self.gate.set()
        t.join(10)
        proc = self._start_now()
        self.assertIsNotNone(proc)
        self.assertFalse(self.m.last_start_was_cancelled())
        self.assertEqual(len(_Proc.made), 1)

    def test_a_stop_with_nothing_starting_leaves_no_cancel_behind(self):
        self.m.stop_local_llama()
        self.m.stop_local_llama()
        self.assertIsNotNone(self._start_now())             # no stale flag
        self.assertEqual(len(_Proc.made), 1)

    def test_stop_before_the_start_thread_reached_the_launch(self):
        """The few milliseconds between the Start button and its thread: the button's thread took the
        token, Stop landed, then the thread reached the launch."""
        tok = self.m.stop_token()
        self.m.stop_local_llama()
        self.block = False
        self.assertIsNone(self.m.start_local_llama(model_path=str(self.model), stop_token=tok))
        self.assertTrue(self.m.last_start_was_cancelled())
        self.assertFalse(self.m.last_start_was_busy())
        self.assertEqual(_Proc.made, [])
        self.assertFalse(self.m.start_in_progress())
        self.assertEqual(self.m.get_state().error, "")

    def test_a_token_taken_after_the_stop_is_not_cancelled(self):
        self.m.stop_local_llama()
        tok = self.m.stop_token()                           # Restart's start, or a Start after Stop
        self.assertIsNotNone(self._start_now(stop_token=tok))

    def test_restarts_own_stop_then_start_launches(self):
        """Restart stops, then (0.5 s later) its Start takes its token and launches: not cancelled."""
        self.m.stop_local_llama()
        tok = self.m.stop_token()
        self.assertIsNotNone(self._start_now(stop_token=tok))
        self.assertEqual(len(_Proc.made), 1)

    def test_stop_right_before_the_check_cancels(self):
        """A Stop that lands at the last step before the check (the log file's path is read just
        before it) is counted by it."""
        self.block = False
        real = self.m._llama_server_log_path
        with mock.patch.object(self.m, "_llama_server_log_path",
                               lambda: (self.m.stop_local_llama(), real())[1]):
            self.assertIsNone(self.m.start_local_llama(model_path=str(self.model)))
        self.assertTrue(self.m.last_start_was_cancelled())
        self.assertEqual(_Proc.made, [])

    def test_stop_after_the_launch_during_the_load_works_as_before(self):
        proc = self._start_now()
        self.assertTrue(proc.alive)
        self.m.stop_local_llama()
        self.assertFalse(proc.alive)
        self.assertTrue(self.m.stopped_by_user(proc))
        self.assertIsNone(self.m.get_llama_process())
        self.assertIsNotNone(self._start_now())             # and Start works again

    def test_a_cancelled_busy_call_is_cancelled_not_busy(self):
        t = self._start_in_thread()
        self.assertTrue(self.inside.wait(10))
        tok = self.m.stop_token()
        self.m.stop_local_llama()
        self.assertIsNone(self.m.start_local_llama(model_path=str(self.model), stop_token=tok))
        self.assertTrue(self.m.last_start_was_cancelled())
        self.assertFalse(self.m.last_start_was_busy())
        self.gate.set()
        t.join(10)

    def test_a_cancelled_start_does_not_hold_a_new_start_back_nor_clear_its_mark(self):
        """Stop, then Start at once, while the first start is still in its first phase: the new start is
        not "busy", launches once, and the old one ending later does not clear the new one's mark."""
        t = self._start_in_thread()
        self.assertTrue(self.inside.wait(10))
        self.m.stop_local_llama()
        self.assertFalse(self.m.start_in_progress())        # the doomed start does not count (Restart works)
        gate1, gate2 = self.gate, threading.Event()
        self.gate = gate2
        self.inside.clear()
        t2 = self._start_in_thread()                        # a Start after the Stop
        self.assertTrue(self.inside.wait(10))
        self.assertTrue(self.m.start_in_progress())
        gate2.set()
        t2.join(10)
        self.assertEqual(len(_Proc.made), 1)
        self.assertFalse(self.m.start_in_progress())
        self.assertFalse(t2.result[0][1])                   # not cancelled
        gate1.set()                                         # the cancelled one ends now
        t.join(10)
        self.assertEqual(t.result[0][1], True)
        self.assertEqual(len(_Proc.made), 1)

    def test_the_stop_count_helpers(self):
        tok = self.m.stop_token()
        self.assertFalse(self.m.stop_requested_since(tok))
        self.m.stop_local_llama()
        self.assertTrue(self.m.stop_requested_since(tok))
        self.assertFalse(self.m.stop_requested_since(self.m.stop_token()))


class TestPopenOutsideTheLock(_Real):
    """#719 review: the Popen runs outside ``_lock`` (the UI thread takes it to draw); a Stop that lands
    during it is caught when the handle is stored."""

    def test_a_stop_during_a_slow_popen_ends_with_no_process_alive_and_no_handle(self):
        self.block = False
        in_popen = threading.Event()
        release = threading.Event()

        def hook():
            if len(_Proc.made) == 1 and not in_popen.is_set():
                in_popen.set()
                self.assertTrue(release.wait(10))
        _Proc.in_popen = hook
        t = self._start_in_thread()
        self.assertTrue(in_popen.wait(10))
        self.m.stop_local_llama()               # does not wait for the Popen; cannot see the process yet
        self.assertIsNone(self.m.get_llama_process())
        release.set()
        t.join(10)
        self.assertEqual(t.result, [(None, True)])
        self.assertEqual(len(_Proc.made), 1)
        self.assertFalse(_Proc.made[0].alive)           # stopped by the start itself
        self.assertTrue(self.m.stopped_by_user(_Proc.made[0]))
        self.assertIsNone(self.m.get_llama_process())
        self.assertFalse(self.m.start_in_progress())
        self.assertFalse(self.m.get_state().is_running)
        self.assertEqual(self.m.get_state().error, "")
        self.m._process_guard.bind_to_parent.assert_not_called()

    def test_the_ui_thread_never_waits_for_a_slow_popen(self):
        self.block = False
        import time
        _Proc.in_popen = lambda: time.sleep(0.5) if len(_Proc.made) == 1 else None
        waits: list = []
        stop = [False]

        def ui():
            while not stop[0]:
                t0 = time.perf_counter()
                self.m.get_state()
                waits.append(time.perf_counter() - t0)
                time.sleep(0.001)
        u = threading.Thread(target=ui, daemon=True)
        u.start()
        try:
            proc = self.m.start_local_llama(model_path=str(self.model))
        finally:
            stop[0] = True
            u.join(5)
        self.assertIsNotNone(proc)
        self.assertGreater(len(waits), 50)
        self.assertLess(max(waits), 0.1)        # main with a 0.5 s Popen: 0.2 ms; under the lock: ~500 ms
        self.assertTrue(self.m._lock.acquire(False))
        self.m._lock.release()

    def _popen_raises(self, exc) -> None:
        self.block = False

        def boom():
            raise exc
        _Proc.in_popen = boom
        res = self.m.start_local_llama(model_path=str(self.model))
        self.assertIsNone(res)
        self.assertFalse(self.m.start_in_progress())
        self.assertTrue(self.m._lock.acquire(False))        # the lock is free
        self.m._lock.release()
        _Proc.in_popen = None
        self.assertIsNotNone(self.m.start_local_llama(model_path=str(self.model)))

    def test_popen_raising_oserror_leaves_the_lock_free_and_the_mark_cleared(self):
        self._popen_raises(OSError("blocked by a scanner"))

    def test_popen_raising_valueerror_leaves_the_lock_free_and_the_mark_cleared(self):
        with self.assertRaises(ValueError):
            self.block = False

            def boom():
                raise ValueError("bad args")
            _Proc.in_popen = boom
            self.m.start_local_llama(model_path=str(self.model))
        self.assertFalse(self.m.start_in_progress())
        self.assertTrue(self.m._lock.acquire(False))
        self.m._lock.release()
        _Proc.in_popen = None
        self.assertIsNotNone(self.m.start_local_llama(model_path=str(self.model)))


class TestCancelledStartLeavesTheLogs(_Real):

    def test_a_cancelled_start_does_not_rotate_or_truncate_the_logs(self):
        log = self.tmp / "log.txt"
        prev = self.tmp / "llama-server.prev.log"
        log.write_text("the crash of the last launch")
        prev.write_text("older")
        with mock.patch.object(self.m, "_rotate_llama_server_log", wraps=self.m._rotate_llama_server_log) as rot:
            tok = self.m.stop_token()
            self.m.stop_local_llama()
            self.block = False
            self.assertIsNone(self.m.start_local_llama(model_path=str(self.model), stop_token=tok))
            self.block = True
            t = self._start_in_thread()             # and one that is cancelled in its first phase
            self.assertTrue(self.inside.wait(10))
            self.m.stop_local_llama()
            self.gate.set()
            t.join(10)
            rot.assert_not_called()
        self.assertEqual(log.read_text(), "the crash of the last launch")
        self.assertEqual(prev.read_text(), "older")
        self.assertEqual(_Proc.made, [])


class TestChatStartEndToEnd(_Real):
    """The chat operators' own source over the real manager and real threads (stand-ins below it)."""

    def _blender(self) -> _base._Blender:
        m = self.m
        m.check_local_model_ready = lambda p=None: (True, None)
        m.cfg = m._config

        def wait_until_ready(timeout=60.0, proc=None):
            return proc is not None and proc.poll() is None and not m.stopped_by_user(proc)
        m.wait_until_ready = wait_until_ready
        orig = _base._FakeLlm
        _base._FakeLlm = lambda: m
        try:
            b = _base._Blender(mode="LOCAL_LLM", offset=_base._free_port() - 9876, model=str(self.model))
        finally:
            _base._FakeLlm = orig
        self.addCleanup(b.close)
        b.ns["threading"] = threading
        return b

    def _settle(self, b, threads_before):
        for _ in range(60):
            threading.Event().wait(0.05)
            b.run_timers()
            if not [t for t in threading.enumerate() if t not in threads_before and t.daemon]:
                break
        b.run_timers()

    def test_stop_during_the_first_phase_keeps_stopped_and_launches_nothing(self):
        b = self._blender()
        before = set(threading.enumerate())
        b._run_op("BFACW_OT_agent_start", {})
        self.assertTrue(self.inside.wait(10))
        b._run_op("BFACW_OT_agent_stop", {})
        self.assertEqual(b.props.chat_status, "Stopped")
        self.gate.set()
        self._settle(b, before)
        self.assertEqual(b.props.chat_status, "Stopped")
        self.assertEqual(_Proc.made, [])
        self.assertFalse(b.ac._agent_state.mcp_server_running)
        self.assertFalse(self.m.start_in_progress())

    def test_stop_then_start_at_once_connects(self):
        b = self._blender()
        before = set(threading.enumerate())
        b._run_op("BFACW_OT_agent_start", {})
        self.assertTrue(self.inside.wait(10))
        b._run_op("BFACW_OT_agent_stop", {})
        self.block = False
        b._run_op("BFACW_OT_agent_start", {})       # while the first thread is still in its first phase
        self.gate.set()
        self._settle(b, before)
        self.assertEqual(b.props.chat_status, "Connected")
        self.assertEqual(len(_Proc.made), 1)        # the first start launched nothing; the second did
        self.assertTrue(_Proc.made[0].alive)

    def test_stop_in_the_gap_before_the_start_thread_runs(self):
        b = self._blender()
        deferred: list = []

        class _Deferred:
            def __init__(self, target=None, daemon=None, name=None) -> None:
                self.target = target

            def start(self) -> None:
                deferred.append(self.target)
        b.ns["threading"] = types.SimpleNamespace(Thread=_Deferred)
        self.block = False
        b._run_op("BFACW_OT_agent_start", {})       # its thread is made, not yet running
        b.ns["threading"] = threading
        b._run_op("BFACW_OT_agent_stop", {})
        for target in deferred:
            target()                                # the thread reaches the launch after Stop
        b.run_timers()
        self.assertEqual(_Proc.made, [])
        self.assertEqual(b.props.chat_status, "Stopped")

    def test_restart_in_the_gap_stops_that_start_and_says_the_server_is_off(self):
        """Restart's own stop is a Stop: a Start whose thread has not reached the launch is cancelled
        (it used to launch anyway, behind Restart's back). Restart found no server running before it,
        so its own start loads none, and the status says so truthfully."""
        b = self._blender()
        deferred: list = []

        class _Deferred:
            def __init__(self, target=None, daemon=None, name=None) -> None:
                self.target = target

            def start(self) -> None:
                deferred.append(self.target)
        b.ns["threading"] = types.SimpleNamespace(Thread=_Deferred)
        self.block = False
        b._run_op("BFACW_OT_agent_start", {})
        b._run_op("BFACW_OT_agent_restart", {})
        b.ns["threading"] = types.SimpleNamespace(Thread=_base._SyncThread)
        for target in deferred:
            target()
        b.run_timers()
        self.assertEqual(_Proc.made, [])
        self.assertTrue(b.props.chat_status.startswith("Local model off"))
        self.assertFalse(self.m.start_in_progress())

    def test_a_following_chat_start_ends_quietly_when_the_owner_was_cancelled(self):
        """The owner is a Preferences start (its Stop leaves the MCP server up): the chat Start follows
        it, the owner is cancelled, and the chat ends on "Stopped", not on "llama-server did not start"."""
        b = self._blender()
        before = set(threading.enumerate())
        owner = self._start_in_thread()             # a Preferences-like start, in its first phase
        self.assertTrue(self.inside.wait(10))
        b._run_op("BFACW_OT_agent_start", {})       # follows it
        threading.Event().wait(0.4)
        self.m.stop_local_llama()                   # Preferences' Stop
        self.gate.set()
        owner.join(10)
        self._settle(b, before)
        self.assertEqual(_Proc.made, [])
        self.assertNotIn("Error", b.props.chat_status)
        self.assertNotEqual(b.props.chat_status, "Connected")
        self.assertNotEqual(b.props.chat_status, "Loading model... (large models can take a few minutes)")

    def test_stop_right_after_the_launch_leaves_no_loading_status_after_stopped(self):
        b = self._blender()
        real = self.m.start_local_llama
        statuses: list = []

        def launch_then_stop(*a, **kw):
            proc = real(*a, **kw)
            self.m.stop_local_llama()               # Stop lands as the launch returns
            return proc
        self.m.start_local_llama = launch_then_stop
        self.block = False
        before = set(threading.enumerate())
        b._run_op("BFACW_OT_agent_start", {})
        b.props.chat_status = "Stopped"
        self._settle(b, before)
        statuses.append(b.props.chat_status)
        # (a stop from code leaves the agent up: the true status; Stop Coworker would have written "Stopped")
        self.assertEqual(statuses, ["Local model off: it was stopped before it started. "
                                    "Press Stop and Start Coworker to load it"])
        self.assertFalse(_Proc.made[0].alive)


class TestUiFakes(_t712._Case):
    """The stand-in manager of the restart tests: the chat Start's three new exits."""

    def test_a_cancelled_chat_start_ends_quietly(self):
        b = self.blender("LOCAL_LLM")
        b.llm.start_local_llama = lambda **kw: None
        b.llm.last_start_was_cancelled = lambda: True
        b.start()
        b.run_timers()
        self.assertEqual(b.props.chat_status, "Local model off: it was stopped before it started. Press Stop and Start Coworker to load it")     # the agent is still up: a true status
        self.assertEqual(b.ac._agent_state.error, "")

    def test_a_cancelled_start_after_stop_coworker_leaves_stopped_alone(self):
        b = self.blender("LOCAL_LLM")
        b.llm.start_local_llama = lambda **kw: (b.ns["_stop_coworker"](), None)[1]
        b.llm.last_start_was_cancelled = lambda: True
        b.props.chat_status = "Stopped"
        b.start()
        b.run_timers()
        self.assertFalse(b.props.chat_status.startswith(("Local model off", "Error")))
        self.assertFalse(b.ac._agent_state.mcp_server_running)

    def test_a_stop_then_another_failure_does_not_show_an_error_over_it(self):
        """s19: Stop in the first phase, then the start fails for another reason."""
        b = self.blender("LOCAL_LLM")

        def fail_after_stop(**kw):
            b.llm.stop_local_llama()
            b.llm.error = "llama-server not found"
            return None
        b.llm.start_local_llama = fail_after_stop
        b.start()
        b.run_timers()
        self.assertFalse(b.props.chat_status.startswith("Error"))
        self.assertEqual(b.props.chat_status, "Local model off: it was stopped before it started. Press Stop and Start Coworker to load it")

    def test_a_following_start_ends_quietly_when_a_stop_came(self):
        b = self.blender("LOCAL_LLM")
        b.ns["time"] = types.SimpleNamespace(sleep=lambda _s: None)
        b.llm.launching = True

        def stop_and_end():
            b.llm.stop_local_llama()                # a Stop that leaves the MCP server up (Preferences)
            b.ac._agent_state.mcp_server_running = True
        b.llm.owner_done = stop_and_end
        b.start()
        b.run_timers()
        self.assertEqual(b.props.chat_status, "Local model off: it was stopped before it started. Press Stop and Start Coworker to load it")

    def test_no_loading_status_after_a_stop_that_landed_after_the_launch(self):
        b = self.blender("LOCAL_LLM")
        real = b.llm.start_local_llama

        def launch_then_stop(**kw):
            proc = real(**kw)
            b.llm.stop_local_llama()
            return proc
        b.llm.start_local_llama = launch_then_stop
        b.start()
        b.run_timers()
        self.assertNotIn("Loading model", b.props.chat_status)
        self.assertNotEqual(b.props.chat_status, "Connected")
        self.assertEqual(b.props.chat_status, "Local model off: it was stopped before it started. Press Stop and Start Coworker to load it")


class TestSource(unittest.TestCase):

    def test_every_thread_start_takes_its_token_on_the_buttons_thread(self):
        root = _base._ADDON
        chat = (root / "ui_chat.py").read_text(encoding="utf-8")
        ops = (root / "operators_llm.py").read_text(encoding="utf-8")
        self.assertIn("_stop_tok = llm_manager.stop_token()", chat)
        self.assertEqual(chat.count("stop_token=_stop_tok"), 2)
        self.assertEqual(ops.count("_stop_tok = llm.stop_token()"), 2)
        self.assertEqual(ops.count("stop_token=_stop_tok"), 3)


if __name__ == "__main__":
    unittest.main()
