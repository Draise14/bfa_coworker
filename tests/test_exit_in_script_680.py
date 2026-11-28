# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #680: a script from the model that calls ``exit()`` must not close Blender.

1. ``exit()``, ``quit()``, ``sys.exit()``, ``raise SystemExit``, ``raise KeyboardInterrupt`` and
   another ``BaseException`` that is not an ``Exception``: on the inline (bpy) path and on the
   worker-thread (pure Python) path the real ``_execute_code`` answers with an ordinary error, a
   short message, the script's output kept, and the next script runs.
2. ``os._exit``, ``os.abort`` and ``bpy.ops.wm.quit_blender`` cannot be caught: the preflight
   refuses the script before it runs (also through ``import os as o`` and ``from os import _exit``);
   code that only mentions them, or has a syntax error, is not refused.
3. Only the script's own execution is wrapped: ``_run_model_code`` re-raises nothing the script
   did not raise, and a quit outside the script is not turned into an error.
4. Every path that runs model code ends in ``_execute_code`` (one ``exec`` site), so the code tool,
   the plan tool and the node-code tools are all covered.

Run with::

    python -m unittest tests.test_exit_in_script_680 -v
"""

__all__ = ()

import contextlib
import importlib
import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = "bfacw_680_pkg"


def _load(*names):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    return [importlib.import_module(_PKG + "." + n) for n in names]


bridge, sandbox = _load("mcp_to_blender_server", "weak_sandbox")

_QUIT_WORDS = "not allowed: use return or an if"


class _Weird(BaseException):
    """A BaseException that is not an Exception, as a model could define."""


# (name, script).  Each prints first, so the kept output can be checked.
_QUITTERS = (
    ("exit", "print('before')\nexit()\n"),
    ("exit_in_if", "cube = None\nif not cube:\n    print('before')\n    exit()\n"),
    ("quit", "print('before')\nquit()\n"),
    ("sys_exit", "import sys\nprint('before')\nsys.exit(1)\n"),
    ("raise_systemexit", "print('before')\nraise SystemExit\n"),
    ("raise_systemexit_text", "print('before')\nraise SystemExit('bye')\n"),
    ("keyboard_interrupt", "print('before')\nraise KeyboardInterrupt\n"),
    ("generator_exit", "print('before')\nraise GeneratorExit\n"),
    ("custom_baseexception", "print('before')\nclass W(BaseException):\n    pass\nraise W()\n"),
)


class _Base(unittest.TestCase):
    def setUp(self):
        fake_bpy = types.ModuleType("bpy")
        for patcher in (mock.patch.dict(sys.modules, {"bpy": fake_bpy}),
                        mock.patch.object(sandbox, "WeakSandboxForLLM", contextlib.nullcontext),
                        mock.patch.object(bridge, "_safe_depsgraph_sync"),
                        mock.patch.object(bridge, "_stop_prefetch_for", return_value=0)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_code(self, code):
        return bridge._execute_code(code, strict_json=False).response


class TestQuitBecomesAnError(_Base):
    """1. The script asked to quit: an error answer, Blender (this process) keeps running."""

    def _check(self, name, code):
        response = self.run_code(code)
        self.assertEqual(response.get("status"), "error", (name, response))
        message = response["message"]
        self.assertIn(_QUIT_WORDS, message, name)
        self.assertNotIn("Traceback", message, name)        # short, no frames to spend context on
        self.assertLess(len(message), 300, name)
        self.assertEqual(response.get("stdout"), "before\n", name)
        # The next script runs as normal.
        after = self.run_code("result = {'alive': True}")
        self.assertEqual(after, {"status": "ok", "result": {"alive": True}})

    def test_inline_path_uses_bpy(self):
        """Code that touches bpy runs inline on the calling thread."""
        for name, code in _QUITTERS:
            with self.subTest(name):
                self._check(name, "import bpy\n" + code)

    def test_worker_thread_path_pure_python(self):
        """Pure Python runs in a worker thread: a SystemExit there used to end the thread silently
        and the script counted as a success."""
        for name, code in _QUITTERS:
            with self.subTest(name):
                self.assertFalse(bridge._code_uses_bpy(code))
                self._check(name, code)

    def test_message_names_a_non_quit_exit(self):
        response = self.run_code("raise KeyboardInterrupt\n")
        self.assertIn("KeyboardInterrupt", response["message"])
        response = self.run_code("raise SystemExit\n")
        self.assertIn("asked to quit", response["message"])

    def test_normal_error_is_unchanged(self):
        response = self.run_code("raise ValueError('boom')\n")
        self.assertEqual(response["status"], "error")
        self.assertIn("ValueError: boom", response["message"])
        self.assertIn("Traceback", response["message"])

    def test_normal_script_is_unchanged(self):
        self.assertEqual(self.run_code("result = {'n': 3}"), {"status": "ok", "result": {"n": 3}})

    def test_a_failed_script_is_one_error_answer_for_the_undo(self):
        """The undo is the loop's, keyed on ``status == "error"``: a quit and a ValueError look alike
        to it, so both are undone the same way."""
        quit_answer = self.run_code("exit()\n")
        other_answer = self.run_code("raise ValueError('x')\n")
        self.assertEqual(quit_answer["status"], other_answer["status"])
        self.assertEqual(set(quit_answer) - {"stdout"}, set(other_answer) - {"stdout"})

    def test_toolcode_is_covered_too(self):
        """Repository toolcode (plan tool, node-code tools) skips the preflight but not this."""
        mark = "# blmcp-toolcode-skip-preflight\n"
        response = self.run_code(mark + "import bpy\nraise SystemExit\n")
        self.assertEqual(response["status"], "error")
        self.assertIn(_QUIT_WORDS, response["message"])


class TestRunModelCode(unittest.TestCase):
    """3. Only the script's own execution is wrapped."""

    def test_returns_none_and_fills_the_namespace(self):
        ns = {}
        self.assertIsNone(bridge._run_model_code("x = 1", ns))
        self.assertEqual(ns["x"], 1)

    def test_ordinary_exception_passes_through_unchanged(self):
        with self.assertRaises(ZeroDivisionError):
            bridge._run_model_code("1/0", {})

    def test_quit_becomes_script_quit(self):
        for code in ("exit()", "raise SystemExit", "raise KeyboardInterrupt"):
            with self.subTest(code), self.assertRaises(bridge._ScriptQuit):
                bridge._run_model_code(code, {})

    def test_a_quit_outside_the_script_is_not_swallowed(self):
        """The wrapper sits on the ``exec`` only: a KeyboardInterrupt raised by the bridge itself
        (the real Ctrl+C) is not turned into an error answer."""
        with mock.patch.object(bridge, "_autofix_code", side_effect=KeyboardInterrupt, create=True), \
                mock.patch.dict(sys.modules, {"bpy": types.ModuleType("bpy")}), \
                mock.patch.object(sandbox, "WeakSandboxForLLM", contextlib.nullcontext), \
                mock.patch.object(bridge, "_preflight_check", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                bridge._execute_code("result = {}", strict_json=False)

    def test_wrapper_only_around_exec(self):
        src = (_ADDON / "mcp_to_blender_server.py").read_text(encoding="utf-8")
        body = src[src.index("def _run_model_code("):src.index("def _execute_code(")]
        self.assertEqual(len(re.findall(r"\bexec\(", body)), 1)


class TestUncatchableCalls(_Base):
    """2. ``os._exit`` / ``os.abort`` / ``bpy.ops.wm.quit_blender``: refused before running."""

    REFUSED = (
        ("os_exit", "import os\nos._exit(0)\n", "os._exit"),
        ("os_exit_in_if", "import os\nif True:\n    os._exit(1)\n", "os._exit"),
        ("os_alias", "import os as o\no._exit(0)\n", "os._exit"),
        ("from_os", "from os import _exit\n_exit(0)\n", "os._exit"),
        ("from_os_alias", "from os import _exit as stop\nstop(0)\n", "os._exit"),
        ("os_abort", "import os\nos.abort()\n", "os.abort"),
        ("quit_blender", "import bpy\nbpy.ops.wm.quit_blender()\n", "bpy.ops.wm.quit_blender"),
        ("quit_blender_alias", "import bpy as b\nb.ops.wm.quit_blender()\n", "bpy.ops.wm.quit_blender"),
        ("quit_blender_ops", "from bpy import ops\nops.wm.quit_blender()\n", "bpy.ops.wm.quit_blender"),
        ("quit_blender_nested", "import bpy\ndef f():\n    bpy.ops.wm.quit_blender()\nf()\n",
         "bpy.ops.wm.quit_blender"),
    )

    def test_refused_and_not_run(self):
        for name, code, what in self.REFUSED:
            with self.subTest(name):
                issues = bridge._preflight_check(code)
                self.assertIn("ends_blender", [n for n, _g in issues])
                self.assertNotIn("ends_blender", bridge._ADVISORY_PREFLIGHT)
                # The real bridge answers with the refusal, and the script never ran.
                with mock.patch("os._exit", side_effect=AssertionError("os._exit ran")), \
                        mock.patch("os.abort", side_effect=AssertionError("os.abort ran")):
                    response = self.run_code(code)
                self.assertEqual(response["status"], "error", name)
                self.assertIn(what, response["message"], name)
                self.assertIn("NOT run", response["message"], name)

    def test_the_refusal_comes_from_the_preflight(self):
        names = [n for n, _g in bridge._preflight_check("import os\nos._exit(0)\n")]
        self.assertEqual(names, ["ends_blender"])

    def test_not_refused(self):
        for name, code in (
            ("mention_in_string", "import os\nprint('never call os._exit()')\n"),
            ("mention_in_comment", "import os\n# os._exit(0) would end Blender\n"),
            ("os_path", "import os\nresult = {'p': os.path.join('a', 'b')}\n"),
            ("other_wm_op", "import bpy\nbpy.ops.wm.save_mainfile()\n"),
            ("local_named_exit", "def _exit():\n    pass\n_exit()\n"),
            ("other_module_exit", "import foo\nfoo._exit(0)\n"),
            ("attribute_not_os", "class A:\n    pass\na = A()\na.os._exit(0)\n"),
            ("sys_exit_is_caught_not_refused", "import sys\nsys.exit(0)\n"),
            ("exit_is_caught_not_refused", "exit()\n"),
            ("syntax_error", "import os\nos._exit(\n"),
        ):
            with self.subTest(name):
                self.assertNotIn("ends_blender", [n for n, _g in bridge._preflight_check(code)])

    def test_syntax_error_is_reported_by_running_not_by_the_check(self):
        response = self.run_code("def f(:\n")
        self.assertEqual(response["status"], "error")
        self.assertIn("SyntaxError", response["message"])

    def test_the_known_limit_obfuscated_calls_are_not_seen(self):
        """Named limit (stated in the PR): the AST walk does not see a call built at run time."""
        for code in ("import os\ngetattr(os, '_ex' + 'it')\n",
                     "__import__('os').__dict__['_ex' + 'it']\n"):
            self.assertEqual(bridge._uncatchable_exit_calls(code), [])


class TestOneExecSite(unittest.TestCase):
    """4. Every path that runs model code ends in ``_execute_code``."""

    def test_one_exec_in_the_bridge(self):
        src = (_ADDON / "mcp_to_blender_server.py").read_text(encoding="utf-8")
        code_lines = [ln for ln in src.splitlines() if re.search(r"(?<![\w.])exec\(", ln)
                      and not ln.lstrip().startswith(("#", '"', "``", "*"))]
        self.assertEqual(len(code_lines), 1, code_lines)    # the one inside ``_run_model_code``
        self.assertNotIn("except Exception as _e:\n                    exec", src)

    def test_the_tool_side_has_one_exec_the_cli_wrapper(self):
        """``mcp/blmcp`` only builds code and sends it, except the CLI helper that starts a separate
        ``blender --background`` process: its wrapper ``exec`` also answers a quit as an error."""
        root = Path(__file__).resolve().parents[1] / "mcp" / "blmcp"
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if path.name == "blender_cli.py":
                continue
            self.assertFalse(re.search(r"(?<![\w.])(?:exec|eval)\(|runpy\.", text), str(path))
        cli = (root / "tools_helpers" / "blender_cli.py").read_text(encoding="utf-8")
        self.assertIn("except BaseException as ex:", cli)

    def test_cli_wrapper_answers_a_quit_as_an_error(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
        self.addCleanup(sys.path.remove, str(Path(__file__).resolve().parents[1] / "mcp"))
        from blmcp.tools_helpers import blender_cli
        captured = {}

        def fake_run(cmd, **_kw):
            captured["wrapper"] = cmd[-1]
            return types.SimpleNamespace(stdout="", stderr="", returncode=0)

        with mock.patch.object(blender_cli.subprocess, "run", fake_run):
            with self.assertRaises(RuntimeError):
                blender_cli.run_blender_cli("x.blend", "exit()")
        # Run the wrapper itself, as ``blender --python-expr`` would: the process must not exit.
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            exec(captured["wrapper"], {})      # pylint: disable=exec-used
        self.assertIn(blender_cli._ERROR_PREFIX, out.getvalue())
        self.assertIn("asked to quit", out.getvalue())


class TestReviewFixes(_Base):
    """The review of #686: deferred check, assignment, stdin, notes, wording, released state."""

    def test_check_is_finished_that_quits_answers_once(self):
        code = "import bpy\nresult = {}\ndef check_is_finished():\n    exit()\n"
        answer = bridge._execute_code(code, strict_json=False)
        self.assertIsNotNone(answer.check_fn)
        # What the poller (deferred_tool / long_jobs) does: call it on the timer, once.
        first = answer.check_fn()
        self.assertEqual(first["status"], "error")
        self.assertIn(_QUIT_WORDS, first["message"])
        self.assertEqual(self.run_code("result = {'alive': True}")["status"], "ok")

    def test_check_is_finished_other_baseexceptions_and_normal_answers(self):
        for body, expect in (("raise KeyboardInterrupt", "KeyboardInterrupt"),
                             ("raise SystemExit(3)", "asked to quit")):
            code = "def check_is_finished():\n    " + body + "\n"
            first = bridge._execute_code(code, strict_json=False).check_fn()
            self.assertEqual(first["status"], "error")
            self.assertIn(expect, first["message"])
        ok = bridge._execute_code("def check_is_finished():\n    return {'status': 'ok'}\n", strict_json=False)
        self.assertEqual(ok.check_fn(), {"status": "ok"})
        bad = bridge._execute_code("def check_is_finished():\n    raise ValueError('x')\n", strict_json=False)
        with self.assertRaises(ValueError):          # an ordinary error stays the poller's to answer
            bad.check_fn()

    def test_assigned_callable_is_followed(self):
        for code, what in (("import os\nq = os._exit\nq(0)\n", "os._exit"),
                           ("import os as o\nq = o._exit\nr = q\nr(0)\n", "os._exit"),
                           ("from os import abort\nq = abort\nq()\n", "os.abort"),
                           ("import bpy\nq = bpy.ops.wm.quit_blender\nq()\n", "bpy.ops.wm.quit_blender")):
            with self.subTest(code):
                self.assertEqual(bridge._uncatchable_exit_calls(code), [what])
        self.assertEqual(bridge._uncatchable_exit_calls("import os\nq = os.getcwd\nq()\n"), [])

    def test_exit_does_not_close_stdin(self):
        import io
        fake = io.StringIO("input")
        with mock.patch.object(sys, "stdin", fake):
            for name in ("exit", "quit"):
                response = self.run_code("print('x')\n{:s}()\n".format(name))
                self.assertEqual(response["status"], "error")
                self.assertFalse(fake.closed, name)
            self.assertFalse(sys.stdin.closed)

    def test_quit_answer_keeps_preflight_notes(self):
        response = self.run_code("import bpy\nexit()\nx = bpy.context.selected_objects[0]\n")
        self.assertEqual(response["status"], "error")
        self.assertTrue(response.get("preflight_notes"), response)

    def test_wording_for_non_systemexit(self):
        for exc in ("KeyboardInterrupt", "GeneratorExit"):
            message = self.run_code("raise " + exc + "\n")["message"]
            self.assertIn("stop Coworker's bridge", message)
            self.assertNotIn("end Blender", message)

    def test_state_is_released_after_a_caught_quit(self):
        """The real sandbox on a fake ``bpy.ops``: stdout, ``sys.exit`` and the operator factory are
        all back after a caught quit."""
        fake_ops = types.ModuleType("bpy.ops")
        factory = lambda module, func: None            # noqa: E731
        fake_ops._op_create_function = factory
        fake_bpy = types.ModuleType("bpy")
        fake_bpy.ops = fake_ops
        out, exit_before = sys.stdout, sys.exit
        with mock.patch.dict(sys.modules, {"bpy": fake_bpy, "bpy.ops": fake_ops}), \
                mock.patch.object(sandbox, "WeakSandboxForLLM", self._real_sandbox):
            for code in ("import bpy\nexit()\n", "import bpy\nraise KeyboardInterrupt\n"):
                response = bridge._execute_code(code, strict_json=False).response
                self.assertEqual(response["status"], "error")
                self.assertIs(sys.stdout, out)
                self.assertIs(sys.exit, exit_before)
                self.assertIs(fake_ops._op_create_function, factory)


TestReviewFixes._real_sandbox = sandbox.WeakSandboxForLLM


if __name__ == "__main__":
    unittest.main()
