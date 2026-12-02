# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Remove Silences, the first Coworker operator (Tier 4m, Wand 0, #331).

``coworker.sequencer_remove_silences`` cuts the quiet parts out of the selected
sound strips -- and the same time out of every other strip, so the whole edit
stays in sync -- and closes the gaps.  No engine is needed.

* **Gather**: the selected sound strips (a selected movie brings its sound,
  ``silences.is_partner``): the sounds listened to.
* **Read**: the sound is read with ``aud`` (mono, resampled to 8 kHz, in 20 s
  chunks so a long file never sits in memory whole) into a loudness envelope of
  10 ms windows, cached per file; the window cursor and the status bar show the
  progress.
* **Preview**: the dialog shows the settings and a live line ("12 silences,
  0:41 removed").
* **Plan** (#539, ``cut_plan``): with sounds from several files, only where all
  of them are quiet; the same cuts go through every strip at that level, selected
  or not (picture, voice-over, music, titles).  A locked, retimed, scene or meta
  strip that a cut touches refuses the whole edit before anything changes, and
  says which.  Captions and other text strips over a cut are trimmed, not cut in
  pieces; one left too short to read goes.
* **Apply**: data-level ``Strip.split`` + ``strips.remove`` (no operator context
  needed), then the ripple moves what follows left; the first piece of a strip
  keeps its name; the scene end follows when it was at the end; one undo step.
* **Speed Up** (#542): the same ranges, played 2, 4 or 8 times as fast instead of cut.  Pieces are
  split at the silence edges (``_split_member``), a movie or a sound piece is retimed with the
  Sequencer's own retiming (``Strip.retiming_keys`` and ``sequencer.retiming_segment_speed_set``,
  which keeps a sound's pitch), a still or colour piece is shortened, captions are trimmed in
  proportion, and everything after moves left by the time saved (``cut_plan.SpeedMap``).
* **Tool**: :func:`tool_remove_silences` is the agents' ``remove_silences``.

Places (``SPEC.places``): the end of the Sequencer's *Strip* menu, the
*Coworker* tab of Bforartists' tabbed toolshelf (only where
``show_toolshelf_tabs`` exists and is on) and the *Coworker* tab of the
Sequencer's sidebar (Blender, and Bforartists with the toolshelf tabs off).

The same panel and Strip-menu section also hold Coworker's other video tools when
their modules are registered (:data:`OTHERS`, :data:`SUBMENUS`): Auto Captions (#376)
and Make Vertical (#333), so each shows once, in one place.
"""

from __future__ import annotations

__all__ = (
    "CATEGORY",
    "CHUNK_S",
    "COWORKER_OT_sequencer_remove_silences",
    "COWORKER_PT_sequencer_sidebar",
    "COWORKER_PT_sequencer_toolshelf",
    "CoworkerEntry",
    "NO_DIALOG",
    "LAST",
    "MODES",
    "OTHERS",
    "PANEL",
    "RATE",
    "SPEC",
    "SPEEDS",
    "SUBMENUS",
    "VIEWS",
    "WINDOW_S",
    "apply_cuts",
    "blocked_in",
    "move_frames",
    "normal_mode",
    "register",
    "remove_silences",
    "speed_up",
    "tool_remove_silences",
    "unregister",
)

import contextlib
import math
import os
import sys
import tempfile
import time
from typing import Any, Callable

import bpy  # pylint: disable=import-error
from bpy.props import BoolProperty, EnumProperty, FloatProperty  # pylint: disable=import-error
from bpy.types import Operator, Panel  # pylint: disable=import-error

from .. import short_plan
from ..shared import icon as _safe_icon
from ..strip_file import movie_filepath
from . import cut_plan, icons, scope as _scope, silences
from . import marker_entries
from . import panel_places as places
from .scene import poll as _sequencer_poll, sequencer_scene
from .spec import OperatorSpec, Param, Place, agent_line
from ..wand_progress import WandProgress, about_text as _estimate_text, video_panel_lines

CATEGORY = "Coworker"
PANEL = "Video"
# The Sequencer views with a timeline: where the panel and the Strip-menu section show (#504).
VIEWS = frozenset({"SEQUENCER", "SEQUENCER_PREVIEW"})

SPEC = OperatorSpec(
    id="sequencer.remove_silences",
    label="Remove Silences",
    description=("Cut the quiet parts of the selected sound strips out of the whole edit (picture, other "
                 "sounds, titles, captions), so it all stays in sync, and close the gaps; or keep them and "
                 "play them faster (Speed Up)"),
    icon="remove_silences",
    fallback_icon="SPEAKER",
    places=(Place.menu("SEQUENCER_MT_strip", after="sequencer.split"),
            Place.toolshelf("SEQUENCE_EDITOR", places.SHELF_CATEGORY, PANEL),
            Place.sidebar("SEQUENCE_EDITOR", CATEGORY, PANEL)),
    kind="tool", model="none", scope="selection", preview=True, undo=True,
    params=(
        Param("threshold_db", -40.0, "Threshold (dB)",
              "Quieter than this counts as silence (dB below full scale)", "", -80.0, -10.0),
        Param("min_silence", 0.4, "Minimum Silence",
              "Only quiet stretches at least this long are cut", "TIME_ABSOLUTE", 0.05, 5.0),
        Param("padding", 0.15, "Padding",
              "Quiet time kept before and after the sound, so words aren't clipped", "TIME_ABSOLUTE", 0.0, 1.0),
        Param("min_keep", 0.1, "Minimum Clip",
              "What's left between two cuts is removed too when it is shorter than this (a click, a breath)",
              "TIME_ABSOLUTE", 0.0, 2.0),
        Param("ripple", True, "Close the Gaps",
              "Move everything after each cut left, so no gaps are left (ripple)"),
        Param("update_scene_end", True, "Update Scene End",
              "When the scene ended at the end of the edit, it ends at the new end (the preview range too)"),
    ),
)

RATE = 8000           # Hz: the envelope's sample rate, plenty for speech loudness
WINDOW_S = 0.01       # one loudness value per 10 ms
CHUNK_S = 20.0        # seconds read at a time
_ENVELOPES: dict[tuple, list[float]] = {}
_UNREAD: dict[tuple, list[tuple]] = {}   # the stretches of a sound that could not be read (#692), same keys
_PEAKS: dict[tuple, list[float]] = {}    # the largest sample per window, same keys: only Level Voice reads them (#697)
_PEAKS_SUM: dict[tuple, list[float]] = {}  # the largest sample of the channels ADDED per window, same keys: what a Mono sound or a mono mix plays (#748)
_MIX: dict[tuple, float] = {}            # dB the mono mix reads above the channels' own power (0 for a mono sound, 3 for the same sound on both channels)
_ENVELOPE_LIMIT = 16
_PREVIEW: dict[str, Any] = {"groups": []}


class _Problem(Exception):
    """A strip that can't be read: the message is for the artist."""


# -- strip timing (the 5.2 names) -----------------------------------------------

def _left(strip: Any) -> int:
    return int(strip.left_handle)


def _right(strip: Any) -> int:
    return int(strip.right_handle)


def _content_start(strip: Any) -> float:
    return float(strip.content_start)


def _shown(scene: Any, strip: Any, limit: tuple[int, int] | None = None) -> tuple[int, int]:
    """The frames ``[left, right)`` of *strip* that the tools work on: its visible range, inside the frame range
    when *scene* is a short (#694; the preview range is ignored).  Remove Silences and Level Voice read and cut only
    this part; empty when the strip lies outside.  *limit* (#750): ``(first, end)``, end exclusive, the frames the
    artist chose with the Range choice (Scene Frame Range): the part is cut down to them."""
    left, right = _left(strip), _right(strip)
    short = short_plan.tool_range(scene)      # a short only; any other scene: the visible range, as always
    if short is not None:
        left, right = max(left, short[0]), min(right, short[1] + 1)
    if limit is not None:
        left, right = max(left, int(limit[0])), min(right, int(limit[1]))
    return left, max(left, right)


def _content_duration(strip: Any) -> float:
    return float(strip.content_duration)


def _move(strip: Any, delta: int) -> None:
    strip.content_start = strip.content_start + delta


def _split(strip: Any, frame: int) -> Any:
    right = strip.split(frame=int(frame), split_method="SOFT", ignore_connections=True)
    if right is None:
        raise RuntimeError("could not split {!r} at frame {:d}".format(strip.name, int(frame)))
    return right


def _fps(scene: Any) -> float:
    return scene.render.fps / (scene.render.fps_base or 1.0)


def _scene(context: Any) -> Any:
    return sequencer_scene(context) or context.scene


def _level(editor: Any) -> tuple[Any, Any]:
    """(strips, channels) of the level the artist is looking at (inside a meta strip, its own)."""
    if len(editor.meta_stack):
        meta = editor.meta_stack[-1]
        return meta.strips, getattr(meta, "channels", None)
    return editor.strips, getattr(editor, "channels", None)


def _locked(strip: Any, channels: Any) -> bool:
    if strip.lock:
        return True
    try:
        return bool(channels[strip.channel].lock)
    except (TypeError, IndexError, KeyError, AttributeError):
        return False


def _abspath(path: str, library: Any = None) -> str:
    try:
        return os.path.normpath(bpy.path.abspath(path, library=library)) if path else ""
    except (TypeError, ValueError):
        return path


def _facts(strip: Any) -> dict:
    path = ""
    if strip.type == "MOVIE":
        path = _abspath(movie_filepath(strip))
    elif strip.type == "SOUND" and strip.sound is not None:
        path = _abspath(strip.sound.filepath, strip.sound.library)
    connected = []
    for item in getattr(strip, "connections", ()) or ():
        name = getattr(item, "name", None) or getattr(getattr(item, "strip", None), "name", None)
        if name:
            connected.append(name)
    return {"name": strip.name, "type": strip.type, "channel": strip.channel, "left": _left(strip),
            "right": _right(strip), "content_start": _content_start(strip), "path": path,
            "connected": connected}


# -- gather ------------------------------------------------------------------------

def _listen(every: list, chosen: list) -> list:
    """The sound strips to listen to: the *chosen* sounds and the sounds of the chosen pictures."""
    facts = {s.name: _facts(s) for s in every}
    sounds = [s for s in chosen if s.type == "SOUND"]
    for strip in chosen:                    # a picture brings its sound
        if strip.type in silences.VISUAL_TYPES:
            for other in every:
                if other.type == "SOUND" and other not in sounds and \
                        silences.is_partner(facts[other.name], facts[strip.name]):
                    sounds.append(other)
    return sorted(sounds, key=_left)


def fits_range(strip: Any) -> bool:
    """A strip the Range choice counts for the sound tools: a sound, or a picture that may bring its sound."""
    return strip.type == "SOUND" or strip.type in silences.VISUAL_TYPES


def range_sounds(scene: Any, scope: Any, named: list | None = None) -> tuple[list, tuple[int, int] | None, str]:
    """The sound strips a Range choice (:mod:`wand.scope`) stands for in the level the artist looks at, the frames
    ``(first, end)`` they are limited to (Scene Frame Range; else ``None``) and the choice (a missing or unknown one is
    the default: Selected Strips when something fitting is selected, else Whole Edit).  A movie brings its sound.
    *named*: strips a chat tool named; they take the place of the selection and of the whole edit."""
    editor = getattr(scene, "sequence_editor", None)
    if editor is None:
        return [], None, _scope.EDIT
    every = list(_level(editor)[0])
    got = _scope.pick(scope, every, scene, fits_range, named)
    sounds = _listen(every, got.strips)
    return _scope.overlapping(sounds, got.span), got.span, got.scope


# -- read --------------------------------------------------------------------------

def _source(sound: Any) -> tuple[tuple, Any]:
    """(cache key, aud.Sound) for *sound*, from its file or its packed data."""
    import aud  # pylint: disable=import-error
    path = _abspath(sound.filepath, sound.library)
    packed = sound.packed_file
    if packed is None:
        if not path or not os.path.isfile(path):
            raise _Problem("The sound file of “{:s}” is missing: {:s}".format(sound.name, path or "(no path)"))
        return (path, os.path.getmtime(path), os.path.getsize(path)), aud.Sound(path)
    key = ("packed", sound.name_full, packed.size)
    try:
        factory = sound.evaluated_get(bpy.context.evaluated_depsgraph_get()).factory
    except (AttributeError, RuntimeError):
        factory = None
    if factory is None:                     # write the packed data out once and read that
        out = os.path.join(tempfile.gettempdir(), "bfacw_sound_{:d}_{:s}".format(
            abs(hash(key)), os.path.basename(path) or "packed.wav"))
        if not os.path.isfile(out):
            with open(out, "wb") as fh:
                fh.write(packed.data)
        factory = aud.Sound(out)
    return key, factory


UNREAD_DB = 0.0         # what a stretch that could not be read counts as: loud, never a silence (#692)


def _resampled(factory: Any) -> Any:
    mono = factory.rechannel(1)
    try:
        return mono.resample(RATE, False)
    except TypeError:
        return mono.resample(RATE)


def _length_s(factory: Any) -> float:
    """The length of the sound in seconds, from the sound itself (0.0 when it isn't known)."""
    try:
        rate = float(factory.specs[0])
        length = float(factory.length)
    except (AttributeError, TypeError, ValueError, IndexError):
        return 0.0
    return length / rate if rate > 0 and length > 0 else 0.0


def _piece(factory: Any, start_s: float, end_s: float, native: bool = False) -> Any:
    """The samples of *factory* between *start_s* and *end_s* at RATE, mono.  The piece is cut first and
    converted after: ``resample(...).limit(start, end)`` answers with no samples for many pieces when
    *start* is not on a whole sample (#692; ``speech.py`` reads the same way).  *native*: the file's own
    rate and channels, cut the same way (Level Voice's peaks, #697: what a mixdown clips on)."""
    cut = factory.limit(start_s, end_s)
    return cut.data() if native else _resampled(cut).data()


def _piece_or_gaps(factory: Any, start_s: float, end_s: float, np: Any, gaps: list | None) -> Any:
    """A piece that came back empty before the end of the sound: read again in quarters.  A quarter that
    stays empty is filled with full-scale samples (loud, never a silence) and added to *gaps*."""
    step = (end_s - start_s) / 4.0
    parts = []
    for i in range(4):
        a, b = start_s + i * step, (start_s + (i + 1) * step if i < 3 else end_s)
        try:
            part = _piece(factory, a, b)
        except Exception:  # pylint: disable=broad-exception-caught
            part = []
        if len(part) == 0:
            count = max(1, int(round((b - a) * RATE)))
            part = np.ones((count, 1)) if np is not None else [(1.0,)] * count
            if gaps is not None:
                if gaps and abs(gaps[-1][1] - a) < 1e-6:
                    gaps[-1] = (gaps[-1][0], b)
                else:
                    gaps.append((a, b))
        parts.append(part)
    return np.concatenate(parts) if np is not None else [row for part in parts for row in part]


def _native_peaks(raw: Any, first: int, count: int, t: float, start_s: float, rate: float, np: Any) -> list[float]:
    """The largest sample (any channel, absolute) of each of *count* envelope windows from window *first*,
    in the piece *raw* (the file's own rate) that starts at second *t*; 1.0 (full scale) where *raw* has no
    samples: what could not be read is never taken for quiet (#697)."""
    if count <= 0:
        return []
    if np is not None:
        a = np.abs(np.asarray(raw, dtype=np.float64)) if len(raw) else np.zeros(0)
        if a.ndim == 2:
            a = a.max(axis=1)
        edges = np.rint((np.arange(first, first + count + 1) * WINDOW_S + start_s - t) * rate).astype(np.int64)
        edges = np.clip(edges, 0, len(a))
        a = a[:int(edges[-1])]
        out = np.ones(count)
        if len(a):
            lo = edges[:-1]
            valid = lo < len(a)
            out[valid] = np.maximum.reduceat(a, lo[valid])
        return [float(v) for v in out]
    rows = [max(abs(float(v)) for v in row) if hasattr(row, "__iter__") else abs(float(row)) for row in raw]
    out = []
    for k in range(first, first + count):
        lo = max(0, int(round((k * WINDOW_S + start_s - t) * rate)))
        hi = min(len(rows), int(round(((k + 1) * WINDOW_S + start_s - t) * rate)))
        out.append(max(rows[lo:hi]) if hi > lo and lo < len(rows) else 1.0)
    return out


def _envelope_steps(factory: Any, start_s: float, end_s: float, gaps: list | None = None,
                    peaks: list | None = None, mix: dict | None = None) -> Any:
    """:func:`_envelope` as a generator: it yields the seconds read after each CHUNK_S piece and returns the
    envelope (``StopIteration.value``), so a modal operator can read a long file between redraws and stop on Esc
    (#697).  With *peaks* (a list), the largest sample of each window is appended too, read at the file's own
    rate and channels (:func:`_piece` with *native*).  *mix* (a dict, with *peaks*): the power of the channels
    mixed down to mono (``"mono"``) and of the channels on their own (``"channels"``), summed over the read, so
    the loudness of the stereo mix can be told from the mono mix's (3 dB apart for the same sound on both
    channels)."""
    try:
        import numpy as np  # pylint: disable=import-error
    except ImportError:
        np = None
    known = _length_s(factory)
    try:
        native_rate = float(factory.specs[0])
    except (AttributeError, TypeError, ValueError, IndexError):
        native_rate = 0.0
    window = int(round(RATE * WINDOW_S))
    out: list[float] = []
    carry: Any = []
    t = start_s
    while t < end_s - 1e-6:
        stop = min(t + CHUNK_S, end_s)
        first = len(out)
        data = _piece(factory, t, stop)
        if len(data) == 0 and known > 0 and t < known - 0.5:
            data = _piece_or_gaps(factory, t, min(stop, known), np, gaps)
        if np is not None:
            x = data[:, 0] if getattr(data, "ndim", 1) == 2 else data
            if len(carry):
                x = np.concatenate((carry, x))
            whole = (len(x) // window) * window
            if whole:
                blocks = x[:whole].astype(np.float64).reshape(-1, window)
                rms = np.sqrt((blocks * blocks).mean(axis=1))
                out.extend(float(v) for v in 20.0 * np.log10(np.maximum(rms, 1e-10)))
            carry = x[whole:]
        else:                               # no numpy: slower, same numbers
            x = list(carry) + [float(row[0]) for row in data]
            whole = (len(x) // window) * window
            out.extend(silences.db(v) for v in silences.window_rms(x[:whole], window))
            carry = x[whole:]
        if peaks is not None:
            raw: Any = []
            if len(data) and native_rate > 0:
                try:
                    raw = _piece(factory, t, stop, native=True)
                except Exception:  # pylint: disable=broad-exception-caught
                    raw = []
            peaks.extend(_native_peaks(raw, first, len(out) - first, t, start_s, native_rate, np))
            if mix is not None and np is not None and len(raw):
                every = np.asarray(raw, dtype=np.float64)
                if every.ndim == 2:
                    mix.setdefault("sum_peaks", []).extend(_native_peaks(
                        every.sum(axis=1)[:, None], first, len(out) - first, t, start_s, native_rate, np))
                    mix["mono"] = mix.get("mono", 0.0) + float((every.sum(axis=1) ** 2).sum())
                    mix["channels"] = mix.get("channels", 0.0) + float((every ** 2).sum())
        yield stop - start_s
        if len(data) == 0:
            break
        t = stop
    if peaks is not None:
        del peaks[len(out):]
        peaks.extend([1.0] * (len(out) - len(peaks)))
        if mix is not None and "sum_peaks" in mix:
            del mix["sum_peaks"][len(out):]
            mix["sum_peaks"].extend([1.0] * (len(out) - len(mix["sum_peaks"])))
    return out


def _envelope(factory: Any, start_s: float, end_s: float, progress: Callable[[float], None],
              gaps: list | None = None, peaks: list | None = None, mix: dict | None = None) -> list[float]:
    """dB per WINDOW_S of *factory* between *start_s* and *end_s*, read CHUNK_S at a time.

    An empty read before the length of the sound is not its end (#692): it is read again in quarters,
    and what still can't be read counts as loud (:data:`UNREAD_DB`) and is added to *gaps* as
    ``(start, end)`` seconds, so it is never taken for a silence.  *peaks*: see :func:`_envelope_steps`."""
    steps = _envelope_steps(factory, start_s, end_s, gaps, peaks, mix)
    while True:
        try:
            progress(next(steps))
        except StopIteration as done:
            return done.value


def _retimed(strip: Any, factory: Any, fps: float) -> bool:
    """Retiming keys that change the speed: the sound no longer maps 1:1 to frames."""
    keys = getattr(strip, "retiming_keys", None)
    if keys is None or len(keys) == 0:
        return False
    if len(keys) > 2:
        return True
    try:
        rate = factory.specs[0]
        natural = factory.length / rate * fps if factory.length > 0 and rate > 0 else None
    except (AttributeError, TypeError, ZeroDivisionError):
        natural = None
    return natural is not None and abs(_content_duration(strip) - natural) > 1.5


def _speed_changed(strip: Any, fps: float) -> bool:
    """Any strip: retimed (#539).  A sound is measured against its file; for a picture
    Blender's own test is used (two or more retiming keys)."""
    keys = getattr(strip, "retiming_keys", None)
    if keys is None or len(keys) < 2:
        return False
    if strip.type == "SOUND" and strip.sound is not None:
        try:
            return _retimed(strip, _source(strip.sound)[1], fps)
        except Exception:  # pylint: disable=broad-exception-caught
            return True
    return True


def _read_jobs(scene: Any, sounds: list, limit: tuple[int, int] | None = None) -> tuple[list[tuple], list[str], list[tuple], list[str]]:
    """What to read: ``[(sound, cache key, factory, t0, t1)]``, the problems for the artist, the spans that
    can't be read (``blocked``) and the names of the retimed sounds.  *limit* (#750): only the part of each sound
    inside these frames is read."""
    fps = _fps(scene)
    problems, blocked = [], []
    retimed: list[str] = []
    plans = []
    for sound in sounds:
        if sound.sound is None:
            problems.append("“{:s}” has no sound data-block".format(sound.name))
            blocked.append((_left(sound), _right(sound)))
            continue
        try:
            key, factory = _source(sound.sound)
        except _Problem as ex:
            problems.append(str(ex))
            blocked.append((_left(sound), _right(sound)))
            continue
        except Exception as ex:  # pylint: disable=broad-exception-caught
            problems.append("Can't read the sound of “{:s}”: {!s}".format(sound.name, ex))
            blocked.append((_left(sound), _right(sound)))
            continue
        if _retimed(sound, factory, fps):
            retimed.append(sound.name)
            blocked.append((_left(sound), _right(sound)))
            continue
        shown_left, shown_right = _shown(scene, sound, limit)
        if shown_right <= shown_left:
            problems.append("“{:s}” lies outside {:s}: left alone".format(
                sound.name, "the frame range" if limit is not None else "this short's frame range"))
            continue                 # outside the short's range: nothing of it is shown, so nothing is read
        t0, t1 = silences.sound_window(shown_left, shown_right, _content_start(sound),
                                       getattr(sound, "sound_offset", 0.0), fps)
        plans.append((sound, key + (round(t0, 4), round(t1, 4)), factory, t0, t1))
    return plans, problems, blocked, retimed


def _mix_db(mix: dict | None) -> float:
    """How far (dB) the mono mix of the channels reads above the power of the channels themselves."""
    if not mix or mix.get("mono", 0.0) <= 0 or mix.get("channels", 0.0) <= 0:
        return 0.0
    return 10.0 * math.log10(mix["mono"] / mix["channels"])


def _remember(key: tuple, env: list[float], gaps: list[tuple], peaks: list[float] | None,
              mix: dict | None = None) -> None:
    """Keep a read in the cache (at most _ENVELOPE_LIMIT sounds)."""
    if key not in _ENVELOPES and len(_ENVELOPES) >= _ENVELOPE_LIMIT:
        old = next(iter(_ENVELOPES))
        _UNREAD.pop(old, None)
        _PEAKS.pop(old, None)
        _PEAKS_SUM.pop(old, None)
        _MIX.pop(old, None)
        _ENVELOPES.pop(old)
    _ENVELOPES[key] = env
    _UNREAD[key] = gaps
    if peaks is None:
        _PEAKS.pop(key, None)
        _PEAKS_SUM.pop(key, None)
        _MIX.pop(key, None)
    else:
        _PEAKS[key] = peaks
        if mix and mix.get("sum_peaks"):
            _PEAKS_SUM[key] = mix["sum_peaks"]
        else:
            _PEAKS_SUM.pop(key, None)         # a mono sound: its one channel is the sum
        _MIX[key] = _mix_db(mix)


def _cached(key: tuple, peaks: bool) -> bool:
    return key in _ENVELOPES and (not peaks or key in _PEAKS)


def _warm_steps(scene: Any, sounds: list, peaks: bool = True, limit: tuple[int, int] | None = None) -> Any:
    """Read what :func:`_analyse` would read, a piece at a time, into the cache: a generator that yields
    ``(seconds done, seconds in all, sound name, number, count)`` after each piece, so a modal operator can show
    the progress and stop on Esc between pieces (#697).  Reads that fail are left for ``_analyse`` to name."""
    plans = [p for p in _read_jobs(scene, sounds, limit)[0] if not _cached(p[1], peaks)]
    total = sum(max(0.0, p[4] - p[3]) for p in plans) or 1.0
    done = 0.0
    for index, (sound, key, factory, t0, t1) in enumerate(plans):
        gaps: list[tuple] = []
        pk: list[float] | None = [] if peaks else None
        mix: dict = {}
        steps = _envelope_steps(factory, t0, t1, gaps, pk, mix)
        try:
            while True:
                try:
                    seconds = next(steps)
                except StopIteration as over:
                    _remember(key, over.value, gaps, pk, mix)
                    break
                yield done + seconds, total, sound.name, index + 1, len(plans)
        except Exception:  # pylint: disable=broad-exception-caught
            pass
        done += max(0.0, t1 - t0)


def _analyse(scene: Any, sounds: list, context: Any = None, report_progress: bool = True,
             peaks: bool = False, label: str = "Remove Silences",
             limit: tuple[int, int] | None = None) -> tuple[list[dict], list[str], list[tuple]]:
    """Read each sound: ``[{"sound", "env", "t0", "t1", ...}]``, problems for the artist,
    and the spans of the sounds that couldn't be read (never cut: their words are unknown).
    *peaks* (Level Voice, #697): each info also has ``"peaks"``, the largest sample per window.  *limit* (#750): only
    the part of each sound inside these frames ``(first, end)`` is read (and shown in ``"left"`` / ``"right"``)."""
    fps = _fps(scene)
    wm = getattr(context, "window_manager", None) if report_progress else None
    infos: list[dict] = []
    plans, problems, blocked, retimed = _read_jobs(scene, sounds, limit)
    total = sum(max(0.0, p[4] - p[3]) for p in plans) or 1.0
    done = 0.0
    if wm is not None and plans:
        wm.progress_begin(0, 1000)
    try:
        for index, (sound, key, factory, t0, t1) in enumerate(plans):
            env = _ENVELOPES.get(key)
            if env is None or (peaks and key not in _PEAKS):
                name = sound.name

                def progress(seconds, _base=done, _name=name, _i=index):
                    if wm is not None:
                        wm.progress_update(int(1000 * min(1.0, (_base + seconds) / total)))
                        _status(context, "{:s}: reading “{:s}” ({:d}/{:d}), {:d}%".format(
                            label, _name, _i + 1, len(plans), int(100 * min(1.0, (_base + seconds) / total))))
                gaps: list[tuple] = []
                pk: list[float] | None = [] if peaks else None
                mix: dict = {}
                try:
                    env = (_envelope(factory, t0, t1, progress, gaps, pk, mix) if peaks else
                           _envelope(factory, t0, t1, progress, gaps))
                except Exception as ex:  # pylint: disable=broad-exception-caught
                    problems.append("Can't read the sound of “{:s}”: {!s}".format(name, ex))
                    blocked.append((_left(sound), _right(sound)))
                    continue
                _remember(key, env, gaps, pk, mix)
            unread = _UNREAD.get(key, [])
            if unread:
                problems.append(_unread_note(sound.name, unread))
            done += max(0.0, t1 - t0)
            infos.append({"sound": sound, "env": env, "t0": t0, "t1": t1, "fps": fps,
                          "content_start": _content_start(sound), "offset": getattr(sound, "sound_offset", 0.0),
                          "left": _shown(scene, sound, limit)[0], "right": _shown(scene, sound, limit)[1],
                          "free": _shown(scene, sound),            # what it shows without the range: the edges the range cut
                          "name": sound.name,
                          "gaps": list(unread), "peaks": _PEAKS.get(key) if peaks else None,
                          "peaks_sum": _PEAKS_SUM.get(key) if peaks else None,
                          "mix_db": _MIX.get(key, 0.0) if peaks else 0.0})
    finally:
        if wm is not None and plans:
            wm.progress_end()
            _status(context, None)
    problems.extend(_retimed_notes(retimed))
    return infos, problems, blocked


def _clock(seconds: float) -> str:
    seconds = int(round(seconds))
    return "{:d}:{:02d}:{:02d}".format(seconds // 3600, seconds // 60 % 60, seconds % 60) if seconds >= 3600         else "{:d}:{:02d}".format(seconds // 60, seconds % 60)


_UNREAD_MARK = "could not be read"


def _unread_note(name: str, gaps: list[tuple]) -> str:
    """The line for the stretches of a sound the reader could not get (#692): they are left alone."""
    total = sum(b - a for a, b in gaps)
    where = ", ".join("{:s} to {:s}".format(_clock(a), _clock(b)) for a, b in gaps[:3])
    return ("{:d} stretch{:s} of the sound file of “{:s}” {:s} (at {:s}{:s} of the file, {:.0f} s in all): "
            "left alone, not cut").format(len(gaps), "" if len(gaps) == 1 else "es", name, _UNREAD_MARK, where,
                                          ", ..." if len(gaps) > 3 else "", total)


def _retimed_notes(names: list[str]) -> list[str]:
    """One line per retimed sound, or one line for many (Speed Up leaves a retimed piece at every silence)."""
    if len(names) <= 2:
        return ["“{:s}” is retimed (its speed changed): not cut".format(n) for n in names]
    return ["{:d} sound strips are retimed (sped up, or their speed changed): not listened to, not cut".format(len(names))]


def _status(context: Any, text: str | None) -> None:
    from ..wand_progress import StatusBar
    StatusBar.note_other(text)          # #694: the shared progress lines know this text is not theirs to clear
    try:
        context.workspace.status_text_set(text)
    except (AttributeError, RuntimeError):
        pass


def _cuts(info: dict, threshold_db: float, min_silence: float, padding: float, min_keep: float) -> list[tuple]:
    """The quiet timeline frames of one sound (empty when all of it is quiet: then it isn't listened to)."""
    ranges = silences.find_silences(info["env"], WINDOW_S, threshold_db, min_silence, padding, min_keep,
                                    total_s=max(0.0, info["t1"] - info["t0"]))
    ranges = [(s + info["t0"], e + info["t0"]) for s, e in ranges]
    frames = silences.to_frames(ranges, info["fps"], info["content_start"], info["offset"],
                                info["left"], info["right"])
    if frames == [(info["left"], info["right"])]:
        info["all_quiet"] = True
        return []
    info["all_quiet"] = False
    return frames


def _common(infos: list[dict], blocked: list[tuple], settings: tuple) -> tuple[list[tuple], list[str]]:
    """The cuts for every strip: where every sound listened to is quiet (#539); the names of
    the sounds quiet all the way through (not listened to)."""
    listeners, quiet = [], []
    for info in infos:
        frames = _cuts(info, *settings)
        if info.get("all_quiet"):
            quiet.append(info["name"])
            continue
        span = info.get("span")
        if span:                            # its picture is a frame or two longer
            listeners.append(cut_plan.stretch_edges(info["left"], info["right"], frames, span[0], span[1]))
        else:
            listeners.append((info["left"], info["right"], frames))
    listeners.extend((left, right, []) for left, right in blocked)
    return cut_plan.common_cuts(listeners), quiet


OVERHANG = 2        # frames a movie's picture may run past its own sound (container rounding)


def _overhang(infos: list[dict], every: list) -> None:
    """Each sound's span stretched to the picture of its file when that is a frame or two
    longer, so a trailing silence takes the picture's last frames too (no 1-frame piece)."""
    facts = {s.name: _facts(s) for s in every if s.type in ("MOVIE", "SOUND")}
    for info in infos:
        mine = facts.get(info["name"])
        if mine is None:
            continue
        left, right = info["left"], info["right"]
        for other in every:
            if other.type != "MOVIE" or not silences.is_partner(mine, facts[other.name]):
                continue
            l2, r2 = _left(other), _right(other)
            if abs(l2 - info["left"]) <= OVERHANG and abs(r2 - info["right"]) <= OVERHANG:
                left, right = min(left, l2), max(right, r2)
        if (left, right) != (info["left"], info["right"]):
            info["span"] = (left, right)


# -- apply -------------------------------------------------------------------------

_TAG = "bfacw_caption"      # captions.TAG: a caption strip's tag (its role, the line of a word strip)


# Strip types a piece of which can be played faster (retimed, or just shortened when it has no
# time inside): the rest refuses Speed Up where a silence touches it (#542).
SPED_TAG = "bfacw_sped"          # custom property on a piece Speed Up retimed: the factor
PUNCH_TAG = "coworker_punch_in"  # Zoom To's tag (reframe_plain.PUNCH): a later piece of a split does not keep it
SPEEDABLE = frozenset({"MOVIE", "SOUND", "IMAGE", "COLOR", "ADJUSTMENT", "TEXT"})


def _describe(every: list, channels: Any, fps: float, speed: bool = False) -> list[dict]:
    """Every strip at the level as :func:`cut_plan.plan` reads it.  *speed*: for Speed Up (#542),
    which can't follow a piece that plays faster."""
    transitions = {}
    for strip in every:
        if getattr(strip, "input_2", None) is not None:
            for item in (strip.input_1, strip.input_2):
                if item is not None:
                    transitions[item.name] = strip.name
    out = []
    for strip in every:
        follows = getattr(strip, "input_1", None) is not None
        refuse = ""
        if strip.type == "SCENE":
            refuse = "is a scene strip: cut it by hand"
        elif strip.type == "META":
            refuse = "is a meta strip: cut inside it (Tab), or by hand"
        elif getattr(strip, "input_2", None) is not None:
            refuse = "is a transition over a cut: remove it first"
        elif strip.name in transitions:
            refuse = "has a transition (“{:s}”) on it: remove it first".format(transitions[strip.name])
        elif _speed_changed(strip, fps):
            refuse = ("was sped up by Speed Up: undo that first (Ctrl+Z), or use Cut instead"
                      if strip.get(SPED_TAG) is not None else "is retimed (its speed changed): reset its retiming first")
        elif speed and follows:
            refuse = "is an effect strip on a silence: remove it first, or use Cut"
        elif speed and strip.type == "IMAGE" and len(getattr(strip, "elements", ()) or ()) > 1:
            refuse = "is an image sequence (it has no time to speed up): use Cut"
        elif speed and strip.type not in SPEEDABLE:
            refuse = "can't be played faster ({:s} strip): use Cut".format(strip.type.lower())
        row = {"name": strip.name, "left": _left(strip), "right": _right(strip),
               "kind": "follow" if follows else ("text" if strip.type == "TEXT" else "media"),
               "locked": _locked(strip, channels), "refuse": refuse}
        if strip.type == "TEXT":
            tag = strip.get(_TAG)
            if tag is not None and hasattr(tag, "get") and tag.get("role") == "word":
                row["line"] = str(tag.get("line", ""))
        out.append(row)
    return out


def _cut_member(strips: Any, strip: Any, frames: list[tuple]) -> list:
    """Remove *frames* from *strip* (split + remove); the pieces kept, in time order."""
    # Strip.split() and strips.remove() free strips without stopping the Sequencer's
    # prefetch first; it is stopped here, before the first split (#536).
    from .prefetch import remove_strips, stop_prefetch
    stop_prefetch(strip)
    piece, kept = strip, []
    for first, end in frames:
        if piece is None:
            break
        left, right = _left(piece), _right(piece)
        if end <= left:
            continue
        if first >= right:
            break
        first, end = max(first, left), min(end, right)
        if first > left:
            middle = _split(piece, first)
            kept.append(piece)
        else:
            middle = piece
        rest = _split(middle, end) if end < right else None
        remove_strips(strips, [middle])
        piece = rest
    if piece is not None:
        kept.append(piece)
    return kept


def _sweep(strips: Any, cuts: Any, text_too: bool) -> None:
    """What a split of an effect's input split along with it (Blender splits the whole chain):
    the parts inside a cut go too."""
    for _round in range(3):
        todo = []
        for strip in strips:
            if getattr(strip, "input_1", None) is not None or (strip.type == "TEXT" and not text_too):
                continue
            touched = cuts.touching(_left(strip), _right(strip))
            if touched:
                todo.append((strip, touched))
        if not todo:
            return
        for strip, touched in todo:
            _cut_member(strips, strip, touched)


def _drop(scene: Any, strips: Any, doomed: list) -> list[str]:
    """Remove the text strips that keep too little to read, and their animation."""
    from .prefetch import remove_strips
    names = [s.name for s in doomed]
    remove_strips(strips, doomed)         # with the prefetch stopped first (#536)
    if names:
        try:
            from ..captions_ops import _drop_fcurves  # #376: the evaluated action keeps them otherwise
            _drop_fcurves(scene, names)
        except Exception:  # pylint: disable=broad-exception-caught
            pass
    return names


def _signature(strip: Any) -> str:
    """The caption's signature as it is now (#552: ``captions.caption_signature``)."""
    from ..captions import caption_signature
    return caption_signature(strip.text, _right(strip) - _left(strip), strip.channel, tuple(strip.location))


def _unedited(strip: Any) -> bool:
    """A caption still as Coworker made it (its signature matches): Remove Silences may re-sign it."""
    tag = strip.get(_TAG) if strip.type == "TEXT" else None
    sig = tag.get("sig") if tag is not None and hasattr(tag, "get") else None
    if not sig:
        return False
    try:
        return sig == _signature(strip)
    except Exception:  # pylint: disable=broad-exception-caught
        return False


def _resign(strip: Any) -> None:
    """Trimmed or cut by Remove Silences is not a hand edit: the caption's signature follows (#552)."""
    tag = strip.get(_TAG)
    if tag is not None:
        try:
            tag["sig"] = _signature(strip)
        except Exception:  # pylint: disable=broad-exception-caught
            pass


def _refit(scene: Any, names: list[str]) -> None:
    """Captions trimmed or cut here, still as Coworker made them: their animation preset fits
    their frames again (#542: a fade-out at the new end, not past it)."""
    if not names:
        return
    try:
        from ..captions_ops import refit_captions
        refit_captions(scene, names)
    except Exception:  # pylint: disable=broad-exception-caught
        pass


def _text_pieces(every: list, pieces: dict, new_names: dict, fresh: set) -> None:
    """Close the Gaps off: the pieces of a cut caption keep it unedited (re-signed), and its
    word strips name the piece they are in, not the first one."""
    lines = {}
    for original, ps in pieces.items():
        if original in fresh:
            for piece in ps:
                _resign(piece)
        if len(ps) > 1:
            lines[original] = [(_left(p), _right(p), n) for p, n in zip(ps, new_names.get(original, []))]
    if not lines:
        return
    for strip in every:
        tag = strip.get(_TAG) if strip.type == "TEXT" else None
        if tag is None or not hasattr(tag, "get") or tag.get("role") != "word":
            continue
        spans = lines.get(str(tag.get("line", "")))
        if not spans:
            continue
        home = next((n for a, b, n in spans if a <= _left(strip) < b), None)
        if home and home != tag.get("line"):
            fixed = _unedited(strip)
            tag["line"] = home
            if fixed:
                _resign(strip)


def _at(cuts: Any, frame: float) -> int:
    """Where *frame* lands (whole frames: Speed Up's map is fractional inside a piece that plays faster)."""
    return int(math.floor(cuts.map(frame) + 0.5))


def _ripple(strips: Any, cuts: Any, trims: dict) -> None:
    """Close the cuts up: everything moves left by the time cut before it, and a text strip
    over a cut is trimmed to what it keeps (in time order, so nothing lands on another strip)."""
    for strip in sorted(strips, key=_left):
        if getattr(strip, "input_1", None) is not None:
            continue                        # effects follow their inputs
        left = _left(strip)
        new = trims.get(strip.name)
        if new is None:
            shift = left - _at(cuts, left)
            if shift:
                _move(strip, -shift)
            continue
        new_left, new_right = int(new[0]), int(new[1])
        fresh = _unedited(strip)
        if new_right - new_left < _right(strip) - left:
            strip.right_handle = left + (new_right - new_left)
        if new_left != left:
            _move(strip, new_left - left)   # its keys (Bold Pop) move with it
        tag = strip.get(_TAG) if strip.type == "TEXT" else None
        offsets = tag.get("word_frames") if tag is not None and hasattr(tag, "get") else None
        if offsets:                         # #497: Make Vertical lays the words out again from these
            try:
                tag["word_frames"] = [_at(cuts, left + int(o)) - new_left for o in offsets]
            except (TypeError, ValueError, KeyError):
                pass
        if fresh:                           # trimmed by the cut, not by hand (#552)
            _resign(strip)


def _rename(editor: Any, pieces: dict) -> dict[str, list[str]]:
    """The first piece of each strip keeps its name, the others are numbered from it (#539)."""
    moving = {p.as_pointer() for ps in pieces.values() for p in ps}
    every = editor.strips_all if hasattr(editor, "strips_all") else editor.sequences_all
    used = {s.name for s in every if s.as_pointer() not in moving} | set(pieces)
    wanted = {}
    for original, ps in pieces.items():
        names = cut_plan.piece_names(original, len(ps), used - {original})
        used.update(names)
        wanted[original] = names
    pairs = [(p, name) for original, ps in pieces.items() for p, name in zip(ps, wanted[original])]
    for index, (p, name) in enumerate(pairs):       # out of the way first: no clash among them
        if p.name != name:
            p.name = "bfacw_piece_{:d}".format(index)
    for p, name in pairs:
        if p.name != name:
            p.name = name
    return {original: [p.name for p in ps] for original, ps in pieces.items()}


def _untag(pieces: dict) -> None:
    """The later pieces of a split strip do not keep Zoom To's punch-in tag (its keys stay on the first piece, by name)."""
    for ps in pieces.values():
        for piece in ps[1:]:
            try:
                del piece[PUNCH_TAG]
            except (KeyError, TypeError, AttributeError):
                pass


def _content_end(strips: Any) -> int:
    return max((_right(s) for s in strips), default=0)


def _sped(scene: Any, cuts: list[tuple], speed: Any, update_end: bool) -> dict[str, Any]:
    """Speed Up's answer for ``remove_silences``: :func:`speed_up` and the report line."""
    out = speed_up(scene, cuts, float(speed), update_end, "Remove Silences")
    if out["status"] != "ok":
        return out
    message = "Sped up {:d} silence{:s} {:g}x ({:s} now plays in {:s}, {:s} saved)".format(
        out["cuts"], "" if out["cuts"] == 1 else "s", out["speed"], silences.format_duration(out["sped_seconds"]),
        silences.format_duration(max(0.0, out["sped_seconds"] - out["seconds_removed"])),
        silences.format_duration(out["seconds_removed"]))
    dropped = out["captions_dropped"]
    if dropped:
        message += "; {:d} caption{:s} too short to read went".format(len(dropped), "" if len(dropped) == 1 else "s")
    if out["scene_end_changed"]:
        message += "; the scene now ends at frame {:d}".format(scene.frame_end)
    return dict(out, message=message, mode="SPEED")


MODES = (("CUT", "Cut", "Cut the quiet parts out of the edit and close the gaps", "X"),
         ("SPEED", "Speed Up", "Keep the quiet parts but play them faster: picture and sound together, the "
                               "sound keeps its pitch", "FF"))
SPEEDS = tuple((str(f), "{:d}x".format(f), "Play the quiet parts {:d} times as fast".format(f), "FF", i)
               for i, f in enumerate(cut_plan.SPEED_FACTORS))
DEFAULT_SPEED = 4


def normal_mode(mode: Any) -> str:
    """``"CUT"`` or ``"SPEED"`` from a mode as an agent or a dialog writes it (``cut``, ``speed_up``, ``Speed Up``...)."""
    text = str(mode or "CUT").strip().upper().replace(" ", "_").replace("-", "_")
    return "SPEED" if text in ("SPEED", "SPEED_UP", "SPEEDUP", "FAST") else "CUT"


def remove_silences(scene: Any, settings: tuple, names: list[str] | None = None, ripple: bool = True,
                    update_end: bool = True, context: Any = None, report_progress: bool = True,
                    frame_range: tuple[int, int] | None = None, mode: str = "CUT",
                    speed: float = DEFAULT_SPEED, max_share: float | None = None,
                    min_keep_s: float = 0.0, scope: str | None = None) -> dict[str, Any]:
    """Remove the silences of *names* (or of the selected strips) from the whole edit (#539), or with
    *mode* ``"SPEED"`` play them *speed* times faster instead (#542: 2, 4 or 8; the gaps always close).

    *settings*: (threshold dB, minimum silence, padding, minimum clip).  The answer has
    ``status`` (``ok``, ``nothing``, ``refused`` or ``error``), a ``message``, and with
    ``ok`` the cuts, the time removed, the new names per strip and the new end frame.
    Nothing changes unless the status is ``ok`` (or ``error`` with ``changed``).

    *frame_range* (#615): ``(first, end)``, end exclusive.  Only the silences inside these frames go
    (Make Short polishes a pick without touching the rest of the edit); a strip that can't follow a cut
    outside the range is not asked.

    *max_share* (#692): with *frame_range*, the most of the range (0 to 1) that may go, and *min_keep_s* the
    least that must stay; asking for more answers ``status`` ``too_much`` and changes nothing.

    *scope* (#750): the Range choice, ``"SELECTED"``, ``"SCENE"`` or ``"EDIT"`` (:mod:`wand.scope`).  Left out: the
    named strips, else the selected ones, as before.  Scene Frame Range reads only the part of each sound inside the
    scene's frame range (the preview range while it is on) and cuts only inside it.
    """
    editor = scene.sequence_editor
    if editor is None:
        return {"status": "nothing", "message": "The scene “{:s}” has no strips".format(scene.name)}
    strips, _channels = _level(editor)
    every = list(strips)
    if names:
        pool = {s.name: s for s in every}
        missing = [n for n in names if n not in pool]
        if missing:
            return {"status": "error", "message": "No strip named {:s} here".format(
                ", ".join("“{:s}”".format(n) for n in missing))}
        chosen = [pool[n] for n in names]
    else:
        chosen = [s for s in every if s.select]
    limit = None
    sounds = _listen(every, chosen)
    if _scope.normal(scope) is not None:
        sounds, limit, _choice = range_sounds(scene, scope, chosen if names else None)
        if limit is not None and frame_range is None:
            frame_range = limit
    if not sounds:
        if limit is not None:
            return {"status": "nothing", "message": "No sound strip plays inside the scene's frame range"}
        if _scope.normal(scope) == _scope.EDIT:
            return {"status": "nothing", "message": "The edit has no sound strip (or movie strip with its sound)"}
        return {"status": "nothing", "message": "Select one or more sound strips (or the movie strips that go with them)"}
    infos, problems, blocked = _analyse(scene, sounds, context, report_progress,
                                        **({} if limit is None else {"limit": limit}))
    _overhang(infos, every)
    cuts, quiet = _common(infos, blocked, settings)
    if frame_range is not None:
        cuts = cut_plan.within(cuts, int(frame_range[0]), int(frame_range[1]))
    notes = ["“{:s}” is quiet all the way through: not listened to".format(n) for n in quiet]
    base = {"problems": problems, "notes": notes, "listened": [s.name for s in sounds]}
    fast = normal_mode(mode) == "SPEED"
    unread = [p for p in problems if _UNREAD_MARK in p]
    problems = [p for p in problems if _UNREAD_MARK not in p]      # said once: in the message
    base["problems"] = problems
    tail = "; " + "; ".join(unread) if unread else ""
    if cuts and frame_range is not None and (max_share is not None or min_keep_s > 0) and not fast:
        span = max(1, int(frame_range[1]) - int(frame_range[0]))
        gone = silences.removed_frames(cuts)
        keeps = (span - gone) / _fps(scene)
        if (max_share is not None and gone > max_share * span) or keeps < min(min_keep_s, span / _fps(scene)):
            return dict(base, status="too_much", removed_frames=gone, range_frames=span, unread=tail, message=(
                "it would take {:.0f}% of the pick ({:s} of {:s})".format(
                    100.0 * gone / span, silences.format_duration(gone / _fps(scene)),
                    silences.format_duration(span / _fps(scene)))))
    if not cuts:
        left_out = [p for p in problems if "outside this short" in p]
        if left_out:
            tail += "; " + "; ".join(left_out)
        return dict(base, status="nothing", message=(
            "Nothing is quiet enough to {:s} (below {:.0f} dB for {:.2f} s or more{:s}): try a higher threshold "
            "or a shorter minimum silence".format("speed up" if fast else "remove", settings[0], settings[1],
                                                  ", in every sound at once" if len(sounds) > 1 else "") + tail))
    end0 = _range_end(scene) if limit is not None else 0
    if fast:
        sped = _sped(scene, cuts, speed, update_end)
        if limit is not None and sped.get("status") == "ok":
            moved = _follow_range(scene, end0, int(round(sped.get("seconds_removed", 0.0) * _fps(scene))))
            if moved:
                sped["message"] = sped.get("message", "") + moved
        if tail and sped.get("message"):
            sped["message"] += tail
        return dict(base, **sped)
    out = apply_cuts(scene, cuts, ripple, update_end, "Remove Silences")
    if out["status"] != "ok":
        return dict(base, **out)
    range_moved = _follow_range(scene, end0, out["frames_removed"]) if limit is not None and ripple else ""
    seconds = out["seconds_removed"]
    message = "Removed {:d} silence{:s} ({:s}) from the edit{:s}{:s}".format(
        out["cuts"], "" if out["cuts"] == 1 else "s", silences.format_duration(seconds),
        "" if ripple else ", gaps left open",
        "" if limit is None else ", inside frames {:,d} to {:,d}".format(limit[0], limit[1] - 1))
    dropped = out["captions_dropped"]
    if dropped:
        message += "; {:d} caption{:s} too short to read went".format(len(dropped), "" if len(dropped) == 1 else "s")
    if out["scene_end_changed"]:
        message += "; the scene now ends at frame {:d}".format(scene.frame_end)
    return dict(base, **dict(out, message=message + range_moved + tail))


def _range_end(scene: Any) -> int:
    """The last frame of the scene range in use: the preview range's while that is on, else the scene's."""
    return int(scene.frame_preview_end if getattr(scene, "use_preview_range", False) else scene.frame_end)


def _follow_range(scene: Any, end_before: int, removed: int) -> str:
    """After a run limited to the scene range closed the gaps inside it, the range ends *removed* frames sooner: what is
    inside it afterwards is what was inside before, not the material that moved up from behind it.  Left alone when the
    run itself already moved the end (a range that ended where the edit did).  Returns the sentence for the report."""
    if removed <= 0 or _range_end(scene) != end_before:
        return ""
    preview = bool(getattr(scene, "use_preview_range", False))
    start = int(scene.frame_preview_start if preview else scene.frame_start)
    new_end = max(start, end_before - int(removed))
    if preview:
        scene.frame_preview_end = new_end
    else:
        scene.frame_end = new_end
    return "; the {:s}range now ends at frame {:d}".format("preview " if preview else "scene ", new_end)


def apply_cuts(scene: Any, cuts: list[tuple], ripple: bool = True, update_end: bool = True,
               what: str = "Remove Silences") -> dict[str, Any]:
    """Remove the timeline frames *cuts* (``[(first, end)]``) from every strip at the level the
    artist is looking at, with Remove Silences' plan (#539): picture and sound together, every
    other track in step, captions trimmed (one too short to read goes), locked / retimed /
    scene / meta strips over a cut refusing the whole edit before anything changes, the first
    piece keeping its name, the gaps closed (*ripple*) and the scene end following.  Edit by
    Transcript (#498) cuts words with it.  No undo step of its own.

    ``status``: ``ok``, ``nothing``, ``refused`` or ``error`` (``changed``: press Ctrl+Z)."""
    editor = scene.sequence_editor
    if editor is None or not cuts:
        return {"status": "nothing", "message": "Nothing to cut", "refused": []}
    strips, channels = _level(editor)
    every = list(strips)
    fps = _fps(scene)
    the_plan = cut_plan.plan(_describe(every, channels, fps), cuts, ripple, fps)
    if the_plan["refused"]:
        refused = [{"strip": n, "reason": r} for n, r in the_plan["refused"]]
        listed = "; ".join("“{:s}” {:s}".format(n, r) for n, r in the_plan["refused"][:4])
        more = len(the_plan["refused"]) - 4
        return {"status": "refused", "refused": refused, "message": (
            "Nothing was cut, so the edit stays in sync: {:s}{:s}".format(
                listed, " (and {:d} more)".format(more) if more > 0 else ""))}
    end0 = _content_end(editor.strips)
    by_name = {s.name: s for s in every}
    cuts_index = cut_plan.Cuts(the_plan["cuts"])
    texts = {n for n in the_plan["cut"] if by_name[n].type == "TEXT"}  # read now: a cut may free the strip
    fresh = {n for n in texts if _unedited(by_name[n])}               # captions cut with the gaps left
    trimmed = [n for n in the_plan["trim"] if n in by_name and by_name[n].type == "TEXT" and _unedited(by_name[n])]
    try:
        pieces = {name: _cut_member(strips, by_name[name], ranges) for name, ranges in the_plan["cut"].items()}
        _sweep(strips, cuts_index, not ripple)
        dropped = _drop(scene, strips, [by_name[n] for n in the_plan["drop"]])
        if ripple:
            _ripple(strips, cuts_index, the_plan["trim"])
        new_names = _rename(editor, pieces)
        _untag(pieces)
        if texts:
            _text_pieces(list(strips), {n: ps for n, ps in pieces.items() if n in texts}, new_names, fresh)
        _refit(scene, [p for n in sorted(fresh) for p in new_names.get(n, [n])] + trimmed)
    except Exception as ex:  # pylint: disable=broad-exception-caught
        return {"status": "error", "changed": True, "refused": [], "message": (
            "{:s} stopped part-way ({!s}): press Ctrl+Z to get the edit back".format(what, ex))}
    end1 = _content_end(editor.strips)
    end_changed = False
    if update_end and end1 < end0:
        new_end = cut_plan.follow_end(scene.frame_end, end0, end1, scene.frame_start)
        if new_end is not None and new_end != scene.frame_end:
            scene.frame_end = new_end
            end_changed = True
        if scene.use_preview_range:
            new_preview = cut_plan.follow_end(scene.frame_preview_end, end0, end1, scene.frame_preview_start)
            if new_preview is not None:
                scene.frame_preview_end = new_preview
    frames = silences.removed_frames(the_plan["cuts"])
    seconds = frames / fps
    changed = sorted(n for n, ps in new_names.items() if ps != [n])
    return dict(status="ok", message="", cuts=len(the_plan["cuts"]), frames_removed=frames,
                seconds_removed=round(seconds, 2), cut_ranges=[list(r) for r in the_plan["cuts"]],
                new_names=new_names, renamed=changed, captions_trimmed=sorted(the_plan["trim"]),
                captions_dropped=dropped, end_frame=scene.frame_end, content_end=end1 - 1,
                scene_end_changed=end_changed, refused=[])


# -- Speed Up (#542) -----------------------------------------------------------------

def _split_member(strips: Any, strip: Any, frames: list[tuple]) -> list[tuple]:
    """Split *strip* at the edges of *frames* (nothing is removed): ``[(piece, fast)]`` in time order,
    *fast* for the pieces inside the frames."""
    from .prefetch import stop_prefetch
    stop_prefetch(strip)
    piece, out = strip, []
    for first, end in frames:
        if piece is None:
            break
        left, right = _left(piece), _right(piece)
        if end <= left:
            continue
        if first >= right:
            break
        first, end = max(first, left), min(end, right)
        if first > left:
            middle = _split(piece, first)
            out.append((piece, False))
        else:
            middle = piece
        rest = _split(middle, end) if end < right else None
        out.append((middle, True))
        piece = rest
    if piece is not None:
        out.append((piece, False))
    return out


def _retime_problem() -> str:
    """Why no strip can be retimed here ("" when one can): the retiming operators need a Sequencer area."""
    try:
        windows = list(bpy.context.window_manager.windows)
    except (AttributeError, RuntimeError):
        windows = []
    if not windows:
        return "Speed Up needs a Blender window with a Sequencer (the retiming tools run there)"
    return ""


def _sequencer_area() -> tuple[Any, Any, Any, Any]:
    """``(window, area, region, previous type)`` of a Sequencer area: the one the operator runs in, else one that shows the
    timeline, else any Sequencer area; with none open, the biggest area of the first window is switched to one
    (``previous type`` is then what to put back, else ``None``)."""
    def window_region(area: Any) -> Any:
        return next((r for r in area.regions if r.type == "WINDOW"), None)
    current = getattr(bpy.context, "area", None)
    windows = list(bpy.context.window_manager.windows)
    found = []
    for win in windows:
        for area in win.screen.areas:
            if area.type == "SEQUENCE_EDITOR" and window_region(area) is not None:
                view = getattr(getattr(getattr(area, "spaces", None), "active", None), "view_type", "")
                rank = 0 if area == current else {"SEQUENCER": 1, "SEQUENCER_PREVIEW": 2}.get(view, 3)
                found.append((rank, len(found), win, area))
    if found:
        _rank, _n, win, area = min(found, key=lambda f: f[:2])
        return win, area, window_region(area), None
    win = windows[0]
    area = max(win.screen.areas, key=lambda a: a.width * a.height)
    before = area.type
    area.type = "SEQUENCE_EDITOR"
    region = window_region(area)
    if region is None:
        area.type = before
        raise _Problem("No Sequencer area to retime in")
    return win, area, region, before


@contextlib.contextmanager
def _retiming_context(scene: Any):
    """The context the retiming operators poll for: a Sequencer area (the one open, else an area switched to
    one for the time of the call and put back) showing *scene*."""
    win, area, region, before = _sequencer_area()
    workspace = win.workspace
    shown = workspace.sequencer_scene
    if shown is not scene:
        workspace.sequencer_scene = scene
    try:
        with bpy.context.temp_override(window=win, area=area, region=region, scene=scene):
            yield
    finally:
        if shown is not scene:
            workspace.sequencer_scene = shown
        if before is not None:
            area.type = before


def _retime_ready(scene: Any, strip: Any) -> str:
    """Why the retiming tools can't run (``""`` when they can), asked before anything is split: the same context the
    retiming runs in, with *strip* active, and the operator's own poll."""
    problem = _retime_problem()
    if problem:
        return problem
    editor = scene.sequence_editor
    active = editor.active_strip
    try:
        with _retiming_context(scene):
            editor.active_strip = strip
            ok = bool(bpy.ops.sequencer.retiming_segment_speed_set.poll())
    except Exception as ex:  # pylint: disable=broad-exception-caught
        return "Speed Up can't use the Sequencer's retiming here: {!s}".format(ex)
    finally:
        if active is not None:
            editor.active_strip = active
    return "" if ok else "Speed Up can't use the Sequencer's retiming here (its poll said no): nothing was changed"


def _retime_pieces(scene: Any, jobs: list[tuple], factor: float) -> None:
    """Play each ``(strip, frames)`` of *jobs* *factor* times faster with the Sequencer's retiming (Blender 5.2:
    ``Strip.retiming_keys`` and ``sequencer.retiming_segment_speed_set``, which keeps a sound's pitch), then
    set its length to *frames* so every track agrees on where the piece ends.  The selection and the active
    strip are put back."""
    if not jobs:
        return
    editor = scene.sequence_editor
    strips = list(editor.strips_all)
    chosen = {s.as_pointer(): bool(s.select) for s in strips}
    active = editor.active_strip
    try:
        with _retiming_context(scene):
            for strip in strips:
                strip.select = False
            for strip, frames in jobs:
                left = _left(strip)
                if frames >= _right(strip) - left:
                    continue
                strip.select = True
                editor.active_strip = strip
                strip.retiming_keys.add(timeline_frame=left)
                result = bpy.ops.sequencer.retiming_segment_speed_set(speed=100.0 * factor)
                strip.select = False
                if "FINISHED" not in result:
                    raise RuntimeError("the retiming of {!r} did not run".format(strip.name))
                strip[SPED_TAG] = float(factor)
                if _right(strip) != left + frames:
                    strip.right_handle = left + frames
    finally:                                    # the retiming borrowed the selection: back as it was, whatever happened
        for strip in strips:
            strip.select = chosen.get(strip.as_pointer(), False)
        if active is not None:
            editor.active_strip = active


def speed_up(scene: Any, ranges: list[tuple], factor: float = 4.0, update_end: bool = True,
             what: str = "Remove Silences") -> dict[str, Any]:
    """Play the timeline frames *ranges* (``[(first, end)]``) *factor* times faster in every strip at the
    level the artist is looking at, and close up behind them (#542).  Same plan as :func:`apply_cuts`
    (picture and sound together, every other track in step, locked / retimed / scene / meta / effect strips
    over a range refusing the whole edit before anything changes, the first piece keeping its name, the scene
    end following); the pieces inside the ranges are *retimed* (a movie or a sound) or shortened (a still, a
    colour, an adjustment strip) instead of removed.  Captions are not cut in pieces: each is trimmed to its
    new length (one left too short to read goes).  No undo step of its own.

    ``status``: ``ok``, ``nothing``, ``refused`` or ``error`` (``changed``: press Ctrl+Z)."""
    editor = scene.sequence_editor
    if editor is None or not ranges:
        return {"status": "nothing", "message": "Nothing to speed up", "refused": []}
    strips, channels = _level(editor)
    every = list(strips)
    fps = _fps(scene)
    ranges = sorted((int(a), int(b)) for a, b in ranges if b > a)
    by_name_ = {s.name: s for s in every}
    smap = cut_plan.SpeedMap(ranges, [cut_plan.sped_length(b - a, factor) for a, b in ranges])
    the_plan = cut_plan.plan(_describe(every, channels, fps, speed=True), ranges, True, fps, mapper=smap)
    if the_plan["refused"]:
        refused = [{"strip": n, "reason": r} for n, r in the_plan["refused"]]
        listed = "; ".join("“{:s}” {:s}".format(n, r) for n, r in the_plan["refused"][:4])
        more = len(the_plan["refused"]) - 4
        return {"status": "refused", "refused": refused, "message": (
            "Nothing was sped up, so the edit stays in sync: {:s}{:s}".format(
                listed, " (and {:d} more)".format(more) if more > 0 else ""))}
    first = next((by_name_[n] for n in the_plan["cut"] if by_name_[n].type in ("MOVIE", "SOUND")), None)
    problem = _retime_ready(scene, first) if first is not None else ""
    if problem:
        return {"status": "error", "refused": [], "message": problem}
    end0 = _content_end(editor.strips)
    by_name = by_name_
    texts = {n for n in the_plan["trim"] if by_name[n].type == "TEXT"}
    fresh = {n for n in texts if _unedited(by_name[n])}
    trimmed = [n for n in the_plan["trim"] if n in by_name and by_name[n].type == "TEXT" and _unedited(by_name[n])]
    chosen = {s.as_pointer(): bool(s.select) for s in every}
    try:
        members = {name: _split_member(strips, by_name[name], touched) for name, touched in the_plan["cut"].items()}
        dropped = _drop(scene, strips, [by_name[n] for n in the_plan["drop"]])
        retime, short = [], []
        for pieces in members.values():
            for piece, fast in pieces:
                if not fast:
                    continue
                left, right = _left(piece), _right(piece)
                frames = max(1, _at(smap, right) - _at(smap, left))
                (retime if piece.type in ("MOVIE", "SOUND") else short).append((piece, min(frames, right - left)))
        _retime_pieces(scene, retime, factor)
        for piece, frames in short:                     # a still, a colour, an adjustment strip: no time inside
            piece.right_handle = _left(piece) + frames
        _ripple(strips, smap, the_plan["trim"])
        pieces_by_name = {n: [p for p, _fast in ps] for n, ps in members.items()}
        new_names = _rename(editor, pieces_by_name)
        _untag(pieces_by_name)
        _refit(scene, [p for n in sorted(fresh) for p in new_names.get(n, [n])] + trimmed)
        for strip in strips:                            # the retiming borrowed the selection: back as it was
            if strip.as_pointer() in chosen:
                strip.select = chosen[strip.as_pointer()]
        for name, ps in pieces_by_name.items():
            parent = by_name[name]
            for piece in ps:
                piece.select = bool(chosen.get(parent.as_pointer(), piece.select))
    except Exception as ex:  # pylint: disable=broad-exception-caught
        return {"status": "error", "changed": True, "refused": [], "message": (
            "{:s} stopped part-way ({!s}): the strips are split at the silences and only some of the quiet pieces "
            "are sped up, so the edit is out of step. Press Ctrl+Z once to get the edit back (it is one undo step); "
            "the selection is as it was".format(what, ex))}
    end1 = _content_end(editor.strips)
    end_changed = False
    if update_end and end1 < end0:
        new_end = cut_plan.follow_end(scene.frame_end, end0, end1, scene.frame_start)
        if new_end is not None and new_end != scene.frame_end:
            scene.frame_end = new_end
            end_changed = True
        if scene.use_preview_range:
            new_preview = cut_plan.follow_end(scene.frame_preview_end, end0, end1, scene.frame_preview_start)
            if new_preview is not None:
                scene.frame_preview_end = new_preview
    changed = sorted(n for n, ps in new_names.items() if ps != [n])
    return dict(status="ok", message="", cuts=len(ranges), frames_removed=int(smap.saved),
                seconds_removed=round(smap.saved / fps, 2), cut_ranges=[list(r) for r in ranges],
                speed=float(factor), sped_seconds=round(silences.removed_frames(ranges) / fps, 2),
                new_names=new_names, renamed=changed, captions_trimmed=sorted(the_plan["trim"]),
                captions_dropped=dropped, end_frame=scene.frame_end, content_end=end1 - 1,
                scene_end_changed=end_changed, refused=[])


def blocked_in(scene: Any, lo: int, hi: int) -> list[tuple[str, str]]:
    """``[(strip, why)]`` of the strips at the level over frames ``lo..hi`` that can't be cut or
    moved (locked, retimed, scene, meta, transition, effect): asked before an edit starts."""
    editor = scene.sequence_editor
    if editor is None:
        return []
    strips, channels = _level(editor)
    out = []
    for row in _describe(list(strips), channels, _fps(scene)):
        if row["right"] <= lo or row["left"] >= hi:
            continue
        if row["locked"]:
            out.append((row["name"], "is locked"))
        elif row["refuse"]:
            out.append((row["name"], row["refuse"]))
        elif row["kind"] == "follow":
            out.append((row["name"], "is an effect strip: move it by hand"))
    return out


def move_frames(scene: Any, first: int, end: int, to: int, what: str = "Edit by Transcript") -> dict[str, Any]:
    """Move the frames ``first..end`` of every strip at the level to frame *to* (#498: a
    paragraph moved in the transcript), the time between closing up behind them: picture,
    sound, captions and every other track move together, so nothing drifts and the edit keeps
    its length.  Strips are split (prefetch stopped first, #536) at the three frames; the first
    piece of each keeps its name; captions split on the way stay Coworker's (re-signed).

    A locked, retimed, scene, meta, transition or effect strip in the frames that change
    refuses before anything changes.  ``status``: ``ok``, ``nothing``, ``refused``, ``error``."""
    editor = scene.sequence_editor
    first, end, to = int(first), int(end), int(to)
    if editor is None or end <= first or first <= to <= end:
        return {"status": "nothing", "message": "Nothing to move", "refused": []}
    strips, _channels = _level(editor)
    every = list(strips)
    lo, hi = min(first, to), max(end, to)
    width = end - first
    refused = blocked_in(scene, lo, hi)
    if refused:
        listed = "; ".join("“{:s}” {:s}".format(n, r) for n, r in refused[:4])
        return {"status": "refused", "refused": [{"strip": n, "reason": r} for n, r in refused],
                "message": "Nothing was moved, so the edit stays in sync: {:s}".format(listed)}
    from .prefetch import stop_prefetch
    texts = {s.name for s in every if s.type == "TEXT"}
    fresh = {s.name for s in every if s.type == "TEXT" and _unedited(s)}
    try:
        if every:
            stop_prefetch(every[0])
        pieces: dict[str, list] = {}
        for strip in every:
            parts = [strip]
            for frame in sorted({first, end, to}):
                last = parts[-1]
                if _left(last) < frame < _right(last):
                    parts.append(_split(last, frame))
            if len(parts) > 1:
                pieces[strip.name] = parts
        now = list(strips)
        block = [s for s in now if first <= _left(s) and _right(s) <= end]
        if to < first:
            between = sorted((s for s in now if to <= _left(s) and _right(s) <= first), key=_left, reverse=True)
            shift, dest = width, to
        else:
            between = sorted((s for s in now if end <= _left(s) and _right(s) <= to), key=_left)
            shift, dest = -width, to - width
        far = max(_content_end(now), hi) + width + 10 - first
        for s in block:
            _move(s, far)
        for s in between:
            _move(s, shift)
        for s in block:
            _move(s, dest - first - far)
        for parts in pieces.values():
            parts.sort(key=_left)
        new_names = _rename(editor, pieces)
        if texts & set(pieces):
            _text_pieces(list(strips), {n: ps for n, ps in pieces.items() if n in texts}, new_names, fresh)
    except Exception as ex:  # pylint: disable=broad-exception-caught
        return {"status": "error", "changed": True, "refused": [], "message": (
            "{:s} stopped part-way ({!s}): press Ctrl+Z to get the edit back".format(what, ex))}
    return {"status": "ok", "message": "", "first": first, "end": end, "to": dest, "frames": width,
            "new_names": new_names, "refused": []}


# -- the operator ------------------------------------------------------------------

# -- the notice before Speed Up holds the window (#694) -----------------------------------
# Speed Up retimes one piece per silence per movie or sound strip with Blender's own retiming tools, in one block that holds
# the window.  Estimate: seconds = pieces * (PER_STRIP * strips in the edit + PER_PIECE * pieces), at least 1.  The cost of
# a piece grows with the strips in the edit and with the pieces already made.  Fitted (rounded up, so it is on the long side)
# on six runs of Bforartists 5.2.3 on one generated 10-minute clip: pieces / strips / measured s -> estimate s:
# 884/2/24.4 -> 25, 520/2/4.9 -> 9, 520/2002/18.4 -> 29, 884/1502/49.0 -> 52, 884/802/41.7 -> 39, 884/302/34.7 -> 30
# (within 6 to 12% on the four big ones, about twice too long on the two smaller).  Nothing here is measured on the real
# episode, where 469 pieces took 54 s: the formula gives that for about 4,800 strips in the edit, a number nobody has counted.
SPEED_PER_STRIP_S = 2.0e-5
SPEED_PER_PIECE_S = 3.2e-5
_SPEED_PROGRESS = WandProgress("Speed Up", "", video_panel=True)
_SPEED_PENDING: dict[str, Any] = {"on": False, "token": None}


@getattr(getattr(getattr(bpy, "app", None), "handlers", None), "persistent", lambda fn: fn)
def _speed_on_load(*_args: Any) -> None:
    """A file is loading: a Speed Up that was about to start must not start in the next file, and its line ends."""
    _SPEED_PENDING.update(on=False, token=None)
    _SPEED_PROGRESS.reset()


def speed_up_estimate(pieces: int, strips: int) -> float:
    """About how many seconds the Speed Up block holds the window for *pieces* retimed pieces in an edit of *strips* (at
    least 1)."""
    pieces, strips = max(0, pieces), max(0, strips)
    return max(1.0, pieces * (SPEED_PER_STRIP_S * strips + SPEED_PER_PIECE_S * pieces))


def speed_up_notice(cuts: int, members: int, strips: int) -> tuple[int, str]:
    """``(pieces, the sentence)`` for Speed Up over *cuts* silences with *members* movie or sound strips in an edit of
    *strips*: "retiming 469 pieces. The window will not respond for about 50 s"."""
    pieces = cuts * max(1, members)
    return pieces, "retiming {:d} piece{:s}. The window will not respond for {:s}".format(
        pieces, "" if pieces == 1 else "s", _estimate_text(speed_up_estimate(pieces, strips)))


def _members_and_strips(scene: Any) -> tuple[int, int]:
    editor = scene.sequence_editor
    every = list(_level(editor)[0]) if editor is not None else []
    return sum(1 for s in every if s.type in ("MOVIE", "SOUND")), len(every)


def _range_pick(context: Any, scope: str) -> tuple[list, tuple[int, int] | None]:
    """The sounds the dialog's Range stands for and the frames it keeps to."""
    sounds, limit, _choice = range_sounds(_scene(context), scope)
    return sounds, limit


def _range_line(context: Any, scope: str, sounds: list, limit: tuple[int, int] | None) -> str:
    """The line under the Range buttons, the same words in every video tool's dialog."""
    try:
        scene = _scene(context)
        return _scope.covers_line(scope, sounds, limit, _fps(scene), _scope.frame_range(scene)[2])
    except (AttributeError, TypeError, ValueError):
        return ""


def _unread_seconds(scene: Any, sounds: list, limit: tuple[int, int] | None) -> float:
    """Seconds of sound that have to be read for *sounds* (what no earlier read has in the cache)."""
    plans = _read_jobs(scene, sounds, limit)[0]
    return sum(max(0.0, p[4] - p[3]) for p in plans if not _cached(p[1], False))


def _range_changed(self: Any, context: Any) -> None:
    """Another Range in the dialog: what is already read shows at once; a sound not read yet is read when the button is
    pressed (a dialog has no Esc), and the dialog says how long it will take."""
    if _PREVIEW.get("quiet"):
        return
    scene = _scene(context)
    sounds, limit = _range_pick(context, self.scope)
    _PREVIEW.update(line=_range_line(context, self.scope, sounds, limit), pending=0.0)
    if not sounds:
        _PREVIEW.update(groups=[], blocked=[])
        return
    seconds = _unread_seconds(scene, sounds, limit)
    if seconds > 0:
        _PREVIEW.update(groups=[], blocked=[], pending=seconds)
        return
    infos, _problems, blocked = _analyse(scene, sounds, context, False, limit=limit)
    _overhang(infos, list(_level(scene.sequence_editor)[0]))
    _PREVIEW.update(groups=infos, blocked=blocked)


def _prop(name: str, kind: Any, **extra: Any) -> Any:
    p = SPEC.param(name)
    kwargs = {"name": p.label, "description": p.description, "default": p.default}
    if p.unit:
        kwargs["unit"] = p.unit
    if p.soft_min is not None:
        kwargs["soft_min"] = p.soft_min
    if p.soft_max is not None:
        kwargs["soft_max"] = p.soft_max
    kwargs.update(extra)
    return kind(**kwargs)


class COWORKER_OT_sequencer_remove_silences(Operator):  # type: ignore[misc]
    """Cut the quiet parts of the selected sound strips out of the whole edit, or play them faster instead, so it all stays in sync"""

    bl_idname = SPEC.bl_idname
    bl_label = SPEC.label
    bl_description = agent_line(SPEC.description)
    bl_options = {"REGISTER", "UNDO"}

    scope: EnumProperty(  # type: ignore[valid-type]
        name="Range", description="Which part of the edit to listen to and cut (the same choice in Auto Captions, "
                                  "Edit by Transcript and Level Voice)",
        items=_scope.items(_safe_icon), default=_scope.SELECTED, options={"SKIP_SAVE"}, update=_range_changed)
    mode: EnumProperty(  # type: ignore[valid-type]
        name="What to Do", description="Cut the quiet parts out, or keep them and play them faster",
        items=[(i, label, tip, icon, n) for n, (i, label, tip, icon) in enumerate(MODES)], default="CUT")
    speed: EnumProperty(  # type: ignore[valid-type]
        name="Speed", description="How much faster the quiet parts play (picture and sound together; the "
                                  "sound keeps its pitch)", items=list(SPEEDS), default=str(DEFAULT_SPEED))
    threshold_db: _prop("threshold_db", FloatProperty, min=-120.0, max=0.0, precision=1)  # type: ignore[valid-type]
    min_silence: _prop("min_silence", FloatProperty, min=0.01, max=60.0, precision=2)  # type: ignore[valid-type]
    padding: _prop("padding", FloatProperty, min=0.0, max=10.0, precision=2)  # type: ignore[valid-type]
    min_keep: _prop("min_keep", FloatProperty, min=0.0, max=10.0, precision=2)  # type: ignore[valid-type]
    ripple: _prop("ripple", BoolProperty)  # type: ignore[valid-type]
    update_scene_end: _prop("update_scene_end", BoolProperty)  # type: ignore[valid-type]
    read_done: BoolProperty(  # type: ignore[valid-type]
        name="Read Done", default=False, options={"SKIP_SAVE", "HIDDEN"},
        description="The sound was read (the reader opens this dialog when it is done): open the dialog without reading again")
    from_dialog: BoolProperty(  # type: ignore[valid-type]
        name="From Dialog", default=False, options={"SKIP_SAVE", "HIDDEN"},
        description="Started from the dialog by the user (a script, the redo panel and the agent run in one go)")
    notified: BoolProperty(  # type: ignore[valid-type]
        name="Notified", default=False, options={"SKIP_SAVE", "HIDDEN"},
        description="Speed Up said it will hold the window and is now running (set by Speed Up itself)")

    @classmethod
    def poll(cls, context):
        return _sequencer_poll(cls, context)      # the Sequencer's scene, with strips (#504)

    def _settings(self) -> tuple[float, float, float, float]:
        return self.threshold_db, self.min_silence, self.padding, self.min_keep

    def _given(self, name: str) -> bool:
        """Was option *name* passed by the caller (``bpy.ops.coworker.sequencer_remove_silences('INVOKE_DEFAULT', scope='EDIT')``)?"""
        try:
            return bool(self.properties.is_property_set(name))
        except (AttributeError, TypeError, ReferenceError):
            return False

    def _prepare(self, context) -> list[dict] | None:
        scope = getattr(self, "scope", None)
        sounds, limit = _range_pick(context, scope)
        _PREVIEW.update(line=_range_line(context, scope, sounds, limit), pending=0.0)
        if not sounds:
            self.report({"WARNING"}, "No sound strip plays inside the scene's frame range" if limit is not None else
                        "The edit has no sound strip (or movie strip with its sound)")
            return None
        infos, problems, blocked = _analyse(_scene(context), sounds, context, **({} if limit is None else {"limit": limit}))
        for text in problems:
            self.report({"WARNING"}, text)
        if not infos:
            if not problems:
                self.report({"WARNING"}, "Nothing to read")
            return None
        editor = _scene(context).sequence_editor
        _overhang(infos, list(_level(editor)[0]))
        _PREVIEW["groups"] = infos
        _PREVIEW["blocked"] = blocked
        return infos

    def invoke(self, context, _event):
        scene = _scene(context)
        every = list(_level(scene.sequence_editor)[0])
        if not self._given("scope"):          # the default follows the selection; the Range is chosen per run
            _PREVIEW["quiet"] = True
            try:
                self.scope = _scope.default(every, fits_range)
                if not range_sounds(scene, self.scope)[0]:
                    self.scope = _scope.EDIT
            finally:
                _PREVIEW["quiet"] = False
        sounds, limit = _range_pick(context, self.scope)
        if (sounds and not self.read_done and getattr(context, "window", None) is not None and not _READING["on"]
                and _unread_seconds(_scene(context), sounds, limit) > 0):
            try:      # a long sound is read a piece at a time with a status line and Esc, then this dialog opens (as Level Voice does)
                started = "RUNNING_MODAL" in bpy.ops.coworker.sequencer_silences_read("INVOKE_DEFAULT", scope=self.scope)
            except RuntimeError:
                started = False
            if started:
                return {"CANCELLED"}
        if self._prepare(context) is None:
            return {"CANCELLED"}
        self.from_dialog = True              # the user is at the dialog: Speed Up may announce itself before it holds the window
        wm = context.window_manager
        return wm.invoke_props_dialog(self, width=360, title=SPEC.label, confirm_text=SPEC.label)

    def draw(self, _context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        box = layout.box()
        box.label(text="Range: which part of the edit", icon=_safe_icon("RESTRICT_SELECT_OFF"))
        box.prop(self, "scope", expand=True)
        for n, text in enumerate(_scope.wrap(_PREVIEW.get("line") or " ", 44)):
            box.label(text=text, icon=_safe_icon("INFO") if n == 0 else "BLANK1")
        col = layout.column()
        col.prop(self, "mode", expand=True)
        if self.mode == "SPEED":
            col.prop(self, "speed", expand=True)
        for name in ("threshold_db", "min_silence", "padding", "min_keep"):
            col.prop(self, name)
        if self.mode == "CUT":
            col.prop(self, "ripple")
        col.prop(self, "update_scene_end")
        layout.separator()
        infos = _PREVIEW.get("groups") or []
        cuts, quiet = _common(infos, _PREVIEW.get("blocked") or [], self._settings())
        fps = infos[0]["fps"] if infos else 24.0
        box = layout.box()
        if not infos and _PREVIEW.get("pending", 0.0) > 0:
            box.label(text="Not read yet: {:s} of sound is read when you press {:s}".format(
                _clock(_PREVIEW["pending"]), SPEC.label), icon=_safe_icon("TIME"))
            return
        heard = len(infos) - len(quiet)
        strips = "in {:d} sound{:s}".format(heard, "" if heard == 1 else "s") if heard > 1 else ""
        if cuts and self.mode == "SPEED":
            factor = int(self.speed)
            lengths = [cut_plan.sped_length(b - a, factor) for a, b in cuts]
            box.label(text="{:d} silence{:s}, {:s} plays in {:s} at {:d}x {:s}".format(
                len(cuts), "" if len(cuts) == 1 else "s", silences.format_duration(silences.removed_frames(cuts) / fps),
                silences.format_duration(sum(lengths) / fps), factor, strips).strip(), icon="INFO")
            box.label(text="Picture and sound together; the sound keeps its pitch", icon="SPEAKER")
            members, strips = _members_and_strips(_scene(_context))
            box.label(text="The window will not respond for {:s} while it retimes".format(
                _estimate_text(speed_up_estimate(len(cuts) * max(1, members), strips))), icon="TIME")
        elif cuts:
            box.label(text="{:s} {:s}".format(silences.summary(len(cuts), silences.removed_frames(cuts), fps),
                                              strips).strip(), icon="INFO")
        else:
            box.label(text="Nothing is quiet enough: try a higher threshold", icon="INFO")
        if quiet:
            box.label(text="{:d} sound{:s} quiet all through: not listened to".format(
                len(quiet), "" if len(quiet) == 1 else "s"), icon="ERROR")

    def _announce(self, context) -> bool:
        """Speed Up holds the window for as long as the retiming takes: say so first (status bar and report), let the
        window draw it, and start the work on the next timer tick.  ``False``: no window to tell (a script): go on."""
        if _SPEED_PENDING["on"] or _SPEED_PROGRESS.running:
            self.report({"WARNING"}, "Speed Up is already running")
            return True
        scene = _scene(context)
        infos = _PREVIEW.get("groups") or []
        cuts = _common(infos, _PREVIEW.get("blocked") or [], self._settings())[0] if infos else []
        members, strips = _members_and_strips(scene)
        pieces, text = speed_up_notice(len(cuts), members, strips) if cuts else (
            0, "retiming. The window will not respond until it is done")
        _SPEED_PROGRESS.begin(text, seconds=False)
        _SPEED_PROGRESS.refresh()
        self.report({"INFO"}, "Speed Up: " + text)
        keep = dict(mode=self.mode, speed=self.speed, threshold_db=self.threshold_db, min_silence=self.min_silence,
                    padding=self.padding, min_keep=self.min_keep, ripple=self.ripple,
                    update_scene_end=self.update_scene_end, notified=True)
        if getattr(self, "scope", None):
            keep["scope"] = self.scope
        where = dict(window=context.window, area=getattr(context, "area", None), region=getattr(context, "region", None))
        token, scene_name = object(), scene.name
        _SPEED_PENDING.update(on=True, token=token)

        def go() -> None:
            if _SPEED_PENDING["token"] is not token:         # a file was loaded meanwhile: the line was ended there
                return None
            _SPEED_PENDING.update(on=False, token=None)
            try:
                if where["window"] not in list(bpy.context.window_manager.windows):
                    raise RuntimeError("the window is gone")
                with bpy.context.temp_override(**{k: v for k, v in where.items() if v is not None}):
                    if getattr(_scene(bpy.context), "name", None) != scene_name:
                        raise RuntimeError("the Sequencer now shows another scene")
                    result = bpy.ops.coworker.sequencer_remove_silences("EXEC_DEFAULT", **keep)
                    if "FINISHED" in result:
                        # an operator run from a timer pushes no undo step of its own (live check, Bforartists 5.2.3: the
                        # history held only "Original"): one step, as the dialog's run has, so one Ctrl+Z takes it back
                        _push_undo("Remove Silences")
            except Exception as ex:  # pylint: disable=broad-exception-caught
                print("[Coworker] Speed Up did not start: {!s}".format(ex))
                _SPEED_PROGRESS.finish("stopped after {elapsed}: it did not start (" + str(ex).replace("{", "(").replace("}", ")") + "), nothing was changed")
            return None
        bpy.app.timers.register(go, first_interval=0.15)      # one redraw passes before the block starts
        return True

    def execute(self, context):
        from_dialog, self.from_dialog = bool(self.from_dialog), False       # said once; a redo or a repeat runs in one go
        if (self.mode == "SPEED" and from_dialog and not self.notified and getattr(context, "window", None) is not None
                and self._announce(context)):
            return {"CANCELLED"}                 # nothing is changed yet; the work starts on the next tick
        try:
            out = remove_silences(_scene(context), self._settings(), None, self.ripple, self.update_scene_end,
                                  context=context, mode=self.mode, speed=float(self.speed), scope=getattr(self, "scope", None))
        except Exception:
            if self.notified:
                _SPEED_PROGRESS.finish("stopped after {elapsed}: it failed")
            raise
        if self.notified:
            _SPEED_PROGRESS.finish("done in {elapsed}" if out["status"] == "ok" else
                                   "ended after {elapsed}: nothing was sped up, see the report")
        for text in out.get("problems", []) + out.get("notes", []):
            self.report({"WARNING"}, text)
        status = out["status"]
        if status == "ok":
            self.report({"INFO"}, out["message"])
            return {"FINISHED"}
        if status == "nothing":
            self.report({"INFO"} if out.get("listened") else {"WARNING"}, out["message"])
            return {"CANCELLED"}
        self.report({"ERROR"}, out["message"])
        return {"FINISHED"} if out.get("changed") else {"CANCELLED"}


_READING = {"on": False}
_READ_SLICE_S = 0.1          # how long the reader works between two redraws


class COWORKER_OT_sequencer_silences_read(Operator):  # type: ignore[misc]
    """Read the sound for Remove Silences a piece at a time (Esc stops), then open its dialog"""

    bl_idname = "coworker.sequencer_silences_read"
    bl_label = "Remove Silences"
    bl_description = agent_line(__doc__)
    bl_options = {"INTERNAL"}

    scope: EnumProperty(  # type: ignore[valid-type]
        name="Range", items=_scope.items(_safe_icon), default=_scope.SELECTED, options={"SKIP_SAVE"})

    _timer = None
    _steps = None

    def invoke(self, context, _event):
        if _READING["on"]:
            self.report({"WARNING"}, "Remove Silences is already reading a sound (Esc stops it)")
            return {"CANCELLED"}
        sounds, limit = _range_pick(context, self.scope)
        if not sounds or getattr(context, "window", None) is None:
            return {"CANCELLED"}
        _READING["on"] = True
        self._steps = _warm_steps(_scene(context), sounds, False, limit)
        wm = context.window_manager
        wm.progress_begin(0, 1000)
        self._timer = wm.event_timer_add(0.02, window=context.window)
        wm.modal_handler_add(self)
        _status(context, "Remove Silences: reading the sound (Esc stops)")
        return {"RUNNING_MODAL"}

    def _end(self, context):
        wm = context.window_manager
        if self._timer is not None:
            wm.event_timer_remove(self._timer)
            self._timer = None
        wm.progress_end()
        _status(context, None)
        self._steps = None
        _READING["on"] = False

    def modal(self, context, event):
        if event.type == "ESC":
            self._end(context)
            self.report({"INFO"}, "Remove Silences stopped: nothing was changed")
            return {"CANCELLED"}
        if event.type != "TIMER":
            return {"PASS_THROUGH"}
        started = time.monotonic()
        while time.monotonic() - started < _READ_SLICE_S:
            try:
                done, total, name, number, count = next(self._steps)
            except StopIteration:
                self._end(context)
                try:
                    bpy.ops.coworker.sequencer_remove_silences("INVOKE_DEFAULT", scope=self.scope, read_done=True)
                except RuntimeError as ex:
                    self.report({"ERROR"}, "Remove Silences could not open its dialog: {!s}".format(ex))
                    return {"CANCELLED"}
                return {"FINISHED"}
            share = min(1.0, done / total)
            context.window_manager.progress_update(int(1000 * share))
            _status(context, "Remove Silences: reading “{:s}” ({:d}/{:d}), {:d}% (Esc stops)".format(
                name, number, count, int(100 * share)))
        return {"RUNNING_MODAL"}

    def cancel(self, context):
        self._end(context)


# -- the agent tool (#539) -----------------------------------------------------------

def _tool_scene() -> Any:
    wm = bpy.context.window_manager
    window = bpy.context.window or (wm.windows[0] if wm and wm.windows else None)
    scene = getattr(getattr(window, "workspace", None), "sequencer_scene", None) if window else None
    if scene is None:
        scene = window.scene if window is not None else bpy.context.scene
    return scene


def _push_undo(name: str) -> None:
    """One undo step for a call from outside a chat turn; a chat turn's own step covers it (#501)."""
    try:
        from .. import coworker_api
    except ImportError:
        coworker_api = None
    if coworker_api is not None and coworker_api.turn_owns_undo():
        return
    undo = getattr(coworker_api, "_undo", None)
    if undo is not None and undo(push_message=name):
        return
    wm = bpy.context.window_manager
    window = bpy.context.window or (wm.windows[0] if wm and wm.windows else None)
    try:
        with bpy.context.temp_override(window=window):
            bpy.ops.ed.undo_push(message=name)
    except (RuntimeError, TypeError, AttributeError):
        pass


def tool_remove_silences(strips: Any = None, threshold_db: float = -40.0, min_silence: float = 0.4,
                         padding: float = 0.15, min_keep: float = 0.1, close_gaps: bool = True,
                         update_scene_end: bool = True, mode: str = "cut", speed: float = 4.0,
                         scope: Any = None) -> dict[str, Any]:
    """``remove_silences`` (MCP): the operator's work without a UI, one undo step.  *scope* (#750): ``selected``,
    ``scene_range`` or ``whole_edit`` (:mod:`wand.scope`); left out: the named strips, else the selected ones, else every
    sound strip, as before."""
    choice, problem = _scope.choice_for_tool(scope)
    if problem:
        return {"status": "error", "message": problem}
    try:
        values = (float(threshold_db), float(min_silence), float(padding), float(min_keep))
    except (TypeError, ValueError):
        return {"status": "error", "message": "threshold_db, min_silence, padding and min_keep are numbers"}
    if not -120.0 <= values[0] <= 0.0 or values[1] <= 0.0 or values[2] < 0.0 or values[3] < 0.0:
        return {"status": "error", "message": "threshold_db is -120..0 (dB); min_silence above 0; "
                                              "padding and min_keep 0 or more (seconds)"}
    if str(mode or "cut").strip().lower().replace(" ", "_").replace("-", "_") not in (
            "cut", "speed", "speed_up", "speedup"):
        return {"status": "error", "message": "mode is \"cut\" or \"speed_up\""}
    try:
        speed = float(speed)
    except (TypeError, ValueError):
        speed = 0.0
    if normal_mode(mode) == "SPEED" and speed not in tuple(float(f) for f in cut_plan.SPEED_FACTORS):
        return {"status": "error", "message": "speed is 2, 4 or 8 (times as fast)"}
    if isinstance(strips, str):
        strips = [strips] if strips else []
    names = [str(n) for n in strips or ()]
    scene = _tool_scene()
    editor = scene.sequence_editor if scene is not None else None
    if editor is None:
        return {"status": "error", "message": "The Sequencer's scene has no strips"}
    note = ""
    if not names and choice is None:
        level, _channels = _level(editor)
        if not any(s.select for s in level):
            names = [s.name for s in level if s.type == "SOUND"]
            note = "No strip named or selected: listened to every sound strip"
    out = remove_silences(scene, values, names or None, bool(close_gaps), bool(update_scene_end),
                          context=bpy.context, report_progress=False, mode=mode, speed=speed, scope=choice)
    if note:
        out["notes"] = [note] + list(out.get("notes", []))
    if out["status"] == "ok" or out.get("changed"):
        _push_undo("Speed Up Silences" if normal_mode(mode) == "SPEED" else "Remove Silences")
    if out["status"] == "nothing":
        out["status"] = "ok"
        out.setdefault("cuts", 0)
    out["scene"] = scene.name
    return out


# -- placement -----------------------------------------------------------------------

class CoworkerEntry:
    """A toolshelf entry for Bforartists' ``draw_entries``: it only needs ``poll`` and
    ``draw(layout, as_icon=...)`` (see ``bl_ui.space_toolsystem_common``).  Bforartists'
    ``OperatorEntry`` takes icon names only; this one draws the wand icon by value."""

    __slots__ = ("operator", "text", "icon", "fallback", "poll")

    def __init__(self, operator: str, text: str, icon: str, fallback: str, poll: bool = True):
        self.operator, self.text, self.icon, self.fallback, self.poll = operator, text, icon, fallback, poll

    def draw(self, layout: Any, *, as_icon: bool) -> None:
        if not self.poll:
            return
        icons.operator(layout, self.operator, name=self.icon, fallback=self.fallback,
                       text="" if as_icon else self.text)


# Coworker's other video operators, in the same Video panel and Strip-menu section when
# their modules are registered (#376 Auto Captions, #333 Make Vertical, #498 Edit by Transcript):
# (operator, its class name in bpy.types, text, wand icon, Blender fallback icon).
OTHERS = (
    ("bfacw.level_voice", "BFACW_OT_level_voice", "Level Voice", "level_voice", "PLAY_SOUND"),
    ("bfacw.transcribe", "BFACW_OT_transcribe", "Transcribe", "transcribe_sound", "SPEAKER"),
    ("bfacw.auto_captions", "BFACW_OT_auto_captions", "Auto Captions", "captions", "FONT_DATA"),
    ("bfacw.open_transcript", "BFACW_OT_open_transcript", "Edit by Transcript", "transcribe", "TEXT"),
    ("bfacw.open_captions", "BFACW_OT_open_captions", "Edit Captions", "edit_captions", "FONT_DATA"),
    ("bfacw.transcript_remove_fillers", "BFACW_OT_transcript_remove_fillers", "Remove Filler Words", "remove_silences", "X"),
    ("bfacw.make_vertical", "BFACW_OT_make_vertical", "Make Vertical", "vertical", "SEQ_PREVIEW"),
)
# The text tools (#766, #770): Transcribe, Auto Captions, Edit by Transcript, Edit Captions and Remove Filler Words are one group between
# separators, after Level Voice's group.
TEXT_GROUP = frozenset({"bfacw.transcribe", "bfacw.auto_captions", "bfacw.open_transcript", "bfacw.open_captions",
                        "bfacw.transcript_remove_fillers"})
# Remove Levelling (#697) sits right after Level Voice, the two as one group between separators (#748), in the same
# form as OTHERS.
LAST = (
    ("bfacw.level_remove", "BFACW_OT_level_remove", "Remove Levelling", "level_voice", "X"),
)
# Of those, the ones that open no dialog (no "..." in the Strip menu).
NO_DIALOG = frozenset({"bfacw.open_transcript", "bfacw.open_captions", "bfacw.level_remove"})
# Their submenus in the section: (menu, wand icon or "", Blender icon).
SUBMENUS = (("BFACW_MT_captions", "captions", "FONT_DATA"), ("BFACW_MT_reframe", "", "VIEW_PAN"),
            ("BFACW_MT_reframe_layout", "reframe_split_half", "SPLIT_HORIZONTAL"))


def _registered(name: str) -> bool:
    return getattr(bpy.types, name, None) is not None


SEPARATOR = object()          # between groups of entries; the toolshelf swaps in Bforartists' own ``Separator``


def _rows() -> list:
    """The rows after Remove Silences, in order: Level Voice with Remove Levelling as one group, the text tools (Transcribe, Auto
    Captions, Edit by Transcript, Edit Captions, Remove Filler Words) as the next, then the others; ``None`` between
    groups."""
    grouped = [row for row in OTHERS[:1] + LAST if _registered(row[1])]
    text = [row for row in OTHERS[1:] if row[0] in TEXT_GROUP and _registered(row[1])]
    rest = [row for row in OTHERS[1:] if row[0] not in TEXT_GROUP and _registered(row[1])]
    out: list = [None] + grouped if grouped else []
    if text:
        out += ([None] if grouped else []) + text
    if rest:
        out += ([None] if (grouped or text) else []) + rest
    return out


def _entries(separator: Any = SEPARATOR) -> tuple:
    out = [CoworkerEntry(SPEC.bl_idname, SPEC.label, SPEC.icon, SPEC.fallback_icon)]
    for row in _rows():
        out.append(separator if row is None else CoworkerEntry(row[0], row[2], row[3], row[4]))
    return tuple(out)


def _has_toolshelf_tabs() -> bool:
    """Bforartists' Sequencer has a tabbed toolshelf; Blender's has none."""
    space = getattr(bpy.types, "SpaceSequenceEditor", None)
    return space is not None and "show_toolshelf_tabs" in space.bl_rna.properties


class COWORKER_PT_sequencer_toolshelf(Panel):  # type: ignore[misc]
    """Coworker's video tools in Bforartists' toolshelf (ToolsystemPanel conventions)"""

    bl_label = PANEL
    bl_idname = "COWORKER_PT_sequencer_toolshelf"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "TOOLS"
    bl_category = places.SHELF_CATEGORY            # Bforartists' "Strip" tab, as the header's Strip menu (#742)
    bl_order = places.SHELF_ORDER["video"]
    bl_options = {"HIDE_BG"}

    @classmethod
    def poll(cls, context):
        # Both views with a timeline (#504); not the Preview alone, where Bforartists' toolshelf
        # keeps its strip tools out too (only the Image tab) and the Strip menu has no timeline part.
        return places.shelf_poll(context.space_data, VIEWS)

    def draw(self, context):
        try:
            from bl_ui.space_toolsystem_common import Separator, draw_entries  # pylint: disable=import-error
        except ImportError:
            draw_entries = Separator = None
        if draw_entries is not None and Separator is not None:
            draw_entries(self.layout, context, _entries(Separator))
            return
        col = self.layout.column(align=True)
        for entry in _entries():
            if entry is SEPARATOR:
                col.separator()
            else:
                entry.draw(col, as_icon=False)


class COWORKER_PT_sequencer_sidebar(Panel):  # type: ignore[misc]
    """Coworker's video tools in the Sequencer's sidebar (Blender; Bforartists without toolshelf tabs)"""

    bl_label = PANEL
    bl_idname = "COWORKER_PT_sequencer_sidebar"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "UI"
    bl_category = places.SIDEBAR_CATEGORY
    # First in the tab: Queue and the chat's panels are 0 and up, and Blender keeps bl_order >= 0, so
    # equal orders go by registration: the add-on registers wand before the chat (#504).
    bl_order = places.SIDEBAR_ORDER["video"]

    @classmethod
    def poll(cls, context):
        return places.sidebar_poll(context.space_data, VIEWS)

    def draw(self, context):
        col = self.layout.column(align=True)
        col.scale_y = 1.4
        for entry in _entries():
            if entry is SEPARATOR:
                col.separator()
            else:
                entry.draw(col, as_icon=False)
        _draw_progress_box(self.layout, context)


PROGRESS_LINES = 3          # the box under the buttons is always this tall, so nothing below it moves


def _label_lines(col: Any, lines: list[str]) -> None:
    for line in lines:
        col.label(text=line)


def _draw_progress_box(layout: Any, context: Any) -> None:
    """The progress line of the wands that run now and have no panel of their own (Make Chapters, Follow Subject, Speed Up):
    the same text the status bar shows (#694), in a box of a fixed height (a quiet "Idle" when nothing runs) so the panels
    below do not jump as the text changes."""
    import textwrap
    from ..shared import icon as safe_icon
    lines = video_panel_lines()
    region = getattr(context, "region", None)
    width = max(16, int((region.width - 64) / 7)) if region else 40
    wrapped = [w for text in lines for w in (textwrap.wrap(text, width) or [""])]
    if len(wrapped) > PROGRESS_LINES:
        wrapped = wrapped[:PROGRESS_LINES]
        wrapped[-1] = wrapped[-1][:max(1, width - 3)] + "..."
    wrapped += [""] * (PROGRESS_LINES - len(wrapped))
    box = layout.box()
    head = box.row()
    head.active = bool(lines)
    head.label(text="Working" if lines else "Idle", icon=safe_icon("SORTTIME"))
    col = box.column(align=True)
    col.scale_y = 0.85
    _label_lines(col, wrapped)


# What works in the Preview alone (it has no timeline): Make Vertical and the two Reframe menus, which act on the
# picture (#742).  The tools that read or cut the timeline stay out.
PREVIEW_ONLY = frozenset({"PREVIEW"})
PREVIEW_OPERATORS = frozenset({"bfacw.make_vertical"})
PREVIEW_SUBMENUS = ("BFACW_MT_reframe", "BFACW_MT_reframe_layout")


def _draw_submenu(layout: Any, menu_id: str, icon: str, fallback: str) -> None:
    if icon:
        icons.menu(layout, menu_id, name=icon, fallback=fallback)
    else:
        from ..shared import icon as safe_icon
        layout.menu(menu_id, icon=safe_icon(fallback))


def _marker_state(context: Any) -> tuple[bool, bool, bool]:
    """``(a search runs, there are picks, the markers switch is on)``, from the Highlights module when it is loaded."""
    module = sys.modules.get((__package__ or "").rpartition(".")[0] + ".highlight_picks_ops")
    state = getattr(module, "marker_state", None)
    try:
        return state(context) if state is not None else (False, False, False)
    except Exception:  # pylint: disable=broad-exception-caught
        return False, False, False


def _draw_marker_menu(self: Any, context: Any) -> None:
    """The Coworker section of the header's Marker menu (#742): what works on the whole timeline (Make Chapters, Find
    Highlights..., Stop while a search runs, Check Picks, Markers), drawn from ``wand/marker_entries.py`` as the Marker
    tab of the toolshelf and the sidebar are."""
    if getattr(context.space_data, "view_type", "") not in VIEWS:
        return
    running, picks, markers_on = _marker_state(context)
    shown = marker_entries.rows(running, picks, _registered)
    if not shown:
        return
    layout = self.layout
    layout.separator()
    layout.operator_context = "INVOKE_DEFAULT"
    marker_entries.draw_section(layout, shown, markers_on)


def _draw_strip_menu(self: Any, context: Any) -> None:
    space = context.space_data
    view = getattr(space, "view_type", "SEQUENCER")
    if view in PREVIEW_ONLY:
        layout = self.layout
        layout.separator()
        layout.operator_context = "INVOKE_DEFAULT"
        for idname, cls_name, text, icon, fallback in OTHERS:
            if idname in PREVIEW_OPERATORS and _registered(cls_name):
                icons.operator(layout, idname, name=icon, fallback=fallback, text=text + "...")
        for menu_id, icon, fallback in SUBMENUS:
            if menu_id in PREVIEW_SUBMENUS and _registered(menu_id):
                _draw_submenu(layout, menu_id, icon, fallback)
        return
    if view not in VIEWS:
        return
    layout = self.layout
    layout.separator()
    layout.operator_context = "INVOKE_DEFAULT"
    # One Coworker section for every Coworker video tool (#331, #376, #333): each once.
    icons.operator(layout, SPEC.bl_idname, name=SPEC.icon, fallback=SPEC.fallback_icon, text=SPEC.label + "...")
    for row in _rows():
        if row is None:
            layout.separator()
        else:
            idname, _cls_name, text, icon, fallback = row
            icons.operator(layout, idname, name=icon, fallback=fallback,
                           text=text + ("" if idname in NO_DIALOG else "..."))
    for menu_id, icon, fallback in SUBMENUS:
        if _registered(menu_id):
            _draw_submenu(layout, menu_id, icon, fallback)


_REGISTERED: list[type] = []
_HOOKED: list[tuple[Any, Callable]] = []


def register() -> None:
    handlers = getattr(getattr(getattr(bpy, "app", None), "handlers", None), "load_pre", None)
    if handlers is not None and _speed_on_load not in handlers:
        handlers.append(_speed_on_load)
    classes = [COWORKER_OT_sequencer_remove_silences, COWORKER_OT_sequencer_silences_read, COWORKER_PT_sequencer_sidebar]
    if _has_toolshelf_tabs():               # Bforartists only: Blender refuses a TOOLS category
        classes.append(COWORKER_PT_sequencer_toolshelf)
    for cls in classes:
        bpy.utils.register_class(cls)
        _REGISTERED.append(cls)
    marker_menu = getattr(bpy.types, "SEQUENCER_MT_marker", None)          # the header's Marker menu: Coworker's section (#742)
    if marker_menu is not None:
        marker_menu.append(_draw_marker_menu)
        _HOOKED.append((marker_menu, _draw_marker_menu))
    for place in SPEC.places:
        if place.kind == "menu":
            menu = getattr(bpy.types, place.target, None)
            if menu is not None:
                menu.append(_draw_strip_menu)
                _HOOKED.append((menu, _draw_strip_menu))


def unregister() -> None:
    handlers = getattr(getattr(getattr(bpy, "app", None), "handlers", None), "load_pre", None)
    while handlers is not None and _speed_on_load in handlers:
        handlers.remove(_speed_on_load)
    _speed_on_load()
    for menu, fn in _HOOKED:
        try:
            menu.remove(fn)
        except (ValueError, RuntimeError):
            pass
    _HOOKED.clear()
    for cls in reversed(_REGISTERED):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
    _REGISTERED.clear()
    _ENVELOPES.clear()
    _UNREAD.clear()
    _PEAKS.clear()
    _PEAKS_SUM.clear()
    _MIX.clear()
    _PREVIEW["groups"] = []
    icons.free()
