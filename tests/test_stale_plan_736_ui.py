# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""#736, the wiring in ``ui_chat``: the code of ``_auto_toggle``, ``_auto_finish``,
``_auto_after_turn`` and the Carry Out the Plan operator is sliced out of ui_chat.py and run with
stand-ins for Blender (the way ``test_tab_menu`` does), against the real plan, Auto and thread
modules.

Not run here (they need a window): the Plan panel's drawing of the state words and the plan hooks
that ``_acp`` gets (``thread_request`` / ``thread_plan`` / ``thread_mode``); the External Agent
test in ``test_stale_plan_736`` runs the same wiring written out by hand.
"""

import importlib.util
import sys
import threading
import types
import unittest
from pathlib import Path

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = "bfacw_stale736_pkg"


def _module(name):
    spec = importlib.util.spec_from_file_location("{:s}.{:s}".format(_PKG, name), _ADDON / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    setattr(sys.modules[_PKG], name, mod)
    return mod


def _slice(src, name):
    for marker in ("\ndef {:s}(".format(name), "\nclass {:s}(".format(name)):
        start = src.find(marker)
        if start >= 0:
            break
    else:
        raise LookupError(name)
    end = src.find("\n\n\n", start + 1)
    return src[start + 1:end if end >= 0 else len(src)]


_pkg = types.ModuleType(_PKG)
_pkg.__path__ = []
sys.modules[_PKG] = _pkg
threads = _module("threads")
auto_mode = _module("auto_mode")
goal_plan = _module("goal_plan")

_STEPS = ["Search the library for chrome", "Read the tags", "Report the asset"]


class _State:
    def __init__(self):
        self.conversation_history, self.turn_active = [], False
        self.error, self.warning, self.is_thinking = "", "", False


class _Store:
    def __init__(self):
        self.goal = goal_plan.GoalPlan()


class TestUiWiring(unittest.TestCase):
    NAMES = ("_auto_toggle", "_auto_finish", "_auto_after_turn", "BFACW_OT_plan_execute")

    def setUp(self):
        self.reg = threads.ThreadRegistry(make_state=_State, make_store=_Store, default_objects=True)
        self.thread = self.reg.default
        self.store = _Store()
        self.timers, self.sent = [], []
        self.chat_send_result = {"CANCELLED"}
        self.states = {}
        sm = types.SimpleNamespace(store_lock=threading.Lock(), goal_plan=goal_plan)
        auto_answers, auto_threads = {}, set()
        for name, mod in (
                ("session_memory", sm),
                ("coworker_api", types.SimpleNamespace(auto_answers=auto_answers)),
                ("risky_steps", types.SimpleNamespace(auto_threads=auto_threads))):
            setattr(_pkg, name, mod)
            sys.modules[_PKG + "." + name] = mod
        prefs = types.SimpleNamespace(auto_max_hours=8, auto_max_turns=30)
        context = types.SimpleNamespace(
            preferences=types.SimpleNamespace(addons={_PKG: types.SimpleNamespace(preferences=prefs)}),
            window_manager=types.SimpleNamespace(bfacw_chat_props=types.SimpleNamespace(
                chat_mode="PLAN", chat_input="")))
        self.context = context
        owner = self

        def chat_send(**_kw):
            if owner.chat_send_result == {"FINISHED"}:     # the send really happened: the turn's request
                owner.store.goal.set_request(context.window_manager.bfacw_chat_props.chat_input,
                                             context.window_manager.bfacw_chat_props.chat_mode)
            return owner.chat_send_result

        bpy = types.SimpleNamespace(
            app=types.SimpleNamespace(timers=types.SimpleNamespace(
                register=lambda fn, first_interval=0.0: owner.timers.append(fn))),
            ops=types.SimpleNamespace(bfacw=types.SimpleNamespace(chat_send=chat_send)),
            context=context, types=types.SimpleNamespace(Context=object))
        ac = types.SimpleNamespace(
            _memory=lambda _t: types.SimpleNamespace(store=owner.store),
            thread_state=lambda t: owner.states.setdefault(t.id, _State()),
            thread_queue=lambda _t: types.SimpleNamespace(pending_count=0))
        ns = {
            "__name__": _PKG + ".ui_chat", "__package__": _PKG, "bpy": bpy, "Operator": object,
            "agent_controller": ac, "_acp": None, "_log": types.SimpleNamespace(redact=lambda s: s),
            "_thread_title": lambda t: "Chat", "_tag_chat_regions_redraw": lambda: None,
            "_is_external_agent": lambda _c=None: False, "_auto_send": lambda *_a: None,
            "_ui_store": lambda _c=None: owner.store, "_ui_state": lambda _c=None: _State(),
            "time": __import__("time"),
        }
        src = (_ADDON / "ui_chat.py").read_text(encoding="utf-8")
        exec(compile("\n\n\n".join(_slice(src, n) for n in self.NAMES), "ui_chat.py", "exec"), ns)  # noqa: S102
        self.ns = ns
        self.auto_answers = auto_answers

    # -- helpers
    def goal(self):
        return self.store.goal

    def propose(self):
        self.goal().set_request("Which asset is tagged chrome? Plan it.", "PLAN")
        self.goal().apply_update({"steps": _STEPS})

    def finish_turn(self, **state):
        st = self.ns["agent_controller"].thread_state(self.thread)
        st.error = state.get("error", "")
        self.thread.auto["err_before"] = ""
        self.ns["_auto_after_turn"](self.thread)

    # -- Auto mode
    def test_turning_auto_on_for_a_proposed_plan_runs_it(self):
        self.propose()
        self.ns["_auto_toggle"](self.thread, True, self.context)
        self.assertIsNotNone(self.thread.auto["run"])
        self.assertEqual(self.goal().state, "running")

    def test_auto_that_is_on_does_not_pick_up_a_plan_a_plan_turn_proposes(self):
        self.ns["_auto_toggle"](self.thread, True, self.context)
        self.assertEqual(self.goal().state, "")
        self.propose()                                  # the turn that just ended proposed a plan
        self.finish_turn()
        self.assertIsNone(self.thread.auto["run"])      # Auto stopped: no plan to follow
        self.assertEqual(self.goal().state, "proposed")
        self.assertEqual(self.timers, [])               # no "continue" was sent

    def test_auto_on_a_running_plan_sends_continue(self):
        self.propose()
        self.ns["_auto_toggle"](self.thread, True, self.context)
        self.goal().set_request("[Auto mode] go", "AGENT")
        self.finish_turn()
        self.assertIsNotNone(self.thread.auto["run"])
        self.assertEqual(len(self.timers), 1)

    def test_stop_in_auto_mode_leaves_the_plan_running_and_pinned_as_on_main(self):
        g = self.goal()
        g.set_request("make a hut", "AGENT")
        g.apply_update({"steps": ["walls", "roof", "door"], "done": [1]})
        self.ns["_auto_toggle"](self.thread, True, self.context)
        self.thread.auto["user_stop"] = True            # the Stop button
        self.finish_turn()
        self.assertIsNone(self.thread.auto["run"])
        self.assertEqual(g.state, "running")
        g.set_request("continue", "AGENT")
        self.assertIn("Plan (1/3 done)", g.render_block())

    def test_turning_auto_off_or_closing_the_tab_leaves_the_plan_running(self):
        g = self.goal()
        g.set_request("make a hut", "AGENT")
        g.apply_update({"steps": ["walls", "roof", "door"], "done": [1]})
        self.ns["_auto_toggle"](self.thread, True, self.context)
        self.ns["_auto_toggle"](self.thread, False, self.context)    # also what closing the tab does
        self.assertIsNone(self.thread.auto["run"])
        self.assertEqual(g.state, "running")

    # -- Carry Out the Plan
    def _carry_out(self):
        op = self.ns["BFACW_OT_plan_execute"]()
        return op.execute(self.context)

    def test_carry_out_whose_send_is_cancelled_leaves_the_plan_proposed(self):
        self.propose()
        self.chat_send_result = {"CANCELLED"}
        self.assertEqual(self._carry_out(), {"CANCELLED"})
        self.assertEqual(self.goal().state, "proposed")
        self.assertTrue(self.context.window_manager.bfacw_chat_props.chat_input.startswith(
            goal_plan.CARRY_OUT_PREFIX))

    def test_carry_out_that_is_sent_runs_the_plan(self):
        self.propose()
        self.chat_send_result = {"FINISHED"}
        self.assertEqual(self._carry_out(), {"FINISHED"})
        self.assertEqual(self.goal().state, "running")
        self.assertEqual(self.context.window_manager.bfacw_chat_props.chat_mode, "AGENT")


if __name__ == "__main__":
    unittest.main()
