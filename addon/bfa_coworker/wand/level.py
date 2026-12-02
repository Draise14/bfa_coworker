# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Level Voice (#697), the Blender side: read the sound, find the sentences, ask ``level_plan`` for the keys, and write
them as a **volume curve on the sound strip** (and take them off again).  The numbers are ``level_plan.py``'s.

* **What it reads**: the loudness reader of Remove Silences (``sequencer._analyse``, with the peaks and the channel
  mix it also reads for this wand), the sentences of the scene reader (the transcript Highlights and Edit by
  Transcript use), or, for a strip with no transcript, the phrases the reader's own speech detection finds.
* **What it does** (``level_plan.py``): first one gain for the whole strip to the target loudness, then the sentences
  evened out around that, by at most a limit; loud sounds anywhere dip to stay under full scale.
* **Where the keys go**: the sound strip's ``volume``, as keyframes on the scene's action (that is where the Sequencer
  keeps a strip's animation), found through the action's slot, linear between keys, each value the strip's own volume
  times the gain.  A linked movie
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
    "forget_session",
    "has_levelling",
    "prepare",
    "recall",
    "remember",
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
from . import scope as _scope
from . import sequencer as seq
from .settings_memory import Memory

TAG = "bfacw_level"          # custom property on a levelled strip: {"volume", "keys", "fp", "target"}
SETTINGS_PROP = "bfacw_level_settings"   # the scene's custom property: the settings Level Voice was last run with (JSON, #748)
_ACTIONS = ("level", "remove")
_MAX_VOLUME = 100.0


class LevelSettings(NamedTuple):
    target_db: float = lp.DEFAULT_TARGET_DB
    strength: float = 1.0
    max_change_db: float = lp.MAX_CHANGE_DB
    raise_whole: bool = True
    headroom_db: float = lp.DEFAULT_HEADROOM_DB      # how far under full scale the loudest sample stays (#748)


class Prepared(NamedTuple):
    """What was read: ``items`` (one dict per strip to level; its ``source`` is ``"transcript"`` or ``"phrases"``),
    ``skipped`` ``[(name, reason)]`` and ``notes`` (lines for the artist)."""

    items: list
    skipped: list
    notes: list


# -- what the dialog remembers (#748) ---------------------------------------------------------------------

_MEMORY = Memory(SETTINGS_PROP)         # the shared rules of what a dialog remembers (wand/settings_memory.py)


def forget_session(*_args: Any) -> None:
    """A file was loaded: the session copy belongs to the scenes of the file before."""
    _MEMORY.forget_session()


def remember(scene: Any, values: dict[str, Any]) -> None:
    """Keep the settings of a run on the scene (saved with the file), like Highlights and Make Chapters keep theirs.  The
    property is part of the run's undo step, so Ctrl+Z takes it back; a copy in this session, with the time of the run,
    wins over an older scene property, so an undo does not roll the remembered settings back."""
    _MEMORY.remember(scene, values)


def recall(scene: Any) -> dict[str, Any]:
    """The settings the scene remembers (the newer of the scene property and this session's copy), ``{}`` when it has
    none or they can't be read."""
    return _MEMORY.recall(scene)


def has_levelling(scene: Any, whole_edit: bool = False, limit: tuple[int, int] | None = None) -> bool:
    """True when a selected sound strip (or the sound of a selected movie or picture) carries Level Voice's tag; with
    *whole_edit*, when any sound strip of the edit does.  Cheap (Remove Levelling's poll runs on every redraw): reads the
    tag, not the curves, and looks for partners only among the tagged sounds.  *limit* (#750): only the strips that play
    inside these frames ``(first, end)`` count (Scene Frame Range)."""
    editor = getattr(scene, "sequence_editor", None)
    if editor is None:
        return False
    strips, _channels = seq._level(editor)  # pylint: disable=protected-access
    tagged = [s for s in strips if s.type == "SOUND" and _tag(s) is not None]
    if limit is not None:
        from . import scope as _scope
        tagged = _scope.overlapping(tagged, limit)
    if not tagged or whole_edit:
        return bool(tagged)
    if any(s.select for s in tagged):
        return True
    picked = [s for s in strips if s.select and s.type != "SOUND"]
    return bool(picked) and bool(seq._listen(tagged + picked, picked))  # pylint: disable=protected-access


# -- the strip's volume curve --------------------------------------------------------------------------

def _path(strip: Any) -> str:
    try:
        return strip.path_from_id("volume")
    except (AttributeError, TypeError, ValueError, RuntimeError):
        return 'sequence_editor.strips_all["{:s}"].volume'.format(strip.name)


def _channelbags(scene: Any) -> Any:
    """The channel bags holding the scene's own keys: the one of the action's slot the scene uses (layered actions,
    Blender 5), found with ``bpy_extras.anim_utils.action_get_channelbag_for_slot``; every bag of the action when that
    helper or the slot is not there (a bag of another slot has other data paths, so nothing is mistaken)."""
    data = getattr(scene, "animation_data", None)
    action = getattr(data, "action", None)
    if action is None:
        return
    slot = getattr(data, "action_slot", None)
    if slot is not None:
        try:
            from bpy_extras import anim_utils  # pylint: disable=import-error
            bag = anim_utils.action_get_channelbag_for_slot(action, slot)
        except (ImportError, AttributeError, TypeError, RuntimeError):
            bag = None
        if bag is not None:
            yield bag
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


def _heard_peaks(scene: Any, strip: Any, peaks: Any, summed: Any) -> tuple[Any, bool]:
    """The loudest sample per window as it plays (#748): the loudest channel, but a sound with Mono on plays the channels
    added (on stereo outputs by 3 dB less than the sum), and a scene that mixes down to mono plays them added.
    *summed*: the largest sample of the added channels per window (None for a mono file).  ``(peaks, whether used)``."""
    if not summed or not peaks:
        return peaks, False
    mono_out = getattr(getattr(getattr(scene, "render", None), "ffmpeg", None), "audio_channels", "") == "MONO"
    if mono_out:
        factor = 1.0
    elif getattr(getattr(strip, "sound", None), "use_mono", False) is True:
        factor = math.sqrt(0.5)
    else:
        return peaks, False
    return [max(a, b * factor) for a, b in zip(peaks, summed)], True


def prepare(scene: Any, sounds: list, context: Any = None, report_progress: bool = True, sentences: list | None = None,
            media_key: Callable[[Any], str] | None = None, channels: Any = None,
            limit: tuple[int, int] | None = None) -> Prepared:
    """Read what Level Voice needs for the sound strips *sounds*: the strips it can level, each with its envelope, its
    peaks, its sentences (the transcript's, else phrases found in the sound) and the volume it plays at; the strips it
    leaves alone and why; notes.  *sentences*: the edit's sentences (read from the scene reader when None).  *limit*
    (#750): ``(first, end)`` frames, Scene Frame Range: only that part of each sound is read and levelled, and the
    levelling leaves the volume before and after it as it was (:func:`apply`)."""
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
        scene, todo, context, report_progress, peaks=True, label="Level Voice", **({} if limit is None else {"limit": limit}))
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
        heard, summed = _heard_peaks(scene, strip, info["peaks"], info.get("peaks_sum"))
        free = info.get("free") or (info["left"], info["right"])
        items.append({"strip": strip, "name": strip.name, "env": info["env"], "peaks": heard,
                      "span": (info["left"], info["right"]),
                      "edges": (info["left"] > free[0] if limit is not None else False,       # the range cut the sound here: the
                                info["right"] < free[1] if limit is not None else False),    # volume outside it stays as it was
                      "stereo": bool(info.get("peaks_sum")), "summed": summed,
                      "sentences": mine, "source": source, "gaps": gaps, "frame0": frame0, "fps": fps,
                      "volume": volume, "base_db": 20.0 * math.log10(volume) if volume > 1e-6 else -120.0,
                      "offset_db": -float(info.get("mix_db", 0.0)), "kind": kinds[strip.name]})
    if any(i["source"] == "phrases" for i in items):
        names = ", ".join("“{:s}”".format(i["name"]) for i in items if i["source"] == "phrases")
        notes.insert(0, "No transcript for {:s}: levelled by the phrases found in the sound (sound above the "
                        "recording's own speech threshold, grouped at pauses of 0.4 s)".format(names))
    return Prepared(items, skipped, notes)


def compute(prepared: Prepared, settings: LevelSettings) -> dict[str, Any]:
    """The plans of the strips for *settings*: ``{"plans": [(item, Plan)], "stats", "lines", "line"}`` (the two preview
    lines in plain words, and both in one)."""
    plans = []
    for item in prepared.items:
        plans.append((item, lp.plan(
            item["sentences"], item["env"], item["peaks"], target_db=settings.target_db, strength=settings.strength,
            max_change_db=settings.max_change_db, gaps=item["gaps"], window_s=seq.WINDOW_S, base_db=item["base_db"],
            level_offset_db=item["offset_db"], raise_whole=settings.raise_whole, ceiling_db=-settings.headroom_db)))
    rows = [r for _i, p in plans for r in p.sentences]
    stats = lp.stats_of(rows, settings.target_db, settings.strength)
    stats["keys"] = sum(len(lp.expand_keys(p.keys)) for _i, p in plans)
    stats["dips"] = sum(int(p.stats.get("dips", 0)) for _i, p in plans)
    stats["strips"] = len(plans)
    stats["raise_whole"] = settings.raise_whole
    stats["headroom"] = settings.headroom_db
    stats["overall_by_strip"] = {i["name"]: round(p.stats.get("overall", 0.0), 2) for i, p in plans}
    stats["overall"] = max(stats["overall_by_strip"].values(), default=0.0)
    phrases = bool(plans) and all(i["source"] == "phrases" for i, _p in plans)
    lines = lp.preview_lines(stats, lp.target_label(settings.target_db), "phrase" if phrases else "sentence",
                             list(stats["overall_by_strip"].values()))
    return {"plans": plans, "stats": stats, "lines": lines, "line": " ".join(lines)}


# -- writing --------------------------------------------------------------------------------------------

def remove(scene: Any, strip: Any) -> bool:
    """Take the keys Level Voice made off *strip* and put its volume back.  True when there was something to take off.
    Keys that are not ours (no tag, or changed by hand) stay."""
    kind, _why = state(scene, strip)
    if kind != "ours":
        if kind in ("free", "edited") and _tag(strip) is not None:
            try:
                del strip[TAG]                 # a tag with no keys of ours behind it: take it off, the button goes grey
            except (KeyError, TypeError, AttributeError):
                pass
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
    """The keys as ``(frame, volume)``: ramps cut into steps of 3 dB (``level_plan.expand_keys``: a volume is a factor and
    Blender interpolates it linearly), frames rounded to a thousandth and strictly increasing (the later key wins)."""
    out: list[tuple[float, float]] = []
    for t, gain in lp.expand_keys(keys):
        frame = round(frame0 + t * fps, 3)
        value = lp.db_to_volume(volume, gain, _MAX_VOLUME)
        if out and frame <= out[-1][0]:
            out[-1] = (out[-1][0], value)
        else:
            out.append((frame, value))
    return out


def _old_points(scene: Any, strip: Any) -> list[tuple[float, float]]:
    """The ``(frame, volume)`` keys of the strip's volume curve now."""
    _bag, fcurve = curve_of(scene, strip)
    if fcurve is None:
        return []
    return sorted((float(k.co[0]), float(k.co[1])) for k in fcurve.keyframe_points)


def value_at(points: list[tuple[float, float]], frame: float, default: float) -> float:
    """The volume curve *points* plays at *frame*: linear between keys, held before the first and after the last;
    *default* without keys."""
    if not points:
        return default
    if frame <= points[0][0]:
        return points[0][1]
    for (f0, v0), (f1, v1) in zip(points, points[1:]):
        if frame <= f1:
            return v0 if f1 <= f0 else v0 + (v1 - v0) * (frame - f0) / (f1 - f0)
    return points[-1][1]


def _gain_db(value: float, volume: float) -> float:
    """How far *value* is above the strip's own *volume*, in dB."""
    return 20.0 * math.log10(max(value, 1e-6) / max(volume, 1e-6))


def edge_keys(keys: list[tuple[float, float]], left: float | None, right: float | None, start_db: float = 0.0,
              end_db: float = 0.0, ramp_db_per_s: float = lp.RAMP_DB_PER_S, min_ramp_s: float = lp.MIN_RAMP_S,
              offset_s: float = lp.RAMP_OFFSET_S) -> list[tuple[float, float]]:
    """The curve *keys* (``(second, gain dB)``) of a levelling that only covers part of a sound (Scene Frame Range,
    #750), tied to what plays outside.  With *left* (the second the range starts at): a key there at *start_db*, held,
    and then a ramp to the first key's gain that ends :data:`level_plan.RAMP_OFFSET_S` before the first sentence (the
    ramp between two sentences), or right at the start of the range when the range begins inside the sentence; with
    *right* the same at the end, back to *end_db*.  A side that is ``None`` is left as it is."""
    if not keys:
        return []
    out = list(keys)
    if left is not None:
        g0 = out[0][1]
        width = max(min_ramp_s, abs(g0 - start_db) / ramp_db_per_s)
        end = max(left + width, out[0][0] - offset_s)
        if right is not None:
            end = min(end, right)
        begin = max(left, end - width)
        out = [(left, start_db), (begin, start_db), (end, g0)] + [k for k in out if k[0] > end]
    if right is not None:
        g1 = out[-1][1]
        width = max(min_ramp_s, abs(g1 - end_db) / ramp_db_per_s)
        begin = max(left if left is not None else 0.0, min(out[-1][0] + offset_s, right - width))
        end = min(right, begin + width)
        out = [k for k in out if k[0] < begin] + [(begin, g1), (end, end_db), (right, end_db)]
    return out


def apply(scene: Any, plans: list[tuple[dict, lp.Plan]]) -> dict[str, Any]:
    """Write each plan's keys on its strip (the keys of an earlier levelling go first).  A plan with no keys leaves its
    strip as it was (an earlier levelling is taken off).  Returns ``{"levelled": [...], "unchanged": [...], "keys"}``.

    A plan of Scene Frame Range (``item["edges"]``: the range cut the sound at its start and / or end) keeps what plays
    outside the range as it was: the keys of an earlier levelling outside it stay, the volume at the range's edges is
    the one the strip had there, and the curve ramps from it to the first sentence (:func:`edge_keys`)."""
    levelled, unchanged, total = [], [], 0
    for item, plan in plans:
        strip = item["strip"]
        left_cut, right_cut = item.get("edges") or (False, False)
        old = _old_points(scene, strip) if (left_cut or right_cut) and item.get("kind") == "ours" else []
        gain_keys = list(plan.keys)
        frame0, fps, volume = item["frame0"], item["fps"], item["volume"]
        if (left_cut or right_cut) and old and not gain_keys:
            gain_keys = [(0.0, 0.0), (max(0.0, (item["span"][1] - frame0) / fps), 0.0)]      # flat at the strip's own volume
        if (left_cut or right_cut) and gain_keys:
            lo, hi = item["span"]
            gain_keys = edge_keys(
                gain_keys,
                (lo - frame0) / fps if left_cut else None, (hi - frame0) / fps if right_cut else None,
                _gain_db(value_at(old, lo, volume), volume) if left_cut else 0.0,
                _gain_db(value_at(old, hi, volume), volume) if right_cut else 0.0)
        keys = _frames(gain_keys, frame0, fps, volume)
        if keys and old:
            lo_frame, hi_frame = keys[0][0], keys[-1][0]
            head = [k for k in old if left_cut and k[0] < lo_frame]
            tail = [k for k in old if right_cut and k[0] > hi_frame]
            keys = [(round(f, 3), v) for f, v in head] + keys + [(round(f, 3), v) for f, v in tail]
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

def report_line(applied: dict[str, Any], stats: dict[str, Any], prepared: Prepared,
                limit: tuple[int, int] | None = None) -> str:
    """What it did, in one line: ``"Levelled “voice”: whole strip +19 dB to Podcast (-16), 312 sentences evened out, ..."``."""
    names = applied["levelled"]
    if not names:
        return "Nothing to change: the voice is already at the target and even"
    strips = "“{:s}”".format(names[0]) if len(names) == 1 else "{:d} sound strips".format(len(names))
    phrases = all(i["source"] == "phrases" for i in prepared.items)
    noun = "phrase" if phrases else "sentence"
    n = int(stats["sentences"])
    whole = list(stats.get("overall_by_strip", {}).values())
    if not stats.get("raise_whole", True):
        head = "whole strip left as it is"
    elif whole and max(whole) - min(whole) < 0.5:
        head = "whole strip {:s} to {:s}".format("{:+.0f} dB".format(whole[0]), lp.target_label(stats["target"]))
    else:
        head = "whole strips {:+.0f} to {:+.0f} dB to {:s}".format(min(whole or [0]), max(whole or [0]),
                                                                  lp.target_label(stats["target"]))
    text = "Levelled {:s}: {:s}, {:d} {:s}{:s} evened out, {:d} volume keys".format(
        strips, head, n, noun, "" if n == 1 else "s", applied["keys"])
    if stats["measured"] >= 2:
        text += " (spread from the 10th to the 90th percentile {:.0f} dB, planned {:.0f} dB)".format(
            stats["before"]["p90"] - stats["before"]["p10"], stats["after"]["p90"] - stats["after"]["p10"])
    if phrases:
        text += "; no transcript: phrases found in the sound"
    if stats["limited_peak"]:
        text += "; {:d} held back by the headroom ({:g} dB)".format(stats["limited_peak"], round(stats["headroom"], 1))
    if stats.get("over_headroom"):
        text += "; {:d} already louder than the headroom, left as they are".format(stats["over_headroom"])
    if stats["at_limit"]:
        text += "; {:d} held at the limit".format(stats["at_limit"])
    if limit is not None:
        text += "; only inside frames {:,d} to {:,d}, the volume outside is as it was".format(limit[0], limit[1] - 1)
    return text


# -- the agent tool ---------------------------------------------------------------------------------------

def _pick(scene: Any, names: list[str], choice: str | None = None) -> tuple[list, str, tuple[int, int] | None]:
    """The sound strips a call names (a movie brings its sound); none named: the selected ones, else every sound strip.
    *choice* (#750): the Range choice (:mod:`wand.scope`); with it the named strips take the place of the selection and
    of the whole edit.  Also the frames the levelling keeps to (Scene Frame Range; else ``None``)."""
    editor = scene.sequence_editor
    level, _channels = seq._level(editor)  # pylint: disable=protected-access
    every = list(level)
    pool = {s.name: s for s in every}
    missing = [n for n in names if n not in pool]
    if missing:
        return [], "No strip named {:s} here".format(", ".join("“{:s}”".format(n) for n in missing)), None
    if choice is not None:
        sounds, limit, _chosen = seq.range_sounds(scene, choice, [pool[n] for n in names] if names else None)
        return sounds, "", limit
    if names:
        return seq._listen(every, [pool[n] for n in names]), "", None  # pylint: disable=protected-access
    chosen = [s for s in every if s.select]
    if chosen:
        return seq._listen(every, chosen), "", None  # pylint: disable=protected-access
    return sorted((s for s in every if s.type == "SOUND"), key=seq._left), "", None  # pylint: disable=protected-access


def tool_level_voice(strips: Any = None, target: Any = "podcast", strength: float = 100.0,
                     max_change: float = lp.MAX_CHANGE_DB, raise_to_target: bool = True,
                     action: str = "level", headroom_db: Any = lp.DEFAULT_HEADROOM_DB,
                     scope: Any = None) -> dict[str, Any]:
    """``level_voice`` (MCP): the wand's work without a UI, one undo step.  *scope* (#750): ``selected``, ``scene_range`` or
    ``whole_edit`` (:mod:`wand.scope`); left out: the named strips, else the selected ones, else every sound strip."""
    choice, problem = _scope.choice_for_tool(scope)
    if problem:
        return {"status": "error", "message": problem}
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
    sounds, problem, limit = _pick(scene, names, choice)
    if problem:
        return {"status": "error", "message": problem}
    if not sounds:
        return {"status": "error", "message": ("No sound strip plays inside the scene's frame range" if limit is not None else
                                               "No sound strip to level: name one, or select it")}
    if act == "remove":
        done = [s.name for s in sounds if remove(scene, s)]
        if done:
            seq._push_undo("Remove Levelling")  # pylint: disable=protected-access
        return {"status": "ok", "message": ("Took the levelling off {:s}".format(", ".join("“{:s}”".format(n) for n in done))
                                            if done else "None of these strips has Level Voice's keys on it"),
                "removed": done, "scene": scene.name}
    try:
        value = lp.target_for(target) if isinstance(target, str) else None
        if value is None:
            if isinstance(target, bool):
                raise ValueError("target")
            value = float(target)
        strength = float(strength)
        max_change = float(max_change)
        headroom = lp.DEFAULT_HEADROOM_DB if headroom_db is None else float(headroom_db)
    except (TypeError, ValueError):
        return {"status": "error", "message": "target is {:s} or a number of dB (-30 to -6); strength, max_change and "
                                              "headroom_db are numbers".format(", ".join("{:s}".format(lp.target_label(t[2])) for t in lp.TARGETS))}
    if not -30.0 <= value <= -6.0 or not 0.0 <= strength <= 100.0 or not 0.0 <= max_change <= 30.0:
        return {"status": "error", "message": "target is -30 to -6 dB, strength 0 to 100 (%), max_change 0 to 30 (dB)"}
    if not lp.MIN_HEADROOM_DB <= headroom <= lp.MAX_HEADROOM_DB:
        return {"status": "error", "message": "headroom_db is {:g} to {:g} (dB under full scale)".format(
            lp.MIN_HEADROOM_DB, lp.MAX_HEADROOM_DB)}
    prepared = prepare(scene, sounds, bpy.context, False, channels=seq._level(editor)[1], limit=limit)  # pylint: disable=protected-access
    if not prepared.items:
        return {"status": "refused", "refused": [{"strip": n, "reason": r} for n, r in prepared.skipped],
                "message": prepared.skipped[0][1] if prepared.skipped else "Nothing could be read",
                "problems": prepared.notes}
    computed = compute(prepared, LevelSettings(value, strength / 100.0, max_change, bool(raise_to_target), headroom))
    applied = apply(scene, computed["plans"])
    if applied["levelled"] or applied["unchanged"]:
        seq._push_undo("Level Voice")  # pylint: disable=protected-access
    st = computed["stats"]
    return {"status": "ok", "message": report_line(applied, st, prepared, limit), "levelled": applied["levelled"],
            "unchanged": applied["unchanged"], "keys": applied["keys"], "sentences": st["sentences"],
            "target": value, "strength": strength, "max_change": max_change, "raise_to_target": bool(raise_to_target),
            "headroom_db": headroom,
            "overall_gain_db": st["overall_by_strip"],
            "loudness_before": {k: round(st["before"][k], 1) for k in ("min", "p10", "median", "p90", "max")},
            "loudness_planned": {k: round(st["after"][k], 1) for k in ("min", "p10", "median", "p90", "max")},
            "held_at_limit": st["at_limit"], "limited_by_peak": st["limited_peak"], "dips": st["dips"],
            "over_headroom": st.get("over_headroom", 0),
            "preview": computed["lines"],
            "source": ("phrases" if all(i["source"] == "phrases" for i in prepared.items) else "transcript"),
            "refused": [{"strip": n, "reason": r} for n, r in prepared.skipped], "problems": prepared.notes,
            "scene": scene.name}
