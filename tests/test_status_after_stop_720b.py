# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The chat status after a Stop is decided on the UI thread, not in the start's thread (#719, live run of #720).

The live run (a real 9B model) saw: Start Coworker, then Stop Coworker in the first phase. The Stop operator
blocks the UI thread about 0.5 s and clears ``mcp_server_running`` only at its end; the start's thread noticed
the cancel meanwhile, saw the flag still True, and queued "Local model off: it was stopped before it started..."
which ran after Stop had written "Stopped" (11 of 12 warm runs, 0.13 s later). Now the timer callback, which can
only run after the operator returned, asks the flag. A late status write from a start that is no longer the
newest (Restart's first start) is dropped the same way.

Stand-ins only: the real operator sources and the real manager with real threads; no server, no Blender.
"""

__all__ = ()

import os
import sys
import threading
import time
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_restart_564 as _base  # noqa: E402
import test_stop_before_launch_719 as _t719  # noqa: E402

_OFF = "Local model off: it was stopped before it started. Press Stop and Start Coworker to load it"


class _Rec(types.SimpleNamespace):
    history: list = []

    def __setattr__(self, name, value):
        if name == "chat_status":
            self.history.append(value)
        super().__setattr__(name, value)


class _DueTimers:
    """Timers that honour ``first_interval`` (the harness ``_Timers`` runs everything at once): a timer runs
    only when its due time has come, and only when the test calls ``tick`` (the UI thread's event loop)."""

    def __init__(self, bridge_run) -> None:
        self.lock = threading.Lock()
        self.q: list = []
        self.bridge_run = bridge_run

    def register(self, fn, first_interval=0.0, persistent=False):
        with self.lock:
            self.q.append((time.monotonic() + (first_interval or 0.0), fn))

    def is_registered(self, fn) -> bool:
        with self.lock:
            return any(f is fn for _, f in self.q)

    def unregister(self, fn) -> None:
        with self.lock:
            self.q = [(d, f) for d, f in self.q if f is not fn]

    @property
    def queue(self) -> list:
        with self.lock:
            return [f for _, f in self.q]

    def tick(self) -> None:
        now = time.monotonic()
        with self.lock:
            due = sorted([x for x in self.q if x[0] <= now], key=lambda x: x[0])
            self.q = [x for x in self.q if x[0] > now]
        for _, fn in due:
            if fn is not self.bridge_run:
                fn()

    def idle(self, secs: float) -> None:
        end = time.monotonic() + secs
        while time.monotonic() < end:
            self.tick()
            time.sleep(0.005)


class _Case(_t719.TestChatStartEndToEnd):
    """Reuses the real-manager harness of the #719 tests (its own tests are not repeated here)."""

    def _recorded(self):
        b = self._blender()
        _Rec.history = []
        b.props = _Rec(chat_status="")
        b.context.window_manager.bfacw_chat_props = b.props
        return b


for _name in [n for n in dir(_Case) if n.startswith("test_")]:
    setattr(_Case, _name, None)         # inherit the harness only


class TestStatusDecidedOnTheUiThread(_Case):

    def _due(self, b) -> "_DueTimers":
        t = _DueTimers(sys.modules[_base._PKG + ".execute_interactive"].run)
        b.timers = t
        b.ns["bpy"].app.timers = t
        return t

    def _loading_world(self):
        """A started Local server that is loading; ``release`` lets the load wait end."""
        b = self._recorded()
        timers = self._due(b)
        m = self.m
        release = threading.Event()

        def wait_until_ready(timeout=60.0, proc=None):
            release.wait(10)
            return proc is not None and proc.poll() is None and not m.stopped_by_user(proc)
        m.wait_until_ready = wait_until_ready
        self.block = False
        return b, timers, release

    def test_restart_while_loading_with_the_stale_stopped_queued_before_the_restart_timer(self):
        """The first thread notices the stop before Restart's 0.5 s timer runs: the status stays
        "Stopping..." (not "Stopped") until the restart begins."""
        b, timers, release = self._loading_world()
        b._run_op("BFACW_OT_agent_start", {})
        self._wait(lambda: self.m.get_llama_process() is not None)
        timers.idle(0.1)
        b._run_op("BFACW_OT_agent_restart", {})
        self.assertEqual(b.props.chat_status, "Stopping...")
        release.set()                       # the first thread ends now and queues its "Stopped"
        time.sleep(0.2)
        timers.tick()                       # the queued write runs; the restart timer (0.5 s) is not due
        self.assertEqual(b.props.chat_status, "Stopping...")
        timers.idle(1.5)                    # now the restart runs
        self.assertNotIn("Stopped", _Rec.history[_Rec.history.index("Stopping..."):])
        self.assertEqual(b.props.chat_status, "Connected")

    def _warm_world(self, on_warm):
        b = self._recorded()
        timers = self._due(b)
        self.block = False
        in_warmup = threading.Event()
        release = threading.Event()

        def warmup(on_status=None, mcp_port=0):
            on_status("Warming up tools...")
            in_warmup.set()
            release.wait(10)
            on_warm(on_status)
        b.ac.warmup_agent = warmup
        return b, timers, in_warmup, release

    def test_stop_coworker_during_the_warm_up_ends_on_stopped(self):
        b, timers, in_warmup, release = self._warm_world(lambda on: on("Error: LLM backend not ready"))
        b._run_op("BFACW_OT_agent_start", {})
        self.assertTrue(in_warmup.wait(10))
        timers.idle(0.1)
        b._run_op("BFACW_OT_agent_stop", {})        # Stop Coworker's own "Stopped" still appears
        self.assertEqual(b.props.chat_status, "Stopped")
        release.set()
        time.sleep(0.2)
        timers.idle(0.3)
        self.assertEqual(b.props.chat_status, "Stopped")
        self.assertNotIn("Connected", _Rec.history[_Rec.history.index("Stopped"):])
        self.assertNotIn("Error: LLM backend not ready", _Rec.history)

    def test_restart_during_the_warm_up_shows_no_stale_error_or_connected_before_starting(self):
        b, timers, in_warmup, release = self._warm_world(lambda on: on("Error: LLM backend not ready"))
        b._run_op("BFACW_OT_agent_start", {})
        self.assertTrue(in_warmup.wait(10))
        timers.idle(0.1)
        b._run_op("BFACW_OT_agent_restart", {})
        release.set()
        time.sleep(0.2)
        timers.tick()                       # the old thread's writes; the restart timer is not due yet
        i = _Rec.history.index("Stopping...")
        self.assertEqual(_Rec.history[i:], ["Stopping..."])
        timers.idle(1.5)
        tail = _Rec.history[i:]
        first_start = tail.index("Starting...") if "Starting..." in tail else tail.index("Starting LLM backend...")
        self.assertEqual([v for v in tail[:first_start] if v.startswith(("Error", "Connected"))], [])

    def test_stop_then_start_at_once_drops_the_local_model_off_line(self):
        """The live run's other sighting: Stop, Start at once; the first start's "Local model off" is dropped."""
        b = self._recorded()
        timers = self._due(b)
        b._run_op("BFACW_OT_agent_start", {})
        self.assertTrue(self.inside.wait(10))
        b._run_op("BFACW_OT_agent_stop", {})
        self.block = False
        b._run_op("BFACW_OT_agent_start", {})
        self.gate.set()
        time.sleep(0.3)
        timers.idle(0.5)
        self.assertNotIn(_OFF, _Rec.history)

    def _slow_stop(self, b, thread_done):
        """Stop Coworker whose operator keeps ``mcp_server_running`` True for a while (0.5 s live), during
        which the start's thread notices the cancel."""
        real = b.ac.stop_mcp_server

        def slow():
            self.gate.set()                 # the start leaves its first phase and finds the cancel
            self.assertTrue(thread_done())
            time.sleep(0.2)
            real()
        b.ac.stop_mcp_server = slow

    def test_stop_coworker_in_the_first_phase_ends_on_stopped_and_stays(self):
        b = self._recorded()
        before = set(threading.enumerate())
        b._run_op("BFACW_OT_agent_start", {})
        self.assertTrue(self.inside.wait(10))
        self._slow_stop(b, lambda: self._wait(lambda: not self.m.start_in_progress()))
        b._run_op("BFACW_OT_agent_stop", {})
        self.assertEqual(b.props.chat_status, "Stopped")
        self._settle(b, before)             # the queued timers run now, after the operator returned
        self.assertEqual(b.props.chat_status, "Stopped")
        self.assertNotIn(_OFF, _Rec.history)
        self.assertEqual(_Proc_made(), [])

    def _wait(self, cond, t=10.0) -> bool:
        end = time.time() + t
        while not cond() and time.time() < end:
            time.sleep(0.005)
        time.sleep(0.05)
        return cond()

    def test_a_stop_from_code_still_ends_on_the_local_model_off_line(self):
        b = self._recorded()
        before = set(threading.enumerate())
        b._run_op("BFACW_OT_agent_start", {})
        self.assertTrue(self.inside.wait(10))
        self.m.stop_local_llama()           # the model alone: the agent stays up
        self.gate.set()
        self._settle(b, before)
        self.assertTrue(b.ac._agent_state.mcp_server_running)
        self.assertEqual(b.props.chat_status, _OFF)

    def test_the_follow_loops_return_is_decided_on_the_ui_thread_too(self):
        b = self._recorded()
        before = set(threading.enumerate())
        owner = self._start_in_thread()
        self.assertTrue(self.inside.wait(10))
        b._run_op("BFACW_OT_agent_start", {})       # follows the owner
        time.sleep(0.4)
        self._slow_stop(b, lambda: self._wait(lambda: not self.m.start_in_progress()))
        b._run_op("BFACW_OT_agent_stop", {})
        owner.join(10)
        self._settle(b, before)
        self.assertEqual(b.props.chat_status, "Stopped")
        self.assertNotIn(_OFF, _Rec.history)

    def test_restart_while_loading_never_shows_stopped_after_the_second_start_began(self):
        b = self._recorded()
        m = self.m
        release = threading.Event()

        def wait_until_ready(timeout=60.0, proc=None):
            release.wait(10)
            return proc is not None and proc.poll() is None and not m.stopped_by_user(proc)
        m.wait_until_ready = wait_until_ready
        self.block = False
        before = set(threading.enumerate())
        b._run_op("BFACW_OT_agent_start", {})
        self._wait(lambda: m.get_llama_process() is not None)
        self._settle(b, before)
        self.assertEqual(b.props.chat_status.split("...")[0], "Loading model")
        b._run_op("BFACW_OT_agent_restart", {})
        b.run_timers()                      # Restart's second half: the second Start begins
        second = len(_Rec.history)
        self.assertEqual(_Rec.history[second - 1], "Starting LLM backend...")
        release.set()                       # the first start's thread now ends: "Stopped", late
        self._settle(b, before)
        self.assertNotIn("Stopped", _Rec.history[second:])
        self.assertEqual(b.props.chat_status, "Connected")

    def test_a_stop_from_code_during_the_load_still_says_stopped(self):
        """The thread's own "Stopped" is the only status then (the agent stays up): unchanged."""
        b = self._recorded()
        m = self.m
        release = threading.Event()

        def wait_until_ready(timeout=60.0, proc=None):
            release.wait(10)
            return proc is not None and proc.poll() is None and not m.stopped_by_user(proc)
        m.wait_until_ready = wait_until_ready
        self.block = False
        before = set(threading.enumerate())
        b._run_op("BFACW_OT_agent_start", {})
        self._wait(lambda: m.get_llama_process() is not None)
        m.stop_local_llama()
        release.set()
        self._settle(b, before)
        self.assertEqual(b.props.chat_status, "Stopped")


def _Proc_made():
    return _t719._Proc.made


if __name__ == "__main__":
    unittest.main()
