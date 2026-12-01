# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""#736: a plan only proposed in Plan mode is not the running plan of a later request.

* a new chat starts with its own, empty Goal & Plan (and Start Fresh resets it);
* a plan made in Plan mode and never carried out is shown to a request in another mode
  labelled as proposed and not started, and nothing pushes it forward;
* a plan really under way survives a save and a load (a Coworker restart).
"""

import importlib.util
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ADDON = os.path.join(os.path.dirname(_HERE), "addon", "bfa_coworker")


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, os.path.join(_ADDON, filename))
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault(name, mod)
    spec.loader.exec_module(mod)
    return mod


gp = _load("goal_plan_736", "goal_plan.py")

_STEPS = {"steps": ["Search the library for chrome", "Read the tags", "Report the asset"]}


class TestNewChat(unittest.TestCase):
    def test_a_new_chat_does_not_carry_the_old_plan_or_goal(self):
        old = gp.GoalPlan()
        old.set_request("Find chrome assets", mode="PLAN")
        old.apply_update(_STEPS)
        fresh = gp.GoalPlan()               # what a new tab's store is
        self.assertTrue(fresh.is_empty())
        self.assertEqual(fresh.render_block(), "")
        self.assertFalse(fresh.proposed)

    def test_start_fresh_resets_the_plan_and_the_mark(self):
        goal = gp.GoalPlan()
        goal.set_request("Find chrome assets", mode="PLAN")
        goal.apply_update(_STEPS)
        self.assertTrue(goal.proposed)
        goal.reset()
        self.assertTrue(goal.is_empty())
        self.assertFalse(goal.proposed)


class TestProposedPlan(unittest.TestCase):
    def _proposed(self):
        goal = gp.GoalPlan()
        goal.set_request("Which asset is tagged chrome?", mode="PLAN")
        goal.apply_update(_STEPS)
        return goal

    def test_plan_made_in_plan_mode_is_proposed(self):
        goal = self._proposed()
        self.assertTrue(goal.proposed)
        self.assertEqual(len(goal.steps), 3)          # still there for the panel

    def test_plan_made_in_a_normal_turn_is_not_proposed(self):
        goal = gp.GoalPlan()
        goal.set_request("Build a house", mode="AGENT")
        goal.apply_update(_STEPS)
        self.assertFalse(goal.proposed)
        self.assertIn("Plan (0/3 done)", goal.render_block())

    def test_unrelated_request_sees_the_plan_labelled_not_started(self):
        goal = self._proposed()
        goal.set_request("Find three shorts in this video", mode="AGENT")
        block = goal.render_block(with_tool_hint=True)
        self.assertIn("Session goal: Find three shorts", block)
        self.assertIn("Proposed plan, NOT started", block)
        self.assertIn("Search the library for chrome", block)
        self.assertIn("leave the plan alone", block)
        self.assertNotIn("Plan (0/3 done)", block)          # not "the current plan"
        self.assertTrue(goal.plan_on_hold())
        self.assertEqual(len(goal.steps), 3)

    def test_go_ahead_sees_the_steps(self):
        goal = self._proposed()
        goal.set_request("ok, do it", mode="AGENT")
        block = goal.render_block()
        self.assertIn("Search the library for chrome", block)
        self.assertIn("go ahead", block)

    def test_plan_mode_refinement_still_sees_it(self):
        goal = self._proposed()
        goal.set_request("Make step 2 shorter", mode="PLAN")
        self.assertIn("Plan (0/3 done)", goal.render_block())

    def test_carrying_it_out_makes_it_current(self):
        goal = self._proposed()
        goal.start_plan()
        goal.set_request("Carry out the plan now", mode="AGENT")
        self.assertIn("Plan (0/3 done)", goal.render_block())

    def test_a_real_update_in_a_normal_turn_clears_the_mark(self):
        goal = self._proposed()
        goal.set_request("go", mode="AGENT")
        goal.apply_update({"done": [1]})
        self.assertFalse(goal.proposed)

    def test_the_mark_is_saved_with_the_chat(self):
        goal = self._proposed()
        again = gp.GoalPlan()
        again.load_dict(goal.to_dict())
        self.assertTrue(again.proposed)
        again.set_request("something else", mode="AGENT")
        self.assertIn("Proposed plan, NOT started", again.render_block())


class TestUnderWayPlan(unittest.TestCase):
    def test_a_plan_under_way_survives_a_restart(self):
        goal = gp.GoalPlan()
        goal.set_request("Build a house", mode="AGENT")
        goal.apply_update(_STEPS)
        goal.apply_update({"done": [1]})
        again = gp.GoalPlan()
        again.load_dict(goal.to_dict())
        self.assertFalse(again.proposed)
        again.set_request("continue", mode="AGENT")
        block = again.render_block()
        self.assertIn("Plan (1/3 done)", block)
        self.assertIn("Read the tags", block)


if __name__ == "__main__":
    unittest.main()
