# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #694 (a short and the wands act on what the scene shows), no Blender:

1. Make Short trims the short's strips to the pick plus a handle (``short_plan.trim_plan`` and ``highlight_short._trim``);
   the long edit's strips are not touched.
2. The wands work only on what the scene shows: Follow Subject's samples, Remove Silences / Level Voice's reading,
   the speech the scene reader hands to Make Chapters and Highlights, Auto Captions.
3. Picks belong to the edit they were found in: a copy of the scene shows none, says where they live, and a pick that
   does not fit the scene's range is not offered.

Run with::

    python -m unittest tests.test_short_trims_694 -v
"""

__all__ = ()

import importlib
import sys
import types
import unittest
from types import SimpleNamespace
from unittest import mock

import test_captions as TC
import test_highlight_picks_614 as HPT
import test_reframe_subjects_592 as RS
import test_short_615 as T615
import test_wand_remove_silences as W
from test_reframe_copy_saved import _Action, _Scene as _CopyScene
from test_sequencer_ui import _reframe

SP = W._import("short_plan")
RM = W._import("reframe_math")
FPS = 24.0


class TestTrimPlan(unittest.TestCase):

    def test_the_handle_is_two_seconds_of_frames(self):
        self.assertEqual(SP.HANDLE_SECONDS, 2.0)
        self.assertEqual(SP.handle_frames(24.0), 48)
        self.assertEqual(SP.handle_frames(29.97), 60)
        self.assertEqual(SP.handle_frames(0), 48)

    def test_outside_goes_the_ends_are_cut_inside_stays(self):
        rows = [("far before", 1, 1000), ("long", 1, 100000), ("inside", 5000, 5100), ("late", 9000, 20000),
                ("far after", 50000, 60000), ("touching", 100, 4952)]
        got = {name: (a, l, r) for name, a, l, r in SP.trim_plan(rows, 5000, 5400, 48)}
        # kept range: 4952 .. 5449 (end exclusive)
        self.assertEqual(got["far before"][0], "remove")
        self.assertEqual(got["far after"][0], "remove")
        self.assertEqual(got["late"][0], "remove")
        self.assertEqual(got["touching"][0], "remove")          # ends exactly where the kept range starts
        self.assertEqual(got["inside"], ("keep", 5000, 5100))
        self.assertEqual(got["long"], ("trim", 4952, 5449))

    def test_a_strip_crossing_one_border_is_cut_at_that_border_only(self):
        got = SP.trim_plan([("a", 4000, 5100), ("b", 5300, 7000)], 5000, 5400, 48)
        self.assertEqual(got[0], ("a", "trim", 4952, 5100))
        self.assertEqual(got[1], ("b", "trim", 5300, 5449))


class _Strip(SimpleNamespace):
    pass


class _Strips(list):
    def remove(self, strip):
        for i, s in enumerate(self):
            if s is strip:
                del self[i]
                return
        raise ValueError(strip)


def _strip(name, left, right, kind="MOVIE"):
    return _Strip(name=name, type=kind, left_handle=left, right_handle=right, mute=False, channel=1)


class _Short:
    def __init__(self, strips):
        self.render = SimpleNamespace(fps=24, fps_base=1.0)
        self.sequence_editor = SimpleNamespace(strips=_Strips(strips))


class TestTrimInTheShort(unittest.TestCase):

    def _hs(self):
        removed = []
        pkg, stubs = T615.TestBuildFailureRemovesTheCopy._module([])
        stubs[pkg + ".wand.prefetch"] = SimpleNamespace(remove_strips=lambda strips, doomed: [
            strips.remove(s) for s in list(doomed)] and len(list(doomed)) or 0)
        stubs[pkg + ".wand"].prefetch = stubs[pkg + ".wand.prefetch"]
        return pkg, stubs, removed

    def test_the_strips_are_cut_to_the_pick_and_two_seconds_each_side(self):
        pkg, stubs, _ = self._hs()
        with mock.patch.dict(sys.modules, stubs):
            sys.modules.pop(pkg + ".highlight_short", None)
            hs = importlib.import_module(pkg + ".highlight_short")
            movie, sound = _strip("m", 1, 160000), _strip("s", 1, 160000, "SOUND")
            early, late = _strip("early", 1, 900), _strip("late", 170000, 175000)
            short = _Short([movie, sound, early, late])
            line = hs._trim(short, 64430, 65825)          # pylint: disable=protected-access
            names = [s.name for s in short.sequence_editor.strips]
            self.assertEqual(names, ["m", "s"])
            self.assertEqual((movie.left_handle, movie.right_handle), (64430 - 48, 65825 + 1 + 48))
            self.assertEqual((sound.left_handle, sound.right_handle), (64430 - 48, 65825 + 1 + 48))
            self.assertIn("Trim: done", line)
            self.assertIn("2 strips kept (2 cut at the ends), 2 outside removed", line)
            self.assertIn("handles of 2 s", line)
            sys.modules.pop(pkg + ".highlight_short", None)

    def test_a_strip_inside_the_handles_is_left_as_it_is(self):
        pkg, stubs, _ = self._hs()
        with mock.patch.dict(sys.modules, stubs):
            sys.modules.pop(pkg + ".highlight_short", None)
            hs = importlib.import_module(pkg + ".highlight_short")
            piece = _strip("p", 1000, 1200)
            short = _Short([piece])
            hs._trim(short, 1000, 1199)                    # pylint: disable=protected-access
            self.assertEqual((piece.left_handle, piece.right_handle), (1000, 1200))
            sys.modules.pop(pkg + ".highlight_short", None)

    def test_the_trim_runs_first_and_the_range_keeps_its_place(self):
        """build(): the trim comes before Remove Silences / Captions / Hook, and the short is not moved to frame 1."""
        pkg, stubs, _ = self._hs()
        order = []
        with mock.patch.dict(sys.modules, stubs):
            sys.modules.pop(pkg + ".highlight_short", None)
            hs = importlib.import_module(pkg + ".highlight_short")
            sound = SimpleNamespace(type="SOUND", mute=False, right_handle=300, left_handle=1, name="talk", channel=1)
            scene = T615._FakeScene(sound)
            scene.frame_end = 3000
            with mock.patch.object(hs, "_fps", lambda s: 24.0), \
                    mock.patch.object(hs, "_trim", lambda s, a, b: order.append(("trim", a, b)) or "Trim: done"), \
                    mock.patch.object(hs, "_hook", lambda s, p, a, b: order.append(("hook", a, b)) or "Hook Title: done"), \
                    mock.patch.object(hs, "output_preset", lambda s, n: "Output: done"):
                got = hs.build(scene, {"start": 1000, "end": 1500, "title": "T", "hook": "h"}, {"hook": True})
            self.assertEqual([o[0] for o in order], ["trim", "hook"])
            self.assertEqual(order[0][1:], (got["first"], got["last"]))
            self.assertGreater(got["first"], 900)                 # not moved to frame 1
            self.assertEqual(got["lines"][1], "Trim: done")
            self.assertEqual((got["scene"].frame_start, got["scene"].frame_end), (got["first"], got["last"]))
            sys.modules.pop(pkg + ".highlight_short", None)

    def test_the_long_edits_strips_are_not_touched_by_the_trim_of_the_copy(self):
        """The trim works on the copy's own strips: a fake copy with its own strips, the long edit's stay."""
        pkg, stubs, _ = self._hs()
        with mock.patch.dict(sys.modules, stubs):
            sys.modules.pop(pkg + ".highlight_short", None)
            hs = importlib.import_module(pkg + ".highlight_short")
            long_strip = _strip("m", 1, 160000)
            long_ed = SimpleNamespace(meta_stack=[], strips=_Strips([long_strip]))
            scene = T615._FakeScene(None)
            scene.sequence_editor = long_ed
            scene.frame_end = 160000
            copy = _Short([_strip("m", 1, 160000)])
            stubs[pkg + ".reframe"].copy_scene = lambda sc, name, tags: copy
            copy.name, copy.props, copy.timeline_markers = "Short 01: T", {}, []
            copy.__class__.__contains__ = lambda self, key: False
            copy.frame_start = copy.frame_end = copy.frame_current = 0
            copy.use_preview_range = True
            with mock.patch.object(hs, "_fps", lambda s: 24.0), \
                    mock.patch.object(hs, "output_preset", lambda s, n: "Output: done"):
                got = hs.build(scene, {"start": 5000, "end": 5400, "title": "T"}, {})
            self.assertEqual((long_strip.left_handle, long_strip.right_handle), (1, 160000))
            self.assertEqual(len(long_ed.strips), 1)
            kept = copy.sequence_editor.strips[0]
            self.assertLess(kept.right_handle - kept.left_handle, 1000)
            self.assertIn("Trim: done", got["lines"][1])
            sys.modules.pop(pkg + ".highlight_short", None)


class TestShownSpan(unittest.TestCase):

    def test_the_visible_range_is_cut_to_the_scene(self):
        self.assertEqual(RM.shown_span(1, 100000, 5000, 5399), (5000, 5400))
        lo, hi = RM.shown_span(6000, 7000, 5000, 5399)             # after the scene's end: empty
        self.assertLessEqual(hi, lo)
        lo, hi = RM.shown_span(1, 100, 5000, 5399)                 # before its start: empty
        self.assertLessEqual(hi, lo)
        self.assertEqual(RM.shown_span(4000, 5100, 5000, 5399), (5000, 5100))
        self.assertEqual(RM.shown_span(10, 20, None, None), (10, 20))


class TestFollowSubjectSamplesWhatTheSceneShows(unittest.TestCase):

    @staticmethod
    def _scene(first, last):
        return SimpleNamespace(frame_start=first, frame_end=last, render=SimpleNamespace(fps=24, fps_base=1.0))

    def test_the_samples_stay_inside_the_scene_range_and_the_strips_visible_range(self):
        got = {}
        _REF = RS._REFRAME
        _REF.render_samples = lambda strip, wanted, outdir: got.setdefault("wanted", list(wanted)) and [(f, "p%d" % f) for f in wanted]
        strip = SimpleNamespace(name="m", left_handle=1, right_handle=160000)
        with mock.patch.object(RS.rs, "_grid", lambda path: [[0.0]]):
            job = RS.rs._moments(strip, self._scene(5000, 5399), "out", 8)       # pylint: disable=protected-access
        frames = [m[0] for m in job.moments]
        self.assertEqual(len(frames), 8)
        self.assertTrue(all(5000 <= f < 5400 for f in frames), frames)
        self.assertTrue(all(5000 <= f < 5400 for f in got["wanted"]), got["wanted"])

    def test_the_plan_counts_only_the_shown_length(self):
        strip = SimpleNamespace(name="m", left_handle=1, right_handle=160000)
        short = RS.rs._plan(strip, self._scene(5000, 5399))        # pylint: disable=protected-access
        whole = RS.rs._plan(strip, self._scene(1, 160000))         # pylint: disable=protected-access
        self.assertLess(short, whole)

    def test_a_strip_outside_the_range_has_nothing_shown(self):
        strip = SimpleNamespace(name="m", left_handle=100000, right_handle=160000)
        a, b = RS.rs.shown(strip, self._scene(5000, 5399))
        self.assertLessEqual(b, a)
        self.assertEqual(RS.rs._plan(strip, self._scene(5000, 5399)), RS.rs.sf.MIN_SAMPLES)     # pylint: disable=protected-access


class TestSilencesAndLevelReadOnlyWhatTheSceneShows(unittest.TestCase):

    def setUp(self):
        self.seq = W._load_sequencer(W._fake_bpy(False))
        self.sound = SimpleNamespace(name="talk", sound=SimpleNamespace(), sound_offset=0.0, left_handle=1,
                                     right_handle=160000, content_start=1.0, type="SOUND", select=True)

    def _jobs(self, first, last):
        scene = SimpleNamespace(frame_start=first, frame_end=last, render=SimpleNamespace(fps=24, fps_base=1.0))
        with mock.patch.multiple(self.seq, _source=lambda snd: (("k",), object()), _retimed=lambda *a: False):
            return self.seq._read_jobs(scene, [self.sound])          # pylint: disable=protected-access

    def test_only_the_shown_seconds_of_the_sound_are_read(self):
        plans = self._jobs(5000, 5399)[0]
        self.assertEqual(len(plans), 1)
        t0, t1 = plans[0][3], plans[0][4]
        self.assertAlmostEqual(t0, (5000 - 1.0) / 24.0, places=3)
        self.assertAlmostEqual(t1, (5400 - 1.0) / 24.0, places=3)
        self.assertLess(t1 - t0, 20.0)                                 # not the 2 hours

    def test_the_whole_strip_when_the_scene_shows_it_all(self):
        plans = self._jobs(1, 160000)[0]
        self.assertAlmostEqual(plans[0][4] - plans[0][3], (160000 - 1) / 24.0, places=3)

    def test_a_sound_the_scene_does_not_show_is_not_read(self):
        self.sound.left_handle, self.sound.right_handle = 100000, 160000
        self.assertEqual(self._jobs(5000, 5399)[0], [])

    def test_a_scene_without_a_range_reads_the_whole_strip(self):
        scene = SimpleNamespace(render=SimpleNamespace(fps=24, fps_base=1.0))
        self.assertEqual(self.seq._shown(scene, self.sound), (1, 160000))        # pylint: disable=protected-access


class TestTheSceneReaderHandsOverOnlyWhatTheSceneShows(unittest.TestCase):

    def test_pieces_are_cut_to_the_scene_range_and_outside_ones_dropped(self):
        sro = W._import("scene_reader_ops")
        scene = SimpleNamespace(frame_start=5000, frame_end=5399)
        piece = {"name": "m", "left": 1, "right": 160000, "content_start": 1.0}
        got = sro._clip_piece(piece, scene)           # pylint: disable=protected-access
        self.assertEqual((got["left"], got["right"], got["content_start"]), (5000, 5400, 1.0))
        self.assertEqual(piece["left"], 1)
        self.assertIsNone(sro._clip_piece(dict(piece, left=6000, right=7000), scene))     # pylint: disable=protected-access
        self.assertEqual(sro._clip_piece(piece, SimpleNamespace())["right"], 160000)     # pylint: disable=protected-access


class TestAutoCaptionsInAnyScene(TC._OpsCase):

    def test_captions_without_a_range_keep_to_the_scene_range(self):
        clip = TC._clip(self.scene)                                    # 1..3001, the whole talk
        self.scene.frame_end = 1 + 10 * 24 - 1                         # the scene shows the first 10 s only
        self.ops.add_captions(self.scene, [clip], "CLEAN", None, self.transcript)
        lines = self.lines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(s.right_handle <= 1 + 10 * 24 for s in lines))
        self.assertEqual(clip.right_handle, 3001)

    def test_a_strip_the_scene_does_not_show_is_not_captioned(self):
        clip = TC._clip(self.scene, left=2000, right=3001)
        self.scene.frame_end = 500
        with self.assertRaises(self.ops.CaptionsError):
            self.ops.add_captions(self.scene, [clip], "CLEAN", None, self.transcript)
        self.assertEqual(self.lines(), [])


class TestPicksBelongToTheirEdit(unittest.TestCase):

    def setUp(self):
        self.bpy = HPT._fake_bpy()
        self.ops = HPT._load_ops(self.bpy)
        self.long = HPT._Scene("Long")
        self.bpy.data.scenes["Long"] = self.long
        sents = HPT.sentences_of(HPT.one_file(HPT.R.piece("A")))
        store = HPT.store_with(sents, (3, 4), (6, 7))
        self.ops.save(self.long, store)
        self.ids = [p["id"] for p in store["picks"]]

    def _copy(self, name="Long.001"):
        copy = HPT._Scene(name)
        copy.update(self.long)               # Blender's own copy carries the custom property
        self.bpy.data.scenes[name] = copy
        return copy

    def test_the_owner_keeps_its_picks_and_the_store_names_it(self):
        self.assertEqual([p["id"] for p in self.ops.load(self.long)["picks"]], self.ids)
        self.assertEqual(self.ops.load(self.long)["scene"], "Long")

    def test_a_copy_shows_no_picks_and_says_where_they_live(self):
        store = self.ops.load(self._copy())
        self.assertEqual(store["picks"], [])
        self.assertEqual(store["elsewhere"], "Long")
        self.assertIn("Picks live in the scene \u201cLong\u201d", self.ops.elsewhere_text("Long"))

    def test_check_in_a_copy_refuses_with_the_place_and_changes_nothing(self):
        copy = self._copy()
        before = copy[HPT.HP.PROP]
        counts, why = self.ops.check(copy)
        self.assertIsNone(counts)
        self.assertIn("Picks live in the scene", why)
        self.assertEqual(copy[HPT.HP.PROP], before)

    def test_picks_found_in_the_copy_are_the_copys_own(self):
        copy = self._copy()
        store = self.ops.load(copy)
        store["picks"] = self.ops.load(self.long)["picks"][:1]
        store.pop("elsewhere")
        self.ops.save(copy, store)
        self.assertEqual(len(self.ops.load(copy)["picks"]), 1)
        self.assertEqual(len(self.ops.load(self.long)["picks"]), 2)

    def test_a_renamed_owner_does_not_hide_its_picks(self):
        self.long.name = "Main"
        del self.bpy.data.scenes["Long"]
        self.bpy.data.scenes["Main"] = self.long
        self.assertEqual([p["id"] for p in self.ops.load(self.long)["picks"]], self.ids)

    def test_a_store_from_before_the_owner_was_recorded_is_the_scenes_own(self):
        old = HPT._Scene("Old")
        self.bpy.data.scenes["Old"] = old
        raw = HPT.HP.dumps(HPT.store_with(HPT.sentences_of(HPT.one_file(HPT.R.piece("A"))), (3, 4)))
        import json
        data = json.loads(raw)
        data.pop("scene", None)
        old[HPT.HP.PROP] = json.dumps(data)
        self.assertEqual(len(self.ops.load(old)["picks"]), 1)

    def test_a_pick_outside_the_scenes_range_is_not_offered(self):
        pick = self.ops.load(self.long)["picks"][0]
        self.assertEqual(self.ops.fits_problem(pick, self.long), "")
        short = HPT._Scene("Short")
        short.frame_start, short.frame_end = 99000, 99100
        self.assertIn("scene's range", self.ops.fits_problem(pick, short))

    def test_preview_and_make_short_refuse_a_pick_outside_the_range(self):
        scene = self.long
        reader_sents = HPT.sentences_of(HPT.one_file(HPT.R.piece("A")))
        self.ops.scene_reader_ops.read = lambda s, context=None: {"sentences": reader_sents, "report": {"messages": []},
                                                                  "windows": []}
        scene.frame_end = 2          # the pick is no longer inside the range
        ctx = SimpleNamespace(sequencer_scene=scene, scene=scene, workspace=None, space_data=None, region=None,
                              window_manager=None)
        op = self.ops.BFACW_OT_highlights_preview()
        op.pick = self.ids[0]
        op.reports = []
        op.report = lambda level, text: op.reports.append((sorted(level)[0], text))
        self.assertEqual(op.execute(ctx), {'CANCELLED'})
        self.assertTrue(any("scene's range" in t for _l, t in op.reports), op.reports)


class _PropScene(dict):
    """A scene that has custom properties (a dict) and markers; ``copy()`` carries them like Blender's."""

    def __init__(self, name):
        super().__init__()
        self.name, self.animation_data, self.use_extra_user = name, None, False
        self.timeline_markers = HPT._Markers()

    def copy(self):
        twin = _PropScene(self.name + ".001")
        twin.update(self)
        for m in self.timeline_markers:
            twin.timeline_markers.new(m.name, m.frame)
        return twin


class TestACopyDropsThePicks(unittest.TestCase):

    def test_copy_scene_has_no_picks_and_no_markers_of_theirs(self):
        rf = _reframe()
        scene = _PropScene("Long")
        hp = importlib.import_module(rf.__package__ + ".highlight_picks")
        store = hp.empty()
        store["markers"] = ["HL1 start", "HL1 end"]
        scene[hp.PROP] = hp.dumps(store)
        for name in ("HL1 start", "HL1 end", "Mine"):
            scene.timeline_markers.new(name, 5)
        copy = rf.copy_scene(scene, "Long Vertical", {"x": 1})
        self.assertNotIn(hp.PROP, copy)
        self.assertEqual(copy.get("x"), 1)
        self.assertEqual([m.name for m in copy.timeline_markers], ["Mine"])
        self.assertIn(hp.PROP, scene)                                    # the long edit keeps its picks


if __name__ == "__main__":
    unittest.main()
