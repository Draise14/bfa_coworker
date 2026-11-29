# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Which characters the bundled font draws, and how wide text is (#717, from #716); no ``bpy``.

A text strip with a font set explicitly draws only that font's glyphs: with Blender's bundled Inter set, Chinese,
Japanese, Korean, Arabic, Hebrew, Hindi, Thai and some emoji come out as empty boxes.  A strip with no font set is
drawn by Blender's fallback fonts (DejaVu Sans Mono first, then Noto fonts for those scripts), which have them.  So a
strip gets the style's font only when :func:`font_covers` says the font surely has every character of its text.

Also here, for the hook title of a short and for the captions alike: :func:`is_wide` (a character about an em wide),
:func:`is_unspaced` (a script written without spaces between words) and :func:`units` (a text's length in the
"characters" a caption line is counted in, a wide one counting more than a Latin one).
"""

from __future__ import annotations

__all__ = (
    "WIDE_UNITS",
    "break_unspaced",
    "font_covers",
    "is_unspaced",
    "is_wide",
    "has_unspaced",
    "units",
)

import unicodedata

# What Inter surely has (a tab and a line break need no glyph): Latin (Basic, Latin-1, Extended-A), the Vietnamese letters (seen live: they draw), Greek,
# Cyrillic and general punctuation (quotes, dashes, the ellipsis).
_COVERED = ((0x09, 0x0A), (0x0D, 0x0D), (0x20, 0x7E), (0xA0, 0x17F), (0x1A0, 0x1A1), (0x1AF, 0x1B0), (0x300, 0x301), (0x303, 0x303),
            (0x309, 0x309), (0x323, 0x323), (0x370, 0x3FF), (0x400, 0x4FF), (0x1EA0, 0x1EF9), (0x2000, 0x206F))
# A wide character counts this many Latin characters in a caption line: about 1.2 em in the fallback font it is drawn in
# (measured live: 7 Chinese characters are 840 px at 100 px) against 0.54 em for a Latin one.
WIDE_UNITS = 2.2


def font_covers(text: str) -> bool:
    """Whether Blender's bundled Inter surely has a glyph for every character of *text*: Latin (with Latin-1,
    Extended-A and the Vietnamese letters), Greek, Cyrillic, general punctuation (quotes, dashes, the ellipsis), digits
    and spaces.  A conservative test: anything else (CJK, Korean, Arabic, Hebrew, Hindi, Thai, emoji, symbols) is "not
    sure", and the text is then given no explicit font so that Blender's own fallback fonts draw it (a strip with a
    font set gets none)."""
    return all(any(a <= ord(c) <= b for a, b in _COVERED) for c in str(text))


def is_wide(ch: str) -> bool:
    """A character that is about one em wide: East Asian wide and full-width forms, symbols and emoji."""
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
    """The length of *text* in Latin characters, for the width of a caption line: a Latin character is 1 (so a Latin
    text is its ``len``), a wide one :data:`WIDE_UNITS`, a combining mark (a Thai vowel or tone mark, a diacritic written
    apart) 0."""
    total = 0.0
    for c in str(text):
        if is_wide(c):
            total += WIDE_UNITS
        elif unicodedata.category(c) in ("Mn", "Me"):
            continue
        else:
            total += 1.0
    return total


def break_unspaced(text: str, limit: float) -> list[str]:
    """*text* (no spaces: one run of an unspaced script, or any word too long for a line) in pieces of at most *limit*
    :func:`units`, broken between characters; a combining mark or a Thai vowel or tone mark (a character that cannot start
    a line) stays with the character before it.  At least one character a piece."""
    pieces: list[str] = []
    cur = ""
    for ch in str(text):
        sticks = unicodedata.category(ch) in ("Mn", "Me", "Mc") or ord(ch) in (0x200C, 0x200D)
        if cur and not sticks and units(cur + ch) > limit:
            pieces.append(cur)
            cur = ""
        cur += ch
    if cur:
        pieces.append(cur)
    return pieces

