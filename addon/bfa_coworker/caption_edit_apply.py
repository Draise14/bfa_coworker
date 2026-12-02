# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Edit Captions (#766), the strips' side: the captions of a scene as a document (:func:`captions_of`) and the operations of
:func:`caption_edit.diff` done on the caption strips (:func:`apply_ops`).  It works through ``captions_ops`` only (the same
code Auto Captions, Translate and Remove Silences use for the strips), so it runs on the stand-in strips of the tests.

**Identity**: every caption line carries its own id (``captions.CID``, a custom property written when the caption is made, or
the first time a document sees it).  The document and its operations name captions by that id, never by the strip's name
(Auto Captions makes ``cap_0001`` again for another caption); an operation whose id is not found is refused.

**One batch**: :func:`apply_ops` first works out every caption's final frames and checks the final layout on each channel
against every other strip there (a caption of another clip, a title, a caption outside the document); a clash refuses the
whole Apply before anything changes.  Then it removes, moves (in an order that never puts a strip over another on the way; two
that swap step aside to a free channel and come back), makes, rewrites the text and lays the words and the animation out
again.

What each operation does to a caption (word strips and word motions included):

* **retext**: the text is laid out for the caption's style again (a line break the artist typed or removed with the ``↵``
  mark is kept as theirs) and its word strips are made again; a word that was there keeps its own time, a changed word sits
  between its neighbours' times.  Style, place and animation stay.
* **retime**: the caption moves or is trimmed; its word times follow (proportionally when its length changed), the word
  strips are made again and the animation keys fit the new frames (as after Remove Silences).
* **insert**: a new caption in the look of the nearest caption of the same lane (style, position, animation, colours, the
  speaker and label), on that lane's channel when it is free there (else the next free block).  With no neighbour it takes
  the look of the closest caption of the document and belongs to the clip that plays under its time.
* **split**: the first part keeps the caption, the others are new captions in its look; the cut is at the word's own time
  (its stored frame) unless the parts carry times, else in proportion to the text.
* **merge**: the first caption takes the text and spans all of them; the others go.
* **delete**: the caption strip, its word strips and their keys go.

Every caption touched or made is marked ``hand`` in its tag (Auto Captions keeps it unless Replace Edited Captions is ticked)
and re-signed as it is now, so that Remove Silences, Speed Up and a transcript cut still move and trim it like any other.
"""

from __future__ import annotations

__all__ = ("apply_ops", "captions_of", "check", "cid_of", "scope_keys", "timeline_state")

from typing import Any

from . import caption_edit as ce
from . import captions as cap

COPY = ("color", "use_bold", "use_italic", "use_outline", "outline_color", "outline_width", "use_shadow", "shadow_color",
        "shadow_offset", "shadow_angle", "shadow_blur", "use_box", "box_color", "box_margin", "box_roundness",
        "anchor_x", "anchor_y", "alignment_x", "blend_type", "mute")


def _co() -> Any:
    from . import captions_ops
    return captions_ops


def _fps(scene: Any) -> float:
    return scene.render.fps / (scene.render.fps_base or 1.0)


# -- the document ---------------------------------------------------------------------------------

def scope_keys(scene: Any, selected_media: list) -> list[str]:
    """The caption sources (``captions_ops.source_key``) of the selected sound / movie strips: [] for every caption."""
    co = _co()
    out = []
    for s in selected_media:
        path = co.media_path(s)
        if path:
            out.append(co.source_key(path))
    return sorted(set(out))


def cid_of(strip: Any) -> str:
    value = strip.get(cap.CID) if hasattr(strip, "get") else None
    return str(value) if value else ""


def _lines(scene: Any, keys: list[str] | None = None) -> list:
    co = _co()
    return [s for s in co.caption_lines(scene) if not keys or cap.owned_by(co.tag_of(s), keys)]


def captions_of(scene: Any, keys: list[str] | None = None, assign: bool = True) -> list[dict[str, Any]]:
    """The caption lines of *scene* (those made from *keys* when given) as ``{"id", "start", "end", "text", "lane"}``, in
    time order, times in seconds from the scene's start.  With *assign* a caption that has no id yet (or a copy of one that
    has) is given one; without it (a look only) such a caption shows as ``"?name"``."""
    fps = _fps(scene)
    taken: set[str] = set()
    out = []
    for s in _lines(scene, keys):
        cid = cid_of(s)
        if not cid or cid in taken:
            if assign:
                cid = cap.new_cid()
                s[cap.CID] = cid
            else:
                cid = "?" + s.name
        taken.add(cid)
        out.append({"id": cid, "start": (s.left_handle - scene.frame_start) / fps,
                    "end": (s.right_handle - scene.frame_start) / fps, "text": str(s.text), "lane": str(s.channel)})
    return out


def timeline_state(scene: Any, keys: list[str] | None = None) -> list:
    """What the stale check compares: the scene's start and frame rate, and every caption's id, frames and text."""
    return [scene.frame_start, round(_fps(scene), 4),
            [[c["id"], round(c["start"], 4), round(c["end"], 4), c["text"], c["lane"]] for c in captions_of(scene, keys, False)]]


# -- helpers --------------------------------------------------------------------------------------

def _frame(scene: Any, seconds: float) -> int:
    return int(scene.frame_start + round(float(seconds) * _fps(scene)))


def _by_id(scene: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for s in _lines(scene):
        cid = cid_of(s)
        if cid and cid not in out:
            out[cid] = s
    return out


def _line(scene: Any, name: str) -> Any:
    ed = scene.sequence_editor
    strip = ed.strips_all.get(name) if ed is not None else None
    return strip if strip is not None and strip.type == 'TEXT' else None


def _mark_hand(strip: Any) -> None:
    """The caption was made or changed here: Auto Captions keeps it (``hand``), and its signature is what it is now, so the
    cuts (Remove Silences, Speed Up, a transcript cut) still move and trim it like every other caption."""
    co = _co()
    tag = co.tag_of(strip)
    if tag is None:
        tag = {"role": "line", "style": "CLEAN", "source": ""}
    tag["hand"] = True
    tag["sig"] = co._signature(strip)             # pylint: disable=protected-access
    strip[cap.TAG] = tag


def _set_span(strip: Any, left: int, right: int) -> None:
    left, right = int(left), max(int(left) + 1, int(right))
    if left >= strip.right_handle:
        strip.right_handle = right
        strip.left_handle = left
    else:
        strip.left_handle = left
        strip.right_handle = right


def _words_after_label(co: Any, tag: dict, text: str) -> list[str]:
    return str(text).split()[co._label_words(tag):]       # pylint: disable=protected-access


def _snapshot(co: Any, strip: Any) -> dict[str, Any]:
    props = {}
    for p in COPY:
        try:
            props[p] = getattr(strip, p)
        except AttributeError:
            pass
    return {"tag": co.tag_of(strip) or {}, "channel": strip.channel, "font": getattr(strip, "font", None), "props": props}


def _remove(scene: Any, strips: list) -> None:
    co = _co()
    ed = scene.sequence_editor
    from .wand.prefetch import remove_strips
    names = [s.name for s in strips]
    remove_strips(ed.strips, strips)
    co._drop_fcurves(scene, names)               # pylint: disable=protected-access


def _words(scene: Any, strip: Any) -> list:
    co = _co()
    return [s for s in scene.sequence_editor.strips if (co.tag_of(s) or {}).get("role") == "word"
            and (co.tag_of(s) or {}).get("line") == strip.name]


def _line_and_words(scene: Any, strip: Any) -> list:
    return [strip] + _words(scene, strip)


def _breaks(text: str) -> list[int]:
    """After which word each line break of *text* is."""
    out, n = [], 0
    for part in str(text).split("\n"):
        n += len(part.split())
        out.append(n)
    return out[:-1]


def _clip_source(scene: Any, keys: list[str] | None, frame: int) -> str:
    """The media key of the clip playing under *frame* (among the document's clips when it has some), else ''."""
    co = _co()
    for s in scene.sequence_editor.strips:
        if s.type not in {'SOUND', 'MOVIE'} or not (s.left_handle <= frame < s.right_handle):
            continue
        path = co.media_path(s)
        key = co.source_key(path) if path else ""
        if key and (not keys or key in keys):
            return key
    return ""


# -- planning ---------------------------------------------------------------------------------------

def _plan(scene: Any, ops: list[dict[str, Any]], keys: list[str] | None) -> dict[str, Any]:
    """Everything an Apply needs to know before it changes anything: the strips each operation names, the frames every
    moved caption ends on, the order to move them in, and what refuses the Apply (``problems``)."""
    idmap = _by_id(scene)
    problems: list[dict] = []
    strips: dict[int, list] = {}
    for k, op in enumerate(ops):
        ids = op["ids"] if op["op"] == "merge" else ([op["id"]] if "id" in op else [])
        found = [idmap.get(i) for i in ids]
        if any(s is None for s in found):
            problems.append({"line": op.get("line"), "reason": "stale",
                             "message": "a caption of this line is gone from the timeline: Refresh from Timeline"})
        strips[k] = found
    moves: list[dict] = []
    merged: dict[int, list[int] | None] = {}       # op index -> the absolute frame of every word of the joined captions
    unword: set[int] = set()             # id() of strips whose word strips are removed first and made again at the end
    gone: set[int] = set()               # id() of strips that will be removed
    for k, op in enumerate(ops):
        found = strips[k]
        if any(s is None for s in found):
            continue
        kind = op["op"]
        if kind == "retime":
            s = found[0]
            left = _frame(scene, op["start"]) if op.get("start") is not None else s.left_handle
            right = _frame(scene, op["end"]) if op.get("end") is not None else s.right_handle
            if right <= left:
                right = left + 1
            if (left, right) != (s.left_handle, s.right_handle):
                moves.append({"id": cid_of(s), "channel": s.channel, "old": (s.left_handle, s.right_handle),
                              "new": (left, right), "strip": s, "line": op.get("line")})
                unword.add(id(s))
        elif kind == "merge":
            left = min(s.left_handle for s in found)
            right = max(s.right_handle for s in found)
            if op.get("start") is not None:
                left = _frame(scene, op["start"])
            if op.get("end") is not None:
                right = max(left + 1, _frame(scene, op["end"]))
            s = found[0]
            moves.append({"id": cid_of(s), "channel": s.channel, "old": (s.left_handle, s.right_handle),
                          "new": (left, right), "strip": s, "line": op.get("line")})
            co = _co()
            absolute: list[int] | None = []
            for x in found:
                t = co.tag_of(x) or {}
                o = t.get("word_frames")
                if not o or len(o) != len(_words_after_label(co, t, x.text)):
                    absolute = None
                    break
                absolute.extend(int(v) + x.left_handle for v in o)
            merged[k] = absolute
            unword.update(id(x) for x in found)
            gone.update(id(x) for x in found[1:])
        elif kind == "delete":
            gone.add(id(found[0]))
            unword.add(id(found[0]))
        elif kind == "split":
            unword.add(id(found[0]))
        elif kind == "insert":
            frame = _frame(scene, op["start"])
            if not (op.get("near") and idmap.get(op["near"]) is not None) and not _clip_source(scene, keys, frame):
                problems.append({"line": op.get("line"), "reason": "no_clip", "message": ce.FLAG_TEXT["no_clip"]})
    # the final layout against every other strip on the channels the moved captions are on
    skip = {m["strip"].name for m in moves}
    for strip_ in idmap.values():
        if id(strip_) in unword or id(strip_) in gone:
            skip.add(strip_.name)
            skip.update(w.name for w in _words(scene, strip_))
    channels = {m["channel"] for m in moves}
    static: dict[int, list[tuple[int, int, str]]] = {}
    for s in scene.sequence_editor.strips:
        if s.channel in channels and s.name not in skip:
            static.setdefault(s.channel, []).append((s.left_handle, s.right_handle, s.name))
    by_cid = {m["id"]: m for m in moves}
    order = ce.plan_moves([{"id": m["id"], "channel": m["channel"], "old": m["old"], "new": m["new"]} for m in moves],
                          static)
    for mover, other in order["clashes"]:
        problems.append({"line": by_cid.get(mover, {}).get("line"), "reason": "no_strip_room",
                         "message": "no room: another strip is there ({:s})".format(other)})
    return {"problems": problems, "strips": strips, "moves": by_cid, "steps": order["steps"], "unword": unword,
            "gone": gone, "idmap": idmap, "merged": merged}


def check(scene: Any, ops: list[dict[str, Any]], keys: list[str] | None = None) -> list[dict]:
    """What would refuse *ops* (``[{"line", "reason", "message"}]``, empty when they can be applied); changes nothing."""
    return _plan(scene, ops, keys)["problems"]


# -- the operations ---------------------------------------------------------------------------------

def _retext(scene: Any, strip: Any, text: str, names: dict) -> None:
    co = _co()
    tag = co.tag_of(strip) or {}
    if tag.get("role") == "line":
        old = _words_after_label(co, tag, strip.text)
        offsets = tag.get("word_frames")
        if offsets and len(offsets) == len(old):
            tag["word_frames"] = ce.word_offsets(old, offsets, _words_after_label(co, tag, text),
                                                 strip.right_handle - strip.left_handle)
        else:
            tag.pop("word_frames", None)
        strip[cap.TAG] = tag
    # a line break the artist typed or removed is theirs; otherwise the style lays the line out again
    co.set_caption_text(scene, strip, text, names, keep_times=True, breaks=_breaks(text) != _breaks(strip.text))


def _scale_words(strip: Any, old: tuple[int, int], new: tuple[int, int]) -> None:
    co = _co()
    tag = co.tag_of(strip) or {}
    offsets = tag.get("word_frames")
    old_len, new_len = max(1, old[1] - old[0]), max(1, new[1] - new[0])
    if tag.get("role") == "line" and offsets and old_len != new_len:
        tag["word_frames"] = [min(new_len - 1, int(round(o * new_len / old_len))) for o in offsets]
        strip[cap.TAG] = tag


def _make(scene: Any, look: dict, source: str, text: str, left: int, right: int, offsets: list[int] | None,
          names: dict) -> Any:
    """A new caption line in the *look* of a caption (:func:`_snapshot`) over frames [left, right), belonging to *source*
    when the look has none."""
    co = _co()
    ed = scene.sequence_editor
    tag = dict(look["tag"])
    key = cap.style_key(tag.get("style")) or "CLEAN"
    st = cap.resolve_style(key, scene.render.resolution_x, scene.render.resolution_y, tag.get("position", "BOTTOM"),
                           float(tag.get("margin") or 0.0), tag.get("choices") or None)
    mode = cap.tag_words(tag, key)[0]
    need = {"none": 1, "highlight": 2}.get(mode, 1 + max(1, len(str(text).split())))
    occupied = co._occupied(ed, set())                      # pylint: disable=protected-access
    spans = [(left, right)]
    channel = look["channel"]
    chans = {i: ch.name for i, ch in enumerate(ed.channels)}
    if cap.pick_channel(occupied, {channel: "x"}, channel - 1, spans, need, name="x") != channel:
        pick = cap.pick_channel(occupied, chans, max(0, channel - 1), spans, need,
                                name=chans.get(channel) or cap.CHANNEL_NAME)
        if pick is None:
            raise co.CaptionsError("There's no free channel for the new caption")
        channel = pick
    number = co._next_number(ed, set()) + 1                  # pylint: disable=protected-access
    s = co._text_strip(ed, "cap_{:04d}".format(number), channel, left, right, text, st, look["font"])    # pylint: disable=protected-access
    for p, v in look["props"].items():
        try:
            setattr(s, p, v)
        except (AttributeError, TypeError, ValueError):
            pass
    new = co._line_tag(str(tag.get("source") or source), key, int(tag.get("chars") or 36), int(tag.get("lines") or 2),   # pylint: disable=protected-access
                       scene, left, None, co._look_tag(tag))                                          # pylint: disable=protected-access
    if offsets is not None:
        new["word_frames"] = [int(o) for o in offsets]
    s[cap.TAG] = new
    s[cap.CID] = cap.new_cid()
    name = s.name
    co.set_caption_text(scene, s, text, names, keep_times=True, breaks="\n" in text)
    line = _line(scene, name)
    if line is not None and mode != "motion":
        co._animate_any(scene, line, st, [])               # pylint: disable=protected-access
    return line


def _look_for(co: Any, scene: Any, near: str | None, start: float, looks: dict, keys: list[str] | None) -> dict:
    """The look a new caption takes: that of the caption *near* (the one before it in the document; made before anything is
    removed, so a deleted neighbour still gives it), else the caption of the document closest in time, else a plain one."""
    if near and near in looks:
        return looks[near]
    lines = _lines(scene, keys)
    if lines:
        frame = _frame(scene, start)
        best = min(lines, key=lambda s: min(abs(s.left_handle - frame), abs(s.right_handle - frame)))
        return _snapshot(co, best)
    return {"tag": {"style": "CLEAN", "source": ""}, "channel": 1, "font": None, "props": {}}


def apply_ops(scene: Any, ops: list[dict[str, Any]], keys: list[str] | None = None) -> dict[str, Any]:
    """Do *ops* (:func:`caption_edit.diff`) on the caption strips of *scene*; no undo step here.  Everything is checked first
    (:func:`check`): when something refuses, nothing changes and ``problems`` says what.  Returns the number of each kind
    done (``done``), ``touched`` (names), ``skipped`` and ``problems``."""
    co = _co()
    done: dict[str, int] = {k: 0 for k in ("retext", "retime", "insert", "split", "merge", "delete")}
    touched: list[str] = []
    skipped: list[str] = []
    plan = _plan(scene, ops, keys)
    if plan["problems"]:
        return {"done": done, "touched": touched, "skipped": skipped, "problems": plan["problems"]}
    names = co.word_map(scene)
    idmap, strips = plan["idmap"], plan["strips"]
    looks: dict[str, dict] = {}
    for op in ops:                                     # looks first: a neighbour may go before it is needed
        want = [op.get("near")] if op["op"] == "insert" else ([op["id"]] if op["op"] == "split" else [])
        for n in want:
            if n and idmap.get(n) is not None:
                looks[n] = _snapshot(co, idmap[n])
    # 1. the words of every caption that moves, merges or goes are removed first (made again at the end, in their places)
    for s in idmap.values():
        if id(s) in plan["unword"]:
            words = _words(scene, s)
            if words:
                _remove(scene, words)
    # 2. captions that go
    for k, op in enumerate(ops):
        if op["op"] == "delete":
            _remove(scene, _line_and_words(scene, strips[k][0]))
            done["delete"] += 1
        elif op["op"] == "merge":
            _remove(scene, [x for s in strips[k][1:] for x in _line_and_words(scene, s)])
    # 3. captions that move, in an order that never puts one over another
    moves = plan["moves"]
    lifted: dict[str, int] = {}
    tmp = min(128, max([s.channel for s in scene.sequence_editor.strips] + [0]) + 1)
    for kind, cid in plan["steps"]:
        m = moves[cid]
        s = m["strip"]
        if kind == "lift":
            lifted[cid] = s.channel
            s.channel = tmp
        else:
            _scale_words(s, m["old"], m["new"])
            _set_span(s, *m["new"])
            if kind == "settle":
                s.channel = lifted.pop(cid)
    for m in moves.values():                           # a merge's span, or a move that needed no step, is set too
        s = m["strip"]
        if (s.left_handle, s.right_handle) != tuple(m["new"]):
            _scale_words(s, (s.left_handle, s.right_handle), m["new"])
            _set_span(s, *m["new"])
    # 4. everything that makes a caption or rewrites one
    for k, op in enumerate(ops):
        kind = op["op"]
        try:
            if kind == "retime":
                s = strips[k][0]
                if cap.tag_words(co.tag_of(s) or {})[0] != "none" and (co.tag_of(s) or {}).get("role") == "line":
                    co._rebuild_words(scene, s.name, even=False)       # pylint: disable=protected-access
                s = _line(scene, s.name) or s
                co.reanimate(scene, s)
                touched.append(s.name)
                done["retime"] += 1
            elif kind == "retext":
                s = strips[k][0]
                _retext(scene, s, op["text"], names)
                touched.append(s.name)
                done["retext"] += 1
            elif kind == "insert":
                look = _look_for(co, scene, op.get("near"), op["start"], looks, keys)
                frame = _frame(scene, op["start"])
                line = _make(scene, look, _clip_source(scene, keys, frame), op["text"], frame,
                             max(frame + 1, _frame(scene, op["end"])), None, names)
                if line is not None:
                    touched.append(line.name)
                    done["insert"] += 1
            elif kind == "merge":
                name0 = strips[k][0].name
                _merge(scene, strips[k], op, names, plan["merged"].get(k))
                touched.append(name0)
                done["merge"] += 1
            elif kind == "split":
                made = _split(scene, strips[k][0], op, looks.get(op["id"]) or _snapshot(co, strips[k][0]),
                              _clip_source(scene, keys, strips[k][0].left_handle), names)
                touched.extend(made)
                if len(made) > 1:
                    done["split"] += 1
        except co.CaptionsError as ex:
            skipped.append(str(ex))
    for name in dict.fromkeys(touched):
        s = _line(scene, name)
        if s is not None:
            _mark_hand(s)
    return {"done": done, "touched": touched, "skipped": skipped, "problems": []}


def _merge(scene: Any, strips: list, op: dict, names: dict, absolute: list[int] | None) -> None:
    co = _co()
    first = _line(scene, strips[0].name) or strips[0]
    tag = co.tag_of(first) or {}
    if tag.get("role") == "line":
        if absolute:
            tag["word_frames"] = [max(0, o - first.left_handle) for o in absolute]
        else:
            tag.pop("word_frames", None)
        first[cap.TAG] = tag
    co.set_caption_text(scene, first, op["text"], names, keep_times=True, breaks="\n" in op["text"])
    if tag.get("role") == "line":
        co.reanimate(scene, _line(scene, first.name) or first)


def _split(scene: Any, strip: Any, op: dict, look: dict, source: str, names: dict) -> list[str]:
    co = _co()
    parts = [p for p in op["parts"] if p["text"]]
    if len(parts) < 2:
        return []
    tag = co.tag_of(strip) or {}
    left, right = strip.left_handle, strip.right_handle
    skip = co._label_words(tag)                             # pylint: disable=protected-access
    label = " ".join(str(strip.text).split()[:skip])
    offsets = tag.get("word_frames") or []
    old_words = str(strip.text).split()[skip:]
    known = bool(offsets) and len(offsets) == len(old_words)
    counts = [len(p["text"].split()) for p in parts]
    counts[0] -= skip if parts[0]["text"].split()[:skip] == label.split() else 0
    starts = [left]
    for i in range(1, len(parts)):
        explicit = parts[i].get("start")
        if explicit is not None:
            f = _frame(scene, explicit)
        elif known and sum(counts[:i]) < len(offsets):
            f = left + int(offsets[sum(counts[:i])])
        else:
            chars = [max(1, len(p["text"])) for p in parts]
            f = left + int(round((right - left) * sum(chars[:i]) / float(sum(chars))))
        starts.append(min(max(f, starts[-1] + 1), right - (len(parts) - i)))
    ends = []
    for i, p in enumerate(parts):
        stop = right if i == len(parts) - 1 else starts[i + 1]
        if p.get("end") is not None:
            stop = min(stop, max(starts[i] + 1, _frame(scene, p["end"])))
        ends.append(stop)
    words_before = skip
    pieces = []
    for i, p in enumerate(parts):
        n = len(p["text"].split()) - (skip if i == 0 else 0)
        mine = [max(0, int(o) + left - starts[i]) for o in offsets[words_before - skip:words_before - skip + n]] if known else None
        if mine is not None and len(mine) != n:
            mine = None
        pieces.append(mine)
        words_before += n
    texts = [p["text"] if (i == 0 or not label or p["text"].startswith(label)) else label + " " + p["text"]
             for i, p in enumerate(parts)]
    name = strip.name
    t0 = co.tag_of(strip) or {}
    if pieces[0] is not None:
        t0["word_frames"] = pieces[0]
    else:
        t0.pop("word_frames", None)
    if t0:
        strip[cap.TAG] = t0
    _remove(scene, _words(scene, strip))
    _set_span(strip, starts[0], ends[0])
    co.set_caption_text(scene, strip, texts[0], names, keep_times=True, breaks="\n" in texts[0])
    kept = _line(scene, name)
    if kept is not None:
        co.reanimate(scene, kept)
    made = [name]
    for i in range(1, len(parts)):
        line = _make(scene, look, source, texts[i], starts[i], ends[i], pieces[i], names)
        if line is not None:
            made.append(line.name)
    return made
