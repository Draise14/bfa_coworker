# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Subject finding for Follow Subject (#592): activity, pointer, tracks, smoothing, layout choice.

The footage is generated: a small grey picture per moment with a facecam box, a typing area and a pointer
at known positions, so the boxes found can be checked against the truth.  No model, no bpy."""

import importlib
import sys
import types
import unittest
from pathlib import Path

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = "bfa_coworker"


def _import(name):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(_PKG + "." + name)


sf = _import("subject_find")
GW, GH = 64, 36
FPS = 24.0


def blank(level=0.2):
    return [[level] * GW for _ in range(GH)]


def paint(g, x0, y0, x1, y1, value):
    """A rectangle in picture fractions."""
    for y in range(int(y0 * GH), int(y1 * GH)):
        for x in range(int(x0 * GW), int(x1 * GW)):
            g[y][x] = value


def scene(t, pointer=None, typing=False, cam=None, shift=0.0):
    """One moment.  *pointer* (x, y) a 2 x 2 cell blob; *typing* flips the lines in the left area; *cam* a facecam
    box (x0, y0, x1, y1) whose picture changes with t; *shift* lifts the whole background (a cut)."""
    g = blank(0.2 + shift)
    if typing:
        paint(g, 0.10, 0.30, 0.50, 0.80, 0.2 + shift + (0.5 if t % 2 else 0.0))
    if cam:
        paint(g, *cam, 0.5 + shift + (0.3 if t % 2 else 0.0))
    if pointer:
        px, py = pointer
        paint(g, px, py, px + 2 / GW, py + 2 / GH, 0.98)
    return g


def pair(t, **kw):
    """The moment and the same a little later; a pointer moves 0.03 of the picture between the two."""
    later = dict(kw)
    if kw.get("pointer"):
        later["pointer"] = (kw["pointer"][0] + 0.03, kw["pointer"][1])
    return scene(2 * t, **kw), scene(2 * t + 1, **later)


def near(a, b, tol):
    return abs(a - b) <= tol


CAM = (0.74, 0.06, 0.96, 0.42)


class TestActivity(unittest.TestCase):

    def test_a_still_picture_has_no_subject(self):
        self.assertEqual(sf.find_activity(blank(), blank()), [])

    def test_the_pointer_is_found_where_it_moved(self):
        a = scene(0, pointer=(0.30, 0.50))
        b = scene(0, pointer=(0.33, 0.52))
        found = sf.find_activity(a, b)
        self.assertEqual([s.kind for s in found], ["pointer"])
        box = found[0].box
        self.assertTrue(near(box.cx, 0.32, 0.05) and near(box.cy, 0.52, 0.06), box)

    def test_a_changing_area_is_screen_and_its_box_matches(self):
        found = sf.find_activity(*pair(0, typing=True))
        self.assertEqual([s.kind for s in found], ["screen"])
        box = found[0].box
        for got, want in zip(box, (0.10, 0.30, 0.50, 0.80)):
            self.assertTrue(near(got, want, 0.04), box)

    def test_facecam_and_typing_area_stay_two_regions(self):
        found = sf.find_activity(*pair(0, typing=True, cam=CAM))
        self.assertEqual(len(found), 2)
        centres = sorted(round(s.box.cx, 1) for s in found)
        self.assertEqual(centres, [0.3, 0.8])

    def test_noise_below_the_threshold_is_ignored(self):
        a = blank()
        b = [[v + 0.03 for v in row] for row in a]
        self.assertEqual(sf.find_activity(a, b), [])

    def test_a_cut_is_a_whole_picture_change(self):
        self.assertTrue(sf.is_cut(scene(0), scene(0, shift=0.5)))
        self.assertFalse(sf.is_cut(*pair(0, typing=True)))


class TestFaces(unittest.TestCase):

    def test_a_face_replaces_the_facecam_region_around_it(self):
        activity = sf.find_activity(*pair(0, typing=True, cam=CAM))
        face = sf.Box(0.80, 0.10, 0.90, 0.30)
        got = sf.merge_faces(activity, [face])
        self.assertEqual(sorted(s.kind for s in got), ["face", "screen"])
        self.assertTrue(all(s.box.cx < 0.6 for s in got if s.kind == "screen"))

    def test_a_pointer_in_front_of_a_face_stays(self):
        face = sf.Box(0.4, 0.2, 0.6, 0.6)
        pointer = sf.Subject("pointer", sf.Box(0.7, 0.7, 0.75, 0.75))
        self.assertEqual(sorted(s.kind for s in sf.merge_faces([pointer], [face])), ["face", "pointer"])


def run(moments, fps=FPS, requested="auto", step=72):
    """Analyse *moments*: ``[(kwargs of scene, faces)]``, one every *step* frames."""
    samples = []
    for i, (kw, faces) in enumerate(moments):
        a, b = pair(i, **kw)
        samples.append(sf.Sample(i * step, a, b, tuple(faces)))
    return sf.analyse(samples, fps, requested)


def mid(track):
    return sf._median_box(track)  # pylint: disable=protected-access


class TestTracks(unittest.TestCase):

    def test_screen_recording_with_a_facecam_gives_a_split_without_a_model(self):
        truth_cam = CAM
        moments = [(dict(typing=True, cam=truth_cam), []) for _ in range(12)]
        out = run(moments)
        self.assertEqual(out.layout, "split")
        self.assertEqual(len(out.primary), 1)
        found = {round(mid(out.primary[0]).cx, 1), round(mid(out.secondary[0]).cx, 1)}
        self.assertEqual(found, {0.3, 0.8})
        # the camera box in the corner is the main subject (it goes on top), the rest of the screen second
        self.assertEqual((out.primary[0].kind, out.secondary[0].kind), ("pip", "screen"))
        self.assertEqual(round(mid(out.primary[0]).cx, 1), 0.8)

    def test_with_a_face_it_goes_on_top_and_the_screen_below(self):
        face = sf.Box(0.80, 0.10, 0.90, 0.30)
        moments = [(dict(typing=True, cam=CAM), [face]) for _ in range(12)]
        out = run(moments)
        self.assertEqual(out.layout, "split")
        self.assertEqual(out.primary[0].kind, "face")
        self.assertEqual(out.secondary[0].kind, "screen")
        self.assertTrue(near(mid(out.primary[0]).cx, 0.85, 0.01))

    def test_one_talker_off_centre_is_one_crop_that_stays_on_them(self):
        face = sf.Box(0.70, 0.2, 0.84, 0.5)
        out = run([({}, [face]) for _ in range(10)])
        self.assertEqual(out.layout, "single")
        samples = sf.track_samples(out.primary)
        keys = sf.rm.smooth_track(samples, FPS)
        self.assertTrue(all(near(x, 0.77, 0.01) for _f, x in keys), keys)

    def test_the_pointer_alone_is_followed(self):
        moments = [(dict(pointer=(0.2 + 0.05 * i, 0.4)), []) for i in range(10)]
        out = run(moments)
        self.assertEqual(out.layout, "single")
        self.assertEqual(out.primary[0].kind, "pointer")

    def test_nothing_found_falls_back_to_the_centre(self):
        out = run([({}, []) for _ in range(6)])
        self.assertEqual(out.layout, "centre")
        self.assertEqual(out.primary, ())

    def test_a_split_asked_for_without_two_subjects_stays_single(self):
        face = sf.Box(0.4, 0.2, 0.6, 0.6)
        out = run([({}, [face]) for _ in range(8)], requested="split")
        self.assertEqual(out.layout, "single")

    def test_single_asked_for_wins_over_two_subjects(self):
        out = run([(dict(typing=True, cam=CAM), []) for _ in range(12)], requested="single")
        self.assertEqual(out.layout, "single")

    def test_noise_subject_seen_once_is_dropped(self):
        face = sf.Box(0.4, 0.2, 0.6, 0.6)
        moments = [({}, [face]) for _ in range(10)]
        moments[4] = (dict(pointer=(0.8, 0.8)), [face])
        out = run(moments)
        self.assertEqual(out.layout, "single")
        self.assertIsNone(out.secondary[0])

    def test_two_subjects_close_together_are_not_apart(self):
        a, b = sf.Box(0.40, 0.2, 0.50, 0.5), sf.Box(0.52, 0.2, 0.62, 0.5)
        out = run([({}, [a, b]) for _ in range(8)])
        self.assertEqual(out.layout, "single")

    def test_two_faces_apart_make_a_split(self):
        a, b = sf.Box(0.10, 0.2, 0.25, 0.5), sf.Box(0.70, 0.2, 0.85, 0.5)
        out = run([({}, [a, b]) for _ in range(8)])
        self.assertEqual(out.layout, "split")

    def test_a_cut_starts_new_tracks(self):
        face_a, face_b = sf.Box(0.1, 0.2, 0.25, 0.5), sf.Box(0.7, 0.2, 0.85, 0.5)
        moments = [(dict(), [face_a]) for _ in range(5)] + [(dict(shift=0.5), [face_b]) for _ in range(5)]
        out = run(moments)
        self.assertEqual(out.cuts, (5,))
        self.assertEqual(len(out.primary), 2)
        self.assertTrue(near(mid(out.primary[0]).cx, 0.175, 0.01))
        self.assertTrue(near(mid(out.primary[1]).cx, 0.775, 0.01))


class TestLayoutHold(unittest.TestCase):

    def test_a_short_flicker_does_not_change_the_layout(self):
        labels = ["single"] * 6 + ["split"] + ["single"] * 6
        frames = [i * 24 for i in range(len(labels))]          # one sample a second
        runs = sf.hold_runs(labels, frames, FPS, 2.0)
        self.assertEqual(runs, [("single", 0, 12)])

    def test_a_long_split_holds(self):
        labels = ["single"] * 4 + ["split"] * 5 + ["single"] * 4
        frames = [i * 24 for i in range(len(labels))]
        runs = sf.hold_runs(labels, frames, FPS, 2.0)
        self.assertEqual([r[0] for r in runs], ["single", "split", "single"])

    def test_every_run_but_perhaps_the_last_lasts_the_minimum(self):
        labels = ["split", "single", "split", "single", "single", "split", "split", "split", "single"]
        frames = [i * 24 for i in range(len(labels))]
        runs = sf.hold_runs(labels, frames, FPS, 2.0)
        for lab, a, b in runs[:-1]:
            self.assertGreaterEqual((frames[b + 1] - frames[a]) / FPS, 2.0, (lab, a, b))

    def test_empty(self):
        self.assertEqual(sf.hold_runs([], [], FPS), [])

    def test_choose(self):
        runs = [("single", 0, 3), ("split", 4, 12)]
        self.assertEqual(sf.choose_layout("auto", runs, True), "split")
        self.assertEqual(sf.choose_layout("auto", runs, False), "single")
        self.assertEqual(sf.choose_layout("single", runs, True), "single")
        self.assertEqual(sf.choose_layout("split", runs, True), "split")
        self.assertEqual(sf.choose_layout("split", runs, False), "single")


class TestFraming(unittest.TestCase):

    def _track(self, xs, y=0.3, size=0.1, kind="face", step=24):
        pts = tuple((i * step, None if x is None else sf.Box(x - size / 2, y - size / 2, x + size / 2, y + size / 2))
                    for i, x in enumerate(xs))
        return sf.Track(kind, pts, 1.0)

    def test_u_follows_the_subject_and_v_is_from_the_bottom(self):
        keys, zoom = sf.part_framing([self._track([0.8] * 6)], 1080, 960, 1920, 1080, FPS)
        self.assertTrue(keys)
        self.assertTrue(all(near(u, 0.8, 1e-6) and near(v, 0.7, 1e-6) for _f, u, v in keys), keys)
        self.assertGreater(zoom, 1.0)

    def test_a_small_face_zooms_in_and_a_big_region_does_not(self):
        _k, face_zoom = sf.part_framing([self._track([0.5] * 4, size=0.08)], 1080, 960, 1920, 1080, FPS)
        _k, screen_zoom = sf.part_framing([self._track([0.5] * 4, size=0.8, kind="screen")], 1080, 960, 1920, 1080, FPS)
        self.assertGreater(face_zoom, 1.5)
        self.assertEqual(screen_zoom, 1.0)
        self.assertLessEqual(face_zoom, sf.ZOOM_MAX)

    def test_the_crop_does_not_jitter(self):
        wobble = [0.50, 0.52, 0.49, 0.51, 0.50, 0.53, 0.48, 0.50]
        keys, _z = sf.part_framing([self._track(wobble)], 1080, 960, 1920, 1080, FPS)
        us = {round(u, 3) for _f, u, _v in keys}
        self.assertEqual(len(us), 1, us)

    def test_it_never_pans_faster_than_the_limit(self):
        keys, _z = sf.part_framing([self._track([0.1, 0.9, 0.9, 0.9, 0.9], step=12)], 1080, 960, 1920, 1080, FPS)
        for (f0, u0, _a), (f1, u1, _b) in zip(keys, keys[1:]):
            self.assertLessEqual(abs(u1 - u0), 0.25 * (f1 - f0) / FPS + 1e-6)

    def test_a_cut_jumps_instead_of_sliding(self):
        a = self._track([0.2] * 5)
        b = sf.Track("face", tuple((f + 24 * 5, box) for f, box in self._track([0.8] * 5).points), 1.0)
        keys, _z = sf.part_framing([a, b], 1080, 960, 1920, 1080, FPS)
        mids = [(f, u) for f, u, _v in keys if 0.25 < u < 0.75]
        self.assertEqual(mids, [], keys)           # no key in between: the value jumps
        for (f0, u0, _a), (f1, u1, _b) in zip(keys, keys[1:]):
            if abs(u1 - u0) > 0.3:
                self.assertLessEqual(f1 - f0, 1)

    def test_nothing_gives_nothing(self):
        self.assertEqual(sf.part_framing([None], 1080, 960, 1920, 1080, FPS), ([], 1.0))

    def test_sample_plan_has_a_floor_and_a_cap(self):
        self.assertEqual(sf.sample_plan(24 * 5, FPS), sf.MIN_SAMPLES)
        self.assertEqual(sf.sample_plan(24 * 60, FPS), sf.PER_MINUTE)
        self.assertEqual(sf.sample_plan(24 * 3600, FPS), sf.MAX_SAMPLES)


# -- #732: a face camera on a real tutorial recording ------------------------------------------------------------

import subject_frames_732 as REAL    # noqa: E402  pylint: disable=wrong-import-position

SCREEN_ONLY = ("pip", "screen", "pointer")
FACES_ONLY = ("face", "person")
CAM_FACE = sf.Box(0.87, 0.06, 0.95, 0.24)          # a face inside the real camera (x 0.84 to 0.98, y 0.03 to 0.30)


def _grids(piece, window):
    x0, y0, x1, y1 = window
    out = []
    for moment in piece:
        a = [[0.5] * 96 for _ in range(54)]
        b = [row[:] for row in a]
        for dy, row in enumerate(moment):
            for dx, v in enumerate(row):
                b[y0 + dy][x0 + dx] = 0.5 + v / 100.0
        out.append((a, b))
    return out


def _real(piece, faces=(), low=None):
    """Recorded changes of the camera corner of *piece* (plus, with *low*, the recorded bottom right window) as samples: a flat
    picture, and the same a second later; *faces* is what a model would have found in every moment."""
    out = []
    low_grids = _grids(low, REAL.WINDOW_LOW) if low else None
    for i, (a, b) in enumerate(_grids(piece, REAL.WINDOW)):
        if low_grids:
            for y in range(34, 54):
                for x in range(76, 96):
                    b[y][x] = low_grids[i][1][y][x]
        out.append(sf.Sample(i * 72, a, a, tuple(faces), (), b))
    return out


def _without_slow(samples):
    return [s._replace(slow=None) for s in samples]


def _same(test, new, old):
    test.assertEqual((new.layout, new.cuts, new.runs, new.primary, new.secondary), (old.layout, old.cuts, old.runs, old.primary, old.secondary))


def _flat(faces=(), n=8, level=0.4):
    flat = [[level] * 96 for _ in range(54)]
    return [sf.Sample(i * 72, flat, flat, tuple(faces), (), flat) for i in range(n)]


class TestFaceCameraOnARealRecording(unittest.TestCase):
    """#732: the camera barely changes in an eighth of a second (0 to 6 of its cells over 0.08 on the real clip, median 0), so
    the finder also looks at a picture a second later.  Alone that is only a hint; a face the model found inside it splits."""

    def test_the_camera_is_seen_on_both_pieces_but_screen_only_frames_as_before(self):
        for piece in (REAL.PIECE_A, REAL.PIECE_B):
            samples = _real(piece)
            old = sf.analyse(_without_slow(samples), FPS, "auto", SCREEN_ONLY)
            self.assertEqual(old.layout, "centre")                       # what the hand pass saw: nothing found
            self.assertIsNone(old.camera)                                # nothing to say without the second picture
            new = sf.analyse(samples, FPS, "auto", SCREEN_ONLY)
            self.assertIsNotNone(new.camera)                             # the hint
            self.assertTrue(near(new.camera.cx, 0.9, 0.06) and near(new.camera.cy, 0.17, 0.1), new.camera)
            self.assertFalse(new.forced)
            _same(self, new, old)

    def test_the_slow_picture_never_changes_any_framing_without_a_confirming_face(self):
        faces_in = {"none": (), "elsewhere": (sf.Box(0.40, 0.2, 0.55, 0.6),)}
        for piece, low in ((REAL.PIECE_A, REAL.LOW_A), (REAL.PIECE_B, REAL.LOW_B), (REAL.PIECE_A, None), (REAL.PIECE_B, None)):
            for name, faces in faces_in.items():
                samples = _real(piece, faces, low)
                for requested in ("auto", "single", "split"):
                    for kinds in (SCREEN_ONLY, FACES_ONLY, None):
                        _same(self, sf.analyse(samples, FPS, requested, kinds),
                              sf.analyse(_without_slow(samples), FPS, requested, kinds))

    def test_a_tutorial_without_a_camera_but_with_a_busy_panel_is_never_split_by_it(self):
        # the recorded bottom right window (the Properties editor, the status bar) with a quiet top right: whatever is found
        # in it, Screen Only gives what it gave without the second picture, and nothing is split
        for piece in (REAL.LOW_A, REAL.LOW_B):
            samples = []
            for i, (a, b) in enumerate(_grids(piece, REAL.WINDOW_LOW)):
                samples.append(sf.Sample(i * 72, a, a, (), (), b))
            for kinds in (SCREEN_ONLY, None):
                new = sf.analyse(samples, FPS, "auto", kinds)
                _same(self, new, sf.analyse(_without_slow(samples), FPS, "auto", kinds))
                self.assertFalse(new.forced)

    def test_a_face_in_the_camera_puts_the_face_on_top_and_the_screen_stays_centred(self):
        for piece in (REAL.PIECE_A, REAL.PIECE_B):
            out = sf.analyse(_real(piece, (CAM_FACE,)), FPS, "auto")
            self.assertEqual(out.layout, "split")
            self.assertTrue(out.forced)
            self.assertEqual(out.primary[0].kind, "face")
            self.assertIsNone(out.secondary[0])                          # the recorded window holds no screen activity

    def test_a_face_over_four_percent_inside_the_camera_splits_too(self):
        big = sf.Box(0.82, 0.02, 0.99, 0.32)
        self.assertGreater(big.w * big.h, 0.04)
        out = sf.analyse(_real(REAL.PIECE_A, (big,)), FPS, "auto")
        self.assertEqual(out.layout, "split")
        self.assertTrue(out.forced)

    def test_the_screen_below_follows_its_activity_when_there_is(self):
        samples = []
        for s in _real(REAL.PIECE_A, (CAM_FACE,)):
            later = [row[:] for row in s.grid]
            for y in range(27, 38):                      # a changing area on the screen, left of the camera
                for x in range(19, 29):
                    later[y][x] += 0.4
            samples.append(s._replace(later=later))
        out = sf.analyse(samples, FPS, "auto")
        self.assertEqual(out.layout, "split")
        self.assertEqual((out.primary[0].kind, out.secondary[0].kind), ("face", "screen"))

    def test_faces_only_two_crops_and_one_crop_are_as_before_with_a_face_in_the_camera(self):
        samples = _real(REAL.PIECE_B, (CAM_FACE,))
        for requested, kinds in (("auto", FACES_ONLY), ("split", None), ("single", None), ("single", FACES_ONLY), ("split", FACES_ONLY)):
            new = sf.analyse(samples, FPS, requested, kinds)
            self.assertFalse(new.forced, (requested, kinds))
            _same(self, new, sf.analyse(_without_slow(samples), FPS, requested, kinds))

    def test_one_crop_on_a_face_camera_clip_keeps_the_old_choice(self):
        samples = _real(REAL.PIECE_A)
        new = sf.analyse(samples, FPS, "single", SCREEN_ONLY)
        old = sf.analyse(_without_slow(samples), FPS, "single", SCREEN_ONLY)
        self.assertEqual(new.primary, old.primary)
        self.assertNotIn("pip", [t.kind for t in new.primary])

    def test_an_interview_framed_on_a_third_stays_one_crop_in_every_choice(self):
        for face in (sf.Box(0.72, 0.12, 0.84, 0.42), sf.Box(0.16, 0.12, 0.28, 0.42)):
            for samples in (_flat((face,)), _real(REAL.PIECE_A, (face,))):
                for requested, kinds in (("auto", None), ("auto", FACES_ONLY), ("split", None), ("single", None)):
                    out = sf.analyse(samples, FPS, requested, kinds)
                    self.assertEqual(out.layout, "single", (face, requested, kinds))
                    self.assertFalse(out.forced)

    def test_a_cut_from_a_face_camera_recording_to_a_talking_head_ends_the_camera(self):
        head = sf.Box(0.40, 0.10, 0.60, 0.55)
        first = _real(REAL.PIECE_A, (CAM_FACE,))
        second = [s._replace(frame=(8 + i) * 72) for i, s in enumerate(_flat((head,), 8, 0.9))]
        out = sf.analyse(first + second, FPS, "auto")
        self.assertEqual(out.cuts, (8,))
        self.assertEqual(out.runs, (("split", 0, 7), ("single", 8, 15)))
        self.assertTrue(near(mid(out.primary[1]).cx, 0.5, 0.01))
        self.assertIsNone(out.secondary[1])

    def test_a_clip_where_nothing_moves_still_finds_no_subject(self):
        samples = _flat((), 10)
        out = sf.analyse(samples, FPS, "auto")
        self.assertEqual(out.layout, "centre")
        self.assertEqual(out.primary, ())
        self.assertIsNone(sf.find_camera(samples))

    def test_a_small_corner_change_seen_in_two_of_eight_moments_is_not_a_camera(self):
        samples = _real(REAL.PIECE_A)
        quiet = [s._replace(slow=s.grid) for s in samples]
        quiet[0], quiet[1] = samples[0], samples[1]
        self.assertIsNone(sf.find_camera(quiet))

    def test_a_long_thin_strip_of_changes_is_not_a_camera(self):
        samples = []
        for i in range(8):
            a = [[0.4] * 96 for _ in range(54)]
            b = [row[:] for row in a]
            for x in range(70, 96):                       # a menu bar in the top right corner
                b[2][x] = b[3][x] = 0.6
            samples.append(sf.Sample(i * 72, a, a, (), (), b))
        self.assertIsNone(sf.find_camera(samples))

    def test_a_changing_area_off_the_corner_is_not_a_camera(self):
        samples = []
        for i in range(8):
            a = [[0.4] * 96 for _ in range(54)]
            b = [row[:] for row in a]
            for y in range(20, 30):
                for x in range(60, 70):
                    b[y][x] = 0.7
            samples.append(sf.Sample(i * 72, a, a, (), (), b))
        self.assertIsNone(sf.find_camera(samples))

    def test_faces_only_leaves_out_the_camera_box(self):
        out = sf.analyse(_real(REAL.PIECE_A), FPS, "auto", FACES_ONLY)
        self.assertEqual(out.layout, "centre")


if __name__ == "__main__":
    unittest.main()
