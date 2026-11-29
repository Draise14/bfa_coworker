# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Which characters the bundled font draws, and how wide text is (#717, from #716); no ``bpy``.

A text strip with a font set explicitly draws only that font's glyphs: with Blender's bundled Inter set, Chinese,
Japanese, Korean, Arabic, Hebrew, Hindi, Thai and some emoji come out as empty boxes.  A strip with no font set is drawn by
Blender's fallback fonts (DejaVu Sans Mono first, then Noto fonts for those scripts), which have them.  So a caption strip
gets the style's font only when the font draws its text: :func:`font_covers` reads the **real character map of Inter**
(a table of ranges made by ``_misc/gen_inter_coverage.py``; the file is the same in Blender 5.2.4, Bforartists 5.2.3 and
Blender 5.4 alpha).

Also here, for the hook title of a short and for the captions alike: :func:`keeps_font` (the decision for a caption: also
a line whose only missing characters are one or two emoji or symbols keeps the style's font), :func:`is_wide` and
:func:`units` (a text's length in the "characters" a caption line is counted in), :func:`is_unspaced` and
:func:`break_unspaced` (a line of a script written without spaces is broken between characters, by the usual rules for
what may not start or end a line).
"""

from __future__ import annotations

__all__ = (
    "INTER_SHA256",
    "WIDE_UNITS",
    "break_unspaced",
    "font_covers",
    "has_unspaced",
    "is_unspaced",
    "is_wide",
    "keeps_font",
    "units",
)

import bisect
import functools
import math
import unicodedata

# BEGIN GENERATED (_misc/gen_inter_coverage.py)
INTER_SHA256 = "fb865a5087637ba194b14aef6f0558214f3c4b3ec939e3c0812c66de41036a47"
_INTER = (
    (0x0, 0x0), (0x20, 0x7e), (0xa0, 0xac), (0xae, 0x148), (0x14a, 0x1c3), (0x1c5, 0x254), (0x256, 0x27b),
    (0x27e, 0x284), (0x286, 0x290), (0x292, 0x2a4), (0x2a6, 0x304), (0x306, 0x30a), (0x30c, 0x30c), (0x30f, 0x30f),
    (0x313, 0x313), (0x315, 0x315), (0x31b, 0x31b), (0x323, 0x323), (0x326, 0x328), (0x32c, 0x32c), (0x337, 0x338),
    (0x342, 0x343), (0x346, 0x36f), (0x374, 0x376), (0x37a, 0x37f), (0x384, 0x38a), (0x38c, 0x38c), (0x38e, 0x3a1),
    (0x3a3, 0x3d7), (0x3dc, 0x3dd), (0x3f0, 0x3f6), (0x3f9, 0x3fa), (0x3fc, 0x479), (0x480, 0x49d), (0x4a0, 0x4ff),
    (0x52f, 0x52f), (0xe3f, 0xe3f), (0x1d00, 0x1d00), (0x1d0d, 0x1d0d), (0x1d1b, 0x1d1b), (0x1d43, 0x1d43),
    (0x1d47, 0x1d49), (0x1d4d, 0x1d4d), (0x1d4f, 0x1d50), (0x1d52, 0x1d52), (0x1d56, 0x1d58), (0x1d5b, 0x1d5b),
    (0x1d62, 0x1d65), (0x1d9c, 0x1d9c), (0x1da0, 0x1da0), (0x1dbb, 0x1dbb), (0x1dbf, 0x1df5), (0x1dfc, 0x1e9b),
    (0x1e9d, 0x1f15), (0x1f18, 0x1f1d), (0x1f20, 0x1f45), (0x1f48, 0x1f4d), (0x1f50, 0x1f57), (0x1f59, 0x1f59),
    (0x1f5b, 0x1f5b), (0x1f5d, 0x1f5d), (0x1f5f, 0x1f7d), (0x1f80, 0x1fb4), (0x1fb6, 0x1fc4), (0x1fc6, 0x1fd3),
    (0x1fd6, 0x1fdb), (0x1fdd, 0x1fef), (0x1ff2, 0x1ff4), (0x1ff6, 0x1ffe), (0x2000, 0x200b), (0x2010, 0x2027),
    (0x202f, 0x2055), (0x2057, 0x2057), (0x205f, 0x205f), (0x2070, 0x2071), (0x2074, 0x208e), (0x2090, 0x209c),
    (0x20a0, 0x20af), (0x20b1, 0x20b5), (0x20b8, 0x20ba), (0x20bc, 0x20c0), (0x20db, 0x20de), (0x20e8, 0x20e8),
    (0x20f0, 0x20f0), (0x2100, 0x2101), (0x2103, 0x2103), (0x2105, 0x2106), (0x2109, 0x2109), (0x2113, 0x2113),
    (0x2116, 0x2117), (0x211e, 0x2122), (0x2126, 0x2126), (0x212a, 0x212b), (0x212e, 0x212e), (0x2132, 0x2132),
    (0x213b, 0x213b), (0x214d, 0x214d), (0x2150, 0x217f), (0x2183, 0x2186), (0x2189, 0x2189), (0x2190, 0x2199),
    (0x21a9, 0x21aa), (0x21b0, 0x21b1), (0x21b3, 0x21b5), (0x21ba, 0x21bb), (0x21d0, 0x21d0), (0x21d2, 0x21d2),
    (0x21d4, 0x21d4), (0x21de, 0x21df), (0x21e4, 0x21e5), (0x21e7, 0x21e7), (0x21ea, 0x21ea), (0x2202, 0x2202),
    (0x2205, 0x2206), (0x220f, 0x220f), (0x2211, 0x2212), (0x221a, 0x221a), (0x221e, 0x221e), (0x222b, 0x222b),
    (0x2236, 0x2236), (0x2248, 0x2248), (0x2260, 0x2260), (0x2264, 0x2265), (0x2295, 0x2298), (0x2303, 0x2305),
    (0x2318, 0x2318), (0x2325, 0x2327), (0x232b, 0x232b), (0x2380, 0x2380), (0x2387, 0x2387), (0x238b, 0x238b),
    (0x23ce, 0x23cf), (0x2423, 0x2423), (0x2460, 0x2468), (0x24b6, 0x24cf), (0x24ea, 0x24ea), (0x25a0, 0x25a2),
    (0x25aa, 0x25aa), (0x25b2, 0x25b3), (0x25b6, 0x25b7), (0x25ba, 0x25bd), (0x25c0, 0x25c1), (0x25c4, 0x25c7),
    (0x25ca, 0x25cb), (0x25cf, 0x25cf), (0x25e6, 0x25e6), (0x25ef, 0x25ef), (0x2600, 0x2600), (0x2605, 0x2606),
    (0x263c, 0x263c), (0x2661, 0x2661), (0x2665, 0x2665), (0x266a, 0x266b), (0x26a0, 0x26a0), (0x2713, 0x2713),
    (0x2717, 0x2717), (0x2756, 0x2756), (0x2764, 0x2764), (0x2780, 0x2788), (0x27ef, 0x27ef), (0x27f5, 0x27fa),
    (0x2913, 0x2913), (0x2a38, 0x2a38), (0x2b06, 0x2b06), (0x2b12, 0x2b13), (0x2b1c, 0x2b1c), (0x2b24, 0x2b24),
    (0x2c7c, 0x2c7c), (0x2c7f, 0x2c7f), (0x2dff, 0x2dff), (0x2e18, 0x2e18), (0xa69f, 0xa69f), (0xa7ff, 0xa7ff),
    (0xa92e, 0xa92e), (0xe000, 0xe000), (0xe002, 0xe05e), (0xe06a, 0xe0bd), (0xe0c8, 0xe0cc), (0xe0dc, 0xe0e6),
    (0xe0f3, 0xe0f5), (0xe106, 0xe106), (0xe109, 0xe10a), (0xe10c, 0xe10f), (0xe111, 0xe113), (0xe117, 0xe118),
    (0xe121, 0xe122), (0xe124, 0xe124), (0xe12a, 0xe15e), (0xe163, 0xe163), (0xe1c3, 0xe1c3), (0xe1d2, 0xe1df),
    (0xe1e1, 0xe2dc), (0xee01, 0xee07), (0xee09, 0xee0a), (0xee0c, 0xee12), (0xee14, 0xee14), (0xee17, 0xee17),
    (0xee1d, 0xee45), (0xee47, 0xee84), (0xee87, 0xeed6), (0xeed8, 0xeee1), (0xf6c3, 0xf6c3), (0xfeff, 0xfeff),
    (0x1f12f, 0x1f149), (0x1f16a, 0x1f16b), (0x1f850, 0x1f850), (0x1f852, 0x1f852),
)
# END GENERATED

_STARTS = tuple(a for a, _b in _INTER)
# Characters with no glyph of their own that must never take the font away from a line: control characters, a soft hyphen,
# the joiners, bidi marks and spaces of zero width, variation selectors, the byte order mark, the Unicode spaces.
_ALWAYS = ((0x09, 0x0A), (0x0D, 0x0D), (0xAD, 0xAD), (0x2000, 0x200F), (0x2028, 0x202F), (0x205F, 0x2064), (0x2066, 0x206F),
           (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF))
# A wide character counts this many Latin characters in a caption line: about 1.2 em in the fallback font it is drawn in
# (measured live: 7 Chinese characters are 840 px at 100 px) against 0.54 em for a Latin one.
WIDE_UNITS = 2.2
# How many emoji or symbols a line may have that Inter lacks and still keep the style's font (they may draw as a box).
SYMBOLS_KEPT = 2


@functools.lru_cache(maxsize=8192)
def _has(ch: str) -> bool:
    """Inter has a glyph for *ch*, or *ch* needs none."""
    cp = ord(ch)
    if any(a <= cp <= b for a, b in _ALWAYS):
        return True
    i = bisect.bisect_right(_STARTS, cp) - 1
    return i >= 0 and cp <= _INTER[i][1]


def font_covers(text: str) -> bool:
    """Whether Blender's bundled Inter has a glyph for every character of *text* (its real character map: Latin, Greek,
    Cyrillic, Vietnamese, the currency, punctuation and arrows it has...; the invisible format characters count as
    covered).  Anything else (CJK, Korean, Arabic, Hebrew, Hindi, Thai, most emoji) is not, and the text is then given no
    explicit font so that Blender's own fallback fonts draw it (a strip with a font set gets none)."""
    s = str(text)
    return s.isascii() or all(_has(c) for c in s)


def _symbol(ch: str) -> bool:
    """An emoji, a pictograph or another symbol (not a letter of any script)."""
    return unicodedata.category(ch)[0] == "S" or ord(ch) >= 0x1F000


def keeps_font(text: str) -> bool:
    """Whether a caption with *text* keeps the style's font (and its word highlight): Inter draws every character, or the
    only characters it lacks are at most :data:`SYMBOLS_KEPT` emoji or symbols (then they may draw as a box, as they did
    before #717, and the line stays Inter's).  A letter of an uncovered script, or more symbols, takes the font away."""
    s = str(text)
    if s.isascii():
        return True
    missing = 0
    for c in s:
        if not _has(c):
            if not _symbol(c):
                return False
            missing += 1
            if missing > SYMBOLS_KEPT:
                return False
    return True


def is_wide(ch: str) -> bool:
    """A character that is about one em wide: East Asian wide and full-width forms, symbols and emoji, **that Inter does
    not have** (a character Inter draws, like a degree sign, counts as one Latin character)."""
    if _has(ch):
        return False
    cp = ord(ch)
    return (unicodedata.east_asian_width(ch) in ("W", "F") or cp >= 0x1F000 or 0x2190 <= cp <= 0x2BFF
            or unicodedata.category(ch) == "So")


_UNSPACED = ((0x0E00, 0x0EFF), (0x1000, 0x109F), (0x1780, 0x17FF), (0x3040, 0x30FF), (0x3400, 0x4DBF),
             (0x4E00, 0x9FFF), (0xF900, 0xFAFF), (0xFF00, 0xFFEF), (0x20000, 0x2FA1F))


def is_unspaced(ch: str) -> bool:
    """A character of a script written without spaces between words: Chinese, Japanese (kana and kanji), Thai, Lao,
    Burmese, Khmer (a line of it can only be broken between characters)."""
    cp = ord(ch)
    return any(a <= cp <= b for a, b in _UNSPACED)


def has_unspaced(text: str) -> bool:
    """*text* holds a character of an unspaced script."""
    return any(is_unspaced(c) for c in str(text))


def units(text: str) -> float:
    """The length of *text* in Latin characters, for the width of a caption line.  A text that keeps the style's font is
    counted as it always was, by its ``len``.  A text drawn in the fallback font counts a wide character
    :data:`WIDE_UNITS` and a combining mark (a Thai vowel or tone mark, a diacritic written apart) 0."""
    s = str(text)
    if s.isascii() or keeps_font(s):
        return float(len(s))
    total = 0.0
    for c in s:
        if is_wide(c):
            total += WIDE_UNITS
        elif unicodedata.category(c) in ("Mn", "Me"):
            continue
        else:
            total += 1.0
    return total


def _chars(*codes: int) -> frozenset:
    return frozenset(chr(c) for c in codes)


# A line may not start with these: closing marks, the prolonged sound mark, small kana, Thai following vowels and signs.
_NO_START = _chars(0x3001, 0x3002, 0xFF0C, 0xFF0E, 0xFF01, 0xFF1F, 0xFF1A, 0xFF1B, 0x30FC, 0xFF09, 0x300D, 0x300F, 0x3011,
                   0x3015, 0x30FB, 0x2026, 0x2c, 0x2e, 0x21, 0x3f, 0x3b, 0x3a, 0x29, 0x5d,
                   0x3041, 0x3043, 0x3045, 0x3047, 0x3049, 0x3063, 0x3083, 0x3085, 0x3087, 0x308E,
                   0x30A1, 0x30A3, 0x30A5, 0x30A7, 0x30A9, 0x30C3, 0x30E3, 0x30E5, 0x30E7, 0x30EE,
                   0x0E30, 0x0E32, 0x0E33, 0x0E45, 0x0E46)
# ... and may not end with an opening bracket or a Thai leading vowel.
_NO_END = _chars(0x300C, 0x300E, 0x3010, 0x3014, 0xFF08, 0x28, 0x5b, 0x0E40, 0x0E41, 0x0E42, 0x0E43, 0x0E44)


def _sticks(ch: str) -> bool:
    """A character that cannot be separated from the one before it (a combining mark, a joiner)."""
    return unicodedata.category(ch) in ("Mn", "Me", "Mc") or ord(ch) in (0x200C, 0x200D)


def break_unspaced(text: str, limit: float) -> list[str]:
    """*text* (no spaces: one run of an unspaced script, or any word too long for a line) in pieces of at most *limit*
    :func:`units`, broken between characters, in ``ceil(units / limit)`` pieces of about the same length (the last is
    never a single character when it can be avoided).  A combining mark stays with its letter; a line does not start with
    a closing mark, a small kana or a Thai following vowel (it is pulled back to the line before, or the letter before it
    is moved down with it when the line before would then be too long) and does not end with an opening bracket or a Thai
    leading vowel (moved to the next line).  At least one character a piece."""
    s = str(text)
    if not s:
        return []
    total = units(s)
    limit = max(float(limit), 1.0)
    count = max(1, math.ceil(total / limit - 1e-9))
    pieces: list[str] = []
    cur = ""
    before = 0.0                                    # the units before the piece being made
    for ch in s:
        if cur and not _sticks(ch):
            mid = before + units(cur) + units(ch) / 2.0          # where the middle of this character lies
            if (len(pieces) < count - 1 and mid > total * (len(pieces) + 1) / count + 1e-6) or units(cur + ch) > limit + 1e-6:
                pieces.append(cur)
                before += units(cur)
                cur = ""
        cur += ch
    if cur:
        pieces.append(cur)
    for _ in range(4 * len(s) + 8):          # the rules for what may start and end a line, until nothing moves
        moved = False
        for i in range(len(pieces) - 1):
            a, b = pieces[i], pieces[i + 1]
            if b and b[0] in _NO_START:
                if units(a + b[0]) <= limit + 1e-6 or len(a) < 2:
                    pieces[i], pieces[i + 1] = a + b[0], b[1:]
                else:                       # too long to pull back: the letters before it go down with it
                    k = len(a) - 1
                    while k > 1 and a[k] in _NO_START:
                        k -= 1
                    pieces[i], pieces[i + 1] = a[:k], a[k:] + b
                moved = True
            elif a and a[-1] in _NO_END and len(a) > 1:
                pieces[i], pieces[i + 1] = a[:-1], a[-1] + b
                moved = True
        pieces = [p for p in pieces if p]
        if len(pieces) > 1 and len(pieces[-1]) == 1 and len(pieces[-2]) > 2 and pieces[-1] not in _NO_START:
            pieces[-2], pieces[-1] = pieces[-2][:-1], pieces[-2][-1] + pieces[-1]
            moved = True
        if not moved:
            break
    return pieces
