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


if __name__ == "__main__":
    unittest.main()
