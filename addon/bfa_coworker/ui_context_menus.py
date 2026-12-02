# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Coworker in Blender's right-click menus (Tier 4: #290 Explain This, #42 Translate).

Two places:

* **The button menu** (right-click on any property or operator button):
  ``UI_MT_button_context_menu``.  The draw reads what was clicked from the
  context -- ``button_pointer`` + ``button_prop`` for a property,
  ``button_operator`` for an operator button.  A chat tab (a ``bfacw.tab_show``
  button) gets its own entries first, for that tab (#573).
* **The editors' own menus** (right-click in the 3D View, the node editor, the
  sequencer...): "Explain This Editor".

Every entry asks the chat for you (the prompt says exactly what was clicked)
and is greyed out until Coworker is started.  :func:`clicked` is the shared
groundwork; later entries (Translate) add themselves to :data:`BUTTON_ENTRIES`.
"""

from __future__ import annotations

__all__ = (
    "BUTTON_ENTRIES",
    "chat_ready",
    "clicked",
    "register",
    "tab_under_mouse",
    "unregister",
)

import json
import time
from types import SimpleNamespace
from typing import Any, Callable

import bpy  # pylint: disable=import-error
from bpy.props import BoolProperty, StringProperty  # pylint: disable=import-error
from bpy.types import Operator  # pylint: disable=import-error
from .wand.spec import needs_agent_line
from .wand_progress import WandProgress

_VALUE_CHARS = 200

# The editors' right-click menus "Explain This Editor" joins (the ones this build has).
_EDITOR_MENUS = (
    "VIEW3D_MT_object_context_menu", "VIEW3D_MT_edit_mesh_context_menu", "NODE_MT_context_menu",
    "SEQUENCER_MT_context_menu", "TEXT_MT_context_menu", "OUTLINER_MT_context_menu",
    "DOPESHEET_MT_context_menu", "GRAPH_MT_context_menu", "NLA_MT_context_menu",
    "CLIP_MT_tracking_context_menu", "CONSOLE_MT_context_menu", "INFO_MT_context_menu",
    "FILEBROWSER_MT_context_menu", "ASSETBROWSER_MT_context_menu", "IMAGE_MT_uvs_context_menu",
)


def chat_ready() -> bool:
    """Coworker is started and its own chat can take a message (not External Harness)."""
    try:
        prefs = bpy.context.preferences.addons[__package__].preferences
    except (KeyError, AttributeError):
        return False
    if prefs.operating_mode == "EXTERNAL_HARNESS":
        return False
    from . import agent_controller, ui_chat
    if prefs.operating_mode == "EXTERNAL_AGENT":
        return bool(ui_chat._acp is not None and ui_chat._acp.connected)
    return bool(agent_controller._agent_state.mcp_server_running)


def _short(value: Any) -> str:
    text = str(value)
    return text if len(text) <= _VALUE_CHARS else text[:_VALUE_CHARS] + "..."


def _editor_name(context: Any) -> str:
    area = getattr(context, "area", None)
    if area is None:
        return ""
    ui_type = getattr(area, "ui_type", "") or area.type
    try:
        items = bpy.types.Area.bl_rna.properties["ui_type"].enum_items
        return items[ui_type].name
    except (KeyError, AttributeError):
        return ui_type.replace("_", " ").title()


def clicked(context: Any) -> dict[str, Any] | None:
    """What the button menu was opened on: a property or an operator, as plain facts.

    ``{"kind": "property", "label", "path", "type", "value", "description", "editor", "rna"}`` or
    ``{"kind": "operator", "label", "idname", "description", "editor"}``; None for anything else.
    """
    editor = _editor_name(context)
    prop = getattr(context, "button_prop", None)
    pointer = getattr(context, "button_pointer", None)
    if prop is not None and pointer is not None:
        try:
            value = getattr(pointer, prop.identifier)
        except (AttributeError, TypeError):
            value = ""
        if prop.type == "ENUM":
            try:
                value = prop.enum_items[value].name if isinstance(value, str) and value else value
            except (KeyError, TypeError):
                pass
        elif prop.type == "POINTER":
            value = getattr(value, "name", "") or ""
        try:
            path = "{!r}.{:s}".format(pointer, prop.identifier)
        except (TypeError, ValueError):
            path = prop.identifier
        return {"kind": "property", "label": prop.name or prop.identifier, "path": path.replace("bpy.data.", ""),
                "type": prop.type.lower(), "subtype": getattr(prop, "subtype", ""), "value": _short(value),
                "description": prop.description, "editor": editor, "rna": pointer.bl_rna.identifier,
                "pointer": pointer, "identifier": prop.identifier}
    op = getattr(context, "button_operator", None)
    if op is not None:
        rna = getattr(op, "bl_rna", None)
        ident = getattr(rna, "identifier", "") or ""
        idname = ident.replace("_OT_", ".", 1).lower() if "_OT_" in ident else ident
        return {"kind": "operator", "label": getattr(rna, "name", "") or idname, "idname": idname,
                "description": getattr(rna, "description", "") or "", "editor": editor}
    return None


def _editor_kind(context: Any) -> str:
    """The editor kind it was invoked from, when it has a thread of its own (#358)."""
    from .ui_chat import SIDEBAR_TYPES
    kind = getattr(getattr(context, "area", None), "type", "") or ""
    return kind if kind in SIDEBAR_TYPES else ""


def _send_in_mode(props: Any, mode: str, send: Any) -> None:
    """ui_chat's ``send_in_mode`` (imported late: ui_chat imports this module)."""
    from .ui_chat import send_in_mode as _real
    _real(props, mode, send)


def _ask(context: Any, text: str, mode: str, thread_id: str = "") -> bool:
    """Put *text* in the chat and send it (in *mode*), in the thread of the editor it was
    invoked from (Threads 2, #358), or in *thread_id*'s; False when the chat can't take it."""
    props = getattr(context.window_manager, "bfacw_chat_props", None)
    if props is None or not chat_ready():
        return False
    # The mode is for this request only (#670): chat_send copies it into the prompt it
    # submits (a queued one carries it too), so the chat goes back to the user's mode
    # when the send returns, also when it raises or is refused.
    # The text goes as is: the target thread's half-typed draft stays (#417).
    if thread_id:
        def send() -> None:
            bpy.ops.bfacw.chat_send(thread_id=thread_id, text=text)
    else:
        def send() -> None:
            bpy.ops.bfacw.chat_send(editor=_editor_kind(context), text=text)
    _send_in_mode(props, mode, send)
    return True


# -- Explain This (#290) ------------------------------------------------------------

def explain_text(target: dict[str, Any]) -> str:
    """The question for *target* (a :func:`clicked` result, or an editor's facts)."""
    where = " in {:s}".format(target["editor"]) if target.get("editor") else ""
    if target["kind"] == "property":
        text = "Explain this setting: “{:s}”{:s} ({:s}, {:s}, now {:s}).".format(
            target["label"], where, target["path"], target["type"], target["value"] or "empty")
    elif target["kind"] == "operator":
        text = "Explain this tool: “{:s}”{:s} (the operator {:s}).".format(
            target["label"], where, target["idname"])
    else:
        text = "Explain this editor: the {:s}{:s}.".format(target["editor"] or "editor", target.get("state", ""))
    if target.get("description"):
        text += " Its tooltip says: “{:s}”.".format(target["description"])
    return text + " What does it do, and when would I use it? Keep it short and practical."


def _editor_facts(context: Any) -> dict[str, Any]:
    bits = []
    mode = getattr(context, "mode", "")
    if mode:
        bits.append("mode {:s}".format(mode.replace("_", " ").title()))
    obj = getattr(context, "active_object", None)
    if obj is not None:
        bits.append("active: {:s} ({:s})".format(obj.name, obj.type.title()))
    space = getattr(context, "space_data", None)
    tree = getattr(space, "edit_tree", None)
    if tree is not None:
        bits.append("node tree: {:s}".format(tree.name))
    return {"kind": "editor", "editor": _editor_name(context), "state": " ({:s})".format(", ".join(bits)) if bits else ""}


class BFACW_OT_explain(Operator):  # type: ignore[misc]
    """Ask Coworker to explain what you right-clicked, in Ask mode (it changes nothing)"""
    bl_idname = "bfacw.explain"
    bl_label = "Explain This"
    bl_description = needs_agent_line(__doc__, "it writes the answer")
    bl_options = {'INTERNAL'}

    text: StringProperty(options={'SKIP_SAVE', 'HIDDEN'})  # type: ignore[valid-type]

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if not chat_ready():
            cls.poll_message_set("Start Coworker first (its own chat: not in External Harness)")
            return False
        return True

    def execute(self, context: bpy.types.Context) -> set[str]:
        if not self.text or not _ask(context, self.text, "ASK"):
            return {'CANCELLED'}
        self.report({'INFO'}, "Asked Coworker -- the answer is in the chat")
        return {'FINISHED'}


def spot_text(editor: str, region: str) -> str:
    """The question for a button seen only in a picture (menus, popovers: Python can't name them)."""
    where = " in the {:s}".format(editor) if editor else ""
    part = {"HEADER": "header", "TOOL_HEADER": "tool settings bar", "UI": "sidebar", "TOOLS": "toolbar",
            "FOOTER": "footer", "WINDOW": "main area"}.get(region, "")
    if part:
        where += "'s {:s}".format(part) if editor else " in the {:s}".format(part)
    return ("Explain the button I right-clicked{:s}: it's the one inside the red ring in the attached "
            "picture (a crop of the screen around my mouse). Say what it is, what it does, and when I'd use it. "
            "Keep it short and practical.").format(where)


class BFACW_OT_explain_spot(Operator):  # type: ignore[misc]
    """Ask Coworker what the button you right-clicked is, with a picture of it (Ask mode)"""
    bl_idname = "bfacw.explain_spot"
    bl_label = "Explain This"
    bl_description = needs_agent_line(__doc__, "it writes the answer")
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if not chat_ready():
            cls.poll_message_set("Start Coworker first (its own chat: not in External Harness)")
            return False
        return True

    def invoke(self, context: bpy.types.Context, event) -> set[str]:
        # The right-click that opened this menu was the press before this click.
        x, y = event.mouse_prev_press_x, event.mouse_prev_press_y
        wm = context.window_manager
        index = next((i for i, w in enumerate(wm.windows) if w == context.window), 0)
        # Let the menu close and the window redraw before the picture is taken.
        bpy.app.timers.register(lambda: _explain_spot(index, x, y), first_interval=0.3)
        return {'FINISHED'}


def _ring(path: str, cx: int, cy: int, radius: int = 14) -> None:
    """Mark the clicked spot on the picture with a red ring, so the model looks there."""
    import numpy as np
    img = bpy.data.images.load(path, check_existing=False)
    try:
        w, h = img.size
        px = np.array(img.pixels[:], dtype=np.float32).reshape(h, w, 4)
        yy, xx = np.ogrid[:h, :w]
        d = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
        px[(d >= radius - 1.5) & (d <= radius + 1.5)] = (1.0, 0.15, 0.1, 1.0)
        img.pixels[:] = px.ravel()
        img.filepath_raw, img.file_format = path, "PNG"
        img.save()
    finally:
        bpy.data.images.remove(img)


def _explain_spot(window_index: int, x: int, y: int) -> None:
    from . import chat_attachments
    wm = bpy.context.window_manager
    if window_index >= len(wm.windows):
        return None
    window = wm.windows[window_index]
    editor, region, kind = "", "", ""
    for area in window.screen.areas:
        if area.x <= x < area.x + area.width and area.y <= y < area.y + area.height:
            from .ui_chat import _EDITOR_NAMES
            editor = _EDITOR_NAMES.get(area.type) or _editor_name(SimpleNamespace(area=area))
            region = next((r.type for r in area.regions
                           if r.x <= x < r.x + r.width and r.y <= y < r.y + r.height), "")
            kind = _editor_kind(SimpleNamespace(area=area))
            break
    # The picture and the question go to the thread of the editor right-clicked (#358), named
    # here: this runs from a timer, with no area to find it from later (#449).
    from . import agent_controller, threads, ui_chat
    thread = threads.pick(agent_controller.THREADS, kind, focus=True, create=ui_chat._editor_thread)
    half_w, half_h = 180, 70
    x0, y0 = max(0, x - half_w), max(0, y - half_h)
    path = chat_attachments.capture_screen_rect(window, x0, y0, min(window.width, x + half_w),
                                                min(window.height, y + half_h))
    if path:
        _ring(path, x - x0, y - y0)
    props = getattr(wm, "bfacw_chat_props", None)
    if path and props is not None:
        try:
            ui_chat._attach_to_socket(bpy.context, None, bpy.data.images.load(path, check_existing=False), thread)
            thread.attachment_once = True       # this thread's Send Once, not the default's
        except (RuntimeError, OSError):
            pass
    with bpy.context.temp_override(window=window):
        _ask(bpy.context, spot_text(editor, region), "ASK", thread_id=thread.id)
    return None


# -- Translate (#42) -----------------------------------------------------------------

def _python_path(pointer: Any, identifier: str) -> str:
    try:
        return "{!r}.{:s}".format(pointer, identifier)
    except (TypeError, ValueError):
        return ""


def translate_text(path: str, current: str, language: str, what: str, source: str = "") -> str:
    """The question for the chat (Ask mode): just the translation back; Coworker writes it in
    itself (:func:`apply_translation`), so it works on every engine, with or without tools.
    *source* is the language the text is in ("": let the model detect it). *path* is unused
    here (kept for the callers): the reply alone is the answer."""
    del path
    if source:
        what = "{:s} from {:s}".format(what, source)
    return ("Translate {:s} into {:s}:\n\n{:s}\n\nReply with only the translated text: no quotes, no notes, "
            "nothing else. Keep line breaks, names, numbers, code and placeholders as they are.").format(
        what, language, current)


def clean_reply(reply: str) -> str:
    """The translation out of a reply: without a code fence or surrounding quotes."""
    text = reply.strip()
    if text.startswith("```") and text.endswith("```") and text.count("\n") >= 1:
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip("\n")
    for a, b in (("\u201c", "\u201d"), ('"', '"'), ("'", "'"), ("\u00ab", "\u00bb"), ("\u300c", "\u300d")):
        if len(text) >= 2 and text.startswith(a) and text.endswith(b):
            text = text[len(a):-len(b)]
            break
    return text


def splice(full: str, span: tuple[int, int, int, int], new: str) -> str:
    """*full* with the text from (line, char) to (line, char) replaced by *new*."""
    lines = full.split("\n")
    l0, c0, l1, c1 = span

    def offset(line: int, char: int) -> int:
        return sum(len(x) + 1 for x in lines[:line]) + char
    return full[:offset(l0, c0)] + new + full[offset(l1, c1):]


class BFACW_OT_translate(Operator):  # type: ignore[misc]
    """Translate this text with Coworker: pick the language (remembered), and it sets the text for you"""
    bl_idname = "bfacw.translate"
    bl_label = "Translate"
    bl_description = needs_agent_line(__doc__, "it does the translating")
    bl_options = {'INTERNAL'}

    path: StringProperty(options={'SKIP_SAVE', 'HIDDEN'})  # type: ignore[valid-type]
    current: StringProperty(options={'SKIP_SAVE', 'HIDDEN'})  # type: ignore[valid-type]
    what: StringProperty(default="this text", options={'SKIP_SAVE', 'HIDDEN'})  # type: ignore[valid-type]
    shown: BoolProperty(options={'SKIP_SAVE', 'HIDDEN'})  # type: ignore[valid-type]  # the dialog was up
    span: StringProperty(options={'SKIP_SAVE', 'HIDDEN'})  # type: ignore[valid-type]  # Text Editor selection

    # Set by the menu entry just before it makes the button (allow_direct): many captions are asked directly, so a Local
    # model Coworker starts itself serves them without the chat (#757).  Any other text still needs the chat.
    direct_ok = False

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        if not chat_ready() and not cls.direct_ok:
            cls.poll_message_set("Start Coworker first (its own chat: not in External Harness)")
            return False
        return True

    def invoke(self, context: bpy.types.Context, _event) -> set[str]:
        self.shown = True
        return context.window_manager.invoke_props_dialog(self, width=320, title="Translate", confirm_text="Translate")

    def draw(self, context: bpy.types.Context) -> None:
        prefs = context.preferences.addons[__package__].preferences
        layout = self.layout
        layout.label(text=self.what[:60], icon='FONT_DATA')
        if self.current:
            sub = layout.row()
            sub.scale_y = 0.8
            sub.label(text="\u201c{:s}\u201d".format(self.current[:60] + ("..." if len(self.current) > 60 else "")))
        # From [swap] To, both remembered (#42).
        row = layout.row(align=True)
        col = row.column(align=True)
        col.label(text="From")
        col.prop(prefs, "translate_from", text="")
        mid = row.column(align=True)
        mid.ui_units_x = 1.2            # a square button between the two lists
        mid.label(text="")
        mid.operator("bfacw.translate_swap", text="", icon='ARROW_LEFTRIGHT')
        col = row.column(align=True)
        col.label(text="To")
        col.prop(prefs, "translate_language", text="")
        if _is_captions_path(self.path):            # #694: who reads the captions (as Highlights and Make Chapters say)
            text, kind = _privacy_line()
            box = layout.box()
            box.label(text="Privacy: who reads the captions", icon='LOCKED' if kind in ("local", "none") else 'WORLD')
            import textwrap
            col = box.column(align=True)
            col.scale_y = 0.85
            for row in textwrap.wrap(text, 48):
                col.label(text=row)
            from . import helper_llm
            helper_llm.draw_line(box, width=46, purpose="Translate Captions")         # #757: what will happen with the Local model

    def execute(self, context: bpy.types.Context) -> set[str]:
        if not self.path:
            return {'CANCELLED'}
        if not self.shown:      # run straight from a menu that executes its items: show the dialog first
            args = {"path": self.path, "current": self.current, "what": self.what, "span": self.span}
            index = next((i for i, w in enumerate(context.window_manager.windows) if w == context.window), 0)
            bpy.app.timers.register(lambda: _translate_dialog(index, args), first_interval=0.05)
            return {'FINISHED'}
        prefs = context.preferences.addons[__package__].preferences
        name = prefs.bl_rna.properties["translate_language"].enum_items[prefs.translate_language].name
        source = ("" if prefs.translate_from == "auto"
                  else prefs.bl_rna.properties["translate_from"].enum_items[prefs.translate_from].name)
        if _PENDING:                    # #694: one at a time, said in one line; one whose chat turn has ended is replaced
            try:
                busy = bool(_thread_state(_PENDING.get("editor", "")).is_thinking)
            except Exception:  # pylint: disable=broad-exception-caught
                busy = True
            if busy:
                self.report({'WARNING'}, "A translation is already waiting for the model's answer")
                return {'CANCELLED'}
            _PENDING.clear()
            _PROGRESS.reset()
        if _is_captions_path(self.path):
            # #694: many captions go in batches, asked directly (no chat, no chat history), written in one undo step
            from . import translate_ops
            status, why = translate_ops.begin(self.path, name, source)
            if status == "started":
                translate_ops.start_watching()
                self.report({'INFO'}, "Translating {:,d} captions into {:s} in batches. The status bar shows how far; "
                                      "right-click a caption to stop.".format(len(translate_ops.JOB["names"]), name))
                return {'FINISHED'}
            if status != "chat":          # "chat": an External Agent and a small job: the chat takes it, as before
                self.report({'WARNING'} if status == "busy" else {'ERROR'}, why)
                return {'CANCELLED'}
        if not chat_ready():
            self.report({'ERROR'}, "This text goes through Coworker's chat: start Coworker first (not in External Harness)")
            return {'CANCELLED'}
        editor = _editor_kind(context)
        history = agent_controller_history(editor)
        question = translate_text(self.path, self.current, name, self.what, source)
        known = [m for m in history if _is_question(m, question)]
        if not _ask(context, question, "ASK"):
            return {'CANCELLED'}
        # The answer is found by the question it follows, not by a place in the history: the chat compacts its
        # history in place (a turn after a "not sent" one), so a place counted now points past the answer later.
        _PENDING.update(path=self.path, span=self.span, question=question, known=known, since=time.time(), editor=editor)
        _progress_begin(self.path)
        if not bpy.app.timers.is_registered(_apply_when_answered):
            # persistent: a file load must not drop the timer and leave the translation waiting for good
            bpy.app.timers.register(_apply_when_answered, first_interval=0.5, persistent=True)
        self.report({'INFO'}, "Translating into {:s} -- it is written in when the answer comes".format(name))
        return {'FINISHED'}


# The translation waiting for its answer: written in by Coworker, not by the agent.
_PENDING: dict[str, Any] = {}
# #694: the line the status bar shows while the chat answers a Translate ("Translate: waiting for the model to translate
# the text, 14 s.").  The chat route is one request, so there is no "N of M" to count; the seconds move.  Many captions
# do not come here (translate_ops: batches, with their own line) except an External Agent's small job.
_PROGRESS = WandProgress("Translate")
IDLE_GRACE_S = 15.0        # how long a Translate waits after its chat turn has ended with no answer


def _progress_begin(path: str) -> None:
    """Start the line: "Translate Captions" for many captions at once (its path names them), else "Translate"."""
    try:
        from . import captions
        prefix = captions.TRANSLATE_PREFIX
    except ImportError:
        prefix = "no-such-prefix:"
    what = "the text"
    _PROGRESS.tool = "Translate"
    if path.startswith(prefix):
        _PROGRESS.tool = "Translate Captions"
        try:
            count = len(json.loads(path[len(prefix):]).get("strips") or [])
        except (ValueError, AttributeError):
            count = 0
        what = "{:d} caption{:s}".format(count, "" if count == 1 else "s") if count else "the captions"
    _PROGRESS.begin("waiting for the model to translate " + what)
    _PROGRESS.refresh()


@getattr(getattr(getattr(bpy, "app", None), "handlers", None), "persistent", lambda fn: fn)
def _forget_pending(*_args: Any) -> None:
    """A file is loading (or the add-on is going): the translation waiting for an answer belongs to the old file."""
    _PENDING.clear()
    _PROGRESS.reset()
    try:
        from . import translate_ops
        translate_ops.reset()             # #694: so does a translation of many captions that is running
    except ImportError:
        pass


def _thread_state(editor: str = "", create: bool = False) -> Any:
    """The state of the thread a right-click on *editor* goes to (#358)."""
    from . import agent_controller, threads, ui_chat
    reg = agent_controller.THREADS
    thread = (threads.pick(reg, editor, focus=True, create=ui_chat._editor_thread) if create
              else reg.for_editor(editor, create=False)) if editor else None
    return agent_controller.thread_state(thread)


def agent_controller_history(editor: str = "") -> list:
    return _thread_state(editor, create=True).conversation_history


def _privacy_line() -> tuple[str, str]:
    """``(text, kind)``: where the captions' text goes (the line Highlights and Make Chapters show)."""
    try:
        from . import highlight_picks_ops
        text, kind = highlight_picks_ops._engine("Translate Captions")      # pylint: disable=protected-access
    except Exception:  # pylint: disable=broad-exception-caught
        return "The captions' text goes to the model Coworker is set to use.", "local"
    if kind == "external":
        text = "Your agent reads the captions, so the text goes to its own service (up to 50 captions, through the chat)."
    else:
        text = text.replace("transcript", "captions")
    return text, kind


def _is_captions_path(path: str) -> bool:
    try:
        from . import captions
        return path.startswith(captions.TRANSLATE_PREFIX)
    except ImportError:
        return False


def _content_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return str(content or "")


def _is_question(message: dict, question: str) -> bool:
    # the start of the question is enough (and survives the chat adding to the end of it, or tidying it)
    return message.get("role") == "user" and question[:240] in _content_text(message)


def find_reply(history: list, question: str, known: list) -> tuple[bool, str]:
    """``(the question is in the history, the reply to it)``.  The question is the newest user message with its text that
    was not already there when it was sent (*known*, compared by identity); the reply is the last assistant text after
    it up to the next user message.  Where they sit in the list does not matter: the chat may have made the list shorter since."""
    mine = -1
    for i in range(len(history) - 1, -1, -1):
        m = history[i]
        if _is_question(m, question) and not any(m is k for k in known):
            mine = i
            break
    if mine < 0:
        return False, ""
    reply = ""
    for m in history[mine + 1:]:                # the turn's answer: nothing after a later user message counts
        if m.get("role") == "user":
            break
        if m.get("role") == "assistant" and _content_text(m).strip():
            reply = _content_text(m)
    return True, reply


def _apply_when_answered() -> float | None:
    if not _PENDING:
        return None
    state = _thread_state(_PENDING.get("editor", ""))
    found, reply = find_reply(state.conversation_history, _PENDING["question"], _PENDING.get("known") or [])
    if state.is_thinking or not reply:          # the turn still runs, or hasn't answered yet
        if state.is_thinking:
            _PENDING.pop("idle", None)
        else:                                       # the chat turn has ended and left no answer: a short grace, then say so
            _PENDING.setdefault("idle", time.time())
            err = str(getattr(state, "error", "") or "").strip()
            grace = IDLE_GRACE_S if found and not err else min(IDLE_GRACE_S, 4.0)
            if time.time() - _PENDING["idle"] > grace:
                _PENDING.clear()
                why = ("the chat turn ended without an answer" + (": " + err[:120] if err else "") if found
                       else "the question is no longer in the chat history")
                print("[Coworker] " + _PROGRESS.finish("stopped after {elapsed}: " + why))
                return None
        if time.time() - _PENDING["since"] > 600:       # no answer in 10 minutes: give up
            _PENDING.clear()
            print("[Coworker] " + _PROGRESS.finish("gave up after {elapsed}: the model gave no answer"))
            return None
        _PROGRESS.refresh()
        return 0.5
    pending = dict(_PENDING)
    _PENDING.clear()
    text = clean_reply(reply)
    done = "the model's answer was empty: nothing was written"
    if text:
        try:
            apply_translation(pending["path"], pending["span"], text)
            done = "done in {elapsed}: the translation is written in"
        except Exception as ex:  # pylint: disable=broad-exception-caught
            print("[Coworker] Translate: couldn't write the translation in: {!s}".format(ex))
            done = "stopped after {elapsed}: the translation could not be written in"
    print("[Coworker] " + _PROGRESS.finish(done))
    return None


def _editing_text_object(data: Any) -> dict | None:
    """A context override for the text object in Edit mode that uses *data*, else None."""
    if not isinstance(data, bpy.types.TextCurve):
        return None
    for window in bpy.context.window_manager.windows:
        layer = window.view_layer
        obj = layer.objects.active if layer else None
        if obj is None or obj.data != data or obj.mode != 'EDIT':
            continue
        area = next((a for a in window.screen.areas if a.type == 'VIEW_3D'), None)
        override = {"window": window, "active_object": obj, "object": obj}
        if area is not None:
            override.update(area=area, region=next((r for r in area.regions if r.type == 'WINDOW'), None))
        return override
    return None


def apply_translation(path: str, span: str, text: str) -> None:
    """Write *text* to *path* (``owner.attr``, or ``text.as_string()`` with a *span*), one undo step."""
    from . import captions
    if path.startswith(captions.TRANSLATE_PREFIX):     # many captions at once, one strip each (#376)
        from . import captions_ops
        captions_ops.apply_translation(path, text)
        return
    namespace = {"bpy": bpy}
    if path.endswith(".as_string()"):
        block = eval(path[:-len(".as_string()")], namespace)          # noqa: S307 -- our own repr()
        if span:
            block.from_string(splice(block.as_string(), tuple(int(v) for v in span.split(",")), text))
        else:
            block.from_string(text)
    else:
        owner, attr = path.rsplit(".", 1)
        target = eval(owner, namespace)                                # noqa: S307 -- our own repr()
        editing = _editing_text_object(target)
        if editing is None:
            setattr(target, attr, text)
            if attr == "text" and getattr(target, "type", "") == 'TEXT' and target.get("bfacw_caption") is not None:
                from . import captions_ops      # a caption's word highlights follow its new text (#376)
                captions_ops.text_changed(target)
        else:
            # A text object in Edit mode keeps its typing in an edit buffer that overwrites
            # body when you leave: step out, set it, and step back in.
            with bpy.context.temp_override(**editing):
                bpy.ops.object.mode_set(mode='OBJECT')
                setattr(target, attr, text)
                bpy.ops.object.mode_set(mode='EDIT')
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            area.tag_redraw()
    try:
        bpy.ops.ed.undo_push(message="Translate")
    except RuntimeError:
        pass


def _translate_dialog(window_index: int, args: dict) -> None:
    wm = bpy.context.window_manager
    if window_index < len(wm.windows):
        window = wm.windows[window_index]
        with bpy.context.temp_override(window=window):
            bpy.ops.bfacw.translate('INVOKE_DEFAULT', **args)
    return None


class BFACW_OT_translate_swap(Operator):  # type: ignore[misc]
    """Swap the From and To languages"""
    bl_idname = "bfacw.translate_swap"
    bl_label = "Swap Languages"
    bl_options = {'INTERNAL'}

    @classmethod
    def poll(cls, context: bpy.types.Context) -> bool:
        prefs = context.preferences.addons[__package__].preferences
        if prefs.translate_from == "auto":
            cls.poll_message_set("Pick the From language first (not Detect)")
            return False
        return True

    def execute(self, context: bpy.types.Context) -> set[str]:
        prefs = context.preferences.addons[__package__].preferences
        was_from, was_to = prefs.translate_from, prefs.translate_language
        from .shared import set_user_pref
        set_user_pref(prefs, "translate_from", was_to, context.preferences)     # your swap, kept on quit (#575)
        set_user_pref(prefs, "translate_language", was_from, context.preferences)
        return {'FINISHED'}


def _wand_op(layout: Any, idname: str, text: str, icon: str, fallback: str) -> Any:
    """``layout.operator`` with Coworker's own icon *icon* (#563), or Blender's *fallback*."""
    from .wand import icons as wand_icons
    return wand_icons.operator(layout, idname, name=icon, fallback=fallback, text=text)


def allow_direct(captions: bool) -> None:
    """Called by a menu just before it makes a Translate button: whether a Local model could serve it without the chat
    (many captions, and a model that is running or can be started).  Text that is not captions stays greyed out
    with the chat not started."""
    ok = False
    if captions:
        from . import helper_llm
        ok = helper_llm.can_serve()
    BFACW_OT_translate.direct_ok = ok


def _translate_op(layout: Any, path: str, current: str, what: str, label: str) -> None:
    layout.operator_context = 'INVOKE_DEFAULT'      # some menus run their items without a dialog
    allow_direct(_is_captions_path(path))
    op = _wand_op(layout, "bfacw.translate", label, "translate", 'FONT_DATA')
    op.path, op.current, op.what = path, current[:2000], what


def _translate_entry(layout: Any, _context: Any, target: dict) -> None:
    """Any text field, file paths and names too (not passwords)."""
    if target["kind"] != "property" or target["type"] != "string":
        return
    if target.get("subtype") == "PASSWORD":
        return
    path = _python_path(target["pointer"], target["identifier"])
    full = getattr(target["pointer"], target["identifier"], target["value"])     # not the shortened one
    if path:
        _translate_op(layout, path, str(full), "the text \u201c{:s}\u201d".format(target["label"]),
                      "Translate \u201c{:s}\u201d...".format(target["label"][:40]))


def _draw_text_object_menu(self: Any, context: Any) -> None:
    obj = getattr(context, "active_object", None)
    if obj is None or obj.type != 'FONT':
        return
    self.layout.separator()
    _translate_op(self.layout, _python_path(obj.data, "body"), obj.data.body,
                  "the text object \u201c{:s}\u201d".format(obj.name), "Translate Text...")


def _draw_text_strip_menu(self: Any, context: Any) -> None:
    from .wand.scene import sequencer_scene       # the scene the Sequencer shows, not the window's (#504)
    editor = getattr(sequencer_scene(context), "sequence_editor", None)
    strip = getattr(editor, "active_strip", None)
    if strip is None or strip.type != 'TEXT':
        return
    self.layout.separator()
    _translate_op(self.layout, _python_path(strip, "text"), strip.text,
                  "the text strip \u201c{:s}\u201d".format(strip.name), "Translate Text Strip...")


def _draw_text_editor_menu(self: Any, context: Any) -> None:
    text = getattr(getattr(context, "space_data", None), "text", None)
    if text is None:
        return
    a = (text.current_line_index, text.current_character)
    b = (text.select_end_line_index, text.select_end_character)
    (l0, c0), (l1, c1) = sorted((a, b))
    lines = [line.body for line in text.lines]
    if (l0, c0) != (l1, c1):
        chosen = "\n".join(lines[l0:l1 + 1])
        chosen = chosen[c0:len(chosen) - (len(lines[l1]) - c1)] if lines else ""
        what = "the selected text (lines {:d}-{:d}) of the text \u201c{:s}\u201d".format(l0 + 1, l1 + 1, text.name)
        label = "Translate Selection..."
    else:
        chosen, what, label = text.as_string(), "the text \u201c{:s}\u201d".format(text.name), "Translate Text..."
    self.layout.separator()
    self.layout.operator_context = 'INVOKE_DEFAULT'
    allow_direct(False)
    op = _wand_op(self.layout, "bfacw.translate", label, "translate", 'FONT_DATA')
    # A Text is edited as a whole: the instruction names the part, the path is the datablock.
    op.path, op.current, op.what = "{!r}".format(text) + ".as_string()", chosen[:2000], what
    if (l0, c0) != (l1, c1):
        op.span = "{:d},{:d},{:d},{:d}".format(l0, c0, l1, c1)


# -- the menus ------------------------------------------------------------------------

# Entries for the button menu: (draw(layout, context, target) -> None).  Translate adds itself.
BUTTON_ENTRIES: list[Callable[[Any, Any, dict], None]] = []


def _explain_entry(layout: Any, _context: Any, target: dict) -> None:
    _wand_op(layout, "bfacw.explain", "Explain “{:s}”".format(target["label"][:40]),
             "explain", 'QUESTION').text = explain_text(target)


def _draw_button_menu(self: Any, context: Any) -> None:
    target = clicked(context)
    if target is None:      # a menu, popover or other button Python can't name: show it a picture
        self.layout.separator()
        self.layout.operator_context = 'INVOKE_DEFAULT'     # its invoke reads where you right-clicked
        _wand_op(self.layout, "bfacw.explain_spot", "Explain This", "explain", 'QUESTION')
        return
    layout = self.layout
    layout.separator()
    for entry in BUTTON_ENTRIES:
        try:
            entry(layout, context, target)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            print("[Coworker] context menu entry failed: {!s}".format(ex))


# A chat tab is a button of this operator (ui_chat.draw_chat_tabs, the tabs drop-down).
_TAB_BUTTON = "BFACW_OT_tab_show"


def tab_under_mouse(context: Any) -> str:
    """The thread id of the chat tab the button menu was opened on, "" for any other button (#573)."""
    op = getattr(context, "button_operator", None)
    if getattr(getattr(op, "bl_rna", None), "identifier", "") != _TAB_BUTTON:
        return ""
    return str(getattr(op, "thread_id", "") or "")


def _draw_tab_menu(self: Any, context: Any) -> None:
    """A chat tab's own entries, for that tab (shown or not), above Coworker's others (#573)."""
    thread_id = tab_under_mouse(context)
    if not thread_id:
        return          # any other button: its menu stays as it was
    from . import agent_controller, ui_chat
    thread = agent_controller.THREADS.get(thread_id)
    if thread is None:
        return
    layout = self.layout
    layout.separator()
    try:
        ui_chat.draw_tab_entries(layout, context, thread)
    except Exception as ex:  # pylint: disable=broad-exception-caught
        print("[Coworker] chat tab menu failed: {!s}".format(ex))


def _draw_editor_menu(self: Any, context: Any) -> None:
    from .chat_editor import is_coworker_space
    if is_coworker_space(getattr(context, "space_data", None)):
        return      # the chat is no node editor: its right-click opens the chat's own menu (#453)
    layout = self.layout
    layout.separator()
    _wand_op(layout, "bfacw.explain", "Explain This Editor", "explain", 'QUESTION').text = \
        explain_text(_editor_facts(context))


_HOOKED: list[tuple[type, Callable]] = []
_CLASSES = (BFACW_OT_explain, BFACW_OT_explain_spot, BFACW_OT_translate, BFACW_OT_translate_swap)
# Menus of a kind of thing, with their draw: text objects, text strips, the Text Editor (#42).
_THING_MENUS = (
    ("VIEW3D_MT_object_context_menu", _draw_text_object_menu),
    ("VIEW3D_MT_edit_font_context_menu", _draw_text_object_menu),
    ("SEQUENCER_MT_context_menu", _draw_text_strip_menu),
    ("TEXT_MT_context_menu", _draw_text_editor_menu),
)


def _batch_classes() -> tuple[type, ...]:
    try:
        from . import translate_ops
        return translate_ops.classes()
    except ImportError:
        return ()


def register() -> None:
    for cls in _CLASSES + _batch_classes():
        bpy.utils.register_class(cls)
    handlers = getattr(getattr(getattr(bpy, "app", None), "handlers", None), "load_pre", None)
    if handlers is not None and _forget_pending not in handlers:
        handlers.append(_forget_pending)
    if _explain_entry not in BUTTON_ENTRIES:
        BUTTON_ENTRIES.insert(0, _explain_entry)
    if _translate_entry not in BUTTON_ENTRIES:
        BUTTON_ENTRIES.append(_translate_entry)
    for name, draw in _THING_MENUS:
        menu = getattr(bpy.types, name, None)
        if menu is not None:
            menu.append(draw)
            _HOOKED.append((menu, draw))
    menu = getattr(bpy.types, "UI_MT_button_context_menu", None)
    if menu is not None:
        menu.prepend(_draw_tab_menu)        # a chat tab's entries first (#573)
        _HOOKED.append((menu, _draw_tab_menu))
        menu.append(_draw_button_menu)
        _HOOKED.append((menu, _draw_button_menu))
    for name in _EDITOR_MENUS:
        menu = getattr(bpy.types, name, None)
        if menu is not None:
            menu.append(_draw_editor_menu)
            _HOOKED.append((menu, _draw_editor_menu))


def unregister() -> None:
    handlers = getattr(getattr(getattr(bpy, "app", None), "handlers", None), "load_pre", None)
    while handlers is not None and _forget_pending in handlers:
        handlers.remove(_forget_pending)
    timers = getattr(getattr(bpy, "app", None), "timers", None)
    if timers is not None and timers.is_registered(_apply_when_answered):
        timers.unregister(_apply_when_answered)
    try:
        from . import translate_ops
        if timers is not None and timers.is_registered(translate_ops._job_tick):    # pylint: disable=protected-access
            timers.unregister(translate_ops._job_tick)                              # pylint: disable=protected-access
    except ImportError:
        pass
    _forget_pending()
    for menu, fn in _HOOKED:
        try:
            menu.remove(fn)
        except (ValueError, RuntimeError):
            pass
    _HOOKED.clear()
    for cls in reversed(_CLASSES + _batch_classes()):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
