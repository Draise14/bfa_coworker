# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Level Voice (#697), the Blender side of the UI: the **Level Voice...** wand (the Sequencer's Video panel and Strip
menu, next to Remove Silences), its dialog, and **Remove Levelling** (its own entry, last).  The plan is
``wand/level_plan.py`` (bpy-free), what is read and written is ``wand/level.py``.

It is a wand (``_misc/wand_panel_rules.md``): the options are in its dialog, in boxes with a header each, with two
lines worked out before anything is applied ("Whole strip: +19 dB to reach Podcast (-16). Room noise comes up by the
same." and "Sentence by sentence: 312 sentences evened out, 14 held at the limit, 4 held back by the headroom ..."); one report
line says what it did; one undo step.

Reading a long sound takes a while, so the wand reads it in a small modal operator first
(``bfacw.level_voice_read``: a piece of the sound at a time, the status bar shows the progress, Esc stops and
nothing has changed), then opens the dialog.  A sound read before (Remove Silences, an earlier Level Voice) is in
the cache and the dialog opens at once.  No engine and no model are needed.
"""

from __future__ import annotations

__all__ = (
    "BFACW_OT_level_remove",
    "BFACW_OT_level_voice",
    "BFACW_OT_level_voice_read",
    "register",
    "unregister",
)

import time
from typing import Any

import bpy  # pylint: disable=import-error
from bpy.props import BoolProperty, EnumProperty, FloatProperty  # pylint: disable=import-error
from bpy.types import Operator  # pylint: disable=import-error

from .shared import icon as safe_icon
from .wand import level, level_plan as lp
from .wand import scene as _seq
from .wand import scope as _scope
from .wand import sequencer as _wand
from .wand.spec import agent_line

TICK = 0.02
NOTHING_TO_REMOVE = "No selected strip has levelling from Level Voice"
SLICE_S = 0.1           # how long the reader works between two redraws
SCOPES = tuple(_scope.items())          # the Range choice, the same words in every video tool (#750); SELECTED and EDIT as before
_TARGET_ICONS = {"VIDEO": "FILE_MOVIE", "PODCAST": "SPEAKER", "QUIET": "PLAY_SOUND"}
# What the dialog starts from, and what "Reset to Defaults" puts back (the scope follows the selection, so it is not here).
DEFAULTS = {"target": "PODCAST", "strength": 100.0, "max_change": lp.MAX_CHANGE_DB, "raise_whole": True, "headroom": "STANDARD"}
_STATE: dict[str, Any] = {"prepared": None, "key": None, "computed": None, "settings": None, "quiet": False,
                          "reading": False, "pending": 0.0, "line": ""}


def _clear_state(*_args: Any) -> None:
    """Forget what was read for the dialog (a file was loaded, an undo or redo happened: its strips may be gone)."""
    _STATE.update(prepared=None, key=None, computed=None, settings=None, reading=False, pending=0.0, dialog_scope=None)


# -- what to level -------------------------------------------------------------------------------------

def _scene(context: Any) -> Any:
    return _wand._scene(context)  # pylint: disable=protected-access


def _sounds(context: Any, scope: str) -> list:
    """The sound strips of the Range *scope* at the level the artist is looking at (a movie brings its sound)."""
    scene = _scene(context)
    editor = scene.sequence_editor
    if editor is None:
        return []
    if scope == _scope.EDIT:             # every sound strip, also one no movie goes with
        strips, _channels = _wand._level(editor)  # pylint: disable=protected-access
        return sorted((s for s in strips if s.type == "SOUND"), key=_wand._left)  # pylint: disable=protected-access
    return _wand.range_sounds(scene, scope)[0]  # pylint: disable=protected-access


def _limit(context: Any, scope: str) -> tuple[int, int] | None:
    """The frames ``(first, end)`` the Range *scope* keeps to (Scene Frame Range), else ``None``."""
    if _scope.normal(scope) != _scope.SCENE:
        return None
    first, end, _preview = _scope.frame_range(_scene(context))
    return first, end


def _line(context: Any, scope: str, sounds: list) -> str:
    """What the choice covers, in the words every video tool's dialog uses."""
    try:
        scene = _scene(context)
        return _scope.covers_line(scope, sounds, _limit(context, scope), _wand._fps(scene),  # pylint: disable=protected-access
                                  _scope.frame_range(scene)[2])
    except (AttributeError, TypeError, ValueError):
        return ""


def _default_scope(context: Any) -> str:
    """Selected Strips when a sound (or a movie with one) is selected, else Whole Edit."""
    return "SELECTED" if _sounds(context, "SELECTED") else "EDIT"


def _unread(context: Any, sounds: list, limit: tuple[int, int] | None = None) -> float:
    """Seconds of sound that have to be read before the dialog (what no earlier read has in the cache)."""
    plans = _wand._read_jobs(_scene(context), sounds, limit)[0]  # pylint: disable=protected-access
    return sum(max(0.0, p[4] - p[3]) for p in plans if not _wand._cached(p[1], True))  # pylint: disable=protected-access


def _prepare(context: Any, scope: str, report_progress: bool = True) -> level.Prepared | None:
    sounds = _sounds(context, scope)
    _STATE["line"] = _line(context, scope, sounds)
    if not sounds:
        _STATE.update(prepared=None, key=None, computed=None, pending=0.0)
        return None
    key = (scope, tuple(s.name for s in sounds))
    prepared = level.prepare(_scene(context), sounds, context, report_progress,
                             channels=_wand._level(_scene(context).sequence_editor)[1],  # pylint: disable=protected-access
                             limit=_limit(context, scope))
    _STATE.update(prepared=prepared, key=key, computed=None, settings=None, pending=0.0)
    return prepared


def _computed(prepared: level.Prepared, settings: level.LevelSettings) -> dict[str, Any]:
    """The plans for *settings*, kept until the settings or what was read change (a dialog redraws often)."""
    if _STATE["computed"] is None or _STATE["settings"] != (id(prepared), settings):
        _STATE["computed"] = level.compute(prepared, settings)
        _STATE["settings"] = (id(prepared), settings)
    return _STATE["computed"]


def _scope_changed(self: Any, context: Any) -> None:
    """Another "Which" in the dialog: what is already read is shown at once; what is not is not read here (no Esc
    inside a dialog): the dialog says how long it will take and Level Voice reads it when pressed."""
    if _STATE["quiet"]:
        return
    sounds = _sounds(context, self.scope)
    _STATE["line"] = _line(context, self.scope, sounds)
    seconds = _unread(context, sounds, _limit(context, self.scope)) if sounds else 0.0
    if seconds > 0:
        _STATE.update(prepared=None, key=None, computed=None, settings=None, pending=seconds)
    else:
        _prepare(context, self.scope)


def _minutes(seconds: float) -> str:
    return "{:.0f} min".format(seconds / 60.0) if seconds >= 90 else "{:.0f} s".format(max(1.0, seconds))


def _target_items() -> list[tuple]:
    return [(ident, "{:s} ({:.0f})".format(label, value), tip, _TARGET_ICONS[ident], n)
            for n, (ident, label, value, tip) in enumerate(lp.TARGETS)]


def _target_db(ident: str) -> float:
    return next(v for i, _l, v, _t in lp.TARGETS if i == ident)


def _headroom_items() -> list[tuple]:
    return [(ident, "{:s} ({:g} dB)".format(label, value), tip, "", n)           # no icons: three of a kind would read as chosen / locked
            for n, (ident, label, value, tip) in enumerate(lp.HEADROOMS)]


def _settings_of(op: Any) -> level.LevelSettings:
    return level.LevelSettings(_target_db(op.target), op.strength / 100.0, op.max_change, op.raise_whole,
                               lp.headroom_for(op.headroom))


def _values_of(op: Any) -> dict[str, Any]:
    """What the dialog remembers: its options (not the Range, which is chosen per run)."""
    return {"target": op.target, "strength": float(op.strength), "max_change": float(op.max_change),
            "raise_whole": bool(op.raise_whole), "headroom": op.headroom}


def _valid(name: str, value: Any) -> bool:
    """Is *value* one the option *name* can hold (a remembered value from an older file may not be)."""
    if name == "target":
        return any(value == i for i, _l, _v, _t in lp.TARGETS)
    if name == "headroom":
        return any(value == i for i, _l, _v, _t in lp.HEADROOMS)
    if name == "raise_whole":
        return isinstance(value, bool)
    if name == "strength":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and 0.0 <= value <= 100.0
    if name == "max_change":
        return isinstance(value, (int, float)) and not isinstance(value, bool) and 0.0 <= value <= 30.0
    return False


def _recall_into(op: Any, scene: Any) -> None:
    """Open with the settings the scene remembers (the last run in this file): the session's own memory covers a scene
    that has none yet."""
    for name, value in level.recall(scene).items():
        if name in DEFAULTS and _valid(name, value) and not _given(op, name):
            setattr(op, name, value)


def _given(op: Any, name: str) -> bool:
    """Was option *name* passed by the caller (``bpy.ops.bfacw.level_voice(headroom='SAFE')``)?  Those are kept."""
    try:
        return bool(op.properties.is_property_set(name))
    except (AttributeError, TypeError, ReferenceError):
        return False


def _reset_defaults(self: Any, _context: Any) -> None:
    """The "Reset to Defaults" switch of the dialog: every option back to its default, the switch off again."""
    if not self.reset_defaults:
        return
    for name, value in DEFAULTS.items():
        setattr(self, name, value)
    self.reset_defaults = False


# -- the dialog ------------------------------------------------------------------------------------------

def _wrapped(layout: Any, text: str, width: int) -> None:
    from .highlight_picks_ops import _wrapped as wrapped
    wrapped(layout, text, width)


def _covers(box: Any, line: Any) -> None:
    """The line under the Range buttons (what the choice covers), one label for each line it takes."""
    for n, text in enumerate(_scope.wrap(str(line or " "), 50)):
        box.label(text=text, icon=safe_icon("INFO") if n == 0 else "BLANK1")


def _draw_dialog(layout: Any, op: Any) -> None:
    """The dialog: what to level, to what, how far, then two lines in plain words; Remove Levelling last."""
    box = layout.box()
    box.label(text="Range: which part of the edit", icon=safe_icon("RESTRICT_SELECT_OFF"))
    col = box.column()
    col.use_property_split = True            # the "Range" label left of the row, as in the other dialogs
    col.prop(op, "scope", expand=True)
    _covers(box, _STATE.get("line"))
    box = layout.box()
    box.label(text="Target: how loud the speech ends up", icon=safe_icon("SPEAKER"))
    box.prop(op, "target", expand=True)
    box.prop(op, "raise_whole")
    box = layout.box()
    box.label(text="Headroom: how far under full scale", icon=safe_icon("SOUND"))
    box.prop(op, "headroom", expand=True)
    prepared = _STATE["prepared"]
    if prepared is not None and any(i.get("stereo") and not i.get("summed") for i in prepared.items):
        _wrapped(box, "A stereo strip's waveform can show red up to 6 dB before the mix clips.", 52)
    box = layout.box()
    box.label(text="How far: sentence against sentence", icon=safe_icon("SORTSIZE"))
    box.prop(op, "strength")
    box.prop(op, "max_change")
    layout.prop(op, "reset_defaults", toggle=True)
    _STATE["dialog_scope"] = op.scope
    box = layout.box()
    if prepared is None:
        if _STATE["pending"] > 0:
            box.label(text="Not read yet", icon=safe_icon("TIME"))
            _wrapped(box, "Press Level Voice to read {:s} of sound; the status bar shows the progress.".format(
                _minutes(_STATE["pending"])), 52)
        else:
            box.label(text="No sound strip here: choose Whole Edit, or another range", icon=safe_icon("INFO"))
        return
    box.label(text="What will happen", icon=safe_icon("INFO"))
    if prepared.items:
        done = _computed(prepared, _settings_of(op))
        for text in done["lines"]:
            _wrapped(box, text, 52)
        stats = done["stats"]
        if stats["measured"] and stats["at_limit"] >= 0.2 * stats["measured"] and stats["at_limit"] >= 2:
            _wrapped(box, "Many sentences are held at the limit: raise Largest Change to even them out more (the room "
                          "noise of the quiet ones comes up with them).", 52)
        stopped = stats["limited_peak"] + stats.get("over_headroom", 0)
        if stats["measured"] and stopped >= 0.2 * stats["measured"] and stopped >= 2:
            smaller = " or a smaller Headroom" if stats.get("headroom", 1.0) > lp.DEFAULT_HEADROOM_DB else ""
            _wrapped(box, "Loud peaks stop many sentences short of the target (the Sequencer has no limiter): the "
                          "strip will read lower than the target. Choose Quiet{:s}, or accept the lower level.".format(smaller), 52)
        box.label(text="{:d} volume key{:s} on {:d} strip{:s}".format(
            stats["keys"], "" if stats["keys"] == 1 else "s", len(prepared.items),
            "" if len(prepared.items) == 1 else "s"), icon=safe_icon("KEYFRAME"))
    for text in prepared.notes:
        _wrapped(box, text, 52)
    for _name, why in prepared.skipped[:4]:
        _wrapped(box, why, 52)
    if any(i["kind"] == "ours" for i in prepared.items):
        layout.separator()
        layout.operator("bfacw.level_remove", icon=safe_icon("X")).scope = op.scope


class BFACW_OT_level_voice(Operator):
    """Level the voice: bring the strip's speech to a target loudness and even out sentence against sentence with volume keys on the sound strip"""
    bl_idname = "bfacw.level_voice"
    bl_label = "Level Voice"
    bl_description = agent_line(
        "Level the voice with volume keys on the sound strip: first the whole strip goes to a target loudness (its "
        "room noise comes up by the same), then each sentence (from the transcript, else the phrases found in the "
        "sound) is evened out around that, quiet ones up and loud ones down. The changes sit beside the words, a "
        "pause takes the lower volume of the sentences next to it, and loud sounds dip to stay under full scale "
        "(per strip: several strips together can still pass it). Not a compressor, no noise reduction. Level after "
        "cutting: a cut copies the curve to every piece. Remove Levelling takes it off again.")
    bl_options = {'REGISTER', 'UNDO'}

    scope: EnumProperty(  # type: ignore[valid-type]
        name="Range", description="Which part of the edit to level: the selected strips, the scene's frame range, or "
                                  "every sound strip", items=list(SCOPES), default="SELECTED",
        options={'SKIP_SAVE'}, update=_scope_changed)
    target: EnumProperty(  # type: ignore[valid-type]
        name="Target", description="How loud the speech of each strip ends up", items=_target_items(), default="PODCAST",
        options={'SKIP_SAVE'})
    raise_whole: BoolProperty(  # type: ignore[valid-type]
        name="Raise the whole strip to the target", default=True, options={'SKIP_SAVE'},
        description="First move the whole strip to the target loudness (a quiet recording comes up, its room noise "
                    "with it). Off: only even out the sentences around the strip's present loudness")
    strength: FloatProperty(  # type: ignore[valid-type]
        name="Strength", description="How far each sentence goes towards the strip's level (0 changes nothing, 100 all "
                                     "the way)", default=100.0, min=0.0, max=100.0, subtype='PERCENTAGE', precision=0,
        options={'SKIP_SAVE'})
    max_change: FloatProperty(  # type: ignore[valid-type]
        name="Largest Change", description="The most a sentence is moved up or down around the strip's level, so one "
                                           "whispered aside does not drag the room noise far up",
        default=lp.MAX_CHANGE_DB, min=0.0, max=30.0, precision=1, options={'SKIP_SAVE'})
    headroom: EnumProperty(  # type: ignore[valid-type]
        name="Headroom", description="How far under full scale Level Voice may raise the loudest sound of a strip (a sound "
                                     "already louder is left as it is: nothing is turned down for it)",
        items=_headroom_items(), default="STANDARD", options={'SKIP_SAVE'})
    reset_defaults: BoolProperty(  # type: ignore[valid-type]
        name="Reset to Defaults", default=False, options={'SKIP_SAVE'}, update=_reset_defaults,
        description="Put Target, Headroom, Strength, Largest Change and the whole-strip switch back to their defaults")
    read_done: BoolProperty(  # type: ignore[valid-type]
        name="Read Done", default=False, options={'SKIP_SAVE', 'HIDDEN'},
        description="The sound was read (or reading it failed): open the dialog without reading again")

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _seq.poll(cls, context)

    def invoke(self, context: Any, _event: Any) -> set[str]:
        if _STATE["reading"]:
            self.report({'WARNING'}, "Level Voice is already reading a sound (Esc stops it)")
            return {'CANCELLED'}
        _recall_into(self, _scene(context))
        _STATE["quiet"] = True
        try:
            if not _given(self, "scope"):           # the default follows the selection; the Range is chosen per run
                self.scope = _default_scope(context)
        finally:
            _STATE["quiet"] = False
        sounds = _sounds(context, self.scope)
        if not sounds:
            self.report({'WARNING'}, _scope.nothing_message(self.scope, "sound strip (or movie strip with its sound)", "level"))
            return {'CANCELLED'}
        if not self.read_done and context.window is not None and _unread(context, sounds, _limit(context, self.scope)) > 0:
            try:
                started = 'RUNNING_MODAL' in bpy.ops.bfacw.level_voice_read('INVOKE_DEFAULT', scope=self.scope)
            except RuntimeError:
                started = False
            if started:
                return {'CANCELLED'}          # the reader opens this dialog again when it has read the sound
        if _prepare(context, self.scope) is None:
            return {'CANCELLED'}
        return context.window_manager.invoke_props_dialog(self, width=420, title="Level Voice", confirm_text="Level Voice")

    def draw(self, _context: Any) -> None:
        self.layout.use_property_split = False
        _draw_dialog(self.layout, self)

    def cancel(self, _context: Any) -> None:
        _STATE["dialog_scope"] = None

    def execute(self, context: Any) -> set[str]:
        scene = _scene(context)
        if not _sounds(context, self.scope):
            self.report({'WARNING'}, "No sound strip plays inside the scene's frame range" if self.scope == _scope.SCENE
                        else "The edit has no sound strip (or movie strip with its sound) to level")
            return {'CANCELLED'}
        prepared = _prepare(context, self.scope)         # read again, from the cache: the strips may have changed since
        if prepared is None or not prepared.items:
            for _name, why in (prepared.skipped if prepared else ()):
                self.report({'WARNING'}, why)
            for text in (prepared.notes if prepared else ()):
                self.report({'WARNING'}, text)
            if prepared is None or not prepared.skipped:
                self.report({'WARNING'}, "Nothing could be read to level")
            return {'CANCELLED'}
        done = level.compute(prepared, _settings_of(self))
        applied = level.apply(scene, done["plans"])
        level.remember(scene, _values_of(self))
        for text in prepared.notes:
            self.report({'WARNING'}, text)
        for _name, why in prepared.skipped:
            self.report({'WARNING'}, why)
        _clear_state()
        self.report({'INFO'}, level.report_line(applied, done["stats"], prepared, _limit(context, self.scope)))
        return {'FINISHED'} if applied["levelled"] or applied["unchanged"] else {'CANCELLED'}


class BFACW_OT_level_voice_read(Operator):
    """Read the sound for Level Voice a piece at a time (Esc stops), then open its dialog"""
    bl_idname = "bfacw.level_voice_read"
    bl_label = "Level Voice"
    bl_description = agent_line(__doc__)
    bl_options = {'INTERNAL'}

    scope: EnumProperty(  # type: ignore[valid-type]
        name="Range", items=list(SCOPES), default="SELECTED", options={'SKIP_SAVE'})

    _timer = None
    _steps = None

    def invoke(self, context: Any, _event: Any) -> set[str]:
        if _STATE["reading"]:
            self.report({'WARNING'}, "Level Voice is already reading a sound (Esc stops it)")
            return {'CANCELLED'}
        sounds = _sounds(context, self.scope)
        if not sounds or context.window is None:
            return {'CANCELLED'}
        _STATE["reading"] = True
        self._steps = _wand._warm_steps(_scene(context), sounds, True, _limit(context, self.scope))  # pylint: disable=protected-access
        wm = context.window_manager
        wm.progress_begin(0, 1000)
        self._timer = wm.event_timer_add(TICK, window=context.window)
        wm.modal_handler_add(self)
        _wand._status(context, "Level Voice: reading the sound (Esc stops)")  # pylint: disable=protected-access
        return {'RUNNING_MODAL'}

    def _end(self, context: Any) -> None:
        wm = context.window_manager
        if self._timer is not None:
            wm.event_timer_remove(self._timer)
            self._timer = None
        wm.progress_end()
        _wand._status(context, None)  # pylint: disable=protected-access
        self._steps = None
        _STATE["reading"] = False

    def modal(self, context: Any, event: Any) -> set[str]:
        if event.type == 'ESC':
            self._end(context)
            self.report({'INFO'}, "Level Voice stopped: nothing was changed")
            return {'CANCELLED'}
        if event.type != 'TIMER':
            return {'PASS_THROUGH'}
        started = time.monotonic()
        while time.monotonic() - started < SLICE_S:
            try:
                done, total, name, number, count = next(self._steps)
            except StopIteration:
                self._end(context)
                try:
                    bpy.ops.bfacw.level_voice('INVOKE_DEFAULT', scope=self.scope, read_done=True)
                except RuntimeError as ex:
                    self.report({'ERROR'}, "Level Voice could not open its dialog: {!s}".format(ex))
                    return {'CANCELLED'}
                return {'FINISHED'}
            share = min(1.0, done / total)
            context.window_manager.progress_update(int(1000 * share))
            _wand._status(context, "Level Voice: reading “{:s}” ({:d}/{:d}), {:d}% (Esc stops)".format(  # pylint: disable=protected-access
                name, number, count, int(100 * share)))
        return {'RUNNING_MODAL'}

    def cancel(self, context: Any) -> None:
        self._end(context)


class BFACW_OT_level_remove(Operator):
    """Take the volume curve Level Voice wrote off the selected sound strips and put their volume back (volume keys you made yourself stay)"""
    bl_idname = "bfacw.level_remove"
    bl_label = "Remove Levelling"
    bl_description = agent_line(
        "Take the volume curve Level Voice wrote off the selected sound strips (a selected movie brings its sound) and "
        "put their volume back as it was. Volume keys you made yourself stay. Greyed out when no selected strip has one.")
    bl_options = {'REGISTER', 'UNDO'}

    scope: EnumProperty(  # type: ignore[valid-type]
        name="Range", items=list(SCOPES), default="SELECTED", options={'SKIP_SAVE'},
        description="Which sound strips to take the levelling off (the dialog passes its own); with Scene Frame Range "
                    "the strips that play inside the range lose their whole curve")

    @classmethod
    def poll(cls, context: Any) -> bool:
        if not _seq.poll(cls, context):
            return False
        scene = _scene(context)
        # A poll cannot see the operator's scope: the dialog, while it is open, says which one it shows.
        shown = _STATE.get("dialog_scope")
        limit = None
        if shown == _scope.SCENE:          # only the strips that play inside the range count (#750)
            first, end, _preview = _scope.frame_range(scene)
            limit = (first, end)
        if level.has_levelling(scene, whole_edit=shown in ("EDIT", "SCENE"), limit=limit):
            return True
        cls.poll_message_set(NOTHING_TO_REMOVE)
        return False

    def execute(self, context: Any) -> set[str]:
        scene = _scene(context)
        sounds = _sounds(context, self.scope)
        done = [s.name for s in sounds if level.remove(scene, s)]
        _clear_state()
        if not done:
            self.report({'INFO'}, "None of these strips has Level Voice's keys on it")
            return {'CANCELLED'}
        whole = " the whole of" if self.scope == _scope.SCENE else ""        # the curve of a strip goes whole, not only inside the range
        self.report({'INFO'}, "Took the levelling off{:s} {:s}; the volume is back as it was".format(
            whole, "“{:s}”".format(done[0]) if len(done) == 1 else "{:d} sound strips".format(len(done))))
        return {'FINISHED'}


# -- registration ----------------------------------------------------------------------------------------

_CLASSES = (BFACW_OT_level_voice, BFACW_OT_level_voice_read, BFACW_OT_level_remove)
_DONE: list[type] = []


_HANDLERS = ("load_pre", "undo_post", "redo_post")


def _persistent(fn: Any) -> Any:
    try:
        return bpy.app.handlers.persistent(fn)
    except AttributeError:
        return fn


_clear_state = _persistent(_clear_state)
_forget_session = _persistent(level.forget_session)


def register() -> None:
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
        _DONE.append(cls)
    for name in _HANDLERS:
        handlers = getattr(bpy.app.handlers, name, None)
        if handlers is not None and _clear_state not in handlers:
            handlers.append(_clear_state)
    loads = getattr(bpy.app.handlers, "load_pre", None)
    if loads is not None and _forget_session not in loads:
        loads.append(_forget_session)


def unregister() -> None:
    loads = getattr(bpy.app.handlers, "load_pre", None)
    while loads is not None and _forget_session in loads:
        loads.remove(_forget_session)
    for name in _HANDLERS:
        handlers = getattr(bpy.app.handlers, name, None)
        while handlers is not None and _clear_state in handlers:
            handlers.remove(_clear_state)
    for cls in reversed(_DONE):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
    _DONE.clear()
    _clear_state()
