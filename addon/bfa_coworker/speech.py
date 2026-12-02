# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Transcribe a Sequencer strip (Tier 4, task "Video 1", #375): the ``transcribe_strip`` tool.

On the main thread (the bridge runs tool-code there): find the strip and its media file,
key it (:func:`transcripts.media_key`) and answer from the cache when the file was
transcribed before.  Otherwise a worker thread reads the sound with Blender's ``aud`` and
writes a 16 kHz mono WAV (no ffmpeg; the whole file, or only the part the strips show of a long one, #739:
the transcript says which spans of the file it covers), starts
whisper-server when needed, sends the WAV in pieces of up to 55 s cut in pauses, one request
each with no carried-over text (:func:`transcribe_pieces`, ``speech_pieces``, #540: one
whole-file request looped) and stores the transcript.  The job says which piece it is on
(``job_progress``: its job row, ``get_job_status``, Auto Captions' status line).  The tool answers
with a checker (the ``deferred_tool`` convention): a short clip answers when it is done; a
long one is handed to ``long_jobs`` after 45 s and the agent gets a ``job_id`` to wait on
with ``get_job_status``.

The words come back in media seconds plus timeline frames for the strip
(:func:`transcripts.strip_words`), only those where the strip is visible, a page at a
time (*limit* / *offset*).

``bpy`` / ``aud`` are only imported inside the functions that need Blender, so the rest is
unit-tested with stand-ins.
"""

from __future__ import annotations

__all__ = (
    "ANY_CHAT",
    "CAPTIONS",
    "COLUMNS",
    "JOB_KIND",
    "chat_owner",
    "plan",
    "repeat_context",
    "resent_text",
    "setup_problem",
    "settings_from_prefs",
    "shape_result",
    "stop_chat_jobs",
    "stop_jobs",
    "strip_media",
    "strip_timing",
    "transcribe_pieces",
    "transcribe_strip",
    "failure_message",
    "was_stopped",
)

import http.client
import itertools
import os
import re
import shutil
import tempfile
import threading
import time
from typing import Any, Callable

from . import speech_cache
from .strip_file import movie_filepath
from . import transcripts
from . import whisper_manager

JOB_KIND = "TRANSCRIBE"
# A word in the tool's answer: the word, seconds in the media file, frames on the timeline.
COLUMNS = ("w", "start", "end", "frame_start", "frame_end")
DEFAULT_LIMIT = 150
MAX_LIMIT = 2000
_TEXT_MAX = 6000

_jobs_lock = threading.Lock()
# One job per (file, model, language) at a time; a caller the running job doesn't cover (#739) gets another,
# keyed with a serial too, that waits for the one before it.
_jobs: dict[tuple, "_Job"] = {}
_serial = itertools.count(1)
# Held while a worker checks "stopped?" and starts whisper-server, and while stop_jobs stops
# it: a Stop can't fall between the two and leave a server started after it (#516).
_start_lock = threading.Lock()
STOPPED = "Stopped before it finished; nothing was saved."

# Who waits for a transcription (#522): a chat's turn ("chat:" + its tag; the bridge says which
# chat calls), Auto Captions, or "" (anything else).  A Stop ends the waiting of its own callers
# only; the job itself ends when nobody waits for it any more.
CAPTIONS = "captions"
ANY_CHAT = "chat:*"         # stop_jobs: every chat's (Stop All Chats)


def chat_owner(tag: str) -> str:
    """The owner of a transcription a chat's turn started (*tag*: the chat's, "" = the default chat)."""
    return "chat:" + str(tag or "")


# -- Settings -----------------------------------------------------------------------------

def settings_from_prefs(prefs: Any) -> dict[str, Any]:
    """The speech settings (main thread) for the worker, which must not touch ``bpy``."""
    from .shared import DEFAULT_WHISPER_PORT, effective_whisper_port
    g = lambda name, default="": getattr(prefs, name, default) if prefs is not None else default  # noqa: E731
    return {
        "device": str(g("speech_device", "AUTO") or "AUTO"),
        "model": str(g("speech_model", "AUTO") or "AUTO"),
        "language": str(g("speech_language", "auto") or "auto"),
        "prompt": str(g("speech_prompt", "") or ""),
        "use_remote": bool(g("speech_use_remote", False)),
        "remote_model": str(g("speech_remote_model", "whisper-1") or "whisper-1"),
        "remote_url": str(g("remote_api_url", "") or ""),
        "remote_key": str(g("remote_api_key", "") or ""),
        "port": int(effective_whisper_port(prefs)) if prefs is not None else DEFAULT_WHISPER_PORT,
    }


_last_settings: list[dict[str, Any]] = []      # the last ones read on the main thread


def repeat_context() -> str:
    """What a ``transcribe_strip`` answer depends on besides its input, for the loop guard
    (#499): the speech settings and the builds / models on disk.  Transcribing a strip again
    after setting speech up or picking another model, device or language is a new call, not
    a repeat.  Off the main thread (the local loop's worker) the preferences are not read
    (that races Blender's context): the settings last read on the main thread are used."""
    if threading.current_thread() is threading.main_thread():
        settings = settings_from_prefs(_prefs())
        _last_settings[:] = [settings]
    else:
        settings = _last_settings[0] if _last_settings else {}
    ready = [p.identifier for p in whisper_manager.MODEL_PRESETS
             if whisper_manager.model_status(p.identifier) == "ready"]
    return "|".join(str(part) for part in (
        settings.get("device", ""), settings.get("model", ""), settings.get("language", ""),
        settings.get("use_remote", ""), settings.get("remote_model", ""),
        bool(settings.get("remote_url")) and bool(settings.get("remote_key")),
        ",".join(whisper_manager.installed_builds()), ",".join(ready)))


def plan(settings: dict[str, Any], model: str = "", language: str = "") -> dict[str, Any]:
    """Which route, build, model and language a call uses (no side effects).

    A server already running (started from Preferences) is used as it is, unless *model*
    asks for another one."""
    lang = (str(language or settings.get("language") or "auto").strip().lower()) or "auto"
    if settings.get("use_remote"):
        name = str(settings.get("remote_model") or "whisper-1")
        return {"route": "remote", "model": name, "cache_model": "remote-" + name, "language": lang, "build": ""}
    st = whisper_manager.get_state()
    alive = st.proc is not None and st.proc.poll() is None
    if alive and st.model and (not model or model == st.model):
        build, name = st.build, st.model
    else:
        build = whisper_manager.resolve_build(str(settings.get("device") or "AUTO"))
        name = whisper_manager.resolve_model(model or str(settings.get("model") or "AUTO"), build)
    return {"route": "local", "model": name, "cache_model": name, "language": lang, "build": build}


def setup_problem(p: dict[str, Any], settings: dict[str, Any]) -> str:
    """"" or what is missing before this plan can run, and how to get it."""
    if p["route"] == "remote":
        if not settings.get("remote_url") or not settings.get("remote_key"):
            return ("Use Remote for speech is on, but no Remote API URL / key is set: Preferences > Add-ons > "
                    "Coworker > Remote Settings.")
        return ""
    problem = whisper_manager.platform_problem()
    if problem:
        return problem
    if whisper_manager.server_exe(p["build"]) is None:
        return ("Speech isn't set up yet: whisper-server ({:s}) isn't downloaded. Open Preferences > Add-ons > "
                "Coworker > Speech and press Download (the CPU build is 9 MB), then download the {:s} model.".format(
                    whisper_manager.BUILD_LABELS.get(p["build"], p["build"]), p["model"]))
    status = whisper_manager.model_status(p["model"])
    if status != "ready":
        preset = whisper_manager.get_preset(p["model"])
        return ("The {:s} speech model isn't downloaded{:s}: Preferences > Add-ons > Coworker > Speech > "
                "Download ({:s}).".format(p["model"], " completely" if status == "incomplete" else "",
                                          whisper_manager._fmt_bytes(preset.size) if preset else "?"))
    return ""


# -- The strip ----------------------------------------------------------------------------

def _sequencer_scene() -> Any:
    import bpy  # pylint: disable=import-error,import-outside-toplevel
    ctx = bpy.context
    scene = getattr(ctx, "sequencer_scene", None)
    if scene is None:
        win = ctx.window or (ctx.window_manager.windows[0] if ctx.window_manager.windows else None)
        scene = getattr(getattr(win, "workspace", None), "sequencer_scene", None) if win else None
    return scene or ctx.scene


def _find_strip(name: str) -> tuple[Any, Any, str]:
    """``(scene, strip, error)``: the strip *name* in the Sequencer's scene (or any scene)."""
    import bpy  # pylint: disable=import-error,import-outside-toplevel
    scenes = [_sequencer_scene()] + [s for s in bpy.data.scenes]
    seen = set()
    for scene in scenes:
        if scene is None or scene.name in seen:
            continue
        seen.add(scene.name)
        ed = scene.sequence_editor
        if ed is None:
            continue
        strips = getattr(ed, "strips_all", None) or []
        strip = strips.get(name) if hasattr(strips, "get") else None
        if strip is not None:
            return scene, strip, ""
    scene = _sequencer_scene()
    ed = scene.sequence_editor if scene is not None else None
    if ed is None:
        return None, None, "The scene '{:s}' has no Sequencer strips.".format(scene.name if scene else "?")
    names = [s.name for s in (getattr(ed, "strips_all", None) or [])
             if s.type in ("SOUND", "MOVIE")][:12]
    return None, None, "There is no strip '{:s}'.{:s}".format(
        name, " Sound / movie strips: {:s}.".format(", ".join(names)) if names else " The Sequencer has no sound or movie strips.")


def strip_media(strip: Any) -> tuple[str, str]:
    """``(absolute media path, error)`` for a sound or movie strip."""
    kind = str(getattr(strip, "type", ""))
    if kind == "SOUND":
        sound = getattr(strip, "sound", None)
        raw = getattr(sound, "filepath", "") if sound is not None else ""
        lib = getattr(sound, "library", None)
    elif kind == "MOVIE":
        raw = movie_filepath(strip)
        lib = None
    else:
        return "", ("'{:s}' is a {:s} strip: it has no sound. Pass a sound or movie strip.".format(
            strip.name, kind.lower() or "non-media"))
    if not raw:
        return "", "'{:s}' has no media file.".format(strip.name)
    try:
        import bpy  # pylint: disable=import-error,import-outside-toplevel
        path = bpy.path.abspath(raw, library=lib)
    except (ImportError, AttributeError, TypeError):
        path = raw
    path = os.path.normpath(path)
    if not os.path.isfile(path):
        return "", "The media file of '{:s}' is missing: {:s}".format(strip.name, path)
    return path, ""


def strip_timing(scene: Any, strip: Any) -> dict[str, float]:
    """Where the media sits on the timeline."""
    def first(*names: str) -> float:
        for n in names:
            if hasattr(strip, n):
                return float(getattr(strip, n))
        return 0.0
    render = scene.render
    return {"content_start": first("content_start"),
            "left": first("left_handle"),
            "right": first("right_handle"),
            "fps": float(render.fps) / float(render.fps_base or 1.0)}


WAV_RATE = 16000            # what whisper takes: 16 kHz mono 16-bit PCM
# #693: one read is one call into Blender's sound library, and that call holds Python's lock from start to
# end: the window can't repaint or take Esc until it returns (5 minutes at a time froze it for 68 to 316 s on a
# slow disk).  A long file is read in slices whose length follows how long the last call took, so each call lasts
# about CALL_TARGET_S: it starts at the smallest slice, shrinks fast (a tenth per step at most) when the disk
# turns slow and grows slowly (a quarter per step) when it is fast, where every slice costs a seek.  The window
# still stops for as long as the disk takes to deliver ONE slice; the call can't be cut short.  A clip shorter
# than a transcription piece (PIECE_S) is read in one call, as before.  Each slice is read from PREROLL_S
# before its start and that much is dropped: the decoder's first milliseconds after a seek are 2.5 to 4.6 dB
# quieter, and they fall in the dropped part.  PIECE_PAUSE_S after each slice gives the main thread the lock.
PIECE_S = 30.0
SLICE_START_S = 2.0
SLICE_MIN_S = 2.0
SLICE_MAX_S = 30.0
SLICE_SHRINK_MIN = 0.1
SLICE_GROW_MAX = 1.25
CALL_TARGET_S = 0.6
PREROLL_S = 0.1
PIECE_PAUSE_S = 0.002
_RESAMPLE_QUALITY = 2       # aud's resampler: 0 fastest .. 3 best


def wav_pieces(frames: int, rate: float, piece_s: float = PIECE_S,
               out_rate: int = WAV_RATE, start_s: float = 0.0,
               end_s: float | None = None) -> list[tuple[float, float, int]]:
    """``(start s, end s, frames out)`` pieces that cover a sound of *frames* at *rate*.

    The frames out of a piece are its rounded end less its rounded start, so the pieces add
    up to the whole sound exactly and every word keeps its time in the media file.  The last
    piece runs to the end of the sound, whatever its length (``end`` -1.0, frames out -1): a
    length Blender only estimated can't cut the end off.  An unknown length is one piece.

    *start_s* / *end_s* (#739): only that span of the sound (seconds in the file); times stay file times.
    A span that reaches the end of the sound ends in the open piece, as the whole sound does."""
    if frames <= 0 or rate <= 0 or piece_s <= 0:
        return [(0.0, -1.0, -1)]
    total = frames / float(rate)
    start = max(0.0, float(start_s))
    stop = total if end_s is None or end_s >= total - 0.25 else float(end_s)
    out = []
    while stop - start > piece_s:
        end = start + piece_s
        out.append((start, end, int(round(end * out_rate)) - int(round(start * out_rate))))
        start = end
    if stop >= total:
        out.append((start, -1.0, -1))
    else:
        out.append((start, stop, int(round(stop * out_rate)) - int(round(start * out_rate))))
    return out


def sound_format(media: str, specs: Any = None) -> str:
    """What the media is, for a message: ``".wav, 44.1 kHz stereo"`` (the extension alone when
    Blender couldn't read its specs)."""
    ext = os.path.splitext(media)[1].lower() or "no extension"
    try:
        rate, channels = float(specs[0]), int(specs[1])
    except (TypeError, ValueError, IndexError):
        return ext
    names = {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}
    return "{:s}, {:g} kHz {:s}".format(ext, rate / 1000.0, names.get(channels, "{:d} channels".format(channels)))


def _pcm16(samples: Any, frames: int) -> bytes:
    """*samples* (aud's ``data()``: a float numpy array, one column) as 16-bit PCM, cut or padded
    with silence to *frames* (all of them when *frames* is negative)."""
    import numpy as np  # pylint: disable=import-error,import-outside-toplevel
    mono = np.asarray(samples, dtype=np.float32).reshape(-1)
    if frames >= 0:
        mono = mono[:frames] if len(mono) >= frames else np.concatenate(
            (mono, np.zeros(frames - len(mono), np.float32)))
    mono = np.clip(mono, -1.0, 1.0)
    mono *= 32767.0
    return mono.astype("<i2").tobytes()


class _WriteError(Exception):
    """The WAV couldn't be written (a full disk, a folder that is gone): not Blender's fault."""


class _NoRoom(Exception):
    """The disk has no room for the read sound next to what must stay free."""


def _write_error(out: str, ex: BaseException) -> "_WriteError":
    folder = os.path.dirname(os.path.abspath(out))
    try:
        free = "{:.1f} GB".format(shutil.disk_usage(folder).free / 1e9)
    except OSError:
        free = "not known"
    return _WriteError("Could not write the sound to {:s} ({:s}); free space there: {:s}. Free some space on that "
                       "drive and try again; the video itself is fine.".format(
                           folder, str(ex).strip() or type(ex).__name__, free))


def _write_wav(media: str, out: str, stop: Any = None, progress: Callable[[float, float], None] | None = None,
               room: Callable[[int], bool] | None = None, span: tuple[float, float] | None = None) -> float:
    """The media file (or only its *span*) as a 16 kHz mono 16-bit WAV, for whisper (#520); the seconds
    the whole file lasts (0.0 when Blender doesn't know).

    *span* (#739) ``(start, end)`` in file seconds: only that part is read, starting at a seek to *start*
    (the decoder's first milliseconds after it are dropped as for every slice).  The WAV then starts at
    *start*: a word at *t* in the WAV is at ``start + t`` in the file.

    Blender's audaspace reads the file (no ffmpeg of our own) and converts it in the reader
    (``rechannel`` and ``resample``); Python's ``wave`` writes it.  Not ``Sound.write``: its
    FFmpeg writer fails ("filling the audio frame failed") whenever a read comes back empty at
    the end of the sound, which depends on the length, the rate and the codec -- most 44.1 kHz
    files, FLAC / MP3 / Ogg / AAC, and some MP4s -- on 5.2 to 5.4 alike.

    *stop* (a ``threading.Event``, #522): set, the next slice isn't read (``_Stopped``); the caller removes
    the partial WAV.  *progress* ``(seconds read, seconds in all)`` after each slice (#693; the total is 0 when
    Blender doesn't know the length).  *room* ``(bytes)``: asked once, when the length is known; ``False``
    raises ``_NoRoom`` before anything is written.

    A file longer than :data:`PIECE_S` is read in slices (see the constants): the window repaints and takes
    Esc between them, but not during one: a slice is one call that holds Python's lock until the disk has
    delivered it.  A shorter clip is one call.  Errors writing the WAV are ``_WriteError``, not "no audio track"."""
    import wave
    import aud  # pylint: disable=import-error,import-outside-toplevel
    name = os.path.basename(media)
    specs = None
    try:
        src = aud.Sound.file(media)
        specs = src.specs
        length = int(getattr(src, "length", 0) or 0)
        total_s = (length / float(specs[0])) if float(specs[0]) > 0 else 0.0
        lo = hi = 0.0
        if span is not None:
            if total_s <= 0:
                raise RuntimeError("its length is not known, so a part of it can't be read")
            lo, hi = max(0.0, float(span[0])), min(total_s, float(span[1]))
            if hi - lo <= 0:
                raise RuntimeError("the part asked for is outside the file")
            pieces = wav_pieces(length, float(specs[0]), start_s=lo, end_s=hi)
        else:
            pieces = wav_pieces(length, float(specs[0]))
        read_s = (hi - lo) if span is not None else total_s
        if room is not None and read_s > 0 and not room(int(read_s * WAV_RATE * 2) + 44):
            raise _NoRoom()
        whole = span is None and len(pieces) == 1 and pieces[0][1] < 0 and (total_s <= PIECE_S)
        try:
            wav = wave.open(out, "wb")
        except OSError as ex:
            raise _write_error(out, ex) from None
        with wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(WAV_RATE)

            def put(sound: Any, drop: int, frames: int) -> None:
                data = sound.rechannel(aud.CHANNELS_MONO).resample(WAV_RATE, _RESAMPLE_QUALITY).data()
                if drop:
                    data = data[drop:]
                pcm = _pcm16(data, frames)
                try:
                    wav.writeframes(pcm)
                except OSError as ex:
                    raise _write_error(out, ex) from None

            if whole:
                if stop is not None and stop.is_set():
                    raise _Stopped()
                put(src, 0, -1)
                if progress is not None:
                    progress(total_s, total_s)
            else:
                size = SLICE_START_S
                end_all = (hi - lo) if span is not None else total_s
                for start, end, frames in pieces:
                    pos = start
                    while True:
                        if stop is not None and stop.is_set():
                            raise _Stopped()
                        size = max(SLICE_MIN_S, min(SLICE_MAX_S, size))
                        sub_end = pos + size
                        if end >= 0.0:
                            last = sub_end >= end - 0.25 * size
                            cut = end if last else sub_end
                        else:
                            last = total_s <= 0.0 or sub_end >= total_s - 0.25 * size
                            cut = -1.0 if last else sub_end
                        out_frames = -1 if cut < 0 else int(round(cut * WAV_RATE)) - int(round(pos * WAV_RATE))
                        t_call = time.perf_counter()
                        first = max(0.0, pos - PREROLL_S)
                        drop = int(round(pos * WAV_RATE)) - int(round(first * WAV_RATE))
                        put(src if first <= 0.0 and cut < 0.0 else src.limit(first, cut), drop, out_frames)
                        took = time.perf_counter() - t_call
                        if progress is not None:
                            progress((cut if cut >= 0.0 else max(total_s, pos)) - lo, end_all)
                        if PIECE_PAUSE_S > 0:
                            time.sleep(PIECE_PAUSE_S)
                        size *= max(SLICE_SHRINK_MIN, min(SLICE_GROW_MAX, CALL_TARGET_S / max(took, 0.02)))
                        if last:
                            break
                        pos = cut
    except (_Stopped, _NoRoom):
        raise
    except _WriteError as ex:
        raise RuntimeError(str(ex)) from None
    except Exception as ex:  # pylint: disable=broad-exception-caught
        why = str(ex).strip().rstrip(".") or type(ex).__name__
        raise RuntimeError("Blender could not read the sound of {:s} ({:s}): {:s}. It may have no audio track; "
                           "a WAV, FLAC, MP3 or the sound of an MP4 work.".format(
                               name, sound_format(media, specs), why)) from None
    if not os.path.isfile(out) or os.path.getsize(out) <= 44:
        raise RuntimeError("{:s} ({:s}) has no sound.".format(name, sound_format(media, specs)))
    return total_s


# -- Results ------------------------------------------------------------------------------

def shape_result(doc: dict[str, Any], timing: dict[str, float], strip_name: str, limit: int = DEFAULT_LIMIT,
                 offset: int = 0, cached: bool = False, path: str = "", seconds: float = 0.0,
                 ran: Any = None, already: bool = False) -> dict[str, Any]:
    """The tool's answer: a page of the words the strip shows, with timeline frames.

    *ran* (#739): the spans this call transcribed, when it was only part of the file: the message says so."""
    all_words = transcripts.words(doc)
    shown = transcripts.strip_words(all_words, timing["content_start"], timing["fps"], timing["left"], timing["right"])
    try:
        limit = max(0, min(int(limit), MAX_LIMIT))
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    try:
        offset = max(0, int(offset))
    except (TypeError, ValueError):
        offset = 0
    page = shown[offset:offset + limit] if limit else []
    engine = doc.get("engine") or {}
    out: dict[str, Any] = {
        "status": "ok", "strip": strip_name, "cached": bool(cached),
        "language": doc.get("language", ""), "model": engine.get("model", ""), "engine": engine.get("name", ""),
        "timing": engine.get("timing", ""), "duration_s": (doc.get("media") or {}).get("duration_s"),
        "fps": round(timing["fps"], 3), "word_count": len(shown), "words_in_media": len(all_words),
        "offset": offset,
        # One short row per word (token economy: ~25 characters instead of ~90).
        "columns": list(COLUMNS),
        "words": [[w["w"], w["start"], w["end"], int(round(w["frame_start"])), int(round(w["frame_end"]))]
                  for w in page],
        "transcript_path": path, "seconds": round(float(seconds), 2),
    }
    more = bool(limit) and offset + len(page) < len(shown)
    if more:
        out["next_offset"] = offset + len(page)
    if not limit:
        out["text"] = " ".join(w["w"] for w in shown)[:_TEXT_MAX]
    how = ("already transcribed by another request, nothing was left to do" if already
           else "from the cache" if cached else "transcribed in {:.1f} s".format(seconds))
    pieces = engine.get("pieces") if isinstance(engine.get("pieces"), dict) else None
    failed_note = ""
    if pieces is not None:
        failed = [f for f in pieces.get("failed") or [] if isinstance(f, (list, tuple)) and len(f) >= 2]
        out["pieces"] = {"count": int(pieces.get("count") or 0), "no_speech": int(pieces.get("no_speech") or 0),
                         "failed": [[f[0], f[1]] for f in failed]}
        if not cached and int(pieces.get("resent") or 0):
            out["pieces"]["resent"] = int(pieces["resent"])
            failed_note += " {:s}.".format(resent_text(int(pieces["resent"])))
        if failed:
            failed_note += (" {:d} piece{:s} kept repeating itself even when tried again, so {:s} no words: {:s}."
                           ).format(len(failed), "" if len(failed) == 1 else "s", "it has" if len(failed) == 1 else
                                    "they have", ", ".join("{:s}-{:s}".format(_clock_text(f[0]), _clock_text(f[1]))
                                                           for f in failed[:6]))
    spans = transcripts.doc_spans(doc)
    if spans is not None:
        total = (doc.get("media") or {}).get("duration_s") or 0.0
        failed_note += (" Transcribed the part the strip shows ({:s})." if ran else
                        " Only part of the file is transcribed so far ({:s}).").format(
            transcripts.spans_text(ran or spans, total))
    out["message"] = ("{:d} words in '{:s}' ({:s}). Each word is [w, start, end, frame_start, frame_end]: "
                      "seconds in the media file, frames on the timeline.{:s}{:s}").format(
        len(shown), strip_name, how, failed_note,
        " Call again with offset={:d} for the next words (limit=0 gives the plain text).".format(
            out["next_offset"]) if more else "")
    return out


def resent_text(count: int) -> str:
    """The done line's words for pieces the speech server did not answer the first time (#711)."""
    return "{:d} piece{:s} had to be sent again because the speech server did not answer at first".format(
        count, "" if count == 1 else "s")


def _error(message: str, **extra: Any) -> dict[str, Any]:
    return dict({"status": "error", "message": message}, **extra)


# -- The job ------------------------------------------------------------------------------

class _Job:
    def __init__(self) -> None:
        self.done = threading.Event()
        self.doc: dict[str, Any] | None = None
        self.path = ""
        self.error = ""
        self.seconds = 0.0
        self.t0 = time.monotonic()
        self.stopped = threading.Event()        # stop_jobs (#516): nobody waits for it any more
        self.local = False                      # on whisper-server (not Remote)
        self.waiters: list[_Waiter] = []        # its callers (#522), under _jobs_lock
        # #540: what it does now, for its job row and get_job_status (long_jobs' job_progress).
        self.progress: float | None = None      # pieces done / pieces (None: one piece, or not there yet)
        self.progress_text = ""
        self.progress_short = ""                # "piece 3 of 26"
        self.kept = ""                          # #693: what a failure left for the next try ("" = nothing)
        # #739: the spans of the file its callers need (``None``: all of it), whether it reads the whole file
        # anyway (short file, or most of it missing), and the spans it ran (for the done line).
        self.spans: list[tuple[float, float]] | None = None
        self.whole = True
        self.runs: list[Any] = []
        self.nothing = False                    # it found nothing left to do (the job before had written it)

    def progress_state(self) -> tuple[float | None, str, str]:
        return self.progress, self.progress_text, self.progress_short


class _Waiter:
    """One call waiting for a job (#522): who made it, and whether its Stop came."""

    __slots__ = ("owner", "stopped")

    def __init__(self, owner: str) -> None:
        self.owner = str(owner or "")
        self.stopped = False


class _Stopped(Exception):
    pass


def _note(job: _Job, text: str, progress: float | None = None, short: str = "") -> None:
    """What *job* does now: its own (#540; long_jobs reads it through the checker's
    ``job_progress``), so two transcriptions side by side don't show each other's."""
    job.progress, job.progress_text, job.progress_short = progress, str(text or ""), str(short or "")


def _clock_text(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    return "{:d}:{:02d}:{:02d}".format(seconds // 3600, seconds // 60 % 60, seconds % 60) if seconds >= 3600 \
        else "{:d}:{:02d}".format(seconds // 60, seconds % 60)


def _loops(vj: dict[str, Any], length: float | None) -> str:
    """"" or why a piece's answer is whisper looping (speech_pieces.degenerate)."""
    from . import speech_pieces
    words, _timing = transcripts.verbose_json_words(vj if isinstance(vj, dict) else {})
    return speech_pieces.degenerate(words, float(length if length else (vj or {}).get("duration") or 0.0))


def _detected_language(vj: dict[str, Any]) -> str:
    langs = vj.get("language_probabilities") if isinstance(vj, dict) else None
    if isinstance(langs, dict) and langs:
        return str(max(langs, key=langs.get))
    return transcripts.language_code(str((vj or {}).get("language") or ""))


# A piece the speech server did not take (#711): the connection could not be made within
# whisper_manager.CONNECT_TIMEOUT_S ([WinError 10060] in about 3 of 10 transcriptions of a 2-hour file, inside
# Bforartists), or it was refused or cut, while the server process is still alive.  The job sends the piece
# again after a short pause, twice at most, before it gives up.  A piece the server is still working on (the
# wait for its answer ran out) is NOT sent again: the second request would queue behind the first.
SEND_PAUSES_S: tuple[float, ...] = (2.0, 6.0)
_RESEND_ERRORS = (whisper_manager.ConnectError, ConnectionError)        # ConnectionError: reset, refused, aborted, broken pipe


class _NoAnswer(OSError):
    """The speech server did not take a piece in all its tries (the last error is in the text)."""


def _pause(stop: Any, seconds: float) -> None:
    if stop is not None and hasattr(stop, "wait"):
        stop.wait(seconds)
    else:
        time.sleep(seconds)


def _send_piece(path: str, lang: str, prompt: str, extra: Any, n: int, m: int, stop: Any, resent: list[bool],
                progress: Callable[[int, int, str], None] | None = None) -> Any:
    """:func:`whisper_manager.transcribe_wav` of one piece, sent again when the server did not take it.

    Only a failed connection or a reset / refused / cut one is sent again, and only while the server process
    is alive (before every send): a server that exited or was stopped fails at once, with the connection
    error.  A read that timed out, a file error and an HTTP error are not.  *resent* ``[True]`` once the piece
    needed a second send; *progress* says "trying again" in the status line."""
    tries = len(SEND_PAUSES_S) + 1
    for attempt in range(tries):
        try:
            return whisper_manager.transcribe_wav(path, lang, prompt, extra=extra)
        except _RESEND_ERRORS as ex:
            if not whisper_manager.running_port():
                raise                           # the process is gone: no point in waiting
            why = str(ex) or type(ex).__name__
            if attempt >= tries - 1:
                raise _NoAnswer("{:s}; the piece was sent {:d} times".format(why, tries)) from None
            print("[Coworker] transcription: piece {:d} of {:d}: the speech server did not answer ({:s}); "
                  "sending it again in {:g} s".format(n, m, why, SEND_PAUSES_S[attempt]))
            if stop is not None and stop.is_set():
                raise _Stopped() from None
            if progress is not None:
                progress(n, m, "piece {:d} of {:d}: the speech server did not answer, sending it again ({:d} of {:d})"
                         .format(n, m, attempt + 2, tries))
            _pause(stop, SEND_PAUSES_S[attempt])
            if stop is not None and stop.is_set():
                raise _Stopped() from None
            if not whisper_manager.running_port():
                raise ex from None              # it exited during the pause: the connection error as it was
            resent[0] = True
    raise AssertionError("unreachable")  # pragma: no cover


def transcribe_pieces(wav: str, key: str, size: int, p: dict[str, Any], prompt: str = "", media: str = "",
                      progress: Callable[[int, int, str], None] | None = None, stop: Any = None,
                      build_label: str = "", version: str = "",
                      store: "speech_cache.PieceStore | None" = None, offset: float = 0.0,
                      of_total: float = 0.0) -> dict[str, Any]:
    """The transcript of the 16 kHz mono *wav* on the running whisper-server, in pieces (#540).

    *offset* (#739): the *wav* is the part of the file that starts at *offset* seconds: everything is worked
    out in the WAV's own time (the sound's envelope, the pieces, the DTW onsets, the trimmed word ends) and
    the words and the failed spans are moved to file time at the end.  *of_total*: the file's length, for the
    status text.
    The pieces (:func:`speech_pieces.plan_pieces`, cut in pauses, two whisper windows at
    most) are sent one by one, with no text context (``piece_fields``).  A piece without speech
    (:func:`speech_pieces.has_speech`) isn't sent; one whose words loop
    (:func:`speech_pieces.degenerate`) is sent once more with ``RETRY_FIELDS`` and, if it still
    loops, left without words (``engine.pieces.failed``).  Word times come back in file time;
    words in silence are dropped and word ends trimmed to the sound
    (:func:`speech_pieces.refine_words`).  The language is detected on the first piece with
    speech and kept for the rest.  A WAV it can't read is sent whole, as before.

    *progress* ``(n, m, text)`` before piece *n* of *m*; *stop* (an Event) set: ``_Stopped``
    before the next piece.  *store* (#693): every piece's answer is kept as soon as it is in, and a
    piece the store already has (same number and span) isn't sent again, so a retry after a failure
    carries on where it stopped.  No transcript is written here."""
    from . import speech_pieces as sp
    env = sp.wav_envelope(wav, stop=stop)
    if stop is not None and stop.is_set():
        raise _Stopped()
    if env is None:
        db, hop, total, quiet = None, sp.HOP_S, 0.0, None
        pieces = [(0.0, -1.0)]
    else:
        db, hop = env["db"], env["hop_s"]
        total = env["frames"] / float(env["rate"])
        quiet = sp.quiet_level(db)
        pieces = sp.plan_pieces(db, hop, quiet=quiet)
    m = len(pieces)
    lang = p["language"]
    parts: list[tuple[float, float | None, dict[str, Any]]] = []
    failed: list[list[Any]] = []
    no_speech = retried = reused = 0
    resent_pieces = 0               # pieces that needed a second send (#711), each counted once
    for n, (a, b) in enumerate(pieces, 1):
        if stop is not None and stop.is_set():
            raise _Stopped()
        if progress is not None:
            progress(n, m, "piece {:d} of {:d} ({:s}-{:s} of {:s})".format(
                n, m, _clock_text(a + offset), _clock_text((b if b >= 0 else total) + offset),
                _clock_text(of_total or total)) if m > 1 else "")
        if db is not None and not sp.has_speech(db, a, b, hop, quiet):
            no_speech += 1
            continue
        if db is not None:
            sa, sb = sp.speech_span(db, a, b, hop, quiet)
            length: float | None = None
        else:
            sa, sb, length = 0.0, -1.0, None
        rec = store.get(n, a, b) if (store is not None and db is not None) else None
        if rec is not None:
            sa, length, vj, why = float(rec["sa"]), rec.get("length"), rec.get("vj"), str(rec.get("why") or "")
            retried += 1 if rec.get("retried") else 0
            reused += 1
        else:
            sent_again = [False]
            if db is not None:
                path = "{:s}.{:x}.p{:d}.16k.wav".format(
                    wav[:-len(".16k.wav")] if wav.endswith(".16k.wav") else wav, threading.get_ident(), n)
                length = sp.write_piece(wav, path, sa, sb)
            else:
                path = wav
            did_retry = False
            try:
                vj = _send_piece(path, lang, prompt, whisper_manager.piece_fields(prompt), n, m, stop,
                                     sent_again, progress)
                why = _loops(vj, length)
                if why:
                    retried += 1
                    did_retry = True
                    print("[Coworker] transcription: piece {:d} of {:d} loops ({:s}); trying again".format(n, m, why))
                    if stop is not None and stop.is_set():
                        raise _Stopped()
                    vj = _send_piece(path, lang, "", whisper_manager.piece_fields(retry=True), n, m, stop,
                                     sent_again, progress)
                    why = _loops(vj, length)
            finally:
                if path != wav:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            resent_pieces += 1 if sent_again[0] else 0
            if store is not None and db is not None:
                store.put(n, a, b, sa, length, vj, why, did_retry)
        if why:
            failed.append([round(a + offset, 3), round((b if b >= 0 else total) + offset, 3), why])
            continue
        if lang == "auto" and transcripts.verbose_json_words(vj)[0]:
            lang = _detected_language(vj) or "auto"
        parts.append((sa, length, vj))
    duration = total or max([float((vj or {}).get("duration") or 0.0) for _o, _l, vj in parts] or [0.0])
    merged = sp.merge_verbose_json(parts, duration) if db is not None else (
        parts[0][2] if parts else {"duration": duration, "segments": []})
    doc = transcripts.from_verbose_json(merged, media or wav, key, size, p["model"], build=build_label,
                                        version=version, language=p["language"])
    if db is not None:
        doc["words"] = sp.refine_words(transcripts.words(doc), db, hop, quiet)
    if offset:
        transcripts.shift_words(doc, offset)
    if reused:
        print("[Coworker] transcription: {:d} of {:d} pieces came from the earlier try".format(reused, m))
    engine = doc.setdefault("engine", {})
    engine["pieces"] = {"scheme": transcripts.PIECES_SCHEME, "count": m, "sent": len(parts) + len(failed),
                        "no_speech": no_speech, "retried": retried, "failed": failed}
    if resent_pieces:
        engine["pieces"]["resent"] = resent_pieces
        print("[Coworker] transcription: " + resent_text(resent_pieces))
    return doc


def _wait_for_server(job: _Job) -> None:
    """Wait for the speech server to answer (#693): as long as its process lives it is still loading the model
    (a cold disk can take minutes), and the status says so; it ends at once when the process exits (its log line
    is in the error) and at the named limit (:data:`whisper_manager.READY_HARD_CAP`)."""
    while not whisper_manager.wait_ready(timeout=1.0):
        st = whisper_manager.get_state()
        if job.stopped.is_set():
            raise _Stopped()
        if st.ready:
            return          # it answered just after the last wait ended (seen live: "did not start" at 237.8 s)
        if not st.starting:
            raise RuntimeError(st.error or "whisper-server did not start")
        # One number on the status bar: Auto Captions adds the job's own seconds, so the model's are left out.
        _note(job, re.sub(r", \d+ s$", "", st.status_text) if st.status_text else "Starting whisper-server")


def _settings_text(p: dict[str, Any], prompt: str) -> str:
    """What changes a piece's answer (the key of the kept pieces)."""
    return "|".join((p["model"], str(p["language"]), prompt, str(transcripts.PIECES_SCHEME)))


KEPT_DAYS = 7


def _kept_text(base: Any, pieces: int, sound: bool) -> str:
    """What a failure left on disk, for the failure message: what, where, for how long."""
    parts = []
    if sound:
        parts.append("the sound")
    if pieces:
        parts.append("{:d} finished piece{:s}".format(pieces, "" if pieces == 1 else "s"))
    if not parts:
        return ""
    verb = "is" if len(parts) == 1 and (sound or pieces == 1) else "are"
    return "{:s} {:s} kept in {:s} for up to {:d} days, or until the next successful run (Stop removes them)".format(
        " and ".join(parts), verb, str(base), KEPT_DAYS)


def _cached(key: str, p: dict[str, Any], blend_path: str, window: Any = None) -> tuple[Any, dict[str, Any] | None]:
    """``(path, doc)`` of the transcript of the file *key* this request would find (or ``(None, None)``): of the
    copies and models there are, the one that covers *window* (:func:`transcripts.find_cached`)."""
    found = transcripts.find_cached_both(key, p["cache_model"], p["language"], blend_path, whisper_manager.data_dir(),
                                         window)
    if found is None:
        return None, None
    try:
        return found, transcripts.read(found)
    except (OSError, ValueError):
        return None, None


def _own_copy(key: str, p: dict[str, Any], lang: str, blend_path: str) -> tuple[Path, dict[str, Any] | None]:
    """``(path, doc)`` of one copy (next to the .blend, or *blend_path* "" the add-on's cache folder) by its
    own name: what is in that very file, never the other copy."""
    path = transcripts.cache_path(key, p["cache_model"], lang, blend_path, whisper_manager.data_dir())
    try:
        doc = transcripts.read(path)
        return path, (doc if not transcripts.validate(doc) else None)
    except (OSError, ValueError):
        return path, None


def _work(job: _Job, media: str, key: str, size: int, p: dict[str, Any], settings: dict[str, Any],
          blend_path: str, prompt: str, spans: Any = None, duration: float = 0.0, after: "_Job | None" = None) -> None:
    """The worker thread of a job (#739): wait for the job before it on the same file, work out what the
    transcript still lacks, and run it, a part at a time when that is only some spans of the file.

    *spans*: the spans (file seconds) the callers need, ``None`` the whole file; *duration*: the file's length
    (0: not known, so the whole file); *after*: the job on the same file that has to end first (one read of a
    file at a time)."""
    job.local = p["route"] != "remote"
    try:
        if after is not None:
            while not after.done.wait(0.25):
                if job.stopped.is_set():
                    break
        if job.stopped.is_set():
            job.error = STOPPED
        else:
            path0, doc0 = None, None
            replan = spans is not None or after is not None
            if replan:
                # Work out again what is missing: the job before may have written it.  A whole-file job that
                # nobody went before runs as it was asked (the caller found no transcript).
                path0, doc0 = _cached(key, p, blend_path, spans)
            todo = transcripts.plan_spans(doc0, spans, duration) if replan else None
            if replan:
                with _jobs_lock:                    # what it really reads now: callers join by it (#739)
                    job.whole = todo is None
                    job.spans = None if todo is None else list(todo)
            if todo is not None and not todo:
                job.doc, job.path, job.nothing = doc0, str(path0), True      # the job before covered it
            else:
                runs: list[Any] = [None] if todo is None else list(todo)
                job.runs = runs
                for index, span in enumerate(runs):
                    if not _run_span(job, media, key, size, p, settings, blend_path, prompt, span, index, len(runs),
                                     duration):
                        break
    finally:
        job.seconds = time.monotonic() - job.t0
        job.done.set()


def _run_span(job: _Job, media: str, key: str, size: int, p: dict[str, Any], settings: dict[str, Any],
              blend_path: str, prompt: str, span: tuple[float, float] | None = None, index: int = 0, count: int = 1,
              duration: float = 0.0) -> bool:
    """Read, transcribe and store one *span* of the file (``None``: the whole file, as before #739); ``False``
    when it failed or was stopped (``job.error`` says why).  A span is merged into the transcript there is;
    each is stored when it is done, so a later part that fails loses nothing of the earlier ones."""
    stops = None
    base: Any = None
    skey = ""
    tag = "{:d}-{:x}".format(os.getpid(), id(job))
    wav = ""
    part = ""
    part_complete = False
    marker: Any = None
    keeping = True              # False: no room in the cache folder, the sound is read to the temp folder
    store: speech_cache.PieceStore | None = None
    done = False
    last_touch = [0.0]
    # The missing span, read with some more into the covered parts next to it (the seams, #739); the sound
    # is kept under the range really read.
    read_rng = None
    if span is not None:
        read_rng = transcripts.read_range(_cached(key, p, blend_path, span)[1], span, duration)
    lo = float(read_rng[0]) if read_rng is not None else 0.0
    name = os.path.basename(media)
    where = "" if span is None else (", part {:d} of {:d}".format(index + 1, count) if count > 1
                                     else ", the part the strips show")
    weights = [float(r[1]) - float(r[0]) for r in job.runs if r is not None]
    before = sum(weights[:index]) if len(weights) == count else float(index)
    whole_w = sum(weights) if len(weights) == count else float(count)
    this_w = weights[index] if len(weights) == count else 1.0

    def touch() -> None:
        # Tell other jobs (another Blender window too) the kept sound is in use: they won't remove it.
        now = time.monotonic()
        if marker is not None and now - last_touch[0] > 30.0:
            last_touch[0] = now
            try:
                os.utime(marker, None)
            except OSError:
                pass
    try:
        # #693: the read sound lives in the add-on's cache folder, keyed by the file's path, size and time (and
        # the span read, #739), and stays when the transcription fails after it: a retry finds it (and the
        # pieces already transcribed).
        base = speech_cache.root(whisper_manager.data_dir())
        # "<media key>.<path, size, time key>": the first part is what the transcript is cached by, the second
        # says which read of the file this is (a file replaced under the same name is another sound; so is
        # another span of it).
        skey = "{:s}.{:s}".format(key, speech_cache.sound_key(media, read_rng))
        marker = speech_cache.mark_use(base, skey, tag)
        store = speech_cache.PieceStore(base, skey, _settings_text(p, prompt))
        found = speech_cache.reusable(base, skey)
        if found is not None:
            wav = str(found)
            _note(job, "Using the sound of {:s} read before".format(os.path.basename(media)))
        else:
            _note(job, "Reading the sound of {:s}{:s}".format(name, where))
            last = [0.0]

            def reading(seconds: float, total: float) -> None:
                touch()
                now = time.monotonic()
                if now - last[0] < 0.5 and seconds < total:
                    return
                last[0] = now
                _note(job, "Reading the sound of {:s}{:s}: {:s} of {:s}".format(name, where, _clock_text(seconds),
                                                                              _clock_text(total))
                      if total > 0 else "Reading the sound of {:s}{:s}: {:s}".format(name, where, _clock_text(seconds)))

            kw = {} if read_rng is None else {"span": read_rng}
            part = str(speech_cache.part_path(base, skey, tag))
            try:
                _write_wav(media, part, stop=job.stopped, progress=reading,
                           room=lambda need: speech_cache.room_for(base, need), **kw)
            except _NoRoom:
                # Not enough free space for the kept copy (the drive must keep ~2 GB free): read it to the temp
                # folder as before, use it once and don't keep it.
                keeping = False
                part = os.path.join(tempfile.gettempdir(), "bfa_coworker_speech", "{:s}.{:x}.16k.wav".format(key, id(job)))
                os.makedirs(os.path.dirname(part), exist_ok=True)
                print("[Coworker] transcription: not enough free space in {:s} to keep the sound; reading it to "
                      "{:s} and not keeping it".format(str(base), os.path.dirname(part)))
                _write_wav(media, part, stop=job.stopped, progress=reading, **kw)
            part_complete = True
            if job.stopped.is_set():
                raise _Stopped()
            wav = part
            if keeping:
                for attempt in range(4):
                    try:
                        wav = str(speech_cache.keep(base, skey, part))
                        part = ""
                        break
                    except OSError as ex:       # e.g. [WinError 5]: another window has the file open
                        if attempt == 3:
                            print("[Coworker] transcription: could not keep the sound ({:s}); using the read as it is".format(
                                str(ex)))
                        else:
                            time.sleep(0.5)
                if not part:
                    speech_cache.cleanup(base, protect=wav)
        if job.stopped.is_set():
            raise _Stopped()
        if p["route"] == "remote":
            _note(job, "Sending the audio to the Remote provider")
            resp = whisper_manager.transcribe_remote(wav, settings["remote_url"], settings["remote_key"], p["model"],
                                                     p["language"], prompt)
            doc = transcripts.from_openai(resp, media, key, size, p["model"], language=p["language"])
            if read_rng is not None:
                transcripts.shift_words(doc, lo)
        else:
            with _start_lock:
                if job.stopped.is_set():
                    raise _Stopped()
                problem = whisper_manager.start_server(p["model"], p["build"], int(settings["port"]))
            if problem:
                raise RuntimeError(problem)
            stops = whisper_manager.stop_count()
            if not whisper_manager.is_ready():
                _note(job, whisper_manager.get_state().status_text or "Starting whisper-server")
                _wait_for_server(job)
            label = whisper_manager.BUILD_LABELS.get(p["build"], p["build"])
            _note(job, "Transcribing with {:s} ({:s})".format(p["model"], label))
            head = "part {:d} of {:d}".format(index + 1, count) if count > 1 else ""

            def progress(n: int, m: int, where: str) -> None:
                touch()
                if m > 1 or count > 1:
                    text = ", ".join(x for x in (head, where) if x)
                    short = ", ".join(x for x in (head, "piece {:d} of {:d}".format(n, m) if m > 1 else "") if x)
                    _note(job, "Transcribing {:s} with {:s} ({:s})".format(text, p["model"], label),
                          (before + this_w * (n - 1) / float(m)) / whole_w, short)

            info = whisper_manager.build_info(p["build"])
            extra = {} if read_rng is None else {"offset": lo, "of_total": duration}
            doc = transcribe_pieces(wav, key, size, p, prompt, media=media, progress=progress, stop=job.stopped,
                                    build_label=label, version=str(info.get("tag", "")), store=store, **extra)
        if job.stopped.is_set():
            raise _Stopped()
        if span is not None:
            doc.setdefault("media", {})["duration_s"] = round(float(duration), 3)
        part_doc = doc                  # what this read made: each copy takes it, never the other copy's result
        _best, best = _cached(key, p, blend_path, span)
        lang = p["language"] if p["language"] != "auto" else ((best or {}).get("language") or doc.get("language") or "auto")

        def store_copy(folder_blend: str) -> tuple[Path, dict[str, Any]]:
            # Each copy (next to the .blend, in the add-on's cache folder) takes the part from its own content:
            # a fuller copy is never written over by a thinner one, and a whole transcript stays whole (#739).
            target, own = _own_copy(key, p, lang, folder_blend)
            if span is None:
                new = transcripts.replace_whole(own, dict(part_doc)) if own is not None else dict(part_doc)
            else:
                new = transcripts.merge(own, part_doc, span, read_rng)
            transcripts.write(target, new)
            return target, new

        path, doc = store_copy(blend_path)
        if blend_path:
            # #541: a copy in the add-on's cache folder too, so the transcript is still found
            # (by the media file's key) after the .blend moves to another folder.
            try:
                store_copy("")
            except (OSError, ValueError):
                pass
        job.doc, job.path = doc, str(path)
        done = True
    except Exception as ex:  # pylint: disable=broad-exception-caught
        job.error = str(ex) or type(ex).__name__
        # #499: the server was stopped while this job used it (Stop in the Speech tab): say so
        # plainly, not with the socket's or the start's own error.
        if isinstance(ex, whisper_manager.Stopped) or (stops is not None and whisper_manager.stop_count() != stops):
            job.error = whisper_manager.STOPPED
        # #516 / #522: stop_jobs stopped this very job (nobody waits for it any more).
        if job.stopped.is_set():
            job.error = STOPPED
    finally:
        stopped = job.stopped.is_set() or job.error in (STOPPED, whisper_manager.STOPPED)
        try:
            if base is not None:
                if marker is not None:
                    try:
                        os.remove(marker)
                    except OSError:
                        pass
                busy = bool(skey) and speech_cache.others_using(base, skey, tag)
                keep_it = not done and not stopped and not busy
                if part and os.path.isfile(part):
                    if part_complete and not done and not stopped and keeping:
                        try:
                            speech_cache.keep(base, skey, part)         # a finished read is never thrown away
                            wav, part = str(speech_cache.wav_path(base, skey)), ""
                        except OSError:
                            part = ""                                   # left where it is: still the user's read
                    else:
                        os.remove(part)
                if wav and os.path.isfile(wav):
                    if busy:
                        pass                                            # another job (or window) still uses it
                    elif done or stopped or not keeping:
                        speech_cache.drop(base, skey, store)
                    if not keeping:
                        try:
                            os.remove(wav)
                        except OSError:
                            pass
                elif (done or stopped) and store is not None and not busy:
                    store.clear()
                if keep_it:
                    pieces = store.count() if store is not None else 0
                    sound = bool(wav) and keeping and os.path.isfile(wav) and wav == str(speech_cache.wav_path(base, skey))
                    job.kept = _kept_text(base, pieces, sound)
                elif done and store is not None and not busy:
                    store.clear()
                speech_cache.cleanup(base, protect=wav if job.kept and wav else None)
        except Exception:  # pylint: disable=broad-exception-caught
            pass
    return done


def failure_message(name: str, error: str, kept: str = "") -> str:
    """What the artist reads when a transcription failed (#693): what went wrong and what to do first, the
    detail (the newest lines of a log) last.  *error*: the cause; *kept*: what the failed try left for the
    next one (:func:`_kept_text`)."""
    lines = [ln.strip() for ln in str(error or "").strip().splitlines() if ln.strip()]
    head = (lines[0] if lines else "no result").rstrip(".:")
    low = head.lower()
    died = "whisper-server" not in low and any(k in low for k in _CONNECTION_LOST)
    if died:
        head = "The speech server stopped answering ({:s})".format(head)       # a socket's own words alone say little
        todo = "Try again: the speech server is started again by itself."
    elif "still loading the speech model" in low:
        todo = ("The speech model did not finish loading in {:d} minutes: the disk or the graphics card may be busy; "
                "try again.".format(int(whisper_manager.READY_HARD_CAP // 60)))
    elif "whisper-server" in low or "speech server" in low or "speech model" in low:
        todo = ("Check that the speech model and server are downloaded (Preferences > Add-ons > Coworker > Speech), "
                "then try again.")
    elif "could not read the sound" in low or "has no sound" in low:
        todo = "Check that the file has an audio track, or use a WAV, FLAC or MP3 of it."
    elif "could not write the sound" in low:
        todo = "Make room on that drive, then try again."
    else:
        todo = "Try again."
    if kept:
        todo += " Nothing is lost: {:s}. The next try carries on from there.".format(kept)
    detail = " Detail: " + " | ".join(lines[1:][-5:]) if len(lines) > 1 else ""
    return "Transcribing '{:s}' failed: {:s}. What to do: {:s}{:s}".format(name, head, todo, detail)


_CONNECTION_LOST = ("10053", "10054", "10060", "10061", "urlopen error", "forcibly closed", "connection reset",
                    "connection refused", "connection aborted", "remote end closed", "remotedisconnected", "the piece was sent")


def _prefs() -> Any:
    try:
        import bpy  # pylint: disable=import-error,import-outside-toplevel
        addon = bpy.context.preferences.addons.get(__package__)
        return addon.preferences if addon is not None else None
    except Exception:  # pylint: disable=broad-exception-caught
        return None


WHOLE = "whole"             # transcribe_strip(spans=WHOLE): the whole file, whatever the strip shows
_DURATIONS: dict[tuple[str, int, int], float] = {}


def media_duration(media: str) -> float:
    """The seconds the sound of *media* lasts (Blender's ``aud`` opens it: a header read), 0.0 when not known."""
    try:
        st = os.stat(media)
        ident = (media, st.st_size, st.st_mtime_ns)
    except OSError:
        return 0.0
    if ident not in _DURATIONS:
        try:
            import aud  # pylint: disable=import-error,import-outside-toplevel
            src = aud.Sound.file(media)
            rate = float(src.specs[0])
            seconds = int(getattr(src, "length", 0) or 0) / rate if rate > 0 else 0.0
        except Exception:  # pylint: disable=broad-exception-caught
            return 0.0
        if len(_DURATIONS) > 64:
            _DURATIONS.clear()
        _DURATIONS[ident] = seconds
    return _DURATIONS[ident]


def strip_window(scene: Any, strip: Any, duration: float,
                 margin: float | None = None, frame_range: tuple[int, int] | None = None) -> tuple[float, float] | None:
    """The seconds of its file a strip shows, with *margin* each side, clamped to the file (#739); ``None``
    when that can't be told, so the whole file is asked for: the length of the file is not known, or the strip is
    retimed or sped up, or a movie at another frame rate than the scene (the mapping
    :func:`transcripts.strip_words` uses holds for none of them).  The mapping from
    frames to file seconds is :func:`transcripts.strip_span`'s, the captions' own (a sound strip's offset counts).
    *frame_range* (#750): ``(first, end)`` timeline frames, Scene Frame Range: only the part the strip shows inside them
    (a strip with no frame inside them is not narrowed: callers leave such strips out)."""
    if duration <= 0:
        return None
    margin = transcripts.WINDOW_MARGIN_S if margin is None else margin
    try:
        keys = getattr(strip, "retiming_keys", None)
        if keys is not None and len(keys) > 0:
            return None
        if abs(float(getattr(strip, "speed_factor", 1.0) or 1.0) - 1.0) > 1e-6:
            return None
        timing = strip_timing(scene, strip)
        # Measured in Bforartists 5.2.3 (a 60 fps movie in a 30 fps scene): the movie plays frame for frame, so
        # second t of it is at frame content_start + t * 60, not t * 30: its seconds can't be told from the scene's rate.
        movie_fps = float(getattr(strip, "fps", 0.0) or 0.0) if str(getattr(strip, "type", "")) == "MOVIE" else 0.0
        if movie_fps > 0 and abs(movie_fps - timing["fps"]) > 0.01 * timing["fps"]:
            return None
        offset = float(getattr(strip, "sound_offset", 0.0) or 0.0) if str(getattr(strip, "type", "")) == "SOUND" else 0.0
        left, right = timing["left"], timing["right"]
        if frame_range is not None and max(left, frame_range[0]) < min(right, frame_range[1]):
            left, right = max(left, frame_range[0]), min(right, frame_range[1])
        return transcripts.strip_span(left, right, timing["content_start"], offset, timing["fps"], duration, margin)
    except (TypeError, ValueError, AttributeError):
        return None


def strip_covered(scene: Any, strip: Any, doc: Any, frame_range: tuple[int, int] | None = None) -> bool:
    """*doc* has the words the strip plays (:func:`transcripts.strip_covered`; a window that can't be told counts
    as covered only by a whole transcript).  *frame_range* (#750): only the part inside these frames."""
    if doc is None:
        return False
    if transcripts.doc_spans(doc) is None:
        return True
    duration = transcripts._duration(doc)  # pylint: disable=protected-access
    window = (strip_window(scene, strip, duration, 0.0) if frame_range is None
              else strip_window(scene, strip, duration, 0.0, frame_range))
    return window is not None and transcripts.covers(doc, window[0], window[1])


def _covers_need(job: "_Job", need: Any) -> bool:
    """The running *job* reads all of *need* (#739): it reads the whole file, or its real spans hold it (they are
    what it works out when it starts, so a job that found less to do no longer takes a caller for a part it
    does not read)."""
    if job.whole:
        return True
    if need is None or job.spans is None:
        return False
    eps = 0.05
    return all(any(s <= a + eps and b <= e + eps for s, e in job.spans) for a, b in need)


def _has(doc: Any, need: Any) -> bool:
    """*doc* has all of *need* (``None``: the whole file)."""
    if doc is None:
        return False
    if need is None:
        return transcripts.doc_spans(doc) is None
    return all(transcripts.covers(doc, a, b) for a, b in need)


def transcribe_strip(strip: str, language: str = "", limit: int = DEFAULT_LIMIT, offset: int = 0,
                     prompt: str = "", model: str = "",
                     owner: str = "", spans: Any = None) -> dict[str, Any] | Callable[[], dict[str, Any] | None]:
    """The tool (main thread): a result dict, or a checker while the transcription runs.

    *owner*: who waits for it (:func:`chat_owner`, :data:`CAPTIONS`), so a Stop ends only its
    own callers' transcriptions (#522).

    #739: only the part of the file the strip shows is read and transcribed (with a margin), when that is
    clearly less than the file (:func:`transcripts.plan_spans`).  *spans*: the spans (file seconds) a caller
    needs for several strips at once (Auto Captions), or :data:`WHOLE`; ``None``: this strip's own."""
    import bpy  # pylint: disable=import-error,import-outside-toplevel
    scene, st, problem = _find_strip(str(strip or "").strip())
    if problem:
        return _error(problem)
    media, problem = strip_media(st)
    if problem:
        return _error(problem)
    timing = strip_timing(scene, st)
    try:
        key, size = transcripts.media_key(media)
    except OSError as ex:
        return _error("Could not read {:s}: {:s}".format(media, str(ex)))
    settings = settings_from_prefs(_prefs())
    p = plan(settings, model=str(model or ""), language=str(language or ""))
    blend_path = str(bpy.data.filepath or "")
    t0 = time.monotonic()
    duration = media_duration(media)
    if isinstance(spans, str) or (spans is None and not duration):
        need = None
    elif spans is None:
        window = strip_window(scene, st, duration)
        need = [window] if window is not None else None
    else:
        need = transcripts.merge_spans([(float(a), float(b)) for a, b in spans]) or None
    found, doc = _cached(key, p, blend_path, need)
    todo = transcripts.plan_spans(doc, need, duration)
    if doc is not None and todo is not None and not todo:
        return shape_result(doc, timing, st.name, limit, offset, cached=True, path=str(found),
                            seconds=time.monotonic() - t0)
    problem = setup_problem(p, settings)
    if problem:
        return _error(problem)
    words_prompt = str(prompt or settings.get("prompt") or "")
    base_key = (key, p["cache_model"], p["language"])

    def attach() -> tuple["_Job", tuple, "_Waiter"]:
        """The job this call waits for: the running one when it reads all of *need*, else a new one that runs
        after it (one read of a file at a time)."""
        with _jobs_lock:
            live = [(k, j) for k, j in _jobs.items() if k[:3] == base_key and not j.done.is_set()]
            job, after, job_key = None, None, base_key
            if live:
                if _covers_need(live[-1][1], need):
                    job, job_key = live[-1][1], live[-1][0]
                else:
                    after = live[-1][1]
                    job_key = base_key + (next(_serial),)
            if job is None:
                job = _Job()
                job.local = p["route"] != "remote"      # known before its thread runs: stop_jobs reads it
                job.spans = None if todo is None else list(todo) or None
                job.whole = todo is None
                _jobs[job_key] = job
                threading.Thread(target=_work, args=(job, media, key, size, p, settings, blend_path, words_prompt,
                                                     need, duration, after),
                                 daemon=True, name="bfacw-transcribe").start()
            # A second call for the same file (another chat, Auto Captions) waits for the same job.
            waiter = _Waiter(owner)
            job.waiters.append(waiter)
        return job, job_key, waiter

    cur: dict[str, Any] = {}
    cur["job"], cur["key"], cur["waiter"] = attach()
    cur["tries"] = 0
    name = st.name

    def check_is_finished() -> dict[str, Any] | None:
        job, waiter = cur["job"], cur["waiter"]
        if waiter.stopped:
            # #522: this caller's Stop (its chat's, or Auto Captions' Esc): answer now.  The job
            # ended with it, or goes on for another caller still waiting for the same file.
            return {"status": "cancelled", "strip": name, "message": whisper_manager.STOPPED}
        if not job.done.is_set():
            return None
        with _jobs_lock:
            if _jobs.get(cur["key"]) is job:
                _jobs.pop(cur["key"], None)
        if job.stopped.is_set():
            return {"status": "cancelled", "message": "Transcribing '{:s}': {:s}".format(name, STOPPED)}
        if job.error == whisper_manager.STOPPED:        # Stop pressed: no socket error text (#499)
            return _error(whisper_manager.STOPPED)
        if job.error or job.doc is None:
            return _error(failure_message(name, job.error, job.kept))
        if not _has(job.doc, need) and cur["tries"] < 3:
            # The job found less to do than this caller needs (it worked out its parts when it started): the
            # part of this caller runs next, not answered with no words (#739).
            cur["tries"] += 1
            cur["job"], cur["key"], cur["waiter"] = attach()
            return None
        return shape_result(job.doc, timing, name, limit, offset, cached=job.nothing, path=job.path,
                            seconds=job.seconds, ran=(list(need) if (need and job.runs and None not in job.runs)
                                                      else []), already=job.nothing)

    check_is_finished.job_kind = JOB_KIND  # type: ignore[attr-defined]
    check_is_finished.job_label = "Transcribe {:s}".format(name)  # type: ignore[attr-defined]
    check_is_finished.job_on_finish = None  # type: ignore[attr-defined]
    check_is_finished.waiter = lambda: cur["waiter"]  # type: ignore[attr-defined]     # #770: stop_waiters
    # #540: piece n of m, for its job row, get_job_status and Auto Captions' status line.
    check_is_finished.job_progress = lambda: cur["job"].progress_state()  # type: ignore[attr-defined]
    if bpy.app.background:
        deadline = time.monotonic() + 3600.0
        while time.monotonic() < deadline:
            result = check_is_finished()
            if result is not None:
                return result
            cur["job"].done.wait(timeout=0.5)
        return _error("Transcribing '{:s}' took longer than an hour.".format(name))
    return check_is_finished


def _matches(owner: str, which: str | None) -> bool:
    if which is None:
        return True
    if which == ANY_CHAT:
        return owner.startswith("chat:")
    return owner == which


def stop_jobs(owner: str | None = None) -> int:
    """Stop the transcriptions still running for *owner* (#516, #522); how many it touched.

    *owner*: :func:`chat_owner` (Stop in that chat), :data:`ANY_CHAT` (Stop All Chats),
    :data:`CAPTIONS` (Auto Captions' Esc) or ``None`` (every one).  Its callers answer
    ``cancelled`` ("Transcription stopped.") at once.  A job nobody else waits for ends too: it
    writes no transcript and its WAV goes, and the next call starts afresh.  One another caller
    still waits for (the same file) goes on for that caller.

    whisper-server can't drop a request it is working on, so this window's server is stopped
    when a stopped job ran on it -- also one kept running from before (the next transcription
    starts it again) -- but never while another job still needs it: then the stopped job's
    request runs out on the server, its result is thrown away and nothing is saved.

    Locks: ``_jobs_lock`` is let go before ``_start_lock`` (then whisper_manager's) is taken."""
    return _stop(lambda w: _matches(w.owner, owner), owner is None)[0]


def stop_waiters(checkers: Any) -> tuple[int, int]:
    """Stop only the callers behind *checkers* (what :func:`transcribe_strip` returned for a waiting tool, #770): Esc in
    one of several tools that wait for transcriptions ends that tool's waiting and nothing else.  A job another caller
    still waits for goes on for that caller; one nobody waits for ends as in :func:`stop_jobs`.  Returns ``(jobs this
    touched, of those the ones that ended)``."""
    mine = {id(getattr(c, "waiter", lambda: None)()) for c in checkers}
    mine.discard(id(None))
    return _stop(lambda w: id(w) in mine, False)


def _stop(pick: Callable[["_Waiter"], bool], everything: bool) -> tuple[int, int]:
    """The core of the stops: the waiters *pick* chooses answer ``cancelled``; jobs with no waiter left end.  *everything*:
    touch every job even with none picked (``stop_jobs(None)``).  ``(touched, ended)``."""
    with _jobs_lock:
        touched: list[_Job] = []
        ended: list[_Job] = []
        for key, job in list(_jobs.items()):
            if job.done.is_set() or job.stopped.is_set():
                continue
            mine = [w for w in job.waiters if not w.stopped and pick(w)]
            if not mine and not everything:
                continue
            for w in mine:
                w.stopped = True
            touched.append(job)
            if all(w.stopped for w in job.waiters):
                ended.append(job)
                del _jobs[key]      # the next call starts afresh, not on the stopped job
        # Another job that still needs the server: one still in _jobs, not over, on whisper-server.
        needed = any(j.local and not j.done.is_set() and not j.stopped.is_set()
                     for j in _jobs.values())
    if ended:
        with _start_lock:
            for job in ended:
                job.stopped.set()
            if any(job.local for job in ended) and not needed:
                whisper_manager.stop_server()
    return len(touched), len(ended)


def stop_chat_jobs(tag: str | None = None) -> int:
    """Stop in a chat (*tag*, "" = the default chat) or, with ``None``, Stop All Chats (#522):
    the transcriptions that chat's (every chat's) turns started; Auto Captions' carry on."""
    return stop_jobs(ANY_CHAT if tag is None else chat_owner(tag))


def was_stopped(result: Any) -> bool:
    """A transcription's answer says it was stopped (a Stop, or whisper-server stopped under it)."""
    return isinstance(result, dict) and (result.get("status") == "cancelled"
                                         or result.get("message") == whisper_manager.STOPPED)
