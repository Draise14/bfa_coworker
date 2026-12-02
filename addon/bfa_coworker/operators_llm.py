# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Operators for local LLM management: download, start/stop, scan, select.
"""

__all__ = (
    "_BFACW_OT_download_model",
    "_BFACW_OT_cancel_download",
    "_BFACW_OT_confirm_model_download",
    "_BFACW_OT_start_llm",
    "_BFACW_OT_stop_llm",
    "_BFACW_OT_download_llama_server",
    "_BFACW_OT_remove_llama_server",
    "_BFACW_OT_open_llama_server_folder",
    "_BFACW_OT_scan_existing_models",
    "_BFACW_OT_select_preset",
    "_BFACW_OT_select_existing_model",
    "_BFACW_OT_open_models_dir",
    "_BFACW_OT_set_ctx_preset",
)

import bpy  # pylint: disable=import-error
from bpy.props import IntProperty, StringProperty  # pylint: disable=import-error

import os
import sys
import threading
from pathlib import Path

from .shared import effective_ports, get_llm_manager, mark_preferences_changed, set_user_pref

import webbrowser


# ---------------------------------------------------------------------------
# Download Model

class _BFACW_OT_download_model(bpy.types.Operator):  # type: ignore[misc]
    bl_idname = "bfacw.download_model"
    bl_label = "Download Model"
    bl_description = "Download the configured GGUF model from HuggingFace and start llama-server"

    _timer: float | None = None
    _thread = None
    _error: str = ""
    _done: bool = False
    _start_msg_shown: bool = False
    _latest_progress: str = ""
    _model_dest: str = ""  # Path to check after download

    def modal(self, context: bpy.types.Context, event: bpy.types.Event) -> set[str]:
        del event

        llm = get_llm_manager()
        state = llm.get_state()

        if not self._start_msg_shown:
            self.report({"INFO"}, "Download started -- see Preferences for progress")
            self._start_msg_shown = True

        # Show progress if it changed.
        prog = state.download_progress
        if prog and prog != self._latest_progress:
            self._latest_progress = prog
            if "error" in prog.lower() or "timed out" in prog.lower():
                self.report({"ERROR"}, prog)
            elif "complete" in prog.lower():
                self.report({"INFO"}, prog)

        # Surface errors from the error field (not just progress text).
        if state.error and state.error != self._error:
            self._error = state.error
            self.report({"ERROR"}, state.error)

        if not self._done:
            # Re-draw preferences so the progress label updates.
            for wm in bpy.data.window_managers:
                for win in wm.windows:
                    for area in win.screen.areas:
                        if area.type == 'PREFERENCES':
                            area.tag_redraw()
            return {'PASS_THROUGH'}

        if self._timer is not None:
            bpy.app.timers.unregister(self._timer)

        # Redraw all PREFERENCES areas so the status updates immediately.
        for wm in bpy.data.window_managers:
            for win in wm.windows:
                for area in win.screen.areas:
                    if area.type == 'PREFERENCES':
                        area.tag_redraw()

        if state.is_running and not state.error:
            self.report({"INFO"}, "Model downloaded and llama-server is running")
            return {"FINISHED"}
        # If the model file was downloaded, report success even if there's
        # a stale error from a transient direct-download failure.
        model_path = Path(self._model_dest) if self._model_dest else None
        if model_path and model_path.exists():
            self.report({"INFO"}, "Model downloaded to {:s}".format(str(model_path)))
            return {"FINISHED"}
        if self._error:
            self.report({"ERROR"}, self._error)
            return {"CANCELLED"}
        self.report({"ERROR"}, self._error or "Download failed")
        return {"CANCELLED"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        llm = get_llm_manager()
        prefs = context.preferences.addons[__package__].preferences

        cfg = llm.get_config()
        cfg.model_repo_id = prefs.model_repo_id
        cfg.model_filename = prefs.model_filename
        cfg.downloaded_models_dir = prefs.downloaded_models_dir
        cfg.local_ctx_size = prefs.local_ctx_size
        cfg.hf_token = prefs.hf_token
        _bridge_port, _mcp_port, _llm_port = effective_ports(prefs)
        cfg.local_port = _llm_port
        llm.set_config(cfg)

        # Store expected model path for completion check.
        models_dir = Path(prefs.downloaded_models_dir) if prefs.downloaded_models_dir else (Path.home() / "bfa_coworker_models")
        if prefs.model_filename:
            self._model_dest = str(models_dir / prefs.model_filename)

        self._done = False
        self._error = ""
        self._start_msg_shown = False
        self._latest_progress = ""

        # download_model returns None immediately -- we poll state for completion.
        llm.download_model(progress_callback=None)

        self._timer = bpy.app.timers.register(
            _make_download_poll(self),
            first_interval=0.5,
            persistent=True,
        )

        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}


def _make_download_poll(op):
    def _poll() -> float | None:
        llm = get_llm_manager()
        state = llm.get_state()
        # Download is done when the active flag clears AND
        # either the server is running, the model file exists, or there was an error.
        if not state.download_active:
            op._done = True
            op._error = state.error
            # If no error but model file exists, check if we should auto-set existing_model_path.
            if not state.error and op._model_dest and Path(op._model_dest).exists():
                pass  # The model file is there -- download succeeded.
            return None
        for wm in bpy.data.window_managers:
            for win in wm.windows:
                for area in win.screen.areas:
                    if area.type == 'PREFERENCES':
                        area.tag_redraw()
        return 0.5
    return _poll


# ---------------------------------------------------------------------------
# Cancel Download

class _BFACW_OT_cancel_download(bpy.types.Operator):  # type: ignore[misc]
    bl_idname = "bfacw.cancel_download"
    bl_label = "Cancel Download"
    bl_description = "Cancel the in-progress model download"

    def execute(self, context: bpy.types.Context) -> set[str]:
        del context
        llm = get_llm_manager()
        llm.cancel_download()
        self.report({"INFO"}, "Cancelling download...")
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Confirm Model Download

def _redraw_preferences() -> None:
    """Tag every PREFERENCES area for redraw (download progress lives there)."""
    for wm in bpy.data.window_managers:
        for win in wm.windows:
            for area in win.screen.areas:
                if area.type == 'PREFERENCES':
                    area.tag_redraw()


def _make_confirm_download_poll(op):
    """Timer poll: flip ``op._done`` once the model download finishes."""
    def _poll() -> float | None:
        state = get_llm_manager().get_state()
        if state.download_active:
            _redraw_preferences()
            return 0.5
        op._done = True
        op._error = state.error
        return None
    return _poll


def _continue_agent_start_after_download() -> None:
    """Continue a stalled agent start once the model download finished.

    Runs from a main-thread timer after llama-server is healthy.  Falls back to
    a status message if the operator cannot be invoked from this context.
    """
    try:
        props = bpy.context.window_manager.bfacw_chat_props  # type: ignore[attr-defined]
    except Exception:  # pylint: disable=broad-exception-caught
        props = None
    for wm in bpy.data.window_managers:
        for win in wm.windows:
            try:
                with bpy.context.temp_override(window=win):
                    bpy.ops.bfacw.agent_start()
                return None
            except Exception:  # pylint: disable=broad-exception-caught
                continue
    if props is not None:
        props.chat_status = "Model ready -- press 'Start Coworker' to connect."
    return None


class _BFACW_OT_confirm_model_download(bpy.types.Operator):  # type: ignore[misc]
    bl_idname = "bfacw.confirm_model_download"
    bl_label = "Download Model?"
    bl_description = (
        "The selected model is not on disk yet. Confirm to download it from "
        "HuggingFace before llama-server starts, or cancel to configure a "
        "model manually"
    )

    _timer: float | None = None
    _done: bool = False
    _error: str = ""
    _model_dest: str = ""

    def invoke(self, context: bpy.types.Context, event: bpy.types.Event) -> set[str]:
        del event
        info = get_llm_manager().get_pending_model_download() or {}
        if not info.get("filename"):
            self.report(
                {"ERROR"},
                "No model is configured -- pick one in Preferences \u2192 Local LLM",
            )
            return {"CANCELLED"}
        return context.window_manager.invoke_props_dialog(self, width=460)

    def draw(self, context: bpy.types.Context) -> None:
        del context
        info = get_llm_manager().get_pending_model_download() or {}
        layout = self.layout
        layout.label(text="This model has not been downloaded yet.", icon='INFO')
        layout.label(text="Model: {:s}".format(info.get("filename") or "(unknown)"))
        disk = info.get("disk_hint") or ""
        if disk:
            layout.label(text="Download size: about {:s}".format(disk))
        else:
            layout.label(text="Download size: several GB (exact size unknown)")
        dest = info.get("dest") or ""
        if dest:
            layout.label(text="Destination: {:s}".format(dest))
        layout.separator()
        layout.label(text="It will be downloaded from HuggingFace, which can")
        layout.label(text="take several minutes on a slow connection.")
        layout.label(text="Cancel to choose a different model or to point at an")
        layout.label(text="existing .gguf file in Preferences.")

    def execute(self, context: bpy.types.Context) -> set[str]:
        llm = get_llm_manager()
        info = llm.get_pending_model_download() or {}
        self._model_dest = info.get("dest") or ""
        self._done = False
        self._error = ""
        # Async download; progress is shown in Preferences.
        llm.download_model(progress_callback=None)
        self._timer = bpy.app.timers.register(
            _make_confirm_download_poll(self), first_interval=0.5, persistent=True)
        context.window_manager.modal_handler_add(self)
        self.report({"INFO"}, "Downloading model -- see Preferences for progress")
        return {'RUNNING_MODAL'}

    def modal(self, context: bpy.types.Context, event: bpy.types.Event) -> set[str]:
        del event
        if not self._done:
            _redraw_preferences()
            return {'PASS_THROUGH'}

        if self._timer is not None:
            try:
                bpy.app.timers.unregister(self._timer)
            except Exception:  # pylint: disable=broad-exception-caught
                pass
            self._timer = None

        props = context.window_manager.bfacw_chat_props  # type: ignore[attr-defined]
        llm = get_llm_manager()
        model_ok = bool(self._model_dest) and Path(self._model_dest).exists()
        if not model_ok:
            err = llm.get_state().error or "Model download failed"
            props.chat_status = "Error: " + err
            self.report({"ERROR"}, err)
            return {"CANCELLED"}

        # Download succeeded -- bring the server up, then continue the start.
        props.chat_status = "Model downloaded -- starting llama-server..."

        _stop_tok = llm.stop_token()    # a Stop after this press cancels this start (#719)

        def _bring_up_server() -> None:
            proc = llm.start_local_llama(stop_token=_stop_tok)
            if proc is None:
                if llm.last_start_was_cancelled():
                    return      # Stop came first: nothing launched, no error (#719)
                err = llm.get_state().error or "llama-server failed to start"
                bpy.app.timers.register(
                    lambda e=err: setattr(props, "chat_status", "Error: " + e))
                return
            if not llm.wait_until_ready(timeout=300.0, proc=proc):
                if llm.stopped_by_user(proc):     # Stop while it loaded (#543)
                    bpy.app.timers.register(lambda: setattr(props, "chat_status", "Stopped"))
                    return
                err = llm.get_state().error or "llama-server did not become ready"
                bpy.app.timers.register(
                    lambda e=err: setattr(props, "chat_status", "Error: " + e))
                return
            bpy.app.timers.register(
                _continue_agent_start_after_download, first_interval=0.1)

        threading.Thread(target=_bring_up_server, daemon=True).start()
        self.report({"INFO"}, "Model downloaded -- starting llama-server...")
        return {"FINISHED"}

    def cancel(self, context: bpy.types.Context) -> set[str]:
        del context
        llm = get_llm_manager()
        llm.clear_pending_model_download()
        llm.clear_error()
        try:
            props = bpy.context.window_manager.bfacw_chat_props  # type: ignore[attr-defined]
            props.chat_status = (
                "Model download cancelled -- pick a smaller model, or set an "
                "existing .gguf in Preferences \u2192 Local LLM, then Start Coworker."
            )
        except Exception:  # pylint: disable=broad-exception-caught
            pass
        self.report({"INFO"}, "Model download cancelled")
        return {"CANCELLED"}


# ---------------------------------------------------------------------------
# Start Local LLM

class _BFACW_OT_start_llm(bpy.types.Operator):  # type: ignore[misc]
    bl_idname = "bfacw.start_llm"
    bl_label = "Start Local LLM"
    bl_description = "Start the local llama-server with the configured model"

    def execute(self, context: bpy.types.Context) -> set[str]:
        llm = get_llm_manager()
        prefs = context.preferences.addons[__package__].preferences

        cfg = llm.get_config()
        # Every preference that shapes the command line (#543).
        llm.apply_server_prefs(cfg, prefs, bpy.path.abspath)
        _bridge_port, _mcp_port, _llm_port = effective_ports(prefs)
        cfg.local_port = _llm_port
        llm.set_config(cfg)

        # Never let llama-server trigger an implicit multi-GB download: if the
        # model is not on disk (and not cached), stall the launch and ask the
        # user to confirm the download first.
        if not llm.get_state().is_running:
            _existing = prefs.existing_model_path
            _ready, _info = llm.check_local_model_ready(
                _existing if _existing and os.path.isfile(_existing) else None)
            if not _ready:
                llm.set_pending_model_download(_info)
                _result = bpy.ops.bfacw.confirm_model_download('INVOKE_DEFAULT')
                return {"CANCELLED"} if _result == {"CANCELLED"} else {"FINISHED"}

        _stop_tok = llm.stop_token()    # a Stop after this press cancels this start (#719)

        def _do_start():
            # If an existing model path is set, use it directly.
            existing_path = prefs.existing_model_path
            if existing_path and os.path.isfile(existing_path):
                proc = llm.start_local_llama(model_path=existing_path, stop_token=_stop_tok)
            else:
                proc = llm.start_local_llama(stop_token=_stop_tok)
            if proc is None:
                return  # Error already set by start_local_llama.
            # Wait for the server to become healthy and surface the result.
            # 300 s like the chat's Start: a cold 27B load took 115 s (#543).
            ready = llm.wait_until_ready(timeout=300.0, proc=proc)
            state = llm.get_state()
            if ready or llm.stopped_by_user(proc):    # Stop while it loaded is no error (#543)
                state_error = ""
            else:
                state_error = state.error or "llama-server failed to start"
            # Report back on the main thread via a timer.
            def _report():
                # Redraw preferences so the status updates.
                for wm in bpy.data.window_managers:
                    for win in wm.windows:
                        for area in win.screen.areas:
                            if area.type == 'PREFERENCES':
                                area.tag_redraw()
                return None
            bpy.app.timers.register(_report, first_interval=0.1)
            if state_error:
                print("[Coworker] start_llm: {:s}".format(state_error))

        thread = threading.Thread(target=_do_start, daemon=True)
        thread.start()

        self.report({"INFO"}, "Starting llama-server in background...")
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Stop Local LLM

class _BFACW_OT_stop_llm(bpy.types.Operator):  # type: ignore[misc]
    bl_idname = "bfacw.stop_llm"
    bl_label = "Stop Local LLM"
    bl_description = "Stop the local llama-server"

    # True: stop the Local model a video tool started for itself (#757), not the chat's server.
    helper: bpy.props.BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore[valid-type]

    def execute(self, context: bpy.types.Context) -> set[str]:
        del context
        if self.helper:
            from . import helper_llm
            helper_llm.stop("stopped by the user", "user")
            self.report({"INFO"}, "The video tools' model stopped")
            return {"FINISHED"}
        llm = get_llm_manager()
        llm.stop_local_llama()
        self.report({"INFO"}, "llama-server stopped")
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Download llama-server

class _BFACW_OT_download_llama_server(bpy.types.Operator):  # type: ignore[misc]
    bl_idname = "bfacw.download_llama_server"
    bl_label = "Download llama-server"
    bl_description = (
        "Download and install the llama-server binary from GitHub releases.\n"
        "Select the GPU backend above (Auto / CUDA / Vulkan / CPU) before downloading.\n"
        "The addon bundles its own copy -- no manual PATH setup needed.\n"
        "To use a custom llama.cpp build instead, add its folder to your PATH:\n"
        "  Windows: System Properties -> Environment Variables -> Path\n"
        "  macOS/Linux: export PATH=\"/path/to/llama.cpp/build/bin:$PATH\""
    ) if sys.platform != "darwin" else (
        # Blender started from the Finder does not see an exported PATH (#684).
        "Download and install the llama-server binary from GitHub releases.\n"
        "The addon bundles its own copy -- no PATH setup needed.\n"
        "To use your own llama.cpp build instead (for example brew install llama.cpp), choose "
        "Custom as the source above and give the full path to llama-server, "
        "such as /opt/homebrew/bin/llama-server."
    )

    force: bpy.props.BoolProperty(
        name="Force update",
        description="Re-download even if llama-server is already installed",
        default=False,
    )

    _timer: float | None = None
    _thread: threading.Thread | None = None
    _done: bool = False
    _error: str = ""
    _latest_progress: str = ""

    def modal(self, context: bpy.types.Context, event: bpy.types.Event) -> set[str]:
        del event

        llm = get_llm_manager()
        state = llm.get_state()

        # Show progress if it changed.
        prog = state.download_progress
        if prog and prog != self._latest_progress:
            self._latest_progress = prog
            if "Error" in prog or "fail" in prog.lower():
                self.report({"ERROR"}, prog)
            elif "installed" in prog.lower() or "already" in prog.lower():
                self.report({"INFO"}, prog)

        if not self._done:
            for wm in bpy.data.window_managers:
                for win in wm.windows:
                    for area in win.screen.areas:
                        if area.type == 'PREFERENCES':
                            area.tag_redraw()
            return {'PASS_THROUGH'}

        if self._timer is not None:
            bpy.app.timers.unregister(self._timer)

        # Redraw all PREFERENCES areas so the status updates immediately.
        for wm in bpy.data.window_managers:
            for win in wm.windows:
                for area in win.screen.areas:
                    if area.type == 'PREFERENCES':
                        area.tag_redraw()

        if self._error:
            self.report({"ERROR"}, self._error)
            return {"CANCELLED"}
        else:
            self.report({"INFO"}, "llama-server downloaded and installed")
            return {"FINISHED"}

    def execute(self, context: bpy.types.Context) -> set[str]:
        llm = get_llm_manager()
        prefs = context.preferences.addons[__package__].preferences

        # Check if already installed (skip if force update).
        if not self.force:
            existing = llm.find_llama_server()
            if existing:
                self.report({"INFO"}, "llama-server already available at: {:s}".format(existing))
                return {"FINISHED"}

        # For force update, remove existing binaries first.
        if self.force:
            llm.remove_llama_server()

        self._done = False
        self._error = ""
        self._latest_progress = ""

        # Get the selected backend from preferences.
        backend = getattr(prefs, "llama_backend", "auto")

        def _do_download():
            # Whatever happens, the operator must finish (an error that escaped
            # this thread left the download bar hanging forever, #684).
            try:
                result = llm.download_llama_server(backend=backend)
                if result is None:
                    self._error = llm.get_state().error or "Download failed"
            except Exception as ex:  # pylint: disable=broad-exception-caught
                self._error = "Failed to download llama-server: {:s}".format(
                    str(ex) or type(ex).__name__)
            finally:
                self._done = True

        self._thread = threading.Thread(target=_do_download, daemon=True)
        self._thread.start()

        self._timer = bpy.app.timers.register(
            _make_llama_download_poll(self),
            first_interval=0.5,
            persistent=True,
        )

        context.window_manager.modal_handler_add(self)
        return {'RUNNING_MODAL'}


def _make_llama_download_poll(op):
    def _poll() -> float | None:
        if op._done:
            return None
        for wm in bpy.data.window_managers:
            for win in wm.windows:
                for area in win.screen.areas:
                    if area.type == 'PREFERENCES':
                        area.tag_redraw()
        return 0.5
    return _poll


# ---------------------------------------------------------------------------
# Remove llama-server

class _BFACW_OT_remove_llama_server(bpy.types.Operator):  # type: ignore[misc]
    bl_idname = "bfacw.remove_llama_server"
    bl_label = "Remove llama-server"
    bl_description = "Remove the bundled llama-server binaries and CUDA runtime DLLs"

    def execute(self, context: bpy.types.Context) -> set[str]:
        llm = get_llm_manager()
        removed = llm.remove_llama_server()
        if removed:
            self.report({"INFO"}, "llama-server binaries removed")
        else:
            # The bundled dir was empty -- check whether a binary is still
            # available from another source (PATH / system install).
            llm.invalidate_llama_server_cache()
            still_found = llm.find_llama_server()
            if still_found:
                self.report(
                    {"INFO"},
                    "llama-server found outside the addon directory ({:s}). "
                    "Switch the Source above to 'Custom' to use it, or uninstall "
                    "via winget / remove it from PATH, then Download the bundled "
                    "version.".format(still_found),
                )
            else:
                self.report({"INFO"}, "No bundled llama-server files to remove")
        # Redraw preferences so the status updates.
        for wm in bpy.data.window_managers:
            for win in wm.windows:
                for area in win.screen.areas:
                    if area.type == "PREFERENCES":
                        area.tag_redraw()
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Open llama-server Folder

class _BFACW_OT_open_llama_server_folder(bpy.types.Operator):  # type: ignore[misc]
    """Open the folder containing the llama-server binary in the OS file manager."""
    bl_idname = "bfacw.open_llama_server_folder"
    bl_label = "Open llama-server Folder"
    bl_description = "Reveal the detected llama-server binary location in your file manager"

    def execute(self, context: bpy.types.Context) -> set[str]:
        llm = get_llm_manager()
        llama_found = llm.find_llama_server()
        if not llama_found:
            self.report({"WARNING"}, "No llama-server binary found")
            return {"CANCELLED"}
        folder = os.path.dirname(os.path.abspath(llama_found))
        if not os.path.isdir(folder):
            self.report({"ERROR"}, "Folder not found: {:s}".format(folder))
            return {"CANCELLED"}
        bpy.ops.wm.path_open(filepath=folder)
        self.report({"INFO"}, "Opened {:s}".format(folder))
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Scan Existing Models

class _BFACW_OT_scan_existing_models(bpy.types.Operator):  # type: ignore[misc]
    """Scan for existing GGUF models and populate the existing_model_path."""
    bl_idname = "bfacw.scan_existing_models"
    bl_label = "Scan for Models"
    bl_description = "Scan the models directory and HuggingFace cache for GGUF model files"

    _models: list[dict] = []
    _scan_done: bool = False

    def execute(self, context: bpy.types.Context) -> set[str]:
        llm = get_llm_manager()
        prefs = context.preferences.addons[__package__].preferences

        _BFACW_OT_scan_existing_models._scan_done = False

        def _do_scan():
            models = llm.scan_existing_models(models_dir=prefs.downloaded_models_dir)
            _BFACW_OT_scan_existing_models._models = models
            _BFACW_OT_scan_existing_models._scan_done = True

        self.report({"INFO"}, "Scanning for models...")
        thread = threading.Thread(target=_do_scan, daemon=True)
        thread.start()

        # Poll for completion, then show results.
        bpy.app.timers.register(
            _scan_poll_timer(context),
            first_interval=0.25,
            persistent=True,
        )
        return {"FINISHED"}


def _scan_poll_timer(context: bpy.types.Context):
    """Return a timer callback that shows scan results when done."""
    # Capture stable references before the closure.
    wm = context.window_manager

    def _poll() -> float | None:
        if not _BFACW_OT_scan_existing_models._scan_done:
            return 0.25  # Keep polling
        models = _BFACW_OT_scan_existing_models._models

        def _show_menu():
            if not models:
                def _empty_menu(_s, _c):
                    _s.layout.label(text="No GGUF models found.", icon='INFO')
                wm.popup_menu(_empty_menu, title="Scan Results", icon='FILE_FOLDER')
            else:
                def _draw_menu(_s, _c):
                    layout = _s.layout
                    layout.label(text="Found {:d} model(s):".format(len(models)), icon='INFO')
                    for m in models:
                        src_icon = 'FILE_FOLDER' if m["source"] == "models_dir" else 'URL'
                        op = layout.operator(
                            "bfacw.select_existing_model",
                            text="[{:s}] {:s} ({:s})".format(m["source"], m["filename"], m["size_gb"]),
                            icon=src_icon,
                        )
                        op.model_path = m["path"]
                wm.popup_menu(_draw_menu, title="Select Existing Model", icon='FILE_FOLDER')

            # Redraw preferences.
            for w in bpy.data.window_managers:
                for win in w.windows:
                    for area in win.screen.areas:
                        if area.type == 'PREFERENCES':
                            area.tag_redraw()

        bpy.app.timers.register(_show_menu, first_interval=0.1)
        return None
    return _poll


# ---------------------------------------------------------------------------
# Select Preset

# The fields `_update_model_preset` fills in from the chosen preset.
_PRESET_DERIVED = ("model_repo_id", "model_filename", "local_ctx_size", "local_ctx_preset",
                   "local_max_tokens", "existing_model_path", "model_preset_info")


class _BFACW_OT_select_preset(bpy.types.Operator):  # type: ignore[misc]
    """Select a model preset from the categorized visual list."""
    bl_idname = "bfacw.select_preset"
    bl_label = "Select Preset"
    bl_description = "Select this recommended model preset"

    preset_id: StringProperty(  # type: ignore[valid-type]
        name="Preset ID",
        default="",
    )

    def execute(self, context: bpy.types.Context) -> set[str]:
        prefs = context.preferences.addons[__package__].preferences
        if self.preset_id:
            set_user_pref(prefs, "model_preset", self.preset_id, context.preferences)   # kept on quit (#575)
            # Trigger the update handler manually since EnumProperty
            # assignment doesn't always fire the callback on all platforms.
            # Picking the same preset again leaves model_preset as is but resets the fields
            # derived from it: those resets are kept on quit too (#575).
            before = [getattr(prefs, k, None) for k in _PRESET_DERIVED]
            prefs._update_model_preset(context)
            if [getattr(prefs, k, None) for k in _PRESET_DERIVED] != before:
                mark_preferences_changed(context.preferences)
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Set Context Size Preset

class _BFACW_OT_set_ctx_preset(bpy.types.Operator):  # type: ignore[misc]
    """Set the LLM context window size from a preset button."""
    bl_idname = "bfacw.set_ctx_preset"
    bl_label = "Set Context Size"
    bl_description = "Set the context window size for the local LLM"

    value: IntProperty(  # type: ignore[valid-type]
        name="Context Size",
        description="Token count for the preset (0 = Custom, shows the manual slider)",
        default=0,
        min=0,
        max=262144,
    )

    def execute(self, context: bpy.types.Context) -> set[str]:
        prefs = context.preferences.addons[__package__].preferences
        # Your pick: kept on quit (#575).
        if self.value > 0:
            set_user_pref(prefs, "local_ctx_size", self.value, context.preferences)
            set_user_pref(prefs, "local_ctx_preset", str(self.value), context.preferences)
        else:
            # Custom: keep the current value, just reveal the manual slider.
            set_user_pref(prefs, "local_ctx_preset", "custom", context.preferences)
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Select Existing Model

class _BFACW_OT_select_existing_model(bpy.types.Operator):  # type: ignore[misc]
    """Select a model from the scan results and set it as the active model."""
    bl_idname = "bfacw.select_existing_model"
    bl_label = "Use This Model"
    bl_description = "Use the selected model file directly"

    model_path: StringProperty(  # type: ignore[valid-type]
        name="Model Path",
        default="",
    )

    def execute(self, context: bpy.types.Context) -> set[str]:
        llm = get_llm_manager()
        prefs = context.preferences.addons[__package__].preferences
        if not self.model_path or not os.path.isfile(self.model_path):
            self.report({"ERROR"}, "Model file not found: {:s}".format(self.model_path))
            return {"CANCELLED"}

        # Set the existing model path and clear preset selection.
        set_user_pref(prefs, "existing_model_path", self.model_path, context.preferences)   # kept on quit (#575)
        set_user_pref(prefs, "model_preset", "_custom", context.preferences)
        # Keep repo_id/filename so the model is identifiable.
        # model_filename is always the basename.
        set_user_pref(prefs, "model_filename", os.path.basename(self.model_path), context.preferences)
        # Sync to llm_manager config immediately.
        cfg = llm.get_config()
        cfg.model_filename = os.path.basename(self.model_path)
        cfg.downloaded_models_dir = prefs.downloaded_models_dir
        cfg.local_ctx_size = prefs.local_ctx_size
        llm.set_config(cfg)
        self.report(
            {"INFO"},
            "Using existing model: {:s}".format(os.path.basename(self.model_path)),
        )
        return {"FINISHED"}


# ---------------------------------------------------------------------------
# Open Models Directory

class _BFACW_OT_open_models_dir(bpy.types.Operator):  # type: ignore[misc]
    """Open the models download directory in the system file browser."""
    bl_idname = "bfacw.open_models_dir"
    bl_label = "Open Models Directory"
    bl_description = "Open the models download folder in your file browser"

    def execute(self, context: bpy.types.Context) -> set[str]:
        prefs = context.preferences.addons[__package__].preferences
        models_dir = prefs.downloaded_models_dir
        if not models_dir:
            models_dir = str(Path.home() / "bfa_coworker_models")
        import webbrowser
        webbrowser.open(models_dir)
        self.report({"INFO"}, "Opened {:s}".format(models_dir))
        return {"FINISHED"}

class _BFACW_OT_download_custom_model(bpy.types.Operator):  # type: ignore[misc]
    """Download a model from a HuggingFace URL or direct .gguf link."""
    bl_idname = "bfacw.download_custom_model"
    bl_label = "Download Custom Model"
    bl_description = "Download a model from a HuggingFace URL or direct .gguf link"

    def execute(self, context: bpy.types.Context) -> set[str]:
        prefs = context.preferences.addons[__package__].preferences
        url = prefs.custom_model_url.strip()
        if not url:
            self.report({"WARNING"}, "Enter a HuggingFace URL or .gguf path")
            return {"CANCELLED"}

        parsed = llm.parse_model_url(url)
        if not parsed:
            self.report({"ERROR"}, "Invalid URL. Paste a HuggingFace URL or direct .gguf link.")
            return {"CANCELLED"}

        repo_id, filename = parsed
        models_dir = Path(prefs.downloaded_models_dir)
        dest = models_dir / filename

        if dest.exists():
            set_user_pref(prefs, "existing_model_path", str(dest), context.preferences)   # kept on quit (#575)
            self.report({"INFO"}, "Model already exists: {:s}".format(filename))
            return {"FINISHED"}

        # Set as active model config and trigger download.
        set_user_pref(prefs, "model_repo_id", repo_id, context.preferences)     # kept on quit (#575)
        set_user_pref(prefs, "model_filename", filename, context.preferences)
        set_user_pref(prefs, "existing_model_path", "", context.preferences)

        # Reuse the existing download operator.
        bpy.ops.bfacw.download_model()
        self.report({"INFO"}, "Downloading {:s}...".format(filename))
        return {"FINISHED"}
