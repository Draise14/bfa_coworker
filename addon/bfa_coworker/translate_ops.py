# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Translate Captions in batches (#694), the Blender side.

The right-click "Translate Captions (N)..." (``ui_context_menus``' ``bfacw.translate``) hands many captions to
:func:`begin`.  The captions are read on the main thread, a worker thread translates them batch by batch with
``ask_json`` (``translate_batches``: numbered lines in, numbered lines out, checked; a line that fails is asked again, twice at most; the model is
asked directly, the chat and its history are not involved), and a **timer** on the main thread (no modal operator:
nothing takes Esc, Blender's autosave and the other tools keep working) shows the progress in the status bar and the
Video panel and then writes the result.

* **Nothing is written while it asks.**  The finished batches are kept in memory and written **at the end, in small
  chunks from the timer** (the status line counts "writing 1,200 of 3,316"), and the one undo step is pushed after the last
  chunk, so one Ctrl+Z takes the whole translation back.  Word-by-word captions rebuild their word strips for each
  caption; that pass is made with one map of the strips for the whole write (``captions_ops.word_map``).
* **Stop** ("Stop Translating Captions" in the captions right-click menu, ``bfacw.translate_stop``) ends the job before the
  next request (a request already out is waited for, a retry is not sent) and writes what is finished, in the same one undo step; the other captions keep their text.
* A caption whose text the artist changed, renamed or removed while it ran is left alone.
* Style, timing, position and colour are never touched: only the text is set (``captions_ops.set_caption_text``).
* An External Agent or Harness runs its own model: up to one batch of captions goes through the chat as before; more
  says so.
"""

from __future__ import annotations

__all__ = (
    "BFACW_OT_translate_stop",
    "begin",
    "classes",
    "finish",
    "running",
    "stop",
    "reset",
)

import json
import threading
import time
from typing import Any

import bpy  # pylint: disable=import-error
from bpy.types import Operator  # pylint: disable=import-error

from . import ask_json
from . import helper_llm
from . import translate_batches as tb
from .wand.spec import agent_line
from .wand_progress import WandProgress

TICK = 0.25
LIST_LIMIT = 200                # captions listed in the console
WRITE_CHUNK_S = 0.15           # how long one chunk of the write holds the window
HINT = "Stop: right-click a caption."
PROGRESS = WandProgress("Translate Captions", HINT, video_panel=True)


def _idle() -> dict[str, Any]:
    return {"running": False, "stop": None, "thread": None, "box": None, "id": 0, "scene": "", "names": [],
            "originals": [], "language": "", "message": "", "level": "ok", "phase": "", "write": None}


JOB: dict[str, Any] = _idle()


def reset() -> None:
    """Forget a job for good (a file was loaded, the add-on is going): its worker is told to stop, its answer dropped."""
    if JOB["stop"] is not None:
        JOB["stop"].set()
    new = _idle()
    new["id"] = int(JOB["id"]) + 1
    JOB.clear()
    JOB.update(new)
    _drop_undo_handlers()
    PROGRESS.reset()


def running() -> bool:
    return bool(JOB["running"])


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
        return "busy", "Translate Captions is already running (right-click a caption to stop it)"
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
            if ex.kind == "external":
                return "error", ("With an External Agent, Translate Captions goes through the chat, {:d} captions at a "
                                 "time: select {:d} or fewer, or switch Coworker to Local LLM or Remote API to translate "
                                 "all {:,d}.".format(tb.MAX_LINES, tb.MAX_LINES, len(keep)))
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
    JOB["phase"] = "asking"
    PROGRESS.hint = HINT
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
    def starting(text: str) -> None:
        if JOB["id"] == job_id:
            PROGRESS.step(text)
    helper_llm.bind_job(stop_event.is_set, starting)      # #757: Stop ends the start of the helper model; its line is shown
    try:
        box["result"] = tb.run(texts, asker, language=language, source=source, context=context,
                               should_stop=stop_event.is_set, progress=progress)
    except Exception as ex:  # pylint: disable=broad-exception-caught
        box["error"] = str(ex) or type(ex).__name__


def start_watching() -> bool:
    """Start the timer that shows the progress and writes the result (persistent: a file load does not drop it)."""
    if not bpy.app.timers.is_registered(_job_tick):
        bpy.app.timers.register(_job_tick, first_interval=TICK, persistent=True)
    return True


# -- ending -----------------------------------------------------------------------------------------------

# An undo or a redo while the result is being written rolls the scene to another state (there is no undo step of ours
# yet), so the write starts again from the first caption on the next tick.  While the model is asked nothing is written
# and an undo has nothing of ours to undo: no handler then.
def _on_undo_redo(*_args: Any) -> None:
    w = JOB.get("write")
    if JOB["running"] and JOB["phase"] == "writing" and w is not None:
        w["restart"] = True


def _persistent(fn: Any) -> Any:
    return getattr(getattr(getattr(bpy, "app", None), "handlers", None), "persistent", lambda f: f)(fn)


_on_undo_redo = _persistent(_on_undo_redo)         # a file load (a new session of handlers) must not drop it silently


def _add_undo_handlers() -> None:
    handlers = getattr(bpy.app, "handlers", None)
    for name in ("undo_post", "redo_post"):
        lst = getattr(handlers, name, None)
        if lst is not None and _on_undo_redo not in lst:
            lst.append(_on_undo_redo)


def _drop_undo_handlers() -> None:
    handlers = getattr(bpy.app, "handlers", None)
    for name in ("undo_post", "redo_post"):
        lst = getattr(handlers, name, None)
        while lst is not None and _on_undo_redo in lst:
            lst.remove(_on_undo_redo)


def _same_text(a: str, b: str) -> bool:
    """Whether the strip's text *a* is the translation *b* (the layout puts line breaks in and may change the case)."""
    return " ".join(str(a).split()).casefold() == " ".join(str(b).split()).casefold()


def _prepare_write() -> None:
    res = (JOB["box"] or {}).get("result") or {}
    JOB["phase"] = "writing"
    PROGRESS.hint = ""                     # Stop does nothing any more while the write goes on: the line does not offer it (#724)
    JOB["write"] = {"items": sorted(res.get("translations", {}).items()), "i": 0, "written": 0, "skipped": [],
                    "names": None, "res": res, "restart": False, "fallback": 0, "fallback_words": 0}
    _add_undo_handlers()


def _write_some(budget_s: float | None = None) -> bool:
    """Set the next translations in the caption strips (for *budget_s* seconds, or all).  ``True`` when all are done.
    The strips are looked up by name each time (a strip that is gone, or whose text the artist changed since the job
    began, is left alone), so an undo or an edit between two chunks cannot leave a stale pointer."""
    from . import captions_ops
    w = JOB["write"]
    if w.get("restart"):                   # an undo or a redo came in: what was written may be gone; look at every caption again
        w.update(i=0, written=0, skipped=[], names=None, restart=False, fallback=0, fallback_words=0)
        PROGRESS.step("an undo came in, writing again: 0 of {:,d}".format(len(w["items"])), since_start=True)
        return False
    scene = bpy.data.scenes.get(JOB["scene"])
    if scene is None or scene.sequence_editor is None:
        w["i"] = len(w["items"])
        return True
    if w["names"] is None:
        w["names"] = captions_ops.word_map(scene)
    strips = captions_ops._all(scene.sequence_editor)       # pylint: disable=protected-access
    t0 = time.monotonic()
    items = w["items"]
    while w["i"] < len(items):
        pos, text = items[w["i"]]
        w["i"] += 1
        strip = strips.get(JOB["names"][pos])
        if strip is not None and str(strip.text) != JOB["originals"][pos] and _same_text(strip.text, text):
            w["written"] += 1               # already the translation (it survived an undo)
            continue
        if strip is None or str(strip.text) != JOB["originals"][pos]:
            w["skipped"].append(pos)         # gone, renamed, or some other text: the artist's (or an undo's) own
            continue
        if captions_ops.set_caption_text(scene, strip, text, w["names"]):
            w["fallback"] = w.get("fallback", 0) + 1       # #717: drawn in Blender's fallback font, the style's lacks its characters
            if captions_ops.cap.tag_words(captions_ops.tag_of(strip) or {})[0] != "none":
                w["fallback_words"] = w.get("fallback_words", 0) + 1       # a Word-by-word caption: no word highlight on it
        w["written"] += 1
        if budget_s is not None and time.monotonic() - t0 > budget_s:
            break
    if not w.get("restart"):
        PROGRESS.step("writing {:,d} of {:,d}".format(w["i"], len(items)), since_start=True)
    return w["i"] >= len(items) and not w.get("restart")


def _console_list(res: dict[str, Any], skipped: list[int]) -> None:
    left = sorted(set(res.get("kept", [])) | set(skipped))
    if not left:
        return
    print("[Coworker] Translate Captions: {:,d} captions kept their text (number: strip, text):".format(len(left)))
    for pos in left[:LIST_LIMIT]:
        print("  {:d}: {:s} -- {!r}".format(pos + 1, JOB["names"][pos], JOB["originals"][pos][:80]))
    if len(left) > LIST_LIMIT:
        print("  ... and {:,d} more".format(len(left) - LIST_LIMIT))


def _conclude() -> tuple[set[str], str]:
    """The write is over (or there is nothing to write): the one undo step and the report."""
    box = JOB["box"] or {}
    w = JOB["write"] or {}
    _drop_undo_handlers()
    JOB.update(running=False, thread=None, phase="", write=None)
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
        res, written, skipped = w["res"], w["written"], w["skipped"]
        if written:
            try:
                bpy.ops.ed.undo_push(message="Translate Captions")
            except RuntimeError:
                pass
        _console_list(res, skipped)
        line = tb.summary_text(res, language, written)
        if skipped:
            line = line[:-1] + " ({:,d} were changed, renamed or removed meanwhile and left as they are).".format(len(skipped))
        if w.get("fallback"):
            from . import captions_ops
            line += " " + captions_ops.fallback_clause(w["fallback"], w.get("fallback_words", 0) > 0)
        level = "ok" if (written and not res["error"]) else "warn"
        if res["error"]:
            level = "error" if not written else "warn"
        PROGRESS.finish("{:s} in {{elapsed}}: {:s}".format(
            "stopped" if res["stopped"] else ("ended early" if res["error"] else "done"), line.replace("{", "(").replace("}", ")")))
    JOB.update(message=line, level=level)
    _redraw()
    return {"ok": {'INFO'}, "warn": {'WARNING'}}.get(level, {'ERROR'}), line


def finish() -> tuple[set[str], str]:
    """When the worker is over: write all that it translated at once and say what happened (``(report level, line)``).
    The timer writes in chunks instead (:func:`_job_tick`); this is the same work without the pauses."""
    box = JOB["box"] or {}
    if "result" in box and not box.get("error"):
        if JOB["write"] is None:
            _prepare_write()
        _write_some(None)
    return _conclude()


def _job_tick() -> float | None:
    """The timer: the progress line while the worker asks; then the write, a chunk at a time; then the report."""
    if not JOB["running"]:
        return None
    if JOB["phase"] == "asking":
        thread = JOB["thread"]
        if thread is not None and thread.is_alive():
            PROGRESS.refresh()
            return TICK
        box = JOB["box"] or {}
        if "result" in box and not box.get("error") and box["result"]["translations"]:
            _prepare_write()
        else:
            _level, line = _conclude()
            print("[Coworker] " + line)
            return None
    if JOB["phase"] == "writing":
        done = _write_some(WRITE_CHUNK_S)
        PROGRESS.refresh()
        _redraw()
        if not done:
            return 0.02
        _level, line = _conclude()
        print("[Coworker] " + line)
        return None
    return TICK


class BFACW_OT_translate_stop(Operator):  # type: ignore[misc]
    """Stop translating the captions: what is already translated is written, the rest keeps its text"""
    bl_idname = "bfacw.translate_stop"
    bl_label = "Stop Translating Captions"
    bl_description = agent_line(__doc__)
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, _context: Any) -> bool:
        return bool(JOB["running"]) and JOB["phase"] == "asking"

    def execute(self, _context: Any) -> set[str]:
        stop()
        return {'FINISHED'}


def classes() -> tuple[type, ...]:
    return (BFACW_OT_translate_stop,)
