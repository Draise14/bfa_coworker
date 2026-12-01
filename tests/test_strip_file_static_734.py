# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
No new raw read of a movie strip's ``.filepath`` (#734).

Bforartists 5.2.3 reads ``strip.filepath`` two characters short for a movie next to the .blend, so
the add-on reads it through ``strip_file.movie_filepath``.  This test fails when a line in
``addon/bfa_coworker`` or ``mcp/blmcp/tools`` reads ``strip.filepath`` (or ``getattr(strip,
"filepath"...)``) outside ``strip_file.py`` and the one inlined copy in
``get_vse_strip_detail_toolcode.py``.

What to do when it fails: if the line reads a MOVIE strip, use ``movie_filepath(strip)`` (the tool
code cannot import the add-on: copy the few lines of the inlined copy).  If it is not a movie strip
(a sound, a font, ``bpy.data.filepath``), name the variable differently from ``strip``, or add the
file and line text to ``ALLOWED`` below with the reason.

Run with::

    python -m unittest tests.test_strip_file_static_734 -v
"""

__all__ = ()

import re
import unittest
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_ROOTS = (_REPO / "addon" / "bfa_coworker", _REPO / "mcp" / "blmcp" / "tools")
_READ = re.compile(r"""\bstrip\.filepath\b|getattr\(\s*strip\s*,\s*["']filepath["']""")
ALLOWED = {
    "strip_file.py": "the helper itself",
    "get_vse_strip_detail_toolcode.py": "the inlined copy of the helper",
}


class StripFilepathReadTests(unittest.TestCase):
    def test_no_raw_read_of_a_strips_filepath(self):
        found = []
        for root in _ROOTS:
            for path in root.rglob("*.py"):
                if path.name in ALLOWED:
                    continue
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    code = line.split("#", 1)[0]
                    if _READ.search(code):
                        found.append("{:s}:{:d}: {:s}".format(str(path.relative_to(_REPO)), number, line.strip()))
        self.assertEqual(found, [], "use strip_file.movie_filepath (see this file's docstring)")


if __name__ == "__main__":
    unittest.main()
