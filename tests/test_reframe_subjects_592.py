# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The Blender side of Follow Subject (#592) with stand-ins for bpy and the strips: which strips are targets,
how an analysis is routed (one crop, Track All, the other splits left alone), the run's sample cap, a model
that stops answering, and the timer's messages.  No Blender, no model."""

import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = "bfa_coworker"


def _load():
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    fake_reframe = types.ModuleType(_PKG + ".reframe")
    fake_reframe.ReframeError = type("ReframeError", (Exception,), {})
    fake_reframe._follow_targets = lambda scene, strips: (list(strips), [])
    fake_reframe._tell = lambda msg: None
    fake_reframe._engine_notice = lambda follow: ""
    fake_follow = types.ModuleType(_PKG + ".reframe_follow")
    fake_follow.Unavailable = type("Unavailable", (Exception,), {})
    fake_follow.resolve_box_asker = lambda: None
    fakes = {"bpy": mock.MagicMock(), _PKG + ".reframe": fake_reframe, _PKG + ".reframe_follow": fake_follow}
    saved = {k: sys.modules.get(k) for k in list(fakes) + [_PKG + ".reframe_subjects"]}
    sys.modules.pop(_PKG + ".reframe_subjects", None)
    sys.modules.update(fakes)
    try:
        return importlib.import_module(_PKG + ".reframe_subjects"), fake_reframe, fake_follow
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
        sys.modules.pop(_PKG + ".reframe_subjects", None)


rs, _REFRAME, _FOLLOW = _load()
sf = rs.sf
ra = rs.ra
fmo = rs.fmo


class Strip:
    def __init__(self, name, layout=None, part=0, partner=""):
        self.name = name
        self.type, self.lock, self.retiming_keys = "MOVIE", False, []
        self.left_handle, self.right_handle = 1, 76
        self._tag = None if layout is None else {"layout": layout, "part": part, "group": "g", "partner": partner}

    def get(self, key, default=None):
        return self._tag if key == ra.TAG and self._tag is not None else default


class Strips(list):
    def get(self, name):
        return next((s for s in self if s.name == name), None)


def scene_of(*strips, active=None):
    editor = SimpleNamespace(strips_all=Strips(strips), active_strip=next((s for s in strips if s.name == active), None))
    return SimpleNamespace(sequence_editor=editor, name="V")


def analysis(primary=True, secondary=False, layout="single"):
    track = SimpleNamespace(kind="face")
    return SimpleNamespace(primary=[track] if primary else [], secondary=[track] if secondary else [], layout=layout)


class TestTargets(unittest.TestCase):
    def test_a_part_of_a_bias_split_is_a_target_on_its_own(self):
        # #741: the selected part is followed, not its partner
        s = Strip("A", "split_top", 1, "B")
        ok, why = rs._targets(scene_of(s), [s])
        self.assertEqual(ok, [s])
        self.assertEqual(why, [])

    def test_half_and_bottom_splits_too(self):
        for lid in ("split_half", "split_bottom"):
            s = Strip("A", lid, 0, "B")
            self.assertEqual(rs._targets(scene_of(s), [s])[0], [s])

    def test_two_parts_selected_and_one_active_follow_the_active_one(self):
        a, b = Strip("A", "split_half", 0, "B"), Strip("B", "split_half", 1, "A")
        self.assertEqual(rs._targets(scene_of(a, b, active="B"), [a, b]), ([b], []))
        self.assertEqual(rs._targets(scene_of(a, b, active="A"), [a, b]), ([a], []))

    def test_two_parts_selected_and_neither_active_is_refused_in_plain_words(self):
        a, b = Strip("A", "split_half", 0, "B"), Strip("B", "split_half", 1, "A")
        ok, why = rs._targets(scene_of(a, b), [a, b])
        self.assertEqual((ok, why), ([], ["Select one part to follow its subject, or use Track All for both"]))
        with self.assertRaises(_REFRAME.ReframeError) as ctx:
            rs.start(scene_of(a, b), [a, b], "screen", "single")
        self.assertEqual(str(ctx.exception), "Select one part to follow its subject, or use Track All for both.")

    def test_one_part_selected_is_followed_whoever_is_active(self):
        a, b = Strip("A", "split_half", 0, "B"), Strip("B", "split_half", 1, "A")
        self.assertEqual(rs._targets(scene_of(a, b, active="A"), [b])[0], [b])

    def test_a_locked_or_retimed_part_is_skipped_with_the_reason_pan_gives(self):
        a, b = Strip("A", "split_half", 0, "B"), Strip("B", "split_half", 1, "A")
        a.lock = True
        b.retiming_keys = [1]
        ok, why = rs._targets(scene_of(a, b, active="A"), [a])
        self.assertEqual(ok, [])
        self.assertEqual(why, ["A (is locked)"])
        ok, why = rs._targets(scene_of(a, b), [b])
        self.assertEqual(ok, [])
        self.assertIn("retimed", why[0])

    def test_a_track_all_part_is_a_target(self):
        s = Strip("A", "track_all", 0, "B")
        self.assertEqual(rs._targets(scene_of(s), [s])[0], [s])

    def test_a_plain_strip_goes_to_the_vertical_check(self):
        s = Strip("A")
        self.assertEqual(rs._targets(scene_of(s), [s])[0], [s])


class TestRouting(unittest.TestCase):
    def setUp(self):
        self.fake_layouts = types.ModuleType(_PKG + ".reframe_layouts")
        patcher = mock.patch.dict(sys.modules, {_PKG + ".reframe_layouts": self.fake_layouts})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_apply(self, strip, result, layout="auto"):
        with mock.patch.object(rs, "apply_split", return_value="split keyed") as split, \
                mock.patch.object(rs, "_single", return_value={"A": 5}) as single:
            lines = rs.apply_results(scene_of(strip), {"A": result}, layout)
        return lines, split, single

    def test_a_part_of_a_top_bias_split_follows_the_main_subject_on_its_own(self):
        # #741: one crop of the part, the second subject and the Track All build are not used
        strip = Strip("A", "split_top", 1, "B")
        with mock.patch.object(rs, "follow_part", return_value="part keyed") as part:
            lines, split, single = self.run_apply(strip, analysis(secondary=True, layout="split"))
        part.assert_called_once()
        self.assertEqual(part.call_args[0][1:3], (strip, strip.get(ra.TAG)))
        split.assert_not_called()
        single.assert_not_called()
        self.assertEqual(lines, ["part keyed"])

    def test_the_analysis_of_a_part_is_always_one_crop(self):
        self.assertTrue(rs._is_fixed_part(Strip("A", "split_half", 0, "B")))
        self.assertFalse(rs._is_fixed_part(Strip("A", "track_all", 0, "B")))
        self.assertFalse(rs._is_fixed_part(Strip("A")))

    def _backend(self):
        backend = mock.MagicMock()
        backend.source_size.return_value = (1920, 1080)
        backend.canvas_size.return_value = (1080, 1920)
        self.fake_layouts.BlenderBackend = lambda scene: backend
        return backend

    def test_follow_part_keys_that_part_as_frame_inside_keys_in_its_layouts_rectangle(self):
        strip = Strip("A", "split_bottom", 1, "B")
        backend = self._backend()
        scene = SimpleNamespace(render=SimpleNamespace(fps=25, fps_base=1.0))
        seen = []

        def framing(tracks, rw, rh, sw, sh, fps, motion):
            seen.append((rw, rh))
            return fmo.Motion("keys", (0.5, 0.5), ((1, (0.4, 0.5)), (30, (0.6, 0.5)))), 1.5
        with mock.patch.object(rs.sf, "part_motion", framing):
            text = rs.follow_part(scene, strip, strip.get(ra.TAG), analysis())
        self.assertEqual(seen, [(1080, 1280)])                              # the bottom third-biased part's own rectangle
        backend.key_part.assert_called_once()
        anchors = backend.key_part.call_args[0][2]
        self.assertEqual(anchors, {1: (0.4, 0.5, 1.5), 30: (0.6, 0.5, 1.5)})
        parts = backend.key_part.call_args[0][3]
        self.assertEqual(sorted(f for f, _p in parts), [1, 30])                   # the found keys only: one zoom, a margin at the seam
        self.assertIn("this part: follows the face: 2 keys", text)
        self.assertIn("other part is untouched", text)

    def test_track_all_parts_are_keyed_with_the_margin(self):
        calls = []
        real = rs.rl.part_for

        def spy(*args, **kw):
            calls.append(kw.get("margin"))
            return real(*args, **kw)
        _REFRAME._channelbags = lambda scene: []
        strip = mock.MagicMock()
        with mock.patch.object(rs.rl, "part_for", spy), mock.patch.object(rs, "clear_strip_keys", lambda *a: 0),                 mock.patch.object(
                rs.sf, "part_motion", lambda *a: (fmo.Motion("keys", (0.5, 0.5), ((1, (0.4, 0.5)), (9, (0.6, 0.5)))), 1.5)):
            self.assertEqual(rs._key_part(None, strip, 0, [object()], 25.0, 1920, 1080, 1080, 1920).key_count, 2)
        self.assertEqual(calls, [True, True])

    def test_follow_part_says_when_the_layout_choice_was_ignored(self):
        strip = Strip("A", "split_half", 0, "B")
        self._backend()
        scene = SimpleNamespace(render=SimpleNamespace(fps=25, fps_base=1.0))
        with mock.patch.object(rs.sf, "part_motion", lambda *a: (fmo.Motion("keys", (0.4, 0.5), ((1, (0.4, 0.5)),)), 1.5)):
            same = rs.follow_part(scene, strip, strip.get(ra.TAG), analysis(), "single")
            other = rs.follow_part(scene, strip, strip.get(ra.TAG), analysis(), "auto")
        self.assertNotIn("ignored", same)
        self.assertIn("the Layout choice is ignored: a part follows one subject", other)

    def test_follow_part_without_a_subject_keeps_the_framing(self):
        strip = Strip("A", "split_half", 0, "B")
        backend = self._backend()
        text = rs.follow_part(scene_of(strip), strip, strip.get(ra.TAG), analysis(primary=False))
        backend.key_part.assert_not_called()
        self.assertIn("no subject found", text)

    def test_a_track_all_part_is_keyed_as_a_split(self):
        lines, split, single = self.run_apply(Strip("A", "track_all", 0, "B"), analysis())
        split.assert_called_once()
        single.assert_not_called()
        self.assertEqual(lines, ["split keyed"])

    def test_one_subject_is_one_crop(self):
        lines, split, single = self.run_apply(Strip("A"), analysis())
        single.assert_called_once()
        split.assert_not_called()
        self.assertIn("one crop follows", lines[0])

    def test_nothing_found_says_so_and_keys_nothing(self):
        lines, split, single = self.run_apply(Strip("A"), analysis(primary=False))
        single.assert_not_called()
        self.assertIn("no subject found", lines[0])

    def test_two_subjects_build_the_track_all_split_and_hand_over_the_analysis(self):
        seen = {}

        def build(scene, layout_id, names):
            seen["ready"] = rs._READY.get("A")
            seen["layout"] = layout_id
            return {"status": "ok", "tracking": "built"}

        self.fake_layouts.build = build
        a = analysis(secondary=True, layout="split")
        lines = rs.apply_results(scene_of(Strip("A")), {"A": a}, "auto")
        self.assertEqual(seen, {"ready": a, "layout": "track_all"})
        self.assertEqual(lines, ["built"])
        self.assertIsNone(rs.take_ready("A"))


class TestCap(unittest.TestCase):
    def test_a_short_edit_gets_its_plans(self):
        self.assertEqual(rs._budget([5, 8, 40]), [5, 8, 40])

    def test_a_long_edit_stays_within_the_cap(self):
        counts = rs._budget([40] * 100)
        self.assertLessEqual(sum(counts), rs.MAX_RUN_SAMPLES)
        self.assertGreater(counts.count(0), 0)             # the shots that no longer fit are dropped, and said so
        self.assertTrue(all(n == 0 or n >= sf.MIN_SAMPLES for n in counts))

    def test_a_few_long_shots_share_what_is_left(self):
        counts = rs._budget([40] * 5)
        self.assertEqual(counts, [24] * 5)


def _job(n=3):
    grid = [[0.2] * 8 for _ in range(6)]
    job = rs._Job("A", 24.0)
    job.moments = [(i * 10, grid, grid, "p%d.png" % i) for i in range(n)]
    return job


class TestWorker(unittest.TestCase):
    def test_a_model_that_stops_answering_drops_faces_and_the_run_goes_on(self):
        calls = []

        def ask(path, name, frame):
            calls.append(frame)
            raise _FOLLOW.Unavailable("no answer")

        state = {}
        rs._work([_job()], "auto", "auto", ask, state)
        self.assertEqual(calls, [0])                       # asked once, then not again
        self.assertEqual(state["error"] if "error" in state else "", "")
        self.assertIn("A", state["results"])
        self.assertIn("no answer", state["faces_lost"])

    def test_a_part_is_analysed_as_one_crop_whatever_the_dialog_says(self):
        part, plain = _job(), _job()
        part.part = True
        seen = []
        with mock.patch.object(rs.sf, "analyse", lambda samples, fps, layout, kinds: seen.append(layout) or "done"):
            rs._work([part], "screen", "split", None, {})
            rs._work([plain], "screen", "split", None, {})
        self.assertEqual(seen, ["single", "split"])

    def test_the_job_of_a_part_of_a_bias_split_is_marked_in_moments(self):
        self.assertTrue(rs._is_fixed_part(Strip("A", "split_top", 1, "B")))
        self.assertFalse(rs._is_fixed_part(Strip("A", "track_all", 0, "B")))

    def test_cancel_stops_before_the_next_sample(self):
        state = {"cancel": True}
        rs._work([_job()], "screen", "auto", None, state)
        self.assertTrue(state["cancelled"])
        self.assertNotIn("results", state)


class TestSlowPicture(TestRouting):
    """#732: the picture a second later reaches the finder, and the status says which of the two was not found."""

    def test_the_slow_picture_of_a_moment_goes_into_its_sample(self):
        job = _job(2)
        job.slow = {10: "slow-10"}
        seen = []
        with mock.patch.object(rs.sf, "analyse", lambda samples, fps, layout, kinds: seen.extend(samples) or "done"):
            rs._work([job], "screen", "auto", None, {})
        self.assertEqual([(s.frame, s.slow) for s in seen], [(0, None), (10, "slow-10")])

    def test_a_face_in_the_camera_and_no_screen_activity_says_so(self):
        cam = sf.Track("face", ((0, sf.Box(0.8, 0.05, 0.95, 0.3)),), 1.0)
        a = SimpleNamespace(primary=[cam], secondary=[None], layout="split", forced=True)
        top = fmo.Motion("keys", (0.5, 0.5), tuple((i, (0.5, 0.5)) for i in range(6)))
        text = rs.split_status("A", a, [], top, fmo.Motion("none"))
        self.assertEqual(text, "A: top: follows the face: 6 keys; no screen activity found, so the bottom keeps its centre crop")
        still = rs.split_status("A", a, [], fmo.Motion("static", (0.5, 0.5)), fmo.Motion("none"))
        self.assertEqual(still, "A: top: the face stays put: framed once, no keys; no screen activity found, so the bottom keeps its centre crop")

    def test_a_camera_seen_but_no_face_in_it_only_adds_a_hint(self):
        a = SimpleNamespace(primary=[], secondary=[], layout="centre", camera=sf.Box(0.8, 0.0, 1.0, 0.3), forced=False)
        lines, split, single = self.run_apply(Strip("A"), a)
        single.assert_not_called()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("A: no subject found, it keeps the centre crop; a small picture in a corner may be a face camera"))
        self.assertIn("Faces and Screen", lines[0])

    def test_the_hint_is_for_layout_automatic_only_and_never_when_a_face_confirmed_it(self):
        a = SimpleNamespace(primary=[], secondary=[], layout="centre", camera=sf.Box(0.8, 0.0, 1.0, 0.3), forced=False)
        lines, _s, _o = self.run_apply(Strip("A"), a, layout="single")
        self.assertEqual(lines, ["A: no subject found, it keeps the centre crop"])
        self.assertEqual(rs._camera_hint(SimpleNamespace(camera=sf.Box(0, 0, 1, 1), forced=True), "auto"), "")
        self.assertEqual(rs._camera_hint(SimpleNamespace(camera=None, forced=False), "auto"), "")

    def test_both_found_keeps_the_known_wording(self):
        cam = sf.Track("face", ((0, sf.Box(0.8, 0.05, 0.95, 0.3)),), 1.0)
        screen = sf.Track("screen", ((0, sf.Box(0.1, 0.4, 0.5, 0.8)),), 1.0)
        a = SimpleNamespace(primary=[cam], secondary=[screen], layout="split")
        keyed = lambda n: fmo.Motion("keys", (0.5, 0.5), tuple((i, (0.5, 0.5)) for i in range(n)))
        self.assertEqual(rs.split_status("A", a, [screen], keyed(4), keyed(3)), "A: top: follows the face: 4 keys; bottom: follows the screen: 3 keys")
        both = rs.split_status("A", a, [screen], fmo.Motion("static", (0.5, 0.5)), keyed(1))
        self.assertEqual(both, "A: top: the face stays put: framed once, no keys; bottom: follows the screen: 1 key")

    def test_one_talker_in_a_track_all_keeps_the_old_wording(self):
        talker = sf.Track("face", ((0, sf.Box(0.4, 0.1, 0.6, 0.5)),), 1.0)
        a = SimpleNamespace(primary=[talker], secondary=[None], layout="single")
        self.assertIn("one subject found; top: follows the face: 2 keys; the bottom keeps its crop",
                      rs.split_status("A", a, [], fmo.Motion("keys", (0.5, 0.5), ((0, (0.5, 0.5)), (9, (0.5, 0.6)))), fmo.Motion("none")))


class TestPoll(unittest.TestCase):
    def poll(self, state):
        thread = mock.Mock()
        thread.is_alive.return_value = False
        rs._RUN.clear()
        rs._RUN.update(thread=thread, state=dict({"error": "", "results": None, "scene": "V", "skipped": [],
                                                   "note": "", "layout": "auto", "on_done": None}, **state))
        rs.bpy.data.scenes.get.return_value = None
        rs._poll()
        return rs.last_result()["message"]

    def test_a_missing_scene_is_said(self):
        msg = self.poll({"results": {"A": analysis()}})
        self.assertIn("not found", msg)
        self.assertIn("nothing keyed", msg)

    def test_a_cancel_is_said(self):
        self.assertIn("stopped", self.poll({"cancelled": True}))

    def test_a_failure_part_way_still_pushes_an_undo_step(self):
        scene = scene_of()
        rs.bpy.data.scenes.get.return_value = scene
        thread = mock.Mock()
        thread.is_alive.return_value = False
        rs._RUN.clear()
        rs._RUN.update(thread=thread, state={"error": "", "results": {"A": analysis()}, "scene": "V", "skipped": [],
                                             "note": "", "layout": "auto", "on_done": None})
        rs.bpy.ops.ed.undo_push.reset_mock()
        with mock.patch.object(rs, "apply_results", side_effect=RuntimeError("boom")):
            rs._poll()
        rs.bpy.ops.ed.undo_push.assert_called_once()
        self.assertIn("boom", rs.last_result()["message"])
        self.assertIn("part-way", rs.last_result()["message"])


if __name__ == "__main__":
    unittest.main()
