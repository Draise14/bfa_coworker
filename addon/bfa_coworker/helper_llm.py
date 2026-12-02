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
    faces a projector next to the model, and enough free memory (graphics memory with ``plan_server_memory``, the
    add-on's own estimate; free RAM on a CPU run; when it cannot be read, or there is more than one graphics card,
    the start goes ahead and says so).

When the helper cannot serve, what the tool does is the same as before this change, and the dialog says it with the
one function that decides the run (:func:`verdict`): on an External engine Find Highlights and Translate Captions go to
the agent, Make Chapters and Follow Subject's faces do without; on Local nothing can be asked.

The helper is **apart from the chat**: its own process (``process_guard`` kind ``llama-helper``, so the chat's Stop
never ends it), its own port (the OS picks a free one; never the chat's ``local_port``), its own log file and its
own small state (:class:`HelperState`).  It never touches ``llm_manager``'s state, error, config or config port, and
the chat's Start / Stop / Restart never see it.  The one meeting point is :func:`yield_to_chat`, called when the chat
starts its Local server: one Local model at a time, so the helper is stopped first.

Nothing slow runs on Blender's main thread: the main thread reads the cached look at the model files
(:func:`_peek_setup`); the look itself (the model file's header, the projector, ``nvidia-smi``) and the memory check
are made on a worker, right before a start (:func:`kick`).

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
    "Verdict",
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
    "kick",
    "ready_now",
    "resolve",
    "running_ctx",
    "status_text",
    "stop",
    "verdict",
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
LOG_STEM = "llama-server.helper"    # the log is <stem>.<pid of this Blender>.log: two windows never share one
PLACEHOLDER_PORT = 0            # the target a lazy asker is built with; the transport puts the real port in
RAM_MARGIN_MIB = 2048           # what a CPU run leaves for the OS and Blender (as the add-on's own planning does)
_TAIL_LINES = 12
# The tools whose job goes to the agent when the model cannot be asked (the others do without).
AGENT_PURPOSES = ("Find Highlights", "Translate Captions")

NO_VISION = "The Local model set up cannot see images: faces are not found; screen activity only."
CHECKING = "Checking the Local model set up..."
STARTING_TEXT = "Starting the Local model"
READY_TEXT = "The Local model is ready, asking it"
CHECKING_TEXT = "Checking the Local model set up"
NO_MODEL = "No Local model is set up: nothing can be asked."      # the plain wording (Local, text tools)


def _external(mode: str) -> bool:
    return mode in ("EXTERNAL_AGENT", "EXTERNAL_HARNESS")


# ---------------------------------------------------------------------------
# State

@dataclasses.dataclass
class HelperState:
    """What the helper is doing.  Not the chat's :class:`llm_manager.LLMState`: the two never meet."""

    phase: str = "off"            # off | checking | starting | ready | failed
    port: int = 0
    pid: int = 0
    model_name: str = ""
    vision: bool | None = None    # whether the loaded model has a projector (None: not known)
    ctx: int = 0                  # the context it was started with (the tools size their requests from it)
    error: str = ""               # why it is "failed" or was stopped
    fail_code: str = ""           # for "failed": no_model, no_server, no_memory, no_vision, chat_starting, failed
    gen: int = 0                  # bumped by every start and stop: a waiter sees that "its" start is gone
    started_at: float = 0.0
    last_used: float = 0.0
    in_flight: int = 0            # requests out now: a job in progress is never cut
    waiters: int = 0              # tools waiting for it to be ready now
    note: str = ""                # said once with the start, e.g. that free memory could not be read
    stopped_by: str = ""          # why it is "off": idle | user | chat | closing ("" never started)
    mode: str = ""                # the chat's engine when it was started (for the words of a refusal)


_lock = threading.RLock()
_state = HelperState()
_proc: "subprocess.Popen | None" = None
_idle_thread: "threading.Thread | None" = None
_idle_running = False
# What the last start used: a job that asks again after the idle stop starts it again with the same, and checks again.
_last_start: "tuple[Any, str, str, bool] | None" = None

# Stand-ins (tests, scripted live checks): replace these module attributes.
clock: Callable[[], float] = time.monotonic
sleep: Callable[[float], None] = time.sleep
popen: Callable[..., Any] = subprocess.Popen


def gpu_count() -> int | None:
    """How many NVIDIA cards ``nvidia-smi`` lists (``None``: cannot tell).  The add-on reads the first one only."""
    try:
        out = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=5,
                             creationflags=_llm._CREATE_NO_WINDOW)  # pylint: disable=protected-access
        if out.returncode == 0:
            return sum(1 for ln in out.stdout.splitlines() if ln.strip().startswith("GPU "))
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        pass
    return None


def free_vram_mib(fresh: bool = False) -> int | None:
    """Free graphics memory now (NVIDIA through ``nvidia-smi``, the reading the chat's own start relies on); ``None``:
    cannot tell.  That reading is the first card's only, so with more than one card it is "cannot tell" (and the start
    is tried).  *fresh*: read it now instead of the value cached for the redraws."""
    n = gpu_count()
    if n is not None and n > 1:
        return None
    return _llm.detect_free_vram_mib() if fresh else _llm._detect_free_vram_cached()  # pylint: disable=protected-access


def free_ram_mib() -> int | None:
    """Free RAM now, with the standard means of each system (``None``: cannot tell)."""
    try:
        if sys.platform == "win32":
            import ctypes

            class _Status(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            st = _Status()
            st.dwLength = ctypes.sizeof(_Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):  # type: ignore[attr-defined]
                return int(st.ullAvailPhys // (1024 * 1024))
            return None
        if sys.platform.startswith("linux"):
            return int(os.sysconf("SC_AVPHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024))
    except (OSError, ValueError, AttributeError):
        pass
    return None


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
    if _state.phase == "checking":
        return True                                           # claimed: the start thread is looking at the files
    if _state.phase == "starting":
        return _proc is None or _proc.poll() is None       # None: the start thread has not launched it yet
    if _state.phase == "ready":
        return _proc is not None and _proc.poll() is None
    return False


def is_alive() -> bool:
    """The helper's server runs (checking, starting or ready)."""
    with _lock:
        return _running_locked()


def ready_now() -> bool:
    """The helper answers right now: it is ready and its process runs.  For a tool that may use the helper only when
    it is already up and must never start it (e.g. Frame Subject)."""
    with _lock:
        return _state.phase == "ready" and _proc is not None and _proc.poll() is None and bool(_state.port)


def ready_target(vision: bool = False) -> tuple[str, str, str] | None:
    """The ``(url, key, model)`` of the helper when it is ready right now (and, for *vision*, sees images), else ``None``.
    It never starts the helper, never waits for a start in progress and never turns a refusal into a start: for a tool
    that may use the model only when it is already up (Frame Subject).  Counts as a use for the idle clock."""
    with _lock:
        ok = _state.phase == "ready" and _proc is not None and _proc.poll() is None and bool(_state.port)
        if not ok or (vision and _state.vision is False):
            return None
        _state.last_used = clock()
        return ("http://127.0.0.1:{:d}/v1/chat/completions".format(_state.port), "", "")


def use_ready(transport: Callable[..., Any]) -> Callable[..., Any]:
    """*transport* that counts each request as a use of the running helper (the idle clock, the request in flight)."""
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        with job():
            return transport(*args, **kwargs)
    wrapped.error_kind = getattr(transport, "error_kind", None)  # type: ignore[attr-defined]
    wrapped.endpoint_key = endpoint_key  # type: ignore[attr-defined]
    return wrapped


def running_ctx() -> int:
    """The context the running helper was started with (0: it does not run).  The tools size requests from it."""
    with _lock:
        return int(_state.ctx) if _running_locked() and _state.phase in ("starting", "ready") else 0


def log_path() -> Path:
    return _llm._llama_server_log_path().with_name("{:s}.{:d}.log".format(LOG_STEM, os.getpid()))  # pylint: disable=protected-access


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
    message: str              # the plain sentence for the problem
    model_path: str
    model_name: str
    projector_path: str
    vision: bool              # a projector is configured: the model can see images
    server_exe: str
    gpu: bool
    ctx: int
    kv_q8: bool
    need_mib: int             # what a start needs (with the margin kept free on a GPU, the OS's share on a CPU run)
    free_mib: int | None      # None: cannot tell
    fits: bool | None         # None: cannot tell (go ahead and try)
    model_bytes: int
    projector_bytes: int
    core: str = ""            # the problem without what follows from it ("The Local model X needs about ...")
    unsure: str = ""          # why the free memory could not be checked ("" when it was)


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
    """Whether the Local model of the preferences can start now, and what it needs (see the module's checks).  Slow
    (the model file's header, the projector, ``nvidia-smi``): never on the main thread.  *fresh*: read the free
    graphics memory now (a real start), else the redraws' cached reading."""
    path = resolve_model_path(cfg, existing_model_path)
    empty = dict(model_path="", model_name="", projector_path="", vision=False, server_exe="", gpu=False,
                 ctx=0, kv_q8=False, need_mib=0, free_mib=None, fits=None, model_bytes=0, projector_bytes=0)
    if not path:
        return Setup("no_model", NO_MODEL, **empty, core="No Local model is set up")
    name = os.path.basename(path)
    exe = _llm.find_llama_server() or ""
    if not exe:
        core = "llama-server is not installed (Preferences > Local Settings)"
        return Setup("no_server", core + ".", **{**empty, "model_path": path, "model_name": name}, core=core)
    projector = _llm._resolve_mmproj_path(path)  # pylint: disable=protected-access
    try:
        model_bytes = int(os.path.getsize(path))
        projector_bytes = int(os.path.getsize(str(projector))) if projector else 0
    except OSError:
        model_bytes, projector_bytes = 0, 0
    ctx = int(getattr(cfg, "local_ctx_size", 0) or 32768)
    backend = _llm.resolve_gpu_backend(str(getattr(cfg, "llama_backend", "auto") or "auto"))
    gpu = backend in ("cuda", "vulkan")
    unsure = ""
    if gpu:
        free = free_vram_mib(fresh)
        if free is None:
            n = gpu_count()
            unsure = "there is more than one graphics card" if n is not None and n > 1 else "free graphics memory could not be read"
    else:
        free = free_ram_mib()
        if free is None:
            unsure = "free memory could not be read"
    plan = _llm.plan_server_memory(model_bytes, projector_bytes, _llm.model_memory_profile(_llm.gguf_info(path)),
                                   free if gpu else None, ctx=ctx,
                                   kv_q8_forced=bool(getattr(cfg, "local_kv_cache_quant", False)), slots=1)
    need = int(plan.need_mib) + (_llm._VRAM_MARGIN_MIB if gpu else 0)  # pylint: disable=protected-access
    fits = (plan.fits if free is not None else None) if gpu else (None if free is None else need <= int(free) - RAM_MARGIN_MIB)
    common = dict(model_path=path, model_name=name, projector_path=str(projector or ""), vision=projector is not None,
                  server_exe=exe, gpu=gpu, ctx=ctx, kv_q8=bool(plan.kv_q8), need_mib=need, free_mib=free,
                  fits=fits, model_bytes=model_bytes, projector_bytes=projector_bytes, unsure=unsure)
    if fits is False:
        held = _speech_running() if speech_running is None else speech_running
        core = "The Local model {:s} needs about {:s} GB of {:s}, {:s} GB is free".format(
            name, _gb(need), "graphics memory" if gpu else "memory", _gb(free or 0))
        msg = core + ": it was not started."
        if held:
            msg += " The speech server holds some of it (Stop Speech Server frees it)."
        return Setup("no_memory", msg, **common, core=core)
    return Setup("", "", **common)


def _speech_running() -> bool:
    try:
        from . import whisper_manager
        return bool(whisper_manager.running_port())
    except Exception:  # pylint: disable=broad-exception-caught
        return False


# ---------------------------------------------------------------------------
# The decision, and the one wording of what follows from it

class Decision(NamedTuple):
    """Where a tool's question goes.  *route*: ``chat`` (the chat's Local server), ``remote``, ``helper`` or ``none``.
    *code* (for ``none``): ``checking``, ``chat_starting``, ``no_model``, ``no_server``, ``no_vision``, ``no_memory``.
    *start*: a ``helper`` route that has to be started first.  *core*: the reason without what follows from it."""

    route: str
    code: str = ""
    message: str = ""
    start: bool = False
    setup: Setup | None = None
    core: str = ""


class Verdict(NamedTuple):
    """What the dialog says before a run, from the one decision the run acts on: the *line*'s text, its *level*, its
    *buttons*, and the *privacy* kind (``local``, ``external``, ``none``, ``remote``) the privacy line is worded from."""

    text: str
    level: str
    buttons: tuple[str, ...]
    privacy: str


Line = Verdict   # the name the first version had


def consequence(mode: str, purpose: str, vision: bool) -> tuple[str, str]:
    """``(kind, words)``: what follows for the tool when the model cannot be asked.  ``vision`` (Follow Subject's faces):
    it looks at what moves only; an External engine and a tool that has the agent do it: the agent does; else nothing
    can be asked."""
    if vision:
        return "vision", "faces are not found; looking at what moves only"
    if _external(mode) and purpose in AGENT_PURPOSES:
        extra = " (up to 50 captions, through the chat)" if purpose == "Translate Captions" else ""
        return "agent", "the job goes to your agent" + extra
    return "none", "nothing can be asked"


def refusal(code: str, core: str, mode: str, purpose: str, vision: bool, *, before: bool) -> str:
    """The one sentence for "the model cannot be asked": *before* the run ("it will not be started") for the dialog, or
    when it ran ("it was not started") for the tool's message.  A tool that goes on without a model says what it does
    itself (Follow Subject's note), so its message ends at the reason."""
    if code == "no_vision":
        return NO_VISION
    kind, words = consequence(mode, purpose, vision)
    started = ": it {:s} started".format("will not be" if before else "was not") if code == "no_memory" else ""
    if not before and kind == "vision":
        return core + started + "."
    return core + (started + ", " if started else ": ") + words + "."


def decide(operating_mode: str, cfg: Any, *, chat_running: bool, chat_starting: bool, vision: bool = False,
           existing_model_path: str = "", fresh: bool = False, purpose: str = "Find Highlights",
           setup: Callable[..., Setup | None] | None = None) -> Decision:
    """The one table of where a question goes (see the module's docstring).  No side effects.  *setup* reads the look at
    the model files (``None``: not there yet); the default makes it now, which is for a worker, never the main thread."""
    from . import ask_json
    kind = ask_json.engine_kind(operating_mode, cfg)
    if kind == "remote":
        return Decision("remote")
    if chat_starting:
        core = "Coworker's own Local model is starting"
        return Decision("none", "chat_starting", refusal("chat_starting", core, operating_mode, purpose, vision,
                                                         before=False), core=core)
    if chat_running:
        return Decision("chat")
    view = get_state()
    if is_alive():
        if vision and view.vision is False:
            return Decision("none", "no_vision", NO_VISION)
        return Decision("helper", start=False, setup=None)
    got = (setup or inspect_setup)(cfg, existing_model_path, fresh=fresh)
    if got is None:                              # the first look at the files is still going (on a thread)
        return Decision("none", "checking", CHECKING)
    if got.problem:
        return Decision("none", got.problem, refusal(got.problem, got.core, operating_mode, purpose, vision,
                                                     before=False), setup=got, core=got.core)
    if vision and not got.vision:
        return Decision("none", "no_vision", NO_VISION, setup=got)
    return Decision("helper", start=True, setup=got)


def verdict(decision: Decision, mode: str, purpose: str = "Find Highlights", vision: bool = False) -> Verdict | None:
    """The dialog's line and the privacy kind, from the same :class:`Decision` the run acts on (``None``: a Remote API,
    the dialog's own wording stands).  They can never disagree: a run that hands the job to the agent has
    ``privacy == "external"`` and says so; one that cannot ask anything has ``none``."""
    if decision.route == "chat":
        return Verdict("Uses the Local model that is running.", "INFO", (), "local")
    if decision.route == "remote":
        return None
    if decision.route == "helper":
        name = (decision.setup.model_name if decision.setup else "") or get_state().model_name or "set in Preferences"
        mins = int(IDLE_STOP_S // 60)
        if not decision.start:
            return Verdict("Uses the Local model {:s}, started for these tools (it stops by itself after {:d} minutes "
                           "without use).".format(name, mins), "INFO", (), "local")
        got = decision.setup
        size = ""
        if got is not None and got.need_mib:
            size = "about {:s} GB of {:s}; ".format(_gb(got.need_mib), "graphics memory" if got.gpu else "memory")
            if got.unsure:
                size += "{:s}, so it is tried anyway; ".format(got.unsure)
        return Verdict("Starts the Local model {:s} for this ({:s}stops by itself after {:d} minutes).".format(
            name, size, mins), "INFO", (), "local")
    kind, _words = consequence(mode, purpose, vision)
    privacy = "external" if kind == "agent" else ("none" if kind == "none" else "external")
    if decision.code == "checking":
        return Verdict(CHECKING, "INFO", (), privacy)
    if decision.code == "no_vision":
        return Verdict(NO_VISION, "ERROR", ("setup",), privacy)
    text = refusal(decision.code, decision.core, mode, purpose, vision, before=True)
    buttons: tuple[str, ...] = ()
    if decision.code in ("no_model", "no_server"):
        buttons = ("setup",)
    elif decision.code == "no_memory" and _speech_running():
        buttons = ("speech",)
    return Verdict(text, "ERROR" if kind == "none" or vision else "INFO", buttons, privacy)


def _line_for(decision: Decision, mode: str, vision: bool, purpose: str = "Find Highlights") -> Verdict | None:
    return verdict(decision, mode, purpose, vision)


def _gather() -> tuple[str, Any, str, bool, bool]:
    """``(operating_mode, cfg, existing_model_path, chat_running, chat_starting)`` now (needs ``bpy``).  *cfg* is a
    **copy** of the chat's config brought up to date with the preferences: nothing is written back, so the chat's own
    config (its port, set when its start switched it) is never touched."""
    import bpy  # pylint: disable=import-error,import-outside-toplevel
    mode, existing = "", ""
    cfg = _llm.get_config()
    try:
        prefs = bpy.context.preferences.addons[__package__].preferences
        mode = str(prefs.operating_mode)
        existing = str(getattr(prefs, "existing_model_path", "") or "")
        cfg = _llm.apply_server_prefs(cfg, prefs, bpy.path.abspath)
    except (KeyError, AttributeError):
        pass
    state = _llm.get_state()
    chat_starting = bool(_llm.start_in_progress())
    return mode, cfg, existing, bool(state.is_running), chat_starting


_SETUP_CACHE: dict[str, Any] = {"at": 0.0, "key": None, "setup": None, "thread": None}
_SETUP_TTL_S = 10.0
redraw_hook: Callable[[], None] | None = None


_redraw_wanted = [False]


def _request_redraw() -> None:
    """The check ended: the dialogs' line said "Checking..." and must be drawn again.  From any thread and without
    ``bpy`` (Blender's API is the main thread's): it raises a flag that :func:`_redraw_tick`, a timer the main thread
    installed, takes."""
    if redraw_hook is not None:
        redraw_hook()
        return
    _redraw_wanted[0] = True


def _redraw_tick() -> float:
    """The main thread's timer: draw every area again when a thread asked for it."""
    if _redraw_wanted[0]:
        _redraw_wanted[0] = False
        try:
            import bpy  # pylint: disable=import-error,import-outside-toplevel
            wm = bpy.context.window_manager
            for win in wm.windows if wm else ():
                for area in win.screen.areas:
                    area.tag_redraw()
        except Exception:  # pylint: disable=broad-exception-caught
            pass
    return 0.5


def install_redraw_timer() -> None:
    """Register the timer on the main thread (the add-on's start-up does)."""
    import bpy  # pylint: disable=import-error,import-outside-toplevel
    if not bpy.app.timers.is_registered(_redraw_tick):
        bpy.app.timers.register(_redraw_tick, first_interval=0.5, persistent=True)


def remove_redraw_timer() -> None:
    try:
        import bpy  # pylint: disable=import-error,import-outside-toplevel
        if bpy.app.timers.is_registered(_redraw_tick):
            bpy.app.timers.unregister(_redraw_tick)
    except Exception:  # pylint: disable=broad-exception-caught
        pass


def _key(cfg: Any, existing: str) -> tuple:
    return (existing, str(cfg.model_filename), str(cfg.llama_backend), int(cfg.local_ctx_size),
            bool(cfg.local_kv_cache_quant), str(cfg.llama_source), str(cfg.llama_path))


def _peek_setup(cfg: Any, existing: str, *, fresh: bool = False, **kw: Any) -> Setup | None:
    """The look at the model files as it was last made (any age), for the main thread: it never reads a file, never runs
    a program.  A cold or stale cache starts the look on a thread; ``None`` until there is a look for these settings.
    (*fresh* is for the tests: the look now, in the caller's thread.)"""
    key = _key(cfg, existing)
    if fresh:
        got = inspect_setup(cfg, existing, fresh=True, **kw)
        _SETUP_CACHE.update(at=clock(), key=key, setup=got)
        return got
    same = _SETUP_CACHE["key"] == key and _SETUP_CACHE["setup"] is not None
    if not same or clock() - float(_SETUP_CACHE["at"]) >= _SETUP_TTL_S:
        thread = _SETUP_CACHE["thread"]
        if thread is None or not thread.is_alive():
            def work() -> None:
                try:
                    got = inspect_setup(cfg, existing, **kw)
                except Exception as ex:  # pylint: disable=broad-exception-caught
                    print("[Coworker] helper_llm: looking at the Local model failed -- {:s}".format(str(ex)))
                    return
                _SETUP_CACHE.update(at=clock(), key=key, setup=got)
                _request_redraw()
            _SETUP_CACHE["thread"] = threading.Thread(target=work, name="bfacw-helper-look", daemon=True)
            _SETUP_CACHE["thread"].start()
    return _SETUP_CACHE["setup"] if same else None


_cached_setup = _peek_setup          # the name the first version had


def warm() -> None:
    """Start the look at the model files on a thread (needs ``bpy``): called once the add-on is up and when a preference
    that shapes the start changes, so the first dialog or tool finds it done."""
    try:
        mode, cfg, existing, _r, _s = _gather()
        _peek_setup(cfg, existing)
    except Exception:  # pylint: disable=broad-exception-caught
        pass


def _decide_now(vision: bool, purpose: str) -> tuple[Decision, str, Any, str]:
    mode, cfg, existing, running, starting = _gather()
    return decide(mode, cfg, chat_running=running, chat_starting=starting, vision=vision, purpose=purpose,
                  existing_model_path=existing, setup=_peek_setup), mode, cfg, existing


def decide_now(vision: bool = False, *, fresh: bool = False, purpose: str = "Find Highlights") -> tuple[Decision, str, Any]:
    """:func:`decide` for the preferences and the chat as they are (needs ``bpy``); also the mode and the config."""
    del fresh
    decision, mode, cfg, _existing = _decide_now(vision, purpose)
    return decision, mode, cfg


def dialog_line(vision: bool = False, purpose: str = "Find Highlights") -> Verdict | None:
    """The line a dialog shows before the run (needs ``bpy``): what will happen with the model.  ``None``: the
    dialog's own wording stands (a Remote API).  The one function every affected dialog draws."""
    try:
        decision, mode, _cfg, _existing = _decide_now(vision, purpose)
    except Exception as ex:  # pylint: disable=broad-exception-caught  # a dialog must always draw
        print("[Coworker] helper_llm.dialog_line: {:s}".format(str(ex)))
        return None
    return verdict(decision, mode, purpose, vision)


def privacy_kind(kind: str, vision: bool = False, purpose: str = "Find Highlights") -> str:
    """The kind a dialog's privacy line is worded from (``ask_json.engine_kind``'s), after the helper, from the same
    decision as the dialog's line: ``local`` when the chat's server or the helper reads it, ``external`` when the job
    goes to the agent, ``none`` when nothing can be asked."""
    if kind == "remote":
        return kind
    try:
        decision, mode, _cfg, _existing = _decide_now(vision, purpose)
        got = verdict(decision, mode, purpose, vision)
    except Exception:  # pylint: disable=broad-exception-caught
        return kind
    return got.privacy if got is not None else kind


def can_serve() -> bool:
    """A job could be asked now: the chat's Local server, or a helper that can run (needs ``bpy``).  Cheap: for polls."""
    try:
        decision, _mode, _cfg, _existing = _decide_now(False, "Translate Captions")
    except Exception:  # pylint: disable=broad-exception-caught
        return False
    return decision.route in ("chat", "helper")


def draw_line(layout: Any, vision: bool = False, width: int = 52, purpose: str = "Find Highlights") -> None:
    """Draw :func:`dialog_line` on *layout* (a dialog's ``self.layout``): the text, wrapped, and its buttons."""
    import textwrap
    line = dialog_line(vision, purpose)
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
    """The ``ask_json.Unavailable`` for "the helper cannot serve": on an External engine every reason is kind ``external``
    (the tools that hand the job to the agent do; the reason stays in the message), else ``no_engine``."""
    from . import ask_json
    kind = "external" if _external(mode) and code != "no_vision" else ("no_vision" if code == "no_vision" else "no_engine")
    err = ask_json.Unavailable(message, kind)
    err.code = code  # type: ignore[attr-defined]
    return err


def _claim_locked(cfg: Any, existing: str, mode: str, vision: bool, phase: str, setup: Setup | None) -> int:
    """Mark a start under the lock; the generation of this start."""
    global _last_start
    _state.gen += 1
    _last_start = (cfg, existing, mode, vision)
    _state.phase, _state.error, _state.fail_code, _state.port, _state.pid = phase, "", "", 0, 0
    _state.stopped_by = ""
    _state.mode = mode
    _state.in_flight = 0
    _state.started_at = _state.last_used = clock()
    _state.note = ""
    if setup is not None:
        _fill_locked(setup)
    return _state.gen


def _fill_locked(setup: Setup) -> None:
    _state.model_name, _state.vision, _state.ctx = setup.model_name, setup.vision, setup.ctx
    _state.note = setup.unsure


def _ensure_idle_thread() -> None:
    global _idle_thread, _idle_running
    with _lock:
        if _idle_running:
            return
        _idle_running = True
        _idle_thread = threading.Thread(target=_idle_loop, name="bfacw-helper-idle", daemon=True)
        _idle_thread.start()


def begin_start(cfg: Any, setup: Setup, mode: str = "", vision: bool = False) -> None:
    """Claim the start and launch the server for *setup* on a worker thread; returns at once.  Raises ``Unavailable``
    when the chat's Local server runs or starts (one Local model at a time) or *setup* cannot start.  A helper that is
    starting or ready is left alone: no second start.  (The start the tools make, :func:`kick`, looks at the files and
    the memory first, on its own thread.)"""
    if setup.problem:
        raise _unavailable(setup.message, setup.problem, mode)
    with _lock:
        if _running_locked():
            return
        if _llm.get_state().is_running or _llm.start_in_progress():
            raise _unavailable("Coworker's own Local model is running or starting: it serves these tools.",
                               "chat_starting", mode)
        gen = _claim_locked(cfg, setup.model_path, mode, vision, "starting", setup)
    threading.Thread(target=_launch, args=(gen, cfg, setup), name="bfacw-helper-start", daemon=True).start()
    _ensure_idle_thread()


def kick(cfg: Any, existing: str, mode: str = "", vision: bool = False) -> None:
    """Claim a start and make it on a thread: look at the model files, check the memory (read again, right now), then
    launch.  Returns at once.  A start already claimed, or a helper running, is left alone; the chat's own Local server
    running or starting is a refusal.  What the check finds is in the state (``failed`` with a ``fail_code``): the
    tool's worker sees it in :func:`ensure_ready`."""
    with _lock:
        if _running_locked():
            return
        if _llm.get_state().is_running or _llm.start_in_progress():
            return                                  # the chat's server serves; the decision said so
        gen = _claim_locked(cfg, existing, mode, vision, "checking", None)
    threading.Thread(target=_start_checked, args=(gen, cfg, existing, mode, vision), name="bfacw-helper-start",
                     daemon=True).start()
    _ensure_idle_thread()


def _start_checked(gen: int, cfg: Any, existing: str, mode: str, vision: bool) -> None:
    try:
        setup = inspect_setup(cfg, existing, fresh=True)           # on this thread: the files, nvidia-smi, the memory now
    except Exception as ex:  # pylint: disable=broad-exception-caught
        _fail(gen, "The Local model could not be looked at: {:s}".format(str(ex) or type(ex).__name__), "failed")
        return
    _SETUP_CACHE.update(at=clock(), key=_key(cfg, existing), setup=setup)
    _request_redraw()
    with _lock:
        if _state.gen != gen:
            return
        if _llm.get_state().is_running or _llm.start_in_progress():
            problem, core = "chat_starting", "Coworker's own Local model is starting"
        elif setup.problem:
            problem, core = setup.problem, setup.core
        elif vision and not setup.vision:
            problem, core = "no_vision", NO_VISION
        else:
            problem, core = "", ""
        if not problem:
            _fill_locked(setup)
            _state.phase = "starting"
    if problem:
        _fail(gen, core, problem)
        return
    _launch(gen, cfg, setup)


def _fail(gen: int, message: str, code: str = "failed") -> None:
    """The start of generation *gen* failed: the state says why (if it is still the current start)."""
    global _proc
    proc = None
    with _lock:
        if _state.gen != gen:
            return
        proc, _proc = _proc, None
        _state.phase, _state.error, _state.fail_code, _state.port, _state.pid = "failed", message, code, 0, 0
        _state.gen += 1
    _terminate(proc)
    print("[Coworker] helper model: {:s}".format(message.splitlines()[0] if message else "failed"))


def _launch(gen: int, cfg: Any, setup: Setup) -> None:
    """On the start thread: build the command line (the chat's functions), launch, then watch."""
    global _proc
    try:
        exe = setup.server_exe
        port = pick_port(avoid=int(getattr(cfg, "local_port", 0) or 0))
        free = free_vram_mib(True) if setup.gpu else None
        slots = 1
        ngl = _llm.autodetect_gpu_layers(Path(setup.model_path), setup.ctx, free_mib=free,
                                         projector_bytes=setup.projector_bytes, kv_q8=setup.kv_q8, slots=slots) \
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
                os.replace(log_path(), log_path().with_suffix(".prev.log"))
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


def _exit_message(proc: Any) -> str:
    tail = _log_tail()
    msg = "The Local model's server exited (exit code {:d}{:s}).".format(
        int(proc.returncode), _llm._describe_exit_code(int(proc.returncode)))  # pylint: disable=protected-access
    if tail and _llm._log_looks_like_gpu_oom(tail):  # pylint: disable=protected-access
        msg += "\n\n" + _llm._gpu_oom_hint()  # pylint: disable=protected-access
    if tail:
        msg += "\n\n--- llama-server log (last lines) ---\n" + tail
    return msg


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
            _fail(gen, _exit_message(proc).replace("server exited (", "server exited while starting (", 1))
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


def stop(reason: str = "", by: str = "user", only_if: Callable[[HelperState], bool] | None = None) -> bool:
    """Stop the helper (and any leftover of its kind this window launched).  ``True`` when something ran.
    *by*: ``idle``, ``user``, ``chat`` or ``closing`` (a job that asks again after an idle stop starts it again).
    *only_if*: decided under the same lock as the stop (the idle stop: a question that arrives after it starts a fresh
    server, one that arrived before it is never cut)."""
    global _proc
    with _lock:
        if only_if is not None and not only_if(_state):
            return False
        was = _state.phase in ("checking", "starting", "ready")
        proc, _proc = _proc, None
        _state.gen += 1
        _state.phase, _state.port, _state.pid = "off", 0, 0
        _state.error, _state.stopped_by, _state.fail_code = reason, by, ""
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
    remove_redraw_timer()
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


def _mark_died(proc: Any) -> None:
    """A server that ended on its own while ready: ``failed`` with its last log lines, never restarted by itself."""
    global _proc
    with _lock:
        if _state.phase != "ready" or _proc is not proc:
            return
        gen = _state.gen
    _fail(gen, _exit_message(proc) if proc.returncode is not None else "The Local model's server ended.")


def check_idle(now: float | None = None) -> bool:
    """Stop the helper when it is ready, no request is out and it has been unused for :data:`IDLE_STOP_S` (decided and
    marked under one lock); also notices a server that died on its own (``failed``, with its log lines).  ``True`` when
    it stopped or marked it."""
    t = clock() if now is None else now
    with _lock:
        proc = _proc
        dead = _state.phase == "ready" and (proc is None or proc.poll() is not None)
    if dead:
        _mark_died(proc)
        return True
    return stop("it was not used for {:d} minutes".format(int(IDLE_STOP_S // 60)), "idle",
                only_if=lambda s: s.phase == "ready" and s.in_flight == 0 and t - s.last_used >= IDLE_STOP_S)


def _idle_loop() -> None:
    global _idle_running
    while True:
        sleep(IDLE_CHECK_S)
        check_idle()
        with _lock:
            if _state.phase not in ("checking", "starting", "ready"):
                _idle_running = False            # under the lock a start takes: it starts a new timer, never none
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


def status_text(seconds: float) -> str:
    """The line while it starts: ``Starting the Local model, 12 s``."""
    return "{:s}, {:d} s".format(STARTING_TEXT, int(seconds))


def _failure_error(code: str, error: str, mode: str, purpose: str, vision: bool) -> Exception:
    """The ``Unavailable`` for a start that failed (the check's reason, or the server's exit with its log lines)."""
    if code == "failed":
        kind, words = consequence(mode, purpose, vision)
        clause = "; {:s}".format(words) if kind == "agent" else ""
        return _unavailable("The Local model did not start{:s}: {:s}".format(clause, error or "no reason given"), code, mode)
    return _unavailable(refusal(code, error, mode, purpose, vision, before=False), code, mode)


def ensure_ready(purpose: str = "Find Highlights", vision: bool = False) -> int:
    """On the worker: wait until the helper answers and return its port.  Raises ``Unavailable`` when the check said no
    or the start failed (with the server's last log lines) or was stopped.  A failure is remembered for the job: its
    next questions fail at once instead of starting again (a server that died on its own is not started again within
    the run).  A helper that the idle time stopped between two questions of a long job is started again, with the check
    made again.  Esc (the tool's stop) ends this wait only: the start goes on while another tool waits or a request is
    out, and stops when nobody is left."""
    if _job.failure is not None:
        raise _job.failure
    should_stop = _job.should_stop or (lambda: False)
    announced = ""
    restarted = False
    with _lock:
        _state.waiters += 1
    try:
        while True:
            with _lock:
                phase, port, err, by = _state.phase, _state.port, _state.error, _state.stopped_by
                code, mode = _state.fail_code, _state.mode
                proc = _proc
                alive = proc is not None and proc.poll() is None
                last = _last_start
            if phase == "ready" and alive and port:
                touch()
                if announced and _job.progress is not None:
                    _job.progress(READY_TEXT)           # the line stops saying "starting" while the first question is out
                return port
            if phase == "ready":                        # the process ended on its own: failed, with its log lines
                _mark_died(proc)
                continue
            if phase == "failed":
                _job.failure = _failure_error(code or "failed", err, mode, purpose, vision)
                raise _job.failure
            if phase == "off":
                if by == "idle" and last is not None and not restarted:
                    restarted = True
                    kick(*last)
                    continue
                _job.failure = _unavailable(err or "The Local model was stopped.", "stopped", mode)
                raise _job.failure
            text = CHECKING_TEXT if phase == "checking" else STARTING_TEXT
            if text != announced and _job.progress is not None:
                announced = text
                _job.progress(text)
            if should_stop():
                with _lock:
                    left = _state.waiters - 1
                    nobody = left <= 0 and _state.in_flight == 0 and _state.phase in ("checking", "starting")
                if nobody:
                    stop("stopped by the user while it started", "user")
                _job.failure = _unavailable("Starting the Local model was stopped: nothing was asked.", "stopped", mode)
                raise _job.failure
            sleep(POLL_S)
    finally:
        with _lock:
            _state.waiters = max(0, _state.waiters - 1)


# ---------------------------------------------------------------------------
# For ask_json: the target and the transport of the helper route

def lazy_target() -> tuple[str, str, str]:
    """The target of a helper route: a local URL whose port the transport fills in once the helper answers."""
    return ("http://127.0.0.1:{:d}/v1/chat/completions".format(PLACEHOLDER_PORT), "", "")


def endpoint_key() -> str:
    """What ``ask_json`` remembers "this endpoint refused ``response_format``" by, for the helper: its model (never the
    placeholder URL, which every helper shares)."""
    with _lock:
        name = _state.model_name
    return "helper:" + (name or str(_SETUP_CACHE["setup"].model_name if _SETUP_CACHE["setup"] else ""))


def wrap_transport(transport: Callable[..., Any], purpose: str = "Find Highlights",
                   vision: bool = False) -> Callable[..., Any]:
    """*transport* that waits for the helper first (:func:`ensure_ready`), points the request at its port and keeps
    the helper alive while the request is out (counted before the wait, so the idle stop cannot slip in between)."""
    def wrapped(url: str, *args: Any, **kwargs: Any) -> Any:
        with job():
            port = ensure_ready(purpose, vision)
            return transport(url.replace(":{:d}/".format(PLACEHOLDER_PORT), ":{:d}/".format(port), 1), *args, **kwargs)
    wrapped.error_kind = getattr(transport, "error_kind", None)  # type: ignore[attr-defined]
    wrapped.endpoint_key = endpoint_key  # type: ignore[attr-defined]
    return wrapped


class Routed(NamedTuple):
    """What :func:`resolve` found: the ``(url, key, model)`` to ask, and whether it is the helper's (lazy)."""

    target: tuple[str, str, str]
    helper: bool


def resolve(purpose: str = "This tool", vision: bool = False,
            fetch: Callable[[str], dict[str, Any]] | None = None) -> Routed:
    """Where *purpose*'s questions go now (needs ``bpy``; nothing slow: only cached values are read).  For the helper
    route the start is begun here on a thread (the look at the files and the memory check are made there, right before
    the launch) and the target is lazy.  Raises ``ask_json.Unavailable`` with what to do."""
    from . import ask_json
    mode, cfg, existing, running, starting = _gather()
    decision = decide(mode, cfg, chat_running=running, chat_starting=starting, vision=vision, purpose=purpose,
                      existing_model_path=existing, setup=_peek_setup)
    return _act(decision, mode, cfg, existing, purpose, vision, fetch, ask_json)


def _act(decision: Decision, mode: str, cfg: Any, existing: str, purpose: str, vision: bool,
         fetch: Callable[[str], dict[str, Any]] | None, ask_json: Any) -> Routed:
    if decision.route == "remote":
        return Routed(ask_json.engine_target(mode, cfg, False, purpose=purpose, vision=vision, fetch=fetch), False)
    if decision.route == "chat":
        local = copy.copy(cfg)                                 # the chat's Local server, whatever the chat's mode
        local.mode = "local"
        return Routed(ask_json.engine_target("LOCAL_LLM", local, True, purpose=purpose, vision=vision, fetch=fetch),
                      False)
    if decision.route == "helper" or decision.code == "checking":
        if decision.start or decision.code == "checking":
            kick(cfg, existing, mode, vision)
        return Routed(lazy_target(), True)
    raise _unavailable(decision.message, decision.code, mode)
