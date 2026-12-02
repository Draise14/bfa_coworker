# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The helper Local model (#757): the video tools that ask a model work on any chat engine.

Follow Subject's faces, Find Highlights, Make Chapters and Translate Captions ask the model directly
(``ask_json``).  With the chat on an External Agent or Harness (what most people start with), or on Local with
nothing started, there was nothing to ask.  Now Coworker starts the Local model set in Preferences for the job, on
its own port, and stops it again when it has been idle for :data:`IDLE_STOP_S`.

Where a tool's question goes (:func:`decide`; the chat's engine is ``operating_mode``)::

    chat Remote API                       -> the Remote API, as before (never the helper)
    the chat's Local server runs or is
      starting (whatever the mode)        -> the chat's server, as it is: never restarted, never a second model
    chat Local not started, or External   -> the helper: it runs -> use it; it is starting -> wait for it;
      Agent / External Harness               else start it (the checks below first)

    checks before a start, each says why it is "no": a Local model set up (a file), llama-server installed, for
    faces a projector next to the model, and free graphics memory (the add-on's own estimate,
    ``llm_manager.plan_server_memory``; when the free memory cannot be read, the start goes ahead and says so).

The helper is **apart from the chat**: its own process (``process_guard`` kind ``llama-helper``, so the chat's Stop
never ends it), its own port (the OS picks a free one; never the chat's ``local_port``), its own log file and its
own small state (:class:`HelperState`).  It never touches ``llm_manager``'s state, error or config port, and the
chat's Start / Stop / Restart never see it.  The one meeting point is :func:`yield_to_chat`, called when the chat
starts its Local server: one Local model at a time, so the helper is stopped first.

The command line, the binary lookup and the memory plan are the chat's own (``llm_manager.build_launch_args`` and
friends).  Free of ``bpy`` except where a function says so (the preferences are read lazily).
"""

from __future__ import annotations

__all__ = (
    "IDLE_STOP_S",
    "Decision",
    "HelperState",
    "Line",
    "Setup",
    "begin_start",
    "bind_job",
    "check_idle",
    "cleanup",
    "decide",
    "dialog_line",
    "draw_line",
    "ensure_ready",
    "get_state",
    "inspect_setup",
    "is_alive",
    "job",
    "resolve",
    "status_text",
    "stop",
    "yield_to_chat",
)

import contextlib
import copy
import dataclasses
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple

from . import llm_manager as _llm
from . import process_guard as _process_guard

IDLE_STOP_S = 5 * 60.0          # the helper stops this long after its last answer (decided in #757)
IDLE_CHECK_S = 5.0              # how often the idle thread looks
KIND = "llama-helper"           # the process_guard kind (the chat's is "llama-server")
POLL_S = 0.25                   # how often a waiting tool and the watcher look
LOG_NAME = "llama-server.helper.log"
PLACEHOLDER_PORT = 0            # the target a lazy asker is built with; the transport puts the real port in
_TAIL_LINES = 12

# What a tool says when asked to start something that cannot start; the dialog says the same before the run.
NO_MODEL = "No Local model is set up: nothing can be asked."
NO_VISION = "The Local model set up cannot see images: faces are not found; screen activity only."
CHECKING = "Checking the Local model set up..."


# ---------------------------------------------------------------------------
# State

@dataclasses.dataclass
class HelperState:
    """What the helper is doing.  Not the chat's :class:`llm_manager.LLMState`: the two never meet."""

    phase: str = "off"            # off | starting | ready | failed
    port: int = 0
    pid: int = 0
    model_name: str = ""
    vision: bool | None = None    # whether the loaded model has a projector (None: not known)
    error: str = ""               # why it is "failed" or was stopped
    gen: int = 0                  # bumped by every start and stop: a waiter sees that "its" start is gone
    started_at: float = 0.0
    last_used: float = 0.0
    in_flight: int = 0            # requests out now: a job in progress is never cut
    note: str = ""                # said once with the start, e.g. that free memory could not be read
    stopped_by: str = ""          # why it is "off": idle | user | chat | closing ("" never started)


_lock = threading.RLock()
_state = HelperState()
_proc: "subprocess.Popen | None" = None
_idle_thread: "threading.Thread | None" = None
# What the last start used: a job that asks again after the idle stop starts it again with the same.
_last_start: "tuple[Any, Setup, str] | None" = None

# Stand-ins (tests, scripted live checks): replace these module attributes.
clock: Callable[[], float] = time.monotonic
sleep: Callable[[float], None] = time.sleep
popen: Callable[..., Any] = subprocess.Popen


def free_vram_mib(fresh: bool = False) -> int | None:
    """Free graphics memory now (NVIDIA through ``nvidia-smi``, as the add-on's Local status reads it); ``None``:
    cannot tell.  *fresh*: read it now instead of the value cached for the redraws."""
    return _llm.detect_free_vram_mib() if fresh else _llm._detect_free_vram_cached()  # pylint: disable=protected-access


def health(port: int, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:{:d}/health".format(int(port)), timeout=timeout) as resp:
            return resp.status == 200
    except Exception:  # pylint: disable=broad-exception-caught  # refused, reset, a bad status line
        return False


def pick_port(avoid: int = 0) -> int:
    """A free port chosen by the OS (never the chat's one, *avoid*)."""
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])
        if port != avoid:
            return port
    raise RuntimeError("No free port for the Local model")


def get_state() -> HelperState:
    """A copy of the helper's state."""
    with _lock:
        return dataclasses.replace(_state)


def _running_locked() -> bool:
    if _state.phase == "starting":
        return _proc is None or _proc.poll() is None       # None: the start thread has not launched it yet
    if _state.phase == "ready":
        return _proc is not None and _proc.poll() is None
    return False


def is_alive() -> bool:
    """The helper's server runs (starting or ready)."""
    with _lock:
        return _running_locked()


def log_path() -> Path:
    return _llm._llama_server_log_path().with_name(LOG_NAME)  # pylint: disable=protected-access


def _log_tail(n_lines: int = _TAIL_LINES, max_chars: int = 1500) -> str:
    try:
        lines = log_path().read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    tail = "\n".join(lines[-n_lines:]).strip()
    return tail[-max_chars:] if len(tail) > max_chars else tail


# ---------------------------------------------------------------------------
# What is set up (from Preferences) and what a start needs

class Setup(NamedTuple):
    """What a Local start would use, from the preferences, and whether it can start."""

    problem: str              # "" (can start), "no_model", "no_server", "no_memory"
    message: str              # the sentence for the problem
    model_path: str
    model_name: str
    projector_path: str
    vision: bool              # a projector is configured: the model can see images
    server_exe: str
    gpu: bool
    ctx: int
    kv_q8: bool
    need_mib: int             # what a start needs (with the margin kept free on a GPU)
    free_mib: int | None      # None: cannot tell
    fits: bool | None         # None: cannot tell (go ahead and try)
    model_bytes: int
    projector_bytes: int


def _gb(mib: float) -> str:
    return _llm._gb_up(mib)  # pylint: disable=protected-access


def resolve_model_path(cfg: Any, existing_model_path: str = "") -> str:
    """The .gguf Start Coworker would load: the file picked in the preferences, else the configured model in the
    models folder, else the Hugging Face cache; ``""`` when none is on disk (nothing is ever downloaded here)."""
    if existing_model_path and os.path.isfile(existing_model_path):
        return str(existing_model_path)
    name = str(getattr(cfg, "model_filename", "") or "")
    if not name:
        return ""
    folder = _llm._get_models_dir()  # pylint: disable=protected-access
    if os.path.isfile(str(folder / name)):
        return str(folder / name)
    cached = _llm._find_model_in_hf_cache(str(getattr(cfg, "model_repo_id", "") or ""), name)  # pylint: disable=protected-access
    return str(cached) if cached else ""


def inspect_setup(cfg: Any, existing_model_path: str = "", *, fresh: bool = False,
                  speech_running: bool | None = None) -> Setup:
    """Whether the Local model of the preferences can start now, and what it needs (see the module's checks).
    *fresh*: read the free graphics memory now (a real start), else the redraws' cached reading."""
    path = resolve_model_path(cfg, existing_model_path)
    empty = dict(model_path="", model_name="", projector_path="", vision=False, server_exe="", gpu=False,
                 ctx=0, kv_q8=False, need_mib=0, free_mib=None, fits=None, model_bytes=0, projector_bytes=0)
    if not path:
        return Setup("no_model", NO_MODEL, **empty)
    name = os.path.basename(path)
    exe = _llm.find_llama_server() or ""
    if not exe:
        return Setup("no_server", "llama-server is not installed: set it up in Coworker's Preferences.",
                     **{**empty, "model_path": path, "model_name": name})
    projector = _llm._resolve_mmproj_path(path)  # pylint: disable=protected-access
    try:
        model_bytes = int(os.path.getsize(path))
        projector_bytes = int(os.path.getsize(str(projector))) if projector else 0
    except OSError:
        model_bytes, projector_bytes = 0, 0
    ctx = int(getattr(cfg, "local_ctx_size", 0) or 32768)
    backend = _llm.resolve_gpu_backend(str(getattr(cfg, "llama_backend", "auto") or "auto"))
    gpu = backend in ("cuda", "vulkan")
    free = free_vram_mib(fresh) if gpu else None
    plan = _llm.plan_server_memory(model_bytes, projector_bytes, _llm.model_memory_profile(_llm.gguf_info(path)),
                                   free, ctx=ctx, kv_q8_forced=bool(getattr(cfg, "local_kv_cache_quant", False)),
                                   slots=1)
    need = int(plan.need_mib) + (_llm._VRAM_MARGIN_MIB if gpu else 0)  # pylint: disable=protected-access
    common = dict(model_path=path, model_name=name, projector_path=str(projector or ""), vision=projector is not None,
                  server_exe=exe, gpu=gpu, ctx=ctx, kv_q8=bool(plan.kv_q8), need_mib=need, free_mib=free,
                  fits=plan.fits if gpu else None, model_bytes=model_bytes, projector_bytes=projector_bytes)
    if gpu and plan.fits is False:
        held = _speech_running() if speech_running is None else speech_running
        msg = "The Local model {:s} needs about {:s} GB of graphics memory, {:s} GB is free: nothing was started.".format(
            name, _gb(need), _gb(free or 0))
        if held:
            msg += " The speech server holds some of it (Stop Speech Server frees it)."
        return Setup("no_memory", msg, **common)
    return Setup("", "", **common)


def _speech_running() -> bool:
    try:
        from . import whisper_manager
        return bool(whisper_manager.running_port())
    except Exception:  # pylint: disable=broad-exception-caught
        return False


# ---------------------------------------------------------------------------
# The decision

class Decision(NamedTuple):
    """Where a tool's question goes.  *route*: ``chat`` (the chat's Local server), ``remote``, ``helper`` or ``none``.
    *code* (for ``none``): ``chat_starting``, ``no_model``, ``no_server``, ``no_vision``, ``no_memory``.
    *start*: a ``helper`` route that has to be started first."""

    route: str
    code: str = ""
    message: str = ""
    start: bool = False
    setup: Setup | None = None


def decide(operating_mode: str, cfg: Any, *, chat_running: bool, chat_starting: bool, vision: bool = False,
           existing_model_path: str = "", fresh: bool = False,
           setup: Callable[..., Setup] | None = None) -> Decision:
    """The one table of where a question goes (see the module's docstring).  No side effects."""
    from . import ask_json
    kind = ask_json.engine_kind(operating_mode, cfg)
    if kind == "remote":
        return Decision("remote")
    if chat_starting:
        return Decision("none", "chat_starting", "Coworker's Local model is starting: ask again when it is ready.")
    if chat_running:
        return Decision("chat")
    view = get_state()
    if is_alive():
        if vision and view.vision is False:
            return Decision("none", "no_vision", NO_VISION)
        return Decision("helper", start=False, setup=None)
    got = (setup or inspect_setup)(cfg, existing_model_path, fresh=fresh)
    if got is None:                              # a draw asked while the first look at the files is still going
        return Decision("none", "checking", CHECKING)
    if got.problem:
        return Decision("none", got.problem, got.message, setup=got)
    if vision and not got.vision:
        return Decision("none", "no_vision", NO_VISION, setup=got)
    return Decision("helper", start=True, setup=got)


class Line(NamedTuple):
    """The dialog's one line about what will happen: *text*, *level* (``INFO`` or ``ERROR``) and the buttons under
    it (``setup``: Set Up Local...; ``speech``: Stop Speech Server)."""

    text: str
    level: str = "INFO"
    buttons: tuple[str, ...] = ()


def _line_for(decision: Decision, mode: str, vision: bool) -> Line | None:
    if decision.route == "chat":
        return Line("Uses the Local model that is running.")
    if decision.route == "remote":
        return None               # the dialog's own Remote API wording stands
    if decision.route == "helper":
        name = (decision.setup.model_name if decision.setup else "") or get_state().model_name or "set in Preferences"
        if not decision.start:
            return Line("Uses the Local model {:s}, started for these tools (it stops by itself after {:d} minutes "
                        "without use).".format(name, int(IDLE_STOP_S // 60)))
        got = decision.setup
        size = ""
        if got is not None and got.need_mib:
            size = "about {:s} GB of {:s}; ".format(_gb(got.need_mib), "graphics memory" if got.gpu else "memory")
            if got.gpu and got.free_mib is None:
                size += "free memory could not be read, so it is tried anyway; "
        return Line("Starts the Local model {:s} for this ({:s}stops by itself after {:d} minutes).".format(
            name, size, int(IDLE_STOP_S // 60)))
    if decision.code == "checking":
        return Line(decision.message)
    if decision.code == "chat_starting":
        return Line(decision.message, "ERROR")
    if decision.code == "no_memory":
        buttons = ("speech",) if _speech_running() else ()
        return Line(decision.message, "ERROR", buttons)
    if decision.code == "no_vision":
        return Line(decision.message, "ERROR", ("setup",))
    return Line(decision.message or NO_MODEL, "ERROR", ("setup",))


def _gather() -> tuple[str, Any, str, bool, bool]:
    """``(operating_mode, cfg, existing_model_path, chat_running, chat_starting)`` now (needs ``bpy``).  The config
    is brought up to date with the preferences, as a change of one does (``preferences._update_server_pref``)."""
    import bpy  # pylint: disable=import-error,import-outside-toplevel
    mode, existing = "", ""
    try:
        prefs = bpy.context.preferences.addons[__package__].preferences
        mode = str(prefs.operating_mode)
        existing = str(getattr(prefs, "existing_model_path", "") or "")
        cfg = _llm.apply_server_prefs(_llm.get_config(), prefs, bpy.path.abspath)
        _llm.set_config(cfg)
    except (KeyError, AttributeError):
        cfg = _llm.get_config()
    state = _llm.get_state()
    chat_starting = bool(_llm.start_in_progress())
    return mode, cfg, existing, bool(state.is_running), chat_starting


def decide_now(vision: bool = False, *, fresh: bool = False) -> tuple[Decision, str, Any]:
    """:func:`decide` for the preferences and the chat as they are (needs ``bpy``); also the mode and the config."""
    mode, cfg, existing, running, starting = _gather()
    return decide(mode, cfg, chat_running=running, chat_starting=starting, vision=vision,
                  existing_model_path=existing, fresh=fresh, setup=_cached_setup), mode, cfg


_SETUP_CACHE: dict[str, Any] = {"at": 0.0, "key": None, "setup": None, "thread": None}
_SETUP_TTL_S = 10.0


def _cached_setup(cfg: Any, existing: str, *, fresh: bool = False, **kw: Any) -> Setup | None:
    """:func:`inspect_setup`, kept for a few seconds: a dialog draws many times a second.  The first look reads the
    model file's header and runs the binary (14 s on a cold network drive): a draw never waits for it.  It is made on
    a thread and ``None`` is returned until it is there."""
    key = (existing, str(cfg.model_filename), str(cfg.llama_backend), int(cfg.local_ctx_size),
           bool(cfg.local_kv_cache_quant), str(cfg.llama_source), str(cfg.llama_path))
    now = clock()
    if _SETUP_CACHE["key"] == key and _SETUP_CACHE["setup"] is not None and now - float(_SETUP_CACHE["at"]) < _SETUP_TTL_S:
        return _SETUP_CACHE["setup"]
    if fresh:
        got = inspect_setup(cfg, existing, fresh=True, **kw)
        _SETUP_CACHE.update(at=now, key=key, setup=got)
        return got
    stale = _SETUP_CACHE["setup"] if _SETUP_CACHE["key"] == key else None
    thread = _SETUP_CACHE["thread"]
    if thread is None or not thread.is_alive():
        def work() -> None:
            try:
                got = inspect_setup(cfg, existing, **kw)
            except Exception as ex:  # pylint: disable=broad-exception-caught
                print("[Coworker] helper_llm: looking at the Local model failed -- {:s}".format(str(ex)))
                return
            _SETUP_CACHE.update(at=clock(), key=key, setup=got)
        _SETUP_CACHE["thread"] = threading.Thread(target=work, name="bfacw-helper-look", daemon=True)
        _SETUP_CACHE["thread"].start()
    return stale


def dialog_line(vision: bool = False) -> Line | None:
    """The line a dialog shows before the run (needs ``bpy``): what will happen with the model.  ``None``: the
    dialog's own wording stands (a Remote API).  The one function every affected dialog draws."""
    try:
        mode, cfg, existing, running, starting = _gather()
        decision = decide(mode, cfg, chat_running=running, chat_starting=starting, vision=vision,
                          existing_model_path=existing, setup=lambda c, e, **kw: _cached_setup(c, e, **kw))
    except Exception as ex:  # pylint: disable=broad-exception-caught  # a dialog must always draw
        print("[Coworker] helper_llm.dialog_line: {:s}".format(str(ex)))
        return None
    return _line_for(decision, mode, vision)


def privacy_kind(kind: str, vision: bool = False) -> str:
    """The kind a dialog's privacy line is worded from (``ask_json.engine_kind``'s), after the helper: an External
    Agent or Harness (or a Local chat not started) whose job goes to the helper is ``local``; one that cannot start
    (not enough memory, the chat's own model starting) is ``none``: nothing is asked and nothing leaves."""
    if kind == "remote":
        return kind
    try:
        decision, _mode, _cfg = decide_now(vision)
    except Exception:  # pylint: disable=broad-exception-caught
        return kind
    if decision.route in ("chat", "helper"):
        return "local"
    return "none" if decision.code in ("no_memory", "chat_starting") else kind


def can_serve() -> bool:
    """A job could be asked now: the chat's Local server, or a helper that can run (needs ``bpy``).  Cheap: for polls."""
    try:
        mode, cfg, existing, running, starting = _gather()
        got = decide(mode, cfg, chat_running=running, chat_starting=starting, existing_model_path=existing,
                     setup=lambda c, e, **kw: _cached_setup(c, e, **kw))
    except Exception:  # pylint: disable=broad-exception-caught
        return False
    return got.route in ("chat", "helper")


def draw_line(layout: Any, vision: bool = False, width: int = 52) -> None:
    """Draw :func:`dialog_line` on *layout* (a dialog's ``self.layout``): the text, wrapped, and its buttons."""
    import textwrap
    line = dialog_line(vision)
    if line is None:
        return
    col = layout.column(align=True)
    col.scale_y = 0.85
    for i, row in enumerate(textwrap.wrap(line.text, width) or [""]):
        col.label(text=row, icon=line.level if i == 0 else 'NONE')
    if "setup" in line.buttons:
        op = layout.operator("bfacw.open_addon_prefs", text="Set Up Local...", icon='PREFERENCES')
        op.pref_tab = "LOCAL_LLM"
    if "speech" in line.buttons:
        layout.operator("bfacw.speech_stop", text="Stop Speech Server", icon='CANCEL')


# ---------------------------------------------------------------------------
# Starting, waiting, stopping

def _unavailable(message: str, code: str, mode: str = "") -> Exception:
    from . import ask_json
    kind = "external" if mode in ("EXTERNAL_AGENT", "EXTERNAL_HARNESS") and code in ("no_model", "no_server") \
        else ("no_vision" if code == "no_vision" else "no_engine")
    err = ask_json.Unavailable(message, kind)
    err.code = code  # type: ignore[attr-defined]
    return err


def begin_start(cfg: Any, setup: Setup, mode: str = "") -> None:
    """Claim the start and launch the server on a worker thread; returns at once.  Raises ``Unavailable`` when the
    chat's Local server runs or starts (one Local model at a time) or *setup* cannot start.  A helper that is
    starting or ready is left alone: no second start."""
    global _idle_thread, _last_start
    if setup.problem:
        raise _unavailable(setup.message, setup.problem, mode)
    with _lock:
        if _running_locked():
            return
        if _llm.get_state().is_running or _llm.start_in_progress():
            raise _unavailable("Coworker's own Local model is running or starting: it serves these tools.",
                               "chat_starting", mode)
        _state.gen += 1
        gen = _state.gen
        _last_start = (cfg, setup, mode)
        _state.phase, _state.error, _state.port, _state.pid = "starting", "", 0, 0
        _state.stopped_by = ""
        _state.model_name, _state.vision, _state.in_flight = setup.model_name, setup.vision, 0
        _state.started_at = _state.last_used = clock()
        _state.note = "" if not setup.gpu or setup.free_mib is not None else "free graphics memory could not be read"
    threading.Thread(target=_launch, args=(gen, cfg, setup), name="bfacw-helper-start", daemon=True).start()
    with _lock:
        if _idle_thread is None or not _idle_thread.is_alive():
            _idle_thread = threading.Thread(target=_idle_loop, name="bfacw-helper-idle", daemon=True)
            _idle_thread.start()


def _fail(gen: int, message: str) -> None:
    """The start of generation *gen* failed: the state says why (if it is still the current start)."""
    global _proc
    proc = None
    with _lock:
        if _state.gen != gen:
            return
        proc, _proc = _proc, None
        _state.phase, _state.error, _state.port, _state.pid = "failed", message, 0, 0
        _state.gen += 1
    _terminate(proc)
    print("[Coworker] helper model: {:s}".format(message.splitlines()[0] if message else "failed"))


def _launch(gen: int, cfg: Any, setup: Setup) -> None:
    """On the start thread: find the binary, build the command line (the chat's functions), launch, then watch."""
    global _proc
    try:
        exe = setup.server_exe
        port = pick_port(avoid=int(getattr(cfg, "local_port", 0) or 0))
        free = free_vram_mib(True) if setup.gpu else None
        slots = 1
        projector_bytes = setup.projector_bytes
        ngl = _llm.autodetect_gpu_layers(Path(setup.model_path), setup.ctx, free_mib=free,
                                         projector_bytes=projector_bytes, kv_q8=setup.kv_q8, slots=slots) \
            if setup.gpu else 0
        extra = _llm._filter_flags_for_build(tuple(_llm._current_preset_extra_args() or ()))  # pylint: disable=protected-access
        args = _llm.build_launch_args(
            exe, port=port, ctx_size=setup.ctx, ngpu_layers=ngl, gpu=setup.gpu, kv_q8=setup.kv_q8, slots=slots,
            model_path=setup.model_path, mmproj_path=setup.projector_path or None,
            verbose=bool(getattr(cfg, "local_server_verbose", False)), preset_extra=extra)
        supported = _llm._server_supported_flags(exe)  # pylint: disable=protected-access
        if supported is not None:
            args, _dropped = _llm._filter_flags_against_help(args, supported, keep=_llm._REQUIRED_LLAMA_FLAGS)  # pylint: disable=protected-access
        env = _llm.launch_env(str(getattr(cfg, "hf_token", "") or ""))
        with _lock:
            if _state.gen != gen:
                return                      # stopped before it launched: nothing to launch
        try:
            try:
                os.replace(log_path(), log_path().with_name("llama-server.helper.prev.log"))
            except OSError:
                pass
            log = open(log_path(), "w", encoding="utf-8", errors="replace")
        except OSError:
            log = None
        kw: dict[str, Any] = {}
        if sys.platform == "win32":
            kw["creationflags"] = _llm._CREATE_NO_WINDOW  # pylint: disable=protected-access
        else:
            kw["start_new_session"] = True
            kw["preexec_fn"] = _process_guard.linux_preexec()
        try:
            proc = popen(args, stdin=subprocess.DEVNULL, stdout=log or subprocess.DEVNULL,
                         stderr=subprocess.STDOUT if log else subprocess.DEVNULL, env=env, **kw)
        finally:
            if log is not None:
                log.close()                  # the child keeps its own handle
        _process_guard.bind_to_parent(proc, KIND, port)
        with _lock:
            late = _state.gen != gen
            if not late:
                _proc = proc
                _state.port, _state.pid = port, int(getattr(proc, "pid", 0) or 0)
        if late:                             # a stop came while it launched: it could not see the process
            _terminate(proc)
            return
        print("[Coworker] helper model: started {:s} on port {:d} (pid {:d})".format(
            setup.model_name, port, int(getattr(proc, "pid", 0) or 0)))
        _watch(gen, proc, port)
    except Exception as ex:  # pylint: disable=broad-exception-caught
        _fail(gen, "The Local model could not start: {:s}".format(str(ex) or type(ex).__name__))


def _watch(gen: int, proc: Any, port: int) -> None:
    """Wait until the server answers; a process that is alive is still loading (up to the chat's hard cap)."""
    t0 = clock()
    cap = float(_llm._READY_HARD_CAP)  # pylint: disable=protected-access
    while True:
        with _lock:
            if _state.gen != gen:
                return                       # stopped or replaced
        if health(port, timeout=1.0):
            with _lock:
                if _state.gen == gen:
                    _state.phase = "ready"
                    _state.last_used = clock()
            print("[Coworker] helper model: ready on port {:d} after {:.1f} s".format(port, clock() - t0))
            return
        if proc.poll() is not None:
            tail = _log_tail()
            msg = "The Local model's server exited while starting (exit code {:d}{:s}).".format(
                int(proc.returncode), _llm._describe_exit_code(int(proc.returncode)))  # pylint: disable=protected-access
            if tail and _llm._log_looks_like_gpu_oom(tail):  # pylint: disable=protected-access
                msg += "\n\n" + _llm._gpu_oom_hint()  # pylint: disable=protected-access
            if tail:
                msg += "\n\n--- llama-server log (last lines) ---\n" + tail
            _fail(gen, msg)
            return
        if clock() - t0 > cap:
            tail = _log_tail(3)
            _fail(gen, "The Local model was still loading after {:.0f} minutes and was stopped.{:s}".format(
                cap / 60.0, "\n\n--- llama-server log (last lines) ---\n" + tail if tail else ""))
            return
        sleep(POLL_S)


def _terminate(proc: Any) -> None:
    try:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
    except Exception:  # pylint: disable=broad-exception-caught
        pass
    _process_guard.forget(getattr(proc, "pid", None))


def stop(reason: str = "", by: str = "user") -> bool:
    """Stop the helper (and any leftover of its kind this window launched).  ``True`` when something ran.
    *by*: ``idle``, ``user``, ``chat`` or ``closing`` (a job that asks again after an idle stop starts it again)."""
    global _proc
    with _lock:
        was = _state.phase in ("starting", "ready")
        proc, _proc = _proc, None
        _state.gen += 1
        _state.phase, _state.port, _state.pid = "off", 0, 0
        _state.error, _state.stopped_by = reason, by
        _state.in_flight = 0
    _terminate(proc)
    try:
        _process_guard.kill_own(KIND)
    except Exception:  # pylint: disable=broad-exception-caught
        pass
    if was:
        print("[Coworker] helper model: stopped{:s}".format(" ({:s})".format(reason) if reason else ""))
    return was


def yield_to_chat() -> bool:
    """The chat starts its Local server: one Local model at a time, so the helper stops first (its memory is the
    chat's now, and the chat's server then serves the tools)."""
    return stop("Coworker's own Local model is starting, so the helper model was stopped", "chat")


def cleanup() -> None:
    """Add-on unregister and Blender quit: no helper server left."""
    stop("Coworker is closing", "closing")


def touch() -> None:
    with _lock:
        _state.last_used = clock()


@contextlib.contextmanager
def job() -> Iterator[None]:
    """A request is out: the helper is not stopped while it is (and its idle time counts from the answer)."""
    with _lock:
        _state.in_flight += 1
    try:
        yield
    finally:
        with _lock:
            _state.in_flight = max(0, _state.in_flight - 1)
            _state.last_used = clock()


def check_idle(now: float | None = None) -> bool:
    """Stop the helper when it is ready, no request is out and it has been unused for :data:`IDLE_STOP_S`; also
    notices a server that died.  ``True`` when it stopped it."""
    t = clock() if now is None else now
    with _lock:
        phase, flight, last = _state.phase, _state.in_flight, _state.last_used
        dead = phase == "ready" and (_proc is None or _proc.poll() is not None)
    if dead:
        stop("The Local model's server ended", "idle")
        return True
    if phase == "ready" and flight == 0 and t - last >= IDLE_STOP_S:
        stop("it was not used for {:d} minutes".format(int(IDLE_STOP_S // 60)), "idle")
        return True
    return False


def _idle_loop() -> None:
    while True:
        sleep(IDLE_CHECK_S)
        check_idle()
        with _lock:
            if _state.phase not in ("starting", "ready"):
                return


# ---------------------------------------------------------------------------
# What a tool's worker does: bind its stop and its status, then ask

class _Job(threading.local):
    should_stop: Callable[[], bool] | None = None
    progress: Callable[[str], None] | None = None
    failure: Exception | None = None


_job = _Job()


def bind_job(should_stop: Callable[[], bool] | None = None, progress: Callable[[str], None] | None = None) -> None:
    """On a tool's worker thread, before it asks: the tool's own stop (Esc, Stop) and the way it shows a step
    ("Starting the Local model", then its seconds).  Without it a start is simply waited for."""
    _job.should_stop, _job.progress, _job.failure = should_stop, progress, None


STARTING_TEXT = "Starting the Local model"
READY_TEXT = "The Local model is ready, asking it"


def status_text(seconds: float) -> str:
    """The line while it starts: ``Starting the Local model, 12 s``."""
    return "{:s}, {:d} s".format(STARTING_TEXT, int(seconds))


def ensure_ready() -> int:
    """On the worker: wait until the helper answers and return its port.  Raises ``Unavailable`` when the start
    failed (with the server's last log lines) or was stopped.  A failure is remembered for the job: its next
    questions fail at once instead of starting again.  A helper that the idle time stopped between two questions
    of a long job is started again with the same settings."""
    if _job.failure is not None:
        raise _job.failure
    should_stop = _job.should_stop or (lambda: False)
    announced = False
    restarted = False
    while True:
        with _lock:
            phase, port, err, by = _state.phase, _state.port, _state.error, _state.stopped_by
            alive = _proc is not None and _proc.poll() is None
            last = _last_start
        if phase == "ready" and alive and port:
            touch()
            if announced and _job.progress is not None:
                _job.progress(READY_TEXT)           # the line stops saying "starting" while the first question is out
            return port
        if phase == "failed":
            _job.failure = _unavailable("The Local model did not start: " + (err or "no reason given"), "failed")
            raise _job.failure
        if phase == "off":
            if by == "idle" and last is not None and not restarted:
                restarted = True
                try:
                    begin_start(*last)
                except Exception as ex:  # pylint: disable=broad-exception-caught
                    _job.failure = ex
                    raise
                continue
            _job.failure = _unavailable(err or "The Local model was stopped.", "stopped")
            raise _job.failure
        if not announced and _job.progress is not None:
            announced = True
            _job.progress(STARTING_TEXT)
        if should_stop():
            stop("stopped by the user while it started", "user")
            _job.failure = _unavailable("Starting the Local model was stopped: nothing was asked.", "stopped")
            raise _job.failure
        sleep(POLL_S)


# ---------------------------------------------------------------------------
# For ask_json: the target and the transport of the helper route

def lazy_target() -> tuple[str, str, str]:
    """The target of a helper route: a local URL whose port the transport fills in once the helper answers."""
    return ("http://127.0.0.1:{:d}/v1/chat/completions".format(PLACEHOLDER_PORT), "", "")


def wrap_transport(transport: Callable[..., Any]) -> Callable[..., Any]:
    """*transport* that waits for the helper first (:func:`ensure_ready`), points the request at its port and keeps
    the helper alive while the request is out."""
    def wrapped(url: str, *args: Any, **kwargs: Any) -> Any:
        port = ensure_ready()
        with job():
            return transport(url.replace(":{:d}/".format(PLACEHOLDER_PORT), ":{:d}/".format(port), 1), *args, **kwargs)
    wrapped.error_kind = getattr(transport, "error_kind", None)  # type: ignore[attr-defined]
    return wrapped


class Routed(NamedTuple):
    """What :func:`resolve` found: the ``(url, key, model)`` to ask, and whether it is the helper's (lazy)."""

    target: tuple[str, str, str]
    helper: bool


def resolve(purpose: str = "This tool", vision: bool = False,
            fetch: Callable[[str], dict[str, Any]] | None = None) -> Routed:
    """Where *purpose*'s questions go now (needs ``bpy``).  For the helper route the start is begun here (the checks
    first, the memory read fresh) and the target is lazy.  Raises ``ask_json.Unavailable`` with what to do."""
    from . import ask_json
    mode, cfg, existing, running, starting = _gather()
    decision = decide(mode, cfg, chat_running=running, chat_starting=starting, vision=vision,
                      existing_model_path=existing, fresh=True, setup=_cached_setup)
    return _act(decision, mode, cfg, purpose, vision, fetch, ask_json)


def _act(decision: Decision, mode: str, cfg: Any, purpose: str, vision: bool,
         fetch: Callable[[str], dict[str, Any]] | None, ask_json: Any) -> Routed:
    if decision.route == "remote":
        return Routed(ask_json.engine_target(mode, cfg, False, purpose=purpose, vision=vision, fetch=fetch), False)
    if decision.route == "chat":
        local = copy.copy(cfg)                                 # the chat's Local server, whatever the chat's mode
        local.mode = "local"
        return Routed(ask_json.engine_target("LOCAL_LLM", local, True, purpose=purpose, vision=vision, fetch=fetch),
                      False)
    if decision.route == "helper":
        if decision.start:
            begin_start(cfg, decision.setup, mode)           # type: ignore[arg-type]
        return Routed(lazy_target(), True)
    raise _unavailable(decision.message, decision.code, mode)
