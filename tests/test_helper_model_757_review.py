# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The helper Local model (#757), the review's round: what each tool does when the helper cannot serve, one true line per
case, the chat's config never written, the idle stop and a request arriving in its gap, nothing slow on the main
thread, Esc with two waiters, a restart that checks again, memory on a CPU run and with more than one card, the context
of the running helper, the chat's start with the helper stopping badly, and the chat's own launch command line
byte for byte against a record made from main.

Stand-ins only.  Run with::

    python -m unittest tests.test_helper_model_757_review -v
"""

__all__ = ()

import contextlib
import importlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_helper_model_757 as B  # noqa: E402
import test_highlights_616 as T616  # noqa: E402
import test_translate_batches_694 as T694  # noqa: E402
import test_follow_motion_758 as T758  # noqa: E402

hl, llm, aj, pg, FakeProc = B.hl, B.llm, B.aj, B.pg, B.FakeProc
_ADDON = B._ADDON
ORIGINAL_LOG_PATH = hl.log_path
ORIGINAL_FREE_VRAM = hl.free_vram_mib
ORIGINAL_REQUEST_REDRAW = hl._request_redraw

EXTERNAL = ("EXTERNAL_AGENT", "EXTERNAL_HARNESS")
REASONS = ("no_model", "no_server", "no_memory", "chat_starting")


class Reasons(B.Base):
    """Puts the helper in each state it can refuse in."""

    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: [p.stop() for p in getattr(self, "_active", [])])

    def make(self, reason: str):
        """``(setup lookup primed, chat_starting)`` so that ``decide`` finds *reason*."""
        self.cfg.model_filename = "vision-27b.gguf"
        existing = str(self.model)
        starting = False
        for p in getattr(self, "_active", []):
            p.stop()                                  # the last reason's stand-ins go before the next one's start
        patches = self._active = []
        if reason == "no_model":
            self.cfg.model_filename = "missing.gguf"
            existing = ""
            patches.append(mock.patch.object(llm, "_find_model_in_hf_cache", lambda repo, name: None))
        elif reason == "no_server":
            patches.append(mock.patch.object(llm, "find_llama_server", lambda: None))
        elif reason == "no_memory":
            patches.append(mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
                ctx=32768, kv_q8=False, need_mib=20000, free_mib=a[3], fits=False)))
            self.free[0] = 700
        elif reason == "chat_starting":
            starting = True
        for p in patches:
            p.start()
        hl._SETUP_CACHE.update(at=0.0, key=None, setup=None)
        hl._peek_setup(self.cfg, existing, fresh=True)
        return existing, starting

    def decision(self, mode, reason, purpose="Find Highlights", vision=False):
        existing, starting = self.make(reason)
        return hl.decide(mode, self.cfg, chat_running=False, chat_starting=starting, vision=vision, purpose=purpose,
                         existing_model_path=existing, setup=hl._peek_setup), existing, starting


class TestEveryReasonIsExternalOnAnExternalEngine(Reasons):
    """Point 1: on an External engine every "the helper cannot serve" reason keeps the hand-off to the agent."""

    def test_the_kind_for_every_reason_and_engine(self):
        for mode in EXTERNAL + ("LOCAL_LLM",):
            for reason in REASONS:
                d, existing, starting = self.decision(mode, reason)
                with mock.patch.object(hl, "_gather", lambda: (mode, self.cfg, existing, False, starting)):
                    with self.assertRaises(aj.Unavailable) as cm:
                        hl.resolve("Find Highlights")
                self.assertEqual(cm.exception.kind, "external" if mode in EXTERNAL else "no_engine", (mode, reason))
                self.assertEqual(cm.exception.code, reason)
                if mode in EXTERNAL:
                    self.assertTrue(str(cm.exception).endswith("the job goes to your agent."), str(cm.exception))
        self.assertEqual(len(FakeProc.made), 0)

    def test_a_failed_start_and_a_stop_are_external_too(self):
        for code in ("failed", "stopped"):
            self.assertEqual(hl._unavailable("x", code, "EXTERNAL_AGENT").kind, "external")
            self.assertEqual(hl._unavailable("x", code, "LOCAL_LLM").kind, "no_engine")

    def test_the_memory_message_keeps_the_reason(self):
        d, _e, _s = self.decision("EXTERNAL_AGENT", "no_memory")
        self.assertEqual(d.message, "The Local model vision-27b.gguf needs about 20.6 GB of graphics memory, 0.7 GB is "
                                    "free: it was not started, the job goes to your agent.")

    def _raise_for(self, ajm, mode, reason):
        d, _e, _s = self.decision(mode, reason)
        err = hl._unavailable(d.message, reason, mode)
        return ajm.Unavailable(str(err), err.kind)

    def test_suggest_highlights_hands_the_search_to_the_agent_for_every_reason(self):
        class Case(T616._Base):
            def runTest(self):
                pass
        for reason in REASONS:
            case = Case()
            case.setUp()
            try:
                exc = self._raise_for(T616.AJ, "EXTERNAL_AGENT", reason)
                case._patch(T616.AJ, "resolve_asker", mock.Mock(side_effect=exc))
                out = case.tools.tool_suggest_highlights("auto")
                self.assertEqual(out["mode"], "read_and_propose", reason)
                self.assertIn("read_edit_sentences", out["message"])
                self.assertIn("the job goes to your agent", out["message"])
                local = self._raise_for(T616.AJ, "LOCAL_LLM", reason)
                case._patch(T616.AJ, "resolve_asker", mock.Mock(side_effect=local))
                out = case.tools.tool_suggest_highlights("auto")
                self.assertNotIn("mode", out, reason)
                self.assertIn("nothing can be asked", out["message"])
            finally:
                case.doCleanups()

    def test_translate_captions_goes_to_the_chat_for_a_small_job_for_every_reason(self):
        for reason in REASONS:
            ops, _bpy, _scene, _strips, _undo, patch = T694._load_ops(T694.captions(120))
            exc = self._raise_for(T694.AJ, "EXTERNAL_AGENT", reason)
            with mock.patch.dict(sys.modules, patch), mock.patch.object(T694.AJ, "resolve_asker", mock.Mock(side_effect=exc)):
                self.assertEqual(ops.begin(T694._path(T694.TB.MAX_LINES), "Spanish"), ("chat", ""), reason)
                status, why = ops.begin(T694._path(T694.TB.MAX_LINES + 1), "Spanish")
            self.assertEqual(status, "error")
            self.assertIn("goes through the chat", why)

    def test_make_chapters_does_without_the_agent_and_says_why(self):
        d, _e, _s = self.decision("EXTERNAL_AGENT", "no_memory", purpose="Make Chapters")
        self.assertIn("nothing can be asked", d.message)
        self.assertNotIn("agent", d.message)

    def test_follow_subject_keeps_its_screen_only_fallback_with_the_reason(self):
        d, _e, _s = self.decision("EXTERNAL_AGENT", "no_memory", vision=True)
        self.assertEqual(d.message, "The Local model vision-27b.gguf needs about 20.6 GB of graphics memory, 0.7 GB is "
                                    "free: it was not started.")          # the tool adds "Looking at what moves only."
        v = hl.verdict(d, "EXTERNAL_AGENT", "Follow subject", True)
        self.assertIn("faces are not found; looking at what moves only", v.text)


class TestOneTrueLine(Reasons):
    """Point 2: the dialog's line and the privacy line come from the decision the run acts on and never disagree."""

    def test_every_engine_reason_and_tool(self):
        for mode in EXTERNAL + ("LOCAL_LLM",):
            for reason in REASONS:
                for purpose in ("Find Highlights", "Make Chapters", "Translate Captions", "Follow subject"):
                    vision = purpose == "Follow subject"
                    d, existing, starting = self.decision(mode, reason, purpose, vision)
                    v = hl.verdict(d, mode, purpose, vision)
                    with mock.patch.object(hl, "_gather", lambda: (mode, self.cfg, existing, False, starting)):
                        with self.assertRaises(aj.Unavailable) as cm:
                            hl.resolve(purpose, vision)
                    label = (mode, reason, purpose)
                    hands_off = cm.exception.kind == "external" and purpose in hl.AGENT_PURPOSES
                    if vision:
                        self.assertIn("faces are not found; looking at what moves only", v.text, label)
                        continue
                    self.assertEqual(v.privacy == "external", hands_off, label)
                    self.assertEqual("the job goes to your agent" in v.text, hands_off, label)
                    self.assertEqual("nothing can be asked" in v.text, not hands_off, label)
                    self.assertEqual(v.privacy == "none", not hands_off, label)
                    # the run says the same words as the dialog, apart from the tense
                    self.assertEqual(str(cm.exception).replace("was not started", "will not be started"), v.text, label)
        self.assertEqual(len(FakeProc.made), 0)

    def test_the_words_before_a_run(self):
        d, _e, _s = self.decision("LOCAL_LLM", "no_memory")
        text = hl.verdict(d, "LOCAL_LLM").text
        self.assertIn("it will not be started", text)
        self.assertNotIn("nothing was started", text)

    def test_no_model_lines(self):
        d, _e, _s = self.decision("EXTERNAL_AGENT", "no_model")
        v = hl.verdict(d, "EXTERNAL_AGENT")
        self.assertEqual((v.text, v.buttons), ("No Local model is set up: the job goes to your agent.", ("setup",)))
        d, _e, _s = self.decision("EXTERNAL_AGENT", "no_model", "Follow subject", True)
        self.assertEqual(hl.verdict(d, "EXTERNAL_AGENT", "Follow subject", True).text,
                         "No Local model is set up: faces are not found; looking at what moves only.")
        d, _e, _s = self.decision("LOCAL_LLM", "no_model")
        self.assertEqual(hl.verdict(d, "LOCAL_LLM").text, "No Local model is set up: nothing can be asked.")


def fake_bpy(prefs):
    bpy = types.ModuleType("bpy")
    bpy.context = types.SimpleNamespace(preferences=types.SimpleNamespace(
        addons={hl.__package__: types.SimpleNamespace(preferences=prefs)}))
    bpy.path = types.SimpleNamespace(abspath=lambda p: p)
    bpy.app = mock.MagicMock()
    return mock.patch.dict(sys.modules, {"bpy": bpy})


class TestTheChatsConfigIsNeverWritten(B.Base):
    """Point 3: the helper reads the chat's config and builds a copy; it never calls ``set_config``."""

    def prefs(self, **kw):
        p = types.SimpleNamespace(operating_mode="EXTERNAL_AGENT", existing_model_path=str(self.model),
                                  llama_source="Bundled", llama_path="", llama_backend="cpu", model_repo_id="r",
                                  model_filename="vision-27b.gguf", downloaded_models_dir=str(self.dir),
                                  local_ctx_size=16384, local_kv_cache_quant=True, local_server_verbose=False,
                                  hf_token="", chats_at_once=1, local_side_by_side=False)
        for k, v in kw.items():
            setattr(p, k, v)
        return p

    def test_the_real_gather_leaves_the_chats_config_alone(self):
        chat = llm.get_config()
        chat.local_port = 8099                           # what the chat's start switched to when 8081 was busy
        chat.llama_backend = "auto"
        llm.set_config(chat)
        before = llm.get_config()
        with fake_bpy(self.prefs()), mock.patch.object(llm, "set_config", side_effect=AssertionError("set_config")):
            for _ in range(3):
                mode, cfg, existing, running, starting = hl._gather()
        self.assertEqual((mode, cfg.llama_backend, cfg.local_ctx_size, cfg.local_kv_cache_quant), ("EXTERNAL_AGENT", "cpu", 16384, True))
        self.assertEqual(llm.get_config(), before)
        self.assertEqual(llm.get_config().local_port, 8099)
        self.assertEqual(llm.get_config().llama_backend, "auto")
        self.assertIsNot(cfg, llm._config)

    def test_a_whole_cycle_with_the_real_gather_touches_nothing_of_the_chat(self):
        self.serve = True
        self.proc_kwargs.update(serve=True)
        before_state, before_cfg = llm.get_state(), llm.get_config()
        before_error = llm._state.error
        with fake_bpy(self.prefs(llama_backend="cuda")), \
                mock.patch.object(llm, "set_config", side_effect=AssertionError("set_config")):
            target, transport = aj.resolve_engine("Find Highlights")
            hl.bind_job(lambda: False, None)
            schema = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}
            aj.make_asker(target, transport)([{"role": "user", "content": "?"}], schema)
            hl.check_idle(self.clock.t + hl.IDLE_STOP_S + 1)
        self.assertEqual(llm.get_state(), before_state)
        self.assertEqual(llm.get_config(), before_cfg)
        self.assertEqual(llm._state.error, before_error)


class TestIdleStopAndTheGap(B.Base):
    serve = True

    def ready(self):
        self.start_helper()
        self.wait_phase("ready")
        return FakeProc.made[0]

    def test_a_question_arriving_in_the_gap_starts_a_fresh_server(self):
        proc = self.ready()
        last = hl.get_state().last_used
        seen = {}
        real = hl._terminate

        def slow_terminate(p):
            # the idle stop has decided and marked: a question arriving now must not use the dying server
            def asker():
                hl.bind_job(lambda: False, None)
                with hl.job():
                    seen["port"] = hl.ensure_ready()
            t = threading.Thread(target=asker)
            t.start()
            seen["thread"] = t
            time.sleep(0.05)
            real(p)
        with mock.patch.object(hl, "_terminate", slow_terminate):
            self.assertTrue(hl.check_idle(last + hl.IDLE_STOP_S))
        seen["thread"].join(5)
        self.assertTrue(proc.terminated)
        self.assertEqual(len(FakeProc.made), 2)
        self.assertEqual(seen["port"], FakeProc.made[1].port)
        self.assertNotEqual(seen["port"], proc.port)

    def test_a_request_that_is_out_before_the_check_is_never_cut(self):
        proc = self.ready()
        with hl.job():
            self.assertFalse(hl.check_idle(self.clock.t + 10 * hl.IDLE_STOP_S))
        self.assertFalse(proc.terminated)

    def test_the_transport_counts_the_request_before_it_waits(self):
        calls = []
        wrapped = hl.wrap_transport(lambda url, *a, **k: calls.append((url, hl.get_state().in_flight)) or {"ok": 1})
        self.ready()
        hl.bind_job(lambda: False, None)
        wrapped("http://127.0.0.1:0/v1/chat/completions")
        self.assertEqual(calls[0][1], 1)
        self.assertIn(":{:d}/".format(hl.get_state().port), calls[0][0])

    def test_a_start_while_the_idle_timer_is_leaving_never_ends_without_a_timer(self):
        gate = threading.Event()
        entered = threading.Event()

        def sleeper(s):
            entered.set()
            gate.wait(5)
        hl.stop("x", "user")
        with hl._lock:
            hl._idle_running = True
        with mock.patch.object(hl, "sleep", sleeper):
            t = threading.Thread(target=hl._idle_loop, name="bfacw-helper-idle")
            hl._idle_thread = t
            t.start()
            entered.wait(5)                              # the timer is between its sleep and its look: the state is "off"
            hl.begin_start(self.cfg, self.setup_now(), "EXTERNAL_AGENT")
            gate.set()
            time.sleep(0.3)
            self.assertTrue(t.is_alive())               # it saw the start: it goes on
            self.assertTrue(hl._idle_running)
            hl.stop("done", "user")
            gate.set()
            t.join(10)
        self.assertFalse(hl._idle_running)
        self.start_helper()                              # and a start after it left starts a new one
        self.assertTrue(hl._idle_running)
        self.assertTrue(hl._idle_thread.is_alive())


class TestNothingSlowOnTheMainThread(Reasons):
    """Point 5."""

    def test_resolve_with_a_cold_cache_returns_without_calling_a_slow_reader(self):
        main = threading.current_thread()
        called = []

        def guard(name):
            def inner(*a, **k):
                called.append((name, threading.current_thread() is main))
                return None
            return inner
        hl._SETUP_CACHE.update(at=0.0, key=None, setup=None, thread=None)
        gate = threading.Event()
        real = hl.inspect_setup

        def slow(*a, **k):
            called.append(("inspect_setup", threading.current_thread() is main))
            gate.wait(5)
            return real(*a, **k)
        with mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)), \
                mock.patch.object(hl, "inspect_setup", slow), \
                mock.patch.object(llm, "gguf_info", guard("gguf_info")), \
                mock.patch.object(hl, "free_vram_mib", guard("free_vram")), \
                mock.patch.object(hl, "gpu_count", guard("gpu_count")):
            t0 = time.monotonic()
            target, transport = aj.resolve_engine("Find Highlights")
            took = time.monotonic() - t0
            self.assertLess(took, 1.0)
            self.assertTrue(target[0].startswith("http://127.0.0.1:0/"))
            time.sleep(0.1)
            self.assertEqual(hl.get_state().phase, "checking")
            gate.set()
            self.wait_phase("starting")
        self.assertTrue(called)
        self.assertFalse([c for c in called if c[1]], called)         # every slow reader ran on a worker

    def test_the_memory_is_read_again_right_before_a_start_on_the_worker(self):
        self.free[0] = 24000
        hl._peek_setup(self.cfg, str(self.model), fresh=True)           # the cache says it fits
        self.free[0] = 300                                              # then something took the memory
        with mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
                ctx=32768, kv_q8=False, need_mib=20000, free_mib=a[3], fits=(a[3] or 0) - 1024 >= 20000)), \
                mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
            target, transport = aj.resolve_engine("Find Highlights")
            hl.bind_job(lambda: False, None)
            with self.assertRaises(aj.Unavailable) as cm:
                hl.ensure_ready("Find Highlights")
        self.assertEqual(cm.exception.code, "no_memory")
        self.assertEqual(cm.exception.kind, "external")
        self.assertIn("0.3 GB is free", str(cm.exception))
        self.assertEqual(len(FakeProc.made), 0)

    def test_the_worker_says_it_is_checking_and_esc_ends_the_check(self):
        gate = threading.Event()
        real = hl.inspect_setup
        hl._SETUP_CACHE.update(at=0.0, key=None, setup=None, thread=None)
        steps: list = []
        stop = threading.Event()
        with mock.patch.object(hl, "inspect_setup", lambda *a, **k: (gate.wait(5), real(*a, **k))[1]), \
                mock.patch.object(hl, "_gather", lambda: ("EXTERNAL_AGENT", self.cfg, str(self.model), False, False)):
            aj.resolve_engine("Find Highlights")
            errors: list = []

            def worker():
                hl.bind_job(stop.is_set, steps.append)
                try:
                    hl.ensure_ready()
                except aj.Unavailable as ex:
                    errors.append(ex)
            t = threading.Thread(target=worker)
            t.start()
            time.sleep(0.1)
            self.assertEqual(steps, ["Checking the Local model set up"])
            stop.set()
            t.join(5)
            gate.set()
        self.assertEqual(len(errors), 1)
        self.assertEqual(hl.get_state().phase, "off")


class TestTwoWaiters(B.Base):
    """Point 6: Esc in one tool ends only that tool's wait."""

    def setUp(self):
        super().setUp()
        self.proc_kwargs.update(serve=False)

    def waiter(self, stop):
        out = {}

        def run():
            hl.bind_job(stop.is_set, None)
            try:
                hl.ensure_ready()
                out["ok"] = True
            except aj.Unavailable as ex:
                out["error"] = ex
        t = threading.Thread(target=run)
        t.start()
        return t, out

    def test_the_start_goes_on_while_another_tool_waits_and_stops_when_nobody_does(self):
        self.start_helper()
        self.wait_phase("starting")
        a_stop, b_stop = threading.Event(), threading.Event()
        ta, a = self.waiter(a_stop)
        tb, b = self.waiter(b_stop)
        time.sleep(0.15)
        self.assertEqual(hl.get_state().waiters, 2)
        a_stop.set()
        ta.join(5)
        self.assertIn("error", a)
        self.assertEqual(hl.get_state().phase, "starting")              # B still waits: the start goes on
        self.assertFalse(FakeProc.made[0].terminated)
        b_stop.set()
        tb.join(5)
        self.assertIn("error", b)
        self.assertTrue(FakeProc.made[0].terminated)                    # nobody waits: it stops
        self.assertEqual((hl.get_state().phase, hl.get_state().stopped_by), ("off", "user"))

    def test_a_request_in_flight_keeps_it(self):
        self.start_helper()
        self.wait_phase("starting")
        stop = threading.Event()
        t, out = self.waiter(stop)
        time.sleep(0.1)
        with hl.job():
            stop.set()
            t.join(5)
            self.assertIn("error", out)
            self.assertFalse(FakeProc.made[0].terminated)

    def test_the_other_tool_gets_its_answer_when_the_server_comes_up(self):
        self.start_helper()
        self.wait_phase("starting")
        a_stop, b_stop = threading.Event(), threading.Event()
        ta, a = self.waiter(a_stop)
        tb, b = self.waiter(b_stop)
        time.sleep(0.1)
        a_stop.set()
        ta.join(5)
        self.health_ports.add(FakeProc.made[0].port)
        tb.join(5)
        self.assertTrue(b.get("ok"))


class TestRestartsCheckAgainAndADeadServerIsNotRestarted(B.Base):
    serve = True

    def test_a_restart_after_the_idle_stop_checks_the_memory_again(self):
        self.start_helper()
        self.wait_phase("ready")
        hl.check_idle(self.clock.t + hl.IDLE_STOP_S + 1)
        self.assertEqual(hl.get_state().stopped_by, "idle")
        with mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
                ctx=32768, kv_q8=False, need_mib=20000, free_mib=a[3], fits=False)):
            hl.bind_job(lambda: False, None)
            with self.assertRaises(aj.Unavailable) as cm:
                hl.ensure_ready()
        self.assertEqual(cm.exception.code, "no_memory")
        self.assertEqual(len(FakeProc.made), 1)

    def test_a_server_that_died_while_ready_is_failed_with_its_log_lines_and_not_restarted(self):
        self.log_text = "line 1\nggml_cuda_init: out of memory\n"
        self.start_helper()
        self.wait_phase("ready")
        proc = FakeProc.made[0]
        proc.returncode = 3
        proc._close()
        hl.bind_job(lambda: False, None)
        with self.assertRaises(aj.Unavailable) as cm:
            hl.ensure_ready()
        text = str(cm.exception)
        self.assertEqual(cm.exception.code, "failed")
        self.assertIn("exit code 3", text)
        self.assertIn("out of memory", text)
        self.assertEqual(hl.get_state().stopped_by, "")            # not recorded as an idle stop
        with self.assertRaises(aj.Unavailable):                    # the same run: the second half of a retry
            hl.ensure_ready()
        self.assertEqual(len(FakeProc.made), 1)

    def test_a_new_run_after_a_failure_may_start_it_again(self):
        self.start_helper()
        self.wait_phase("ready")
        FakeProc.made[0].returncode = 3
        FakeProc.made[0]._close()
        self.assertTrue(hl.check_idle(self.clock.t))
        self.assertEqual(hl.get_state().phase, "failed")
        d = self.decide("EXTERNAL_AGENT")
        self.assertEqual((d.route, d.start), ("helper", True))


class TestMemoryWhereTheCheckMissesIt(B.Base):
    """Point 8."""

    def plan(self, need):
        return mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
            ctx=32768, kv_q8=False, need_mib=need, free_mib=a[3], fits=True))

    def test_a_cpu_run_is_checked_against_free_ram(self):
        self.cfg.llama_backend = "cpu"
        self.ram[0] = 6000
        with self.plan(7000):
            got = self.setup_now()
        self.assertEqual(got.problem, "no_memory")
        self.assertIn("needs about 6.9 GB of memory, 5.9 GB is free", got.core)
        self.ram[0] = 12000
        with self.plan(7000):
            self.assertEqual(self.setup_now().problem, "")
        self.ram[0] = 7000 + hl.RAM_MARGIN_MIB - 1
        with self.plan(7000):
            self.assertEqual(self.setup_now().problem, "no_memory")        # the OS's share is kept

    def test_cannot_read_free_ram_goes_ahead_and_says_so(self):
        self.cfg.llama_backend = "cpu"
        self.ram[0] = None
        with self.plan(7000):
            got = self.setup_now()
        self.assertEqual((got.problem, got.fits, got.unsure), ("", None, "free memory could not be read"))
        v = hl.verdict(hl.Decision("helper", start=True, setup=got), "EXTERNAL_AGENT")
        self.assertIn("free memory could not be read, so it is tried anyway", v.text)

    def test_more_than_one_card_is_cannot_tell(self):
        self.gpus[0] = 2
        with mock.patch.object(hl, "free_vram_mib", ORIGINAL_FREE_VRAM), mock.patch.object(llm, "detect_free_vram_mib", lambda: 100), \
                mock.patch.object(llm, "_detect_free_vram_cached", lambda: 100), self.plan(20000):
            got = self.setup_now()
        self.assertEqual((got.problem, got.free_mib, got.fits), ("", None, None))
        self.assertEqual(got.unsure, "there is more than one graphics card")
        v = hl.verdict(hl.Decision("helper", start=True, setup=got), "EXTERNAL_AGENT")
        self.assertIn("more than one graphics card, so it is tried anyway", v.text)

    def test_one_card_is_still_refused(self):
        self.gpus[0] = 1
        with mock.patch.object(hl, "free_vram_mib", lambda fresh=False: 700), \
                mock.patch.object(llm, "plan_server_memory", lambda *a, **k: llm.ServerMemoryPlan(
                    ctx=32768, kv_q8=False, need_mib=20000, free_mib=700, fits=False)):
            self.assertEqual(self.setup_now().problem, "no_memory")

    def test_free_ram_is_read_with_the_systems_own_means(self):
        got = hl.free_ram_mib()
        self.assertTrue(got is None or got > 0)


class TestTheContextOfTheRunningHelper(B.Base):
    serve = True

    def test_the_tools_size_their_requests_from_the_running_helpers_context(self):
        sro = importlib.import_module(B._pkg() + ".scene_reader_ops")
        llm._config.local_ctx_size = 65536
        self.cfg.local_ctx_size = 16384
        self.assertEqual(sro.context_tokens(), 65536)                 # nothing runs: Preferences'
        self.start_helper()
        self.wait_phase("ready")
        llm._config.local_ctx_size = 8192                             # Preferences moved on
        self.assertEqual(hl.running_ctx(), 16384)
        self.assertEqual(sro.context_tokens(), 16384)
        hl.stop("x")
        self.assertEqual(sro.context_tokens(), 8192)

    def test_the_prefs_lock_row_looks_at_the_helper_too(self):
        src = (_ADDON / "preferences.py").read_text(encoding="utf-8")
        self.assertIn("_helper_up = _helper.is_alive()", src)
        self.assertIn("_model_loaded = _chat_loaded or _helper_up", src)
        self.assertIn("_stop.helper = not _chat_loaded", src)


class TestTranslateStaysGreyedOutForText(unittest.TestCase):
    """Point 9: only many captions are asked directly; any other text still needs the chat."""

    def namespace(self, ready, serve):
        src = (_ADDON / "ui_context_menus.py").read_text(encoding="utf-8")
        import ast
        tree = ast.parse(src)
        fns = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "BFACW_OT_translate")
        poll = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "poll")
        poll.decorator_list = []
        mod = ast.Module(body=[fns["allow_direct"], fns["_is_captions_path"], poll], type_ignores=[])
        ns = {"chat_ready": lambda: ready, "__package__": B._pkg(), "__name__": B._pkg() + ".menus",
              "BFACW_OT_translate": types.SimpleNamespace(direct_ok=False), "bpy": types.SimpleNamespace(types=types.SimpleNamespace(Context=object))}
        exec(compile(mod, "ui_context_menus", "exec"), ns)  # noqa: S102
        return ns

    def test_poll_with_the_chat_not_started(self):
        for serve, captions, expect in ((True, True, True), (True, False, False), (False, True, False)):
            ns = self.namespace(False, serve)
            captions_mod = types.ModuleType(B._pkg() + ".captions")
            captions_mod.TRANSLATE_PREFIX = "captions:"
            with mock.patch.dict(sys.modules, {B._pkg() + ".captions": captions_mod}), \
                    mock.patch.object(hl, "can_serve", lambda s=serve: s):
                ns["allow_direct"](captions)
                cls = ns["BFACW_OT_translate"]
                cls.poll_message_set = mock.Mock()
                self.assertEqual(ns["poll"](cls, None), expect, (serve, captions))
                if not expect:
                    cls.poll_message_set.assert_called_once()
                    self.assertIn("Start Coworker first", cls.poll_message_set.call_args[0][0])

    def test_poll_with_the_chat_started_is_always_true(self):
        ns = self.namespace(True, False)
        self.assertTrue(ns["poll"](ns["BFACW_OT_translate"], None))

    def test_the_captions_menu_sets_it_before_it_makes_the_button(self):
        src = (_ADDON / "captions_ops.py").read_text(encoding="utf-8")
        self.assertLess(src.index("ui_context_menus.allow_direct(True)"), src.index('layout.operator("bfacw.translate"'))


class TestSmallThings(B.Base):
    serve = True

    def test_use_hf_with_an_empty_repo_is_the_old_argument(self):
        args = llm.build_launch_args("exe", port=1, ctx_size=1, ngpu_layers=1, gpu=False, kv_q8=False,
                                     hf_repo="", hf_file="", use_hf=True)
        self.assertEqual(args[args.index("--hf-repo"):args.index("--hf-repo") + 4], ["--hf-repo", "", "--hf-file", ""])
        self.assertNotIn("None", args)

    def test_the_schema_memory_is_keyed_on_the_helpers_model_not_the_placeholder_url(self):
        aj.reset_schema_memory()
        self.start_helper()
        self.wait_phase("ready")
        calls = []

        def refuse(url, convo, tools, key, model, **kw):
            calls.append(kw.get("extra_body"))
            return None if kw.get("extra_body") else {"choices": [{"message": {"content": '{"a": 1}'}}]}
        wrapped = hl.wrap_transport(refuse)
        hl.bind_job(lambda: False, None)
        schema = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"]}
        aj.ask_json([{"role": "user", "content": "?"}], schema, target=hl.lazy_target(), transport=wrapped)
        self.assertTrue(any(k[0].startswith("helper:vision-27b") for k in aj._NO_SCHEMA))
        self.assertFalse(any(":0/" in k[0] for k in aj._NO_SCHEMA))
        aj.reset_schema_memory()

    def test_the_log_is_named_for_this_window(self):
        with mock.patch.object(hl, "log_path", ORIGINAL_LOG_PATH):
            self.assertIn(".{:d}.".format(os.getpid()), hl.log_path().name)
            self.assertTrue(hl.log_path().name.startswith("llama-server.helper."))

    def test_the_checking_line_is_drawn_again_when_the_look_ends(self):
        drawn = []
        hl._SETUP_CACHE.update(at=0.0, key=None, setup=None, thread=None)
        with mock.patch.object(hl, "_request_redraw", lambda: drawn.append(1)):
            self.assertIsNone(hl._peek_setup(self.cfg, str(self.model)))
            hl._SETUP_CACHE["thread"].join(5)
        self.assertEqual(drawn, [1])
        self.assertIsNotNone(hl._peek_setup(self.cfg, str(self.model)))

    def test_a_thread_never_touches_bpy_to_ask_for_a_redraw(self):
        calls = []
        area = types.SimpleNamespace(tag_redraw=lambda: calls.append(1))
        bpy = types.ModuleType("bpy")
        bpy.context = types.SimpleNamespace(window_manager=types.SimpleNamespace(
            windows=[types.SimpleNamespace(screen=types.SimpleNamespace(areas=[area, area]))]))
        bpy.app = types.SimpleNamespace(timers=mock.MagicMock())
        real = ORIGINAL_REQUEST_REDRAW
        hl._redraw_wanted[0] = False
        with mock.patch.dict(sys.modules, {"bpy": bpy}):
            hl.redraw_hook = None
            real()                                    # from a thread: a flag, nothing else
            bpy.app.timers.register.assert_not_called()
            self.assertEqual(calls, [])
            self.assertEqual(hl._redraw_tick(), 0.5)  # the main thread's timer takes it
            self.assertEqual(calls, [1, 1])
            self.assertEqual(hl._redraw_tick(), 0.5)
            self.assertEqual(calls, [1, 1])
            bpy.app.timers.is_registered = lambda fn: False
            hl.install_redraw_timer()
            bpy.app.timers.register.assert_called_once()

    def test_ready_now_is_true_only_for_a_server_that_answers(self):
        self.assertFalse(hl.ready_now())
        self.start_helper()
        self.assertFalse(hl.ready_now() and hl.get_state().phase != "ready")
        self.wait_phase("ready")
        self.assertTrue(hl.ready_now())
        FakeProc.made[0].returncode = 1
        self.assertFalse(hl.ready_now())


# -- the chat's own start, with the helper stopping first --------------------------------------------------------

def _t543():
    spec = importlib.util.spec_from_file_location("t543_757", Path(__file__).with_name("test_local_server_543.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_variant(llm_mod, variant):
    """The chat's real ``start_local_llama`` with a stand-in process, for one set of options: what it launched."""
    t = _t543()
    tmp = Path(tempfile.mkdtemp(dir=os.environ.get("TMP")))
    models = tmp / "models"
    models.mkdir()
    bundled = tmp / "bundled"
    bundled.mkdir()
    t.write_gguf(models / "tiny.gguf", t.HYBRID_META, t.TENSORS)
    proj = None
    if variant.get("projector"):
        proj = models / "mmproj-tiny.gguf"
        proj.write_bytes(b"GGUF" + b"\0" * 64)
    seen = {}

    class P(t._FakeProc):
        def __init__(self, args, **kw):
            super().__init__(args, **kw)
            seen["args"] = list(args)
            seen["kw"] = {k: v for k, v in kw.items() if k not in ("stdout", "stderr", "env", "preexec_fn", "creationflags",
                                                                  "start_new_session")}
            seen["env"] = dict(kw.get("env") or {})
    sup = variant.get("supported")
    patches = [
        mock.patch.object(llm_mod, "find_llama_server", lambda: str(bundled / "llama-server.exe")),
        mock.patch.object(llm_mod, "_llama_server_version", lambda _e: "version: 1 (test)"),
        mock.patch.object(llm_mod, "_server_supported_flags", lambda _e: sup),
        mock.patch.object(llm_mod, "_get_bundled_llama_dir", lambda: bundled),
        mock.patch.object(llm_mod, "_find_free_port", lambda p: p),
        mock.patch.object(llm_mod, "_get_models_dir", lambda: models),
        mock.patch.object(llm_mod, "_show_llama_console", lambda: variant.get("console", False)),
        mock.patch.object(llm_mod, "detect_free_vram_mib", lambda: variant.get("free", 30000)),
        mock.patch.object(llm_mod, "_detect_gpu_backend", lambda: variant.get("auto", "cuda")),
        mock.patch.object(llm_mod, "_resolve_mmproj_path", lambda _p: proj),
        mock.patch.object(llm_mod, "_current_preset_extra_args", lambda: tuple(variant.get("extra", ()))),
        mock.patch.object(llm_mod, "_find_model_in_hf_cache", lambda r, f: None),
        mock.patch.object(llm_mod._process_guard, "bind_to_parent", lambda *a, **k: None),
        mock.patch.object(llm_mod._process_guard, "forget", lambda *a, **k: None),
        mock.patch.object(llm_mod._process_guard, "kill_own", lambda *a, **k: 0),
        mock.patch.object(llm_mod._process_guard, "reap_orphans", lambda *a, **k: 0),
        mock.patch.object(llm_mod.subprocess, "Popen", P),
        mock.patch.object(llm_mod, "_llama_server_log_path", lambda: tmp / "llama-server.log"),
    ]
    if hasattr(os, "add_dll_directory"):
        patches.append(mock.patch.object(os, "add_dll_directory", lambda _d: None))
    for p in patches:
        p.start()
    try:
        cfg = llm_mod.LLMConfig(mode="local", model_repo_id=variant.get("repo", ""),
                                model_filename=variant.get("fname", "tiny.gguf"), downloaded_models_dir=str(models),
                                local_ctx_size=variant.get("ctx", 32768), llama_backend=variant.get("backend", "cuda"),
                                local_kv_cache_quant=variant.get("kvq", False),
                                local_server_verbose=variant.get("verbose", False), local_parallel=variant.get("slots", 1),
                                hf_token=variant.get("token", ""))
        llm_mod.set_config(cfg)
        llm_mod._llama_process = None
        proc = llm_mod.start_local_llama(allow_download=variant.get("dl", False))
        err = llm_mod.get_state().error
        llm_mod._llama_process = None
        env = seen.get("env", {})
        return {"args": [a.replace(str(tmp), "<TMP>").replace("\\", "/") for a in seen.get("args", [])], "kw": seen.get("kw"),
                # only what the launch itself adds (other tests may leave variables in the process environment)
                "env_extra": {k: v.replace(str(tmp), "<TMP>").replace("\\", "/") for k, v in env.items()
                              if k in ("HF_TOKEN", "HF_HOME", "HF_HUB_CACHE")},
                "path_first": env.get("PATH", "").replace(str(tmp), "<TMP>").replace("\\", "/").split(os.pathsep)[0],
                "launched": proc is not None, "err": err}
    finally:
        for p in patches:
            p.stop()
        shutil.rmtree(tmp, ignore_errors=True)


VARIANTS = {
    "cuda_default": {},
    "cuda_kvq": {"kvq": True},
    "cuda_tight_q8": {"free": 1100},
    "cuda_projector": {"projector": True},
    "cuda_slots3": {"slots": 3},
    "verbose": {"verbose": True},
    "cpu": {"backend": "cpu"},
    "cpu_kvq": {"backend": "cpu", "kvq": True},
    "vulkan": {"backend": "vulkan"},
    "auto_cpu": {"backend": "auto", "auto": "cpu"},
    "preset_extra": {"extra": ("--no-context-shift", "--temp", "0.6")},
    "help_filter": {"supported": {"--jinja", "--host", "--port", "--ctx-size", "--n-gpu-layers", "--model", "--parallel",
                                  "--batch-size"}, "extra": ("--no-context-shift",)},
    "token": {"token": "hf_x"},
    "console": {"console": True},
    "console_filter": {"console": True, "supported": {"--jinja", "--port"}},
    "ctx64k": {"ctx": 65536},
    "hf_download": {"fname": "missing.gguf", "repo": "org/repo", "dl": True, "token": "hf_y"},
    "hf_download_no_repo": {"fname": "missing.gguf", "repo": "", "dl": True},
}
GOLDEN = Path(__file__).with_name("golden_launch_args_757.json")


def load_standalone(root_file, name):
    spec = importlib.util.spec_from_file_location(name, root_file)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestTheChatsLaunchIsUnchanged(unittest.TestCase):
    """The chat's start builds its command line with the function the helper shares: byte for byte what main built."""

    def test_every_option_path_against_the_record_made_from_main(self):
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        mod = load_standalone(_ADDON / "llm_manager.py", "llm_golden_757")
        self.assertEqual(sorted(golden), sorted(VARIANTS))
        for name, variant in VARIANTS.items():
            self.assertEqual(run_variant(mod, variant), golden[name], name)


class TestTheChatsStartWithTheHelperStoppingFirst(B.Base):
    """Point 13: the real ``yield_to_chat`` and the real ``_start_local_llama``."""

    serve = True

    def chat_start(self):
        return run_variant(llm, {})

    def test_the_helper_stops_first_and_the_chat_launches(self):
        self.start_helper()
        self.wait_phase("ready")
        proc = FakeProc.made[0]
        out = self.chat_start()
        self.assertTrue(out["launched"])
        self.assertTrue(proc.terminated)
        self.assertEqual(hl.get_state().stopped_by, "chat")
        self.assertFalse(llm.start_in_progress())

    def test_a_helper_that_raises_in_its_stop_does_not_block_the_chat(self):
        self.start_helper()
        self.wait_phase("ready")
        with mock.patch.object(hl, "yield_to_chat", side_effect=RuntimeError("boom")):
            out = self.chat_start()
        self.assertTrue(out["launched"])
        self.assertFalse(llm.start_in_progress())

    def test_a_slow_helper_stop_is_waited_for_before_the_chat_launches(self):
        self.start_helper()
        self.wait_phase("ready")
        order = []
        real = hl._terminate

        def slow(p):
            time.sleep(0.3)
            real(p)
            order.append("helper stopped")
        with mock.patch.object(hl, "_terminate", slow):
            out = self.chat_start()
        order.append("chat launched" if out["launched"] else "chat refused")
        self.assertEqual(order, ["helper stopped", "chat launched"])
        self.assertFalse(llm.start_in_progress())

    def test_a_standalone_llm_manager_has_no_helper_and_says_nothing(self):
        mod = load_standalone(_ADDON / "llm_manager.py", "llm_standalone_757")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            mod._yield_to_chat()
        self.assertNotIn("relative import", buf.getvalue())
        self.assertEqual(buf.getvalue(), "")


class TestFrameSubjectUsesTheHelperOnlyWhenItIsUp(T758.TestAsker):
    """Frame Subject (#758) never starts a model: it may use the helper only when it is ready right now."""

    def setUp(self):
        self.h = importlib.import_module(T758.rf.reframe_follow.__package__ + ".helper_llm")
        self.addCleanup(self.reset)
        self.reset()
        self.kick = mock.patch.object(self.h, "kick").start()
        self.begin = mock.patch.object(self.h, "begin_start").start()
        self.addCleanup(mock.patch.stopall)

    def reset(self):
        with self.h._lock:
            self.h._proc = None
            for k, v in dataclasses_asdict().items():
                setattr(self.h._state, k, v)

    def state(self, phase, port=0, vision=True, alive=True):
        with self.h._lock:
            self.h._proc = types.SimpleNamespace(poll=lambda: None if alive else 1, terminate=lambda: None)
            self.h._state.phase, self.h._state.port, self.h._state.vision = phase, port, vision
            self.h._state.last_used = 1.0

    def assert_never_started(self):
        self.kick.assert_not_called()
        self.begin.assert_not_called()
        self.assertEqual(self.h._state.phase in ("checking",), False)

    def test_helper_off_looks_at_what_moves(self):
        self.assertEqual(self._ask("EXTERNAL_AGENT", False), (None, "no face finding with an agent: looked at what moves"))
        self.assertEqual(self._ask("LOCAL_LLM", False), (None, "no model running: looked at what moves"))
        self.assertEqual(self.h._state.phase, "off")
        self.assert_never_started()

    def test_helper_starting_or_checking_is_not_waited_for(self):
        for phase in ("checking", "starting"):
            self.state(phase, port=5555)
            self.assertEqual(self._ask("LOCAL_LLM", False), (None, "no model running: looked at what moves"))
            self.assertEqual(self.h._state.phase, phase)
        self.kick.assert_not_called()
        self.begin.assert_not_called()

    def test_helper_ready_is_asked_and_counts_as_a_use(self):
        for mode in ("LOCAL_LLM", "EXTERNAL_AGENT", "EXTERNAL_HARNESS"):
            self.state("ready", port=5555)
            ask, note = self._ask(mode, False)
            self.assertTrue(callable(ask) and ask != "ASKER", mode)
            self.assertEqual(note, "asked the Local model that was running")
            self.assertGreater(self.h._state.last_used, 1.0)
        self.assert_never_started()

    def test_each_request_counts_as_a_use(self):
        self.state("ready", port=5555)
        seen = []
        wrapped = self.h.use_ready(lambda *a, **k: seen.append(self.h._state.in_flight) or {"ok": 1})
        wrapped("u")
        self.assertEqual(seen, [1])
        self.assertEqual(self.h._state.in_flight, 0)

    def test_helper_ready_without_a_projector_or_with_a_dead_process_is_not_used(self):
        self.state("ready", port=5555, vision=False)
        self.assertEqual(self._ask("LOCAL_LLM", False)[0], None)
        self.state("ready", port=5555, alive=False)
        self.assertEqual(self._ask("LOCAL_LLM", False)[0], None)
        self.assert_never_started()

    def test_the_chats_own_server_running_is_asked_first(self):
        self.state("ready", port=5555)
        self.assertEqual(self._ask("LOCAL_LLM", True), ("ASKER", ""))

    def test_a_remote_engine_never_uses_the_helper_and_faces_only_is_refused(self):
        self.state("ready", port=5555)
        self.assertEqual(self._ask("REMOTE_API", False, url="https://x")[0], None)
        self.state("off")
        with self.assertRaises(T758.rf.reframe_follow.Unavailable):
            self._ask("LOCAL_LLM", False, "face")
        self.assert_never_started()


def dataclasses_asdict():
    import dataclasses
    return dataclasses.asdict(hl.HelperState())


if __name__ == "__main__":
    unittest.main()
