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
  number: the answer is a JSON object ``{"12": "...", "13": "..."}`` checked by :mod:`ask_json` (a missing or an
  extra number fails the check and the batch is asked once more).  A line is matched to its caption by that number,
  never by its position.
* a line still missing after the retry keeps its original text and is counted; the batch's other lines are used.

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
    "salvage",
    "schema_for",
    "summary_text",
)

import json
import re
from typing import Any, Callable, Sequence

from . import ask_json as aj

MAX_LINES = 50              # captions in one request (a few seconds of speech each: about 3 minutes of video)
CONTEXT_LINES = 3           # captions before and after a batch, shown "for context, do not translate"
CONTEXT_CHARS = 200         # a context line is cut to this
DEFAULT_CONTEXT = 32768
INSTRUCTION_TOKENS = 450    # the request's own words
RETRY_TOKENS = 1000         # what a second try adds: the first answer (cut to 2,000 characters) and the errors
FIT = 0.8                   # of the context a request and its answer may fill (the estimate is rough)
PER_LINE_TOKENS = 6         # "[12] " and the line break in the request
SCHEMA_TOKENS = 14          # the schema names every number once
KEY_TOKENS = 8              # a key, its quotes and the punctuation in the answer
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
    return int(estimate_tokens(_clean(text)) * EXPANSION) + KEY_TOKENS


def _cost(texts: Sequence[str], batch: Sequence[int], before: Sequence[int], after: Sequence[int]) -> tuple[int, int]:
    """``(request tokens, answer tokens)`` of a batch with its context lines, retry room included in the request."""
    request = INSTRUCTION_TOKENS + RETRY_TOKENS
    request += sum(_line_cost(texts[i]) for i in batch)
    request += sum(estimate_tokens(_context_text(texts[i])) + 2 for i in list(before) + list(after))
    answer = 20 + sum(_answer_cost(texts[i]) for i in batch)
    return request, answer


def plan(texts: Sequence[str], context: int | None = None, max_lines: int = MAX_LINES,
         context_lines: int = CONTEXT_LINES) -> list[dict[str, Any]]:
    """The batches: ``[{"index", "first", "last", "before", "after", "request", "answer", "max_tokens"}]``
    (``first`` / ``last``: positions in *texts*, 0-based, inclusive; ``before`` / ``after``: the positions of the
    context lines).  Every batch's request and answer, retry included, fit *context* (tokens; the default 32K when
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
    return {"index": index, "first": start, "last": end - 1, "before": before, "after": after,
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

def line_limit(original: str) -> int:
    """The longest translation of a caption that is accepted: a line far longer than its original is not a translation."""
    n = len(_clean(original))
    return max(3 * n, n + 80)


def schema_for(numbers: Sequence[int], limits: dict[int, int] | None = None) -> dict[str, Any]:
    """The answer's schema: an object with one non-empty string for each number (at most ``limits[number]`` characters),
    and no other key."""
    keys = [str(n) for n in numbers]
    limits = limits or {}
    return {"type": "object",
            "properties": {str(n): ({"type": "string", "minLength": 1, "maxLength": limits[n]} if n in limits
                                    else {"type": "string", "minLength": 1}) for n in numbers},
            "required": keys, "additionalProperties": False}


def messages_for(texts: Sequence[str], batch: dict[str, Any], language: str, source: str = "") -> list[dict[str, Any]]:
    """The request for one batch (the numbers are the captions' places in the whole list, from 1)."""
    lines = ["Translate the numbered captions below {:s}into {:s}. They are consecutive captions of one video: keep "
             "names and wording consistent, and let a sentence that runs on from one caption to the next stay "
             "whole.".format("from {:s} ".format(source) if source else "", language), ""]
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
    numbers = [i + 1 for i in range(batch["first"], batch["last"] + 1)]
    lines += ["", "Reply with one JSON object: its keys are the caption numbers ({:s}) and its values the "
                  "translations. One value for every number listed, no other keys, nothing for the context lines. "
                  "Keep names, numbers, code and placeholders as they are. No notes.".format(
                      ", ".join('"{:d}"'.format(n) for n in numbers[:3]) + (" ..." if len(numbers) > 3 else ""))]
    return [{"role": "user", "content": "\n".join(lines)}]


_PREFIX = re.compile(r"^\s*\[(\d+)\]\s*")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_PAIR = re.compile(r'"(\d+)"\s*:\s*"((?:[^"\\]|\\.)*)"')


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


def salvage(text: str, numbers: Sequence[int], texts: Sequence[str] | None = None) -> dict[int, str]:
    """What can be used from an answer that failed its check: ``{number: text}`` for the numbers asked, the rest
    ignored.  The candidate object with the most usable lines wins; an answer cut off at the length limit has no
    complete JSON, so its complete ``"n": "text"`` pairs are taken too.  *texts*: the captions (for the prefix rule)."""
    want = {str(n): n for n in numbers}

    def value(n: int, v: Any) -> str:
        return _line_value(v, n, texts[n - 1] if texts else "")
    best: dict[int, str] = {}
    for cand in aj.extract_candidates(text):
        if not isinstance(cand, dict):
            continue
        got = {want[k]: value(want[k], v) for k, v in cand.items() if k in want}
        got = {n: v for n, v in got.items() if v}
        if len(got) > len(best):
            best = got
    pairs: dict[int, str] = {}
    for m in _PAIR.finditer(re.sub(r"<think>.*?</think>", "", str(text), flags=re.S)):
        if m.group(1) in want:
            try:
                decoded = json.loads('"' + m.group(2) + '"')
            except ValueError:
                continue
            v = value(want[m.group(1)], decoded)
            if v:
                pairs[want[m.group(1)]] = v
    return pairs if len(pairs) > len(best) else best


# -- the job ----------------------------------------------------------------------------------------------

def _ask_batch(texts: Sequence[str], ask: Callable[..., Any], b: dict[str, Any], language: str, source: str,
               res: dict[str, Any]) -> dict[int, str]:
    """One batch asked: ``{number: translation}`` of the lines that came back right.  A batch that fails its check twice
    gives the lines it did have.  Raises :class:`ask_json.Unavailable` when the engine gave no answer."""
    numbers = [i + 1 for i in range(b["first"], b["last"] + 1)]
    limits = {n: line_limit(texts[n - 1]) for n in numbers}
    res["requests"] += 1
    try:
        answer = ask(messages_for(texts, b, language, source), schema_for(numbers, limits), name="translation",
                     max_tokens=b["max_tokens"])
    except aj.AskFailed as ex:
        res["requests"] += 1
        res["retries"] += 1
        return salvage(ex.text, numbers, texts)
    if getattr(answer, "attempts", 1) > 1:
        res["requests"] += 1
        res["retries"] += 1
    got = {int(k): _line_value(v, int(k), texts[int(k) - 1]) for k, v in answer.value.items()}
    return {n: v for n, v in got.items() if v}


def run(texts: Sequence[str], ask: Callable[..., Any], *, language: str, source: str = "",
        context: int | None = None, should_stop: Callable[[], bool] | None = None,
        progress: Callable[[int, int, int, int], None] | None = None,
        max_lines: int = MAX_LINES) -> dict[str, Any]:
    """Translate *texts* in batches with *ask* (``ask(messages, schema, name=, max_tokens=) -> Result``).

    Returns ``{"translations": {position: text}, "kept": [positions], "failed": [positions], "batches", "done",
    "retries", "requests", "stopped", "error", "total"}``: *kept* are the captions in the batches that ran and got
    no line back (they keep their text; they are counted), *failed* those of a batch that gave nothing at all;
    ``done`` counts the batches that ran.  *progress(batch, batches, captions_done, total)* is called before each
    batch.  Raises :class:`TooSmall` (nothing was sent).  A batch the engine does not answer is asked once more in
    two halves (a request the server found too big); if that fails too the job ends: ``error`` says why, what is
    translated so far stays."""
    stop = should_stop or (lambda: False)
    ctx = int(context) if context else DEFAULT_CONTEXT
    batches = plan(texts, context, max_lines)
    total = len(texts)
    res: dict[str, Any] = {"translations": {}, "kept": [], "failed": [], "batches": len(batches), "done": 0,
                           "retries": 0, "requests": 0, "stopped": False, "error": "", "total": total, "halved": 0}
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
                got = _ask_batch(texts, ask, b, language, source, res)
            except aj.Unavailable as first:
                if len(numbers) < 2:
                    raise
                mid = b["first"] + len(numbers) // 2
                got = {}
                res["halved"] += 1
                for lo, hi in ((b["first"], mid), (mid, b["last"] + 1)):
                    sub = _batch(texts, lo, hi, CONTEXT_LINES if b["before"] or b["after"] else 0, ctx, b["index"])
                    try:
                        got.update(_ask_batch(texts, ask, sub, language, source, res))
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
            else:
                res["kept"].append(n - 1)
                if not got:
                    res["failed"].append(n - 1)
        res["done"] += 1
        captions_done += len(numbers)
    return res


def summary_text(res: dict[str, Any], language: str, written: int | None = None) -> str:
    """The one report line: ``Translated 3,290 of 3,316 captions to Spanish in 67 batches; 26 kept their text (listed
    in the console).``  *written*: how many were really written (when fewer than the model gave)."""
    total = int(res["total"])
    n = len(res["translations"]) if written is None else int(written)
    kept = total - n
    batches = "{:d} batch{:s}".format(res["done"], "" if res["done"] == 1 else "es")
    if res.get("stopped") or res.get("error"):
        head = "{:s} after {:d} of {:d} batches: translated {:,d} of {:,d} captions to {:s}".format(
            "Stopped" if res.get("stopped") else "Ended early", res["done"], res["batches"], n, total, language)
        return head + "; the other {:,d} keep their text.".format(kept) + (
            " " + res["error"] if res.get("error") else "")
    line = "Translated {:,d} of {:,d} captions to {:s} in {:s}".format(n, total, language, batches)
    if kept:
        line += "; {:,d} kept their text (listed in the console)".format(kept)
    return line + "."
