# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The sound a transcription read, and the pieces it finished, kept after a failure (#693).

Reading the sound of a 2-hour video can take 23 minutes on a slow disk; the speech server can then
fail, and a retry must not read it again.  So the 16 kHz mono WAV that ``speech._work`` reads goes
to ``<add-on cache>/sound_cache/<key>.16k.wav`` (the add-on's cache folder, the one the speech
server's files are in), and every piece whisper answered goes to ``<key>.<settings>.pieces/``.

* **Key**: sha1 of the media file's absolute path, size and modification time, the range read (the whole file, or a span of it, #739) and the format of the
  WAV.  Another path, another size or another time is another sound.
* **Never a half-written file**: the WAV is written to ``<key>.<job>.part`` and renamed to its final name
  only when the read is complete; a file is reused only when its WAV header agrees with its size
  (:func:`valid_wav`).  A piece's record is written to a temporary name and renamed too.
* **Size and clean-up**: about 115 MB per hour of sound (255 MB for 2 h 13 min).  :func:`cleanup` runs
  after every read and every finished transcription: files not touched for 7 days go, then the oldest
  until all together are under 1 GiB and the disk keeps 2 GiB free (the one just made stays).  A ``.part``
  file nobody wrote to for a day goes too.  A transcription that finishes or is stopped removes its own WAV
  and pieces, unless another job (also in another Blender window) used the sound in the last 10 minutes:
  each job leaves a ``.use`` marker next to the WAV and touches it as it works (:func:`mark_use`).
"""

from __future__ import annotations

__all__ = (
    "FOLDER",
    "MAX_AGE_S",
    "MAX_BYTES",
    "PART_AGE_S",
    "PieceStore",
    "cleanup",
    "drop",
    "MIN_FREE_BYTES",
    "clear",
    "free_bytes",
    "keep",
    "mark_use",
    "others_using",
    "room_for",
    "summary",
    "part_path",
    "reusable",
    "root",
    "sound_key",
    "valid_wav",
    "wav_path",
)

import hashlib
import json
import os
import shutil
import time
import wave
from pathlib import Path
from typing import Any

FOLDER = "sound_cache"
MAX_BYTES = 1024 ** 3
MIN_FREE_BYTES = 2 * 1024 ** 3
USE_FRESH_S = 600.0
MAX_AGE_S = 7 * 24 * 3600.0
PART_AGE_S = 24 * 3600.0
_FORMAT = "16k-mono-s16-whole-v1"


def root(data_dir: str | os.PathLike) -> Path:
    """The cache folder under the add-on's data folder (created)."""
    path = Path(data_dir) / FOLDER
    path.mkdir(parents=True, exist_ok=True)
    return path


def sound_key(media: str, span: "tuple[float, float] | None" = None) -> str:
    """The key of what is read from *media*: its path, size and time, the range read (*span*, seconds in the
    file; ``None`` the whole file, #739) and the format (see the module text).  A kept whole-file sound and a
    kept span never share a name."""
    path = os.path.normcase(os.path.abspath(media))
    try:
        st = os.stat(path)
        size, mtime = st.st_size, st.st_mtime_ns
    except OSError:
        size, mtime = -1, -1
    parts = [path, str(size), str(mtime), _FORMAT]
    if span is not None:
        parts.append("span:{:.3f}-{:.3f}".format(float(span[0]), float(span[1])))
    text = "\0".join(parts)
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()[:20]


def wav_path(base: Path, key: str) -> Path:
    return base / "{:s}.16k.wav".format(key)


def part_path(base: Path, key: str, tag: str) -> Path:
    """Where a read in progress is written (*tag*: one per job, so two jobs never share a file)."""
    return base / "{:s}.{:s}.part".format(key, tag)


def valid_wav(path: str | os.PathLike) -> bool:
    """A finished 16 kHz mono 16-bit WAV: its header says as many frames as the file holds."""
    try:
        size = os.path.getsize(path)
        with wave.open(str(path), "rb") as w:
            ok = (w.getnchannels() == 1 and w.getsampwidth() == 2 and w.getnframes() > 0)
            frames = w.getnframes()
        return bool(ok and size >= 44 + frames * 2 and size - (44 + frames * 2) < 1024)
    except (OSError, EOFError, wave.Error):
        return False


def reusable(base: Path, key: str) -> Path | None:
    """The finished WAV for *key*, when there is one that passes :func:`valid_wav` (else ``None``; a bad one is removed)."""
    path = wav_path(base, key)
    if not path.is_file():
        return None
    if not valid_wav(path):
        try:
            path.unlink()
        except OSError:
            pass
        return None
    try:
        os.utime(path, None)            # used now: the age rule counts from the last use
    except OSError:
        pass
    return path


def keep(base: Path, key: str, part: str | os.PathLike) -> Path:
    """Rename the finished read *part* to its final name (atomic: no reader sees half of it)."""
    final = wav_path(base, key)
    os.replace(part, final)
    return final


def drop(base: Path, key: str, store: "PieceStore | None" = None) -> None:
    """Remove the WAV for *key* and the pieces of *store*."""
    try:
        wav_path(base, key).unlink()
    except OSError:
        pass
    if store is not None:
        store.clear()


def free_bytes(base: Path) -> int:
    try:
        return int(shutil.disk_usage(str(base)).free)
    except OSError:
        return 1 << 62


def mark_use(base: Path, key: str, tag: str) -> Path:
    """The marker of one job using the sound *key* (*tag*: its process and job); touch it to say "still here"."""
    path = base / "{:s}.{:s}.use".format(key, tag)
    try:
        path.write_text("", encoding="utf-8")
    except OSError:
        pass
    return path


def others_using(base: Path, key: str, tag: str, now: float | None = None, within: float = USE_FRESH_S) -> bool:
    """Another job (maybe in another Blender window) touched its marker for *key* within *within* seconds."""
    now = time.time() if now is None else now
    me = "{:s}.{:s}.use".format(key, tag)
    try:
        for p in base.glob(key + ".*.use"):
            if p.name != me and now - p.stat().st_mtime < within:
                return True
    except OSError:
        pass
    return False


def room_for(base: Path, need: int, protect: str | os.PathLike | None = None) -> bool:
    """Is there room for *need* bytes and still :data:`MIN_FREE_BYTES` free?  Old kept files are removed
    (oldest first, never *protect*) to make room; ``False`` when that is not enough."""
    if free_bytes(base) - need >= MIN_FREE_BYTES:
        return True
    cleanup(base, protect=protect, min_free=MIN_FREE_BYTES + need)
    return free_bytes(base) - need >= MIN_FREE_BYTES


def summary(base: Path) -> tuple[int, int]:
    """``(files and folders, bytes)`` kept."""
    rows = _entries(base) if base.is_dir() else []
    return len(rows), sum(r[1] for r in rows)


def clear(base: Path) -> int:
    """Remove everything kept except what a running job used in the last minutes; how many entries went."""
    n = 0
    now = time.time()
    for newest, _size, p in _entries(base):
        # "<media key>.<sound key>" is the first two parts of every name
        key = ".".join(p.name.split(".")[:2])
        if p.suffix == ".use" and now - newest < USE_FRESH_S:
            continue
        if any(now - q.stat().st_mtime < USE_FRESH_S for q in base.glob(key + ".*.use") if q != p):
            continue
        _remove(p)
        n += 1
    return n


def _entries(base: Path) -> list[tuple[float, int, Path]]:
    out = []
    try:
        names = list(base.iterdir())
    except OSError:
        return out
    for p in names:
        try:
            if p.is_dir():
                size = sum(f.stat().st_size for f in p.iterdir() if f.is_file())
                newest = max([f.stat().st_mtime for f in p.iterdir() if f.is_file()] or [p.stat().st_mtime])
            else:
                st = p.stat()
                size, newest = st.st_size, st.st_mtime
        except OSError:
            continue
        out.append((newest, size, p))
    return out


def _remove(p: Path) -> None:
    try:
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink()
    except OSError:
        pass


def cleanup(base: Path, protect: str | os.PathLike | None = None, now: float | None = None,
            max_bytes: int = MAX_BYTES, max_age: float = MAX_AGE_S, min_free: int | None = None) -> list[str]:
    """Apply the age and size rules; the names removed.  *protect*: a file (and the pieces of its key)
    that stays whatever the rules say."""
    now = time.time() if now is None else now
    min_free = MIN_FREE_BYTES if min_free is None else min_free
    name = Path(protect).name if protect else ""
    stem = name[:-len(".16k.wav")] if name.endswith(".16k.wav") else name.split(".")[0]
    removed: list[str] = []
    rows = _entries(base)
    keep_rows = []
    for newest, size, p in rows:
        limit = PART_AGE_S if p.suffix in (".part", ".use") else max_age
        if now - newest > limit and not (stem and p.name.startswith(stem + ".")):
            _remove(p)
            removed.append(p.name)
        else:
            keep_rows.append((newest, size, p))
    total = sum(r[1] for r in keep_rows)
    for newest, size, p in sorted(keep_rows):
        if total <= max_bytes:
            break
        if stem and p.name.startswith(stem + "."):
            continue
        _remove(p)
        removed.append(p.name)
        total -= size
    if min_free:
        for newest, size, p in sorted(r for r in keep_rows if r[2].exists()):
            if free_bytes(base) >= min_free:
                break
            if stem and p.name.startswith(stem + "."):
                continue
            _remove(p)
            removed.append(p.name)
    return removed


class PieceStore:
    """The transcribed pieces of one sound under one set of settings, one JSON record each.

    *settings*: whatever changes an answer (model, language, prompt, pieces scheme): another set is another
    folder.  A record is used only when its piece (number and span) is the one asked for."""

    def __init__(self, base: Path, key: str, settings: str) -> None:
        tag = hashlib.sha1(settings.encode("utf-8", "replace")).hexdigest()[:10]
        self.dir = base / "{:s}.{:s}.pieces".format(key, tag)

    def _file(self, n: int) -> Path:
        return self.dir / "p{:05d}.json".format(int(n))

    def get(self, n: int, a: float, b: float) -> dict[str, Any] | None:
        try:
            with open(self._file(n), encoding="utf-8") as fh:
                rec = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(rec, dict) or int(rec.get("n", -1)) != int(n) or "sa" not in rec:
            return None
        try:
            if abs(float(rec["a"]) - a) > 1e-3 or abs(float(rec["b"]) - b) > 1e-3:
                return None
        except (KeyError, TypeError, ValueError):
            return None
        if not rec.get("why") and not isinstance(rec.get("vj"), dict):
            return None
        return rec

    def put(self, n: int, a: float, b: float, sa: float, length: float | None, vj: dict[str, Any] | None,
            why: str, retried: bool) -> None:
        """Write the record of piece *n* (never half-written: a temporary name, then a rename); a disk
        error only means the piece isn't kept."""
        rec = {"n": int(n), "a": float(a), "b": float(b), "sa": float(sa), "length": length,
               "vj": None if why else vj, "why": why, "retried": bool(retried)}
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self._file(n).with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(rec, fh)
            os.replace(tmp, self._file(n))
        except (OSError, TypeError, ValueError):
            pass

    def count(self) -> int:
        try:
            return len([p for p in self.dir.iterdir() if p.suffix == ".json"])
        except OSError:
            return 0

    def clear(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)
