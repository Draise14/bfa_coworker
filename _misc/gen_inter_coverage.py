# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Regenerate the character table of the bundled Inter font in ``addon/bfa_coworker/glyphs.py`` (#717).

The table is the font's real character map as a list of ranges, with the font file's sha256.  The add-on never reads the
font (it is a plain table); only this script needs ``fontTools`` and ``brotli`` (``pip install fonttools brotli``, in a
development environment, never in the add-on).  Run it when Blender ships another Inter (the drift test in
``tests/test_caption_fonts_717.py`` says so when it can read the font)::

    python _misc/gen_inter_coverage.py "<Blender folder>/5.2/datafiles/fonts/Inter.woff2"

The file is the same in Blender 5.2.4, Bforartists 5.2.3 and Blender 5.4 alpha (the same sha256).
"""

__all__ = ()

import hashlib
import os
import re
import sys

BEGIN = "# BEGIN GENERATED (_misc/gen_inter_coverage.py)"
END = "# END GENERATED"


def ranges(codes):
    """Sorted code points as ``[(first, last)]``."""
    out = []
    for cp in sorted(codes):
        if out and cp == out[-1][1] + 1:
            out[-1][1] = cp
        else:
            out.append([cp, cp])
    return [(a, b) for a, b in out]


def block(font_path):
    from fontTools.ttLib import TTFont  # pylint: disable=import-outside-toplevel
    with open(font_path, "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    cmap = TTFont(font_path).getBestCmap()
    table = ranges(cmap.keys())
    lines = [BEGIN, "INTER_SHA256 = \"{:s}\"".format(sha), "_INTER = ("]
    row = "   "
    for a, b in table:
        item = " ({:#x}, {:#x}),".format(a, b)
        if len(row) + len(item) > 118:
            lines.append(row)
            row = "   "
        row += item
    lines.append(row)
    lines += [")", END]
    return "\n".join(lines), len(table), len(cmap)


def main(argv):
    if len(argv) != 2 or not os.path.isfile(argv[1]):
        print(__doc__)
        return 2
    target = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "addon", "bfa_coworker", "glyphs.py")
    text, count, chars = block(argv[1])
    with open(target, encoding="utf-8", newline="") as fh:
        source = fh.read()
    eol = "\r\n" if "\r\n" in source else "\n"
    pattern = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END), re.S)
    if not pattern.search(source):
        print("no generated block in", target)
        return 1
    source = pattern.sub(lambda _m: text.replace("\n", eol), source, count=1)
    with open(target, "w", encoding="utf-8", newline="") as fh:
        fh.write(source)
    print("{:d} characters in {:d} ranges written to {:s}".format(chars, count, os.path.normpath(target)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
