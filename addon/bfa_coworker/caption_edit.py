# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Edit Captions (#766), the pure core: the caption document and the diff between the document as it was opened and as it
was edited.  No ``bpy``: the Blender side (``caption_edit_apply``, ``caption_edit_ops``) turns the operations into strips.

**The document**: one caption per line, ``[0:10.4 - 0:12.1] edit the transcript through`` (times from the scene's start,
``m:ss.s``, ``h:mm:ss.s`` from an hour on).  A line break *inside* a caption is the mark :data:`BREAK` (``↵``, U+21B5): it
is not on a keyboard, so it is never typed by accident, and it is plain text, so it survives copy and paste.  A new line
in the document is a new caption (Enter in the middle of a line splits it; Enter right after the time mark moves the text
to the next line and changes nothing).  Lines are split at ``\\n`` only; the characters a caption holds that would split a
line (``\\r``, U+2028, U+0085 ...) and the ``↵`` itself are printed as spaces, so a document always reads back as it was.

**Line identity**: when the document is made, the caption each line shows is stored by line number (``ids``) with the
document as it was (``base``).  :func:`diff` lines the edited text up with the base by a sequence diff on the words of each
line (times ignored, so a pure retime of many lines is one cheap pass); what is left over is looked at block by block, only
in blocks of at most :data:`BLOCK` lines on each side: a line of the base that became two adjacent lines whose texts add up to
it is a split, the reverse is a merge, the rest is paired by position (same number of lines) or by how alike the lines are.
A bigger block is paired in time order without comparing and flagged ``many_changes``.

**Operations** (what :func:`diff` returns, in seconds): ``retext``, ``retime``, ``insert``, ``split``, ``merge``,
``delete``; and flags (``bad_time``, ``end_before_start``, ``overlap``, ``no_room``, ``many_changes``): Apply is all or
nothing, so a flag stops the whole Apply and the document stays as typed.
"""

from __future__ import annotations

__all__ = ("BREAK", "FLAG_TEXT", "STATS", "diff", "format_line", "format_time", "insert_edit", "lines_of", "make_document",
           "parse_line", "parse_time", "plan_moves", "printable", "split_words", "word_offsets")

import bisect
import difflib
import re
from typing import Any, Sequence

BREAK = "↵"                    # ↵
PLACEHOLDER = "New caption"
DEFAULT_S = 2.0                     # a caption made by Insert Caption at Playhead lasts this long (or up to the next one)
MIN_S = 0.3                         # a gap smaller than this has no room for a caption
BLOCK = 30                          # the most unmatched lines on each side that are looked at for splits, joins and likeness
SIMILARITY_CELLS = 1200             # the most pairs of lines compared in one block
STATS = {"ratio": 0}                # how many line comparisons were made (the tests bound it)
_SEPARATORS = "\r\x0b\x0c\x1c\x1d\x1e\x85  "      # what str.splitlines() would split a line at

FLAG_TEXT = {
    "bad_time": "the time can't be read: write it as [0:10.4 - 0:12.1] at the start of the line",
    "end_before_start": "the end is before the start",
    "overlap": "it overlaps the caption next to it",
    "no_room": "there is no room for a caption between its neighbours: give it a time",
    "no_strip_room": "another strip is on this channel there",
    "many_changes": "many lines changed at once: check them (nothing was paired by guessing)",
    "no_clip": "no clip plays here: the caption would belong to nothing",
    "stale": "the captions changed on the timeline since this text was made",
    "unknown": "this line can't be matched to a caption",
}

_MARK = re.compile(r"^\s*\[([^\]]*)\]\s?(.*)$")
_RANGE = r"(\d[\d:.,]*)\s*(?:-+>?|–|—|→)\s*(\d[\d:.,]*)"
_INNER_MARK = re.compile(r"\[\s*" + _RANGE + r"\s*\]")             # only a full time range joins two lines
_STRAY = re.compile(r"^\s*" + _RANGE + r"\s*\]")                   # a time mark that lost its [
_SEP = re.compile(r"\s*(?:-+>?|–|—|→)\s*")
_HMS = re.compile(r"^(?:(\d+):)?(\d{1,3}):(\d{1,2})(?:[.,](\d+))?$")
_SECONDS = re.compile(r"^\d+(?:[.,]\d+)?$")


# -- times and lines ---------------------------------------------------------------------------

def format_time(seconds: float) -> str:
    """``0:10.4``, ``1:02.0``, ``1:00:00.0`` (tenths, rounded)."""
    tenths = max(0, int(round(float(seconds) * 10)))
    h, rest = divmod(tenths, 36000)
    m, rest = divmod(rest, 600)
    s = rest / 10.0
    if h:
        return "{:d}:{:02d}:{:04.1f}".format(h, m, s)
    return "{:d}:{:04.1f}".format(m, s)


def parse_time(text: str) -> float | None:
    """Seconds of ``m:ss.s``, ``h:mm:ss.s`` or plain seconds; None when it can't be read."""
    text = str(text).strip()
    m = _HMS.match(text)
    if m:
        h, mm, ss, frac = m.groups()
        if int(ss) >= 60 or (h is not None and int(mm) >= 60):
            return None
        return int(h or 0) * 3600 + int(mm) * 60 + int(ss) + (float("0." + frac) if frac else 0.0)
    if _SECONDS.match(text):
        return float(text.replace(",", "."))
    return None


def _clean(text: str) -> str:
    """The caption text of a document line: the break mark is a line break, spaces are single."""
    parts = [" ".join(p.split()) for p in str(text).split(BREAK)]
    return "\n".join(p for p in parts if p)


def printable(text: str) -> str:
    """*text* as a document line shows it: line breaks are the mark, and the characters that would split the line (and
    the mark itself) are spaces, so the line reads back as it is."""
    text = str(text)
    for ch in _SEPARATORS:
        text = text.replace(ch, " ")
    text = text.replace(BREAK, " ")
    return (" " + BREAK + " ").join(text.split("\n"))


def format_line(start: float, end: float, text: str) -> str:
    return "[{:s} - {:s}] {:s}".format(format_time(start), format_time(end), printable(text))


def parse_line(raw: str) -> dict[str, Any]:
    """``{"timed", "start", "end", "text", "bad", "joined", "stray"}`` for one document line.  *timed*: it starts with a
    ``[...]`` mark that has a number in it (``[Music]`` is text); *start* / *end*: seconds or None (a mark with one time
    has no end); *bad*: the mark can't be read; *joined*: a full ``[time - time]`` mark was found in the text (two lines
    were joined: the end is the last mark's); *stray*: no mark at the start, but one where it was moved to or its ``[`` is
    missing."""
    out: dict[str, Any] = {"timed": False, "start": None, "end": None, "text": "", "bad": False, "joined": False,
                           "stray": False}
    m = _MARK.match(raw)
    if not m or not re.search(r"\d", m.group(1)):
        out["text"] = _clean(raw)
        out["stray"] = bool(_INNER_MARK.search(raw) or _STRAY.match(raw))
        return out
    out["timed"] = True
    mark, rest = m.group(1), m.group(2)
    parts = _SEP.split(mark.strip())
    times = [parse_time(p) for p in parts]
    if len(parts) > 2 or not times or any(t is None for t in times):
        out["bad"] = True
    else:
        out["start"] = times[0]
        out["end"] = times[1] if len(times) > 1 else None
    inner = list(_INNER_MARK.finditer(rest))
    if inner and not out["bad"]:
        out["joined"] = True
        end = parse_time(inner[-1].group(2))
        if end is not None:
            out["end"] = end
        rest = _INNER_MARK.sub(" ", rest)
    out["text"] = _clean(rest)
    return out


def lines_of(body: str) -> list[tuple[int, str]]:
    """``(line number, text)`` of every line that isn't blank; lines are split at ``\\n`` only."""
    return [(n, ln.rstrip("\r")) for n, ln in enumerate(str(body).split("\n")) if ln.strip()]


def make_document(captions: Sequence[dict]) -> tuple[str, list[str]]:
    """``(body, ids)`` for *captions* (``{"id", "start", "end", "text"}`` in time order)."""
    body = "".join(format_line(c["start"], c["end"], c["text"]) + "\n" for c in captions)
    return body, [str(c["id"]) for c in captions]


def split_words(text: str) -> list[str]:
    return str(text).split()


# -- the diff ------------------------------------------------------------------------------------

def _tenths(seconds: float | None) -> int | None:
    return None if seconds is None else int(round(float(seconds) * 10))


def _row(n: int, raw: str) -> dict[str, Any]:
    p = parse_line(raw)
    p.update(line=n, s10=_tenths(p["start"]), e10=_tenths(p["end"]), raw=raw)
    p["words"] = split_words(p["text"])
    return p


def _rows(body: str) -> list[dict[str, Any]]:
    """The lines of *body* as rows.  Enter right after the time mark leaves a timed line with no words above the words:
    the two are one line again (the text moved down, nothing changed)."""
    rows = [_row(n, ln) for n, ln in lines_of(body)]
    out: list[dict[str, Any]] = []
    k = 0
    while k < len(rows):
        r = rows[k]
        nxt = rows[k + 1] if k + 1 < len(rows) else None
        if r["timed"] and not r["bad"] and not r["text"] and nxt is not None and not nxt["timed"] and nxt["text"] \
                and not nxt["stray"]:
            merged = dict(r, text=nxt["text"], words=nxt["words"], raw=r["raw"] + nxt["raw"])
            out.append(merged)
            k += 2
            continue
        out.append(r)
        k += 1
    return out


def _ratio(a: Sequence[str], b: Sequence[str]) -> float:
    STATS["ratio"] += 1
    if not a and not b:
        return 1.0
    return difflib.SequenceMatcher(None, list(a), list(b), autojunk=False).ratio()


def _score(o: dict, n: dict) -> float:
    s = _ratio(o["words"], n["words"]) * 0.7
    if n["timed"] and n["s10"] == o["s10"]:
        s += 0.2
    if n["timed"] and n["e10"] == o["e10"]:
        s += 0.1
    return s


def _runs(items: list[dict], k_max: int = 4):
    for i in range(len(items)):
        for k in range(2, k_max + 1):
            if i + k <= len(items):
                yield i, k


def _pair_dp(olds: list[dict], news: list[dict]) -> list[tuple[int, int]]:
    """Ordered pairs (index in olds, index in news) of the best total score; pairs under 0.5 are left out."""
    a, b = len(olds), len(news)
    sc = [[_score(olds[i], news[j]) for j in range(b)] for i in range(a)]
    best = [[0.0] * (b + 1) for _ in range(a + 1)]
    for i in range(a - 1, -1, -1):
        for j in range(b - 1, -1, -1):
            take = sc[i][j] + best[i + 1][j + 1] if sc[i][j] >= 0.5 else -1.0
            best[i][j] = max(take, best[i + 1][j], best[i][j + 1])
    out, i, j = [], 0, 0
    while i < a and j < b:
        if sc[i][j] >= 0.5 and abs(best[i][j] - (sc[i][j] + best[i + 1][j + 1])) < 1e-9:
            out.append((i, j))
            i, j = i + 1, j + 1
        elif best[i][j] == best[i + 1][j]:
            i += 1
        else:
            j += 1
    return out


def diff(base: str, ids: Sequence[str], body: str, lanes: Sequence[str] | None = None) -> dict[str, Any]:
    """The edit between *base* (the document as opened, one line per id of *ids*) and *body* (as it is now).

    ``{"ops": [...], "flags": [{"line", "reason", "message"}], "badges": {line: [kinds]}, "changed": bool}``; lines are
    0-based document lines; times are seconds."""
    old_rows = _rows(base)
    if len(old_rows) != len(ids):
        raise ValueError("the document and its captions are out of step")
    for r, i in zip(old_rows, ids):
        r["id"] = str(i)
    lane_of = {str(i): (lanes[k] if lanes else "") for k, i in enumerate(ids)}
    new_rows = _rows(body)

    pairs: dict[int, int] = {}                  # new index -> old index
    splits: list[tuple[int, list[int]]] = []    # (old index, new indexes)
    merges: list[tuple[list[int], int]] = []    # (old indexes, new index)
    used_o: set[int] = set()
    used_n: set[int] = set()
    many: list[int] = []                        # first new line of each block that was paired without comparing

    # 1. lines that are the same, time and words; then, inside each stretch between them, the words of each line in
    # order with the times ignored: a pure retime of many lines is that one pass
    def keys(rows: list[dict], lo: int, hi: int, timed: bool) -> list:
        return [(r["s10"], r["e10"], r["text"]) if timed else r["text"] for r in rows[lo:hi]]

    blocks: list[tuple[list[int], list[int]]] = []
    sm = difflib.SequenceMatcher(None, keys(old_rows, 0, len(old_rows), True), keys(new_rows, 0, len(new_rows), True),
                                 autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                pairs[j1 + k] = i1 + k
                used_o.add(i1 + k)
                used_n.add(j1 + k)
        elif i1 == i2 or j1 == j2:
            blocks.append((list(range(i1, i2)), list(range(j1, j2))))
        else:
            inner = difflib.SequenceMatcher(None, keys(old_rows, i1, i2, False), keys(new_rows, j1, j2, False),
                                            autojunk=False)
            for tag2, a1, a2, b1, b2 in inner.get_opcodes():
                if tag2 == "equal":
                    for k in range(a2 - a1):
                        pairs[j1 + b1 + k] = i1 + a1 + k
                        used_o.add(i1 + a1 + k)
                        used_n.add(j1 + b1 + k)
                else:
                    blocks.append((list(range(i1 + a1, i1 + a2)), list(range(j1 + b1, j1 + b2))))

    # 2. what is left, block by block (small blocks only)
    for o_idx, n_idx in blocks:
        if not o_idx or not n_idx:
            continue                            # lines only deleted, or only new: nothing to pair
        small = len(o_idx) <= BLOCK and len(n_idx) <= BLOCK
        if small:
            free_o = [i for i in o_idx]
            free_n = [j for j in n_idx]
            for i in o_idx:                     # splits: an old line that became 2 to 4 adjacent new lines
                if i in used_o:
                    continue
                fn = [j for j in n_idx if j not in used_n]
                best = None
                for s0, k in _runs([new_rows[j] for j in fn]):
                    run = fn[s0:s0 + k]
                    if run != list(range(run[0], run[0] + k)) or any(not new_rows[j]["text"] for j in run):
                        continue
                    o = old_rows[i]
                    head = new_rows[run[0]]
                    inside = all(not new_rows[j]["timed"] or (new_rows[j]["s10"] is not None and o["s10"] <= new_rows[j]["s10"]
                                                              and (new_rows[j]["e10"] is None or new_rows[j]["e10"] <= o["e10"]))
                                 for j in run)
                    if head["timed"] and head["s10"] != o["s10"]:
                        inside = False
                    if not inside:
                        continue
                    joined = [w for j in run for w in new_rows[j]["words"]]
                    r_all = _ratio(o["words"], joined)
                    if r_all < 0.8:
                        continue
                    r_one = _ratio(o["words"], head["words"])
                    margin = 0.03 if all(not new_rows[j]["timed"] for j in run[1:]) else 0.15    # Enter made the others
                    if r_all - r_one >= margin and (best is None or r_all > best[0]):
                        best = (r_all, run)
                if best:
                    splits.append((i, best[1]))
                    used_o.add(i)
                    used_n.update(best[1])
            for j in n_idx:                     # merges: several adjacent old lines that became one new line
                if j in used_n:
                    continue
                fo = [i for i in o_idx if i not in used_o]
                best = None
                for s0, k in _runs([old_rows[i] for i in fo]):
                    run = fo[s0:s0 + k]
                    if run != list(range(run[0], run[0] + k)):
                        continue
                    n = new_rows[j]
                    if not (not n["timed"] or n["s10"] == old_rows[run[0]]["s10"] or n["e10"] == old_rows[run[-1]]["e10"]):
                        continue
                    joined = [w for i in run for w in old_rows[i]["words"]]
                    r_all = _ratio(joined, n["words"])
                    if r_all < 0.8:
                        continue
                    r_one = max(_ratio(old_rows[i]["words"], n["words"]) for i in run)
                    if r_all - r_one >= 0.05 and (best is None or r_all > best[0]):
                        best = (r_all, run)
                if best:
                    merges.append((best[1], j))
                    used_o.update(best[1])
                    used_n.add(j)
            del free_o, free_n
        fo = [i for i in o_idx if i not in used_o]
        fn = [j for j in n_idx if j not in used_n]
        if not fo or not fn:
            continue
        if len(fo) == len(fn):
            for i, j in zip(fo, fn):
                pairs[j] = i
                used_o.add(i)
                used_n.add(j)
            if not small:
                many.append(fn[0])
        elif len(fo) * len(fn) <= SIMILARITY_CELLS:
            for a, b in _pair_dp([old_rows[i] for i in fo], [new_rows[j] for j in fn]):
                pairs[fn[b]] = fo[a]
                used_o.add(fo[a])
                used_n.add(fn[b])
        else:                                   # too many to compare: in time order, and say so
            for i, j in zip(fo, fn):
                pairs[j] = i
                used_o.add(i)
                used_n.add(j)
            many.append(fn[0])
    # 3. lines moved to another place in the document: alike enough, and not taken (small leftovers only)
    left_o = [i for i in range(len(old_rows)) if i not in used_o]
    left_n = [j for j in range(len(new_rows)) if j not in used_n and new_rows[j]["text"]]
    if left_o and left_n and len(left_o) * len(left_n) <= SIMILARITY_CELLS:
        cand = sorted(((_score(old_rows[i], new_rows[j]), i, j) for i in left_o for j in left_n), reverse=True)
        for sc, i, j in cand:
            if sc >= 0.75 and i not in used_o and j not in used_n:
                pairs[j] = i
                used_o.add(i)
                used_n.add(j)

    # -- operations and what each new line shows
    ops: dict[Any, dict] = {}
    badges: dict[int, list[str]] = {}
    flags: list[dict] = []
    eff: dict[int, list] = {}            # new index -> [start10, end10, lane, changed]
    owner: dict[Any, int] = {}           # key of an op -> new index it belongs to
    flagged: set[int] = set()            # new indexes whose op applies nothing

    def flag(j: int, reason: str, key: int | None = None) -> None:
        flagged.add(j if key is None else key)
        flags.append({"line": new_rows[j]["line"], "reason": reason, "message": FLAG_TEXT[reason]})
        badges.setdefault(new_rows[j]["line"], []).append(reason)

    def bad_time(j: int, key: int) -> bool:
        r = new_rows[j]
        if r["bad"]:
            flag(j, "bad_time", key)
            return True
        if r["timed"] and r["e10"] is not None and r["e10"] <= r["s10"]:
            flag(j, "end_before_start", key)
            return True
        return False

    def secs(v: int | None) -> float | None:
        return None if v is None else v / 10.0

    for j in many:
        flag(j, "many_changes")
    for j, r in enumerate(new_rows):
        if r["stray"] and r["text"]:
            flag(j, "bad_time")

    for j, i in sorted(pairs.items()):
        o, n = old_rows[i], new_rows[j]
        owner[j] = j
        lane = lane_of[o["id"]]
        if not n["text"] and not n["bad"]:
            ops[j] = {"op": "delete", "id": o["id"], "line": n["line"]}
            continue
        if not n["timed"]:                       # it had a time and lost it: never silently turned into text
            if j not in flagged:
                flag(j, "bad_time")
            continue
        if bad_time(j, j):
            continue
        sd = n["s10"] != o["s10"]
        ed = n["e10"] is not None and n["e10"] != o["e10"]
        es, ee = (n["s10"] if sd else o["s10"]), (n["e10"] if ed else o["e10"])
        if es is not None and ee is not None and ee <= es:
            flag(j, "end_before_start", j)
            continue
        changed = False
        if n["text"] != o["text"]:
            ops[j] = {"op": "retext", "id": o["id"], "text": n["text"], "line": n["line"]}
            badges.setdefault(n["line"], []).append("edited")
            changed = True
        if sd or ed:
            ops[("t", j)] = {"op": "retime", "id": o["id"], "start": secs(n["s10"]) if sd else None,
                             "end": secs(n["e10"]) if ed else None, "line": n["line"]}
            owner[("t", j)] = j
            badges.setdefault(n["line"], []).append("time")
            changed = True
        eff[j] = [es, ee, lane, changed]

    for i, run in splits:
        o = old_rows[i]
        key = run[0]
        parts = []
        for j in run:
            owner[j] = key
            r = new_rows[j]
            if bad_time(j, key):
                continue
            parts.append({"text": r["text"], "start": secs(r["s10"]) if r["timed"] else None,
                          "end": secs(r["e10"]) if r["timed"] else None})
            badges.setdefault(r["line"], []).append("split")
        ops[key] = {"op": "split", "id": o["id"], "parts": parts, "line": new_rows[key]["line"]}
        starts = [new_rows[j]["s10"] for j in run if new_rows[j]["timed"] and new_rows[j]["s10"] is not None]
        ends = [new_rows[j]["e10"] for j in run if new_rows[j]["timed"] and new_rows[j]["e10"] is not None]
        eff[key] = [min(starts + [o["s10"]]), max(ends + [o["e10"]]), lane_of[o["id"]], True]

    for run, j in merges:
        r = new_rows[j]
        first, last = old_rows[run[0]], old_rows[run[-1]]
        owner[j] = j
        if bad_time(j, j):
            continue
        start = None if (not r["timed"] or r["s10"] == first["s10"]) else secs(r["s10"])
        end = None if (not r["timed"] or r["e10"] in (None, first["e10"], last["e10"])) else secs(r["e10"])
        ops[j] = {"op": "merge", "ids": [old_rows[i]["id"] for i in run], "text": r["text"], "start": start,
                  "end": end, "line": r["line"]}
        badges.setdefault(r["line"], []).append("merged")
        eff[j] = [_tenths(start) if start is not None else first["s10"], _tenths(end) if end is not None else last["e10"],
                  lane_of[first["id"]], True]

    # unpaired new lines: new captions
    inserts = [j for j in range(len(new_rows)) if j not in used_n and new_rows[j]["text"] and not new_rows[j]["stray"]]
    insert_set = set(inserts)
    near_of: dict[int, str | None] = {}
    prev_id = None
    for j in range(len(new_rows)):
        if j in pairs:
            prev_id = old_rows[pairs[j]]["id"]
        near_of[j] = prev_id
    groups: list[list[int]] = []
    for j in inserts:
        r = new_rows[j]
        owner[j] = j
        if r["timed"] and bad_time(j, j):
            continue
        if r["timed"]:
            eff[j] = [r["s10"], r["e10"], "", True]
            continue
        if groups and groups[-1][-1] == j - 1 and (j - 1) in insert_set and not new_rows[j - 1]["timed"]:
            groups[-1].append(j)
        else:
            groups.append([j])
    for g in groups:
        p = q = None
        for k in range(g[0] - 1, -1, -1):
            if k in eff and eff[k][1] is not None:
                p = eff[k][1]
                break
        for k in range(g[-1] + 1, len(new_rows)):
            if k in eff and eff[k][0] is not None:
                q = eff[k][0]
                break
        count = len(g)
        if p is not None and q is not None:
            avail = (q - p) / 10.0
            slot = min(DEFAULT_S, avail / count)
            if slot < MIN_S:
                for j in g:
                    flag(j, "no_room", j)
                continue
            starts = [p / 10.0 + k * slot for k in range(count)]
            ends = [s + slot for s in starts]
        elif p is not None:
            starts = [p / 10.0 + k * DEFAULT_S for k in range(count)]
            ends = [s + DEFAULT_S for s in starts]
        elif q is not None:
            if q / 10.0 < MIN_S * count:
                for j in g:
                    flag(j, "no_room", j)
                continue
            slot = min(DEFAULT_S, q / 10.0 / count)
            starts = [q / 10.0 - (count - k) * slot for k in range(count)]
            ends = [s + slot for s in starts]
        else:
            starts = [k * DEFAULT_S for k in range(count)]
            ends = [s + DEFAULT_S for s in starts]
        for j, s0, e0 in zip(g, starts, ends):
            eff[j] = [_tenths(s0), _tenths(e0), "", True]
            new_rows[j]["gap"] = (s0, e0)
    for j in inserts:
        r = new_rows[j]
        if j not in eff or j in flagged:
            continue
        s0, e0 = r.get("gap") or (secs(r["s10"]), secs(r["e10"]))
        if e0 is None:                       # a start only: up to the next caption, or the default length
            nxt = None
            for k in range(j + 1, len(new_rows)):
                if k in eff and eff[k][0] is not None and eff[k][0] > r["s10"]:
                    nxt = eff[k][0]
                    break
            e0 = min(secs(nxt), s0 + DEFAULT_S) if nxt is not None else s0 + DEFAULT_S
            eff[j][1] = _tenths(e0)
        eff[j][2] = lane_of.get(near_of[j] or "", "")
        ops[j] = {"op": "insert", "near": near_of[j], "start": s0, "end": e0, "text": r["text"], "line": r["line"]}
        badges.setdefault(r["line"], []).append("new")

    # unpaired old lines: deleted
    for i, o in enumerate(old_rows):
        if i not in used_o:
            ops[("d", i)] = {"op": "delete", "id": o["id"], "line": None}

    # overlaps between lines that changed, in the same lane
    timed = sorted(((v[0], v[1], v[2], v[3], j) for j, v in eff.items() if v[0] is not None and v[1] is not None))
    for a, b in zip(timed, timed[1:]):
        if a[2] == b[2] and b[0] < a[1] and (a[3] or b[3]):
            for item in (a, b):
                if item[3] and item[4] not in flagged:
                    flag(item[4], "overlap", item[4])

    final = [op for key, op in sorted(ops.items(), key=lambda kv: _sort_key(kv[0], kv[1]))
             if owner.get(key, -1) not in flagged]
    return {"ops": final, "flags": sorted(flags, key=lambda f: f["line"]),
            "badges": {k: list(dict.fromkeys(v)) for k, v in badges.items()},
            "changed": bool(final)}


def _sort_key(key: Any, op: dict) -> tuple:
    line = op.get("line")
    return (1, 0) if line is None else (0, line)


# -- Insert Caption at Playhead ------------------------------------------------------------------

def insert_edit(body: str, playhead: float) -> dict[str, Any]:
    """Where and what Insert Caption at Playhead puts into *body*: ``{"kind": "insert", "at": line index to insert before,
    "line": the new line, "select": (first column, end column) of the placeholder}``, or ``{"kind": "inside", "line": n}``
    when the playhead is inside a caption (the cursor goes there; split it with Enter)."""
    rows = _rows(body)
    t10 = _tenths(playhead) or 0
    timed = [r for r in rows if r["timed"] and not r["bad"] and r["s10"] is not None]
    for r in timed:
        end = r["e10"] if r["e10"] is not None else r["s10"] + 1
        if r["s10"] <= t10 < end:
            return {"kind": "inside", "line": r["line"]}
    after = [r for r in timed if r["s10"] > t10]
    nxt = min(after, key=lambda r: r["s10"]) if after else None
    end = playhead + DEFAULT_S
    if nxt is not None:
        end = min(end, nxt["s10"] / 10.0)
    end = max(end, playhead + 0.1)
    if nxt is not None:
        at = nxt["line"]
    else:
        at = (rows[-1]["line"] + 1) if rows else 0
    head = "[{:s} - {:s}] ".format(format_time(playhead), format_time(end))
    return {"kind": "insert", "at": at, "line": head + PLACEHOLDER, "select": (len(head), len(head) + len(PLACEHOLDER))}


# -- word times ------------------------------------------------------------------------------------

def word_offsets(old_words: Sequence[str], old_offsets: Sequence[int], new_words: Sequence[str], length: int) -> list[int]:
    """The frame (from the caption's start) of each of *new_words*: a word that was there keeps its own, a changed or new
    word is placed between the times of the words next to it (evenly when it has several), inside *length* frames."""
    n = len(new_words)
    if n == 0:
        return []
    top = max(0, int(length) - 1)
    if len(old_words) != len(old_offsets) or not old_words:
        return [min(top, int(round(i * max(1, length) / n))) for i in range(n)]
    out: list[float | None] = [None] * n
    sm = difflib.SequenceMatcher(None, list(old_words), list(new_words), autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                out[j1 + k] = float(old_offsets[i1 + k])
    k = 0
    while k < n:
        if out[k] is not None:
            k += 1
            continue
        m = k
        while m < n and out[m] is None:
            m += 1
        lo = out[k - 1] if k > 0 else 0.0
        hi = out[m] if m < n else float(max(length, 1))
        if k == 0 and m < n:
            lo = min(0.0, hi)
        for q in range(k, m):
            out[q] = lo + (hi - lo) * (q - k + 1) / (m - k + 1) if k > 0 else lo + (hi - lo) * (q - k) / (m - k + 1)
        k = m
    res: list[int] = []
    for v in out:
        v = int(round(v or 0.0))
        res.append(min(top, max(res[-1] if res else 0, v)))
    return res


# -- moving strips without overlapping on the way --------------------------------------------------

def plan_moves(moves: Sequence[dict], static: dict[int, list[tuple[int, int, str]]]) -> dict[str, Any]:
    """Order for moving caption strips to their final frames.

    *moves*: ``{"id", "channel", "old": (left, right), "new": (left, right)}``; *static*: ``{channel: [(left, right, name)]}``
    of every other strip that stays where it is.  Returns ``{"clashes": [(id, name)], "steps": [("move", id) |
    ("lift", id) | ("settle", id)]}``: *clashes* are final layouts where a moving strip overlaps another strip (nothing
    should be moved then); the *steps* move each strip when its final frames are free, lift one off its channel when
    two wait for each other (a swap) and settle it back at the end, so no strip is ever put over another on the way."""
    final: dict[int, list[tuple[int, int, str]]] = {}
    for ch, spans in static.items():
        final.setdefault(ch, []).extend(spans)
    for m in moves:
        final.setdefault(m["channel"], []).append((m["new"][0], m["new"][1], str(m["id"])))
    clashes: list[tuple[str, str]] = []
    moving = {str(m["id"]) for m in moves}
    for ch in {m["channel"] for m in moves}:
        spans = sorted(final.get(ch, []))
        for a, b in zip(spans, spans[1:]):
            if b[0] < a[1] and (a[2] in moving or b[2] in moving):
                mover, other = (a, b) if a[2] in moving else (b, a)
                clashes.append((mover[2], other[2]))
    if clashes:
        return {"clashes": clashes, "steps": []}
    # current layout per channel: sorted lists of (left, right, name)
    cur: dict[int, list[tuple[int, int, str]]] = {}
    for ch, spans in static.items():
        cur.setdefault(ch, []).extend(spans)
    for m in moves:
        cur.setdefault(m["channel"], []).append((m["old"][0], m["old"][1], str(m["id"])))
    for ch in cur:
        cur[ch].sort()

    def free(ch: int, left: int, right: int, name: str) -> bool:
        spans = cur[ch]
        k = bisect.bisect_left(spans, (right, -1, ""))
        for a in spans[max(0, k - 8):k]:
            if a[2] != name and a[0] < right and left < a[1]:
                return False
        return True

    def drop(ch: int, name: str) -> None:
        cur[ch] = [a for a in cur[ch] if a[2] != name]

    pending = [m for m in moves if tuple(m["old"]) != tuple(m["new"])]
    steps: list[tuple[str, str]] = []
    lifted: list[dict] = []
    forward = True
    while pending:
        progress = False
        order = sorted(pending, key=lambda m: m["new"][0], reverse=not forward)
        for m in order:
            ch, name = m["channel"], str(m["id"])
            if free(ch, m["new"][0], m["new"][1], name):
                drop(ch, name)
                bisect.insort(cur[ch], (m["new"][0], m["new"][1], name))
                steps.append(("move", name))
                pending.remove(m)
                progress = True
        forward = not forward
        if not progress:
            m = pending.pop(0)                  # a swap: this one steps aside
            drop(m["channel"], str(m["id"]))
            steps.append(("lift", str(m["id"])))
            lifted.append(m)
    for m in lifted:
        steps.append(("settle", str(m["id"])))
    return {"clashes": [], "steps": steps}
