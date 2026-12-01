# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The file path of a movie strip (#734): Bforartists 5.2.3 reads ``strip.filepath`` two characters
short for a movie directly in the .blend's folder.

Run with::

    python -m unittest tests.test_strip_file -v
"""

__all__ = ()

import importlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = "bfacw_stripfile_pkg"


def _load(name):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(_PKG + "." + name)


sf = _load("strip_file")
speech = _load("speech")


def _strip(filepath, element, kind="MOVIE", name="clip60"):
    elements = [NS(filename=element)] if element is not None else []
    return NS(type=kind, name=name, filepath=filepath, elements=elements)


class MovieFilepathTests(unittest.TestCase):
    def test_cut_name_is_restored_from_the_element(self):
        self.assertEqual(sf.movie_filepath(_strip("//clip60.m", "clip60.mp4")), "//clip60.mp4")
        self.assertEqual(sf.movie_filepath(_strip("//a.m", "a.mp4")), "//a.mp4")
        self.assertEqual(sf.movie_filepath(_strip("//ab.m", "ab.mp4")), "//ab.mp4")

    def test_right_paths_are_unchanged(self):
        for raw, element in (("//clip60.mp4", "clip60.mp4"),
                             ("//sub\\a_longer_name.mp4", "a_longer_name.mp4"),
                             ("//sub\\deeper\\x.mp4", "x.mp4"),
                             ("//..\\chk_up.mp4", "chk_up.mp4"),
                             ("//sub/x.mp4", "x.mp4"),
                             ("F:\\media\\clip.mp4", "clip.mp4"),
                             ("/home/u/clip.mp4", "clip.mp4")):
            self.assertEqual(sf.movie_filepath(_strip(raw, element)), raw)

    def test_no_elements_or_no_name_or_no_path(self):
        self.assertEqual(sf.movie_filepath(_strip("//clip60.m", None)), "//clip60.m")
        self.assertEqual(sf.movie_filepath(_strip("//clip60.m", "")), "//clip60.m")
        self.assertEqual(sf.movie_filepath(_strip("", "clip60.mp4")), "")
        self.assertEqual(sf.movie_filepath(NS(filepath="//x.mp4")), "//x.mp4")
        self.assertEqual(sf.movie_filepath(NS()), "")

    def test_strip_media_finds_a_movie_next_to_the_blend(self):
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "clip60.mp4"
            media.write_bytes(b"x")
            fake_path = NS(abspath=lambda p, library=None: os.path.join(tmp, p[2:]) if p.startswith("//") else p)
            fake_bpy = types.ModuleType("bpy")
            fake_bpy.path = fake_path
            old = sys.modules.get("bpy")
            sys.modules["bpy"] = fake_bpy
            try:
                cut = speech.strip_media(_strip("//clip60.m", "clip60.mp4"))
                ok = speech.strip_media(_strip("//clip60.mp4", "clip60.mp4"))
            finally:
                if old is None:
                    del sys.modules["bpy"]
                else:
                    sys.modules["bpy"] = old
            self.assertEqual(cut, (os.path.normpath(str(media)), ""))
            self.assertEqual(ok, cut)


if __name__ == "__main__":
    unittest.main()
