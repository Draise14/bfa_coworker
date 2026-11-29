# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Translate Captions in batches (#694): the part that needs no Blender.

A video can have thousands of captions (3,316 on a 2-hour episode), far more than one request to a model can
hold.  They are translated in **batches**:

* :func:`plan` cuts the captions into batches that each fit the engine's context (the request, the answer and the
  room for one retry all counted), with at most :data:`MAX_LINES` captions each, plus up to
  :data:`CONTEXT_LINES` captions before and after as "for context, do not translate" so a sentence that runs across
  the edge of a batch stays whole.  A request that cannot fit is never built: :class:`TooSmall` says why before
  anything is sent.
* every caption goes out with its **number** (its place in the whole list, from 1) and comes back under the same
  number: the answer is a JSON object ``{"rows": [["12", "<the caption's first words>", "<translation>"], ...]}``
  (an object, as every schema of the add-on; a bare list of rows is still read) checked by :mod:`ask_json`.  A line is matched to its caption by that number, never by its position, and it is only
  accepted when it passes its checks (#724): the words copied in ``src`` are the caption's own (a model that lost its
  place copies the words of another one), the length fits the caption, and no run of lines fits its neighbours better
  than its own captions (the model slid the lines by one).
* a line that fails is asked again, twice at most, as a small batch with its neighbours as context and its number named;
  a line still failing keeps its original text and is counted.  A translation that failed a check is never used.
  The stop callback is looked at before every request, the retries included.

:func:`run` does the whole job on any thread (it calls only the *ask* function it is given).
"""

from __future__ import annotations

__all__ = (
    "CONTEXT_LINES",
    "MAX_LINES",
    "TooSmall",
    "estimate_tokens",
    "messages_for",
    "plan",
    "run",
    "check_line",
    "salvage",
    "repeated",
    "salvage_pairs",
    "schema_for",
    "doubted",
    "scattered",
    "shifted",
    "similar",
    "src_ok",
    "summary_text",
)

import difflib
import json
import math
import re
import unicodedata
from typing import Any, Callable, Sequence

from . import ask_json as aj

MAX_LINES = 50              # captions in one request (a few seconds of speech each: about 3 minutes of video)
CONTEXT_LINES = 3           # captions before and after a batch, shown "for context, do not translate"
CONTEXT_CHARS = 200         # a context line is cut to this
DEFAULT_CONTEXT = 32768
INSTRUCTION_TOKENS = 900    # the request's own words (the example, the schema ask_json adds)
RETRY_TOKENS = 1000         # what a second try adds: the first answer (cut to 2,000 characters) and the errors
FIT = 0.8                   # of the context a request and its answer may fill (the estimate is rough)
PER_LINE_TOKENS = 6         # "[12] " and the line break in the request
SCHEMA_TOKENS = 0           # the schema is one list: it does not grow with the batch
KEY_TOKENS = 12             # ["12", "", ""], the quotes and the punctuation of one answer line
RETRY_ROUNDS = 2            # a line that failed a check is asked again this many times, then keeps its text
CLUSTER_GAP = 6             # failed lines this near each other are asked again together
EXPANSION = 2.0             # the translation may take this many times the tokens of the original
LANG_CONTEXT_SIZES = (4096, 8192, 16384, 32768, 65536, 131072, 262144)


def estimate_tokens(text: str) -> int:
    """A cautious token count of *text*: letters of the Latin alphabet at about 3 per token, any other character
    (CJK, Cyrillic, Arabic, emoji ...) at one token."""
    ascii_chars = sum(1 for c in text if ord(c) < 128)
    return int(ascii_chars / 3.0) + (len(text) - ascii_chars) + 1


def _clean(text: Any) -> str:
    return " ".join(str(text).split())


def _context_text(text: str) -> str:
    text = _clean(text)
    return text if len(text) <= CONTEXT_CHARS else text[:CONTEXT_CHARS].rstrip() + "..."


class TooSmall(Exception):
    """Not even one caption fits a request.  ``needed`` is the context (tokens) that would hold the smallest request,
    ``context`` the engine's, ``index`` the caption's place (0-based; -1 when the instructions alone do not fit)."""

    def __init__(self, message: str, needed: int, context: int, index: int) -> None:
        super().__init__(message)
        self.needed = needed
        self.context = context
        self.index = index


def _size_label(tokens: int) -> str:
    return "{:d}K".format(max(1, int(tokens) // 1024))


def _line_cost(text: str) -> int:
    return estimate_tokens(_clean(text)) + PER_LINE_TOKENS + SCHEMA_TOKENS


def _answer_cost(text: str) -> int:
    clean = _clean(text)
    anchor = estimate_tokens(" ".join(clean.split()[:SRC_WORDS]))          # the words copied next to the number
    return int(estimate_tokens(clean) * EXPANSION) + KEY_TOKENS + anchor


def _cost(texts: Sequence[str], batch: Sequence[int], before: Sequence[int], after: Sequence[int]) -> tuple[int, int]:
    """``(request tokens, answer tokens)`` of a batch with its context lines, retry room included in the request."""
    request = INSTRUCTION_TOKENS + RETRY_TOKENS
    request += sum(_line_cost(texts[i]) for i in batch)
    request += sum(estimate_tokens(_context_text(texts[i])) + 2 for i in list(before) + list(after))
    answer = 20 + sum(_answer_cost(texts[i]) for i in batch)
    return request, answer


def plan(texts: Sequence[str], context: int | None = None, max_lines: int = MAX_LINES,
         context_lines: int = CONTEXT_LINES) -> list[dict[str, Any]]:
    """The batches: ``[{"index", "first", "last", "before", "after", "lines", "request", "answer", "max_tokens"}]``
    (``first`` / ``last``: positions in *texts*, 0-based, inclusive; ``before`` / ``after``: the positions of the
    context lines; ``lines``: how many context lines each side the plan gave this batch, 0 when it dropped them to fit).  Every batch's request and answer, retry included, fit *context* (tokens; the default 32K when
    unknown).  Raises :class:`TooSmall` when a caption cannot fit even alone, before any request is made."""
    ctx = int(context) if context else DEFAULT_CONTEXT
    budget = int(ctx * FIT)
    out: list[dict[str, Any]] = []
    n = len(texts)

    def parts(start: int, end: int, lines: int) -> tuple[list[int], list[int], int, int]:
        before = list(range(max(0, start - lines), start))
        after = list(range(end, min(n, end + lines)))
        request, answer = _cost(texts, range(start, end), before, after)
        return before, after, request, answer

    start = 0
    while start < n:
        lines = context_lines
        if sum(parts(start, start + 1, lines)[2:]) > budget:
            lines = 0                                   # the context is what gives way first
            if sum(parts(start, start + 1, 0)[2:]) > budget:
                _too_small(texts, start, ctx, budget)
        end = start + 1
        while end < n and end - start < max_lines and sum(parts(start, end + 1, lines)[2:]) <= budget:
            end += 1
        out.append(_batch(texts, start, end, lines, ctx, len(out) + 1))
        start = end
    return out


def _batch(texts: Sequence[str], start: int, end: int, lines: int, ctx: int, index: int) -> dict[str, Any]:
    """The batch dict of the captions ``start`` .. ``end - 1`` with *lines* context lines each side."""
    n = len(texts)
    before = list(range(max(0, start - lines), start))
    after = list(range(end, min(n, end + lines)))
    request, answer = _cost(texts, range(start, end), before, after)
    room = ctx - request - 100
    return {"index": index, "first": start, "last": end - 1, "before": before, "after": after, "lines": lines,
            "request": request, "answer": answer, "max_tokens": max(answer, min(int(answer * 1.5) + 64, room))}


def _too_small(texts: Sequence[str], index: int, ctx: int, budget: int) -> None:
    """Raise :class:`TooSmall` for the caption at *index*: what is true and what to do."""
    request, answer = _cost(texts, [index], [], [])
    need_ctx = int((request + answer) / FIT) + 1
    if need_ctx > LANG_CONTEXT_SIZES[-1]:
        raise TooSmall("Caption {:,d} is too long to translate: it alone is about {:,d} characters. Shorten or split "
                       "that caption and try again.".format(index + 1, len(_clean(texts[index]))),
                       need_ctx, ctx, index)
    size = next(s for s in LANG_CONTEXT_SIZES if s >= need_ctx)
    raise TooSmall(
        "The context window used here ({:s}; it is the Local model's setting, and Remote is sized by the same one) "
        "is too small to translate captions: even one caption (number {:,d}) with "
        "the instructions and room for its answer needs about {:,d} tokens and the window allows {:,d}. Use a model "
        "with a context window of at least {:s} (for Local LLM: Preferences > Add-ons > Coworker, Context Window; "
        "stop the model, pick the size, start it again).".format(
            _size_label(ctx), index + 1, request + answer, budget, _size_label(size)),
        need_ctx, ctx, index)


# -- the request ------------------------------------------------------------------------------------------

SRC_CHARS = 2               # ... for an unspaced script, this many characters (the whole caption when it is shorter)
SRC_WORDS = 3               # the words of its caption the model copies next to each number (the anchor)
LENGTH_FLOOR = 25           # a translation may always be this long
LENGTH_PER_CHAR = 3         # ... and 3 times its original plus LENGTH_EXTRA characters
LENGTH_EXTRA = 12
SHORT_FROM = 20             # an original of this many characters or more has a lower bound too
SHORT_RATIO = 0.15          # ... a translation shorter than this part of it is suspect
SHIFT_RUN = 3               # this many consecutive lines that fit a neighbour better mark a shift
SHIFT_MARGIN = 0.3          # how much better (see :func:`_fit`): 0 doubted 8 right lines of 2,010, 0.3 none (#724)
REPEAT_CHARS = 12           # the same translation (this long) under two different captions is suspect
SIMILAR_CHARS = 14          # only translations this long are compared
SIMILAR_RATIO = 0.8         # two translations this much alike (as text) under two captions that are not alike are suspect
SIMILAR_ORIGINAL = 0.6      # ... two captions less alike than this
SCATTER_DEV = 0.7           # a translation whose length (as a ratio to its caption's) is this far (log) from the batch's usual
SCATTER_NEED = 2            # ... with this many more such lines
SCATTER_WINDOW = 3          # ... within this many lines of it, is a line out of place (a sentence merged, its neighbours left short)
SCATTER_MIN_LINES = 8       # a batch with fewer lines has no "usual" length
WIDEN = 3                   # a doubted line also sends the lines this near it back (a merge or a slide runs over several)

_WORD = re.compile(r"\w+", re.U)


def line_limit(original: str) -> int:
    """The longest translation of a caption that is accepted.  It scales for a short caption: a two-word caption cannot
    carry a whole sentence (``max(3 x original, original + 80)`` let one through, #724).  A caption in a script that writes a
    word in one or two characters (:func:`_dense`) is allowed twice as much per character: Chinese into English runs 3 to 5 times."""
    n = len(_clean(original))
    return max(LENGTH_FLOOR, LENGTH_PER_CHAR * (2 if _dense(original) else 1) * n + LENGTH_EXTRA)


def line_floor(original: str) -> int:
    """The shortest translation of a caption that is accepted (0: no lower bound for a short caption)."""
    n = len(_clean(original))
    return int(n * SHORT_RATIO) if n >= SHORT_FROM else 0


_DENSE = re.compile("[฀-๿ᄀ-ᇿ぀-ヿ㐀-䶿一-鿿가-힯豈-﫿]")


def _dense(text: str) -> bool:
    """Whether *text* is mostly in a script that writes a word in one or two characters (Chinese, Japanese, Korean, Thai):
    its translation of an English piece can be a quarter of the length."""
    chars = [c for c in text if not c.isspace()]
    return bool(chars) and len(_DENSE.findall(text)) * 2 > len(chars)


_MARKS = "Mn"
_APOSTROPHE = re.compile(r"(?<=\w)['\u2019\u02bc\u2018`](?=\w)")
_DIGIT_GROUP = re.compile(r"(?<=\d)[,\u066c\u2009\u202f\u00a0](?=\d)")


def _fold(text: str) -> str:
    """*text* as it is compared for an anchor: Unicode NFKC (full-width forms, ligatures), no combining marks (Arabic vowel
    marks, accents), every decimal digit as 0-9, no digit group separator (``1,000`` = ``1000``), no apostrophe inside a word
    (``don't`` = ``dont`` = ``don\u2019t``; a contraction is not expanded), without case."""
    text = unicodedata.normalize("NFKC", str(text))
    text = "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != _MARKS)
    text = "".join(str(unicodedata.decimal(c)) if c.isdecimal() and not c.isascii() else c for c in text)
    return _APOSTROPHE.sub("", _DIGIT_GROUP.sub("", _clean(text).casefold()))


def _words(text: str) -> list[str]:
    return _WORD.findall(_fold(text))


def _letters(text: str) -> str:
    """*text* folded with every space and punctuation mark removed (for a script that is not written with spaces)."""
    return "".join(c for c in _fold(text) if c.isalnum())


def src_ok(original: str, src: Any) -> bool:
    """Whether *src* (what the model copied next to a number) is the start of caption *original*: its words, compared
    without case, spacing, punctuation, accents or digit separators, are the first words of the caption (at most
    :data:`SRC_WORDS` are compared, and at least two, or all there are in a shorter caption, must have been copied).  A
    ``[12] `` the model copied from the request line is ignored.  A caption in an unspaced script (Chinese, Japanese, Thai:
    one long "word") is compared as characters: the copy, with its spaces and punctuation removed, is a prefix of the caption
    (at least :data:`SRC_CHARS` characters, or the whole caption when it is shorter).  A model that lost its place copies the
    words of another caption here."""
    if not isinstance(src, str):
        return False
    m = _PREFIX.match(src)
    if m and not _PREFIX.match(original):
        src = src[m.end():]
    if _dense(original):
        want, got = _letters(original), _letters(src)
        if not want:
            return True
        return len(got) >= min(len(want), SRC_CHARS) and want.startswith(got[:len(want)])
    want = _words(original)[:SRC_WORDS]
    if not want:
        return True
    got = _words(src)[:SRC_WORDS]
    need = min(len(want), 2)
    return len(got) >= need and got[:len(want)] == want[:len(got)]


def check_line(original: str, src: Any, text: str) -> str:
    """Why a translation of *original* cannot be used, or ``""``: ``src`` (the copied words are not this caption's: the
    model lost its place), ``empty``, ``long`` or ``short`` (a length no translation of it has)."""
    if not src_ok(original, src):
        return "src"
    if not text.strip():
        return "empty"
    n = len(text)
    if n > line_limit(original):
        return "long"
    if n < line_floor(original) // (4 if _dense(text) else 1):
        return "short"
    return ""


def schema_for(numbers: Sequence[int], limits: dict[int, int] | None = None) -> dict[str, Any]:
    """The answer's schema: an object ``{"rows": [...]}`` (an object root, as OpenAI-style structured output wants and every
    other schema of the add-on has) whose list holds exactly as many rows as numbers, each row ``["12", "<the caption's first
    words copied>", "<its translation>"]``: the number, the anchor and the translation.  Which numbers came back, the anchors
    and the lengths are checked by :func:`_ask_batch`, so that a failed line can be asked again alone.  The schema does not
    grow with the batch, so a request does not either.  *limits* is no longer used (the length is a check, not a grammar:
    a grammar that cuts the text at its limit would write a cut translation)."""
    count = len(list(numbers))
    rows = {"type": "array", "minItems": count, "maxItems": count,
            "items": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "string"}}}
    return {"type": "object", "properties": {"rows": rows}, "required": ["rows"], "additionalProperties": False}


EXAMPLE = ("Example: the sentence \"I think we should go to the store now.\" cut over three numbers\n"
           "[7] I think we should\n[8] go to the\n[9] store now.\n"
           "is answered with the rows [\"7\", \"I think we\", <only the translation of \"I think we should\">], "
           "[\"8\", \"go to the\", <only the translation of \"go to the\">], "
           "[\"9\", \"store now.\", <only the translation of \"store now.\">]: each piece under its own "
           "number, none merged with another, none empty, even when the order of the words in the new language would put a "
           "word in another piece.")


def messages_for(texts: Sequence[str], batch: dict[str, Any], language: str, source: str = "",
                 failed: Sequence[int] = (), again: Sequence[int] = ()) -> list[dict[str, Any]]:
    """The request for one batch (the numbers are the captions' places in the whole list, from 1).  *failed*: numbers whose
    earlier answer did not match their line (a second try says so); *again*: numbers only a guess over the whole batch doubted
    (their answer may have been right: they are asked again in neutral words)."""
    lines = ["Translate the numbered captions below {:s}into {:s}. They are consecutive captions of one video, shown on "
             "screen one after the other: each numbered line is a PIECE of a sentence and is on screen at its own time, "
             "so the sentence is often cut over several numbers. Translate ONLY the words of each line and keep them "
             "under that line's number. Keep names and wording consistent.".format(
                 "from {:s} ".format(source) if source else "", language), "", EXAMPLE, ""]
    if failed:
        lines += ["Your earlier answer put the wrong text under number{:s} {:s}: take each of these from its own line "
                  "only.".format("" if len(failed) == 1 else "s", ", ".join(str(n) for n in failed)), ""]
    if again:
        lines += ["Translate these lines again, each on its own: number{:s} {:s}.".format(
            "" if len(again) == 1 else "s", ", ".join(str(n) for n in again)), ""]
    if batch["before"]:
        lines.append("For context, do not translate (these come just before):")
        lines += ["- " + _context_text(texts[i]) for i in batch["before"]]
        lines.append("")
    lines.append("Captions to translate:")
    lines += ["[{:d}] {:s}".format(i + 1, _clean(texts[i])) for i in range(batch["first"], batch["last"] + 1)]
    if batch["after"]:
        lines.append("")
        lines.append("For context, do not translate (these come just after):")
        lines += ["- " + _context_text(texts[i]) for i in batch["after"]]
    first, last = batch["first"] + 1, batch["last"] + 1
    lines += ["", "Reply with one JSON object {{\"rows\": [...]}} holding one row for every number from {:d} to {:d}, in "
                  "order: [\"number\", the first {:d} words of that line copied exactly, its translation (only that line's "
                  "words, never empty)]. Nothing for the context lines. Keep names, numbers, code and placeholders as they "
                  "are. No notes.".format(first, last, SRC_WORDS)]
    return [{"role": "user", "content": "\n".join(lines)}]


_PREFIX = re.compile(r"^\s*\[(\d+)\]\s*")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_STR = r'"((?:[^"\\]|\\.)*)"'
_ITEM = re.compile(r'\[\s*"?(\d+)"?\s*,\s*' + _STR + r'\s*,\s*' + _STR + r'\s*\]')


def _line_value(value: Any, number: int = 0, original: str = "") -> str:
    """A translation as it is written in: no control character (a NUL cuts text off in Blender), the ``[number]`` the
    model may have put in front removed when it is the one we sent and the caption did not start with it."""
    if not isinstance(value, str):
        return ""
    value = _CONTROL.sub("", value.replace("\t", " ").replace("\r", ""))
    m = _PREFIX.match(value)
    if m and number and int(m.group(1)) == number and not _PREFIX.match(original or ""):
        value = value[m.end():]
    return value.strip()


def _pairs_of(items: Any, want: set[int], texts: Sequence[str] | None) -> dict[int, tuple[str, str]]:
    """``{number: (src, text)}`` of the usable rows in ``{"rows": [...]}`` or a bare list (a row is ``[number, src, text]``; the first one for a number;
    a number not asked, a row of another shape or an empty text is ignored)."""
    out: dict[int, tuple[str, str]] = {}
    if isinstance(items, dict):                         # {"rows": [...]}; a bare list of rows is read as well
        items = items.get("rows")
    for it in items if isinstance(items, list) else ():
        if not isinstance(it, list) or len(it) != 3 or not all(isinstance(x, (str, int)) for x in it):
            continue
        try:
            n = int(str(it[0]).strip())
        except ValueError:
            continue
        if n in want and n not in out and isinstance(it[1], str):
            v = _line_value(it[2], n, texts[n - 1] if texts else "")
            if v:
                out[n] = (it[1], v)
    return out


def salvage_pairs(text: str, numbers: Sequence[int], texts: Sequence[str] | None = None) -> dict[int, tuple[str, str]]:
    """What can be used from an answer that failed its check: ``{number: (src, text)}`` for the numbers asked, the rest
    ignored.  The candidate list with the most usable lines wins; an answer cut off at the length limit has no complete
    JSON, so its complete rows are taken too."""
    want = set(numbers)
    best: dict[int, tuple[str, str]] = {}
    for cand in aj.extract_candidates(text):
        got = _pairs_of(cand, want, texts)
        if len(got) > len(best):
            best = got
    found: dict[int, tuple[str, str]] = {}
    for m in _ITEM.finditer(re.sub(r"<think>.*?</think>", "", str(text), flags=re.S)):
        n = int(m.group(1))
        if n in want and n not in found:
            try:
                src, t = json.loads('"' + m.group(2) + '"'), json.loads('"' + m.group(3) + '"')
            except ValueError:
                continue
            v = _line_value(t, n, texts[n - 1] if texts else "")
            if v:
                found[n] = (src, v)
    return found if len(found) > len(best) else best


def salvage(text: str, numbers: Sequence[int], texts: Sequence[str] | None = None) -> dict[int, str]:
    """:func:`salvage_pairs` without the anchors: ``{number: text}``."""
    return {n: t for n, (_s, t) in salvage_pairs(text, numbers, texts).items()}


# -- the checks over a batch ------------------------------------------------------------------------------

def _signature(text: str) -> set[str]:
    """What of a caption's words survives a translation: numbers and words with a digit, capitalised words that are not
    the first of the text (names), and words of 4 letters or more in Latin letters that a language shares (a loan word)."""
    words = _clean(text).split()
    out: set[str] = set()
    for i, w in enumerate(words):
        core = "".join(re.findall(r"\w", w))
        if not core:
            continue
        low = core.casefold()
        if any(c.isdigit() for c in core):
            out.add(low)
        elif core[0].isupper() and i > 0 and len(core) > 1:
            out.add(low)
        elif len(core) >= 4 and core.isascii():
            out.add(low)
    return out


def _fit(translation: str, original: str, ratio0: float) -> float:
    """How well *translation* fits *original*: words that survive in both (each counts 2), less how far the lengths' ratio
    is from the batch's usual one (*ratio0*, a log)."""
    shared = len(_signature(translation) & _signature(original))
    ratio = math.log((len(_clean(translation)) + 4.0) / (len(_clean(original)) + 4.0))
    return 2.0 * shared - abs(ratio - ratio0)


def shifted(texts: Sequence[str], got: dict[int, str]) -> set[int]:
    """The numbers of *got* (``{number: translation}``) that sit in a run of :data:`SHIFT_RUN` or more lines each of which
    fits its next (or its previous) caption better than its own: the model slid the lines by one (#724)."""
    if len(got) < SHIFT_RUN:
        return set()
    ratios = sorted(math.log((len(_clean(t)) + 4.0) / (len(_clean(texts[n - 1])) + 4.0)) for n, t in got.items())
    ratio0 = ratios[len(ratios) // 2]
    direction: dict[int, int] = {}
    for n, t in got.items():
        own = _fit(t, texts[n - 1], ratio0)
        for d in (1, -1):
            if 0 <= n - 1 + d < len(texts) and _fit(t, texts[n - 1 + d], ratio0) > own + SHIFT_MARGIN:
                direction[n] = d
                break
    marked: set[int] = set()
    for d in (1, -1):
        run: list[int] = []
        for n in sorted(got) + [0]:
            if n and direction.get(n) == d and (not run or n == run[-1] + 1):
                run.append(n)
                continue
            if len(run) >= SHIFT_RUN:
                marked.update(run)
            run = [n] if n and direction.get(n) == d else []
    return marked


def repeated(texts: Sequence[str], got: dict[int, str]) -> set[int]:
    """The numbers of *got* whose translation (at least :data:`REPEAT_CHARS` characters, without case or punctuation) is also
    the translation of a caption with other words: a sentence put under two numbers (#724).  Two captions with the same
    words (a speaker who says it twice) may have the same translation."""
    groups: dict[str, list[int]] = {}
    for n, t in got.items():
        key = " ".join(_words(t))
        if len(key) >= REPEAT_CHARS:
            groups.setdefault(key, []).append(n)
    out: set[int] = set()
    for numbers in groups.values():
        if len({" ".join(_words(texts[n - 1])) for n in numbers}) > 1:
            out.update(numbers)
    return out


def similar(texts: Sequence[str], got: dict[int, str]) -> set[int]:
    """The numbers of *got* whose translation is nearly the translation of another caption that is not like theirs: the
    model put a sentence it had translated ahead under an earlier number too (#724).  Captions that are alike
    (a speaker who repeats a phrase with one word changed) may have alike translations."""
    items = [(n, " ".join(_words(t))) for n, t in got.items()]
    items = [(n, t) for n, t in items if len(t) >= SIMILAR_CHARS]
    out: set[int] = set()
    originals = {n: " ".join(_words(texts[n - 1])) for n, _t in items}
    for i, (a, ta) in enumerate(items):
        for b, tb in items[i + 1:]:
            sm = difflib.SequenceMatcher(None, ta, tb)
            if sm.real_quick_ratio() < SIMILAR_RATIO or sm.quick_ratio() < SIMILAR_RATIO or sm.ratio() < SIMILAR_RATIO:
                continue
            if difflib.SequenceMatcher(None, originals[a], originals[b]).ratio() < SIMILAR_ORIGINAL:
                out.update((a, b))
    return out


def scattered(texts: Sequence[str], got: dict[int, str]) -> set[int]:
    """The numbers of *got* whose translation is far longer or shorter than its caption's ratio in this batch says, with
    other such lines close by: a sentence merged under one number leaves its neighbours short (#724)."""
    if len(got) < SCATTER_MIN_LINES:
        return set()
    ratios = {n: math.log((len(_clean(t)) + 4.0) / (len(_clean(texts[n - 1])) + 4.0)) for n, t in got.items()}
    usual = sorted(ratios.values())[len(ratios) // 2]
    odd = {n for n, r in ratios.items() if abs(r - usual) > SCATTER_DEV}
    return {n for n in odd if sum(1 for m in odd if m != n and abs(m - n) <= SCATTER_WINDOW) >= SCATTER_NEED}


def doubted(texts: Sequence[str], got: dict[int, str]) -> set[int]:
    """Every number of *got* that one of the guesses over a batch doubts (:func:`shifted`, :func:`repeated`,
    :func:`similar`, :func:`scattered`), and the lines within :data:`WIDEN` of them (a slide or a merge runs over several)."""
    found = shifted(texts, got) | repeated(texts, got) | similar(texts, got) | scattered(texts, got)
    out = set(found)
    for n in found:
        out.update(m for m in range(n - WIDEN, n + WIDEN + 1) if m in got)
    return out


# -- the job ----------------------------------------------------------------------------------------------

def _count_retry(answer: Any, res: dict[str, Any]) -> None:
    if getattr(answer, "attempts", 1) > 1:
        res["requests"] += 1
        res["retries"] += 1


def _halt(res: dict[str, Any], stop: Callable[[], bool] | None) -> bool:
    """Whether the job is stopped: the callback is looked at before every request (the retries too), and the answer is
    kept in ``res["stopped"]`` so that every loop above ends."""
    if res["stopped"] or (stop is not None and stop()):
        res["stopped"] = True
    return res["stopped"]


def _ask_batch(texts: Sequence[str], ask: Callable[..., Any], b: dict[str, Any], language: str, source: str,
               res: dict[str, Any], failed: Sequence[int] = (), guess: bool = True, again: Sequence[int] = (),
               stop: Callable[[], bool] | None = None, doubts: set[int] | None = None) -> dict[int, str]:
    """One batch asked: ``{number: translation}`` of the lines that passed every check (:func:`check_line`; the anchor of
    each is its own caption's words) and, when *guess*, the guesses over the batch (:func:`doubted`: they can doubt a right
    line, so the last try does without them).  *failed* / *again*: the numbers the request names (see :func:`messages_for`).
    *doubts* (a set, emptied and filled here): the numbers that passed their checks and that only a guess sent back.
    Nothing is sent, and ``{}`` returned, when *stop* says so.  Raises :class:`ask_json.Unavailable` when the engine gave
    no answer."""
    if doubts is not None:
        doubts.clear()
    if _halt(res, stop):
        return {}
    numbers = [i + 1 for i in range(b["first"], b["last"] + 1)]
    res["requests"] += 1
    try:
        answer = ask(messages_for(texts, b, language, source, failed, again), schema_for(numbers), name="translation",
                     max_tokens=b["max_tokens"])
    except aj.AskFailed as ex:
        res["requests"] += 1
        res["retries"] += 1
        pairs = salvage_pairs(ex.text, numbers, texts)
    else:
        _count_retry(answer, res)
        pairs = _pairs_of(answer.value, set(numbers), texts)
    good = {n: t for n, (src, t) in pairs.items() if not check_line(texts[n - 1], src, t)}
    res["rejected_lines"] += len(pairs) - len(good)
    for n in doubted(texts, good) if guess else ():
        good.pop(n)
        if doubts is not None:
            doubts.add(n)
        res["rejected_lines"] += 1
        res["shifted"] += 1
    return good


def _clusters(numbers: Sequence[int], gap: int = CLUSTER_GAP, most: int = MAX_LINES) -> list[tuple[int, int]]:
    """The failed *numbers* as ranges ``(first, last)`` (numbers, inclusive): failures at most *gap* lines apart share one
    range, a range is at most *most* lines."""
    out: list[tuple[int, int]] = []
    for n in sorted(numbers):
        if out and n - out[-1][1] <= gap and n - out[-1][0] < most:
            out[-1] = (out[-1][0], n)
        else:
            out.append((n, n))
    return out


def _again(texts: Sequence[str], ask: Callable[..., Any], todo: Sequence[int], language: str, source: str, ctx: int,
           index: int, res: dict[str, Any], guess: bool = True, lines: int = CONTEXT_LINES,
           stop: Callable[[], bool] | None = None, guessed: set[int] | None = None) -> dict[int, str]:
    """The lines *todo* (numbers that failed a check) asked again as small batches, each range of near ones with its
    neighbours (*lines* of them: none when the plan dropped the context to fit) as context and the failed numbers named.
    Those in *guessed* (only a guess over the batch doubted them) are asked in neutral words, the others are told their
    earlier answer was wrong; *guessed* is brought up to date.  Only the answers for *todo* are taken.  Ends, with what it
    has, when *stop* says so before a request."""
    out: dict[int, str] = {}
    guessed = set() if guessed is None else guessed
    for lo, hi in _clusters(todo):
        if _halt(res, stop):
            break
        sub = _batch(texts, lo - 1, hi, lines, ctx, index)
        mine = [n for n in todo if lo <= n <= hi]
        res["retries"] += 1
        doubts: set[int] = set()
        got = _ask_batch(texts, ask, sub, language, source, res, failed=[n for n in mine if n not in guessed],
                         again=[n for n in mine if n in guessed], guess=guess, stop=stop, doubts=doubts)
        guessed.difference_update(mine)
        guessed.update(n for n in mine if n in doubts)
        out.update({n: got[n] for n in mine if n in got})
    return out


def _ask_checked(texts: Sequence[str], ask: Callable[..., Any], b: dict[str, Any], language: str, source: str,
                 res: dict[str, Any], ctx: int, stop: Callable[[], bool] | None = None) -> dict[int, str]:
    """A batch asked, and the lines that failed a check asked again (small batches, the failed numbers named, the context
    the plan gave this batch), up to :data:`RETRY_ROUNDS` rounds: ``{number: translation}`` of the lines that passed.  The
    others are the caller's to keep as they are.  The guesses over a batch (a run of lines that fit the next caption better,
    one translation under two captions ...) send a line back, but are not used on the last round: a line the model gives
    twice with its own words copied right is not kept for a guess.  *stop* is looked at before every request: when it says
    so, ``res["stopped"]`` is set and what passed so far is returned."""
    numbers = [i + 1 for i in range(b["first"], b["last"] + 1)]
    lines = b.get("lines", CONTEXT_LINES)          # a plan that dropped the context to fit keeps it dropped
    doubts: set[int] = set()
    got = _ask_batch(texts, ask, b, language, source, res, stop=stop, doubts=doubts)
    guessed = set(doubts)
    for _round in range(RETRY_ROUNDS):
        last = _round == RETRY_ROUNDS - 1
        todo = [n for n in numbers if n not in got]
        if not todo or res["stopped"]:
            break
        try:
            got.update(_again(texts, ask, todo, language, source, ctx, b["index"], res, guess=not last, lines=lines,
                              stop=stop, guessed=guessed))
        except aj.Unavailable:
            if not got:
                raise
            break                   # the lines that are right stay; the next request says whether the engine is gone
    return got


def run(texts: Sequence[str], ask: Callable[..., Any], *, language: str, source: str = "",
        context: int | None = None, should_stop: Callable[[], bool] | None = None,
        progress: Callable[[int, int, int, int], None] | None = None,
        max_lines: int = MAX_LINES) -> dict[str, Any]:
    """Translate *texts* in batches with *ask* (``ask(messages, schema, name=, max_tokens=) -> Result``).

    Returns ``{"translations": {position: text}, "kept": [positions], "failed": [positions], "batches", "done",
    "retries", "requests", "stopped", "error", "total", "rejected_lines", "shifted"}``: *kept* are the captions in the
    batches that ran for which no answer passed its checks, also after the retries (they keep their text; they are
    counted), *failed* those of a batch that gave nothing at all; ``done`` counts the batches that ran.  *should_stop* is
    looked at before every batch and before every request, the retries included: a batch stopped in the middle counts as
    run, keeps what passed, and its other captions keep their text without being listed in *kept* (they were not asked).
    *progress(batch, batches, captions_done, total)* is called before each batch.  Raises :class:`TooSmall` (nothing was
    sent).  A batch the engine does not answer is asked once more in two halves (a request the server found too big); if
    that fails too the job ends: ``error`` says why, what is translated so far stays."""
    stop = should_stop or (lambda: False)
    ctx = int(context) if context else DEFAULT_CONTEXT
    batches = plan(texts, context, max_lines)
    total = len(texts)
    res: dict[str, Any] = {"translations": {}, "kept": [], "failed": [], "batches": len(batches), "done": 0,
                           "retries": 0, "requests": 0, "stopped": False, "error": "", "total": total, "halved": 0,
                           "rejected_lines": 0, "shifted": 0}
    captions_done = 0
    for b in batches:
        if stop():
            res["stopped"] = True
            break
        if progress:
            progress(b["index"], len(batches), captions_done, total)
        numbers = [i + 1 for i in range(b["first"], b["last"] + 1)]
        try:
            try:
                got = _ask_checked(texts, ask, b, language, source, res, ctx, stop)
            except aj.Unavailable as first:
                if len(numbers) < 2:
                    raise
                mid = b["first"] + len(numbers) // 2
                got = {}
                res["halved"] += 1
                for lo, hi in ((b["first"], mid), (mid, b["last"] + 1)):
                    sub = _batch(texts, lo, hi, b.get("lines", CONTEXT_LINES), ctx, b["index"])
                    try:
                        got.update(_ask_checked(texts, ask, sub, language, source, res, ctx, stop))
                        if res["stopped"]:
                            break
                    except aj.Unavailable as second:
                        raise aj.Unavailable("The model gave no answer for batch {:d} of {:d}, also when it was asked in "
                                             "two halves of {:d} captions: the engine may have stopped, or the server "
                                             "found the request too big ({:s}).".format(
                                                 b["index"], len(batches), len(numbers) // 2, str(first))) from second
        except aj.Unavailable as ex:
            res["error"] = str(ex)
            break
        for n in numbers:
            if n in got:
                res["translations"][n - 1] = got[n]
            elif not res["stopped"]:                # a line not asked because of Stop is not a line that did not match
                res["kept"].append(n - 1)
                if not got:
                    res["failed"].append(n - 1)
        res["done"] += 1
        captions_done += len(numbers)
        if res["stopped"]:
            break
    return res


def summary_text(res: dict[str, Any], language: str, written: int | None = None) -> str:
    """The one report line: ``Translated 3,290 of 3,316 captions to Spanish in 67 batches; 26 keep their text because the
    answer did not match their line (listed in the console).``  (One says "1 keeps its text because the answer did not match
    its line".)  When the job was stopped or ended early the line says how many batches ran and how many captions keep their
    text.  *written*: how many were really written (when fewer than the model gave)."""
    total = int(res["total"])
    n = len(res["translations"]) if written is None else int(written)
    batches = "{:d} batch{:s}".format(res["done"], "" if res["done"] == 1 else "es")
    if res.get("stopped") or res.get("error"):
        head = "{:s} after {:d} of {:d} batches: translated {:,d} of {:,d} captions to {:s}".format(
            "Stopped" if res.get("stopped") else "Ended early", res["done"], res["batches"], n, total, language)
        return head + "; the other {:,d} keep their text.".format(total - n) + (
            " " + res["error"] if res.get("error") else "")
    line = "Translated {:,d} of {:,d} captions to {:s} in {:s}".format(n, total, language, batches)
    kept = len(res["kept"])
    if kept:
        line += "; {:,d} keep{:s} {:s} text because the answer did not match {:s} (listed in the console)".format(
            kept, "s" if kept == 1 else "", "its" if kept == 1 else "their", "its line" if kept == 1 else "their line")
    return line + "."
