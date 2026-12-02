# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #758: Follow Subject frames a subject that stays put once with no keys, and keys a moving one only where the
framing really changes.  No Blender, no model.

1. The decision (``follow_motion``): a still face with noise, a slow drift, a walk across, a jump, sparse finds, one sample, none;
   key counts before and after the simplification on two recorded face-camera tracks (the model's face boxes of a real run on a
   screen recording, ``F:/bfa_coworker_wt/_scratch/handpass/run5``).
2. A plain strip: static writes no F-curve and clears older keys, keys are the simplified pan keys and the picture covers the
   frame on every frame between them, the three Motion choices.
3. A part of a split and Track All's parts, the report words, the dialog's choice, the tools' default.

Run with::

    python -m unittest tests.test_follow_motion_758 -v
"""

__all__ = ()

import random
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import test_reframe_plain_632 as R
from tests.test_reframe_auto_key_745 import PlainCase, _framing_at, _goto, _pts, _slack
from tests.test_reframe_subjects_592 import Strip as PartStrip, analysis as part_analysis, rs
from tests.test_reframe_layouts import _import

rf, rm = R.rf, R.rm
fmo = rs.fmo
sf = rs.sf
ra = rs.ra
rl = rs.rl
FPS = 30.0

# The face boxes (x0, y0, x1, y1) the 27B model gave in the face camera of a real screen recording (1920x1080, 30 fps), one per
# sampled moment: 20 samples over 60 s, frames 46 to 1756 in steps of 90 (PipA, PipB).
_PIP_FRAMES = tuple(46 + 90 * i for i in range(20))
PIP_A = ((0.87, 0.15, 0.93, 0.29), (0.85, 0.09, 0.93, 0.27), (0.87, 0.12, 0.93, 0.25), (0.85, 0.12, 0.93, 0.27),
         (0.85, 0.12, 0.93, 0.27), (0.87, 0.12, 0.95, 0.33), (0.85, 0.13, 0.92, 0.27), (0.85, 0.09, 0.93, 0.27),
         (0.87, 0.12, 0.95, 0.3), (0.89, 0.07, 0.95, 0.21), (0.89, 0.13, 0.95, 0.27), (0.85, 0.13, 0.92, 0.27),
         (0.85, 0.12, 0.93, 0.27), (0.85, 0.12, 0.93, 0.27), (0.87, 0.12, 0.93, 0.25), (0.87, 0.12, 0.93, 0.25),
         (0.85, 0.12, 0.93, 0.27), (0.85, 0.12, 0.93, 0.27), (0.82, 0.13, 0.9, 0.27), (0.85, 0.09, 0.93, 0.27))
PIP_B = ((0.89, 0.12, 0.95, 0.26), (0.87, 0.12, 0.95, 0.3), (0.927, 0.138, 0.959, 0.263), (0.87, 0.13, 0.95, 0.27),
         (0.89, 0.07, 0.95, 0.23), (0.89, 0.12, 0.97, 0.34), (0.93, 0.12, 0.97, 0.26), (0.89, 0.13, 0.95, 0.27),
         (0.92, 0.13, 0.97, 0.26), (0.87, 0.13, 0.95, 0.26), (0.92, 0.13, 0.98, 0.26), (0.89, 0.21, 0.95, 0.34),
         (0.89, 0.23, 0.97, 0.35), (0.92, 0.08, 0.97, 0.19), (0.87, 0.13, 0.95, 0.29), (0.89, 0.15, 0.97, 0.32),
         (0.87, 0.12, 0.95, 0.3), (0.92, 0.18, 0.97, 0.35), (0.92, 0.13, 0.97, 0.25), (0.89, 0.13, 0.97, 0.25))
PART = (1080, 960, 1920, 1080)        # the top part of Track All on a vertical frame, and the source


def track(boxes, kind="face", frames=None):
    frames = frames or [24 * i for i in range(len(boxes))]
    return sf.Track(kind, tuple((f, None if b is None else sf.Box(*b)) for f, b in zip(frames, boxes)), 1.0)


def centred(xs, ys=None, size=0.08, **kw):
    ys = ys or [0.2] * len(xs)
    return track([None if x is None else (x - size / 2, y - size / 2, x + size / 2, y + size / 2) for x, y in zip(xs, ys)], **kw)


def motion(tr, mode="auto", rect=PART):
    return sf.part_motion([tr], rect[0], rect[1], rect[2], rect[3], FPS, mode)[0]


class TestDecide(unittest.TestCase):

    def test_a_still_face_with_noise_is_framed_once(self):
        rnd = random.Random(7)
        xs = [0.88 + rnd.gauss(0, 0.012) for _ in range(20)]
        ys = [0.2 + rnd.gauss(0, 0.012) for _ in range(20)]
        m = motion(centred(xs, ys))
        self.assertEqual((m.kind, m.key_count), ("static", 0))
        self.assertEqual(m.found, 20)

    def test_a_slow_drift_is_two_keys_and_a_line(self):
        xs = [0.3 + 0.4 * i / 19 for i in range(20)]
        m = motion(centred(xs, size=0.2))
        self.assertEqual(m.kind, "keys")
        self.assertEqual(m.key_count, 2)
        self.assertLess(m.keys[0][1][0], m.keys[1][1][0])

    def test_a_walk_across_keeps_the_keys_a_walk_needs_and_no_more(self):
        xs = [0.2] * 5 + [0.2 + 0.6 * i / 5 for i in range(1, 6)] + [0.8] * 5
        raw = [(f, (x,)) for f, x in zip(range(0, 15 * 24, 24), xs)]
        keys = fmo.simplify([(f, p) for f, p in raw], (0.3,))
        self.assertLessEqual(len(keys), 4)
        self.assertGreaterEqual(len(keys), 3)
        self._within(raw, keys, (0.3,))

    def _within(self, raw, keys, view):
        """The simplified line stays within the tolerance of every sample (share of the frame)."""
        for f, (x,) in raw:
            for (fa, (xa,)), (fb, (xb,)) in zip(keys, keys[1:]):
                if fa <= f <= fb:
                    t = (f - fa) / float(fb - fa) if fb != fa else 0.0
                    self.assertLessEqual(abs(fmo._clamp(x, view[0]) - (xa + (xb - xa) * t)) / view[0], fmo.KEY_TOLERANCE + 1e-9)

    def test_a_jump_keeps_both_sides(self):
        keys = [(0, (0.2,)), (24, (0.2,)), (48, (0.2,)), (49, (0.8,)), (72, (0.8,)), (96, (0.8,))]
        out = fmo.simplify(keys, (0.3,))
        self.assertEqual([f for f, _p in out], [0, 48, 49, 96])

    def test_a_cut_inside_the_shot_is_keys_not_one_framing(self):
        m = motion(centred([0.3] * 8 + [0.7] * 8), "auto", rect=(1080, 960, 1920, 1080))
        self.assertEqual(m.kind, "keys")
        self.assertLessEqual(m.key_count, 4)

    def test_never_fewer_than_the_first_and_last_when_it_moves(self):
        out = fmo.simplify([(0, (0.3,)), (10, (0.35,)), (20, (0.4,))], (0.3,))
        self.assertEqual([f for f, _p in out], [0, 20])

    def test_sparse_finds_keep_the_keys_at_the_found_samples(self):
        xs = [0.88, None, None, None, None, None, 0.88, None, None, None]
        m = motion(centred(xs))
        self.assertEqual(m.kind, "keys")                  # 2 of 10 found: not enough to say it stays put
        self.assertEqual((m.found, m.total), (2, 10))
        found = [0.88, None, 0.88, None, 0.88, None, 0.88, 0.88, None, None]
        self.assertEqual(motion(centred(found)).kind, "static")      # half found, at least three

    def test_one_sample_is_one_key_in_automatic(self):
        m = motion(centred([0.5]))
        self.assertEqual((m.kind, m.key_count), ("keys", 1))
        self.assertEqual(motion(centred([0.5]), "static").kind, "static")

    def test_nothing_found_writes_nothing(self):
        m = motion(centred([None, None, None]))
        self.assertEqual(m.kind, "none")
        self.assertEqual(sf.part_motion([None], 1080, 960, 1920, 1080, FPS), (fmo.Motion("none"), 1.0))

    def test_always_static_and_always_follow_ignore_the_spread(self):
        moving = centred([0.2 + 0.6 * i / 9 for i in range(10)], size=0.2)
        self.assertEqual(motion(moving, "static").kind, "static")
        still = centred([0.88] * 10)
        follow = motion(still, "follow")
        self.assertEqual((follow.kind, follow.key_count), ("keys", 2))      # never the raw per-sample keys

    def test_the_static_position_is_the_median_and_the_picture_covers(self):
        m = motion(centred([0.99] * 8))
        view = 1080 / (max(1080 / 1920, 960 / 1080) * sf.part_framing([centred([0.99] * 8)], 1080, 960, 1920, 1080, FPS)[1] * 1920)
        self.assertEqual(m.kind, "static")
        self.assertLessEqual(m.position[0], 1.0 - view / 2 + 1e-9)             # clamped where the frame can look

    def test_an_axis_without_room_does_not_count(self):
        # a wide subject filling a part that shows the whole height: the vertical wobble cannot show
        ys = [0.3, 0.7] * 5
        m = motion(centred([0.5] * 10, ys, size=1.0, kind="screen"), rect=(1080, 960, 1080, 960))
        self.assertEqual(m.spread[1], 0.0)

    def test_a_subject_that_fills_the_frame_gets_less_room_than_a_small_face(self):
        self.assertLess(fmo.allowed_spread(0.95), fmo.allowed_spread(0.3))
        self.assertGreaterEqual(fmo.allowed_spread(1.0), fmo.KEY_TOLERANCE)
        self.assertEqual(fmo.allowed_spread(None), fmo.STATIC_SPREAD)

    def test_a_wrong_mode_is_refused(self):
        with self.assertRaises(ValueError):
            fmo.decide([(0, (0.5,))], None, (0.3,), "sometimes")

    def test_the_words(self):
        self.assertEqual(fmo.describe(True, 0, "face"), "the face stays put: framed once, no keys")
        self.assertEqual(fmo.describe(False, 6, "face"), "follows the face: 6 keys")
        self.assertEqual(fmo.describe(False, 1, "screen"), "follows the screen: 1 key")


class TestRecordedTracks(unittest.TestCase):
    """The model's real face boxes in a corner camera (see the PR for the table)."""

    def test_the_corner_face_of_a_real_recording_is_framed_once(self):
        for boxes in (PIP_A, PIP_B):
            m = motion(track(boxes, frames=list(_PIP_FRAMES)))
            self.assertEqual((m.kind, m.found, m.total), ("static", 20, 20))

    def test_what_the_keys_were_and_are(self):
        # before the change: PipA 2 keys, PipB 6 keys (the existing smoother's keys, which also stairs a slow drift)
        for boxes, before in ((PIP_A, 2), (PIP_B, 6)):
            tr = track(boxes, frames=list(_PIP_FRAMES))
            self.assertEqual(len(sf.part_framing([tr], 1080, 960, 1920, 1080, FPS)[0]), before)
            self.assertLessEqual(motion(tr, "follow").key_count, 20)

    def test_a_flat_four_percent_would_have_keyed_the_still_face(self):
        tr = track(PIP_A, frames=list(_PIP_FRAMES))
        spread = motion(tr).spread
        self.assertGreater(max(spread), 0.04)                    # the model's noise alone is more than 4 % of the frame
        self.assertLess(max(spread), fmo.STATIC_SPREAD)


class TestPlainStrip(PlainCase):
    """A plain Make Vertical strip: only Offset X moves."""

    def follow(self, xs, mode="auto", frames=None):
        frames = frames or [1 + 24 * i for i in range(len(xs))]
        raw = tuple((f, x) for f, x in zip(frames, xs))
        keys = tuple((f, x) for f, x in raw if x is not None)
        kinds = {}
        out = rf.apply_follow(
            self.scene, {"Shot": rf.fmo.Samples(raw, keys, 0.1)}, smooth=False, motion=mode, kinds=kinds)
        return out["Shot"], kinds.get("Shot")

    def test_a_subject_that_stays_put_is_framed_once_with_no_keys(self):
        n, kind = self.follow([0.62, 0.63, 0.61, 0.62, 0.64, 0.62])
        self.assertEqual((n, kind), (0, "static"))
        self.assertEqual(self.scene.fcurves, [])
        x = _framing_at(self.scene, self.strip, 1)["Offset X"]
        self.assertGreater(x, 0.0)                                  # looking right of the middle
        self.assertGreaterEqual(_slack(self.scene, self.strip, 1), 0.0)

    def test_static_clears_the_keys_that_were_there(self):
        self.do("ZOOM_IN", 1, times=2)
        self.do("RIGHT", 50)
        self.assertGreater(len(self.scene.fcurves), 0)
        replaced = {}
        rf.apply_follow(self.scene, {"Shot": rf.fmo.Samples(((1, 0.6), (30, 0.6), (60, 0.6)), ((1, 0.6), (60, 0.6)), 0.1)},
                        smooth=False, replaced=replaced)
        self.assertGreater(replaced["Shot"], 0)
        self.assertEqual([fc for fc in self.scene.fcurves if fc.keyframe_points], [])
        self.assertAlmostEqual(rf.plain_framing_of(self.scene, self.strip)["Zoom"], 1.21, 3)       # the zoom it showed stays

    def test_a_moving_subject_gets_only_the_simplified_keys_and_the_picture_covers(self):
        xs = [0.2 + 0.6 * i / 29 for i in range(30)]
        n, kind = self.follow(xs, frames=[1 + 8 * i for i in range(30)])
        self.assertEqual(kind, "keys")
        self.assertEqual(n, 2)                                      # a slow drift: two keys and a line, not thirty
        self.assertEqual({p for p in self.props() if self.props()[p]}, {"offset_x"})
        for frame in range(1, 233):
            _goto(self.scene, self.strip, frame)
            self.assertGreaterEqual(_slack(self.scene, self.strip, frame), -1e-6, frame)

    def test_a_walk_and_back_keeps_its_turning_points(self):
        xs = [0.2] * 4 + [0.2 + 0.6 * i / 4 for i in range(1, 5)] + [0.8] * 4 + [0.8 - 0.6 * i / 4 for i in range(1, 5)] + [0.2] * 4
        n, kind = self.follow(xs)
        self.assertEqual(kind, "keys")
        self.assertTrue(4 <= n <= 8, n)
        for frame in range(1, 24 * len(xs)):
            _goto(self.scene, self.strip, frame)
            self.assertGreaterEqual(_slack(self.scene, self.strip, frame), -1e-6, frame)

    def test_always_static_on_a_moving_subject_and_always_follow_on_a_still_one(self):
        n, kind = self.follow([0.2, 0.5, 0.8, 0.5], "static")
        self.assertEqual((n, kind, self.scene.fcurves), (0, "static", []))
        n, kind = self.follow([0.6, 0.6, 0.6, 0.6, 0.6], "follow")
        self.assertEqual((n, kind), (2, "keys"))

    def test_nothing_found_leaves_the_strip_alone(self):
        n, kind = self.follow([None, None, None])
        self.assertEqual((n, kind), (0, None))
        self.assertEqual(self.scene.fcurves, [])

    def test_plain_samples_of_older_callers_are_judged_too(self):
        kinds = {}
        rf.apply_follow(self.scene, {"Shot": [(1, 0.6), (25, 0.6), (49, 0.61), (73, 0.6)]}, kinds=kinds)
        self.assertEqual(kinds, {"Shot": "static"})


class TestParts(unittest.TestCase):

    def setUp(self):
        pass

    def _backend(self):
        backend = mock.MagicMock()
        backend.source_size.return_value = (1920, 1080)
        backend.canvas_size.return_value = (1080, 1920)
        return backend

    def _part(self, tr, mode, layout_id="split_half", part=0):
        backend = self._backend()
        fake = SimpleNamespace(BlenderBackend=lambda scene: backend)
        strip = PartStrip("A", layout_id, part, "B")
        scene = SimpleNamespace(render=SimpleNamespace(fps=30, fps_base=1.0))
        a = SimpleNamespace(primary=[tr], secondary=[], layout="single")
        a.primary[0].kind
        with mock.patch.dict("sys.modules", {"bfa_coworker.reframe_layouts": fake}), mock.patch.object(ra, "_show") as show:
            text = rs.follow_part(scene, strip, strip.get(ra.TAG), a, "single", mode)
        return text, backend, show

    def test_a_still_face_in_a_part_is_framed_once_and_its_keys_go(self):
        text, backend, show = self._part(centred([0.88] * 8), "auto")
        backend.key_part.assert_not_called()
        backend.clear_keys.assert_called_once()
        show.assert_called_once()
        self.assertIn("the face stays put: framed once, no keys", text)
        self.assertIn("other part is untouched", text)

    def test_a_walking_subject_in_a_part_is_keyed_with_the_two_anchors_of_a_line(self):
        text, backend, show = self._part(centred([0.35 + 0.3 * i / 9 for i in range(10)], size=0.25), "auto")
        show.assert_not_called()
        anchors = backend.key_part.call_args[0][2]
        self.assertEqual(len(anchors), 2)
        self.assertIn("follows the face: 2 keys", text)

    def test_the_choice_always_static_and_always_follow(self):
        moving = centred([0.35 + 0.3 * i / 9 for i in range(10)], size=0.25)
        _text, backend, show = self._part(moving, "static")
        show.assert_called_once()
        backend.key_part.assert_not_called()
        _text, backend, show = self._part(centred([0.88] * 8), "follow")
        show.assert_not_called()
        self.assertEqual(len(backend.key_part.call_args[0][2]), 2)

    def test_a_track_all_part_static_writes_no_key_and_clears_the_old_ones(self):
        strip = mock.MagicMock()
        with mock.patch.object(rs, "clear_strip_keys") as clear, mock.patch.object(ra, "_show") as show:
            result = rs._key_part(None, strip, 0, [centred([0.88] * 8)], FPS, 1920, 1080, 1080, 1920, "auto")
        self.assertEqual((result.kind, result.key_count), ("static", 0))
        clear.assert_called_once()
        show.assert_called_once()
        strip.transform.keyframe_insert.assert_not_called()
        strip.crop.keyframe_insert.assert_not_called()

    def test_a_track_all_part_that_moves_writes_the_simplified_keys_with_the_margin(self):
        calls = []
        real = rs.rl.part_for

        def spy(*args, **kw):
            calls.append(kw.get("margin"))
            return real(*args, **kw)
        strip = mock.MagicMock()
        rs.reframe._channelbags = lambda scene: []
        moving = centred([0.35 + 0.3 * i / 9 for i in range(10)], size=0.25)
        with mock.patch.object(rs.rl, "part_for", spy), mock.patch.object(rs, "clear_strip_keys", lambda *a: 0):
            result = rs._key_part(None, strip, 0, [moving], FPS, 1920, 1080, 1080, 1920, "auto")
        self.assertEqual(result.key_count, 2)
        self.assertEqual(calls, [True, True])

    def test_the_two_crop_result_says_what_each_part_did(self):
        face, screen = centred([0.88] * 8), centred([0.15 + 0.6 * i / 9 for i in range(10)], size=0.3, kind="screen")
        a = SimpleNamespace(primary=[face], secondary=[screen], layout="split", forced=True)
        top = fmo.Motion("static", (0.5, 0.5))
        bottom = fmo.Motion("keys", (0.5, 0.5), ((0, (0.4, 0.5)), (9, (0.6, 0.5))))
        self.assertEqual(rs.split_status("A", a, [screen], top, bottom),
                         "A: top: the face stays put: framed once, no keys; bottom: follows the screen: 2 keys")

    def test_the_motion_reaches_track_all_through_the_ready_analysis(self):
        seen = {}
        fake = SimpleNamespace(build=lambda scene, layout_id, names: seen.update(motion=rs._READY_MOTION.get("A")) or {"status": "ok", "tracking": "built"})
        a = SimpleNamespace(primary=[object()], secondary=[], layout="split")
        with mock.patch.dict("sys.modules", {"bfa_coworker.reframe_layouts": fake}):
            rs.apply_results(SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=_Strips([PartStrip("A")]))),
                             {"A": a}, "auto", "static")
        self.assertEqual(seen, {"motion": "static"})
        self.assertNotIn("A", rs._READY_MOTION)

    def test_consume_ready_hands_the_motion_to_the_split(self):
        rs._READY["A"], rs._READY_MOTION["A"] = "analysis", "static"
        with mock.patch.object(rs, "apply_split", return_value="done") as split:
            self.assertEqual(rs.consume_ready(None, ["A"]), "done")
        split.assert_called_once_with(None, "A", "analysis", "static")


class TestLines(unittest.TestCase):

    def _line(self, kind, count, layout="auto"):
        def single(scene, results, replaced=None, motion="auto", kinds=None):
            kinds["A"] = kind
            self.assertEqual(motion, "static")
            return {"A": count}
        scene = SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=_Strips([PartStrip("A")]), active_strip=None))
        with mock.patch.object(rs, "_single", single), mock.patch.dict(
                "sys.modules", {"bfa_coworker.reframe_layouts": SimpleNamespace()}):
            return rs.apply_results(scene, {"A": part_analysis()}, layout, "static")

    def test_the_line_of_a_single_crop_says_what_was_written(self):
        self.assertEqual(self._line("static", 0), ["A: the face stays put: framed once, no keys"])
        self.assertEqual(self._line("keys", 6), ["A: one crop follows the face: 6 keys"])
        self.assertEqual(self._line("keys", 1), ["A: one crop follows the face: 1 key"])


class _Strips(list):
    def get(self, name):
        return next((s for s in self if s.name == name), None)


class TestRunAndDialog(unittest.TestCase):

    def test_start_refuses_a_wrong_motion(self):
        with self.assertRaises(rs.reframe.ReframeError):
            rs.start(SimpleNamespace(), [], "screen", "single", None, "sometimes")

    def test_the_dialog_offers_the_three_choices_and_automatic_is_the_default(self):
        import re
        from pathlib import Path
        src = (Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker" / "reframe.py").read_text(encoding="utf-8")
        items = re.search(r"MOTION_ITEMS = \[(.*?)\]\n", src, re.S).group(1)
        self.assertEqual(re.findall(r'\("(\w+)", "([^"]+)"', items), [("auto", "Automatic"), ("static", "Always Static"), ("follow", "Always Follow")])
        self.assertIn('name="Motion", items=MOTION_ITEMS, default="auto"', src)
        self.assertIn('layout.prop(self, "motion")', src)
        self.assertIn("self.subject_layout, None, self.motion)", src)
        self.assertEqual(fmo.MODES, ("auto", "static", "follow"))


# -- Frame Subject (#758) ---------------------------------------------------------------------------------------------

from tests.test_frame_inside_625 import _split


class TestFrameSubjectPlain(PlainCase):
    """The pan the Pan buttons make, by the distance to the subject: no track, ever."""

    def frame(self, x, auto=False, at=1, notes=None):
        _goto(self.scene, self.strip, at)
        self.scene.frame_current = at
        return rf.frame_subject(self.scene, self.strip, "face", (x, 0.3, 0.1, 0.2), auto)

    def offset_x(self, at=1):
        return _framing_at(self.scene, self.strip, at)["Offset X"]

    def test_an_unkeyed_strip_is_framed_once_and_no_curve_is_written(self):
        self.assertEqual(self.frame(0.7), "")
        self.assertEqual(self.scene.fcurves, [])
        sw, _sh = rf.source_size(self.strip)
        fw, _fh = rf.frame_size(self.scene)
        scale = rm.cover_scale(sw, 1080, fw, 1920) * rm.BLEED
        self.assertAlmostEqual(self.offset_x(), rm.subject_to_offset(0.7, sw, fw, scale), 3)

    def test_two_subjects_at_two_places_give_two_framings(self):
        self.frame(0.25)
        left = self.offset_x()
        self.frame(0.75)
        self.assertGreater(self.offset_x(), left + 0.5)
        self.assertEqual(self.scene.fcurves, [])
        self.assertGreaterEqual(_slack(self.scene, self.strip, 1), -1e-6)             # the picture still covers

    def test_a_keyed_strip_moves_as_a_whole_with_auto_keying_off(self):
        rf.apply_follow(self.scene, {"Shot": [(1 + 24 * i, x) for i, x in enumerate((0.3, 0.5, 0.8))]})
        before = _pts(self.scene, self.strip, "offset_x")
        count = rf.framing_key_count(self.scene, self.strip)
        said = self.frame(0.6, at=25)
        self.assertTrue(said.startswith("moved the whole framing (3 keys)"), said)
        self.assertEqual(rf.framing_key_count(self.scene, self.strip), count)
        after = _pts(self.scene, self.strip, "offset_x")
        self.assertEqual([f for f, _v in after], [f for f, _v in before])
        sw, _sh = rf.source_size(self.strip)
        fw, _fh = rf.frame_size(self.scene)
        scale = rm.cover_scale(sw, 1080, fw, 1920) * rm.BLEED
        self.assertAlmostEqual(self.offset_x(25), rm.subject_to_offset(0.6, sw, fw, scale), 3)     # at THIS frame it lands on the subject

    def test_with_auto_keying_on_the_current_frame_is_keyed_like_a_pan(self):
        said = self.frame(0.7, auto=True, at=20)
        self.assertEqual(said, "keyed at frame 20")
        for prop in ("offset_x", "offset_y", "scale_x", "scale_y"):
            self.assertEqual([f for f, _v in _pts(self.scene, self.strip, prop)], [20])

    def test_a_subject_already_in_place_changes_nothing(self):
        self.frame(0.7)
        before = self.offset_x()
        self.frame(0.7)
        self.assertAlmostEqual(self.offset_x(), before, 6)
        self.assertEqual(self.scene.fcurves, [])


class TestFrameSubjectPart(unittest.TestCase):

    def _frame(self, strips, top, backend, spot, auto=False, kind="face"):
        def apply(scene, strip, action, step=0.1, auto_key=False, keyed_at=None, notes=None):
            out = rf._layouts.nudge_inside(None, strips, [strip.name], backend, action, step, auto_key)
            if out["status"] != "ok":
                raise rf.ReframeError(out["skipped"][0]["reason"])
            if keyed_at is not None and out.get("keyed"):
                keyed_at.append(backend.frame)
            for name, count in (out.get("every") or {}).items():
                notes.append("every key of '{:s}' moved ({:d} keys)".format(name, count))
        fake = SimpleNamespace(BlenderBackend=lambda scene: backend)
        with mock.patch.dict("sys.modules", {"bfacw_plain_pkg.reframe_layouts": fake}), mock.patch.object(rf, "apply_reframe", apply):
            return rf.frame_subject(SimpleNamespace(frame_current=backend.frame), top, kind, spot, auto)

    def test_a_part_is_framed_once_and_no_anchor_or_key_is_written(self):
        strips, top, _b, backend = _split("split_half")
        said = self._frame(strips, top, backend, (0.75, 0.3, 0.1, 0.2))
        self.assertEqual(said, "")
        self.assertEqual(backend.anchors(top), {})
        self.assertFalse(backend.has_keys(None, top))
        inside = rf._layouts.inside_of(None, top, backend)
        self.assertGreater(inside["x"], 0.3)                                   # looking right of the middle
        other = self._frame(strips, top, backend, (0.2, 0.3, 0.1, 0.2))
        self.assertLess(rf._layouts.inside_of(None, top, backend)["x"], -0.3)
        self.assertEqual(other, "")

    def test_a_keyed_part_moves_as_a_whole_and_keeps_its_keys(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 1
        rf._layouts.nudge_inside(None, strips, ["clip"], backend, "RIGHT", 0.1, True)
        backend.frame = 60
        rf._layouts.nudge_inside(None, strips, ["clip"], backend, "LEFT", 0.2, True)
        said = self._frame(strips, top, backend, (0.7, 0.3, 0.1, 0.2))
        self.assertTrue(said.startswith("moved the whole framing (2 keys)"), said)
        self.assertEqual(sorted(backend.anchors(top)), [1, 60])
        backend.frame = 60
        self.assertGreater(rf._layouts.inside_of(None, top, backend)["x"], 0.0)

    def test_auto_keying_on_keys_the_current_frame_of_a_part(self):
        strips, top, _b, backend = _split("split_half")
        backend.frame = 33
        said = self._frame(strips, top, backend, (0.7, 0.3, 0.1, 0.2), auto=True)
        self.assertEqual(said, "keyed at frame 33")
        self.assertEqual(sorted(backend.anchors(top)), [33])

    def test_a_subject_too_big_for_the_zoom_zooms_out_and_says_so(self):
        strips, top, _b, backend = _split("split_half")
        rf._layouts.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", 0.5, False)
        rf._layouts.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", 0.5, False)
        zoom = rf._layouts.inside_of(None, top, backend)["zoom"]
        said = self._frame(strips, top, backend, (0.5, 0.5, 0.6, 0.9), kind="screen")
        self.assertEqual(said, "zoomed out to fit")
        self.assertLess(rf._layouts.inside_of(None, top, backend)["zoom"], zoom)

    def test_the_zoom_is_never_raised_for_a_small_subject(self):
        strips, top, _b, backend = _split("split_half")
        self._frame(strips, top, backend, (0.5, 0.5, 0.02, 0.03))
        self.assertEqual(rf._layouts.inside_of(None, top, backend)["zoom"], 1.0)

    def test_a_part_keyed_by_follow_subject_is_refused_with_the_way_out(self):
        strips, top, _b, backend = _split("split_half")
        top.keys = {1: object()}
        with self.assertRaises(rf.ReframeError):
            self._frame(strips, top, backend, (0.7, 0.3, 0.1, 0.2))


class TestFrameJob(unittest.TestCase):
    """Which moments are looked at, who is framed on what, and when there is an undo step."""

    def test_three_moments_around_the_playhead_inside_the_strip(self):
        self.assertEqual(rs.around_frames(1, 3000, 1000, 30.0), [985, 1000, 1015])
        self.assertEqual(rs.around_frames(100, 3000, 5, 30.0), [100, 115])               # the nearest shown frame, neighbours kept inside
        self.assertEqual(rs.around_frames(100, 3000, 99999, 30.0), [2984, 2999])
        self.assertEqual(rs.around_frames(10, 11, 10, 30.0), [10])

    def _scene(self, *strips):
        return SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=_Strips(strips), active_strip=None))

    def _apply(self, strip_list, analyses, pairs=(), looks_of=None):
        calls = []

        def frame_subject(scene, strip, kind, spot, auto_key=False, at=None):
            calls.append((strip.name, kind, round(spot[0], 2), auto_key))
            return "keyed at frame 3" if auto_key else ""
        looks = looks_of or {}
        with mock.patch.object(rs.reframe, "frame_subject", frame_subject, create=True),                 mock.patch.object(rs.reframe, "is_unframed", lambda strip: False, create=True),                 mock.patch.object(rs.reframe, "part_look", lambda scene, strip: looks.get(strip.name), create=True):
            out = rs.apply_frame(self._scene(*strip_list), analyses, False, pairs)
        return out, calls

    def test_a_plain_strip_is_framed_on_its_main_subject(self):
        (lines, changed), calls = self._apply([PartStrip("A")], {"A": SimpleNamespace(primary=[centred([0.6] * 3)], secondary=[])})
        self.assertEqual(lines, ["A: framed on the face"])
        self.assertEqual((changed, calls), (True, [("A", "face", 0.6, False)]))

    def test_nothing_found_leaves_it_and_asks_for_no_undo_step(self):
        (lines, changed), calls = self._apply([PartStrip("A")], {"A": SimpleNamespace(primary=[], secondary=[])})
        self.assertEqual(lines, ["A: no subject found near this frame: left as it was"])
        self.assertEqual((changed, calls), (False, []))

    def test_the_words_for_the_pointer_and_what_moves(self):
        pointer = centred([0.5] * 3, kind="pointer")
        moving = centred([0.5] * 3, kind="pip")
        for tr, word in ((pointer, "the pointer"), (moving, "what moves")):
            (lines, _c), _calls = self._apply([PartStrip("A")], {"A": SimpleNamespace(primary=[tr], secondary=[])})
            self.assertEqual(lines, ["A: framed on " + word])

    def test_both_parts_each_on_its_own_subject(self):
        top, bottom = PartStrip("A", "track_all", 0, "B"), PartStrip("B", "track_all", 1, "A")
        a = SimpleNamespace(primary=[centred([0.8] * 3)], secondary=[centred([0.2] * 3, kind="screen")])
        (lines, changed), calls = self._apply([top, bottom], {"A": a})
        self.assertEqual(calls, [("A", "face", 0.8, False), ("B", "screen", 0.2, False)])
        self.assertEqual(lines, ["A: top framed on the face; bottom framed on what moves"])
        self.assertTrue(changed)

    def test_the_other_part_is_left_when_there_is_no_second_subject(self):
        top, bottom = PartStrip("A", "split_half", 0, "B"), PartStrip("B", "split_half", 1, "A")
        a = SimpleNamespace(primary=[centred([0.8] * 3)], secondary=[])
        (lines, _c), calls = self._apply([top, bottom], {"A": a}, pairs=("A",))
        self.assertEqual(calls, [("A", "face", 0.8, False)])
        self.assertIn("bottom no subject found near this frame: left as it was", lines[0])

    def test_a_single_selected_part_is_framed_alone(self):
        top, bottom = PartStrip("A", "split_half", 0, "B"), PartStrip("B", "split_half", 1, "A")
        a = SimpleNamespace(primary=[centred([0.8] * 3)], secondary=[centred([0.2] * 3)])
        (lines, _c), calls = self._apply([top, bottom], {"A": a})
        self.assertEqual(calls, [("A", "face", 0.8, False)])
        self.assertEqual(lines, ["A: framed on the face"])

    def test_both_parts_selected_with_none_active_are_one_target_named_in_pairs(self):
        top, bottom = PartStrip("A", "split_half", 0, "B"), PartStrip("B", "split_half", 1, "A")
        pairs = []
        scene = self._scene(top, bottom)
        with mock.patch.object(ra, "_problem", lambda s: ""), mock.patch.object(rs.reframe, "is_unframed", lambda s: False, create=True):
            ok, _why = rs._frame_targets(scene, [top, bottom], pairs)
        self.assertEqual(([s.name for s in ok], pairs), (["A"], ["A"]))
        scene.sequence_editor.active_strip = bottom                        # one active: that one alone
        pairs = []
        with mock.patch.object(ra, "_problem", lambda s: ""), mock.patch.object(rs.reframe, "is_unframed", lambda s: False, create=True):
            ok, _why = rs._frame_targets(scene, [top, bottom], pairs)
        self.assertEqual(([s.name for s in ok], pairs), (["B"], []))

    def test_the_status_line_says_how_many_moments(self):
        a = PartStrip("A")
        self.assertEqual(len(rs.around_frames(1, 900, 450, 30.0)), 3)
        self.assertEqual(rs.FRAME_SPAN_S, 0.5)


class TestFrameSubjectEntry(unittest.TestCase):

    def test_the_entry_is_once_in_each_place_right_after_follow_subject(self):
        from tests.test_reframe_layouts import _import as imp
        entries = imp("wand.reframe_entries")
        for where in ("reframe", "panel"):
            ids = [e.id for e in entries.rows(where) if e is not entries.SEPARATOR]
            self.assertEqual(ids.count("frame_subject"), 1, where)
            self.assertEqual(ids[ids.index("frame_subject") - 1], "full_tracked", where)
        self.assertIn("bfacw.reframe_frame_subject", entries.OPERATORS)
        entry = next(e for e in entries.ENTRIES if e.id == "frame_subject")
        self.assertEqual((entry.label, entry.icon, entry.operator), ("Frame Subject", "reframe_frame_subject", "bfacw.reframe_frame_subject"))
        self.assertNotEqual(entry.icon, next(e for e in entries.ENTRIES if e.id == "full_tracked").icon)
        self.assertEqual(entry.group, "follow")
        self.assertTrue(entry.fallback and entry.fallback != next(e for e in entries.ENTRIES if e.id == "full_tracked").fallback)

    def test_the_operator_is_registered_with_a_tooltip_and_find_choice(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker" / "reframe.py").read_text(encoding="utf-8")
        self.assertIn('bl_idname = "bfacw.reframe_frame_subject"', src)
        self.assertIn("Find the subject near the current frame and frame it once; no keys", src)
        self.assertIn("BFACW_OT_reframe_frame_subject,", src)
        spec = (Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker" / "wand" / "spec.py").read_text(encoding="utf-8")
        self.assertIn('"bfacw.reframe_frame_subject"', spec)



# -- the fix round of #758 ----------------------------------------------------------------------------------------------

def _two(a, b, n_a, n_b, size=0.08, gap=90):
    """Two segments (a cut between them): *n_a* samples of a face at *a*, then *n_b* of one at *b*."""
    one = centred([a] * n_a, frames=[46 + gap * i for i in range(n_a)], size=size) if False else None
    first = sf.Track("face", tuple((46 + gap * i, sf.Box(a - size / 2, 0.15, a + size / 2, 0.25)) for i in range(n_a)), 1.0)
    start = 46 + gap * n_a
    second = sf.Track("face", tuple((start + gap * i, sf.Box(b - size / 2, 0.15, b + size / 2, 0.25)) for i in range(n_b)), 1.0)
    return [first, second]


def _part(tracks, mode="auto"):
    return sf.part_motion(tracks, 1080, 960, 1920, 1080, FPS, mode)[0]


class TestPerSegment(unittest.TestCase):
    """Each stretch between cuts is judged on its own; one framing only when all are still and agree (#758 review)."""

    def test_eighteen_at_one_place_and_the_last_two_elsewhere_are_keys(self):
        xs = [0.3] * 18 + [0.75] * 2
        m = _part([centred(xs, frames=[46 + 90 * i for i in range(20)])])
        self.assertEqual(m.kind, "keys")

    def test_the_first_two_elsewhere_are_keys(self):
        m = _part([centred([0.75] * 2 + [0.3] * 18, frames=[46 + 90 * i for i in range(20)])])
        self.assertEqual(m.kind, "keys")

    def test_a_walk_off_in_the_last_tenth_is_keys(self):
        xs = [0.3] * 18 + [0.5, 0.75]
        m = _part([centred(xs, frames=[46 + 90 * i for i in range(20)])])
        self.assertEqual(m.kind, "keys")
        self.assertGreaterEqual(m.key_count, 3)

    def test_an_unbalanced_cut_holds_each_side_and_jumps_at_the_cut(self):
        m = _part(_two(0.35, 0.65, 14, 6))
        self.assertEqual(m.kind, "keys")
        ks = [(f, p) for f, p in m.keys]
        jump = [(a, b) for a, b in zip(ks, ks[1:]) if abs(a[1][0] - b[1][0]) > 0.2]
        self.assertEqual(len(jump), 1)
        self.assertLessEqual(jump[0][1][0] - jump[0][0][0], 1)                 # two keys one frame apart: a hard cut, not a slide
        self.assertLessEqual(m.key_count, 6)

    def test_two_still_segments_in_one_place_are_framed_once(self):
        m = _part(_two(0.88, 0.88, 10, 10))
        self.assertEqual((m.kind, m.key_count), ("static", 0))

    def test_two_still_segments_in_two_places_are_keys_not_one_framing(self):
        m = _part(_two(0.3, 0.7, 10, 10))
        self.assertEqual(m.kind, "keys")

    def test_a_still_segment_next_to_a_moving_one_is_held_then_followed(self):
        still = _two(0.4, 0.4, 8, 1)[0]
        move = sf.Track("face", tuple((46 + 90 * 8 + 90 * i, sf.Box(0.3 + 0.4 * i / 9 - 0.04, 0.15, 0.3 + 0.4 * i / 9 + 0.04, 0.25))
                                      for i in range(10)), 1.0)
        m = _part([still, move])
        self.assertEqual(m.kind, "keys")
        self.assertEqual(m.keys[0][1][0], m.keys[1][1][0])                      # the still stretch: two equal keys

    def test_a_monotone_drift_over_half_the_static_tolerance_is_keys_not_static(self):
        view = 0.2468
        allowed = fmo.allowed_spread(0.08 / view)
        travel = 0.6 * allowed * view                                           # the end to end travel: over half the tolerance
        xs = [0.5 - travel / 2 + travel * i / 19 for i in range(20)]
        m = _part([centred(xs, frames=[46 + 90 * i for i in range(20)])])
        self.assertLess(m.spread[0], allowed)                                  # the 10th to 90th band alone would have said still
        self.assertEqual((m.kind, m.key_count), ("keys", 2))
        small = 0.3 * allowed * view
        xs = [0.5 - small / 2 + small * i / 19 for i in range(20)]
        self.assertEqual(_part([centred(xs, frames=[46 + 90 * i for i in range(20)])]).kind, "static")

    def test_the_full_found_range_must_keep_the_subject_in_the_frame(self):
        # a stray position inside the 10th to 90th band's blind spot: 1 of 20 far away is under the band but not inside the frame
        xs = [0.3] * 19 + [0.8]
        self.assertEqual(_part([centred(xs, frames=[46 + 90 * i for i in range(20)])]).kind, "keys")

    def test_a_noisy_walk_keeps_its_real_move_in_the_keys(self):
        # the tolerance grows with the wobble, so the noise is not followed, but the walk (0.6 of the picture) is
        rnd = random.Random(11)
        xs = [0.2 + 0.6 * i / 29 + rnd.gauss(0, 0.02) for i in range(30)]
        m = _part([centred(xs, frames=[46 + 60 * i for i in range(30)], size=0.08)], "follow")
        self.assertTrue(2 <= m.key_count <= 8, m.key_count)
        self.assertGreater(m.keys[-1][1][0] - m.keys[0][1][0], 0.3)

    def test_the_tolerance_is_capped_at_the_static_tolerance(self):
        seg = fmo.Segment(tuple((i * 10, (0.5 + (0.3 if i % 2 else -0.3),)) for i in range(20)), tuple((i * 10, (0.5 + (0.3 if i % 2 else -0.3),)) for i in range(20)))
        judged = fmo._judge(seg, (0.3,), (0.1 / 0.3,))
        self.assertLessEqual(max(judged.tolerance), fmo.allowed_spread(0.1 / 0.3) + 1e-12)


class TestPlainStripSegments(PlainCase):

    def _follow(self, tracks, mode="auto"):
        samples = rf.fmo.Samples(*sf.follow_samples(tracks, FPS))
        kinds = {}
        out = rf.apply_follow(self.scene, {"Shot": samples}, smooth=False, motion=mode, kinds=kinds)
        return out["Shot"], kinds.get("Shot")

    def _track(self, xs, start, step=24):
        return sf.Track("pip", tuple((start + step * i, sf.Box(x - 0.05, 0.3, x + 0.05, 0.5)) for i, x in enumerate(xs)), 1.0)

    def test_follow_keys_are_straight_lines(self):
        n, kind = self._follow([self._track([0.3 + 0.4 * i / 14 for i in range(15)], 1)])
        self.assertEqual(kind, "keys")
        kps = [kp for fc in self.scene.fcurves for kp in fc.keyframe_points]
        self.assertTrue(kps)
        self.assertEqual({kp.interpolation for kp in kps}, {"LINEAR"})

    def test_the_crop_centre_stays_within_the_tolerance_of_the_subject_at_every_frame(self):
        frames = [1 + 24 * i for i in range(30)]
        xs = [0.3 + 0.4 * i / 29 for i in range(30)]
        track = sf.Track("pip", tuple((f, sf.Box(x - 0.05, 0.3, x + 0.05, 0.5)) for f, x in zip(frames, xs)), 1.0)
        n, kind = self._follow([track])
        self.assertEqual((n, kind), (2, "keys"))
        sw, _sh = rf.source_size(self.strip)
        fw, _fh = rf.frame_size(self.scene)
        scale = rm.cover_scale(sw, 1080, fw, 1920) * rm.BLEED
        view = fw / (scale * sw)
        for f in range(frames[0], frames[-1] + 1):
            _goto(self.scene, self.strip, f)
            seen = rm.offset_to_subject(_framing_at(self.scene, self.strip, f)["Offset X"], sw, fw, scale)
            true = 0.3 + 0.4 * (f - 1) / (frames[-1] - 1)
            self.assertLessEqual(abs(seen - true) / view, fmo.KEY_TOLERANCE + 0.004, f)         # with Bezier keys this missed by 0.18

    def test_a_cut_inside_the_strip_gives_a_jump_and_a_still_stretch_each_side(self):
        a = self._track([0.3] * 8, 1)
        b = self._track([0.7] * 8, 1 + 24 * 8)
        n, kind = self._follow([a, b])
        self.assertEqual(kind, "keys")
        pts = _pts(self.scene, self.strip, "offset_x")
        steps = [(f0, f1) for (f0, v0), (f1, v1) in zip(pts, pts[1:]) if abs(v1 - v0) > 100]
        self.assertEqual(len(steps), 1)
        self.assertLessEqual(steps[0][1] - steps[0][0], 1)
        for f in range(1, 1 + 24 * 16):
            _goto(self.scene, self.strip, f)
            self.assertGreaterEqual(_slack(self.scene, self.strip, f), -1e-6, f)

    def test_one_place_in_two_segments_is_framed_once(self):
        n, kind = self._follow([self._track([0.62] * 8, 1), self._track([0.63] * 8, 1 + 24 * 8)])
        self.assertEqual((n, kind), (0, "static"))
        self.assertEqual(self.scene.fcurves, [])


class TestFrameSubjectFix(unittest.TestCase):

    def _analysis(self, frames, cuts, primary, secondary=None):
        secondary = secondary if secondary is not None else [None] * len(primary)
        return sf.Analysis(tuple(frames), tuple(cuts), tuple(primary), tuple(secondary), (), "single")

    def _tr(self, frames, x, kind="face"):
        return sf.Track(kind, tuple((f, sf.Box(x - 0.04, 0.2, x + 0.04, 0.3)) for f in frames), 1.0)

    def test_the_track_is_the_one_of_the_segment_that_holds_the_playhead(self):
        a = self._analysis([0, 10, 20, 30, 40, 50], [3], [self._tr([0, 10, 20], 0.2), self._tr([30, 40, 50], 0.8)])
        self.assertEqual(sf.subject_spot(sf.track_at(a, 11))[0], 0.2)
        self.assertEqual(sf.subject_spot(sf.track_at(a, 31))[0], 0.8)               # right after the cut: what is on screen now
        self.assertEqual(sf.subject_spot(sf.track_at(a, 99))[0], 0.8)

    def test_a_segment_without_the_subject_says_so(self):
        a = self._analysis([0, 10, 20, 30, 40, 50], [3], [self._tr([0, 10, 20], 0.2)])
        self.assertIsNone(sf.track_at(a, 45))
        self.assertIsNotNone(sf.track_at(a, 5))

    def test_a_cut_inside_the_window_frames_the_playheads_segment(self):
        a = self._analysis([970, 1000, 1030], [2], [self._tr([970, 1000], 0.2), self._tr([1030], 0.8)])
        strip = PartStrip("A")
        calls = []

        def frame_subject(scene, strip_, kind, spot, auto_key=False, at=None):
            calls.append((round(spot[0], 2), at))
            return ""
        scene = SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=_Strips([strip]), active_strip=None), name="V")
        with mock.patch.object(rs.reframe, "frame_subject", frame_subject, create=True), \
                mock.patch.object(rs.reframe, "is_unframed", lambda s: False, create=True), \
                mock.patch.object(rs, "shown", lambda s, sc: (1, 5000)):
            rs.apply_frame(scene, {"A": a}, False, (), 1000)
            rs.apply_frame(scene, {"A": a}, False, (), 1031)
        self.assertEqual(calls, [(0.2, 1000), (0.8, 1031)])

    def test_the_playhead_outside_the_strip_frames_and_keys_at_the_nearest_shown_frame(self):
        a = self._analysis([10, 20, 30], [], [self._tr([10, 20, 30], 0.5)])
        calls = []

        def frame_subject(scene, strip_, kind, spot, auto_key=False, at=None):
            calls.append(at)
            return ""
        scene = SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=_Strips([PartStrip("A")]), active_strip=None), name="V")
        with mock.patch.object(rs.reframe, "frame_subject", frame_subject, create=True), \
                mock.patch.object(rs.reframe, "is_unframed", lambda s: False, create=True), \
                mock.patch.object(rs, "shown", lambda s, sc: (100, 200)):
            rs.apply_frame(scene, {"A": a}, True, (), 5000)
            rs.apply_frame(scene, {"A": a}, True, (), 3)
        self.assertEqual(calls, [199, 100])

    def test_frame_subject_keys_at_the_frame_it_looked_at_and_gives_the_playhead_back(self):
        class Scene:
            frame_current = 5000
        scene = Scene()
        seen = []
        real = rf.apply_reframe
        with mock.patch.object(rf, "_layouts") as lay, mock.patch.object(rf, "_frame_plain",
                                                                           lambda *a, **k: seen.append(scene.frame_current)):
            lay.is_split_part.return_value = False
            rf.frame_subject(scene, object(), "face", (0.5, 0.3, 0.1, 0.1), True, 199)
        self.assertEqual((seen, scene.frame_current), ([199], 5000))
        self.assertIs(rf.apply_reframe, real)

    def test_both_parts_go_to_the_subject_nearer_to_what_each_shows(self):
        left, right = (0.2, 0.5, 0.0), (0.8, 0.5, 0.0)
        self.assertEqual(rs._assign([(0.2, 0.5), (0.8, 0.5)], [(0.2, 0.5), (0.8, 0.5)]), [0, 1])
        self.assertEqual(rs._assign([(0.8, 0.5), (0.2, 0.5)], [(0.2, 0.5), (0.8, 0.5)]), [1, 0])      # a Swap stays
        self.assertEqual(rs._assign([(0.8, 0.5), (0.2, 0.5)], [(0.8, 0.5), None]), [0, None])        # one subject: the part it is nearer to
        self.assertEqual(rs._assign([(0.8, 0.5), (0.2, 0.5)], [(0.2, 0.5), None]), [None, 0])
        self.assertEqual(rs._assign([None, None], [(0.2, 0.5), (0.8, 0.5)]), [0, 1])
        self.assertEqual(rs._assign([(0.5, 0.5), (0.5, 0.5)], [None, None]), [None, None])

    def test_a_swapped_split_keeps_the_main_subject_on_the_bottom(self):
        top, bottom = PartStrip("A", "track_all", 0, "B"), PartStrip("B", "track_all", 1, "A")
        a = SimpleNamespace(primary=[centred([0.2] * 3)], secondary=[centred([0.8] * 3, kind="screen")])
        _out, calls = TestFrameJob()._apply([top, bottom], {"A": a}, looks_of={"A": (0.8, 0.5), "B": (0.2, 0.5)})
        self.assertEqual(sorted(calls), [("A", "screen", 0.8, False), ("B", "face", 0.2, False)])

    def test_a_strip_never_framed_gets_its_centre_crop_only_with_a_subject(self):
        strip = PartStrip("A")
        added = []
        scene = SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=_Strips([strip]), active_strip=None), name="V")
        with mock.patch.object(rs.reframe, "frame_subject", lambda *a, **k: "", create=True), \
                mock.patch.object(rs.reframe, "is_unframed", lambda s: True, create=True), \
                mock.patch.object(rs.reframe, "frame_unframed", lambda sc, ss: added.append([s.name for s in ss]), create=True):
            lines, changed = rs.apply_frame(scene, {"A": SimpleNamespace(primary=[], secondary=[])}, False)
            self.assertEqual((lines, changed, added), (["A: no subject found near this frame: left as it was"], False, []))
            lines, changed = rs.apply_frame(scene, {"A": SimpleNamespace(primary=[centred([0.5] * 3)], secondary=[])}, False)
        self.assertEqual((changed, added), (True, [["A"]]))

    def test_strips_not_under_the_playhead_are_skipped_and_counted_and_the_status_line_says_how_many_moments(self):
        a, b = PartStrip("A"), PartStrip("B")
        b.left_handle, b.right_handle = 200, 300
        scene = SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=_Strips([a, b]), active_strip=None), name="V",
                                frame_current=50, render=SimpleNamespace(fps=30, fps_base=1.0))
        rs._RUN.clear()
        self.addCleanup(rs._RUN.clear)
        with mock.patch.object(rs, "_frame_targets", lambda sc, strips, pairs: ([a, b], [])), \
                mock.patch.object(rs, "_PROGRESS", mock.MagicMock()), \
                mock.patch.object(rs.tempfile, "mkdtemp", lambda **k: "tmp"), \
                mock.patch.object(rs.reframe_follow, "frame_asker", lambda follow: (None, ""), create=True):
            line = rs.start_frame(scene, [a, b], "screen", False)
        self.assertTrue(line.startswith("Frame Subject: sampling 3 moments of the video around the playhead"), line)
        self.assertIn("in 1 shot(s) (3 sampled moments)", line)
        self.assertEqual(rs._RUN["state"]["skipped"], ["1 strip is not under the playhead: left as it was"])
        self.assertEqual([n for n, _c in rs._RUN["pending"]["plans"]], ["A"])

    def test_the_messages_name_the_tool_that_ran(self):
        self.assertEqual(rs._words({"frame": 1}), ("Frame subject", "framed"))
        self.assertEqual(rs._words(None), ("Follow subject", "keyed"))
        a = PartStrip("A")
        scene = SimpleNamespace(sequence_editor=SimpleNamespace(strips_all=_Strips([a]), active_strip=None), name="V",
                                frame_current=50, render=SimpleNamespace(fps=30, fps_base=1.0))
        rs._RUN.clear()
        self.addCleanup(rs._RUN.clear)
        with mock.patch.object(rs, "_frame_targets", lambda sc, strips, pairs: ([], [])):
            with self.assertRaises(rs.reframe.ReframeError) as ctx:
                rs.start_frame(scene, [a], "screen", False)
        self.assertTrue(str(ctx.exception).startswith("Nothing to frame: "), str(ctx.exception))
        rs._RUN.update(pending={"x": 1})
        with self.assertRaises(rs.reframe.ReframeError) as ctx:
            rs.start_frame(scene, [a], "screen", False)
        self.assertEqual(str(ctx.exception), "Frame subject is already running.")

    def test_a_subject_that_fits_does_not_zoom_a_part_out(self):
        strips, top, _b, backend = _split("split_half")
        rf._layouts.nudge_inside(None, strips, ["clip"], backend, "ZOOM_IN", 0.5, False)
        zoom = rf._layouts.inside_of(None, top, backend)["zoom"]
        # a face box of 0.1 x 0.2 of the picture fits easily: no zoom out, whatever Follow Subject's composed margin would want
        said = TestFrameSubjectPart()._frame(strips, top, backend, (0.5, 0.5, 0.1, 0.2))
        self.assertEqual(said, "")
        self.assertEqual(rf._layouts.inside_of(None, top, backend)["zoom"], zoom)

    def test_a_keyed_framing_says_how_many_keys_stopped_at_the_edge(self):
        strips, top, _b, backend = _split("split_half")
        for frame, act in ((1, "RIGHT"), (60, "RIGHT")):
            backend.frame = frame
            rf._layouts.nudge_inside(None, strips, ["clip"], backend, act, 1.0, True)        # both keys at the right edge
        said = TestFrameSubjectPart()._frame(strips, top, backend, (0.9, 0.5, 0.05, 0.05))
        self.assertIn("2 keys stopped at the edge", said)


class TestAsker(unittest.TestCase):
    """Frame Subject asks a model only when it is already running here (reframe_follow.frame_asker)."""

    def _ask(self, mode, running, follow="auto", url=""):
        rfw = rf.reframe_follow
        pkg = rfw.__package__
        bpy = SimpleNamespace(context=SimpleNamespace(preferences=SimpleNamespace(
            addons={pkg: SimpleNamespace(preferences=SimpleNamespace(operating_mode=mode))})))
        llm = SimpleNamespace(get_config=lambda: SimpleNamespace(mode="local", remote_api_url=url, local_port=1234),
                              get_state=lambda: SimpleNamespace(is_running=running))
        with mock.patch.dict("sys.modules", {"bpy": bpy, pkg + ".llm_manager": llm}), \
                mock.patch.object(sys.modules[pkg], "llm_manager", llm, create=True), \
                mock.patch.object(rfw, "resolve_box_asker", lambda: "ASKER"), mock.patch.object(rfw, "BOX_STUB", None):
            return rfw.frame_asker(follow)

    def test_the_local_server_running_is_asked(self):
        self.assertEqual(self._ask("LOCAL_LLM", True), ("ASKER", ""))

    def test_no_model_running_looks_at_what_moves_and_says_so(self):
        self.assertEqual(self._ask("LOCAL_LLM", False), (None, "no model running: looked at what moves"))

    def test_a_remote_engine_is_never_asked_from_the_button(self):
        self.assertEqual(self._ask("REMOTE_API", True, url="https://x"), (None, "Follow Subject can ask the Remote model for faces"))

    def test_screen_only_never_asks_and_faces_only_with_nobody_to_ask_is_refused(self):
        self.assertEqual(self._ask("LOCAL_LLM", True, "screen"), (None, ""))
        with self.assertRaises(rf.reframe_follow.Unavailable):
            self._ask("LOCAL_LLM", False, "face")
        with self.assertRaises(rf.reframe_follow.Unavailable):
            self._ask("REMOTE_API", True, "face")


if __name__ == "__main__":
    unittest.main()
