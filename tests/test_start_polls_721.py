# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Start's short MCP waits are polls, not fixed sleeps (#721).

Each returns the moment what it waits for has happened and gives up at the old fixed total.
A fake clock and an injected sleep: nothing here waits for real.

    python -m unittest tests.test_start_polls_721 -v
"""

__all__ = ()

import contextlib
import io
import socket
import unittest
from unittest import mock

from tests.test_mcp_port_wait_558 import ac, _FakeProc


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class TestPollUntil(unittest.TestCase):

    def test_true_at_once_without_sleeping(self):
        clock = _Clock()
        self.assertTrue(ac._poll_until(lambda: True, 0.5, sleep=clock.sleep, clock=clock.time))
        self.assertEqual(clock.sleeps, [])

    def test_returns_as_soon_as_the_condition_holds(self):
        clock = _Clock()
        self.assertTrue(ac._poll_until(lambda: clock.now >= 0.1, 0.5, sleep=clock.sleep, clock=clock.time))
        self.assertLess(clock.now, 0.2)

    def test_gives_up_at_the_old_bound_and_not_later(self):
        clock = _Clock()
        self.assertFalse(ac._poll_until(lambda: False, 0.5, sleep=clock.sleep, clock=clock.time))
        self.assertAlmostEqual(clock.now, 0.5)
        self.assertLessEqual(max(clock.sleeps), ac._START_POLL)


class TestPortReleased(unittest.TestCase):

    def test_free_port_does_not_wait(self):
        clock = _Clock()
        with mock.patch.object(ac, "_port_is_free", return_value=True):
            self.assertTrue(ac._wait_port_released(50990, sleep=clock.sleep, clock=clock.time))
        self.assertEqual(clock.sleeps, [])

    def test_taken_port_waits_the_old_half_second_then_gives_up(self):
        clock = _Clock()
        with mock.patch.object(ac, "_port_is_free", return_value=False):
            self.assertFalse(ac._wait_port_released(50990, sleep=clock.sleep, clock=clock.time))
        self.assertAlmostEqual(clock.now, 0.5)

    def test_a_real_listener_makes_the_port_not_free(self):
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            listener.bind(("127.0.0.1", 0))
            listener.listen(1)
            self.assertFalse(ac._port_is_free(listener.getsockname()[1]))
        finally:
            listener.close()


class TestDrainers(unittest.TestCase):

    class _Thread:
        def __init__(self, alive_until, clock):
            self.alive_until, self.clock = alive_until, clock

        def is_alive(self):
            return self.clock.now < self.alive_until

    def test_finished_readers_do_not_wait(self):
        clock = _Clock()
        threads = [self._Thread(0.0, clock)]
        self.assertTrue(ac._wait_drainers(threads, 1.0, sleep=clock.sleep, clock=clock.time))
        self.assertEqual(clock.sleeps, [])

    def test_readers_that_never_end_wait_the_old_bound(self):
        clock = _Clock()
        threads = [self._Thread(99.0, clock)]
        self.assertFalse(ac._wait_drainers(threads, 1.0, sleep=clock.sleep, clock=clock.time))
        self.assertAlmostEqual(clock.now, 1.0)


class TestPortWaitKeepsItsAnswers(unittest.TestCase):

    def _wait(self, **kw):
        with contextlib.redirect_stdout(io.StringIO()):
            return ac._wait_for_port("127.0.0.1", 50997, timeout=ac._MCP_PORT_WAIT,
                                     interval=ac._START_POLL, connect_timeout=0.1, **kw)

    def test_polls_every_50_ms_until_the_port_answers(self):
        answers = iter((ConnectionRefusedError(), ConnectionRefusedError(), contextlib.nullcontext()))

        def connect(*_a, **kw):
            self.assertEqual(kw["timeout"], 0.1)
            answer = next(answers)
            if isinstance(answer, Exception):
                raise answer
            return answer

        slept = []
        with mock.patch.object(ac.socket, "create_connection", connect), mock.patch("time.sleep", slept.append):
            self.assertTrue(self._wait(proc=_FakeProc()))
        self.assertEqual(slept, [ac._START_POLL, ac._START_POLL])

    def test_dead_process_ends_the_wait_without_sleeping(self):
        slept = []
        with mock.patch.object(ac.socket, "create_connection", side_effect=ConnectionRefusedError()), \
                mock.patch("time.sleep", slept.append):
            self.assertFalse(self._wait(proc=_FakeProc(exit_code=1)))
        self.assertEqual(slept, [])

    def test_a_server_that_never_binds_gives_up_at_the_old_45_s(self):
        clock = _Clock()
        with mock.patch.object(ac.socket, "create_connection", side_effect=ConnectionRefusedError()), \
                mock.patch("time.sleep", clock.sleep), mock.patch("time.monotonic", clock.time):
            self.assertFalse(self._wait(proc=_FakeProc()))
        self.assertGreaterEqual(clock.now, 45.0)
        self.assertLess(clock.now, 45.1)


class TestConnectTimeoutHasAMargin(unittest.TestCase):
    """A try that ends by timeout (not by a refusal) raises the connect timeout to 0.5 s."""

    def _run(self, answers, clock):
        given = []

        def connect(*_a, **kw):
            given.append(kw["timeout"])
            answer = answers.pop(0)
            if isinstance(answer, tuple):           # (seconds the connect takes, outcome)
                taken, answer = answer
                if taken > kw["timeout"]:
                    clock.now += kw["timeout"]
                    raise TimeoutError("timed out")
                clock.now += taken
            if isinstance(answer, Exception):
                raise answer
            return answer

        with mock.patch.object(ac.socket, "create_connection", connect), \
                mock.patch("time.sleep", clock.sleep), mock.patch("time.monotonic", clock.time), \
                contextlib.redirect_stdout(io.StringIO()):
            ok = ac._wait_for_port("127.0.0.1", 50997, timeout=ac._MCP_PORT_WAIT, interval=ac._START_POLL,
                                   connect_timeout=0.1, proc=_FakeProc())
        return ok, given

    def test_refused_tries_stay_at_100_ms(self):
        clock = _Clock()
        ok, given = self._run([ConnectionRefusedError()] * 4 + [contextlib.nullcontext()], clock)
        self.assertTrue(ok)
        self.assertEqual(given, [0.1] * 5)

    def test_a_timed_out_try_raises_the_timeout_and_a_slow_connect_then_succeeds(self):
        clock = _Clock()
        ok, given = self._run([ConnectionRefusedError(), (0.3, contextlib.nullcontext()),
                               (0.3, contextlib.nullcontext())], clock)
        # The second try needs 0.3 s: it times out at 0.1 s; the third (0.5 s) gets through.
        self.assertTrue(ok)
        self.assertEqual(given, [0.1, 0.1, 0.5])

    def test_default_callers_keep_their_half_second(self):
        clock = _Clock()
        given = []

        def connect(*_a, **kw):
            given.append(kw["timeout"])
            return contextlib.nullcontext()

        with mock.patch.object(ac.socket, "create_connection", connect), contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(ac._wait_for_port("127.0.0.1", 50997))
        self.assertEqual(given, [0.5])


class TestExitedText(unittest.TestCase):

    def test_under_a_second_says_at_once(self):
        self.assertEqual(ac._mcp_wait_said(_FakeProc(exit_code=1), 0.2), "the server exited at once with code 1")

    def test_from_a_second_keeps_the_old_form(self):
        self.assertEqual(ac._mcp_wait_said(_FakeProc(exit_code=1), 3.0), "the server exited after 3 s with code 1")

    def test_running_server_says_waited(self):
        self.assertEqual(ac._mcp_wait_said(_FakeProc(), 45.2), "waited 45 s")


class TestPortIsFreeSocketError(unittest.TestCase):

    def test_an_error_creating_the_socket_means_not_free(self):
        with mock.patch.object(ac.socket, "socket", side_effect=OSError("no sockets")):
            self.assertFalse(ac._port_is_free(50990))


class TestStartWiring(unittest.TestCase):
    """start_mcp_server with stand-ins and a fake clock: what it passes on and when it shuffles."""

    def setUp(self):
        from tests.test_mcp_port_wait_558 import _StartCase
        self.case = _StartCase()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.clock = _Clock()
        self.shuffle_at = []
        self.wait_kwargs = []
        self.free_answers = []
        self.drainer = ([_Done()], [], [])

        def find(port):
            self.shuffle_at.append(self.clock.now)
            return port + 1 if not self.port_free_now else port

        self.port_free_now = True
        for target, value in (
                ("_port_is_free", self._free),
                ("_find_available_port", find),
                ("_wait_for_port", self._wait),
                ("_start_pipe_drainer", lambda _p: self.drainer)):
            patcher = mock.patch.object(ac, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (mock.patch("time.sleep", self.clock.sleep), mock.patch("time.monotonic", self.clock.time)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _free(self, _port):
        if self.free_answers:
            return self.free_answers.pop(0)
        return self.port_free_now

    def _wait(self, *args, **kwargs):
        self.wait_kwargs.append(kwargs)
        self.case.proc.returncode = self.case.proc_exit_code
        return False

    def _start(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return ac.start_mcp_server(port=50998)

    def test_port_busy_then_free_does_not_shuffle(self):
        self.free_answers = [False, False, True]
        self.port_free_now = True
        self._start()
        self.assertEqual(ac._agent_state.mcp_port_actual, 50998)
        self.assertLess(self.shuffle_at[0], 0.5)

    def test_port_always_busy_shuffles_after_half_a_second(self):
        self.port_free_now = False
        self._start()
        self.assertGreaterEqual(self.shuffle_at[0], 0.5)
        self.assertEqual(ac._agent_state.mcp_port_actual, 50999)

    def test_start_passes_its_poll_settings_to_the_port_wait(self):
        self._start()
        kw = self.wait_kwargs[0]
        self.assertEqual(kw["timeout"], ac._MCP_PORT_WAIT)
        self.assertEqual(kw["interval"], ac._START_POLL)
        self.assertEqual(kw["connect_timeout"], 0.1)
        self.assertIs(kw["proc"], self.case.proc)

    def test_a_dead_server_with_finished_readers_keeps_its_last_stderr_line(self):
        self.case.proc_exit_code = 1
        self.drainer = ([_Done()], [], ["Traceback", "RuntimeError: the last words"])
        self.assertIsNone(self._start())
        self.assertIn("RuntimeError: the last words", ac._agent_state.error)
        self.assertIn("the server exited at once with code 1", ac._agent_state.error)


class _Done:
    def is_alive(self):
        return False


if __name__ == "__main__":
    unittest.main()
