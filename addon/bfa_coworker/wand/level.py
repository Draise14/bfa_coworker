# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Level Voice (#697), the Blender side: read the sound, find the sentences, ask ``level_plan`` for the keys, and write
them as a **volume curve on the sound strip** (and take them off again).  The numbers are ``level_plan.py``'s.

* **What it reads**: the loudness reader of Remove Silences (``sequencer._analyse``, with the peaks and the channel
  mix it also reads for this wand), the sentences of the scene reader (the transcript Highlights and Edit by
  Transcript use), or, for a strip with no transcript, the phrases the reader's own speech detection finds.
* **Where the keys go**: the sound strip's ``volume``, as keyframes on the scene's action (that is where the Sequencer
  keeps a strip's animation), linear between keys, each value the strip's own volume times the gain.  A linked movie
  and sound: the sound strip.  Several sound strips (one per speaker): each is levelled to the same target.
* **What it leaves alone**: a strip with volume keys it did not make (hand work), keys it made and the artist
  changed since, a locked strip, and a strip Speed Up sped up (``bfacw_sped``).  Each is named in the answer.
* **The tag**: ``strip["bfacw_level"]`` (JSON) holds the volume the strip had, the number of keys and a fingerprint of
  their values, so **Remove Levelling** takes off exactly our keys and puts the old volume back, and a change by
  hand is seen.
* **What happens to the keys later**: Blender keeps a strip's volume keys in timeline frames and moves them with the
  strip (a move, Remove Silences' ripple); a split gives both pieces the whole curve (each piece plays its own
  part) and both keep the tag, so Remove Levelling on either piece takes its keys off; a piece of a strip cut by
  Remove Silences keeps the curve it had.  Probed on Blender 5.2.4 and Bforartists 5.2.3.  The price: every piece
  of a cut strip carries the whole curve, so level **after** the cuts, not before (a 2-hour strip cut into 1,000
  pieces would hold a thousand copies of its curve).
"""

from __future__ import annotations

__all__ = (
    "LevelSettings",
    "Prepared",
    "TAG",
    "apply",
    "compute",
    "curve_of",
    "prepare",
    "remove",
    "state",
    "tool_level_voice",
)

import hashlib
import json
import math
from typing import Any, Callable, NamedTuple

import bpy  # pylint: disable=import-error

from . import level_plan as lp
from . import sequencer as seq

TAG = "bfacw_level"          # custom property on a levelled strip: {"volume", "keys", "fp", "target"}
_ACTIONS = ("level", "remove")
_MAX_VOLUME = 100.0


class LevelSettings(NamedTuple):
    target_db: float = lp.DEFAULT_TARGET_DB
    strength: float = 1.0
    max_boost_db: float = lp.MAX_BOOST_DB


class Prepared(NamedTuple):
    """What was read: ``items`` (one dict per strip to level; its ``source`` is ``"transcript"`` or ``"phrases"``),
    ``skipped`` ``[(name, reason)]`` and ``notes`` (lines for the artist)."""

    items: list
    skipped: list
    notes: list


# -- the strip's volume curve --------------------------------------------------------------------------

def _path(strip: Any) -> str:
    try:
        return strip.path_from_id("volume")
    except (AttributeError, TypeError, ValueError, RuntimeError):
        return 'sequence_editor.strips_all["{:s}"].volume'.format(strip.name)


def _channelbags(scene: Any) -> Any:
    """The channel bags of the scene's action (where a strip's keys are: layered actions, Blender 5)."""
    action = getattr(getattr(scene, "animation_data", None), "action", None)
    if action is None:
        return
    for layer in getattr(action, "layers", ()):
        for part in getattr(layer, "strips", ()):
            yield from getattr(part, "channelbags", ())


def curve_of(scene: Any, strip: Any) -> tuple[Any, Any]:
    """``(channel bag, fcurve)`` of the strip's volume keys, or ``(None, None)``."""
    path = _path(strip)
    for bag in _channelbags(scene):
        for fcurve in bag.fcurves:
            if fcurve.data_path == path and fcurve.array_index == 0:
                return bag, fcurve
    return None, None


def _fingerprint(fcurve: Any) -> str:
    """The count and values of the keys (not their frames: a move or a ripple shifts those)."""
    values = [round(float(k.co[1]), 3) for k in fcurve.keyframe_points]
    return "{:d}:{:s}".format(len(values), hashlib.sha1(json.dumps(values).encode()).hexdigest()[:12])


def _tag(strip: Any) -> dict | None:
    try:
        raw = strip.get(TAG)
    except (AttributeError, TypeError):
        return None
    if not raw:
        return None
    try:
        data = json.loads(str(raw))
    except ValueError:
        return None
    return data if isinstance(data, dict) and "volume" in data else None


def state(scene: Any, strip: Any, channels: Any = None) -> tuple[str, str]:
    """``(kind, why)`` for a sound strip: ``"free"`` (no volume keys), ``"ours"`` (the keys Level Voice made),
    ``"sped"``, ``"locked"``, ``"edited"`` (ours, changed by hand since) or ``"foreign"`` (the artist's keys)."""
    if strip.get(seq.SPED_TAG) is not None:
        return "sped", ("“{:s}” was sped up by Speed Up: its sound no longer plays at the speed of its file, so its "
                        "loudness can't be read where the words are. Level the voice before Speed Up, or leave "
                        "this piece out").format(strip.name)
    if seq._locked(strip, channels):  # pylint: disable=protected-access
        return "locked", "“{:s}” is locked".format(strip.name)
    _bag, fcurve = curve_of(scene, strip)
    tag = _tag(strip)
    if fcurve is None:
        return "free", ""
    if tag is None:
        return "foreign", ("“{:s}” already has volume keyframes of its own: Level Voice does not write over hand work. "
                           "Delete its volume keys first (hover the Volume field and press Alt+I), or leave it "
                           "out").format(strip.name)
    if tag.get("fp") != _fingerprint(fcurve):
        return "edited", ("“{:s}” has volume keys Level Voice made that were changed by hand since: left alone. "
                          "Delete its volume keys to level it again").format(strip.name)
    return "ours", ""


def _base_volume(strip: Any, kind: str) -> float:
    """The volume the strip plays at before levelling: what the tag kept when the keys are ours."""
    if kind == "ours":
        tag = _tag(strip) or {}
        try:
            return float(tag.get("volume", 1.0))
        except (TypeError, ValueError):
            return 1.0
    return float(strip.volume)


# -- reading --------------------------------------------------------------------------------------------

def _media_key(strip: Any) -> str:
    """The transcript's key of the strip's sound file (what the scene reader's sentences are filed under)."""
    from .. import transcript_edit_ops, transcripts
    path = transcript_edit_ops.strip_path(strip)
    if not path:
        return ""
    try:
        return transcripts.media_key(path)[0]
    except OSError:
        return ""


def _edit_sentences(scene: Any) -> tuple[list[dict], str]:
    """The sentences of the whole edit from the scene reader, and a line about the transcript when it has none."""
    from .. import scene_reader_ops
    try:
        got = scene_reader_ops.read(scene, scene_reader_ops.context_tokens())
    except Exception as ex:  # pylint: disable=broad-exception-caught
        return [], "The transcript couldn't be read ({!s})".format(ex)
    return list(got.get("sentences") or []), ""


def _within(sentences: list[dict], key: str, left: int, right: int, frame0: float, fps: float) -> list[tuple[float, float]]:
    """The sentences of file *key* that play between frames *left* and *right*, in seconds from the envelope's start."""
    out = []
    for s in sentences:
        if key and key not in (s.get("media") or ()):
            continue
        a, b = max(int(s["start"]), int(left)), min(int(s["end"]), int(right))
        if b > a:
            out.append(((a - frame0) / fps, (b - frame0) / fps))
    return out


_MANY = {"sped": "{:d} pieces were sped up by Speed Up ({:s}): their sound no longer plays at the speed of its file, so "
                 "they are left alone (the spoken pieces are levelled)",
         "locked": "{:d} strips are locked ({:s}): left alone",
         "edited": "{:d} strips have volume keys Level Voice made that were changed by hand since ({:s}): left alone",
         "foreign": "{:d} strips already have volume keyframes of their own ({:s}): Level Voice does not write over hand "
                    "work"}


def _condensed(refused: dict[str, list[tuple[str, str]]], few: int = 3) -> list[tuple[str, str]]:
    """The refused strips as ``(name, reason)``: each one named when there are few of a kind, else one line for the kind
    (Speed Up leaves hundreds of sped pieces)."""
    out: list[tuple[str, str]] = []
    for kind, rows in refused.items():
        if len(rows) <= few:
            out.extend(rows)
        else:
            names = ", ".join("“{:s}”".format(n) for n, _w in rows[:3]) + ", ..."
            out.append((rows[0][0], _MANY[kind].format(len(rows), names)))
    return out


def prepare(scene: Any, sounds: list, context: Any = None, report_progress: bool = True, sentences: list | None = None,
            media_key: Callable[[Any], str] | None = None, channels: Any = None) -> Prepared:
    """Read what Level Voice needs for the sound strips *sounds*: the strips it can level, each with its envelope, its
    peaks, its sentences (the transcript's, else phrases found in the sound) and the volume it plays at; the strips it
    leaves alone and why; notes.  *sentences*: the edit's sentences (read from the scene reader when None)."""
    refused: dict[str, list[tuple[str, str]]] = {}
    notes: list[str] = []
    todo, kinds = [], {}
    for strip in sounds:
        kind, why = state(scene, strip, channels)
        if kind in ("sped", "locked", "edited", "foreign"):
            refused.setdefault(kind, []).append((strip.name, why))
        else:
            todo.append(strip)
            kinds[strip.name] = kind
    skipped = _condensed(refused)
    if not todo:
        return Prepared([], skipped, notes)
    infos, problems, _blocked = seq._analyse(  # pylint: disable=protected-access
        scene, todo, context, report_progress, peaks=True, label="Level Voice")
    for text in problems:
        if seq._UNREAD_MARK not in text:  # pylint: disable=protected-access
            notes.append(text)
    have = {i["name"] for i in infos}
    for strip in todo:
        if strip.name not in have and not any(strip.name in n for n in notes):
            skipped.append((strip.name, "“{:s}” could not be read".format(strip.name)))
    if sentences is None:
        sentences, why = _edit_sentences(scene)
        if why:
            notes.append(why)
    key_of = media_key or _media_key
    items = []
    for info in infos:
        strip = info["sound"]
        fps = info["fps"]
        frame0 = info["content_start"] + (info["t0"] - info["offset"]) * fps
        mine = _within(sentences, key_of(strip), info["left"], info["right"], frame0, fps)
        source = "transcript"
        if not mine:
            mine = lp.phrases(info["env"], seq.WINDOW_S)
            source = "phrases"
        gaps = [(a - info["t0"], b - info["t0"]) for a, b in info.get("gaps") or []]
        if gaps:
            notes.append("{:d} stretch{:s} of the sound of “{:s}” could not be read: no change there".format(
                len(gaps), "" if len(gaps) == 1 else "es", strip.name))
        volume = _base_volume(strip, kinds[strip.name])
        items.append({"strip": strip, "name": strip.name, "env": info["env"], "peaks": info["peaks"],
                      "sentences": mine, "source": source, "gaps": gaps, "frame0": frame0, "fps": fps,
                      "volume": volume, "base_db": 20.0 * math.log10(volume) if volume > 1e-6 else -120.0,
                      "offset_db": -float(info.get("mix_db", 0.0)), "kind": kinds[strip.name]})
    if any(i["source"] == "phrases" for i in items):
        names = ", ".join("“{:s}”".format(i["name"]) for i in items if i["source"] == "phrases")
        notes.insert(0, "No transcript for {:s}: levelled by the phrases found in the sound (windows above "
                        "-40 dB grouped at pauses of 0.4 s)".format(names))
    return Prepared(items, skipped, notes)


def compute(prepared: Prepared, settings: LevelSettings) -> dict[str, Any]:
    """The plans of the strips for *settings*: ``{"plans": [(item, Plan)], "stats", "line"}`` (the preview line)."""
    plans = []
    for item in prepared.items:
        plans.append((item, lp.plan(
            item["sentences"], item["env"], item["peaks"], target_db=settings.target_db, strength=settings.strength,
            max_boost_db=settings.max_boost_db, gaps=item["gaps"], window_s=seq.WINDOW_S, base_db=item["base_db"],
            level_offset_db=item["offset_db"])))
    rows = [r for _i, p in plans for r in p.sentences]
    stats = lp.stats_of(rows, settings.target_db, settings.strength)
    stats["keys"] = sum(len(p.keys) for _i, p in plans)
    stats["dips"] = sum(int(p.stats.get("dips", 0)) for _i, p in plans)
    stats["strips"] = len(plans)
    phrases = bool(plans) and all(i["source"] == "phrases" for i, _p in plans)
    return {"plans": plans, "stats": stats, "line": lp.preview_line(stats, "phrase" if phrases else "sentence")}


# -- writing --------------------------------------------------------------------------------------------

def remove(scene: Any, strip: Any) -> bool:
    """Take the keys Level Voice made off *strip* and put its volume back.  True when there was something to take off.
    Keys that are not ours (no tag, or changed by hand) stay."""
    kind, _why = state(scene, strip)
    if kind != "ours":
        return False
    tag = _tag(strip) or {}
    bag, fcurve = curve_of(scene, strip)
    if fcurve is not None:
        bag.fcurves.remove(fcurve)
    try:
        strip.volume = max(0.0, min(_MAX_VOLUME, float(tag.get("volume", 1.0))))
    except (TypeError, ValueError):
        pass
    try:
        del strip[TAG]
    except (KeyError, TypeError, AttributeError):
        pass
    return True


def _frames(keys: list[tuple[float, float]], frame0: float, fps: float, volume: float) -> list[tuple[float, float]]:
    """The keys as ``(frame, volume)``, frames rounded to a thousandth and strictly increasing (the later key wins)."""
    out: list[tuple[float, float]] = []
    for t, gain in keys:
        frame = round(frame0 + t * fps, 3)
        value = lp.db_to_volume(volume, gain, _MAX_VOLUME)
        if out and frame <= out[-1][0]:
            out[-1] = (out[-1][0], value)
        else:
            out.append((frame, value))
    return out


def apply(scene: Any, plans: list[tuple[dict, lp.Plan]]) -> dict[str, Any]:
    """Write each plan's keys on its strip (the keys of an earlier levelling go first).  A plan with no keys leaves its
    strip as it was (an earlier levelling is taken off).  Returns ``{"levelled": [...], "unchanged": [...], "keys"}``."""
    levelled, unchanged, total = [], [], 0
    for item, plan in plans:
        strip = item["strip"]
        keys = _frames(plan.keys, item["frame0"], item["fps"], item["volume"])
        remove(scene, strip)
        strip.volume = item["volume"]
        if not keys:
            unchanged.append(item["name"])
            continue
        strip.volume = keys[0][1]
        strip.keyframe_insert("volume", frame=keys[0][0])
        bag, fcurve = curve_of(scene, strip)
        for frame, value in keys[1:]:
            fcurve.keyframe_points.insert(frame, value, options={'FAST'})
        for point in fcurve.keyframe_points:
            point.interpolation = 'LINEAR'
        fcurve.update()
        strip[TAG] = json.dumps({"volume": item["volume"], "keys": len(keys), "fp": _fingerprint(fcurve)})
        levelled.append(item["name"])
        total += len(keys)
    return {"levelled": levelled, "unchanged": unchanged, "keys": total}


# -- the one report line ---------------------------------------------------------------------------------

def report_line(applied: dict[str, Any], stats: dict[str, Any], prepared: Prepared) -> str:
    """What it did, in one line: ``"Levelled 2 sound strips, 312 sentences to -16 dB: ..."``."""
    names = applied["levelled"]
    if not names:
        return "Nothing to change: the voice is already within a dB or two of the target"
    strips = "“{:s}”".format(names[0]) if len(names) == 1 else "{:d} sound strips".format(len(names))
    phrases = all(i["source"] == "phrases" for i in prepared.items)
    noun = "phrase" if phrases else "sentence"
    n = int(stats["sentences"])
    after = stats["after"]
    text = "Levelled {:s}: {:d} {:s}{:s} to {:.0f} dB with {:d} volume keys".format(
        strips, n, noun, "" if n == 1 else "s", stats["target"], applied["keys"])
    if stats["measured"] >= 2:
        text += " (the spread from the 10th to the 90th percentile was {:.0f} dB, planned {:.0f} dB)".format(
            stats["before"]["p90"] - stats["before"]["p10"], after["p90"] - after["p10"])
    if phrases:
        text += "; no transcript: phrases found in the sound"
    if stats["limited_peak"]:
        text += "; {:d} limited by a peak".format(stats["limited_peak"])
    if stats["limited_boost"]:
        text += "; {:d} held by the boost limit".format(stats["limited_boost"])
    return text


# -- the agent tool ---------------------------------------------------------------------------------------

def _pick(scene: Any, names: list[str]) -> tuple[list, str]:
    """The sound strips a call names (a movie brings its sound); none named: the selected ones, else every sound strip."""
    editor = scene.sequence_editor
    level, _channels = seq._level(editor)  # pylint: disable=protected-access
    every = list(level)
    if names:
        pool = {s.name: s for s in every}
        missing = [n for n in names if n not in pool]
        if missing:
            return [], "No strip named {:s} here".format(", ".join("“{:s}”".format(n) for n in missing))
        return seq._listen(every, [pool[n] for n in names]), ""  # pylint: disable=protected-access
    chosen = [s for s in every if s.select]
    if chosen:
        return seq._listen(every, chosen), ""  # pylint: disable=protected-access
    return sorted((s for s in every if s.type == "SOUND"), key=seq._left), ""  # pylint: disable=protected-access


def tool_level_voice(strips: Any = None, target: Any = "podcast", strength: float = 100.0, max_boost: float = lp.MAX_BOOST_DB,
                     action: str = "level") -> dict[str, Any]:
    """``level_voice`` (MCP): the wand's work without a UI, one undo step."""
    act = str(action or "level").strip().lower()
    if act not in _ACTIONS:
        return {"status": "error", "message": "action is \"level\" or \"remove\""}
    if isinstance(strips, str):
        strips = [strips] if strips else []
    names = [str(n) for n in strips or ()]
    scene = seq._tool_scene()  # pylint: disable=protected-access
    editor = scene.sequence_editor if scene is not None else None
    if editor is None:
        return {"status": "error", "message": "The Sequencer's scene has no strips"}
    sounds, problem = _pick(scene, names)
    if problem:
        return {"status": "error", "message": problem}
    if not sounds:
        return {"status": "error", "message": "No sound strip to level: name one, or select it"}
    if act == "remove":
        done = [s.name for s in sounds if remove(scene, s)]
        if done:
            seq._push_undo("Remove Levelling")  # pylint: disable=protected-access
        return {"status": "ok", "message": ("Took the levelling off {:s}".format(", ".join("“{:s}”".format(n) for n in done))
                                            if done else "None of these strips has Level Voice's keys on it"),
                "removed": done, "scene": scene.name}
    try:
        value = lp.target_for(target) if isinstance(target, str) else float(target)
        strength = float(strength)
        max_boost = float(max_boost)
    except (TypeError, ValueError):
        return {"status": "error", "message": "strength and max_boost are numbers; target is a name or a number of dB"}
    if value is None:
        return {"status": "error", "message": "target is one of: {:s} (or a number of dB, -30 to -6)".format(
            ", ".join("{:s} ({:.0f})".format(t[1], t[2]) for t in lp.TARGETS))}
    if not -30.0 <= value <= -6.0 or not 0.0 <= strength <= 100.0 or not 0.0 <= max_boost <= 30.0:
        return {"status": "error", "message": "target is -30 to -6 dB, strength 0 to 100 (%), max_boost 0 to 30 (dB)"}
    prepared = prepare(scene, sounds, bpy.context, False, channels=seq._level(editor)[1])  # pylint: disable=protected-access
    if not prepared.items:
        return {"status": "refused", "refused": [{"strip": n, "reason": r} for n, r in prepared.skipped],
                "message": prepared.skipped[0][1] if prepared.skipped else "Nothing could be read",
                "problems": prepared.notes}
    computed = compute(prepared, LevelSettings(value, strength / 100.0, max_boost))
    applied = apply(scene, computed["plans"])
    if applied["levelled"] or applied["unchanged"]:
        seq._push_undo("Level Voice")  # pylint: disable=protected-access
    st = computed["stats"]
    return {"status": "ok", "message": report_line(applied, st, prepared), "levelled": applied["levelled"],
            "unchanged": applied["unchanged"], "keys": applied["keys"], "sentences": st["sentences"],
            "target": value, "strength": strength, "max_boost": max_boost,
            "loudness_before": {k: round(st["before"][k], 1) for k in ("min", "p10", "median", "p90", "max")},
            "loudness_planned": {k: round(st["after"][k], 1) for k in ("min", "p10", "median", "p90", "max")},
            "largest_boost": round(st["largest_boost"], 1), "limited_by_peak": st["limited_peak"],
            "held_by_boost_limit": st["limited_boost"],
            "source": ("phrases" if all(i["source"] == "phrases" for i in prepared.items) else "transcript"),
            "refused": [{"strip": n, "reason": r} for n, r in prepared.skipped], "problems": prepared.notes,
            "scene": scene.name}
