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


class _Sc(SimpleNamespace):
    """A scene stand-in with custom properties (``get``): ``short=True`` carries Make Short's tag."""

    def __init__(self, first=1, last=250, short=False, **kw):
        super().__init__(frame_start=first, frame_end=last, render=SimpleNamespace(fps=24, fps_base=1.0), **kw)
        self._props = {SP.TAG_FROM: "Long"} if short else {}

    def get(self, key, default=None):
        return self._props.get(key, default)


class TestToolRange(unittest.TestCase):

    def test_only_a_short_has_a_range_the_tools_keep_to(self):
        self.assertEqual(SP.tool_range(_Sc(5000, 5399, short=True)), (5000, 5399))
        self.assertIsNone(SP.tool_range(_Sc(1, 250)))                       # End frame still Blender's 250
        self.assertIsNone(SP.tool_range(SimpleNamespace()))
        self.assertIsNone(SP.tool_range(SimpleNamespace(get=lambda k, d=None: None, frame_start=1, frame_end=2)))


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
    """Like Blender's: ``remove`` also removes the effects whose input goes, and a removed strip is gone for good
    (removing its Python object again raises)."""

    def remove(self, strip):
        if not any(s is strip for s in self):
            raise RuntimeError("Error: Strip '{:s}' not in scene".format(strip.name))
        self[:] = [s for s in self if s is not strip]
        for effect in [s for s in self if getattr(s, "inputs", ()) and any(i is strip for i in s.inputs)]:
            self.remove(effect)

    def get(self, name, default=None):
        return next((s for s in self if s.name == name), default)


def _strip(name, left, right, kind="MOVIE", inputs=()):
    return _Strip(name=name, type=kind, left_handle=left, right_handle=right, mute=False, channel=1, inputs=tuple(inputs))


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

    def test_effects_whose_inputs_go_are_not_removed_twice_and_are_counted(self):
        pkg, stubs, _ = self._hs()
        stubs[pkg + ".wand.prefetch"] = SimpleNamespace(remove_strips=lambda strips, doomed: [strips.remove(s) for s in doomed])
        stubs[pkg + ".wand"].prefetch = stubs[pkg + ".wand.prefetch"]
        dropped = []
        stubs[pkg + ".captions_ops"] = SimpleNamespace(_drop_fcurves=lambda scene, names: dropped.append(list(names)))
        with mock.patch.dict(sys.modules, stubs):
            sys.modules.pop(pkg + ".highlight_short", None)
            hs = importlib.import_module(pkg + ".highlight_short")
            a, b = _strip("a", 1000, 1500), _strip("b", 1400, 2000)
            outside_cross = _strip("Cross", 1400, 1500, "CROSS", [a, b])           # between two strips far before
            e, f = _strip("e", 60000, 70000), _strip("f", 60000, 70000, "SOUND")
            across = _strip("Cross.001", 65500, 66500, "CROSS", [e, f])             # across the pick's right border
            mid = _strip("mid", 64000, 66000)
            short = _Short([a, b, outside_cross, e, f, across, mid])
            line = hs._trim(short, 64430, 65825)       # pylint: disable=protected-access
            names = {s.name for s in short.sequence_editor.strips}
            self.assertEqual(names, {"e", "f", "Cross.001", "mid"})     # no error; the outside effect went with its inputs
            self.assertEqual((e.left_handle, e.right_handle), (64430 - 48, 65825 + 1 + 48))
            self.assertEqual((across.left_handle, across.right_handle), (65500, 65825 + 1 + 48))       # kept and cut
            self.assertIn("3 outside removed", line)         # a, b and the Cross that Blender took with them
            self.assertIn("Trim: done", line)
            self.assertTrue(dropped and "Cross" in dropped[0] and "a" in dropped[0])      # the leftover animation goes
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
    def _scene(first, last, short=True):
        return _Sc(first, last, short=short)

    def test_the_samples_stay_inside_the_scene_range_and_the_strips_visible_range(self):
        got = {}
        _REF = RS._REFRAME
        _REF.iter_render_samples = lambda strip, wanted, outdir: iter(got.setdefault("wanted", list(wanted)) and [(f, "p%d" % f) for f in wanted])
        strip = SimpleNamespace(name="m", left_handle=1, right_handle=160000)
        with mock.patch.object(RS.rs, "_grid", lambda path: [[0.0]]):
            job = RS.rs._moments(strip, self._scene(5000, 5399), "out", 8)       # pylint: disable=protected-access
        frames = [m[0] for m in job.moments]
        self.assertEqual(len(frames), 8)
        self.assertTrue(all(5000 <= f < 5400 for f in frames), frames)
        self.assertTrue(all(5000 <= f < 5400 for f in got["wanted"]), got["wanted"])

    def test_an_ordinary_scene_with_end_250_samples_the_whole_strip(self):
        got = {}
        RS._REFRAME.iter_render_samples = lambda strip, wanted, outdir: iter(got.setdefault("wanted", list(wanted)) and [(f, "p%d" % f) for f in wanted])
        strip = SimpleNamespace(name="m", left_handle=1, right_handle=160000)
        with mock.patch.object(RS.rs, "_grid", lambda path: [[0.0]]):
            job = RS.rs._moments(strip, self._scene(1, 250, short=False), "out", 8)       # pylint: disable=protected-access
        self.assertGreater(max(m[0] for m in job.moments), 100000)
        self.assertEqual(RS.rs.shown(strip, self._scene(1, 250, short=False)), (1, 160000))

    def test_the_plan_counts_only_the_shown_length(self):
        strip = SimpleNamespace(name="m", left_handle=1, right_handle=160000)
        short = RS.rs._plan(strip, self._scene(5000, 5399))        # pylint: disable=protected-access
        whole = RS.rs._plan(strip, self._scene(1, 250, short=False))         # pylint: disable=protected-access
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

    def _jobs(self, first, last, short=True):
        scene = _Sc(first, last, short=short)
        with mock.patch.multiple(self.seq, _source=lambda snd: (("k",), object()), _retimed=lambda *a: False):
            return self.seq._read_jobs(scene, [self.sound])          # pylint: disable=protected-access

    def test_only_the_shown_seconds_of_the_sound_are_read(self):
        plans = self._jobs(5000, 5399)[0]
        self.assertEqual(len(plans), 1)
        t0, t1 = plans[0][3], plans[0][4]
        self.assertAlmostEqual(t0, (5000 - 1.0) / 24.0, places=3)
        self.assertAlmostEqual(t1, (5400 - 1.0) / 24.0, places=3)
        self.assertLess(t1 - t0, 20.0)                                 # not the 2 hours

    def test_the_whole_strip_in_an_ordinary_scene_whose_end_frame_is_250(self):
        plans = self._jobs(1, 250, short=False)[0]
        self.assertAlmostEqual(plans[0][4] - plans[0][3], (160000 - 1) / 24.0, places=3)        # not 8 seconds
        scene = _Sc(1, 250)
        self.assertEqual(self.seq._shown(scene, self.sound), (1, 160000))        # pylint: disable=protected-access

    def test_a_sound_the_scene_does_not_show_is_not_read(self):
        self.sound.left_handle, self.sound.right_handle = 100000, 160000
        plans, problems, _blocked, _retimed = self._jobs(5000, 5399)
        self.assertEqual(plans, [])
        self.assertTrue(any("outside this short" in p for p in problems), problems)      # said, not silent

    def test_the_analysis_of_level_voice_and_remove_silences_covers_the_whole_strip_when_the_end_frame_is_250(self):
        seen = []

        def fake_envelope(factory, t0, t1, progress, gaps=None, pk=None, mix=None):
            seen.append((t0, t1))
            return [-60.0] * 10
        for short, expected in ((False, (160000 - 1) / 24.0), (True, (5400 - 5000) / 24.0)):
            self.seq._ENVELOPES.clear()
            scene = _Sc(5000, 5399, short=True) if short else _Sc(1, 250)
            seen.clear()
            with mock.patch.multiple(self.seq, _source=lambda snd: (("k",), object()), _retimed=lambda *a: False,
                                     _envelope=fake_envelope):
                infos, _problems, _blocked = self.seq._analyse(scene, [self.sound], None, False)     # pylint: disable=protected-access
            self.assertAlmostEqual(seen[0][1] - seen[0][0], expected, places=2)
            self.assertEqual((infos[0]["left"], infos[0]["right"]) == (5000, 5400), short)
        self.seq._ENVELOPES.clear()

    def test_a_scene_without_a_range_reads_the_whole_strip(self):
        scene = SimpleNamespace(render=SimpleNamespace(fps=24, fps_base=1.0))
        self.assertEqual(self.seq._shown(scene, self.sound), (1, 160000))        # pylint: disable=protected-access


class TestTheSceneReaderHandsOverOnlyWhatTheSceneShows(unittest.TestCase):

    def test_pieces_are_cut_to_the_scene_range_and_outside_ones_dropped(self):
        sro = W._import("scene_reader_ops")
        scene = _Sc(5000, 5399, short=True)
        piece = {"name": "m", "left": 1, "right": 160000, "content_start": 1.0}
        got = sro._clip_piece(piece, scene)           # pylint: disable=protected-access
        self.assertEqual((got["left"], got["right"], got["content_start"]), (5000, 5400, 1.0))
        self.assertEqual(piece["left"], 1)
        self.assertIsNone(sro._clip_piece(dict(piece, left=6000, right=7000), scene))     # pylint: disable=protected-access
        self.assertEqual(sro._clip_piece(piece, SimpleNamespace())["right"], 160000)     # pylint: disable=protected-access
        self.assertEqual(sro._clip_piece(piece, _Sc(1, 250))["right"], 160000)           # an ordinary scene, End frame 250

    def test_the_reader_says_what_it_left_out_of_a_short(self):
        sro = W._import("scene_reader_ops")
        ed = SimpleNamespace(strips=[SimpleNamespace(type="SOUND", left_handle=1, right_handle=900),
                                     SimpleNamespace(type="MOVIE", left_handle=5100, right_handle=5300)])
        scene = _Sc(5000, 5399, short=True, sequence_editor=ed)
        self.assertIn("Left out 1 strip outside this short's frame range", sro._outside_messages(scene)[0])     # pylint: disable=protected-access
        self.assertEqual(sro._outside_messages(_Sc(5000, 5399, sequence_editor=ed)), [])     # pylint: disable=protected-access


class TestAutoCaptionsKeepToAShort(TC._OpsCase):

    def _tag(self, short):
        props = {SP.TAG_FROM: "Long"} if short else {}
        self.scene.get = lambda key, default=None: props.get(key, default)

    def test_an_ordinary_scene_with_end_250_captions_the_whole_strip(self):
        clip = TC._clip(self.scene)                                    # 1..3001, the whole talk
        self.scene.frame_end = 250                                      # what Add Movie leaves
        self._tag(False)
        self.ops.add_captions(self.scene, [clip], "CLEAN", None, self.transcript)
        self.assertGreater(max(s.right_handle for s in self.lines()), 1000)
        self.assertGreater(len(self.lines()), 20)                        # the whole talk, not 3 lines

    def test_a_short_captions_only_its_own_range(self):
        clip = TC._clip(self.scene)
        self.scene.frame_end = 1 + 10 * 24 - 1                         # the short shows the first 10 s only
        self._tag(True)
        self.ops.add_captions(self.scene, [clip], "CLEAN", None, self.transcript)
        lines = self.lines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(s.right_handle <= 1 + 10 * 24 for s in lines))
        self.assertEqual(clip.right_handle, 3001)

    def test_a_strip_a_short_does_not_show_is_not_captioned(self):
        clip = TC._clip(self.scene, left=2000, right=3001)
        self.scene.frame_end = 500
        self._tag(True)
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

    def test_a_new_scene_that_took_the_owners_old_name_does_not_hide_the_picks(self):
        """Find ran in "Long"; the user renamed it "Episode" and made a new, empty scene called "Long"."""
        self.long.name = "Episode"
        del self.bpy.data.scenes["Long"]
        self.bpy.data.scenes["Episode"] = self.long
        self.bpy.data.scenes["Long"] = HPT._Scene("Long")
        self.assertEqual([p["id"] for p in self.ops.load(self.long)["picks"]], self.ids)
        self.assertEqual(self.ops.load(self.long).get("elsewhere"), None)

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
