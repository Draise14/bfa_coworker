# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""#736: a plan only proposed in Plan mode is not the plan of a later, unrelated request.

The plan has ONE state (proposed / running / done / stopped) that changes only through
``goal_plan.propose / start / finish / stop``; every path that feeds the plan to a model or acts
on it asks ``goal_plan.active_for_turn``.  One test per path:

* the pinned block and the session goal (the original case, three requests and "go ahead");
* the model's own words ("Step 1 is done") in an unrelated turn;
* the auto-continue round note and the step-budget wrap-up of the turn loop;
* Auto mode;
* refining a plan under way in Plan mode;
* Carry Out the Plan (a cancelled send), a chat saved before the state existed;
* the External Agent's plan event that is still queued when the next turn starts.
"""

import importlib
import os
import sys
import time
import types
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from test_goal_plan_hardening import (  # noqa: E402
    _HardeningBase, _gp, _move, _plan_call, _tool_call_msg,
)

_ADDON = os.path.join(os.path.dirname(_HERE), "addon", "bfa_coworker")
_STEPS = ["Search the library for chrome", "Read the tags", "Report the asset"]
_UNRELATED = "Find three shorts in this video"


def _package(name):
    if name not in sys.modules:
        pkg = types.ModuleType(name)
        pkg.__path__ = [_ADDON]
        sys.modules[name] = pkg
    return name


def _proposed(goal=None, request="Which asset is tagged chrome? Plan it."):
    goal = goal if goal is not None else _gp.GoalPlan()
    goal.set_request(request, "PLAN")
    goal.apply_update({"steps": _STEPS})
    return goal


class TestStateMachine(unittest.TestCase):

    def test_plan_mode_proposes_and_only_start_runs_it(self):
        goal = _proposed()
        self.assertEqual(goal.state, "proposed")
        self.assertFalse(_gp.active_for_turn(goal))
        self.assertTrue(_gp.start(goal))
        self.assertEqual(goal.state, "running")
        self.assertTrue(_gp.active_for_turn(goal))

    def test_a_plan_under_way_stays_running_when_refined_in_plan_mode(self):
        goal = _gp.GoalPlan()
        goal.set_request("Build a house", "AGENT")
        goal.apply_update({"steps": ["walls", "roof", "door"]})
        goal.apply_update({"done": [1]})
        self.assertEqual(goal.state, "running")
        goal.set_request("make the roof two steps", "PLAN")
        goal.apply_update({"steps": ["walls", "roof frame", "roof tiles", "door"]})
        self.assertEqual(goal.state, "running")
        goal.set_request("continue", "AGENT")
        block = goal.render_block()
        self.assertIn("Plan (1/4 done)", block)
        self.assertIn("roof tiles", block)
        self.assertNotIn(_gp.HELD_PLAN_LINE, block)

    def test_finish_and_stop(self):
        goal = _proposed()
        _gp.start(goal)
        goal.apply_update({"done": [1, 2, 3]})
        self.assertEqual(goal.state, "done")
        other = _proposed()
        _gp.start(other)
        _gp.stop(other)
        self.assertEqual(other.state, "stopped")
        self.assertFalse(_gp.active_for_turn(other))
        self.assertNotIn("Search the library", other.render_block())
        _gp.start(other)                       # Carry Out the Plan resumes it
        self.assertTrue(_gp.active_for_turn(other))

    def test_clear_removes_the_plan(self):
        goal = _proposed()
        goal.clear_plan()
        self.assertEqual((goal.steps, goal.state), ([], ""))
        goal.set_request("Plan something else", "PLAN")
        goal.apply_update({"steps": ["a", "b"]})
        self.assertEqual(goal.state, "proposed")


class TestPlanFile(unittest.TestCase):

    def test_steps_you_type_into_the_plan_file_run_but_a_proposed_plan_stays_proposed(self):
        goal = _gp.GoalPlan()
        goal.set_request("Build a hut", "AGENT")
        goal.parse_markdown(goal.render_markdown().replace(
            "(no plan yet -- the coworker creates one for multi-step requests)", "- [ ] walls\n- [ ] roof"))
        self.assertEqual(goal.state, "running")
        held = _proposed()
        held.parse_markdown(held.render_markdown().replace("Read the tags", "Read tags"))
        self.assertEqual(held.state, "proposed")
        held.parse_markdown(held.render_markdown().split("## Steps")[0] + "## Steps\n\n## Notes\n")
        self.assertEqual((held.steps, held.state), ([], ""))


class TestPinnedBlockAndGoal(unittest.TestCase):

    def test_original_case_unrelated_request_gets_one_line_and_no_steps(self):
        goal = _proposed()
        goal.set_request("add a cube", "AGENT")
        block = goal.render_block(with_tool_hint=True)
        self.assertIn(_gp.HELD_PLAN_LINE, block)
        self.assertNotIn("Search the library", block)
        self.assertNotIn("Plan (", block)
        self.assertEqual(len(goal.steps), 3)               # still there for the panel

    def test_plan_mode_refinement_sees_the_whole_proposed_plan(self):
        goal = _proposed()
        goal.set_request("make step 2 shorter", "PLAN")
        block = goal.render_block()
        self.assertIn("Read the tags", block)
        self.assertNotIn(_gp.HELD_PLAN_LINE, block)

    def test_session_goal_stays_across_three_requests_and_go_ahead(self):
        goal = _proposed(request="Find the chrome asset in my library")
        for text in ("add a cube", "move it up", "make it red", "go ahead"):
            goal.set_request(text, "AGENT")
            self.assertEqual(goal.session_goal, "Find the chrome asset in my library", text)
        self.assertEqual(goal.turn_goal, "go ahead")
        self.assertEqual(goal.state, "proposed")           # typing it is no start

    def test_no_line_without_a_plan(self):
        goal = _gp.GoalPlan()
        goal.set_request("add a cube", "AGENT")
        self.assertNotIn("proposed", goal.render_block())


class TestCarryOut(unittest.TestCase):

    def test_a_cancelled_send_leaves_the_plan_proposed(self):
        goal = _proposed()
        message = _gp.carry_out_message(goal)       # what the button fills in; the send is then cancelled
        self.assertTrue(message.startswith(_gp.CARRY_OUT_PREFIX))
        self.assertEqual(goal.state, "proposed")

    def test_the_request_that_really_went_out_runs_it(self):
        goal = _proposed()
        goal.set_request(_gp.carry_out_message(goal), "AGENT")
        self.assertEqual(goal.state, "running")
        self.assertIn("Plan (0/3 done)", goal.render_block())

    def test_auto_mode_started_for_the_plan_runs_it(self):
        goal = _proposed()
        _gp.start(goal)                              # what turning Auto on does, in ui_chat
        self.assertEqual(goal.state, "running")


class TestSavedChats(unittest.TestCase):

    def test_the_state_is_saved_with_the_chat(self):
        goal = _proposed()
        again = _gp.GoalPlan()
        again.load_dict(goal.to_dict())
        self.assertEqual(again.state, "proposed")
        again.set_request("something else", "AGENT")
        self.assertIn(_gp.HELD_PLAN_LINE, again.render_block())

    def test_an_old_chat_with_no_state(self):
        def load(steps):
            goal = _gp.GoalPlan()
            goal.load_dict({"session_goal": "g", "turn_goal": "t", "steps": steps})
            return goal
        untouched = load([{"text": "a", "status": "doing"}, {"text": "b", "status": "todo"}])
        self.assertEqual(untouched.state, "proposed")        # "doing" alone is how every plan starts
        under_way = load([{"text": "a", "status": "done"}, {"text": "b", "status": "doing"}])
        self.assertEqual(under_way.state, "running")
        finished = load([{"text": "a", "status": "done"}])
        self.assertEqual(finished.state, "done")
        self.assertEqual(_gp.GoalPlan().state, "")
        untouched.set_request("add a cube", "AGENT")
        self.assertIn(_gp.HELD_PLAN_LINE, untouched.render_block())
        self.assertNotIn(" a\n", untouched.render_block())   # its steps are not handed on


class TestNarration(unittest.TestCase):

    def test_the_models_words_never_tick_a_proposed_plan(self):
        goal = _proposed()
        goal.set_request(_UNRELATED, "AGENT")
        self.assertEqual(goal.note_progress_from_text("I cut it. Step 1 is done."), 0)
        self.assertEqual(goal.note_progress_from_text("All steps are done."), 0)
        self.assertEqual((goal.progress(), goal.state), ((0, 3), "proposed"))

    def test_a_running_plan_still_ticks_from_the_models_words(self):
        goal = _proposed()
        _gp.start(goal)
        self.assertEqual(goal.note_progress_from_text("Step 1 is done."), 1)
        self.assertEqual((goal.progress(), goal.state), ((1, 3), "running"))


class TestAutoMode(unittest.TestCase):

    def _after_turn(self, goal):
        auto_mode = importlib.import_module(_package("bfacw_auto_pkg") + ".auto_mode")
        run = auto_mode.AutoRun()
        done, total = _gp.auto_progress(goal)       # what ui_chat's _auto_after_turn asks
        return run, run.after_turn(ok=True, error="", cancelled=False, done=done, total=total, queued=0)

    def test_auto_does_not_pick_up_a_proposed_plan(self):
        run, action = self._after_turn(_proposed())
        self.assertEqual(action, "stop")
        self.assertIn("no plan", run.stopped)

    def test_auto_carries_on_a_running_plan(self):
        goal = _proposed()
        _gp.start(goal)
        self.assertEqual(self._after_turn(goal)[1], "continue")

    def test_a_finished_plan_still_ends_auto_as_done(self):
        goal = _proposed()
        _gp.start(goal)
        goal.apply_update({"done": [1, 2, 3]})
        run, action = self._after_turn(goal)
        self.assertEqual(action, "stop")
        self.assertIn("plan is done", run.stopped)


class TestTurnLoop(_HardeningBase):

    def _plan_turn(self):
        """A real turn in Plan mode that proposes the plan (scripted: the model calls update_plan)."""
        self._pin_fake_bpy()
        try:
            self.ac.run_conversation_turn(
                "Which asset is tagged chrome? Plan it.", on_text=lambda t: None,
                on_status=lambda s: None, chat_mode="PLAN", llm_url=None, model="fake-model",
                mcp_port=self.port)
        finally:
            self._unpin_fake_bpy()

    def _later_requests_text(self, after):
        return "\n".join(str(m.get("content")) for r in self._main_requests()[after:]
                         for m in r["messages"])

    def test_the_models_words_in_an_unrelated_turn_do_not_tick_the_plan(self):
        self._mk_server([
            _plan_call("p1", steps=_STEPS), {"content": "Here is the plan."},
            {"content": "I cut the first short. Step 1 is done."},
        ])
        self._plan_turn()
        goal = self.sm.store.goal
        self.assertEqual(goal.state, "proposed")
        n = len(self._main_requests())
        self._agent_turn(_UNRELATED)
        self.assertEqual((goal.progress(), goal.state), ((0, 3), "proposed"))
        self.assertIn(_gp.HELD_PLAN_LINE, self._later_requests_text(n))
        self.assertEqual(goal.session_goal, "Which asset is tagged chrome? Plan it.")

    def test_the_auto_continue_note_does_not_name_a_proposed_step(self):
        script = [_plan_call("p1", steps=_STEPS), {"content": "Here is the plan."}]
        script += [_tool_call_msg("c{:d}".format(i), _move(i)) for i in range(16)]
        script.append({"content": "Done with the shorts."})
        self._mk_server(script, rounds=3)
        self._plan_turn()
        n = len(self._main_requests())
        _hist, _texts, statuses = self._agent_turn(_UNRELATED)
        self.assertTrue(any("continuing (round 2" in s for s in statuses), statuses)
        later = self._later_requests_text(n)
        self.assertNotIn("Next plan step", later)
        self.assertNotIn("Current plan step", later)
        self.assertEqual(self.sm.store.goal.state, "proposed")

    def test_the_step_budget_wrap_up_does_not_list_a_proposed_plan(self):
        self._mk_server([_plan_call("p1", steps=_STEPS), {"content": "Here is the plan."}])
        self._plan_turn()
        self.sm.store.goal.set_request(_UNRELATED, "AGENT")
        text = self.ac._progress_report_text(3)
        self.assertNotIn("plan steps done", text)
        self.assertNotIn("Still to do", text)
        self.assertNotIn("Search the library", text)

    def test_the_wrap_up_still_lists_a_running_plan(self):
        goal = self.sm.store.goal
        goal.set_request("build it", "AGENT")
        goal.apply_update({"steps": ["walls", "roof"]})
        text = self.ac._progress_report_text(3)
        self.assertIn("0 of 2 plan steps done", text)
        self.assertIn("Still to do: walls; roof", text)


class TestExternalAgentQueuedPlanEvent(unittest.TestCase):

    def test_a_plan_event_still_queued_when_the_next_turn_starts_keeps_its_turns_mode(self):
        pkg = _package("bfacw_engine_acp_pkg")
        ea = importlib.import_module(pkg + ".engine_acp")
        eng = importlib.import_module(pkg + ".engine")
        state = types.SimpleNamespace(conversation_history=[{"role": "system", "content": "s"}],
                                      streaming_text="", reasoning_text="", is_thinking=False,
                                      thinking_start_time=0.0, turn_phase="", ui_status="", error="")
        engine = ea.AcpEngine(state)
        goal = _gp.GoalPlan()
        # The wiring ui_chat does: each request carries its turn's mode, each plan event too.
        engine.on_thread_request = lambda tag, text: goal.set_request(text, engine.mode_of(tag))
        engine.on_thread_plan = lambda tag, steps: goal.apply_update(
            {"steps": steps}, mode=engine.applying_mode or None)
        engine.applier.on_plan = engine._plan_hook("")

        def run(turn_id, prompt, slot=None):       # the agent's turn: a plan, then the end
            if prompt.chat_mode == "PLAN":
                engine.bus.emit("plan", turn_id, source="agent",
                                steps=[{"text": t, "status": "todo"} for t in _STEPS])
            engine.bus.emit("turn_end", turn_id, stop_reason="end_turn")
            with engine._lock:
                engine._running.pop(prompt.thread, None)
        engine._run = run
        first, _pos = engine.submit(eng.Prompt(text="Plan the chrome search", chat_mode="PLAN"))
        self.assertTrue(first)
        for _ in range(250):                        # the first turn ends; its events stay undrained
            if not engine.busy_for(""):
                break
            time.sleep(0.02)
        self.assertFalse(engine.busy_for(""))
        second, _pos = engine.submit(eng.Prompt(text=_UNRELATED, chat_mode="AGENT"))
        self.assertTrue(second)
        for _ in range(250):
            if not engine.busy_for(""):
                break
            time.sleep(0.02)
        engine.drain()                              # now the plan event of turn 1 is applied
        self.assertEqual(goal.request_mode, "AGENT")
        self.assertEqual(goal.state, "proposed")
        self.assertFalse(_gp.active_for_turn(goal))


if __name__ == "__main__":
    unittest.main()
