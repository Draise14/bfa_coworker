# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
#730: a card nobody answers.  One deadline for the whole request (a repeat card or a claim wait
before the risky card uses part of it), the client's hang-up takes the card down, and the answer
goes out through the deferred poll as one envelope.

Run with::

    python -m unittest tests.test_unanswered_card_730 -v
"""

__all__ = ()

import functools
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_NAME = "bfacw_730_pkg"
if _NAME not in sys.modules:
    _pkg = types.ModuleType(_NAME)
    _pkg.__path__ = [str(_ADDON)]
    sys.modules[_NAME] = _pkg
    _stub = types.ModuleType(_NAME + ".mcp_to_blender_server")      # deferred_tool imports it; no bpy here
    _stub.sent = []
    _stub.send_answer = lambda conn, response: _stub.sent.append(response)
    _stub.is_running = lambda: True
    sys.modules[_NAME + ".mcp_to_blender_server"] = _stub

rs = importlib.import_module(_NAME + ".risky_steps")
lg = importlib.import_module(_NAME + ".loop_guard")
ap = importlib.import_module(_NAME + ".approvals")
dt = importlib.import_module(_NAME + ".deferred_tool")
stub = sys.modules[_NAME + ".mcp_to_blender_server"]

_CODE = "bpy.ops.wm.save_mainfile()"
_CLIENT_LIMIT = 300.0


class _Result:
    def __init__(self, response, check_fn=None):
        self.response, self.check_fn = response, check_fn


class _Clock:
    def __init__(self):
        self.now = 1000.0
        self.patches = [mock.patch.object(m.time, "monotonic", lambda: self.now) for m in (rs, lg, dt)]

    def __enter__(self):
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()


class _Conn:
    def __init__(self, gone=False):
        self.gone = gone

    def recv(self, n, flags=0):
        if self.gone:
            return b""
        raise BlockingIOError

    def close(self):
        pass


class TestOneDeadline(unittest.TestCase):

    def setUp(self):
        rs.APPROVALS.end_session()
        rs.auto_declines[0] = False
        self.ran = []

    def _execute(self, code, strict):
        self.ran.append(code)
        return _Result({"status": "ok"})

    def test_repeat_card_then_risky_card_ends_under_the_clients_limit(self):
        with _Clock() as clock:
            started = clock.now
            deadline = started + ap.ANSWER_WAIT_S

            def proceed():
                return rs.wrap(_CODE, True, "save the .blend file", self._execute, tool="execute_blender_code",
                               deadline=deadline)
            guard = lg.LoopGuard()
            for _ in range(2):
                guard.check("execute_blender_code", {"code": _CODE}, "s")
            _r, check = lg.bridge_wrap(guard, rs.APPROVALS, False, "execute_blender_code", {"code": _CODE}, "s",
                                       proceed, deadline=deadline)
            clock.now = started + 200
            rs.APPROVALS.answer("once")                            # the repeat card, late
            self.assertIsNone(check())                             # the risky card is up now
            self.assertIn("save the .blend file", rs.APPROVALS.current().title)
            clock.now = started + 269
            self.assertIsNone(check())
            clock.now = started + 271
            result = check()
            self.assertLess(clock.now - started, _CLIENT_LIMIT)
        self.assertIn("Not run: the approval card was not answered", result["message"])
        self.assertIsNone(rs.APPROVALS.current())
        self.assertEqual(self.ran, [])

    def test_claim_wait_then_risky_card_ends_under_the_clients_limit(self):
        with _Clock() as clock:
            started = clock.now
            clock.now += 44                                        # the claim wait, then the card is asked
            _r, check = rs.wrap(_CODE, True, "save the .blend file", self._execute,
                                deadline=started + ap.ANSWER_WAIT_S)
            clock.now = started + 269
            self.assertIsNone(check())
            clock.now = started + 271
            result = check()
        self.assertIn("Not run:", result["message"])
        self.assertIsNone(rs.APPROVALS.current())

    def test_message_does_not_invite_a_blind_retry(self):
        text = ap.unanswered_message()
        self.assertTrue(text.startswith("Not run:"))
        self.assertIn("Tell the user", text)
        self.assertNotIn("busy", text.lower())
        self.assertNotIn("timed out", text.lower())


class TestThroughDeferredPoll(unittest.TestCase):

    def setUp(self):
        rs.APPROVALS.end_session()
        rs.auto_declines[0] = False
        stub.sent.clear()
        dt._deferred_clients.clear()

    def tearDown(self):
        dt._deferred_clients.clear()

    def test_closed_socket_takes_the_card_down(self):
        _r, check = rs.wrap(_CODE, True, "save the .blend file", lambda c, s: _Result({"status": "ok"}))
        wrapped = functools.wraps(check)(lambda: check())          # as _for_thread / bridge_watch wrap it
        dt.add(_Conn(gone=True), wrapped, True, "", "")
        self.assertIsNotNone(rs.APPROVALS.current())
        dt.poll()
        self.assertIsNone(rs.APPROVALS.current())
        self.assertFalse(rs.APPROVALS.answer("once"))

    def test_repeat_card_is_taken_down_on_hang_up_too(self):
        guard = lg.LoopGuard()
        for _ in range(2):
            guard.check("t", {"code": _CODE}, "s")
        _r, check = lg.bridge_wrap(guard, rs.APPROVALS, False, "t", {"code": _CODE}, "s",
                                   lambda: ({"status": "ok"}, None))
        dt.add(_Conn(gone=True), functools.wraps(check)(lambda: check()), True, "", "")
        dt.poll()
        self.assertIsNone(rs.APPROVALS.current())

    def test_the_answer_goes_out_as_one_envelope(self):
        with _Clock() as clock:
            _r, check = rs.wrap(_CODE, True, "save the .blend file", lambda c, s: _Result({"status": "ok"}))
            dt.add(_Conn(), functools.wraps(check)(lambda: check()), True, "", "")
            clock.now += 269
            dt.poll()
            self.assertEqual(stub.sent, [])
            clock.now += 2
            dt.poll()
        self.assertEqual(len(stub.sent), 1)
        answer = stub.sent[0]
        self.assertEqual(answer["status"], "error")
        self.assertTrue(answer["message"].startswith("Not run: the approval card was not answered in 270 s."))
        self.assertNotIn("result", answer)                         # not wrapped a second time
        self.assertNotIn('"status"', json.dumps(answer["message"]))
        self.assertIsNone(rs.APPROVALS.current())


if __name__ == "__main__":
    unittest.main()
