# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The helper Local model (#757): the video tools that ask a model work on any chat engine.

Stand-ins only (no Blender, no llama-server, no model): a fake process, a fake health check and a clock, and for the
end-to-end cases a small HTTP server that the fake process "is" (it answers ``/health`` and the chat endpoint on the
port the helper launched it with).

* the decision table of where a question goes, for every engine and state;
* the helper's own port, and its command line built by the chat's own function;
* one Local model at a time, both ways (the helper never starts beside the chat's server; the chat's start stops the
  helper first);
* the idle stop and the clock reset; a request in flight is never cut;
* the memory check: enough, not enough (the words), cannot tell; what the speech server holds;
* no vision configured; Esc during the start; a failed start (the server's last log lines); a failure is not retried;
* unregister and quit reap it; the chat's state, status and config are never touched;
* the dialog's line.

Run with::

    python -m unittest tests.test_helper_model_757 -v
"""

__all__ = ()

import copy
import dataclasses
import importlib
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_REPO = Path(__file__).resolve().parents[1]
_ADDON = _REPO / "addon" / "bfa_coworker"


def _pkg() -> str:
    name = "bfacw_helper757_pkg"
    if name not in sys.modules:
        pkg = types.ModuleType(name)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[name] = pkg
    return name


hl = importlib.import_module(_pkg() + ".helper_llm")
llm = importlib.import_module(_pkg() + ".llm_manager")
aj = importlib.import_module(_pkg() + ".ask_json")
pg = importlib.import_module(_pkg() + ".process_guard")

GB = 1024 ** 3


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class FakeProc:
    """A ``subprocess.Popen`` stand-in.  With ``serve`` it answers /health and the chat endpoint on its ``--port``."""

    made: list = []

    def __init__(self, args, serve=False, exit_code=None, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.pid = 7000 + len(FakeProc.made)
        self.returncode = exit_code
        self.terminated = False
        self.port = int(args[args.index("--port") + 1])
        self.server = None
        self.bodies: list = []
        FakeProc.made.append(self)
        if serve:
            owner = self

            class Handler(BaseHTTPRequestHandler):
                def log_message(self, *a):
                    pass

                def do_GET(self):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"status":"ok"}')

                def do_POST(self):
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                    owner.bodies.append(body)
                    out = json.dumps({"choices": [{"message": {"content": json.dumps({"answer": "yes"})}}]}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(out)

            self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15
        self._close()

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        return self.returncode

    def _close(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.server = None


class Base(unittest.TestCase):
    """The helper with its edges replaced: a fake process, no sleeping, a clock, a model file on disk."""

    serve = False
    exit_code = None

    def setUp(self) -> None:
        FakeProc.made = []
        self.idle_gate = threading.Event()
        for k, v in dataclasses.asdict(llm.LLMState()).items():       # a test that ran the chat's start left its marks
            setattr(llm._state, k, v)
        llm._llama_process = None
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.model = self.dir / "vision-27b.gguf"
        self.model.write_bytes(b"x" * 1024)
        self.projector = self.dir / "mmproj.gguf"
        self.projector.write_bytes(b"y" * 512)
        self.clock = Clock()
        self.health_ports: set = set()
        self.free = [24000]
        self.gpus = [1]
        self.ram = [64000]
        self.speech = [False]
        self.guard: list = []
        self.cfg = llm.LLMConfig(model_filename="vision-27b.gguf", local_ctx_size=32768, local_port=8081,
                                 llama_backend="cuda")
        self.has_projector = [True]
        self.proc_kwargs = {"serve": self.serve, "exit_code": self.exit_code}
        self.started: list = []

        self.log_text = ""

        def popen(args, **kw):
            proc = FakeProc(args, **self.proc_kwargs, **kw)
            if self.log_text and hasattr(kw.get("stdout"), "write"):
                kw["stdout"].write(self.log_text)          # what the server prints into its log
                kw["stdout"].flush()
            self.started.append(proc)
            return proc

        patches = [
            mock.patch.object(hl, "clock", self.clock),
            mock.patch.object(hl, "sleep", self._sleep),
            mock.patch.object(hl, "popen", popen),
            mock.patch.object(hl, "health", lambda port, timeout=2.0: port in self.health_ports or (
                self.serve and any(p.port == port and p.server is not None for p in FakeProc.made))),
            mock.patch.object(hl, "free_vram_mib", lambda fresh=False: self.free[0]),
            mock.patch.object(hl, "gpu_count", lambda: self.gpus[0]),
            mock.patch.object(hl, "free_ram_mib", lambda: self.ram[0]),
            mock.patch.object(hl, "_request_redraw", lambda: None),
            mock.patch.object(hl, "_speech_running", lambda: self.speech[0]),
            mock.patch.object(hl, "log_path", lambda: self.dir / "helper.log"),
            mock.patch.object(hl, "IDLE_CHECK_S", 3600.0),
            mock.patch.object(llm, "find_llama_server", lambda: "C:/fake/llama-server.exe"),
            mock.patch.object(llm, "_server_supported_flags", lambda exe: None),
            mock.patch.object(llm, "autodetect_gpu_layers", lambda *a, **k: 99),
            mock.patch.object(llm, "_current_preset_extra_args", lambda: ()),
            mock.patch.object(llm, "resolve_gpu_backend", lambda b: "cuda" if b in ("auto", "cuda") else b),
            mock.patch.object(llm, "_get_models_dir", lambda: self.dir),
            mock.patch.object(llm, "gguf_info", lambda p: None),
            mock.patch.object(llm, "_resolve_mmproj_path", lambda p: self.projector if self.has_projector[0] else None),
            mock.patch.object(pg, "bind_to_parent", lambda proc, kind="", port=0: self.guard.append(("bind", kind, port))),
            mock.patch.object(pg, "forget", lambda pid: self.guard.append(("forget", pid))),
            mock.patch.object(pg, "kill_own", lambda kind: self.guard.append(("kill_own", kind)) or 0),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        hl.stop("test setup", "user")
        hl._job.should_stop = hl._job.progress = hl._job.failure = None
        hl._last_start = None
        hl._SETUP_CACHE.update(at=0.0, key=None, setup=None)
        self.addCleanup(self._teardown)

    def _teardown(self) -> None:
        self.idle_gate.set()
        hl.stop("test over", "user")
        for t in threading.enumerate():
            if t.name.startswith("bfacw-helper-start"):
                t.join(5)                  # a start that was still launching ends before the folder goes
        for p in FakeProc.made:
            p._close()

    def _sleep(self, seconds):
        """No waiting; the idle timer (a sleep as long as the idle check) waits until a test lets it look."""
        if seconds >= 3600.0:
            self.idle_gate.wait(10)
        else:
            time.sleep(0.002)

    # -- helpers --------------------------------------------------------------------------------------
    def setup_now(self, **kw) -> "hl.Setup":
        return hl.inspect_setup(self.cfg, str(self.model), fresh=True, **kw)

    def wait_phase(self, phase: str, seconds: float = 5.0) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if hl.get_state().phase == phase:
                return
            time.sleep(0.005)
        self.fail("the helper never reached {!r}: {!r}".format(phase, hl.get_state()))

    def start_helper(self, mode: str = "EXTERNAL_AGENT") -> "hl.Setup":
        setup = self.setup_now()
        hl.begin_start(self.cfg, setup, mode)
        return setup

    def decide(self, mode, *, running=False, starting=False, vision=False, existing=None):
        return hl.decide(mode, self.cfg, chat_running=running, chat_starting=starting, vision=vision,
                         existing_model_path=str(self.model) if existing is None else existing, fresh=True)


class TestDecisionTable(Base):
    """Where a question goes, for every engine and state (point 1 of the design)."""

    def test_remote_api_goes_to_the_remote_api_never_to_the_helper(self):
        for running in (False, True):
            self.assertEqual(self.decide("REMOTE_API", running=running).route, "remote")
        self.start_helper()
        self.assertEqual(self.decide("REMOTE_API").route, "remote")

    def test_a_running_chat_server_is_used_as_it_is(self):
        for mode in ("LOCAL_LLM", "EXTERNAL_AGENT", "EXTERNAL_HARNESS"):
            d = self.decide(mode, running=True)
            self.assertEqual((d.route, d.start), ("chat", False), mode)
        self.assertEqual(len(FakeProc.made), 0)

    def test_a_chat_server_that_is_starting_is_never_beside_a_second_model(self):
        for mode in ("LOCAL_LLM", "EXTERNAL_AGENT"):
            d = self.decide(mode, starting=True)
            self.assertEqual((d.route, d.code), ("none", "chat_starting"), mode)

    def test_chat_local_not_started_and_the_external_engines_go_to_the_helper(self):
        for mode in ("LOCAL_LLM", "EXTERNAL_AGENT", "EXTERNAL_HARNESS"):
            d = self.decide(mode)
            self.assertEqual((d.route, d.start), ("helper", True), mode)
            self.assertEqual(d.setup.model_name, "vision-27b.gguf")

    def test_a_running_helper_is_used_not_started_again(self):
        self.start_helper()
        for mode in ("LOCAL_LLM", "EXTERNAL_AGENT", "EXTERNAL_HARNESS"):
            d = self.decide(mode)
            self.assertEqual((d.route, d.start), ("helper", False), mode)

    def test_no_model_set_up_says_so_and_the_external_kind_is_kept_for_the_agent_hand_over(self):
        self.cfg.model_filename = "missing.gguf"
        d = self.decide("EXTERNAL_AGENT", existing="")
        self.assertEqual((d.route, d.code, d.message), ("none", "no_model", "No Local model is set up: the job goes to your agent."))
        with mock.patch.object(llm, "_find_model_in_hf_cache", lambda repo, name: None):
            hl._peek_setup(self.cfg, "", fresh=True)
            with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, "", False, False)):
                with self.assertRaises(aj.Unavailable) as cm:
                    hl.resolve("Find Highlights")
                routed = cm.exception
            self.assertEqual(routed.kind, "external")
            self.assertEqual(len(FakeProc.made), 0)
            with mock.patch.object(hl, "_gather", lambda: ("LOCAL_LLM", self.cfg, "", False, False)):
                with self.assertRaises(aj.Unavailable) as cm:
                    hl.resolve("Find Highlights")
            self.assertEqual((cm.exception.kind, str(cm.exception)), ("no_engine", hl.NO_MODEL))

    def test_no_llama_server_installed_nothing_starts(self):
        with mock.patch.object(llm, "find_llama_server", lambda: None):
            d = self.decide("EXTERNAL_AGENT")
        self.assertEqual((d.route, d.code), ("none", "no_server"))

    def test_faces_need_a_projector_checked_before_any_start(self):
        self.has_projector[0] = False
        d = self.decide("EXTERNAL_AGENT", vision=True)
        self.assertEqual((d.route, d.code, d.message), ("none", "no_vision", hl.NO_VISION))
        self.assertEqual(len(FakeProc.made), 0)
        self.assertEqual(self.decide("EXTERNAL_AGENT", vision=False).route, "helper")      # text tools: no projector needed
        self.has_projector[0] = True
        self.assertEqual(self.decide("EXTERNAL_AGENT", vision=True).route, "helper")

    def test_unavailable_kinds(self):
        self.has_projector[0] = False
        hl._peek_setup(self.cfg, str(self.model), fresh=True)
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
            with self.assertRaises(aj.Unavailable) as cm:
                hl.resolve("Follow subject", True)
        self.assertEqual((cm.exception.kind, cm.exception.code), ("no_vision", "no_vision"))


class TestMemoryCheck(Base):
    def test_enough_memory_starts(self):
        self.free[0] = 40000
        got = self.setup_now()
        self.assertEqual((got.problem, got.fits), ("", True))
        self.assertGreater(got.need_mib, 1024)

    def test_not_enough_memory_nothing_starts_and_the_words(self):
        with mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
                ctx=32768, kv_q8=False, need_mib=20000, free_mib=a[3], fits=False)):
            self.free[0] = 6144
            d = self.decide("EXTERNAL_AGENT")
            self.assertEqual((d.route, d.code), ("none", "no_memory"))
            self.assertIn("needs about 20.6 GB of graphics memory, 6.0 GB is free", d.message)
            self.assertIn("it was not started", d.message)
            with self.assertRaises(aj.Unavailable):
                hl.begin_start(self.cfg, d.setup, "EXTERNAL_AGENT")
        self.assertEqual(len(FakeProc.made), 0)

    def test_the_number_in_the_message_is_the_one_checked(self):
        with mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
                ctx=32768, kv_q8=False, need_mib=18896, free_mib=a[3], fits=False)):
            self.free[0] = 12288
            got = self.setup_now()
        self.assertEqual(got.problem, "no_memory")
        self.assertIn("needs about 19.5 GB of graphics memory, 12.0 GB is free", got.message)     # 18,896 MiB + 1 GB kept free

    def test_cannot_tell_goes_ahead_and_says_so(self):
        self.free[0] = None
        got = self.setup_now()
        self.assertEqual((got.problem, got.fits, got.free_mib), ("", None, None))
        self.assertIn("could not be read", hl._line_for(hl.Decision("helper", start=True, setup=got), "", False).text)
        self.start_helper()
        self.wait_phase("starting")
        self.assertEqual(hl.get_state().note, "free graphics memory could not be read")

    def test_the_speech_server_is_named_when_it_runs(self):
        with mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
                ctx=32768, kv_q8=False, need_mib=20000, free_mib=4000, fits=False)):
            self.speech[0] = True
            self.assertIn("speech server", self.setup_now().message)
            self.speech[0] = False
            self.assertNotIn("speech server", self.setup_now().message)

    def test_a_cpu_backend_has_no_graphics_memory_check(self):
        self.cfg.llama_backend = "cpu"
        got = self.setup_now()
        self.assertEqual((got.problem, got.gpu, got.free_mib, got.fits), ("", False, 64000, True))
        self.free[0] = 1          # the card is not looked at on a CPU run
        self.assertEqual(self.setup_now().problem, "")


class TestHelperServer(Base):
    serve = True

    def test_own_port_never_the_chats_and_the_chats_command_line_builder(self):
        self.start_helper()
        self.wait_phase("ready")
        proc = FakeProc.made[0]
        args = proc.args
        port = int(args[args.index("--port") + 1])
        self.assertNotEqual(port, self.cfg.local_port)
        self.assertEqual(hl.get_state().port, port)
        self.assertEqual(args[args.index("--model") + 1], str(self.model))
        self.assertEqual(args[args.index("--mmproj") + 1], str(self.projector))
        self.assertIn("--jinja", args)
        self.assertEqual(args[args.index("--parallel") + 1], "1")
        self.assertEqual(args[args.index("--ctx-size") + 1], "32768")
        expected = llm.build_launch_args("C:/fake/llama-server.exe", port=port, ctx_size=32768, ngpu_layers=99, gpu=True,
                                         kv_q8=False, slots=1, model_path=str(self.model), mmproj_path=self.projector)
        self.assertEqual(args, expected)
        self.assertIn(("bind", "llama-helper", port), self.guard)        # its own kind: the chat's Stop never ends it

    def test_the_chats_port_is_never_picked(self):
        for _ in range(30):
            self.assertNotEqual(hl.pick_port(avoid=8081), 8081)
        taken = hl.pick_port()
        self.assertGreater(hl.pick_port(avoid=taken), 0)

    def test_a_second_tool_at_once_starts_no_second_server(self):
        setup = self.start_helper()
        hl.begin_start(self.cfg, setup, "EXTERNAL_AGENT")
        hl.begin_start(self.cfg, setup, "EXTERNAL_AGENT")
        self.wait_phase("ready")
        hl.begin_start(self.cfg, setup, "EXTERNAL_AGENT")
        self.assertEqual(len(FakeProc.made), 1)

    def test_the_helper_never_starts_beside_the_chats_server(self):
        setup = self.setup_now()
        running = llm.LLMState(is_running=True)
        with mock.patch.object(llm, "get_state", lambda: running):
            with self.assertRaises(aj.Unavailable):
                hl.begin_start(self.cfg, setup, "EXTERNAL_AGENT")
        with mock.patch.object(llm, "start_in_progress", lambda: True):
            with self.assertRaises(aj.Unavailable):
                hl.begin_start(self.cfg, setup, "EXTERNAL_AGENT")
        self.assertEqual(len(FakeProc.made), 0)

    def test_the_chats_start_stops_the_helper_first_and_the_chat_is_not_touched(self):
        self.start_helper()
        self.wait_phase("ready")
        proc = FakeProc.made[0]
        with mock.patch.object(llm, "_start_local_llama", lambda *a, **k: None):
            llm.start_local_llama()
        self.assertTrue(proc.terminated)
        self.assertEqual((hl.get_state().phase, hl.get_state().stopped_by), ("off", "chat"))
        self.assertFalse(hl.is_alive())

    def test_yield_to_chat_with_nothing_running_does_nothing(self):
        self.guard.clear()
        self.assertFalse(hl.yield_to_chat())
        self.assertEqual(self.guard.count(("kill_own", "llama-helper")), 1)       # the backstop only

    def test_a_tool_waiting_for_a_helper_the_chat_took_is_told(self):
        self.proc_kwargs["serve"] = False
        self.start_helper()
        self.wait_phase("starting")
        errors: list = []

        def waiter():
            try:
                hl.ensure_ready()
            except aj.Unavailable as ex:
                errors.append(str(ex))
        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.05)
        hl.yield_to_chat()
        t.join(5)
        self.assertEqual(len(errors), 1)
        self.assertIn("Coworker's own Local model is starting", errors[0])

    def test_unregister_and_quit_reap_it(self):
        self.start_helper()
        self.wait_phase("ready")
        proc = FakeProc.made[0]
        hl.cleanup()
        self.assertTrue(proc.terminated)
        self.assertFalse(hl.is_alive())
        self.assertEqual(hl.get_state().stopped_by, "closing")
        self.assertIn(("kill_own", "llama-helper"), self.guard)
        self.assertIn(("forget", proc.pid), self.guard)
        init = (_ADDON / "__init__.py").read_text(encoding="utf-8")
        self.assertIn("helper_llm.cleanup()", init)
        self.assertLess(init.index("whisper_manager.cleanup()"), init.index("helper_llm.cleanup()"))
        self.assertIn('"llama-helper"', (_ADDON / "process_guard.py").read_text(encoding="utf-8"))

    def test_the_chats_stop_does_not_end_the_helper(self):
        self.start_helper()
        self.wait_phase("ready")
        killed: list = []
        with mock.patch.object(pg, "kill_own", lambda kind: killed.append(kind) or 0), \
                mock.patch.object(pg, "reap_orphans", lambda: 0):
            llm.stop_local_llama()
        self.assertEqual(killed, ["llama-server"])
        self.assertTrue(hl.is_alive())

    def test_ask_through_the_helper_end_to_end(self):
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
            target, transport = aj.resolve_engine("Find Highlights")
        self.assertIn(":0/", target[0])                      # lazy: the port is filled in once the helper answers
        ask = aj.make_asker(target, transport)
        schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
        steps: list = []
        hl.bind_job(lambda: False, steps.append)
        got = ask([{"role": "user", "content": "?"}], schema)
        self.assertEqual(got.value, {"answer": "yes"})
        self.assertEqual(len(FakeProc.made), 1)
        self.assertEqual(len(FakeProc.made[0].bodies), 1)
        self.assertEqual(FakeProc.made[0].bodies[0]["response_format"]["type"], "json_schema")
        self.assertEqual(hl.get_state().in_flight, 0)
        # a second tool at once: the same server, no second start
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
            target2, transport2 = aj.resolve_engine("Make Chapters")
        hl.bind_job(lambda: False, None)
        aj.make_asker(target2, transport2)([{"role": "user", "content": "?"}], schema)
        self.assertEqual(len(FakeProc.made), 1)
        self.assertEqual(len(FakeProc.made[0].bodies), 2)

    def test_the_chats_state_config_and_status_are_never_touched(self):
        before_state = copy.deepcopy(llm.get_state())
        before_cfg = copy.deepcopy(llm.get_config())
        before_proc = llm.get_llama_process()
        before_error = llm._state.error
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
            target, transport = aj.resolve_engine("Find Highlights")
        hl.bind_job(lambda: False, None)
        schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
        aj.make_asker(target, transport)([{"role": "user", "content": "?"}], schema)
        self.assertEqual(llm.get_state(), before_state)
        self.assertFalse(llm.get_state().is_running)
        self.assertEqual(llm.get_config(), before_cfg)
        self.assertEqual(llm._state.error, before_error)
        self.assertIs(llm.get_llama_process(), before_proc)
        hl.check_idle(self.clock.t + hl.IDLE_STOP_S + 1)
        hl.stop("done")
        self.assertEqual(llm.get_state(), before_state)
        self.assertEqual(llm._state.error, before_error)


class TestIdleStop(Base):
    serve = True

    def ready(self):
        self.start_helper()
        self.wait_phase("ready")
        return FakeProc.made[0]

    def test_five_minutes_is_the_named_constant(self):
        self.assertEqual(hl.IDLE_STOP_S, 300.0)

    def test_stops_after_the_idle_time_and_not_before(self):
        proc = self.ready()
        last = hl.get_state().last_used
        self.assertFalse(hl.check_idle(last + hl.IDLE_STOP_S - 1))
        self.assertTrue(hl.is_alive())
        self.assertTrue(hl.check_idle(last + hl.IDLE_STOP_S))
        self.assertTrue(proc.terminated)
        self.assertEqual((hl.get_state().phase, hl.get_state().stopped_by, hl.get_state().port), ("off", "idle", 0))

    def test_a_tool_call_resets_the_clock(self):
        self.ready()
        self.clock.t += 200
        with hl.job():
            self.clock.t += 50
        last = hl.get_state().last_used
        self.assertEqual(last, self.clock.t)
        self.assertFalse(hl.check_idle(self.clock.t + 250))
        self.assertTrue(hl.check_idle(self.clock.t + 300))

    def test_a_request_in_flight_is_never_cut(self):
        proc = self.ready()
        with hl.job():
            self.assertFalse(hl.check_idle(self.clock.t + 10 * hl.IDLE_STOP_S))
            self.assertFalse(proc.terminated)
        self.assertFalse(hl.check_idle(self.clock.t + hl.IDLE_STOP_S - 1))       # the clock counts from the answer

    def test_survives_a_file_load(self):
        # model state, not scene state: nothing in the helper listens to a file load
        src = (_ADDON / "helper_llm.py").read_text(encoding="utf-8")
        self.assertNotIn("load_post", src)
        self.assertNotIn("load_pre", src)

    def test_a_server_that_died_is_noticed(self):
        proc = self.ready()
        proc.returncode = 1
        self.assertTrue(hl.check_idle(self.clock.t))
        st = hl.get_state()
        self.assertEqual((st.phase, st.fail_code), ("failed", "failed"))        # not an idle stop: it is not started again by itself
        self.assertIn("exited (exit code 1", st.error)

    def test_a_job_that_asks_again_after_the_idle_stop_starts_it_again(self):
        self.ready()
        hl.check_idle(self.clock.t + hl.IDLE_STOP_S + 1)
        self.assertFalse(hl.is_alive())
        hl.bind_job(lambda: False, None)
        port = hl.ensure_ready()
        self.assertEqual(port, hl.get_state().port)
        self.assertEqual(len(FakeProc.made), 2)

    def test_the_idle_thread_ends_with_the_server(self):
        self.ready()
        self.assertTrue(hl._idle_thread.is_alive())
        with mock.patch.object(hl, "sleep", lambda s: time.sleep(0.002)):
            hl.stop("x")
            self.idle_gate.set()
            hl._idle_thread.join(3)
        self.assertFalse(hl._idle_thread.is_alive())


class TestStartFailures(Base):
    def test_esc_during_the_start_stops_the_start_and_the_tool(self):
        self.proc_kwargs.update(serve=False)
        self.start_helper()
        self.wait_phase("starting")
        steps: list = []
        stop = threading.Event()
        errors: list = []

        def worker():
            hl.bind_job(stop.is_set, steps.append)
            try:
                hl.ensure_ready()
            except aj.Unavailable as ex:
                errors.append(ex)
        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.05)
        self.assertEqual(steps, ["Starting the Local model"])
        self.assertEqual(hl.get_state().phase, "starting")
        stop.set()
        t.join(5)
        self.assertEqual(len(errors), 1)
        self.assertIn("was stopped", str(errors[0]))
        self.assertTrue(FakeProc.made[0].terminated)
        self.assertEqual((hl.get_state().phase, hl.get_state().stopped_by), ("off", "user"))
        self.assertEqual(llm.get_state(), llm.LLMState())

    def test_the_status_line(self):
        self.assertEqual(hl.status_text(12.4), "Starting the Local model, 12 s")

    def test_the_line_says_starting_then_ready_once_each(self):
        self.serve = True
        self.proc_kwargs.update(serve=True)
        steps: list = []
        self.start_helper()
        hl.bind_job(lambda: False, steps.append)
        hl.ensure_ready()
        self.assertEqual(steps[-1], hl.READY_TEXT)
        self.assertLessEqual(steps.count(hl.STARTING_TEXT), 1)
        steps.clear()
        hl.ensure_ready()                  # already running: it says nothing
        self.assertEqual(steps, [])

    def test_a_failed_start_ends_the_tool_with_the_servers_last_log_lines(self):
        self.proc_kwargs.update(exit_code=1)
        self.log_text = chr(10).join("line {:d}".format(n) for n in range(30)) + chr(10) + "ggml_cuda: out of memory" + chr(10)
        self.start_helper()
        self.wait_phase("failed")
        hl.bind_job(lambda: False, None)
        with self.assertRaises(aj.Unavailable) as cm:
            hl.ensure_ready()
        text = str(cm.exception)
        self.assertIn("exited while starting (exit code 1", text)
        self.assertIn("ggml_cuda: out of memory", text)
        self.assertIn("line 29", text)
        self.assertEqual(llm.get_state(), llm.LLMState())             # the chat shows nothing of it
        self.assertEqual(llm._state.error, "")
        # the job's next question fails at once: no second start
        with self.assertRaises(aj.Unavailable):
            hl.ensure_ready()
        self.assertEqual(len(FakeProc.made), 1)

    def test_a_server_that_never_gets_ready_is_waited_for_then_stopped_at_the_cap(self):
        self.proc_kwargs.update(serve=False)
        with mock.patch.object(llm, "_READY_HARD_CAP", -1.0):
            self.start_helper()
            self.wait_phase("failed")
        self.assertIn("still loading", hl.get_state().error)
        self.assertTrue(FakeProc.made[0].terminated)

    def test_a_launch_that_raises_is_a_failed_start(self):
        with mock.patch.object(hl, "popen", mock.Mock(side_effect=OSError("access denied"))):
            self.start_helper()
            self.wait_phase("failed")
        self.assertIn("access denied", hl.get_state().error)
        self.assertEqual(llm.get_state(), llm.LLMState())


class TestDialogLine(Base):
    def line(self, mode="EXTERNAL_AGENT", vision=False, prime=True, **kw):
        if prime:          # a draw never waits for the first look at the files: have it done
            hl._cached_setup(self.cfg, str(self.model), fresh=True)
        with mock.patch.object(hl, "_gather", lambda: (mode, self.cfg, str(self.model), kw.get("running", False),
                                                       kw.get("starting", False))):
            return hl.dialog_line(vision)

    def test_starts_the_local_model_for_this(self):
        got = self.line()
        self.assertEqual(got.level, "INFO")
        self.assertTrue(got.text.startswith("Starts the Local model vision-27b.gguf for this (about "))
        self.assertIn("GB of graphics memory; stops by itself after 5 minutes", got.text)
        self.assertEqual(got.buttons, ())

    def test_a_cold_draw_does_not_wait_for_the_files(self):
        gate = threading.Event()
        real = hl.inspect_setup
        with mock.patch.object(hl, "inspect_setup", lambda *a, **k: (gate.wait(5), real(*a, **k))[1]):
            first = self.line(prime=False)
            self.assertEqual(first.text, hl.CHECKING)
            self.assertEqual(len(FakeProc.made), 0)
            gate.set()
            hl._SETUP_CACHE["thread"].join(5)
        self.assertTrue(self.line(prime=False).text.startswith("Starts the Local model"))

    def test_uses_the_model_that_is_running(self):
        self.assertEqual(self.line(running=True).text, "Uses the Local model that is running.")

    def test_a_remote_api_keeps_its_own_wording(self):
        self.assertIsNone(self.line("REMOTE_API"))

    def test_no_model_has_the_setup_button(self):
        self.cfg.model_filename = "none.gguf"
        self.model = self.dir / "gone.gguf"
        got = self.line()
        self.assertEqual((got.text, got.buttons), ("No Local model is set up: the job goes to your agent.", ("setup",)))
        got = self.line("LOCAL_LLM")
        self.assertEqual((got.text, got.level, got.buttons), (hl.NO_MODEL, "ERROR", ("setup",)))
        got = self.line(vision=True)
        self.assertEqual(got.text, "No Local model is set up: faces are not found; looking at what moves only.")

    def test_faces_without_a_projector_say_so_with_the_setup_button(self):
        self.has_projector[0] = False
        got = self.line(vision=True)
        self.assertEqual((got.text, got.buttons), (hl.NO_VISION, ("setup",)))
        self.assertEqual(len(FakeProc.made), 0)

    def test_not_enough_memory_offers_to_stop_the_speech_server_only_when_it_runs(self):
        with mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
                ctx=32768, kv_q8=False, need_mib=20000, free_mib=4000, fits=False)):
            self.assertEqual(self.line().buttons, ())
            hl._SETUP_CACHE.update(at=0.0, key=None, setup=None)
            self.speech[0] = True
            got = self.line()
        self.assertEqual(got.buttons, ("speech",))
        self.assertIn("needs about", got.text)

    def test_the_privacy_kind_follows_the_route(self):
        hl._cached_setup(self.cfg, str(self.model), fresh=True)
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
            self.assertEqual(hl.privacy_kind("external"), "local")
            self.assertEqual(hl.privacy_kind("remote"), "remote")
        self.cfg.model_filename = "none.gguf"
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, "", False, False)),                 mock.patch.object(llm, "_find_model_in_hf_cache", lambda repo, name: None):
            hl._cached_setup(self.cfg, "", fresh=True)
            self.assertEqual(hl.privacy_kind("external"), "external")

    def test_a_dialog_that_cannot_start_the_model_does_not_say_the_text_goes_to_the_agent(self):
        with mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
                ctx=32768, kv_q8=False, need_mib=20000, free_mib=4000, fits=False)):
            hl._cached_setup(self.cfg, str(self.model), fresh=True)
            with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
                self.assertEqual(hl.privacy_kind("external"), "external")                  # Find Highlights: the agent
                self.assertEqual(hl.privacy_kind("external", purpose="Make Chapters"), "none")   # no hand-off: nothing asked
        hp = importlib.import_module(_pkg() + ".highlight_picks")
        text, kind = hp.engine_line("none")
        self.assertEqual(kind, "none")
        self.assertIn("nothing is asked", text)

    def test_the_dialogs_draw_the_one_line(self):
        for name in ("highlight_picks_ops.py", "chapters_ops.py", "ui_context_menus.py", "reframe.py"):
            self.assertIn("helper_llm", (_ADDON / name).read_text(encoding="utf-8"), name)


class TestOneWayThroughAskJson(Base):
    def test_chat_local_route_points_at_the_chats_port(self):
        self.cfg.local_port = 8099
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), True, False)):
            target, _transport = aj.resolve_engine("Make Chapters")
        self.assertEqual(target[0], "http://127.0.0.1:8099/v1/chat/completions")
        self.assertEqual(len(FakeProc.made), 0)

    def test_remote_route_is_the_remote_api(self):
        self.cfg.remote_api_url = "https://api.example.test/v1"
        self.cfg.remote_model = "m"
        with mock.patch.object(hl, "_gather", lambda: ("REMOTE_API", self.cfg, str(self.model), False, False)):
            target, _transport = aj.resolve_engine("Make Chapters")
        self.assertEqual(target[0], "https://api.example.test/v1/chat/completions")
        self.assertEqual(len(FakeProc.made), 0)

    def test_a_chat_that_is_starting_is_refused_not_doubled(self):
        with mock.patch.object(hl, "_gather", lambda: ("LOCAL_LLM", self.cfg, str(self.model), False, True)):
            with self.assertRaises(aj.Unavailable) as cm:
                aj.resolve_engine("Make Chapters")
        self.assertEqual(cm.exception.code, "chat_starting")
        self.assertEqual(len(FakeProc.made), 0)

    def test_resolve_begins_the_start_and_returns_at_once(self):
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_HARNESS", self.cfg, str(self.model), False, False)):
            target, _transport = aj.resolve_engine("Follow subject", True)
        self.assertTrue(target[0].startswith("http://127.0.0.1:0/"))
        self.assertIn(hl.get_state().phase, ("checking", "starting", "ready"))


class TestToolsAreWired(Base):
    """Each tool's worker binds its Stop to the helper's start, and Follow Subject's faces go through the one engine."""

    def test_every_worker_binds_its_stop_and_status(self):
        for name in ("highlight_picks_ops.py", "chapters_ops.py", "translate_ops.py", "reframe_subjects.py"):
            self.assertIn("helper_llm.bind_job(", (_ADDON / name).read_text(encoding="utf-8"), name)

    def test_follow_subjects_faces_use_the_one_engine_with_vision(self):
        rf = importlib.import_module(_pkg() + ".reframe_follow")
        seen: list = []
        with mock.patch.object(aj, "resolve_engine", lambda purpose, vision=False, fetch=None: seen.append((purpose, vision))
                               or (("http://127.0.0.1:0/v1/chat/completions", "", ""), lambda *a, **k: None)):
            rf.resolve_box_asker()
        self.assertEqual(seen, [("Follow subject", True)])

    def test_the_follow_notice_for_an_agent_is_local_when_the_helper_can_serve(self):
        rf = importlib.import_module(_pkg() + ".reframe_follow")
        hl._cached_setup(self.cfg, str(self.model), fresh=True)
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
            self.assertIn("stay on this machine", rf.engine_notice("EXTERNAL_AGENT"))
        self.has_projector[0] = False
        hl._SETUP_CACHE.update(at=0.0, key=None, setup=None)
        hl._cached_setup(self.cfg, str(self.model), fresh=True)
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
            self.assertIn("screen activity only", rf.engine_notice("EXTERNAL_AGENT"))


if __name__ == "__main__":
    unittest.main()
