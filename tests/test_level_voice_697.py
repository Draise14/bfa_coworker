# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Level Voice (#697), ``wand/level.py`` with a stand-in bpy (strips, a scene action with channel bags, fcurves):

* apply: keys on the strip's volume, linear, multiplied onto the strip's own volume, a tag on the strip;
  applying twice gives the same keys; a plan with no keys changes nothing;
* Remove Levelling: exactly our keys go and the old volume comes back; other curves stay; a piece of a split
  (both pieces carry the curve and the tag) is taken off on its own;
* refusals: volume keys the artist made (hand work), ours changed by hand, a strip Speed Up sped up, a locked
  strip, each named; the others are still levelled;
* prepare: the sentences of the transcript per strip, the phrases of the sound without one (and the note), the
  unread stretches, two speakers on one target;
* the agent tool: its answers, its errors, ``action="remove"``.

Run with::

    python -m unittest discover -s tests -p "test_level_voice_697.py" -v
"""

__all__ = ()

import importlib
import json
import math
import sys
import types
import unittest
from unittest import mock

import test_wand_remove_silences as W

SEQ = W._load_sequencer(W._fake_bpy(False))
LP = W._import("wand.level_plan")


def _load_level():
    bpy = W._fake_bpy(False)
    names = ("bpy", "bpy.props", "bpy.types")
    saved = {n: sys.modules.get(n) for n in names}
    sys.modules.update({"bpy": bpy, "bpy.props": bpy.props, "bpy.types": bpy.types})
    try:
        sys.modules.pop(W._PKG + ".wand.level", None)
        module = importlib.import_module(W._PKG + ".wand.level")
        module.bpy = bpy
        return module
    finally:
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


LV = _load_level()
FPS = 30.0


# -- the stand-in --------------------------------------------------------------------------------------

class Key:
    def __init__(self, frame, value):
        self.co = [float(frame), float(value)]
        self.interpolation = "BEZIER"


class Keys(list):
    def insert(self, frame, value, options=None):
        key = Key(frame, value)
        super().append(key)
        self.sort(key=lambda k: k.co[0])
        return key


class Curve:
    def __init__(self, path):
        self.data_path, self.array_index, self.keyframe_points = path, 0, Keys()

    def update(self):
        self.updated = True


class Curves(list):
    def remove(self, curve):
        super().remove(curve)


class Scene:
    def __init__(self):
        self.name = "Scene"
        self.render = types.SimpleNamespace(fps=30, fps_base=1.0)
        self.bag = types.SimpleNamespace(fcurves=Curves())
        part = types.SimpleNamespace(channelbags=[self.bag])
        self.animation_data = types.SimpleNamespace(action=types.SimpleNamespace(
            layers=[types.SimpleNamespace(strips=[part])]))
        self.strips = []
        self._props = {}
        LV.forget_session()                       # the session copy of Level Voice's settings is per test

    def get(self, key, default=None):
        return self._props.get(key, default)

    def __setitem__(self, key, value):
        self._props[key] = value


class Strip:
    """A sound strip: ``volume``, a tag store, a split that gives the new piece the curve and the tag."""

    def __init__(self, scene, name, volume=1.0, left=1, right=3001, select=True):
        self.scene, self.name, self.type, self.volume = scene, name, "SOUND", volume
        self.left_handle, self.right_handle, self.content_start, self.sound_offset = left, right, float(left), 0.0
        self.select, self.lock, self.channel, self.sound = select, False, 1, types.SimpleNamespace(name=name, filepath="", library=None)
        self._props = {}
        scene.strips.append(self)

    def get(self, key, default=None):
        return self._props.get(key, default)

    def __setitem__(self, key, value):
        self._props[key] = value

    def __delitem__(self, key):
        del self._props[key]

    def path_from_id(self, prop):
        return 'sequence_editor.strips_all["{:s}"].{:s}'.format(self.name, prop)

    def keyframe_insert(self, prop, frame=0):
        path = self.path_from_id(prop)
        curve = next((c for c in self.scene.bag.fcurves if c.data_path == path), None)
        if curve is None:
            curve = Curve(path)
            self.scene.bag.fcurves.append(curve)
        curve.keyframe_points.insert(frame, getattr(self, prop))

    def split_piece(self, name):
        """What Blender does on a split: the new piece gets the curve (a copy) and the custom properties."""
        piece = Strip(self.scene, name, self.volume, select=self.select)
        piece._props.update(self._props)
        mine = next((c for c in self.scene.bag.fcurves if c.data_path == self.path_from_id("volume")), None)
        if mine is not None:
            copy = Curve(piece.path_from_id("volume"))
            for k in mine.keyframe_points:
                copy.keyframe_points.insert(k.co[0], k.co[1])
            self.scene.bag.fcurves.append(copy)
        return piece


def _item(strip, plan_keys, volume=None, frame0=1.0):
    return {"strip": strip, "name": strip.name, "frame0": frame0, "fps": FPS,
            "volume": strip.volume if volume is None else volume}


def _plan(keys):
    return LP.Plan(keys=keys)


def _curve(scene, strip):
    return LV.curve_of(scene, strip)[1]


KEYS = [(1.0, 6.0), (4.0, 6.0), (4.3, -3.0)]          # seconds from the start of the strip, dB


class TestApply(unittest.TestCase):

    def setUp(self):
        self.scene = Scene()
        self.strip = Strip(self.scene, "voice", volume=0.5)

    def _apply(self, keys=KEYS):
        return LV.apply(self.scene, [(_item(self.strip, keys), _plan(keys))])

    def test_the_keys_are_on_the_volume_linear_and_times_the_strips_own_volume(self):
        out = self._apply()
        self.assertEqual(out["levelled"], ["voice"])
        self.assertEqual(out["keys"], 5)                              # the 9 dB ramp is written in three steps
        curve = _curve(self.scene, self.strip)
        frames = [k.co[0] for k in curve.keyframe_points]
        values = [k.co[1] for k in curve.keyframe_points]
        self.assertEqual([frames[0], frames[1], frames[-1]], [1.0 + 1.0 * FPS, 1.0 + 4.0 * FPS, 1.0 + 4.3 * FPS])
        for value, gain in ((values[0], 6.0), (values[1], 6.0), (values[2], 3.0), (values[3], 0.0), (values[4], -3.0)):
            self.assertAlmostEqual(value, 0.5 * 10 ** (gain / 20), places=5)
        self.assertEqual({k.interpolation for k in curve.keyframe_points}, {"LINEAR"})
        self.assertEqual(curve.data_path, 'sequence_editor.strips_all["voice"].volume')

    def test_a_ramp_is_written_in_steps_of_3_db(self):
        out = self._apply([(0.0, 20.0), (1.0, 20.0), (1.3, 2.0)])
        values = [k.co[1] for k in _curve(self.scene, self.strip).keyframe_points]
        steps = [abs(20 * math.log10(b / a)) for a, b in zip(values, values[1:])]
        self.assertLessEqual(max(steps), 3.0 + 1e-6)
        self.assertEqual(out["keys"], len(values))
        self.assertGreater(len(values), 6)

    def test_the_tag_keeps_the_old_volume_and_the_fingerprint(self):
        self._apply()
        tag = json.loads(self.strip.get(LV.TAG))
        self.assertEqual(tag["volume"], 0.5)
        self.assertEqual(tag["keys"], 5)
        self.assertEqual(LV.state(self.scene, self.strip), ("ours", ""))

    def test_a_volume_over_100_is_held_at_100(self):
        strip = Strip(self.scene, "loud", volume=90.0)
        LV.apply(self.scene, [(_item(strip, KEYS), _plan(KEYS))])
        self.assertEqual(max(k.co[1] for k in _curve(self.scene, strip).keyframe_points), 100.0)

    def test_applying_twice_gives_the_same_keys_and_keeps_the_first_volume(self):
        self._apply()
        first = [tuple(k.co) for k in _curve(self.scene, self.strip).keyframe_points]
        item = _item(self.strip, KEYS, volume=0.5)      # what prepare reads from the tag, not the animated value
        LV.apply(self.scene, [(item, _plan(KEYS))])
        self.assertEqual([tuple(k.co) for k in _curve(self.scene, self.strip).keyframe_points], first)
        self.assertEqual(len([c for c in self.scene.bag.fcurves]), 1)
        self.assertEqual(json.loads(self.strip.get(LV.TAG))["volume"], 0.5)

    def test_a_plan_without_keys_changes_nothing(self):
        out = self._apply([])
        self.assertEqual((out["levelled"], out["unchanged"], out["keys"]), ([], ["voice"], 0))
        self.assertEqual(self.scene.bag.fcurves, [])
        self.assertIsNone(self.strip.get(LV.TAG))
        self.assertEqual(self.strip.volume, 0.5)

    def test_keys_that_land_on_one_frame_become_one(self):
        out = self._apply([(1.0, 3.0), (1.00001, 5.0)])
        self.assertEqual(out["keys"], 1)


class TestRemove(unittest.TestCase):

    def setUp(self):
        self.scene = Scene()
        self.strip = Strip(self.scene, "voice", volume=0.5)
        LV.apply(self.scene, [(_item(self.strip, KEYS), _plan(KEYS))])

    def test_our_keys_go_and_the_old_volume_comes_back(self):
        self.strip.volume = 1.7                          # whatever the animation last evaluated to
        self.assertTrue(LV.remove(self.scene, self.strip))
        self.assertEqual(self.scene.bag.fcurves, [])
        self.assertEqual(self.strip.volume, 0.5)
        self.assertIsNone(self.strip.get(LV.TAG))
        self.assertFalse(LV.remove(self.scene, self.strip))        # nothing left to take off

    def test_other_curves_stay(self):
        other = Strip(self.scene, "music", volume=0.3)
        other.keyframe_insert("volume", frame=10)           # the artist's own keys on another strip
        mine = Curve('sequence_editor.strips_all["voice"].blend_alpha')
        mine.keyframe_points.insert(1, 1.0)
        self.scene.bag.fcurves.append(mine)
        LV.remove(self.scene, self.strip)
        paths = sorted(c.data_path for c in self.scene.bag.fcurves)
        self.assertEqual(paths, ['sequence_editor.strips_all["music"].volume',
                                 'sequence_editor.strips_all["voice"].blend_alpha'])
        self.assertEqual(other.volume, 0.3)

    def test_keys_changed_by_hand_are_not_taken_off(self):
        _curve(self.scene, self.strip).keyframe_points[1].co[1] = 3.3
        self.assertEqual(LV.state(self.scene, self.strip)[0], "edited")
        self.assertFalse(LV.remove(self.scene, self.strip))
        self.assertEqual(len(self.scene.bag.fcurves), 1)

    def test_keys_the_artist_made_are_not_taken_off(self):
        strip = Strip(self.scene, "hand", volume=1.0)
        strip.keyframe_insert("volume", frame=5)
        self.assertEqual(LV.state(self.scene, strip)[0], "foreign")
        self.assertFalse(LV.remove(self.scene, strip))
        self.assertEqual(len(_curve(self.scene, strip).keyframe_points), 1)

    def test_a_move_does_not_make_the_keys_foreign(self):
        for k in _curve(self.scene, self.strip).keyframe_points:      # Blender moves a strip's keys with it
            k.co[0] += 120.0
        self.assertEqual(LV.state(self.scene, self.strip)[0], "ours")

    def test_both_pieces_of_a_split_keep_the_curve_and_can_be_taken_off(self):
        right = self.strip.split_piece("voice.001")
        self.assertEqual(LV.state(self.scene, right)[0], "ours")
        self.assertTrue(LV.remove(self.scene, right))
        self.assertEqual(right.volume, 0.5)
        self.assertEqual(LV.state(self.scene, self.strip)[0], "ours")      # the other piece is still levelled
        self.assertTrue(LV.remove(self.scene, self.strip))
        self.assertEqual(self.scene.bag.fcurves, [])


class TestTheScenesOwnSlot(unittest.TestCase):

    def test_only_the_channel_bag_of_the_scenes_slot_is_searched(self):
        scene = Scene()
        strip = Strip(scene, "voice")
        other = types.SimpleNamespace(fcurves=Curves())
        mistaken = Curve(strip.path_from_id("volume"))                 # the same path, in a bag of another slot
        other.fcurves.append(mistaken)
        scene.animation_data.action.layers[0].strips[0].channelbags.append(other)
        scene.animation_data.action_slot = object()
        helper = types.SimpleNamespace(action_get_channelbag_for_slot=lambda action, slot: scene.bag)
        pkg = types.ModuleType("bpy_extras")
        pkg.anim_utils = helper
        with mock.patch.dict(sys.modules, {"bpy_extras": pkg, "bpy_extras.anim_utils": helper}):
            self.assertEqual(LV.curve_of(scene, strip), (None, None))
            strip.keyframe_insert("volume", frame=3)
            bag, curve = LV.curve_of(scene, strip)
        self.assertIs(bag, scene.bag)
        self.assertIsNot(curve, mistaken)

    def test_without_the_helper_every_bag_is_searched(self):
        scene = Scene()
        strip = Strip(scene, "voice")
        scene.animation_data.action_slot = object()
        strip.keyframe_insert("volume", frame=3)
        with mock.patch.dict(sys.modules, {"bpy_extras": None}):
            self.assertIsNotNone(LV.curve_of(scene, strip)[1])


class TestRefusals(unittest.TestCase):

    def setUp(self):
        self.scene = Scene()

    def test_a_sped_up_strip_is_refused_with_the_reason(self):
        strip = Strip(self.scene, "fast")
        strip[SEQ.SPED_TAG] = 4.0
        kind, why = LV.state(self.scene, strip)
        self.assertEqual(kind, "sped")
        self.assertIn("Speed Up", why)
        self.assertIn("“fast”", why)

    def test_a_locked_strip_is_refused(self):
        strip = Strip(self.scene, "held")
        strip.lock = True
        self.assertEqual(LV.state(self.scene, strip)[0], "locked")

    def test_hand_made_keys_are_named_and_not_written_over(self):
        strip = Strip(self.scene, "hand")
        strip.keyframe_insert("volume", frame=5)
        kind, why = LV.state(self.scene, strip)
        self.assertEqual(kind, "foreign")
        self.assertIn("“hand”", why)
        self.assertIn("volume keyframes of its own", why)

    def test_prepare_levels_the_others_and_names_the_refused(self):
        free = Strip(self.scene, "free")
        hand = Strip(self.scene, "hand")
        hand.keyframe_insert("volume", frame=5)
        sped = Strip(self.scene, "sped")
        sped[SEQ.SPED_TAG] = 2.0
        info = _info(free, [-30.0] * 3000)
        with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])) as analyse:
            got = LV.prepare(self.scene, [free, hand, sped], None, False, sentences=[], media_key=lambda s: "k")
        self.assertEqual([i["name"] for i in got.items], ["free"])
        self.assertEqual([n for n, _w in got.skipped], ["hand", "sped"])
        self.assertEqual(analyse.call_args[0][1], [free])           # the refused strips are not even read
        self.assertTrue(analyse.call_args[1]["peaks"])


class TestManyRefused(unittest.TestCase):

    def test_hundreds_of_sped_pieces_are_one_line_and_the_spoken_ones_are_still_levelled(self):
        scene = Scene()
        sped = []
        for i in range(40):
            strip = Strip(scene, "quiet.{:03d}".format(i))
            strip[SEQ.SPED_TAG] = 4.0
            sped.append(strip)
        voice = Strip(scene, "spoken")
        info = _info(voice, [-30.0] * 3000)
        with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])):
            got = LV.prepare(scene, sped + [voice], None, False, sentences=[], media_key=lambda s: "k")
        self.assertEqual([i["name"] for i in got.items], ["spoken"])
        self.assertEqual(len(got.skipped), 1)
        self.assertIn("40 pieces were sped up by Speed Up", got.skipped[0][1])
        self.assertIn("“quiet.000”", got.skipped[0][1])

    def test_a_few_are_named_one_by_one(self):
        scene = Scene()
        strips = [Strip(scene, "hand.{:d}".format(i)) for i in range(2)]
        for strip in strips:
            strip.keyframe_insert("volume", frame=3)
        got = LV.prepare(scene, strips, None, False, sentences=[], media_key=lambda s: "k")
        self.assertEqual(got.items, [])
        self.assertEqual([n for n, _w in got.skipped], ["hand.0", "hand.1"])


def _info(strip, env, peaks=None, gaps=(), mix_db=0.0, t0=0.0):
    return {"sound": strip, "name": strip.name, "env": env, "peaks": peaks or [0.1] * len(env), "t0": t0,
            "t1": t0 + len(env) * 0.01, "fps": FPS, "content_start": strip.content_start, "offset": 0.0,
            "left": strip.left_handle, "right": strip.right_handle, "gaps": list(gaps), "mix_db": mix_db}


def _sentence(first, last, media="k"):
    return {"start": int(first * FPS) + 1, "end": int(last * FPS) + 1, "media": [media]}


class TestPrepare(unittest.TestCase):

    def setUp(self):
        self.scene = Scene()

    def _prepare(self, strips, infos, sentences, **kw):
        with mock.patch.object(LV.seq, "_analyse", return_value=(infos, kw.pop("problems", []), [])):
            return LV.prepare(self.scene, strips, None, False, sentences=sentences,
                              media_key=kw.pop("media_key", lambda s: "k"))

    def test_the_transcripts_sentences_are_used_in_seconds_from_the_strips_start(self):
        strip = Strip(self.scene, "voice")
        env = [-30.0] * 1000
        got = self._prepare([strip], [_info(strip, env)], [_sentence(1.0, 2.5), _sentence(4.0, 5.0)])
        item = got.items[0]
        self.assertEqual(item["source"], "transcript")
        self.assertEqual([(round(a, 2), round(b, 2)) for a, b in item["sentences"]], [(1.0, 2.5), (4.0, 5.0)])
        self.assertEqual(got.notes, [])

    def test_only_the_sentences_of_the_strips_own_file_and_range_count(self):
        strip = Strip(self.scene, "voice", left=1, right=301)
        other = [_sentence(1.0, 2.0, media="other"), _sentence(50.0, 52.0), _sentence(2.0, 3.0)]
        got = self._prepare([strip], [_info(strip, [-30.0] * 1000)], other)
        self.assertEqual(len(got.items[0]["sentences"]), 1)         # not the other file's, not the one past the end

    def test_without_a_transcript_the_phrases_of_the_sound_are_used_and_the_note_says_so(self):
        strip = Strip(self.scene, "voice")
        env = [-25.0] * 200 + [-80.0] * 100 + [-25.0] * 200
        got = self._prepare([strip], [_info(strip, env)], [])
        item = got.items[0]
        self.assertEqual(item["source"], "phrases")
        self.assertEqual(len(item["sentences"]), 2)
        self.assertIn("No transcript", got.notes[0])
        self.assertIn("“voice”", got.notes[0])

    def test_an_unread_stretch_is_passed_on_and_named(self):
        strip = Strip(self.scene, "voice")
        got = self._prepare([strip], [_info(strip, [-30.0] * 1000, gaps=[(2.0, 4.0)])], [_sentence(1.0, 5.0)])
        self.assertEqual(got.items[0]["gaps"], [(2.0, 4.0)])
        self.assertTrue(any("could not be read" in n and "no change there" in n for n in got.notes))
        done = LV.compute(got, LV.LevelSettings())
        self.assertEqual(done["stats"]["unread"], 1)
        self.assertEqual(done["plans"][0][1].keys, [])               # all of it unread: nothing to write

    def test_the_strips_volume_and_the_channel_mix_count(self):
        strip = Strip(self.scene, "voice", volume=2.0)
        got = self._prepare([strip], [_info(strip, [-30.0] * 1000, mix_db=3.0)], [_sentence(1.0, 5.0)])
        item = got.items[0]
        self.assertAlmostEqual(item["base_db"], 6.0206, places=3)
        self.assertEqual(item["offset_db"], -3.0)
        done = LV.compute(got, LV.LevelSettings(-16.0, 1.0, 12.0))
        row = done["plans"][0][1].sentences[0]
        self.assertAlmostEqual(row["level"], -30.0 + 6.0206 - 3.0, places=2)

    def test_two_speakers_end_at_the_same_target(self):
        host, guest = Strip(self.scene, "host"), Strip(self.scene, "guest")
        infos = [_info(host, [-24.0] * 1000), _info(guest, [-26.0] * 1000)]
        sentences = [_sentence(1.0, 4.0, "a"), _sentence(5.0, 8.0, "a")]
        sentences2 = [_sentence(1.0, 4.0, "b"), _sentence(5.0, 8.0, "b")]
        keys = {"host": "a", "guest": "b"}
        got = self._prepare([host, guest], infos, sentences + sentences2, media_key=lambda s: keys[s.name])
        done = LV.compute(got, LV.LevelSettings(-16.0, 1.0, 12.0))
        after = {i["name"]: p.sentences[0]["level"] + p.sentences[0]["gain"] for i, p in done["plans"]}
        self.assertAlmostEqual(after["host"], -16.0, places=1)
        self.assertAlmostEqual(after["guest"], -16.0, places=1)
        self.assertEqual(done["stats"]["strips"], 2)
        self.assertIn("4 sentences", done["line"])
        self.assertIn("to reach Podcast (-16)", done["line"])
        self.assertEqual(set(done["stats"]["overall_by_strip"]), {"host", "guest"})

    def test_a_loud_sound_between_sentences_is_counted_in_the_preview(self):
        strip = Strip(self.scene, "voice")
        env = [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500
        peaks = [0.05] * 1100
        for k in range(520, 540):
            peaks[k] = 0.7                                   # a laugh in the pause, -3 dBFS
        got = self._prepare([strip], [_info(strip, env, peaks)], [_sentence(0.0, 5.0), _sentence(6.0, 11.0)])
        done = LV.compute(got, LV.LevelSettings(-16.0, 1.0, 12.0))
        self.assertEqual(done["stats"]["dips"], 1)
        self.assertIn("1 loud sound between sentences dipped to stay under full scale", done["line"])

    def test_the_preview_line_says_phrases_without_a_transcript(self):
        strip = Strip(self.scene, "voice")
        got = self._prepare([strip], [_info(strip, [-25.0] * 200 + [-80.0] * 100 + [-25.0] * 200)], [])
        self.assertIn("2 phrases", LV.compute(got, LV.LevelSettings())["line"])

    def test_a_strip_that_could_not_be_read_is_named(self):
        strip = Strip(self.scene, "voice")
        got = self._prepare([strip], [], [], problems=["The sound file of “voice” is missing: x.wav"])
        self.assertEqual(got.items, [])
        self.assertIn("missing", got.notes[0])

    def test_the_report_line_has_the_numbers(self):
        strip = Strip(self.scene, "voice")
        env = [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500
        got = self._prepare([strip], [_info(strip, env)], [_sentence(0.0, 5.0), _sentence(6.0, 11.0)])
        done = LV.compute(got, LV.LevelSettings(-16.0, 1.0, 12.0))
        applied = LV.apply(self.scene, done["plans"])
        line = LV.report_line(applied, done["stats"], got)
        self.assertIn("Levelled “voice”", line)
        self.assertIn("whole strip +9 dB to Podcast (-16), 2 sentences evened out", line)
        self.assertIn("volume keys", line)
        self.assertEqual(LV.report_line({"levelled": [], "keys": 0}, done["stats"], got)[:15], "Nothing to chan")


class TestTool(unittest.TestCase):

    def setUp(self):
        self.scene = Scene()
        self.scene.sequence_editor = types.SimpleNamespace(meta_stack=[], strips=self.scene.strips, channels=None)
        self.voice = Strip(self.scene, "voice")
        patch = mock.patch.multiple(LV.seq, _tool_scene=lambda: self.scene, _push_undo=mock.Mock())
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(setattr, LV, "bpy", LV.bpy)
        LV.bpy = types.SimpleNamespace(context=None)

    def _call(self, **kw):
        info = _info(self.voice, [-34.0] * 500 + [-80.0] * 100 + [-22.0] * 500)
        with mock.patch.object(LV.seq, "_analyse", return_value=([info], [], [])), \
                mock.patch.object(LV, "_edit_sentences", return_value=([_sentence(0.0, 5.0, "k"), _sentence(6.0, 11.0, "k")], "")), \
                mock.patch.object(LV, "_media_key", return_value="k"):
            return LV.tool_level_voice(**kw)

    def test_it_levels_the_named_strip_and_answers_with_numbers(self):
        out = self._call(strips=["voice"], target="video")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["levelled"], ["voice"])
        self.assertEqual(out["target"], -14.0)
        self.assertGreater(out["keys"], 0)
        self.assertIn("loudness_before", out)
        self.assertLess(out["loudness_planned"]["p90"] - out["loudness_planned"]["p10"],
                        out["loudness_before"]["p90"] - out["loudness_before"]["p10"])
        LV.seq._push_undo.assert_called_with("Level Voice")

    def test_with_no_strip_named_the_selected_one_is_used_then_every_sound(self):
        out = self._call()
        self.assertEqual(out["levelled"], ["voice"])

    def test_remove_takes_the_curve_off_and_a_second_call_says_there_is_none(self):
        self._call(strips=["voice"])
        out = self._call(strips=["voice"], action="remove")
        self.assertEqual(out["removed"], ["voice"])
        self.assertEqual(self.scene.bag.fcurves, [])
        again = self._call(strips=["voice"], action="remove")
        self.assertEqual(again["removed"], [])
        self.assertIn("None of these strips", again["message"])

    def test_hand_made_keys_are_refused_with_the_reason(self):
        self.voice.keyframe_insert("volume", frame=3)
        out = self._call(strips=["voice"])
        self.assertEqual(out["status"], "refused")
        self.assertEqual(out["refused"][0]["strip"], "voice")
        self.assertIn("volume keyframes of its own", out["refused"][0]["reason"])
        self.assertEqual(len(_curve(self.scene, self.voice).keyframe_points), 1)

    def test_clear_errors(self):
        self.assertEqual(self._call(action="boost")["status"], "error")
        self.assertIn("No strip named “nope”", self._call(strips=["nope"])["message"])
        self.assertIn("Podcast (-16)", self._call(strips=["voice"], target="loud")["message"])
        self.assertEqual(self._call(strips=["voice"], strength=120)["status"], "error")
        self.assertEqual(self._call(strips=["voice"], max_change=-1)["status"], "error")
        self.assertEqual(self._call(strips=["voice"], target=-3)["status"], "error")
        self.assertEqual(self._call(strips=["voice"], target=True)["status"], "error")
        self.assertEqual(self._call(strips=["voice"], strength="much")["status"], "error")

    def test_a_number_is_a_target_too_as_a_number_or_as_text(self):
        self.assertEqual(self._call(strips=["voice"], target=-18)["target"], -18.0)
        self.assertEqual(self._call(strips=["voice"], target="-18")["target"], -18.0)
        self.assertEqual(self._call(strips=["voice"], target="-18.5")["target"], -18.5)

    def test_the_answer_has_the_overall_gain_and_the_two_lines(self):
        out = self._call(strips=["voice"])
        self.assertIn("voice", out["overall_gain_db"])
        self.assertEqual(len(out["preview"]), 2)
        self.assertTrue(out["preview"][0].startswith("Whole strip:"))
        self.assertTrue(out["raise_to_target"])

    def test_without_the_switch_the_whole_strip_is_left_as_it_is(self):
        out = self._call(strips=["voice"], raise_to_target=False)
        self.assertEqual(out["overall_gain_db"], {"voice": 0.0})
        self.assertIn("left as it is", out["preview"][0])


if __name__ == "__main__":
    unittest.main()
