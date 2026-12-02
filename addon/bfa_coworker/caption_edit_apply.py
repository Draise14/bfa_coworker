# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Edit Captions (#766), the strips' side: the captions of a scene as a document (:func:`captions_of`) and the operations of
:func:`caption_edit.diff` done on the caption strips (:func:`apply_ops`).  It works through ``captions_ops`` only (the same
code Auto Captions, Translate and Remove Silences use for the strips), so it runs on the stand-in strips of the tests.

What each operation does to a caption (word strips and word motions included):

* **retext**: the text is laid out for the caption's style again and its word strips are made again; a word that was
  there keeps its own time, a changed word sits between its neighbours' times.  Style, place and animation stay.
* **retime**: the caption moves or is trimmed; its word times follow (proportionally when its length changed), the word
  strips are made again and the animation keys fit the new frames (as after Remove Silences).
* **insert**: a new caption in the look of the nearest caption of the same lane (style, position, animation, colours, the
  speaker and label), on that lane's channel when it is free there (else the next free block).
* **split**: the first part keeps the caption, the others are new captions in its look; the cut is at the word's own time
  (its stored frame) unless the parts carry times, else in proportion to the text.
* **merge**: the first caption takes the text and spans all of them; the others go.
* **delete**: the caption strip, its word strips and their keys go.

Every caption touched or made is marked as made by hand (its signature never matches), so Auto Captions keeps it unless
Replace Edited Captions is ticked.
"""

from __future__ import annotations

__all__ = ("apply_ops", "captions_of", "scope_keys")

from typing import Any

from . import caption_edit as ce
from . import captions as cap

COPY = ("color", "use_bold", "use_italic", "use_outline", "outline_color", "outline_width", "use_shadow", "shadow_color",
        "shadow_offset", "shadow_angle", "shadow_blur", "use_box", "box_color", "box_margin", "box_roundness",
        "anchor_x", "anchor_y", "alignment_x", "blend_type", "mute")
HAND = "hand"                   # a signature no strip ever has: the caption counts as edited by hand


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


def captions_of(scene: Any, keys: list[str] | None = None) -> list[dict[str, Any]]:
    """The caption lines of *scene* (those made from *keys* when given) as ``{"id", "start", "end", "text", "lane"}``,
    in time order, times in seconds from the scene's start."""
    co = _co()
    fps = _fps(scene)
    out = []
    for s in co.caption_lines(scene):
        if keys and not cap.owned_by(co.tag_of(s), keys):
            continue
        out.append({"id": s.name, "start": (s.left_handle - scene.frame_start) / fps,
                    "end": (s.right_handle - scene.frame_start) / fps, "text": str(s.text), "lane": str(s.channel)})
    return out


# -- helpers --------------------------------------------------------------------------------------

def _frame(scene: Any, seconds: float) -> int:
    return int(scene.frame_start + round(float(seconds) * _fps(scene)))


def _line(scene: Any, name: str) -> Any:
    ed = scene.sequence_editor
    strip = ed.strips_all.get(name) if ed is not None else None
    return strip if strip is not None and strip.type == 'TEXT' else None


def _mark_hand(strip: Any) -> None:
    co = _co()
    tag = co.tag_of(strip)
    if tag is None:
        tag = {"role": "line", "style": "CLEAN", "source": ""}
    tag["sig"] = HAND
    tag["hand"] = True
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


def _line_and_words(scene: Any, strip: Any) -> list:
    co = _co()
    ed = scene.sequence_editor
    return [strip] + [s for s in ed.strips if (co.tag_of(s) or {}).get("role") == "word"
                      and (co.tag_of(s) or {}).get("line") == strip.name]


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
    co.set_caption_text(scene, strip, text, names, keep_times=True, breaks=True)
    _mark_hand(strip)


def _retime(scene: Any, strip: Any, start: float | None, end: float | None) -> None:
    co = _co()
    old_l, old_r = strip.left_handle, strip.right_handle
    left = _frame(scene, start) if start is not None else old_l
    right = _frame(scene, end) if end is not None else old_r
    if right <= left:
        right = left + 1
    if (left, right) == (old_l, old_r):
        return
    tag = co.tag_of(strip) or {}
    _set_span(strip, left, right)
    if tag.get("role") == "line":
        offsets = tag.get("word_frames")
        if offsets:
            old_len, new_len = max(1, old_r - old_l), max(1, right - left)
            if old_len != new_len:
                tag["word_frames"] = [min(new_len - 1, int(round(o * new_len / old_len))) for o in offsets]
                strip[cap.TAG] = tag
        if cap.tag_words(tag)[0] != "none":
            co._rebuild_words(scene, strip.name, even=False)       # pylint: disable=protected-access
        strip = _line(scene, strip.name) or strip
        co.reanimate(scene, strip)
    _mark_hand(strip)


def _make(scene: Any, look: dict, text: str, left: int, right: int, offsets: list[int] | None, ignore: set[str],
          names: dict) -> Any:
    """A new caption line in the *look* of a caption (:func:`_snapshot`) over frames [left, right)."""
    co = _co()
    ed = scene.sequence_editor
    tag = dict(look["tag"])
    key = cap.style_key(tag.get("style")) or "CLEAN"
    st = cap.resolve_style(key, scene.render.resolution_x, scene.render.resolution_y, tag.get("position", "BOTTOM"),
                           float(tag.get("margin") or 0.0), tag.get("choices") or None)
    mode = cap.tag_words(tag, key)[0]
    need = {"none": 1, "highlight": 2}.get(mode, 1 + max(1, len(str(text).split())))
    occupied = co._occupied(ed, set(ignore))                # pylint: disable=protected-access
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
    source = str(tag.get("source") or "")
    new = co._line_tag(source, key, int(tag.get("chars") or 36), int(tag.get("lines") or 2), scene, left,   # pylint: disable=protected-access
                       None, co._look_tag(tag))                                                     # pylint: disable=protected-access
    if offsets is not None:
        new["word_frames"] = [int(o) for o in offsets]
    new["sig"], new["hand"] = HAND, True
    s[cap.TAG] = new
    name = s.name
    co.set_caption_text(scene, s, text, names, keep_times=True, breaks=True)
    line = _line(scene, name)
    if line is not None and mode != "motion":
        co._animate_any(scene, line, st, [])               # pylint: disable=protected-access
    return line


def _look_for(co: Any, scene: Any, near: str | None, start: float, looks: dict) -> dict:
    """The look a new caption takes: that of the caption *near* (the one before it in the document; made before anything is
    removed, so a deleted neighbour still gives it), else the caption closest in time, else a plain one."""
    if near and near in looks:
        return looks[near]
    lines = co.caption_lines(scene)
    if lines:
        frame = _frame(scene, start)
        best = min(lines, key=lambda s: min(abs(s.left_handle - frame), abs(s.right_handle - frame)))
        return _snapshot(co, best)
    return {"tag": {"style": "CLEAN", "source": ""}, "channel": 1, "font": None, "props": {}}


def apply_ops(scene: Any, ops: list[dict[str, Any]]) -> dict[str, Any]:
    """Do *ops* (:func:`caption_edit.diff`) on the caption strips of *scene*; no undo step here.  Returns the number of each
    kind done (``retext``, ``retime``, ``insert``, ``split``, ``merge``, ``delete``), ``touched`` (names), ``skipped``."""
    co = _co()
    done: dict[str, int] = {k: 0 for k in ("retext", "retime", "insert", "split", "merge", "delete")}
    touched: list[str] = []
    skipped: list[str] = []
    names = co.word_map(scene)
    looks: dict[str, dict] = {}
    for op in ops:                                     # looks first: a neighbour may go before it is needed
        want = [op.get("near")] if op["op"] == "insert" else ([op["id"]] if op["op"] == "split" else [])
        for n in want:
            strip = _line(scene, n) if n else None
            if strip is not None:
                looks[n] = _snapshot(co, strip)
    order = {"retext": 0, "retime": 1, "split": 2, "merge": 3, "delete": 4, "insert": 5}
    for op in sorted(ops, key=lambda o: order[o["op"]]):
        kind = op["op"]
        try:
            if kind == "retext":
                strip = _line(scene, op["id"])
                if strip is None:
                    skipped.append(op["id"])
                    continue
                _retext(scene, strip, op["text"], names)
                touched.append(op["id"])
            elif kind == "retime":
                strip = _line(scene, op["id"])
                if strip is None:
                    skipped.append(op["id"])
                    continue
                _retime(scene, strip, op.get("start"), op.get("end"))
                touched.append(op["id"])
            elif kind == "delete":
                strip = _line(scene, op["id"])
                if strip is None:
                    continue
                _remove(scene, _line_and_words(scene, strip))
            elif kind == "insert":
                look = _look_for(co, scene, op.get("near"), op["start"], looks)
                line = _make(scene, look, op["text"], _frame(scene, op["start"]), max(_frame(scene, op["start"]) + 1,
                                                                                     _frame(scene, op["end"])), None, set(), names)
                if line is not None:
                    touched.append(line.name)
            elif kind == "merge":
                strips = [_line(scene, i) for i in op["ids"]]
                if any(s is None for s in strips):
                    skipped.extend(op["ids"])
                    continue
                _merge(scene, strips, op, names)
                touched.append(op["ids"][0])
            elif kind == "split":
                strip = _line(scene, op["id"])
                if strip is None:
                    skipped.append(op["id"])
                    continue
                touched.extend(_split(scene, strip, op, looks.get(op["id"]) or _snapshot(co, strip), names))
            done[kind] += 1
        except co.CaptionsError as ex:
            skipped.append(str(ex))
    return {"done": done, "touched": touched, "skipped": skipped}


def _merge(scene: Any, strips: list, op: dict, names: dict) -> None:
    co = _co()
    first, last = strips[0], strips[-1]
    left = min(s.left_handle for s in strips)
    right = max(s.right_handle for s in strips)
    tag = co.tag_of(first) or {}
    offsets: list[int] = []
    for s in strips:
        t = co.tag_of(s) or {}
        ws = _words_after_label(co, t, s.text)
        o = t.get("word_frames")
        if not o or len(o) != len(ws):
            offsets = []
            break
        offsets.extend(int(v) + s.left_handle - left for v in o)
    if tag.get("role") == "line":
        if offsets:
            tag["word_frames"] = offsets
        else:
            tag.pop("word_frames", None)
        first[cap.TAG] = tag
    _remove(scene, [x for s in strips[1:] for x in _line_and_words(scene, s)])
    first = _line(scene, first.name)
    _set_span(first, _frame(scene, op["start"]) if op.get("start") is not None else left,
              _frame(scene, op["end"]) if op.get("end") is not None else right)
    co.set_caption_text(scene, first, op["text"], names, keep_times=True, breaks=True)
    if tag.get("role") == "line":
        co.reanimate(scene, _line(scene, first.name) or first)
    _mark_hand(_line(scene, first.name) or first)


def _split(scene: Any, strip: Any, op: dict, look: dict, names: dict) -> list[str]:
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
    # where each part starts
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
    # offsets of the words of each part, from the part's own start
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
    # the original keeps the first part
    t0 = co.tag_of(strip) or {}
    if pieces[0] is not None:
        t0["word_frames"] = pieces[0]
    else:
        t0.pop("word_frames", None)
    if t0:
        strip[cap.TAG] = t0
    _set_span(strip, starts[0], ends[0])
    co.set_caption_text(scene, strip, texts[0], names, keep_times=True, breaks=True)
    kept = _line(scene, name)
    if kept is not None:
        co.reanimate(scene, kept)
        _mark_hand(kept)
    made = [name]
    for i in range(1, len(parts)):
        line = _make(scene, look, texts[i], starts[i], ends[i], pieces[i], set(), names)
        if line is not None:
            made.append(line.name)
    return made
