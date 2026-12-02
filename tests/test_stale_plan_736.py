# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""#736: a plan only proposed in Plan mode is not the plan of a later, unrelated request.

The plan has ONE state (proposed / running / done) that changes only through
``goal_plan.propose / start / finish``; every path that feeds the plan to a model or acts on it
asks ``goal_plan.active_for_turn``.  A proposed plan is shown to a request in another mode under
a label ("NOT started: carry it out only if the request asks for it"), steps without progress
marks; the model's words never tick it, the round notes and the wrap-up do not name it, Auto
does not pick it up.  One test per path (the Auto and Carry Out wiring of ``ui_chat`` is in
``test_stale_plan_736_ui``).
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

# The block main renders for a plan under way, 1 of 3 done, request "continue" (byte for byte).
_MAIN_RUNNING_BLOCK = (
    "[Goal & plan -- pinned; this survives context compaction]\nSession goal: make a hut\n"
    "Current request: continue\nPlan (1/3 done):\n [x] 1. walls\n [>] 2. roof\n [ ] 3. door\n"
    "For multi-step work (3+ steps) call update_plan first with short steps. As soon as a step's "
    "work succeeds, mark it in the SAME reply: update_plan(done=[n]) -- the user watches the plan "
    "tick off live. Stay on the current request; reply to the user when it is done: briefly what "
    "you did, then ONE suggested next step as a short question -- do not keep polishing once the "
    "request is met.")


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

    def test_a_refinement_of_a_running_plan_stays_running(self):
        goal = _gp.GoalPlan()
        goal.set_request("Build a house", "AGENT")
        goal.apply_update({"steps": ["walls", "roof", "door"]})
        goal.apply_update({"done": [1]})
        goal.set_request("make the roof two steps", "PLAN")
        goal.apply_update({"steps": ["walls", "roof frame", "roof tiles", "door"]})
        self.assertEqual(goal.state, "running")
        goal.set_request("continue", "AGENT")
        block = goal.render_block()
        self.assertIn("Plan (1/4 done)", block)
        self.assertIn("roof tiles", block)
        self.assertNotIn("NOT started", block)

    def test_a_new_plan_made_in_plan_mode_replaces_a_running_one_and_is_proposed(self):
        goal = _gp.GoalPlan()
        goal.set_request("Build a house", "AGENT")
        goal.apply_update({"steps": ["walls", "roof", "door"]})
        goal.apply_update({"done": [1]})
        goal.set_request("Plan a completely different job: a car", "PLAN")
        goal.apply_update({"steps": ["body", "wheels", "paint"]})
        self.assertEqual(goal.state, "proposed")
        self.assertEqual([s["text"] for s in goal.steps], ["body", "wheels", "paint"])
        goal.set_request("add a cube", "AGENT")
        block = goal.render_block()
        self.assertIn("NOT started", block)
        self.assertFalse(_gp.active_for_turn(goal))

    def test_finish(self):
        goal = _proposed()
        _gp.start(goal)
        goal.apply_update({"done": [1, 2, 3]})
        self.assertEqual(goal.state, "done")

    def test_there_is_no_stopped_state(self):
        self.assertFalse(hasattr(_gp, "stop"))
        self.assertFalse(hasattr(_gp, "PLAN_STOPPED"))

    def test_clear_removes_the_plan(self):
        goal = _proposed()
        goal.clear_plan()
        self.assertEqual((goal.steps, goal.state), ([], ""))
        goal.set_request("Plan something else", "PLAN")
        goal.apply_update({"steps": ["a", "b"]})
        self.assertEqual(goal.state, "proposed")


class TestUpdatePlanOnAProposedPlan(unittest.TestCase):

    def _in_agent_turn(self):
        goal = _proposed()
        goal.set_request("add a cube", "AGENT")
        return goal

    def test_a_tick_only_call_starts_it_and_says_so(self):
        goal = self._in_agent_turn()
        result = goal.apply_update({"done": [1]}, mode="AGENT")
        self.assertEqual(goal.state, "running")
        self.assertTrue(result.startswith("The proposed plan is now started."))
        self.assertEqual(goal.progress()[0], 1)

    def test_a_current_only_call_starts_it_and_says_so(self):
        goal = self._in_agent_turn()
        result = goal.apply_update({"current": 1}, mode="AGENT")
        self.assertEqual(goal.state, "running")
        self.assertIn("The proposed plan is now started.", result)

    def test_resending_the_same_steps_starts_it_and_says_so(self):
        goal = self._in_agent_turn()
        result = goal.apply_update({"steps": _STEPS}, mode="AGENT")
        self.assertEqual(goal.state, "running")
        self.assertIn("The proposed plan is now started.", result)

    def test_new_steps_replace_it_and_run_without_that_sentence(self):
        goal = self._in_agent_turn()
        result = goal.apply_update({"steps": ["add a cube", "move it"]}, mode="AGENT")
        self.assertEqual(goal.state, "running")
        self.assertEqual([s["text"] for s in goal.steps], ["add a cube", "move it"])
        self.assertNotIn("now started", result)

    def test_a_running_plan_gets_no_such_sentence(self):
        goal = _proposed()
        _gp.start(goal)
        self.assertNotIn("now started", goal.apply_update({"done": [1]}, mode="AGENT"))

    def test_a_plan_made_in_an_ask_turn_stays_proposed(self):
        goal = _gp.GoalPlan()
        goal.set_request("Plan the chrome search", "PLAN")
        goal.apply_update({"steps": _STEPS}, mode="ASK")
        self.assertEqual(goal.state, "proposed")
        fresh = _gp.GoalPlan()
        fresh.apply_update({"steps": _STEPS}, mode="ASK")
        self.assertEqual(fresh.state, "proposed")


class TestPinnedBlockAndGoal(unittest.TestCase):

    def test_original_case_unrelated_request_sees_the_labelled_steps_without_marks(self):
        goal = _proposed()
        goal.set_request("add a cube", "AGENT")
        block = goal.render_block(with_tool_hint=True)
        self.assertIn(_gp.PROPOSED_LABEL, block)
        self.assertIn(" 1. Search the library for chrome\n 2. Read the tags\n 3. Report the asset", block)
        self.assertNotIn("[ ]", block)
        self.assertNotIn("[>]", block)
        self.assertNotIn("Plan (", block)

    def test_typed_go_ahead_still_sees_the_steps_and_the_way_to_start(self):
        goal = _proposed()
        goal.set_request("go ahead", "AGENT")
        block = goal.render_block()
        self.assertIn("Read the tags", block)
        self.assertIn("update_plan(current=1)", block)
        self.assertEqual(goal.state, "proposed")       # the model's update_plan call starts it

    def test_plan_mode_refinement_sees_the_plan(self):
        goal = _proposed()
        goal.set_request("make step 2 shorter", "PLAN")
        block = goal.render_block()
        self.assertIn("Read the tags", block)
        self.assertNotIn(_gp.PROPOSED_LABEL, block)

    def test_an_ask_turn_after_a_plan_turn_is_not_a_refinement(self):
        goal = _proposed()
        self.assertEqual(goal.request_mode, "PLAN")     # Ask turns never reach set_request
        block = goal.render_block(mode="ASK")
        self.assertIn(_gp.PROPOSED_LABEL, block)
        goal.note_mode("ASK")
        self.assertIn(_gp.PROPOSED_LABEL, goal.render_block())

    def test_session_goal_stays_across_three_requests_and_go_ahead(self):
        goal = _proposed(request="Find the chrome asset in my library")
        for text in ("add a cube", "move it up", "make it red", "go ahead"):
            goal.set_request(text, "AGENT")
            self.assertEqual(goal.session_goal, "Find the chrome asset in my library", text)
        self.assertEqual(goal.turn_goal, "go ahead")
        self.assertEqual(goal.state, "proposed")           # typing it is no start by itself

    def test_the_blocks_without_a_proposed_plan_are_main_s_byte_for_byte(self):
        none = _gp.GoalPlan()
        none.set_request("add a cube", "AGENT")
        self.assertEqual(none.render_block(),
                         "[Goal & plan -- pinned; this survives context compaction]\nSession goal: add a cube")
        self.assertEqual(_gp.GoalPlan().render_block(), "")
        running = _gp.GoalPlan()
        running.set_request("make a hut", "AGENT")
        running.apply_update({"steps": ["walls", "roof", "door"], "done": [1]})
        running.set_request("continue", "AGENT")
        self.assertEqual(running.render_block(max_chars=2400, with_tool_hint=True), _MAIN_RUNNING_BLOCK)

    def test_size_of_a_five_step_proposed_plan_against_main(self):
        s5 = ["Scan the video for faces and speech", "Pick three moments with a clear hook",
              "Cut each to under 60 seconds", "Reframe each to vertical", "Add captions to each short"]
        goal = _gp.GoalPlan()
        goal.set_request("Plan shorts from this video", "PLAN")
        goal.apply_update({"steps": s5})
        goal.set_request(_UNRELATED, "AGENT")
        # main's block for the same chat (the plan handed on as the current one): 744 / 359 characters
        self.assertEqual(len(goal.render_block(with_tool_hint=True)) - 744, 131)
        self.assertEqual(len(goal.render_block()) - 359, 131)


class TestCarryOutMessage(unittest.TestCase):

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


class TestSavedChats(unittest.TestCase):

    def test_the_state_is_saved_with_the_chat(self):
        goal = _proposed()
        again = _gp.GoalPlan()
        again.load_dict(goal.to_dict())
        self.assertEqual(again.state, "proposed")
        again.set_request("something else", "AGENT")
        self.assertIn(_gp.PROPOSED_LABEL, again.render_block())

    def test_an_old_chat_with_no_state(self):
        def load(steps, turn_goal="t"):
            goal = _gp.GoalPlan()
            goal.load_dict({"session_goal": "g", "turn_goal": turn_goal, "steps": steps})
            return goal
        untouched = load([{"text": "a", "status": "doing"}, {"text": "b", "status": "todo"}])
        self.assertEqual(untouched.state, "proposed")        # "doing" alone is how every plan starts
        under_way = load([{"text": "a", "status": "done"}, {"text": "b", "status": "doing"}])
        self.assertEqual(under_way.state, "running")
        finished = load([{"text": "a", "status": "done"}])
        self.assertEqual(finished.state, "done")
        self.assertEqual(_gp.GoalPlan().state, "")
        carried = load([{"text": "a", "status": "doing"}, {"text": "b", "status": "todo"}],
                       turn_goal=_gp.CARRY_OUT_PREFIX + "0/2 done), step by step, starting with: a.")
        self.assertEqual(carried.state, "running")           # its last request was Carry Out the Plan
        untouched.set_request("add a cube", "AGENT")
        self.assertIn(_gp.PROPOSED_LABEL, untouched.render_block())

    def test_an_old_checkpoint_restores_with_the_same_rules(self):
        from test_goal_plan_hardening import _sm
        store = _sm.CheckpointStore()
        store.goal.set_request("make a hut", "AGENT")
        store.goal.apply_update({"steps": ["walls", "roof"], "done": [1]})
        payload = store.goal.to_dict()
        payload.pop("state")                                  # a checkpoint of before the state existed
        store.snapshot([{"role": "system", "content": "s"}], reason="turn")
        store.checkpoints[0]["goal_plan"] = payload
        store.goal.reset()
        store.restore(0, [{"role": "system", "content": "s"}])
        self.assertEqual(store.goal.state, "running")
        store.checkpoints[0]["goal_plan"] = dict(payload, steps=[{"text": "a", "status": "todo"}])
        store.restore(0, [{"role": "system", "content": "s"}])
        self.assertEqual(store.goal.state, "proposed")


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

    def test_a_done_plan_with_a_new_step_runs_and_a_fully_ticked_running_plan_is_done(self):
        done = _gp.GoalPlan()
        done.set_request("Build", "AGENT")
        done.apply_update({"steps": ["a", "b"]})
        done.apply_update({"done": [1, 2]})
        self.assertEqual(done.state, "done")
        done.parse_markdown(done.render_markdown().replace("- [x] b", "- [x] b\n- [ ] chimney"))
        self.assertEqual(done.state, "running")
        self.assertTrue(_gp.active_for_turn(done))
        running = _gp.GoalPlan()
        running.set_request("Build", "AGENT")
        running.apply_update({"steps": ["a", "b"]})
        running.parse_markdown(running.render_markdown().replace("- [>] a", "- [x] a").replace("- [ ] b", "- [x] b"))
        self.assertEqual((running.state, running.progress()), ("done", (2, 2)))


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
        self.assertIn(_gp.PROPOSED_LABEL, self._later_requests_text(n))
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

    def test_after_a_stop_a_typed_continue_sees_the_plan_exactly_as_on_main(self):
        # Auto at 1/3 and Stop (Stop changes nothing in the plan), then "continue" in a real turn.
        self._mk_server([
            _plan_call("p1", steps=["walls", "roof", "door"]), _plan_call("p2", done=[1]),
            {"content": "Walls done."}, {"content": "Carrying on."},
        ])
        self._agent_turn("make a hut")
        goal = self.sm.store.goal
        self.assertEqual((goal.progress(), goal.state), ((1, 3), "running"))
        n = len(self._main_requests())
        self._agent_turn("continue")
        last = self._main_requests()[n]["messages"][-1]["content"]
        self.assertIn(_MAIN_RUNNING_BLOCK, str(last))

    def test_an_ask_turn_after_a_plan_turn_gets_the_labelled_plan_not_the_refinement_view(self):
        self._mk_server([_plan_call("p1", steps=_STEPS), {"content": "Here is the plan."},
                         {"content": "A cube is a box."}])
        self._plan_turn()
        n = len(self._main_requests())
        self._pin_fake_bpy()
        try:
            self.ac.run_conversation_turn("What is a cube?", on_text=lambda t: None, on_status=lambda s: None,
                                          chat_mode="ASK", llm_url=None, model="fake-model", mcp_port=self.port)
        finally:
            self._unpin_fake_bpy()
        self.assertIn(_gp.PROPOSED_LABEL, self._later_requests_text(n))
        self.assertEqual(self.sm.store.goal.state, "proposed")

    def test_a_proposed_plan_is_still_in_the_block_after_the_history_is_compacted(self):
        self._mk_server([_plan_call("p1", steps=_STEPS), {"content": "Here is the plan."},
                         {"content": "Cube added."}])
        self._plan_turn()
        n = len(self._main_requests())
        history = self._seed_history(turns=30)
        self.state.conversation_history = [history[0]] + list(self.state.conversation_history[1:]) + history[1:]
        self._agent_turn("add a cube")
        reasons = [c.get("reason") for c in self.sm.store.to_payload().get("checkpoints", [])]
        self.assertTrue(reasons, "the long history was compacted")
        later = self._later_requests_text(n)
        self.assertIn(_gp.PROPOSED_LABEL, later)
        self.assertIn("Read the tags", later)

    def _seed_history(self, turns=30):
        history = [{"role": "system", "content": "You are a helpful agent."}]
        for i in range(turns):
            history.append({"role": "user", "content": "request {:d} ".format(i) + "x" * 1400})
            history.append({"role": "assistant", "content": "reply {:d} ".format(i) + "y" * 1400})
        return history

    def test_the_bridge_update_plan_takes_the_mode_of_the_latest_request(self):
        pkg = _package("bfacw_bridge_pkg")
        sys.modules[pkg + ".session_memory"] = self.sm
        setattr(sys.modules[pkg], "session_memory", self.sm)
        coworker_api = importlib.import_module(pkg + ".coworker_api")
        coworker_api._redraw = lambda: None
        coworker_api._thread[0] = ""                       # the default thread: the store under test
        goal = self.sm.store.goal
        goal.set_request("Plan the chrome search", "PLAN")
        goal.apply_update({"steps": _STEPS})
        goal.set_request("add a cube", "AGENT")            # a later request in another mode
        result = coworker_api.update_plan({"done": [1]})
        self.assertEqual(goal.state, "running")
        self.assertIn("The proposed plan is now started.", result)
        goal.clear_plan()
        goal.note_mode("ASK")                              # an Ask turn: no plan is started by a tool
        coworker_api.update_plan({"steps": _STEPS})
        self.assertEqual(goal.state, "proposed")


class TestExternalAgentQueuedPlanEvent(unittest.TestCase):

    def _engine(self, goal):
        pkg = _package("bfacw_engine_acp_pkg")
        ea = importlib.import_module(pkg + ".engine_acp")
        eng = importlib.import_module(pkg + ".engine")
        state = types.SimpleNamespace(conversation_history=[{"role": "system", "content": "s"}],
                                      streaming_text="", reasoning_text="", is_thinking=False,
                                      thinking_start_time=0.0, turn_phase="", ui_status="", error="")
        engine = ea.AcpEngine(state)
        # The wiring ui_chat does: each request carries its turn's mode, each plan event too.
        engine.on_thread_request = lambda tag, text: goal.set_request(text, engine.mode_of(tag))
        engine.on_thread_mode = lambda tag, mode: goal.note_mode(mode)
        engine.on_thread_plan = lambda tag, steps: goal.apply_update(
            {"steps": steps}, mode=engine.applying_mode or None)
        engine.applier.on_plan = engine._plan_hook("")

        def run(turn_id, prompt, slot=None):       # the agent's turn: a plan, then the end
            if prompt.chat_mode in ("PLAN", "ASK"):
                engine.bus.emit("plan", turn_id, source="agent",
                                steps=[{"text": t, "status": "todo"} for t in _STEPS])
            engine.bus.emit("turn_end", turn_id, stop_reason="end_turn")
            with engine._lock:
                engine._running.pop(prompt.thread, None)
        engine._run = run
        return engine, eng

    @staticmethod
    def _wait(engine):
        for _ in range(250):
            if not engine.busy_for(""):
                return
            time.sleep(0.02)
        raise AssertionError("the turn did not end")

    def test_a_plan_event_still_queued_when_the_next_turn_starts_keeps_its_turns_mode(self):
        goal = _gp.GoalPlan()
        engine, eng = self._engine(goal)
        first, _pos = engine.submit(eng.Prompt(text="Plan the chrome search", chat_mode="PLAN"))
        self.assertTrue(first)
        self._wait(engine)                          # the first turn ended; its events are not drained
        second, _pos = engine.submit(eng.Prompt(text=_UNRELATED, chat_mode="AGENT"))
        self.assertTrue(second)
        self._wait(engine)
        engine.drain()                              # now the plan event of turn 1 is applied
        self.assertEqual(goal.request_mode, "AGENT")
        self.assertEqual(goal.state, "proposed")
        self.assertFalse(_gp.active_for_turn(goal))

    def test_a_plan_event_in_an_ask_turn_does_not_start_a_plan(self):
        goal = _gp.GoalPlan()
        engine, eng = self._engine(goal)
        engine.submit(eng.Prompt(text="What would you do about chrome?", chat_mode="ASK"))
        self._wait(engine)
        engine.drain()
        self.assertEqual(goal.request_mode, "ASK")
        self.assertEqual(goal.state, "proposed")
        self.assertEqual(len(goal.steps), 3)


if __name__ == "__main__":
    unittest.main()
