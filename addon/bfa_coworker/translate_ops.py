# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Translate Captions in batches (#694), the Blender side.

The right-click "Translate Captions (N)..." (``ui_context_menus``' ``bfacw.translate``) hands many captions to
:func:`begin`.  The captions are read on the main thread, a worker thread translates them batch by batch with
``ask_json`` (``translate_batches``: numbered lines in, numbered lines out, checked, one retry a batch; the model is
asked directly, the chat and its history are not involved), and a small modal operator on the main thread
(``bfacw.translate_watch``) shows the progress in the status bar, takes **Esc** (the same as Make Chapters: Esc
is the whole window's while the translation runs), and writes the result.

* **Nothing is written while it runs.**  The finished batches are kept in memory and written **at the end, in one
  undo step** (one Ctrl+Z takes the whole translation back).  **Stop** (Esc) ends the job after the request that is out
  and writes what is finished, also in one undo step; the other captions keep their text.
* A caption whose text the artist changed while it ran is left as they made it.
* Style, timing, position and colour are never touched: only the text is set (``captions_ops.set_caption_text``).
* An External Agent or Harness runs its own model: up to one batch of captions goes through the chat as before; more
  says to switch to Local or Remote (the message of Make Chapters).
"""

from __future__ import annotations

__all__ = (
    "BFACW_OT_translate_watch",
    "begin",
    "classes",
    "finish",
    "stop",
    "reset",
)

import json
import threading
from typing import Any

import bpy  # pylint: disable=import-error
from bpy.types import Operator  # pylint: disable=import-error

from . import ask_json
from . import translate_batches as tb
from .wand_progress import WandProgress

TICK = 0.25
LIST_LIMIT = 200                # captions listed in the console
PROGRESS = WandProgress("Translate Captions", "Esc stops.")


def _idle() -> dict[str, Any]:
    return {"running": False, "stop": None, "thread": None, "box": None, "id": 0, "scene": "", "names": [],
            "originals": [], "language": "", "message": "", "level": "ok"}


JOB: dict[str, Any] = _idle()


def reset() -> None:
    """Forget a job for good (a file was loaded, the add-on is going): its worker is told to stop, its answer dropped."""
    if JOB["stop"] is not None:
        JOB["stop"].set()
    new = _idle()
    new["id"] = int(JOB["id"]) + 1
    JOB.clear()
    JOB.update(new)
    PROGRESS.reset()


def stop() -> bool:
    """Ask the running job to stop after the request that is out; ``False`` when none runs."""
    if JOB["running"] and JOB["stop"] is not None:
        JOB["stop"].set()
        PROGRESS.step("stopping after this request")
        return True
    return False


def _clear_dead_job() -> None:
    thread = JOB["thread"]
    if JOB["running"] and (thread is None or not thread.is_alive()):
        reset()


def _redraw() -> None:
    wm = bpy.context.window_manager
    for win in wm.windows if wm else ():
        for area in win.screen.areas:
            area.tag_redraw()


# -- starting ---------------------------------------------------------------------------------------------

def read_path(path: str) -> tuple[Any, list[str]]:
    """``(scene or None, strip names)`` out of a ``captions:{...}`` path."""
    from . import captions
    data = json.loads(path[len(captions.TRANSLATE_PREFIX):])
    return bpy.data.scenes.get(data.get("scene", "")), [str(n) for n in (data.get("strips") or [])]


def begin(path: str, language: str, source: str = "", asker: Any = None, context: int | None = None) -> tuple[str, str]:
    """Start translating the captions of *path*.  ``(status, text)``: ``("started", "")``; ``("chat", "")`` when this
    engine cannot be asked directly and the job is small (the caller uses the chat); ``("busy" | "error", why)``."""
    _clear_dead_job()
    if JOB["running"]:
        return "busy", "Translate Captions is already running (Esc stops it)"
    scene, names = read_path(path)
    if scene is None or scene.sequence_editor is None:
        return "error", "The scene of these captions is gone: nothing was translated"
    from . import captions_ops
    strips = captions_ops._all(scene.sequence_editor)       # pylint: disable=protected-access
    keep = [(n, str(strips[n].text)) for n in names if n in strips]
    keep = [(n, t) for n, t in keep if t.strip()]
    if not keep:
        return "error", "There are no captions with text to translate"
    if asker is None:
        try:
            asker = ask_json.resolve_asker("Translate Captions")
        except ask_json.Unavailable as ex:
            if ex.kind == "external" and len(keep) <= tb.MAX_LINES:
                return "chat", ""
            return "error", str(ex)
    if context is None:
        from . import scene_reader_ops
        context = scene_reader_ops.context_tokens()
    texts = [t for _n, t in keep]
    try:
        batches = tb.plan(texts, context)                 # a request that cannot fit is refused here, before any is sent
    except tb.TooSmall as ex:
        return "error", str(ex)
    stop_event = threading.Event()
    job_id = int(JOB["id"]) + 1
    box: dict[str, Any] = {}
    JOB.update(running=True, stop=stop_event, id=job_id, scene=scene.name, names=[n for n, _t in keep],
               originals=texts, language=language, box=box, message="", level="ok")
    thread = threading.Thread(target=_work, args=(box, asker, texts, language, source, context, stop_event, job_id),
                              name="bfacw-translate", daemon=True)
    JOB["thread"] = thread
    PROGRESS.hint = "Esc stops."
    PROGRESS.begin("starting")
    PROGRESS.step("batch 1 of {:d}, 0 of {:,d} captions".format(len(batches), len(texts)), since_start=True)
    thread.start()
    return "started", ""


def _work(box: dict[str, Any], asker: Any, texts: list[str], language: str, source: str, context: int | None,
          stop_event: Any, job_id: int) -> None:
    def progress(batch: int, batches: int, done: int, total: int) -> None:
        if JOB["id"] == job_id:           # a worker of a job that was reset must not write into the next one
            PROGRESS.step("batch {:d} of {:d}, {:,d} of {:,d} captions".format(batch, batches, done, total),
                          since_start=True)
    try:
        box["result"] = tb.run(texts, asker, language=language, source=source, context=context,
                               should_stop=stop_event.is_set, progress=progress)
    except Exception as ex:  # pylint: disable=broad-exception-caught
        box["error"] = str(ex) or type(ex).__name__


def start_watching() -> bool:
    """Start the modal watcher (Esc, status bar); a timer takes over when there is no window (a script, the bridge)."""
    try:
        watching = 'RUNNING_MODAL' in bpy.ops.bfacw.translate_watch('INVOKE_DEFAULT')
    except RuntimeError:
        watching = False
    if not watching and not bpy.app.timers.is_registered(_job_tick):
        bpy.app.timers.register(_job_tick, first_interval=TICK, persistent=True)
    return watching


# -- ending -----------------------------------------------------------------------------------------------

def _write(scene: Any, res: dict[str, Any]) -> tuple[int, list[int]]:
    """Set the translations in the caption strips, one undo step.  ``(written, positions not written)`` (a strip that
    is gone, or whose text the artist changed since the job began, is left alone)."""
    from . import captions_ops
    strips = captions_ops._all(scene.sequence_editor)       # pylint: disable=protected-access
    written, skipped = 0, []
    for pos, text in sorted(res["translations"].items()):
        name = JOB["names"][pos]
        strip = strips.get(name)
        if strip is None or str(strip.text) != JOB["originals"][pos]:
            skipped.append(pos)
            continue
        captions_ops.set_caption_text(scene, strip, text)
        written += 1
    if written:
        try:
            bpy.ops.ed.undo_push(message="Translate Captions")
        except RuntimeError:
            pass
    return written, skipped


def _console_list(res: dict[str, Any], skipped: list[int]) -> None:
    left = sorted(set(res["kept"]) | set(skipped))
    if not left:
        return
    print("[Coworker] Translate Captions: {:,d} captions kept their text (number: strip, text):".format(len(left)))
    for pos in left[:LIST_LIMIT]:
        print("  {:d}: {:s} -- {!r}".format(pos + 1, JOB["names"][pos], JOB["originals"][pos][:80]))
    if len(left) > LIST_LIMIT:
        print("  ... and {:,d} more".format(len(left) - LIST_LIMIT))


def finish() -> tuple[set[str], str]:
    """On the main thread, when the worker is over: write what it translated, say what happened.  ``(report level,
    line)``."""
    box = JOB["box"] or {}
    JOB.update(running=False, thread=None)
    scene = bpy.data.scenes.get(JOB["scene"])
    language = JOB["language"]
    if scene is None or scene.sequence_editor is None:
        PROGRESS.finish("the scene is gone: nothing was written")
        line, level = "The scene is gone: nothing was written", "warn"
    elif box.get("error") or "result" not in box:
        why = box.get("error") or "the translation ended without an answer"
        print("[Coworker] Translate Captions failed: " + why)
        PROGRESS.finish("stopped after {elapsed}: nothing was written")
        line, level = "Translate Captions failed: {:s}".format(why), "error"
    else:
        res = box["result"]
        written, skipped = _write(scene, res)
        _console_list(res, skipped)
        line = tb.summary_text(res, language, written)
        if skipped:
            line = line[:-1] + " ({:,d} were edited meanwhile and left as they are).".format(len(skipped))
        level = "ok" if (written and not res["error"]) else "warn"
        if res["error"]:
            level = "error" if not written else "warn"
        PROGRESS.finish("{:s} in {{elapsed}}: {:,d} of {:,d} captions".format(
            "stopped" if res["stopped"] else ("ended early" if res["error"] else "done"), written, res["total"]))
    JOB.update(message=line, level=level)
    _redraw()
    return {"ok": {'INFO'}, "warn": {'WARNING'}}.get(level, {'ERROR'}), line


def _job_tick() -> float | None:
    """The fallback when no modal operator could start: a timer takes the answer."""
    if not JOB["running"]:
        return None
    thread = JOB["thread"]
    if thread is not None and thread.is_alive():
        PROGRESS.refresh()
        return TICK
    level, line = finish()
    print("[Coworker] " + line)
    del level
    return None


class BFACW_OT_translate_watch(Operator):  # type: ignore[misc]
    """Wait for the captions being translated and write them when they are done (Esc stops)"""
    bl_idname = "bfacw.translate_watch"
    bl_label = "Translate Captions"
    bl_options = {'INTERNAL'}

    _timer = None

    def invoke(self, context: Any, _event: Any) -> set[str]:
        if not JOB["running"] or context.window is None:
            return {'CANCELLED'}
        wm = context.window_manager
        self._timer = wm.event_timer_add(TICK, window=context.window)
        wm.modal_handler_add(self)
        return {'RUNNING_MODAL'}

    def _end(self, context: Any) -> None:
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
            self._timer = None

    def modal(self, context: Any, event: Any) -> set[str]:
        if not JOB["running"]:
            self._end(context)
            return {'CANCELLED'}
        if event.type == 'ESC':
            if event.value == 'PRESS':
                stop()
            return {'RUNNING_MODAL'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        thread = JOB["thread"]
        if thread is not None and thread.is_alive():
            PROGRESS.refresh()
            return {'PASS_THROUGH'}
        self._end(context)
        level, line = finish()
        self.report(level, line)
        print("[Coworker] " + line)
        return {'FINISHED'}

    def cancel(self, context: Any) -> None:
        self._end(context)


def classes() -> tuple[type, ...]:
    return (BFACW_OT_translate_watch,)
