# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Scene reader, the Blender side (Highlights H1, #611): walks the Sequencer's scene, hands the speaking
strips and their transcripts to :mod:`scene_reader` and answers ``read_edit_sentences``.  Changes nothing.

Which strips speak: a media file's sound strips, else its movie strips (as Edit by Transcript counts
them).  Muted strips and strips on a muted channel, strips changed in speed (a Speed effect on them, or
retiming keys) and strips inside metas are handed over with their reason, so the report can say how much
of the edit was left out.
"""

from __future__ import annotations

__all__ = (
    "collect_sources",
    "context_tokens",
    "read",
    "tool_read_edit_sentences",
)

import os
from typing import Any

from . import scene_reader as sr

MAX_ROWS = 400          # sentences one call returns
MAX_NAMES = 10          # strip names listed per skipped reason
MAX_PAIRS = 20          # duplicate pairs listed
MAX_WINDOWS = 60        # windows listed
DEFAULT_ROWS = 150


def _ops() -> Any:
    from . import transcript_edit_ops
    return transcript_edit_ops


def _channel_muted(ed: Any, strip: Any) -> bool:
    try:
        return bool(ed.channels[int(strip.channel)].mute)
    except Exception:  # pylint: disable=broad-exception-caught
        return False


def _speed_inputs(ed: Any) -> set[str]:
    """Names of the strips a Speed effect works on."""
    out: set[str] = set()
    for s in ed.strips_all:
        if s.type == 'SPEED':
            for attr in ("input_1", "input_2"):
                inp = getattr(s, attr, None)
                if inp is not None:
                    out.add(inp.name)
    return out


def _retimed(strip: Any, speed_inputs: set[str], fps: float = 24.0) -> bool:
    """A Speed effect on the strip, or retiming keys that change its speed.  Three keys or more
    always do; one or two (the ends) are measured as the Remove Silences wand does
    (``wand.sequencer._speed_changed``: a sound against its file).  When that can't be measured the
    strip counts as retimed, so its words are never placed at the wrong frames unreported."""
    if strip.name in speed_inputs:
        return True
    try:
        n = len(strip.retiming_keys)
    except Exception:  # pylint: disable=broad-exception-caught
        return False
    if n == 0:
        return False
    if n > 2:
        return True
    try:
        from .wand import sequencer
        return n == 1 or bool(sequencer._speed_changed(strip, fps))  # pylint: disable=protected-access
    except Exception:  # pylint: disable=broad-exception-caught
        return True


def _inner_speakers(strip: Any) -> bool:
    """A meta strip with sound or movie strips somewhere inside."""
    try:
        return any(s.type in {'SOUND', 'MOVIE'} or (s.type == 'META' and _inner_speakers(s)) for s in strip.strips)
    except Exception:  # pylint: disable=broad-exception-caught
        return True


def _clip_piece(piece: dict[str, Any], scene: Any) -> dict[str, Any] | None:
    """*piece* cut to the scene's frame range (``None``: it lies outside).  The speech of a strip counts only where
    the scene shows it (#694): a short, or an edit whose End frame is earlier than its strips, reads no more."""
    from . import short_plan
    limit = short_plan.tool_range(scene)          # a short only; any other scene: the pieces as they are
    left, right = piece["left"], piece["right"]
    if limit is not None:
        left, right = max(left, limit[0]), min(right, limit[1] + 1)
    if right <= left:
        return None
    return dict(piece, left=left, right=right)


def _outside_messages(scene: Any) -> list[str]:
    """In a short (#694): what the reader left out because it lies outside the short's frame range; else nothing."""
    from . import short_plan
    limit = short_plan.tool_range(scene)
    ed = getattr(scene, "sequence_editor", None)
    if limit is None or ed is None:
        return []
    count = sum(1 for s in ed.strips if s.type in {'SOUND', 'MOVIE'}
                and (int(s.right_handle) <= limit[0] or int(s.left_handle) > limit[1]))
    if not count:
        return []
    return ["Left out {:d} strip{:s} outside this short's frame range ({:d} to {:d}).".format(
        count, "" if count == 1 else "s", limit[0], limit[1])]


def collect_sources(scene: Any) -> list[dict[str, Any]]:
    """The speaking strips of *scene* as :func:`scene_reader.read_scene` takes them."""
    ops = _ops()
    from . import captions, transcripts
    ed = scene.sequence_editor
    if ed is None:
        return []
    speed = _speed_inputs(ed)
    fps = ops._fps(scene)  # pylint: disable=protected-access
    by_path: dict[str, dict[str, list]] = {}
    metas: list[Any] = []
    for s in ed.strips:
        if s.type == 'META':
            if _inner_speakers(s):
                metas.append(s)
        elif s.type in {'SOUND', 'MOVIE'}:
            path = ops.strip_path(s)
            if path:
                by_path.setdefault(ops._norm(path), {"SOUND": [], "MOVIE": [], "path": path})[s.type].append(s)
    sources: list[dict[str, Any]] = []
    for norm_path, group in sorted(by_path.items()):
        strips = group["SOUND"] or group["MOVIE"]
        path = group["path"]
        transcript = ops.find_transcript(path, strips)
        words = None
        doc: dict[str, Any] = {}
        if transcript:
            try:
                words = ops.load_words(transcript)
            except (OSError, ValueError):
                words = None
            try:
                doc = ops.load_doc(transcript)
            except (OSError, ValueError, AttributeError):
                doc = {}
        try:
            key = transcripts.media_key(path)[0]
        except OSError:
            key = norm_path
        pieces = []
        for s in strips:
            piece = _clip_piece(ops._piece(s), scene)  # pylint: disable=protected-access
            if piece is None:
                continue
            if s.mute or _channel_muted(ed, s):
                piece["skip"] = "muted"
            elif _retimed(s, speed, fps):
                piece["skip"] = "retimed"
            elif words is not None and not transcripts.strip_covered(doc, piece["left"], piece["right"],
                                                                     piece["content_start"], piece["offset"], fps):
                piece["uncovered"] = True       # a part of the file nobody transcribed yet (#739): as no transcript
            pieces.append(piece)
        if not pieces:
            continue
        sources.append({"key": key, "path": path, "name": os.path.basename(path), "words": words,
                        "pieces": pieces, "revision": transcripts.revision(doc), "growth": doc.get("growth") or []})
    for m in metas:
        piece = {"name": m.name, "left": int(m.left_handle), "right": int(m.right_handle), "content_start": 0.0,
                 "offset": 0.0, "channel": int(m.channel), "skip": "muted" if (m.mute or _channel_muted(ed, m)) else "meta"}
        sources.append({"key": "meta:" + m.name, "path": "", "name": m.name, "words": None, "pieces": [piece]})
    # One media file, one speaker, named as the captions name them (#542): from the strip's name,
    # "Ana 2" when two files would share a name.  Only files with a playing piece count.
    todo = []
    for src in sources:
        playing = sorted((p for p in src["pieces"] if p.get("skip") != "muted"), key=lambda p: (p["left"], p["name"]))
        if src["words"] and playing:
            todo.append({"name": playing[0]["name"], "key": src["key"]})
    if len(todo) > 1:
        names = captions.plan_speakers(todo, "CLEAN", "BOTTOM")
        for src in sources:
            if src["key"] in names:
                for p in src["pieces"]:
                    p["speaker"] = names[src["key"]]["name"]
    return sources


def context_tokens() -> int | None:
    """The context of the Local server: its real value when its process runs (asked once, then
    cached), else the configured size.  Never asks the network without a running server (this runs
    on Blender's main thread).  None when unknown."""
    try:
        from . import llm_manager
        cfg = int(llm_manager._config.local_ctx_size)  # pylint: disable=protected-access
        proc = llm_manager.get_llama_process()
        if proc is None or proc.poll() is not None:
            from . import helper_llm
            return helper_llm.running_ctx() or cfg       # #757: a running helper model's own context, not Preferences'
        return llm_manager.get_runtime_ctx() or cfg
    except Exception:  # pylint: disable=broad-exception-caught
        return None


def _capped(report: dict[str, Any]) -> dict[str, Any]:
    """The report for the answer: lists cut to a limit, with the count of what was left off."""
    out = {k: v for k, v in report.items() if k not in {"sentences", "words"}}
    out["skipped"] = {}
    for key, row in report["skipped"].items():
        row = dict(row)
        if len(row["names"]) > MAX_NAMES:
            row["names_more"] = len(row["names"]) - MAX_NAMES
            row["names"] = row["names"][:MAX_NAMES]
        out["skipped"][key] = row
    if len(report["duplicates"]) > MAX_PAIRS:
        out["duplicates_more"] = len(report["duplicates"]) - MAX_PAIRS
        out["duplicates"] = report["duplicates"][:MAX_PAIRS]
    return out


_NOTE: dict[str, Any] = {}


def not_transcribed_text(scene: Any, what: str = "Highlights") -> str:
    """The sentence about strips of the edit whose own part is not transcribed (:func:`scene_reader.not_transcribed_line`),
    or "".  Cheap enough for a dialog or a panel to draw: worked out again at most every 2 s per scene."""
    import time
    key = (getattr(scene, "name", ""), what)
    now = time.monotonic()
    got = _NOTE.get("key") == key and now - _NOTE.get("at", -9.0) < 2.0
    if not got:
        try:
            ops = _ops()
            entry = sr.untranscribed_entry(collect_sources(scene))
            text = sr.not_transcribed_line(entry, ops._fps(scene), what)  # pylint: disable=protected-access
        except Exception:  # pylint: disable=broad-exception-caught
            text = ""
        _NOTE.update(key=key, at=now, text=text)
    return str(_NOTE.get("text") or "")


def read(scene: Any, context: int | None = None, what: str = "Highlights") -> dict[str, Any]:
    """``{"sentences", "report", "windows"}`` for *scene* (windows sized for *context* tokens)."""
    ops = _ops()
    sources = collect_sources(scene)
    out = sr.read_scene(sources, ops._fps(scene), scene.frame_start, what)  # pylint: disable=protected-access
    out["windows"] = sr.windows(out["sentences"], context)
    out["revisions"] = {s["key"]: {"revision": s.get("revision", 0), "growth": s.get("growth") or []}
                        for s in sources}
    out["report"]["messages"] = list(out["report"].get("messages") or []) + _outside_messages(scene)
    return out


def tool_read_edit_sentences(first: int = 1, count: int = DEFAULT_ROWS) -> dict[str, Any]:
    """``read_edit_sentences`` (MCP): the whole edit's speech as numbered sentences, as it plays now
    (every strip, every media file, merged by time), *count* of them from number *first*.  Changes nothing."""
    ops = _ops()
    try:
        scene = ops._tool_scene()  # pylint: disable=protected-access
        ed = scene.sequence_editor
        if ed is None:
            return {"status": "error", "message": "The Sequencer's scene “{:s}” has no strips".format(scene.name)}
        if len(ed.meta_stack):
            return {"status": "error", "message": "Leave the meta strip first (Tab): the edit is read from its top level"}
        got = read(scene, context_tokens())
    except Exception as ex:  # pylint: disable=broad-exception-caught
        return {"status": "error", "message": "Couldn't read the edit: {!s}".format(ex)}
    sentences, report = got["sentences"], got["report"]
    total = len(sentences)
    first = max(1, int(first or 1))
    count = max(1, min(MAX_ROWS, int(count or DEFAULT_ROWS)))
    page = sentences[first - 1:first - 1 + count]
    last = page[-1]["n"] if page else first - 1
    msg = "{:d} sentences ({:.0f} s of speech) in “{:s}”".format(total, report["speech_seconds"], scene.name)
    return {
        "status": "ok" if total else "error", "scene": scene.name, "total": total, "first": first, "last": last,
        "next_first": last + 1 if last < total else None, "version": sr.version(sentences),
        "text": sr.format_sentences(page), "windows": got["windows"][:MAX_WINDOWS],
        "windows_total": len(got["windows"]), "report": _capped(report),
        "message": (msg + "".join(" " + m for m in report["messages"] if m.startswith("Not transcribed")))
        if total else "No speech to read: " + " ".join(report["messages"]),
    }
