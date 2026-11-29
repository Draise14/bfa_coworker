# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
A plan or script that ran and returned nothing says that it ran, and what changed (#682).

Seen with the Local 9B: ``execute_blender_plan`` answered ``"result": {}`` and a note that the code had
"no print() or result assignment".  The step had worked; the model could not tell and sent the same plan
again (ten cubes instead of five), until the turn ran out of steps.

1. ``step_effects``: added / removed / renamed names, capped, and the totals.
2. The real bridge path (stand-in ``bpy``): a step that adds five cubes answers that it ran and names them;
   the same step again, as the very next step on the same scene, answers "this already ran" and adds
   nothing; a different step, a step with anything between, a step after the scene changed, a step that
   changed nothing nameable, a step that printed and a new turn run as usual.
3. The old note ("no print() or result assignment") is gone.

Run with::

    python -m unittest tests.test_plan_answers_682 -v
"""

__all__ = ()

import contextlib
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import test_approval_card_500 as t500

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = t500._PKG
bridge = t500._load("mcp_to_blender_server")
fx = t500._load("step_effects")
lg = t500._load("loop_guard")
si = t500._load("session_identity")
sandbox = t500._load("weak_sandbox")


class _Item:
    def __init__(self, uid, name):
        self.session_uid, self.name = uid, name


class _Coll(list):
    """``bpy.data.objects``: a list that can ``add`` a named item."""
    _next = [1000]

    def add(self, name):
        self._next[0] += 1
        self.append(_Item(self._next[0], name))

    def remove_named(self, name):
        self[:] = [i for i in self if i.name != name]


def _bpy(approval="AUTO", engine="LOCAL_LLM"):
    bpy = types.ModuleType("bpy")
    prefs = types.SimpleNamespace(approval_mode=approval, operating_mode=engine)
    bpy.context = types.SimpleNamespace(preferences=types.SimpleNamespace(
        addons={_PKG: types.SimpleNamespace(preferences=prefs)}))
    bpy.data = types.SimpleNamespace(objects=_Coll(), collections=_Coll(), materials=_Coll(), node_groups=_Coll(),
                                     scenes=_Coll(), images=_Coll(), worlds=_Coll())
    bpy.app = types.SimpleNamespace(is_job_running=lambda _kind: False, background=True, tempdir="")
    return bpy


FIVE_CUBES = "import bpy\nfor i in range(5):\n    bpy.data.objects.add('Cube' if i == 0 else 'Cube.00%d' % i)\n"
TWO_MATS = "import bpy\nbpy.data.materials.add('Red')\nbpy.data.materials.add('Blue')\n"


def _snap(**kinds):
    return {key: dict(kinds.get(key, {})) for key in
            ("objects", "collections", "materials", "node_groups", "scenes", "images", "worlds", "strips")}


class TestStepEffects(unittest.TestCase):

    def test_added_removed_renamed(self):
        before = _snap(objects={1: "Cube", 2: "Light", 3: "Camera"}, materials={10: "Mat"})
        after = _snap(objects={1: "Box", 3: "Camera", 4: "Sphere", 5: "Sphere.001"}, materials={10: "Mat", 11: "Red"})
        effects = fx.diff(before, after)
        self.assertEqual(effects.added["objects"], ["Sphere", "Sphere.001"])
        self.assertEqual(effects.removed["objects"], ["Light"])
        self.assertEqual(effects.renamed["objects"], [("Cube", "Box")])
        self.assertEqual(effects.added["materials"], ["Red"])
        text = fx.describe(effects)
        self.assertIn("Added 2 objects (Sphere, Sphere.001), 1 material (Red).", text)
        self.assertIn("Removed 1 object (Light).", text)
        self.assertIn("Renamed 1 object (Cube -> Box).", text)
        self.assertIn("The file now has 4 objects, 2 materials.", text)

    def test_names_are_capped(self):
        after = _snap(objects={i: "Cube.%03d" % i for i in range(40)})
        text = fx.describe(fx.diff(_snap(), after))
        self.assertIn("Added 40 objects (Cube.000, Cube.001, Cube.002, Cube.003, Cube.004, +35 more).", text)
        self.assertLess(len(text), 200)

    def test_nothing_changed(self):
        same = _snap(objects={1: "Cube"})
        effects = fx.diff(same, same)
        self.assertFalse(effects.changed)
        text = fx.ran_text(effects)
        self.assertIn("No object, collection, material, node group, scene, image, world or strip was added, "
                      "removed or renamed (edits to existing things are not checked)", text)
        self.assertNotIn("Nothing was added", text)         # false for kinds it doesn't track

    def test_the_ran_line_comes_first_then_one_short_hint(self):
        text = fx.ran_text(fx.diff(_snap(), _snap(objects={1: "Cube"})))
        self.assertTrue(text.startswith("It ran without error and returned nothing."))
        self.assertNotIn("print()", text)           # the hint is only for a step that changed nothing
        self.assertTrue(fx.ran_text(None).startswith("It ran without error and returned nothing."))

    def test_fingerprint_follows_the_names(self):
        a, b = _snap(objects={1: "Cube"}), _snap(objects={1: "Cube"})
        self.assertEqual(fx.fingerprint(a), fx.fingerprint(b))
        self.assertNotEqual(fx.fingerprint(a), fx.fingerprint(_snap(objects={1: "Box"})))
        self.assertNotEqual(fx.fingerprint(a), fx.fingerprint(_snap(objects={1: "Cube", 2: "Cube.001"})))
        self.assertEqual(fx.fingerprint(None), 0)

    def test_without_blender_there_is_no_snapshot(self):
        with mock.patch.dict(sys.modules, {"bpy": None}):
            self.assertIsNone(fx.snapshot())

    def test_snapshot_reads_names_and_uids(self):
        bpy = _bpy()
        bpy.data.objects.add("Cube")
        strip = types.SimpleNamespace(name="Clip", as_pointer=lambda: 4242)
        scene = _Item(7, "Scene")
        scene.sequence_editor = types.SimpleNamespace(strips_all=[strip])
        bpy.data.scenes.append(scene)
        with mock.patch.dict(sys.modules, {"bpy": bpy}):
            snap = fx.snapshot()
        self.assertEqual(list(snap["objects"].values()), ["Cube"])
        self.assertEqual(list(snap["strips"].values()), ["Clip"])


    def test_the_cheap_kinds_are_told(self):
        before = _snap()
        after = _snap(node_groups={1: "Scatter"}, scenes={2: "Short"}, images={3: "Bake"}, worlds={4: "Sky"})
        text = fx.describe(fx.diff(before, after))
        self.assertIn("Added 1 node group (Scatter), 1 scene (Short), 1 image (Bake), 1 world (Sky).", text)
        self.assertIn("The file now has 0 objects, 1 node group, 1 scene, 1 image, 1 world.", text)

    def test_a_strip_rename_and_a_scene_rename(self):
        bpy = _bpy()
        strip = types.SimpleNamespace(name="Clip", as_pointer=lambda: 4242)
        scene = _Item(7, "Scene")
        scene.sequence_editor = types.SimpleNamespace(strips_all=[strip])
        bpy.data.scenes.append(scene)
        with mock.patch.dict(sys.modules, {"bpy": bpy}):
            before = fx.snapshot()
            strip.name = "Intro"
            renamed_strip = fx.snapshot()
            strip.name = "Clip"
            scene.name = "Short"
            renamed_scene = fx.snapshot()
        one = fx.diff(before, renamed_strip)
        self.assertEqual((one.added["strips"], one.removed["strips"], one.renamed["strips"]),
                         ([], [], [("Clip", "Intro")]))
        two = fx.diff(before, renamed_scene)
        self.assertEqual((two.added["strips"], two.removed["strips"], two.renamed["scenes"]),
                         ([], [], [("Scene", "Short")]))     # its strips are not all removed and added


class TestRanSteps(unittest.TestCase):

    def test_same_step_same_scene(self):
        ran = lg.RanSteps()
        ran.note("k", "code A", 7, "Added 5 objects.")
        self.assertEqual(ran.repeat_of("k", "code A\n", lambda: 7), "Added 5 objects.")     # trailing blank lines: same

    def test_not_the_same(self):
        ran = lg.RanSteps()
        ran.note("k", "code A", 7, "Added.")
        self.assertEqual(ran.repeat_of("k", "code B", lambda: 7), "")           # other code
        self.assertEqual(ran.repeat_of("k", "code A", lambda: 8), "")           # the scene's names changed
        self.assertEqual(ran.repeat_of("other", "code A", lambda: 7), "")       # another session or thread

    def test_other_code_is_not_looked_up_at_all(self):
        ran = lg.RanSteps()
        ran.note("k", "code A", 7, "Added.")
        calls = []
        ran.repeat_of("k", "code B", lambda: calls.append(1) or 7)
        self.assertEqual(calls, [])             # the scene is only read for the same code

    def test_forgotten_and_expired(self):
        now = [0.0]
        ran = lg.RanSteps(lambda: now[0])
        ran.note("k", "A", 7, "Added.")
        ran.forget("k")
        self.assertEqual(ran.repeat_of("k", "A", lambda: 7), "")
        ran.note("k", "A", 7, "Added.")
        now[0] = lg.RanSteps.EXPIRES + 1
        self.assertEqual(ran.repeat_of("k", "A", lambda: 7), "")

    def test_a_step_that_changed_nothing_is_not_kept(self):
        ran = lg.RanSteps()
        ran.note("k", "A", 7, "Added.")
        ran.note("k", "A", 0, "")
        self.assertEqual(ran.repeat_of("k", "A", lambda: 7), "")

    def test_a_new_turn_forgets(self):
        guard = lg.LoopGuard()
        guard.ran.note("k", "A", 7, "Added.")
        guard.new_turn()
        self.assertEqual(guard.ran.repeat_of("k", "A", lambda: 7), "")
        guard.ran.note("k", "A", 7, "Added.")
        guard.ran.note("j", "A", 7, "Added.")
        guard.new_turn("k")
        self.assertEqual(guard.ran.repeat_of("k", "A", lambda: 7), "")
        self.assertEqual(guard.ran.repeat_of("j", "A", lambda: 7), "Added.")


class _Bridge(unittest.TestCase):
    """The real bridge request path, a stand-in ``bpy`` with a scene of named things."""

    ENGINE = "LOCAL_LLM"

    def setUp(self, approval="AUTO"):
        t500.rs.APPROVALS.end_session()
        self.addCleanup(t500.rs.APPROVALS.end_session)
        si.set_token_required(False)
        self.addCleanup(si.set_token_required, True)
        self.bpy = _bpy(approval, self.ENGINE)
        for patcher in (mock.patch.dict(sys.modules, {"bpy": self.bpy}),
                        mock.patch.object(sandbox, "WeakSandboxForLLM", contextlib.nullcontext),
                        mock.patch.object(bridge, "_safe_depsgraph_sync"),
                        mock.patch.object(bridge, "_stop_prefetch_for", return_value=0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        lg.BRIDGE.new_turn()
        self.addCleanup(lg.BRIDGE.new_turn)

    def send(self, code, tool="execute_blender_code", **extra):
        request = {"type": "execute", "code": code, "strict_json": False, "tool": tool, **extra}
        result, _strict = bridge._execute_code_from_request(json.dumps(request).encode("utf-8"))
        return result

    def objects(self):
        return [i.name for i in self.bpy.data.objects]


class TestItRanAndSaysSo(_Bridge):

    def test_five_cubes_answers_that_it_ran_and_names_them(self):
        answer = self.send(FIVE_CUBES).response
        self.assertEqual(answer["status"], "ok")
        text = answer["result"]["ran"]
        self.assertTrue(text.startswith("It ran without error and returned nothing."), text)
        self.assertIn("Added 5 objects (Cube, Cube.001, Cube.002, Cube.003, Cube.004).", text)
        self.assertIn("The file now has 5 objects.", text)
        self.assertNotIn("preflight_notes", answer)             # the old note is gone
        self.assertEqual(len(self.objects()), 5)

    def test_the_plan_tool_answers_the_same_way(self):
        answer = self.send(FIVE_CUBES, tool="execute_blender_plan").response
        self.assertIn("Added 5 objects", answer["result"]["ran"])

    def test_no_scolding_note_for_long_code_without_print(self):
        code = FIVE_CUBES + "x = 1\n" * 30
        self.assertGreater(len(code), 50)
        answer = self.send(code).response
        self.assertNotIn("preflight_notes", answer)
        self.assertNotIn("no print()", json.dumps(answer))

    def test_a_step_that_changed_nothing_says_so_and_may_repeat(self):
        first = self.send("x = 1\n").response["result"]["ran"]
        self.assertIn("No object, collection", first)
        second = self.send("x = 1\n").response
        self.assertIn("It ran without error", second["result"]["ran"])          # ran again: nothing to say it did

    def test_a_step_with_output_is_not_changed(self):
        answer = self.send("print('hi')\n").response
        self.assertEqual(answer, {"status": "ok", "result": {}, "stdout": "hi\n"})
        answer = self.send("result = {'n': 3}").response
        self.assertEqual(answer, {"status": "ok", "result": {"n": 3}})

    def test_toolcode_is_left_alone(self):
        code = "# blmcp-toolcode-skip-preflight\nresult = {}\n"
        self.assertEqual(self.send(code, tool="get_scene_digest").response, {"status": "ok", "result": {}})

    def test_a_failed_step_is_still_an_error(self):
        answer = self.send("import bpy\nbpy.data.objects.add('A')\nraise ValueError('boom')\n").response
        self.assertEqual(answer["status"], "error")


class TestAlreadyRan(_Bridge):

    def test_the_same_plan_again_is_not_run_again(self):
        self.send(FIVE_CUBES, tool="execute_blender_plan")
        again = self.send(FIVE_CUBES, tool="execute_blender_plan").response
        self.assertEqual(again["status"], "ok")
        text = again["result"]["already_ran"]
        self.assertTrue(text.startswith("This already ran: it is the same plan as your last step"), text)
        self.assertIn("Added 5 objects (Cube, Cube.001, Cube.002, Cube.003, Cube.004).", text)
        self.assertIn("Nothing was run again; the file now has 5 objects.", text)
        self.assertEqual(len(self.objects()), 5)                # five, not ten

    def test_the_same_code_again(self):
        self.send(TWO_MATS)
        again = self.send(TWO_MATS).response
        self.assertIn("same code", again["result"]["already_ran"])
        self.assertEqual(len(self.bpy.data.materials), 2)       # not three, not four

    def test_asking_again_and_again_keeps_answering(self):
        self.send(FIVE_CUBES)
        for _ in range(3):
            self.assertIn("already_ran", self.send(FIVE_CUBES).response["result"])
        self.assertEqual(len(self.objects()), 5)

    def test_different_code_runs(self):
        self.send(FIVE_CUBES)
        other = self.send(FIVE_CUBES.replace("range(5)", "range(6)")).response
        self.assertIn("ran", other["result"])
        self.assertEqual(len(self.objects()), 11)

    def test_a_call_in_between_means_it_is_deliberate(self):
        self.send(FIVE_CUBES)
        self.send("# blmcp-toolcode-skip-preflight\nresult = {}\n", tool="get_scene_digest")
        self.send(FIVE_CUBES)
        self.assertEqual(len(self.objects()), 10)

    def test_Coworkers_own_bookkeeping_in_between_does_not_count(self):
        self.send(FIVE_CUBES)
        with mock.patch.object(t500.rs, "APPROVALS", t500.rs.APPROVALS):
            internal = importlib.import_module(_PKG + ".internal_route")
            with mock.patch.object(internal, "is_internal", return_value=True):
                self.send("result = {}\n", tool="execute_blender_code")
        self.assertIn("already_ran", self.send(FIVE_CUBES).response["result"])

    def test_the_scene_changed_since_so_it_runs(self):
        self.send(FIVE_CUBES)
        self.bpy.data.objects.remove_named("Cube.002")          # you (or an undo) took one away
        self.send(FIVE_CUBES)
        self.assertEqual(len(self.objects()), 4 + 5)

    def test_the_user_asked_twice_a_new_turn_runs(self):
        self.send(FIVE_CUBES)
        lg.BRIDGE.new_turn()                                    # your next message
        self.send(FIVE_CUBES)
        self.assertEqual(len(self.objects()), 10)

    def test_a_step_that_changed_nothing_nameable_always_runs(self):
        counter = "import bpy\nbpy.data.objects.add('A')\nbpy.data.objects.remove_named('A')\n"
        self.send(counter)
        self.assertIn("ran", self.send(counter).response["result"])         # a move or a setting can't be told

    def test_another_chat_thread_is_its_own(self):
        self.send(FIVE_CUBES, thread="a")
        self.send(FIVE_CUBES, thread="b")
        self.assertEqual(len(self.objects()), 10)

    def test_a_failed_repeat_attempt_forgets(self):
        self.send(FIVE_CUBES)
        self.send("raise ValueError('x')\n")
        self.send(FIVE_CUBES)
        self.assertEqual(len(self.objects()), 10)

    def test_it_asks_no_card_for_a_step_it_will_not_run(self):
        self.setUp("ASK")                                       # Ask mode: a step that changes the scene asks first
        first = self.send(FIVE_CUBES)
        self.assertIsNotNone(first.check_fn)
        t500.rs.APPROVALS.answer("once")
        self.assertIn("ran", first.check_fn()["result"])
        again = self.send(FIVE_CUBES)
        self.assertIsNone(again.check_fn)                       # no card
        self.assertIsNone(t500.rs.APPROVALS.current())
        self.assertIn("already_ran", again.response["result"])
        self.assertEqual(len(self.objects()), 5)


class TestAutofixKeepsTheAnswer(_Bridge):
    """Coworker's own autofix line is not the model's output (the reviewer's probe: ten objects)."""

    CODE = ("import bpy\n# the lamps of bpy.data.lamps\nfor i in range(5):\n"
            "    bpy.data.objects.add('Cube%d' % i)\n")

    def test_a_step_that_was_autofixed_still_says_it_ran_and_is_remembered(self):
        first = self.send(self.CODE).response
        self.assertIn("Added 5 objects", first["result"]["ran"])
        self.assertTrue(first["autofixed"], first)           # the model still learns what was fixed
        self.assertNotIn("stdout", first)
        again = self.send(self.CODE).response
        self.assertIn("already_ran", again["result"])
        self.assertEqual(len(self.objects()), 5)


class TestHeldBackRepeatLeavesATrace(_Bridge):

    def test_the_activity_log_gets_it_and_nothing_marks_the_scene_as_changed(self):
        activity = t500._load("activity")
        api = t500._load("coworker_api")
        self.send(FIVE_CUBES)
        with mock.patch.object(activity, "record") as record, mock.patch.object(api, "own_change") as own:
            again = self.send(FIVE_CUBES)
        self.assertIn("already_ran", again.response["result"])
        self.assertEqual(record.call_count, 1)
        self.assertIn("already_ran", json.dumps(record.call_args[0][2]))
        own.assert_not_called()                              # nothing ran: no depsgraph updates are Coworker's


class TestHeldBackCounts(unittest.TestCase):
    """Own loop: no card for a call that will be held back; a spinning model is still stopped."""

    HELD = {"status": "ok", "result": {"already_ran": "This already ran: ..."}}

    def test_held_repeats_do_not_reach_the_third_call_card(self):
        guard = lg.LoopGuard()
        args = {"code": FIVE_CUBES}
        self.assertEqual(guard.check("execute_blender_code", args)[0], lg.RUN)       # the 1st: it runs
        for _ in range(2):
            self.assertEqual(guard.check("execute_blender_code", args)[0], lg.RUN)   # held back, no card
            guard.note_result("execute_blender_code", args, json.dumps(self.HELD))
        self.assertEqual(guard.check("execute_blender_code", args)[0], lg.RUN)       # still no card

    def test_a_model_that_goes_on_is_refused_after_three(self):
        guard = lg.LoopGuard()
        args = {"code": FIVE_CUBES}
        guard.check("execute_blender_code", args)
        for _ in range(lg.HELD_REFUSE):
            self.assertEqual(guard.check("execute_blender_code", args)[0], lg.RUN)
            guard.note_result("execute_blender_code", args, self.HELD)
        self.assertEqual(guard.check("execute_blender_code", args)[0], lg.REFUSE)
        guard.new_turn()
        self.assertEqual(guard.check("execute_blender_code", args)[0], lg.RUN)

    def test_held_back_is_told_from_other_answers(self):
        self.assertTrue(lg.held_back(self.HELD))
        self.assertTrue(lg.held_back(json.dumps(self.HELD)))
        self.assertFalse(lg.held_back({"status": "ok", "result": {"ran": "x"}}))
        self.assertFalse(lg.held_back("Error executing tool"))


class _ExternalFlow:
    def test_held_back_counted_and_stopped(self):
        self.send(FIVE_CUBES)
        for _ in range(lg.HELD_REFUSE):
            self.assertIn("already_ran", self.send(FIVE_CUBES).response["result"])
        refused = self.send(FIVE_CUBES).response
        self.assertEqual(refused["status"], "error")
        self.assertIn("Refused", refused["message"])
        self.assertEqual(len(self.objects()), 5)

    def test_different_code_and_a_new_turn_still_run(self):
        self.send(FIVE_CUBES)
        self.assertIn("ran", self.send(FIVE_CUBES.replace("range(5)", "range(1)")).response["result"])
        lg.BRIDGE.new_turn()
        self.send(FIVE_CUBES)
        self.assertEqual(len(self.objects()), 5 + 1 + 5)

    def test_the_plan_tool_too(self):
        self.send(FIVE_CUBES, tool="execute_blender_plan")
        self.assertIn("already_ran", self.send(FIVE_CUBES, tool="execute_blender_plan").response["result"])


class TestExternalAgent(_ExternalFlow, _Bridge):
    ENGINE = "EXTERNAL_AGENT"


class TestExternalHarness(_ExternalFlow, _Bridge):
    ENGINE = "EXTERNAL_HARNESS"


if __name__ == "__main__":
    unittest.main()
