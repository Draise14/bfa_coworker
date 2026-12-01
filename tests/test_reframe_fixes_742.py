# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #742's small fixes in the Reframe operators (stand-in strips of ``test_reframe_plain_632``):

* each Reframe action has its own tooltip (Centre Crop and Blur Fill say a part of a split becomes one picture again);
* Reset Framing on a strip that was never framed does nothing (it said "added" and made a Centre Crop);
* Follow Subject gives a never-framed strip a Centre Crop first; a Blur Fill strip is refused with what to press.

Run with::

    python -m unittest discover -s tests -p "test_reframe_fixes_742.py" -v
"""

__all__ = ()

import unittest
from pathlib import Path
from types import SimpleNamespace

import test_reframe_plain_632 as R

rf = R.rf


def _strip(scene, name="Shot"):
    strip = scene.add(name, (1920, 1080))
    strip.left_handle, strip.right_handle, strip.type = 1, 121, "MOVIE"
    return strip


@unittest.skipIf(rf is None, "reframe.py did not load")
class TestTooltips(unittest.TestCase):

    def _tip(self, action):
        return rf.BFACW_OT_reframe.description(None, SimpleNamespace(action=action))

    def test_every_action_has_its_own_tooltip(self):
        tips = {row[0]: self._tip(row[0]) for row in rf._ACTIONS}          # pylint: disable=protected-access
        self.assertEqual(len(set(tips.values())), len(tips))
        self.assertIn("Pan the frame left", tips["LEFT"])
        self.assertIn("Zoom in", tips["ZOOM_IN"])
        self.assertIn("Centre the shot again", tips["RESET_FRAMING"])
        for action in ("CROP", "BLUR_FILL"):
            self.assertIn("part of a split", tips[action])
            self.assertIn("one picture again", tips[action])
        for action in ("LEFT", "RESET_FRAMING"):
            self.assertNotIn("part of a split", tips[action])
        for tip in tips.values():
            self.assertIn("agent", tip)                 # the wand line of #607 ends every tooltip

    def test_an_unknown_action_falls_back_to_the_class_text(self):
        self.assertTrue(self._tip("NOPE"))


@unittest.skipIf(rf is None, "reframe.py did not load")
class TestResetOnAnUnframedStrip(unittest.TestCase):

    def setUp(self):
        R._fake_modifier_api(self)

    def test_nothing_is_made(self):
        scene = R._Scene((1080, 1920))
        strip = _strip(scene)
        self.assertEqual(rf.apply_reframe(scene, strip, "RESET_FRAMING"), "none")
        self.assertIsNone(rf.plain_marker(strip))
        self.assertIsNone(rf.find_modifier(strip))

    def test_a_framed_strip_is_still_reset_and_centre_crop_still_adds(self):
        scene = R._Scene((1080, 1920))
        strip = _strip(scene)
        self.assertEqual(rf.apply_reframe(scene, strip, "CROP"), "added")
        self.assertIsNotNone(rf.plain_marker(strip))
        self.assertEqual(rf.apply_reframe(scene, strip, "RESET_FRAMING"), "reset")
        other = _strip(scene, "Other")
        self.assertEqual(rf.apply_reframe(scene, other, "BLUR_FILL"), "added")

    def test_the_operator_says_nothing_to_reset_when_every_strip_is_unframed(self):
        text = Path(rf.__file__).read_text(encoding="utf-8")
        body = text[text.index("class BFACW_OT_reframe(Operator)"):text.index("class BFACW_OT_reframe_follow_subject")]
        self.assertIn('all(r == "none" for r in results)', body)
        self.assertIn("Nothing to reset", body)


@unittest.skipIf(rf is None, "reframe.py did not load")
class TestFollowSubjectFramesFirst(unittest.TestCase):

    def setUp(self):
        R._fake_modifier_api(self)

    def test_a_never_framed_strip_gets_a_centre_crop_and_is_then_a_target(self):
        scene = R._Scene((1080, 1920))
        fresh, framed = _strip(scene, "Fresh"), _strip(scene, "Framed")
        rf.reframe_strip(scene, framed, "CROP")
        self.assertEqual(rf._follow_targets(scene, [fresh])[1], ["Fresh (not reframed yet)"])    # pylint: disable=protected-access
        self.assertEqual(rf.frame_unframed(scene, [fresh, framed]), ["Fresh"])
        self.assertIsNotNone(rf.plain_marker(fresh))
        ok, skipped = rf._follow_targets(scene, [fresh, framed])                                  # pylint: disable=protected-access
        self.assertEqual(([s.name for s in ok], skipped), (["Fresh", "Framed"], []))
        self.assertEqual(rf.frame_unframed(scene, [fresh, framed]), [])                           # nothing to do twice

    def test_a_blur_fill_strip_is_refused_and_told_what_to_press(self):
        scene = R._Scene((1080, 1920))
        strip = _strip(scene)
        R._with_modifier(strip, blur=True)
        self.assertEqual(rf.frame_unframed(scene, [strip]), [])               # it has a framing: left alone
        ok, skipped = rf._follow_targets(scene, [strip])                                          # pylint: disable=protected-access
        self.assertEqual(ok, [])
        self.assertEqual(skipped, ["Shot (Blur Fill shows the whole shot: press Centre Crop first)"])

    def test_a_part_of_a_split_is_not_framed_here(self):
        scene = R._Scene((1080, 1920))
        strip = _strip(scene)
        from unittest import mock
        with mock.patch.object(rf._layouts, "is_split_part", lambda s: True):                    # pylint: disable=protected-access
            self.assertEqual(rf.frame_unframed(scene, [strip]), [])

    def test_the_operator_reports_the_centre_crop_and_is_one_undo_step(self):
        text = Path(rf.__file__).read_text(encoding="utf-8")
        body = text[text.index("class BFACW_OT_reframe_follow_subject"):text.index("class BFACW_OT_reframe_follow_stop")]
        self.assertIn("'UNDO'", body)
        self.assertIn("Centre Crop added to", body)


if __name__ == "__main__":
    unittest.main()
