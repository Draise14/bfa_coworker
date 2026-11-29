# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
One progress line for the wands (#694: "a watcher cannot tell that it is working").

A wand that takes more than a second or two (Find Highlights, Make Chapters, Follow Subject, Speed Up, Translate
Captions) shows **the same line** in the status bar and in its own panel or dialog::

    Find Highlights: reading part 2 of 4, 14 s. Stop: Highlights panel.

* the line always carries a number that moves: the count the tool knows ("part 2 of 4", "piece 120 of 469") and the
  seconds since the step began (a request that is out, or the piece the loop is on);
* when the job is over, :meth:`WandProgress.finish` gives the plain done line **once** (a second call gives ``""``),
  puts it in the status bar for a few seconds, and then the status bar is cleared;
* :meth:`WandProgress.reset` forgets the job without a done line (a file was loaded, the add-on is going).

The line is made from plain strings and a clock, so a worker thread may call :meth:`step` (no ``bpy`` is touched there);
only :meth:`refresh`, :meth:`finish` and :meth:`reset` write to the status bar, and they run on the main thread.  The
status-bar writer (:class:`StatusBar`) is the only part that needs ``bpy``; it is imported when it writes, so this
module loads (and is tested) without Blender.
"""

from __future__ import annotations

__all__ = (
    "HOLD_DONE_S",
    "StatusBar",
    "WandProgress",
    "elapsed_text",
    "video_panel_lines",
)

import threading
import time
import weakref
from collections.abc import Callable
from typing import Any

HOLD_DONE_S = 8.0            # how long the done line stays in the status bar


def elapsed_text(seconds: float) -> str:
    """``14 s``, ``2 min 05 s``."""
    whole = max(0, int(seconds))
    if whole < 100:
        return "{:d} s".format(whole)
    return "{:d} min {:02d} s".format(whole // 60, whole % 60)


def _lower_first(text: str) -> str:
    """A step starts a sentence after the tool's name: "Reading part 2" -> "reading part 2" (not for an
    all-capitals word such as "SRT")."""
    first = text.split(" ", 1)[0]
    if len(first) > 1 and first.isupper():
        return text
    return text[:1].lower() + text[1:]


_HOLD: dict[str, Any] = {"text": None, "until": 0.0}


def _expire() -> float | None:
    """The persistent timer that clears the done line (only if it is still the one that was put there)."""
    try:
        import bpy  # pylint: disable=import-error,import-outside-toplevel
    except ImportError:
        return None
    left = _HOLD["until"] - time.monotonic()
    if _HOLD["text"] is None:
        return None
    if left > 0:
        return min(left, 1.0)
    if StatusBar.shown == _HOLD["text"]:
        StatusBar().clear()
    _HOLD.update(text=None)
    return None


class StatusBar:
    """The window's status bar (Blender and Bforartists): the same text in every window of this session."""

    shown: str | None = None           # what this class put there last (a class attribute: one status bar)

    def _windows(self) -> list:
        try:
            import bpy  # pylint: disable=import-error,import-outside-toplevel
            wm = bpy.context.window_manager
            return list(wm.windows) if wm else []
        except (ImportError, AttributeError, RuntimeError):
            return []

    def _set(self, text: str | None) -> None:
        for win in self._windows():
            try:
                win.workspace.status_text_set(text)
            except (AttributeError, RuntimeError):
                pass
            try:                        # the Video panel and the Highlights panel show the same line: draw them again
                for area in win.screen.areas:
                    if area.type == 'SEQUENCE_EDITOR':
                        area.tag_redraw()
            except (AttributeError, RuntimeError):
                pass
        StatusBar.shown = text

    def show(self, text: str) -> None:
        self._set(text)

    def clear(self) -> None:
        self._set(None)

    def show_for(self, text: str, seconds: float = HOLD_DONE_S) -> None:
        """*text* now, and the status bar cleared after *seconds* (a persistent timer: a file load keeps it)."""
        self._set(text)
        _HOLD.update(text=text, until=time.monotonic() + seconds)
        try:
            import bpy  # pylint: disable=import-error,import-outside-toplevel
            if not bpy.app.timers.is_registered(_expire):
                bpy.app.timers.register(_expire, first_interval=1.0, persistent=True)
        except (ImportError, AttributeError, RuntimeError):
            pass

    @staticmethod
    def forget() -> None:
        """The add-on is going: no timer left behind."""
        _HOLD.update(text=None)
        try:
            import bpy  # pylint: disable=import-error,import-outside-toplevel
            if bpy.app.timers.is_registered(_expire):
                bpy.app.timers.unregister(_expire)
        except (ImportError, AttributeError, RuntimeError, ValueError):
            pass


_VIDEO: "weakref.WeakSet[WandProgress]" = weakref.WeakSet()


def video_panel_lines() -> list[str]:
    """The lines of the wands that run now and have no panel of their own: the Sequencer's Video panel (where their
    buttons are) draws them under the buttons."""
    return [p.line() for p in sorted(list(_VIDEO), key=lambda p: p.tool) if p.running and p.line()]


class WandProgress:
    """The progress line of one wand.  *tool*: its name ("Find Highlights"); *hint*: how to stop it ("Stop: Highlights
    panel."), may be empty; *video_panel*: the Sequencer's Video panel draws the line while the job runs (the wand has no
    panel of its own); *clock* and *sink* are for the tests (*sink* has ``show``, ``clear``, ``show_for``)."""

    def __init__(self, tool: str, hint: str = "", clock: Callable[[], float] = time.monotonic,
                 sink: Any = None, video_panel: bool = False) -> None:
        self.tool = tool
        self.hint = hint
        self.clock = clock
        self.sink = sink if sink is not None else StatusBar()
        self._lock = threading.Lock()
        self.running = False
        self._t0 = 0.0
        self._tstep = 0.0
        self._step = ""
        self._seconds = True
        self._pushed: str | None = None
        if video_panel:
            _VIDEO.add(self)

    # -- from any thread: what the tool is doing now ---------------------------------------------------
    def begin(self, step: str = "starting") -> None:
        """A job starts (its first step)."""
        with self._lock:
            now = self.clock()
            self.running = True
            self._t0 = self._tstep = now
            self._step = _lower_first(step)
            self._seconds = True
            self._pushed = None

    def step(self, text: str, seconds: bool = True, since_start: bool = False) -> None:
        """The tool is on a new step ("reading part 2 of 4"); the seconds count from now (a request that is out).
        *seconds*: ``False`` for a step that is a quick loop whose own count moves (it has no use for a clock).
        *since_start*: the seconds are the whole job's (a loop that calls this for every piece)."""
        with self._lock:
            if not self.running:
                return
            self._step = _lower_first(str(text).rstrip(". "))
            self._tstep = self._t0 if since_start else self.clock()
            self._seconds = bool(seconds)

    def elapsed(self) -> float:
        """Seconds since the job began."""
        with self._lock:
            return max(0.0, self.clock() - self._t0) if self.running else 0.0

    def line(self) -> str:
        """The line now (``""`` when no job runs)."""
        with self._lock:
            if not self.running:
                return ""
            text = "{:s}: {:s}".format(self.tool, self._step)
            if self._seconds:
                text += ", " + elapsed_text(self.clock() - self._tstep)
            text += "."
            if self.hint:
                text += " " + self.hint
            return text

    # -- on the main thread: the status bar --------------------------------------------------------------
    def refresh(self) -> str:
        """Put the line in the status bar when it changed (a timer calls this each tick); returns it."""
        text = self.line()
        if text and text != self._pushed:
            self.sink.show(text)
            self._pushed = text
        return text

    def finish(self, text: str) -> str:
        """The job is over: the plain done line ("Find Highlights: found 6 pieces in 1 min 02 s."), once.  The status
        bar shows it for a few seconds.  ``""`` when there is no job (already finished or reset): nothing to say twice.
        *text* may hold ``{elapsed}``."""
        with self._lock:
            if not self.running:
                return ""
            total = elapsed_text(self.clock() - self._t0)
            self.running = False
            self._pushed = None
        done = "{:s}: {:s}".format(self.tool, str(text).replace("{elapsed}", total).rstrip("."))
        done += "."
        self.sink.show_for(done, HOLD_DONE_S)
        return done

    def reset(self) -> None:
        """Forget the job with no done line (a file was loaded, the add-on is going): the status bar is cleared if
        this line was in it."""
        with self._lock:
            was = self.running or self._pushed is not None
            self.running = False
            self._pushed = None
        if was:
            self.sink.clear()
