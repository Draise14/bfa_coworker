# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Edit Captions in Blender (#766): the caption strips of the edit as text in the Text Editor, one caption per line with its
time, ``[0:10.4 - 0:12.1] edit the transcript through``.  The pure parts are in ``caption_edit`` (the document, the diff) and
``caption_edit_apply`` (the strips); this module is the text data-block, the operators and the glue to the one Text Editor
header / panel / timer that ``transcript_edit_ops`` draws for both kinds of document (the text's state says which one:
``"mode": "captions"``).

* **Edit Captions** (Strip menu, Strip tab): the captions over the selected clips (else every caption) open as text.
* **Apply / Live / Refresh / Play from Line / Jump to Playhead**: the operators of Edit by Transcript, which hand a captions
  document to this module.  Apply is one undo step and changes only what is shown, never the cut.
* **Insert Caption at Playhead** (header button, Ctrl+Shift+I in the Text Editor): a new line at the playhead's time at its
  place in the text; it changes the text only.
* **Mode switch** (header): the other document for the same clips.
* **No audio bridge** (Edit by Transcript): the text that has no sound behind it, as a new caption line.
"""

from __future__ import annotations

__all__ = ("register", "unregister")

import json
from typing import Any

import bpy  # pylint: disable=import-error
from bpy.props import BoolProperty, EnumProperty, IntProperty, StringProperty  # pylint: disable=import-error
from bpy.types import Operator  # pylint: disable=import-error

from . import caption_edit as ce
from . import caption_edit_apply as cea
from . import transcript_edit as te
from . import transcript_edit_ops as tops
from .wand import scene as _seq_scene
from .wand.spec import agent_line

MODE = "captions"
NO_CAPTIONS = "No captions on these clips yet"
NO_AUDIO_BADGE = "no audio: add it in Edit Captions"


def is_captions(state: dict | None) -> bool:
    return bool(state) and state.get("mode") == MODE


def _fps(scene: Any) -> float:
    return scene.render.fps / (scene.render.fps_base or 1.0)


def _j(state: dict, key: str, default: Any) -> Any:
    return tops._j(state, key, default)       # pylint: disable=protected-access


# -- the document -----------------------------------------------------------------------------------

def _fill(state: dict, scene: Any, captions: list[dict], body: str) -> None:
    fps = _fps(scene)
    tl = cea.timeline_state(scene, _j(state, "keys", []) or None)
    state["ids"] = json.dumps([c["id"] for c in captions])
    state["lanes"] = json.dumps([c["lane"] for c in captions])
    state["base"] = body
    state["tl"] = json.dumps(tl)
    state["sig"] = tops._hash(state["tl"])    # pylint: disable=protected-access
    state["lines"] = json.dumps([[n, int(scene.frame_start + round(c["start"] * fps))] for n, c in enumerate(captions)])
    state["fps"] = float(fps)
    state["flags"] = "[]"
    state["live"] = False                     # no Live in Edit Captions
    state["applied"] = tops._hash(body)       # pylint: disable=protected-access


def text_for(scene: Any) -> Any:
    for text in bpy.data.texts:
        st = tops.state_of(text)
        if is_captions(st) and st.get("scene") == scene.name:
            return text
    return None


def open_captions(scene: Any, keys: list[str]) -> tuple[Any, str]:
    """The captions of *keys* (every caption when empty) as the scene's captions text; ``(text, note)``.  A text with edits
    not applied is kept as it is."""
    captions = cea.captions_of(scene, keys or None)
    text = text_for(scene)
    note = ""
    if text is None:
        text = bpy.data.texts.new("{:s} captions".format(scene.name))
        state: dict[str, Any] = {"schema": 1, "mode": MODE, "source": "captions:" + scene.name, "path": scene.name,
                                 "scene": scene.name, "retext": "{}", "live": False, "follow": True,
                                 "tokens": "[]", "frames": "{}"}
    else:
        state = tops.state_of(text)
        if tops.pending(text, state):
            return text, "It has edits not applied yet: they are kept (Apply them, or Refresh from Timeline)"
    state["keys"] = json.dumps(list(keys))
    body, _ids = ce.make_document(captions)
    _fill(state, scene, captions, body)
    tops._set_body(text, body)                # pylint: disable=protected-access
    text[te.PROP] = state
    tops._SEEN.pop(text.name, None)           # pylint: disable=protected-access
    return text, note


def _scene_of(state: dict) -> Any:
    return bpy.data.scenes.get(state.get("scene", ""))


def refresh(text: Any) -> dict[str, Any]:
    state = tops.state_of(text)
    scene = _scene_of(state) if state else None
    if scene is None:
        return {"status": "error", "message": "The scene of this text is gone"}
    captions = cea.captions_of(scene, _j(state, "keys", []) or None)
    body, _ids = ce.make_document(captions)
    _fill(state, scene, captions, body)
    tops._set_body(text, body)                # pylint: disable=protected-access
    state["applied"] = tops._hash(text.as_string())     # pylint: disable=protected-access
    text[te.PROP] = state
    tops._SEEN.pop(text.name, None)           # pylint: disable=protected-access
    return {"status": "ok", "message": "The text shows the captions now ({:s})".format(tops._plural(len(captions), "caption"))}   # pylint: disable=protected-access


def timeline_signature(state: dict) -> str:
    """The hash of what the timeline shows of this document's captions now (read only: no id is written)."""
    scene = _scene_of(state)
    if scene is None or scene.sequence_editor is None:
        return state.get("sig", "")
    return tops._hash(json.dumps(cea.timeline_state(scene, _j(state, "keys", []) or None)))   # pylint: disable=protected-access


def stale_lines(state: dict) -> int:
    """How many lines of the document differ from the timeline now (0 when it is as it was made)."""
    scene = _scene_of(state)
    if scene is None or scene.sequence_editor is None:
        return 0
    old = _j(state, "tl", [0, 0, []])
    new = cea.timeline_state(scene, _j(state, "keys", []) or None)
    if old[:2] != new[:2]:
        return max(1, len(new[2]))
    a = {json.dumps(r) for r in old[2]}
    b = {json.dumps(r) for r in new[2]}
    return len(a ^ b) // 2 + len(a ^ b) % 2 if a != b else 0


STALE = ("The captions changed on the timeline since this text was made ({:s}): press Refresh from Timeline. "
         "Your typed changes will be lost: copy them first.")

_DIRTY = {"on": True}                         # the timeline may have changed: set by the depsgraph handler, read by the timer


def take_dirty() -> bool:
    on = _DIRTY["on"]
    _DIRTY["on"] = False
    return on


def plan(state: dict, body: str) -> dict[str, Any]:
    """What *body* asks of the captions, as the Text Editor's panel and overlay read it:
    ``{"edit": {"changed", "flags", "ops", "badges"}, "summary": {counts}}`` (lines 0-based)."""
    out = ce.diff(state.get("base", ""), _j(state, "ids", []), body, _j(state, "lanes", []))
    counts: dict[str, int] = {}
    for op in out["ops"]:
        counts[op["op"]] = counts.get(op["op"], 0) + 1
    edit = {"changed": out["changed"], "flags": [{"line": f["line"], "reason": f["reason"], "message": f["message"]}
                                                  for f in out["flags"]],
            "ops": out["ops"], "badges": out["badges"]}
    return {"edit": edit, "summary": {"counts": counts, "flagged": len(out["flags"])}}


def summary_text(counts: dict[str, int]) -> str:
    names = (("retext", "text changed"), ("retime", "time changed"), ("insert", "new"), ("split", "split"),
             ("merge", "merged"), ("delete", "deleted"))
    return ", ".join("{:d} {:s}".format(counts[k], label) for k, label in names if counts.get(k))


def apply(text: Any, keep_text: bool = False, dry_run: bool = False, confirm: bool = False) -> dict[str, Any]:
    """Apply a captions text to the strips (no undo step of its own).  All or nothing: a text the timeline has moved away
    from (``stale``), a line that is flagged (``flagged``) or one that would remove most of the captions without *confirm*
    (``confirm``) changes nothing and the text stays exactly as typed.  Only an Apply that goes through makes the text again
    from the captions.  (*keep_text* is for Edit by Transcript's Live: there is no Live here, it is ignored.)"""
    del keep_text
    state = tops.state_of(text)
    scene = _scene_of(state)
    out: dict[str, Any] = {"changed": False, "text": text.name}
    if scene is None or scene.sequence_editor is None:
        return dict(out, status="error", message="The scene of this text has no strips")
    if timeline_signature(state) != state.get("sig"):
        return dict(out, status="stale", message=STALE.format(tops._plural(stale_lines(state), "line")))   # pylint: disable=protected-access
    try:
        got = plan(state, text.as_string())
    except ValueError as ex:
        return dict(out, status="error", message="Edit Captions: {!s}. Refresh from Timeline first".format(ex))
    rows = text.as_string().split("\n")
    flags = [{"line": f["line"] + 1, "text": (rows[f["line"]] if f["line"] < len(rows) else "")[:60], "message": f["message"],
              "reason": f["reason"]} for f in got["edit"]["flags"]]
    ops = got["edit"]["ops"]
    keys = _j(state, "keys", []) or None
    if not flags and ops:
        problems = cea.check(scene, ops, keys)
        flags = [{"line": (p["line"] or 0) + 1, "text": "", "message": p["message"], "reason": p["reason"]} for p in problems]
        _note_flags(text, [dict(p, line=p["line"]) for p in problems if p.get("line") is not None])
    if flags:
        return dict(out, status="flagged", flags=flags,
                    message="{:s} fixing first: nothing was applied, the text is as you typed it".format(
                        "1 line needs" if len(flags) == 1 else "{:d} lines need".format(len(flags))))
    if not ops:
        return dict(out, status="nothing", message="Nothing to apply: the text matches the captions")
    removed = sum(1 for o in ops if o["op"] == "delete") + sum(len(o["ids"]) - 1 for o in ops if o["op"] == "merge")
    total = len(_j(state, "ids", []))
    big = removed >= 2 and removed * 2 > total
    if dry_run:
        return dict(out, status="ok", changed=True, flags=[], message=summary_text(got["summary"]["counts"]),
                    needs_confirm=big, removed=removed, total=total)
    if big and not confirm:
        return dict(out, status="confirm", removed=removed, total=total,
                    message="This removes {:d} of {:d} captions".format(removed, total))
    try:
        res = cea.apply_ops(scene, ops, keys)
    except Exception as ex:  # pylint: disable=broad-exception-caught
        return dict(out, status="error", changed=True, message=
                    "Edit Captions stopped part-way ({!s}): it is one undo step, press Ctrl+Z to get the edit back".format(ex))
    if res.get("problems"):
        return dict(out, status="flagged", flags=[{"line": (p["line"] or 0) + 1, "text": "", "message": p["message"],
                                                    "reason": p["reason"]} for p in res["problems"]],
                    message="Lines need fixing first: nothing was applied")
    refresh(text)
    msg = summary_text(res["done"])
    if res["skipped"]:
        msg += "; skipped: " + ", ".join(res["skipped"][:3])
    return dict(out, status="ok", changed=True, flags=[], message="Captions: " + msg)


def _note_flags(text: Any, problems: list[dict]) -> None:
    """Apply-time problems (no room, no clip) as tags on their lines, until the text changes."""
    seen = tops._SEEN.setdefault(text.name, {})            # pylint: disable=protected-access
    seen["apply_badges"] = (tops._hash(text.as_string()),   # pylint: disable=protected-access
                            {int(p["line"]): [p["reason"]] for p in problems})
    tops._redraw_text_editors()                             # pylint: disable=protected-access


def line_frames(text: Any, state: dict) -> dict[int, int]:
    """``{line: frame}`` of the lines of the text as it is now (each line's start time)."""
    scene = _scene_of(state)
    if scene is None:
        return {}
    fps = _fps(scene)
    out = {}
    for n, raw in ce.lines_of(text.as_string()):
        p = ce.parse_line(raw)
        if p["start"] is not None and p["text"]:
            out[n] = int(scene.frame_start + round(p["start"] * fps))
    return out


def last_frame(text: Any, state: dict) -> int | None:
    """The last frame any caption line of the text lasts to (its end time), for the line playing at the playhead."""
    scene = _scene_of(state)
    if scene is None:
        return None
    fps = _fps(scene)
    ends = []
    for _n, raw in ce.lines_of(text.as_string()):
        p = ce.parse_line(raw)
        t = p["end"] if p["end"] is not None else p["start"]
        if t is not None:
            ends.append(int(scene.frame_start + round(t * fps)))
    return max(ends) if ends else None


# -- operators --------------------------------------------------------------------------------------

def _selected_media(context: Any, scene: Any) -> list:
    ed = scene.sequence_editor
    if ed is None:
        return []
    chosen = [s for s in ed.strips if s.select and s.type in {'SOUND', 'MOVIE'}]
    if chosen:
        return chosen
    active = ed.active_strip
    return [active] if active is not None and active.type in {'SOUND', 'MOVIE'} and active.select else []


def _auto_captions_dialog(context: Any) -> None:
    window, area, region = tops._sequencer_area(context)       # pylint: disable=protected-access
    try:
        if area is not None:
            with context.temp_override(window=window, area=area, region=region):
                bpy.ops.bfacw.auto_captions('INVOKE_DEFAULT')
        else:
            bpy.ops.bfacw.auto_captions('INVOKE_DEFAULT')
    except RuntimeError:
        pass


class BFACW_OT_open_captions(Operator):  # type: ignore[misc]
    """Edit the captions as text: one line per caption with its time; change the words, the times, add, split, join or delete lines, then Apply"""

    bl_idname = "bfacw.open_captions"
    bl_label = "Edit Captions"
    bl_description = agent_line(__doc__)
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return _seq_scene.poll(cls, context)

    def execute(self, context):
        scene = _seq_scene.sequencer_scene(context) or context.scene
        keys = cea.scope_keys(scene, _selected_media(context, scene))
        if keys and not cea.captions_of(scene, keys):
            keys = []                           # the selected clips have none: the whole edit, if it has any
            if not cea.captions_of(scene):
                return self._none(context)
        if not keys and not cea.captions_of(scene):
            return self._none(context)
        text, note = open_captions(scene, keys)
        shown = tops.show_text(context, text)
        n = len(_j(tops.state_of(text) or {}, "ids", []))
        msg = "“{:s}”: {:s}. Edit the text, then Apply (Text Editor header)".format(text.name, tops._plural(n, "caption"))  # pylint: disable=protected-access
        if shown is None and getattr(context, "screen", None) is not None:
            msg += "; open it in a Text Editor"
        self.report({'INFO'}, msg + (". " + note if note else ""))
        return {'FINISHED'}

    def _none(self, context):
        self.report({'INFO'}, NO_CAPTIONS + ": Auto Captions makes them")
        _auto_captions_dialog(context)
        return {'CANCELLED'}


class BFACW_OT_captions_insert_at_playhead(Operator):  # type: ignore[misc]
    """Insert a caption line at the playhead's time, at its place in the text, ready to type (the timeline changes when you Apply)"""

    bl_idname = "bfacw.captions_insert_at_playhead"
    bl_label = "Insert Caption at Playhead"
    bl_description = agent_line(__doc__)
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        text = tops._context_text(context)     # pylint: disable=protected-access
        if not is_captions(tops.state_of(text)):
            cls.poll_message_set("Show a captions text (Sequencer > Strip > Edit Captions)")
            return False
        return True

    def execute(self, context):
        text = tops._context_text(context)     # pylint: disable=protected-access
        state = tops.state_of(text)
        scene = _scene_of(state)
        if scene is None:
            return {'CANCELLED'}
        t = (scene.frame_current - scene.frame_start) / _fps(scene)
        body = text.as_string()
        got = ce.insert_edit(body, t)
        space = getattr(context, "space_data", None)
        if got["kind"] == "inside":
            _cursor(text, got["line"], space)
            self.report({'INFO'}, "The playhead is inside the caption on line {:d}: put the cursor where it should split and "
                        "press Enter".format(got["line"] + 1))
            return {'FINISHED'}
        lines = body.split("\n")
        lines.insert(got["at"], got["line"])
        text.from_string("\n".join(lines))
        _cursor(text, got["at"], space)
        a, b = got["select"]
        try:
            text.select_set(got["at"], a, got["at"], b)
        except (AttributeError, TypeError, RuntimeError):
            pass
        tops._SEEN.setdefault(text.name, {})["cursor"] = got["at"]     # pylint: disable=protected-access
        self.report({'INFO'}, "New caption at {:s}: type its text, then Apply".format(ce.format_time(t)))
        return {'FINISHED'}


def _cursor(text: Any, line: int, space: Any) -> None:
    try:
        text.cursor_set(line)
    except (AttributeError, TypeError, RuntimeError):
        text.current_line_index = line
    tops._SEEN.setdefault(text.name, {})["cursor"] = line      # pylint: disable=protected-access
    if getattr(space, "type", "") == 'TEXT_EDITOR':
        tops._visible_line_top(space, line)    # pylint: disable=protected-access


MODE_ITEMS = (("TRANSCRIPT", "Edit by Transcript", "The words that were said: delete words and the footage goes"),
              ("CAPTIONS", "Edit Captions", "The captions on screen: only what is shown changes, the cut never"))


class BFACW_OT_text_mode(tops._TextOp, Operator):  # type: ignore[misc]
    """Switch this Text Editor between Edit by Transcript (the words said) and Edit Captions (the captions shown) for the same clips"""

    bl_idname = "bfacw.text_mode"
    bl_label = "Text Mode"
    bl_description = agent_line(__doc__)

    mode: EnumProperty(name="Mode", items=MODE_ITEMS, default="CAPTIONS", options={'SKIP_SAVE'})  # type: ignore[valid-type]

    @classmethod
    def description(cls, _context, props):
        return agent_line({"TRANSCRIPT": MODE_ITEMS[0][2], "CAPTIONS": MODE_ITEMS[1][2]}.get(props.mode, cls.__doc__))

    def execute(self, context):
        text = self.text(context)
        state = tops.state_of(text) if text is not None else None
        scene = _scene_of(state) if state else None
        if scene is None:
            return {'CANCELLED'}
        if (self.mode == "CAPTIONS") == is_captions(state):
            return {'FINISHED'}
        if self.mode == "CAPTIONS":
            return self._to_captions(context, scene, state)
        return self._to_transcript(context, scene, state)

    def _to_captions(self, context, scene, state):
        sources = tops.source_strips(scene, state["source"])
        keys = cea.scope_keys(scene, sources)
        if not cea.captions_of(scene, keys):
            self.report({'INFO'}, NO_CAPTIONS + ": Auto Captions makes them")
            tops._ASKED.pop(scene.name, None)          # pylint: disable=protected-access
            for s in scene.sequence_editor.strips:
                s.select = s.name in {x.name for x in sources}
            _auto_captions_dialog(context)
            return {'CANCELLED'}
        new, note = open_captions(scene, keys)
        tops.show_text(context, new)
        self._show(context, new)
        if note:
            self.report({'INFO'}, note)
        return {'FINISHED'}

    def _to_transcript(self, context, scene, state):
        keys = _j(state, "keys", [])
        strip = _media_for(scene, keys)
        if strip is None:
            self.report({'WARNING'}, "These captions don't come from a sound or movie strip in this scene")
            return {'CANCELLED'}
        started = tops.transcribe_first(self, context, scene, strip)      # an untranscribed file is transcribed first (#770)
        if started is not None:
            return started
        try:
            new, note = tops.open_transcript(scene, strip)
        except tops._Problem as ex:             # pylint: disable=protected-access
            self.report({'WARNING'}, str(ex))
            return {'CANCELLED'}
        self._show(context, new)
        if note:
            self.report({'INFO'}, note)
        return {'FINISHED'}

    def modal(self, context, event):
        from . import captions_ops
        return captions_ops.wait_modal(self, context, event)

    def cancel(self, context):
        from . import captions_ops
        captions_ops.wait_cancel(self, context)

    @staticmethod
    def _show(context, new):
        space = getattr(context, "space_data", None)
        if getattr(space, "type", "") == 'TEXT_EDITOR':
            space.text = new
        else:
            tops.show_text(context, new)


def _media_for(scene: Any, keys: list[str]) -> Any:
    """The sound or movie strip the captions of *keys* come from (the first one, by time)."""
    ed = scene.sequence_editor
    media = [s for s in ed.strips if s.type in {'SOUND', 'MOVIE'}]
    if keys:
        media = [s for s in media if cea.scope_keys(scene, [s]) and cea.scope_keys(scene, [s])[0] in keys]
    else:
        wanted = {(cea._co().tag_of(s) or {}).get("source") for s in cea._co().caption_lines(scene)}   # pylint: disable=protected-access
        media = [s for s in media if cea.scope_keys(scene, [s]) and cea.scope_keys(scene, [s])[0] in wanted] or media
    if not media:
        return None
    sound = [s for s in media if s.type == 'SOUND' and tops.strip_path(s)]
    return min(sound or media, key=lambda s: s.left_handle)


# -- the no-audio bridge ----------------------------------------------------------------------------

def no_audio_line(text: Any) -> int | None:
    """The text line of a transcript the cursor is on, when it is flagged "no audio" (shown now); else None."""
    state = tops.state_of(text)
    if not state or is_captions(state):
        return None
    line = int(getattr(text, "current_line_index", 0) or 0)
    return line if any(f["line"] == line and f["reason"] == "no_audio" for f in _flags(text, state)) else None


def _flags(text: Any, state: dict) -> list[dict]:
    """The flagged lines of a transcript text as it is now (0-based lines): the pending edit's, else the last apply's."""
    if tops._is_pending(text, state):            # pylint: disable=protected-access
        return list(((tops._SEEN.get(text.name) or {}).get("edit") or {}).get("flags") or ())   # pylint: disable=protected-access
    return [dict(f, line=int(f["line"]) - 1) for f in _j(state, "flags", [])]


class BFACW_OT_transcript_add_as_caption(tops._TextOp, Operator):  # type: ignore[misc]
    """The text that has no sound behind it becomes a new caption: Edit Captions opens with it at this place, and it leaves the transcript"""

    bl_idname = "bfacw.transcript_add_as_caption"
    bl_label = "Add as Caption in Edit Captions"
    bl_description = agent_line(__doc__)
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        text = tops._context_text(context)       # pylint: disable=protected-access
        if text is None or is_captions(tops.state_of(text)):
            cls.poll_message_set("Only in Edit by Transcript, on a line flagged \"no audio\"")
            return False
        if no_audio_line(text) is None:
            cls.poll_message_set("Put the cursor on a line flagged \"no audio\"")
            return False
        return True

    def execute(self, context):
        text = self.text(context)
        state = tops.state_of(text)
        scene = _scene_of(state)
        line = no_audio_line(text) if text is not None else None
        if scene is None or line is None:
            return {'CANCELLED'}
        body_lines = text.as_string().split("\n")
        raw = body_lines[line] if line < len(body_lines) else ""
        typed = _typed_part(text, state, raw)
        if not typed:
            self.report({'WARNING'}, "No typed text found on this line")
            return {'CANCELLED'}
        t = _line_time(text, state, line, scene)
        keys = cea.scope_keys(scene, tops.source_strips(scene, state["source"]))
        if keys and not cea.captions_of(scene, keys, False):
            keys = []
        if not cea.captions_of(scene, keys or None, False):
            self.report({'INFO'}, NO_CAPTIONS + ": Auto Captions makes them first")
            return {'CANCELLED'}
        # the transcript text loses what it had typed there, so it stops being flagged
        new_raw = raw.replace(typed, "", 1)
        new_raw = " ".join(new_raw.split()) if te.parse_mark(new_raw) is None else new_raw.rstrip()
        if not new_raw.strip() or (te.MARK_RE.match(new_raw) and not new_raw[te.MARK_RE.match(new_raw).end():].strip()):
            del body_lines[line]
        else:
            body_lines[line] = new_raw
        tops._set_body(text, "\n".join(body_lines))      # pylint: disable=protected-access
        tops._SEEN.pop(text.name, None)          # pylint: disable=protected-access
        cap_text, _note = open_captions(scene, keys)
        body = cap_text.as_string()
        info = ce.insert_edit(body, t)
        if info["kind"] == "inside":             # the line stands inside a caption: the new one follows that caption
            end = ce.parse_line(body.split(chr(10))[info["line"]])["end"]
            start = end if end is not None else t
            info = {"at": info["line"] + 1, "line": ce.format_line(start, start + ce.DEFAULT_S, ce.PLACEHOLDER)}
        at = info["at"]
        row = info["line"].replace(ce.PLACEHOLDER, typed)
        rows = body.split(chr(10))
        rows.insert(at, row)
        cap_text.from_string(chr(10).join(rows))
        try:
            cap_text.cursor_set(at)
        except (AttributeError, TypeError, RuntimeError):
            pass
        BFACW_OT_text_mode._show(context, cap_text)    # pylint: disable=protected-access
        self.report({'INFO'}, "“{:s}” is a new caption line now: check its time, then Apply".format(typed[:40]))
        return {'FINISHED'}


def _typed_part(text: Any, state: dict, raw: str) -> str:
    """The words of *raw* that have no sound behind them (the flagged part of the line); the whole text of the line when
    the part can't be told."""
    line = int(getattr(text, "current_line_index", 0) or 0)
    for f in _flags(text, state):
        if f["line"] == line and f["reason"] == "no_audio" and f.get("text"):
            return str(f["text"]).strip()
    body = te.MARK_RE.sub("", raw, count=1).strip()
    return body


def _line_time(text: Any, state: dict, line: int, scene: Any) -> float:
    """The time (seconds from the scene's start) the transcript line stands at: its own mark, else the mark of the line
    before it."""
    rows = text.as_string().split("\n")
    for k in range(line, -1, -1):
        t = te.parse_mark(rows[k]) if k < len(rows) else None
        if t is not None:
            return float(t) if k == line else float(t) + 0.1
    return 0.0


_CLASSES = (BFACW_OT_open_captions, BFACW_OT_captions_insert_at_playhead, BFACW_OT_text_mode,
            BFACW_OT_transcript_add_as_caption)
_REGISTERED: list[type] = []
_KEYMAPS: list[tuple[Any, Any]] = []
KEY = ("I", True, True)           # Ctrl+Shift+I


@bpy.app.handlers.persistent
def _on_depsgraph(*_args: Any) -> None:
    """Something on the timeline may have changed: the timer looks at the captions once (not every half second)."""
    _DIRTY["on"] = True


def register() -> None:
    handlers = bpy.app.handlers.depsgraph_update_post
    if _on_depsgraph not in handlers:
        handlers.append(_on_depsgraph)
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
        _REGISTERED.append(cls)
    try:
        kc = bpy.context.window_manager.keyconfigs.addon
    except AttributeError:
        kc = None
    if kc is not None:
        km = kc.keymaps.new(name="Text", space_type='TEXT_EDITOR')
        kmi = km.keymap_items.new(BFACW_OT_captions_insert_at_playhead.bl_idname, KEY[0], 'PRESS', ctrl=KEY[1], shift=KEY[2])
        _KEYMAPS.append((km, kmi))


def unregister() -> None:
    handlers = bpy.app.handlers.depsgraph_update_post
    while _on_depsgraph in handlers:
        handlers.remove(_on_depsgraph)
    for km, kmi in _KEYMAPS:
        try:
            km.keymap_items.remove(kmi)
        except (RuntimeError, ReferenceError):
            pass
    _KEYMAPS.clear()
    for cls in reversed(_REGISTERED):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
    _REGISTERED.clear()
