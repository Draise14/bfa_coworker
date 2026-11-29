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
