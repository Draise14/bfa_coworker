# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Reframe layouts in the Sequencer (#606): the operators, the sidebar / toolshelf box, the Strip-menu
entries and the agent's ``reframe_strips`` tool.

``bfacw.reframe_layout`` gives the selected picture strips one of the layouts of
``wand/reframe_layout.py`` (Centre Crop, Blur Fill, Follow Subject, three splits), replacing the earlier
layout; ``bfacw.reframe_swap`` exchanges a split's top and bottom framing; ``bfacw.reframe_reset``
puts a part back to its default crop.  The logic is ``wand/reframe_apply.py`` (bpy-free); this file
is its Blender backend (strip duplicates, the Reframe modifier, Follow Subject) and the UI.

A split is two ordinary strips of the same source: the strip itself (top) and a duplicate on the next
free channel (bottom, same timing, no audio), each with crop and transform.  Captions, their word
strips and the audio are never touched.  Remove Silences and Edit by Transcript cut every strip at a
level alike, so both parts are cut together (``wand/reframe_apply.find_partner`` pairs the pieces).
"""

from __future__ import annotations

__all__ = (
    "BFACW_MT_reframe_layout",
    "BFACW_OT_reframe_layout",
    "BFACW_OT_reframe_inside_key",
    "BFACW_OT_reframe_reset",
    "BFACW_OT_reframe_swap",
    "BlenderBackend",
    "register",
    "tool_reframe_strips",
    "unregister",
)

import os
import re
from typing import Any

import bpy  # pylint: disable=import-error
from bpy.props import EnumProperty, FloatProperty  # pylint: disable=import-error
from bpy.types import Menu, Operator, Panel  # pylint: disable=import-error

from . import reframe, reframe_subjects
from .strip_file import movie_filepath
from .shared import icon as safe_icon
from .wand import reframe_apply as ra
from .wand import panel_places as places
from .wand import reframe_entries as re_entries
from .wand import reframe_inside as ri
from .wand import reframe_layout as rl
from .wand import scene as _seq
from .wand import sequencer as _wand
from .wand.spec import agent_line, model_line

CATEGORY = places.SIDEBAR_CATEGORY
PANEL_LABEL = "Reframe"
PAN_LABEL = "Pan Zoom"                    # the panel of its own (#759)
SECTION_ICONS = {"One picture": "IMAGE_DATA", "Split in two": "SPLIT_HORIZONTAL"}
SWAP_ICON, RESET_ICON = "ARROW_LEFTRIGHT", "LOOP_BACK"
INSIDE_KEY = "coworker_inside"          # a part's Frame Inside keys the artist set: {frame - origin: [u, v, zoom]} (#625)
INSIDE_ICON, KEY_ICON = "VIEW_ZOOM", "KEY_HLT"
# Strip properties a duplicate takes over (it is a faithful copy: only crop and transform are the layout's).
_COPIED = ("blend_type", "blend_alpha", "color_multiply", "color_saturation", "mute", "use_flip_x", "use_flip_y",
           "alpha_mode", "multiply_alpha", "use_deinterlace", "use_float", "color_tag", "use_reverse_frames",
           "strobe", "stream_index", "use_proxy", "use_default_fade")
# Strip modifiers whose settings hold a curve (they can't be copied exactly at data level) and the
# compositor ones other than Reframe's own: a strip with one of these is refused, naming it.
_NOT_COPIABLE = {"CURVES": "Curves", "HUE_CORRECT": "Hue Correct", "COMPOSITOR": "Compositor"}


def _ours(mod: Any) -> bool:
    """Reframe's own compositor modifier (the layout's, never copied)."""
    return mod.type == 'COMPOSITOR' and reframe._is_ours(getattr(mod, "node_group", None))  # pylint: disable=protected-access


def _copy_struct(source: Any, target: Any, depth: int = 0) -> None:
    """Copy the plain settings of RNA struct *source* onto *target* (nested structs too, collections no)."""
    for prop in source.bl_rna.properties:
        name = prop.identifier
        if name == "rna_type" or depth > 3:
            continue
        try:
            if prop.type == 'COLLECTION':
                continue
            value = getattr(source, name)
            if prop.type == 'POINTER':
                if value is None or prop.is_readonly:
                    if value is not None:
                        _copy_struct(value, getattr(target, name), depth + 1)
                    continue
                setattr(target, name, value)
            elif not prop.is_readonly:
                setattr(target, name, value)
        except (AttributeError, TypeError, ValueError, RuntimeError):
            continue


def _copy_props(source: Any, target: Any) -> None:
    for name in _COPIED:
        try:
            setattr(target, name, getattr(source, name))
        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass
    try:
        target.colorspace_settings.name = source.colorspace_settings.name
    except (AttributeError, TypeError, ValueError, RuntimeError):
        pass
    try:                                  # proxy settings
        if source.proxy is not None and target.proxy is not None:
            _copy_struct(source.proxy, target.proxy)
    except (AttributeError, TypeError, RuntimeError):
        pass
    for mod in source.modifiers:          # the artist's own (colour grades): the same stack, in order
        if _ours(mod):
            continue
        try:
            new = target.modifiers.new(mod.name, mod.type)
            _copy_struct(mod, new)
        except (AttributeError, TypeError, ValueError, RuntimeError):
            continue


def _timing(twin: Any, strip: Any) -> None:
    """*twin* over exactly the frames of *strip*, the same part of the same media."""
    twin.content_start = strip.content_start
    left, right = int(strip.left_handle), int(strip.right_handle)
    if int(twin.right_handle) < right:
        twin.right_handle = right
    twin.left_handle = left
    twin.right_handle = right


def _connect(strips: Any, strip: Any, twin: Any) -> bool:
    """Connect the duplicate to the original the way Blender connects strips (``sequencer.connect``), so they
    move together; needs a Sequencer area, so False (nothing changed) where there is none."""
    wm = bpy.context.window_manager
    for window in wm.windows:
        for area in window.screen.areas:
            if area.type != 'SEQUENCE_EDITOR':
                continue
            region = next((r for r in area.regions if r.type == 'WINDOW'), None)
            if region is None:
                return False
            was = [(s.name, s.select) for s in strips]
            try:
                for s in strips:
                    s.select = s.name in (strip.name, twin.name)
                with bpy.context.temp_override(window=window, area=area, region=region):
                    bpy.ops.sequencer.connect()
                return True
            except (RuntimeError, TypeError, AttributeError):
                return False
            finally:
                found = {s.name: s for s in strips}
                for name, selected in was:
                    if name in found:
                        found[name].select = selected
    return False


class BlenderBackend(ra.Backend):
    """``reframe_apply.Backend`` on the real Sequencer."""

    def __init__(self, scene: Any = None) -> None:
        self.scene = scene
        self.removed_keys = 0              # framing keys a plain crop took with it (#745): the report says so

    def source_size(self, strip: Any) -> tuple[int, int]:
        try:
            return reframe.source_size(strip)
        except reframe.ReframeError as ex:
            raise ra.LayoutError(str(ex)) from None

    def canvas_size(self, scene: Any) -> tuple[int, int]:
        # Strip transform offsets are in whole-frame pixels whatever Resolution % says: a split's numbers use
        # the unscaled size (at 50 % the render is half size, the layout the same).
        return max(1, int(scene.render.resolution_x)), max(1, int(scene.render.resolution_y))

    def split_problem(self, strip: Any) -> str:
        for mod in strip.modifiers:
            if mod.type in _NOT_COPIABLE and not _ours(mod):
                return "has a {:s} modifier, which can't be copied exactly to the second part: remove it first".format(
                    _NOT_COPIABLE[mod.type])
        return ""

    def duplicate(self, strips: Any, strip: Any, name: str, channel: int) -> Any:
        source = strip.name
        start = int(round(float(strip.content_start)))
        try:
            if strip.type == "MOVIE":
                path = movie_filepath(strip)
                twin = strips.new_movie(name, bpy.path.abspath(path), channel, start)
            elif strip.type == "IMAGE":
                directory = strip.directory
                first = bpy.path.abspath(os.path.join(directory, strip.elements[0].filename))
                names = [e.filename for e in strip.elements]
                twin = strips.new_image(name, first, channel, start)
                for filename in names[1:]:
                    twin.elements.append(filename)
            elif strip.type == "SCENE":
                twin = strips.new_scene(name, strip.scene, channel, start)
            else:
                raise ra.LayoutError("'{:s}' can't be split".format(strip.name))
        except (RuntimeError, TypeError, ValueError) as ex:
            raise ra.LayoutError("Couldn't make the second part of '{:s}': {!s}".format(source, ex)) from None
        twin_name = twin.name
        strip = {s.name: s for s in strips}[source]          # looked up again after adding a strip
        twin = {s.name: s for s in strips}[twin_name]
        if strip.type == "MOVIE":
            try:
                twin.filepath = path                         # as the original has it: a relative path stays relative
            except (AttributeError, TypeError, ValueError, RuntimeError):
                pass
        elif strip.type == "IMAGE":
            try:
                twin.directory = directory
            except (AttributeError, TypeError, ValueError, RuntimeError):
                pass
        else:
            twin.scene_input = strip.scene_input
            twin.scene_camera = strip.scene_camera
        _timing(twin, strip)
        _copy_props(strip, twin)
        twin.channel = channel
        _connect(strips, strip, twin)
        return {s.name: s for s in strips}[twin_name]

    def remove(self, strips: Any, doomed: list) -> None:
        from .wand.prefetch import remove_strips
        remove_strips(strips, doomed)

    def shift_channels(self, strips: Any, first: int) -> None:
        names = [s.name for s in sorted((s for s in strips if s.channel >= first), key=lambda s: -s.channel)]
        for name in names:
            found = {s.name: s for s in strips}[name]
            try:
                found.channel = found.channel + 1
            except (RuntimeError, TypeError, ValueError) as ex:
                raise ra.LayoutError("Couldn't make room above '{:s}': {!s}".format(name, ex)) from None

    def align(self, strips: Any, top: Any, partner: Any) -> None:
        _timing(partner, top)

    def modifier_state(self, strip: Any) -> dict | None:
        mod = reframe.find_modifier(strip)
        if mod is None:
            if reframe.plain_marker(strip) is None:         # the plain Centre Crop (#632)
                return None
            keyed = self.scene is not None and reframe.plain_keyed(self.scene, strip)
            return {"blur": False, "keyed": keyed}
        keyed = self.scene is not None and reframe.fcurve_for(self.scene, mod, "Offset X") is not None
        return {"blur": bool(reframe.get_inputs(mod).get("Blur Fill")), "keyed": keyed}

    def clear_modifier(self, scene: Any, strip: Any) -> None:
        mod = reframe.find_modifier(strip)
        if mod is not None:
            reframe.clear_keys(scene, mod)
            strip.modifiers.remove(mod)
        if reframe.plain_marker(strip) is not None:
            self.removed_keys += reframe.clear_plain(scene, strip)

    def make_full(self, scene: Any, strip: Any, mode: str) -> None:
        try:
            reframe.reframe_strip(scene, strip, mode, reset=True)
        except reframe.ReframeError as ex:
            raise ra.LayoutError(str(ex)) from None

    def reset_full(self, scene: Any, strip: Any) -> None:
        reframe.apply_reframe(scene, strip, "RESET_FRAMING")

    def clear_keys(self, scene: Any, strip: Any) -> None:
        reframe_subjects.clear_strip_keys(scene, strip)
        try:
            del strip[INSIDE_KEY]
        except (KeyError, TypeError, AttributeError):
            pass

    # -- Frame Inside (#625) --

    @staticmethod
    def _origin(strip: Any) -> int:
        """Where the strip's content starts in time.  Blender moves a strip's F-curve keys with it, so the
        anchors are stored relative to this and move with the keys (Remove Silences, a drag in the timeline)."""
        for name in ("content_start", "frame_start"):
            try:
                return int(round(float(getattr(strip, name))))
            except (AttributeError, TypeError, ValueError):
                continue
        return 0

    def anchors(self, strip: Any) -> dict[int, tuple[float, float, float]]:
        """The anchors in scene frames (stored relative to the strip's start)."""
        try:
            raw = strip.get(INSIDE_KEY)
            origin = self._origin(strip)
            return {int(frame) + origin: (float(v[0]), float(v[1]), float(v[2])) for frame, v in raw.items()}
        except (AttributeError, TypeError, ValueError, IndexError, KeyError):
            return {}

    def has_keys(self, scene: Any, strip: Any) -> bool:
        prefixes = tuple(getattr(strip, group).path_from_id() + "." for group in ("transform", "crop"))
        return any(fc.data_path.startswith(prefixes) for bag in reframe._channelbags(scene)  # pylint: disable=protected-access
                   for fc in bag.fcurves)

    def key_part(self, scene: Any, strip: Any, anchors: dict[int, tuple[float, float, float]],
                 parts: list[tuple[int, Any]]) -> None:
        reframe_subjects.clear_strip_keys(scene, strip)
        for frame, part in parts:
            ra.set_part(strip, part)
            for group, prop in reframe_subjects._KEYED_PROPS:      # pylint: disable=protected-access
                getattr(strip, group).keyframe_insert(prop, frame=frame)
        prefixes = (strip.transform.path_from_id() + ".", strip.crop.path_from_id() + ".")
        for bag in reframe._channelbags(scene):                    # pylint: disable=protected-access
            for fc in bag.fcurves:
                if fc.data_path.startswith(prefixes):
                    for kp in fc.keyframe_points:
                        kp.interpolation = 'LINEAR'
        origin = self._origin(strip)
        strip[INSIDE_KEY] = {str(int(f) - origin): [float(a) for a in v] for f, v in anchors.items()}
        if parts:                                                  # the strip shows the framing of the current frame
            ra.set_part(strip, min(parts, key=lambda row: abs(row[0] - scene.frame_current))[1])

    def set_active(self, scene: Any, strip: Any) -> None:
        try:
            scene.sequence_editor.active_strip = strip
        except (AttributeError, TypeError, RuntimeError):
            pass

    def current_frame(self, scene: Any) -> int:
        return int(scene.frame_current)

    def start_tracking(self, scene: Any, strips: list) -> str:
        try:
            ready = reframe_subjects.consume_ready(scene, [s.name for s in strips])
            if ready:
                return ready
            split = [s for s in strips if (ra.tag_of(s) or {}).get("layout") == "track_all"]
            return reframe_subjects.start(scene, strips, "auto", "split" if split else "single")
        except reframe.ReframeError as ex:
            raise ra.LayoutError(str(ex)) from None
        except Exception as ex:  # pylint: disable=broad-exception-caught  # reframe_follow.Unavailable
            raise ra.LayoutError(str(ex)) from None


# -- shared by the operators and the tool -----------------------------------------------------

def _level_strips(scene: Any) -> Any:
    strips, _channels = _wand._level(scene.sequence_editor)  # pylint: disable=protected-access
    return strips


def _selected_names(scene: Any) -> list[str]:
    return [s.name for s in _level_strips(scene) if s.select and s.type in ra.PICTURE_TYPES]


def _active_layout(context: Any) -> str:
    """The layout of the active strip (its tag, or Make Vertical's modifier), else ``""``."""
    scene = _seq.sequencer_scene(context)
    ed = getattr(scene, "sequence_editor", None)
    active = getattr(ed, "active_strip", None) if ed is not None else None
    if active is None or active.type not in ra.PICTURE_TYPES:
        return ""
    try:
        return ra.current_layout(active, BlenderBackend(scene))
    except Exception:  # pylint: disable=broad-exception-caught
        return ""


def build(scene: Any, layout_id: str, names: list[str]) -> dict[str, Any]:
    """Give *names* the layout *layout_id* in *scene* (the operator's and the tool's code)."""
    backend = BlenderBackend(scene)
    try:
        out = ra.apply_layout(scene, _level_strips(scene), layout_id, names, backend)
        removed = getattr(backend, "removed_keys", 0)
        if removed and isinstance(out, dict) and out.get("message"):
            out["message"] += "; removed {:d} framing key{:s}".format(removed, "" if removed == 1 else "s")
        return out
    except (ra.LayoutError, reframe.ReframeError) as ex:
        return {"status": "error", "message": str(ex)}


def _report(op: Operator, out: dict[str, Any]) -> set[str]:
    if out["status"] == "ok":
        op.report({'INFO'}, out["message"])
        return {'FINISHED'}
    if out["status"] == "nothing":
        op.report({'WARNING'}, out["message"])
    else:
        op.report({'ERROR'}, out["message"])
    return {'FINISHED'} if out.get("partial") else {'CANCELLED'}     # part-way: keep the undo step


def _poll(cls: Any, context: Any) -> bool:
    return _seq.poll(cls, context)


# -- operators -------------------------------------------------------------------------------

_ITEMS = [(item.id, item.label, item.description, safe_icon(item.fallback), number)
          for number, item in enumerate(rl.LAYOUTS)]


class BFACW_OT_reframe_layout(Operator):
    """Give the selected strips a vertical layout: Centre Crop, Blur Fill, Follow Subject, or a split into two crops"""
    bl_idname = "bfacw.reframe_layout"
    bl_label = "Reframe Layout"
    bl_options = {'REGISTER', 'UNDO'}

    layout: EnumProperty(name="Layout", items=_ITEMS, default="full")  # type: ignore[valid-type]

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _poll(cls, context)

    @classmethod
    def description(cls, _context: Any, properties: Any) -> str:
        try:
            item = rl.layout(properties.layout)
        except (KeyError, AttributeError):
            return cls.__doc__ or ""
        if item.line:
            return model_line(item.text, item.line)
        return agent_line(item.text, item.needs)

    def execute(self, context: Any) -> set[str]:
        scene = _seq.sequencer_scene(context)
        out = build(scene, self.layout, _selected_names(scene))
        return _report(self, out)


class BFACW_OT_reframe_swap(Operator):
    """Swap the top and bottom of the selected split"""
    bl_idname = "bfacw.reframe_swap"
    bl_label = "Swap"
    bl_description = agent_line("Swap the top and bottom of a split: what the top part shows goes to the bottom "
                                "and the other way round.")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _poll(cls, context)

    def execute(self, context: Any) -> set[str]:
        scene = _seq.sequencer_scene(context)
        try:
            out = ra.swap_parts(scene, _level_strips(scene), _selected_names(scene), BlenderBackend(scene))
        except ra.LayoutError as ex:
            out = {"status": "error", "message": str(ex)}
        return _report(self, out)


class BFACW_OT_reframe_reset(Operator):
    """Put the selected strips back to their layout's default framing"""
    bl_idname = "bfacw.reframe_reset"
    bl_label = "Reset Framing"
    bl_description = agent_line("Put the selected strips back to their layout's default framing: a split part to "
                                "the centre of the picture, a Centre Crop strip centred with no keys.")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _poll(cls, context)

    def execute(self, context: Any) -> set[str]:
        scene = _seq.sequencer_scene(context)
        try:
            out = ra.reset_framing(scene, _level_strips(scene), _selected_names(scene), BlenderBackend(scene))
        except (ra.LayoutError, reframe.ReframeError) as ex:
            out = {"status": "error", "message": str(ex)}
        return _report(self, out)


class BFACW_OT_reframe_inside_key(Operator):
    """Key the framing inside the selected split parts at the current frame"""
    bl_idname = "bfacw.reframe_inside_key"
    bl_label = "Key Framing"
    bl_description = agent_line("Key the framing inside the selected split parts (pan and zoom) at the current "
                                "frame; keys at other frames then move it smoothly between them.")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _poll(cls, context)

    def execute(self, context: Any) -> set[str]:
        scene = _seq.sequencer_scene(context)
        out = ra.set_inside(scene, _level_strips(scene), _selected_names(scene), BlenderBackend(scene), key=True)
        return _report(self, out)


def _active_part(context: Any = None) -> tuple[Any, Any]:
    """``(scene, active split part)`` for the sliders, ``(scene, None)`` where there is none."""
    context = context or bpy.context
    scene = _seq.sequencer_scene(context)
    ed = getattr(scene, "sequence_editor", None)
    active = getattr(ed, "active_strip", None) if ed is not None else None
    if active is None or active.type not in ra.PICTURE_TYPES or not ra.is_split_part(active):
        return scene, None
    return scene, active


def _inside_get(name: str, default: float) -> Any:
    def get(_self: Any) -> float:
        scene, strip = _active_part()
        if strip is None:
            return default
        try:
            return float(ra.inside_of(scene, strip, BlenderBackend(scene))[name])
        except Exception:  # pylint: disable=broad-exception-caught
            return default
    return get


def _inside_set(name: str) -> Any:
    def set_(_self: Any, value: float) -> None:
        scene, strip = _active_part()
        if strip is not None:
            ra.set_inside(scene, _level_strips(scene), [strip.name], BlenderBackend(scene), **{name: float(value)})
    return set_


def _register_sliders() -> None:
    # On the Scene, not the WindowManager: the UI pushes an undo step for a button whose owner is an undoable ID
    # (a WindowManager's are left out), so one drag is one Ctrl+Z.
    wm = bpy.types.Scene
    wm.bfacw_inside_x = FloatProperty(
        name="X", description="Pan the picture inside this part sideways (0 centred, -1 far left, 1 far right)",
        min=-1.0, max=1.0, precision=2, subtype='FACTOR', get=_inside_get("x", 0.0), set=_inside_set("x"))
    wm.bfacw_inside_y = FloatProperty(
        name="Y", description="Pan the picture inside this part up or down (0 centred, -1 bottom, 1 top)",
        min=-1.0, max=1.0, precision=2, subtype='FACTOR', get=_inside_get("y", 0.0), set=_inside_set("y"))
    wm.bfacw_inside_zoom = FloatProperty(
        name="Zoom", description="Zoom the picture inside this part (1 just fills the part)",
        min=1.0, max=ri.MAX_ZOOM, soft_max=3.0, precision=2, get=_inside_get("zoom", 1.0), set=_inside_set("zoom"))


def _unregister_sliders() -> None:
    for name in ("bfacw_inside_x", "bfacw_inside_y", "bfacw_inside_zoom"):
        try:
            delattr(bpy.types.Scene, name)
        except AttributeError:
            pass


def _draw_inside(layout: Any, context: Any) -> None:
    """Frame Inside: X, Y and Zoom of the active split part, and Key."""
    scene, strip = _active_part(context)
    if strip is None:
        return
    row = layout.row(align=True)
    row.label(text="Frame Inside", icon=safe_icon(INSIDE_ICON))
    row.operator("bfacw.reframe_inside_key", text="", icon=safe_icon(KEY_ICON))
    wm = scene
    col = layout.column(align=True)
    col.prop(wm, "bfacw_inside_x", slider=True)
    col.prop(wm, "bfacw_inside_y", slider=True)
    col.prop(wm, "bfacw_inside_zoom", slider=True)


# -- placement -------------------------------------------------------------------------------

def _state(context: Any) -> tuple[str, str]:
    """What the buttons need to know: the active strip's layout (for *pressed*) and Follow Subject's progress text
    (``""`` when idle)."""
    try:
        running = reframe_subjects.progress() or ""
    except Exception:  # pylint: disable=broad-exception-caught
        running = ""
    return _active_layout(context), running


def draw_menu(layout: Any, context: Any, where: str) -> None:
    """Strip > Reframe (``"reframe"``) or Strip > Reframe Layout (``"layout"``), drawn from the one list of entries."""
    current, running = _state(context)
    re_entries.draw_menu(layout, where, current, running)


def _draw_buttons(layout: Any, context: Any) -> None:
    """The sidebar's box (Blender, Bforartists with its toolshelf tabs off): the same entries as the toolshelf, in titled
    groups."""
    current, running = _state(context)
    # Bforartists with its toolshelf tabs on draws the Video wand icons (previews) in the toolshelf: previews
    # drawn in the sidebar at the same time leave those blank (measured, #606).  So the sidebar box uses the
    # Blender fallback icons there, and its own PNGs where the toolshelf has none (Blender, tabs off).
    previews = not places.tabs_on(context.space_data)
    for title, groups in re_entries.SECTIONS:
        group = [row for row in re_entries.rows("panel", running, groups) if row is not re_entries.SEPARATOR]
        if not group:
            continue
        if title:
            layout.label(text=title, icon=safe_icon(SECTION_ICONS[title]))
        grid = layout.grid_flow(row_major=True, columns=2, even_columns=True, even_rows=True, align=True)
        grid.scale_y = 1.5 if len(group) > 1 else 1.2
        for entry in group:
            re_entries.draw_entry(grid, entry, current=current, running=running, previews=previews)
    _draw_inside(layout, context)


class BFACW_PT_reframe_sidebar(Panel):
    """The Reframe box in the Sequencer's and the Preview's sidebar (Tool tab): all buttons in Blender and in Bforartists with its
    toolshelf tabs off; with the tabs on only the Frame Inside sliders (the buttons are in the toolshelf)"""
    bl_label = PANEL_LABEL
    bl_idname = "BFACW_PT_reframe_sidebar"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "UI"
    bl_category = places.TOOL_CATEGORY               # Reframing is a tool: the sidebar's Tool tab (#742)
    bl_order = places.TOOL_ORDER["reframe"]

    @classmethod
    def poll(cls, context: Any) -> bool:
        space = context.space_data
        if not re_entries.shows_in(getattr(space, "view_type", "")):
            return False
        if not places.tabs_on(space):
            return True               # Blender, or Bforartists with its toolshelf tabs off: the buttons live here
        # Bforartists with its toolshelf tabs on: the buttons are in the toolshelf, only once.  The Frame Inside
        # sliders are not buttons and have no place there, so the box stays while a split part is active.
        return _active_part(context)[1] is not None

    def draw(self, context: Any) -> None:
        if places.tabs_on(context.space_data):
            _draw_inside(self.layout, context)
            return
        _draw_buttons(self.layout, context)


class BFACW_PT_reframe_toolshelf(Panel):
    """The Reframe buttons in Bforartists' toolshelf, tab Strip, drawn like the Video panel"""
    bl_label = PANEL_LABEL
    bl_idname = "BFACW_PT_reframe_toolshelf"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "TOOLS"
    bl_category = places.SHELF_CATEGORY
    bl_order = places.SHELF_ORDER["reframe"]
    bl_options = {"HIDE_BG"}

    @classmethod
    def poll(cls, context: Any) -> bool:
        space = context.space_data
        return places.tabs_on(space) and re_entries.shows_in(getattr(space, "view_type", ""))

    def draw(self, context: Any) -> None:
        current, running = _state(context)
        re_entries.draw_toolshelf(self.layout, context, current, None, running)


def _draw_pan_buttons(layout: Any, context: Any) -> None:
    """The sidebar's Pan and Zoom panel: the six buttons, two to a row (Left Right / Up Down / Zoom In Zoom Out)."""
    previews = not places.tabs_on(context.space_data)
    group = [row for row in re_entries.rows(re_entries.PAN_PANEL) if row is not re_entries.SEPARATOR]
    grid = layout.grid_flow(row_major=True, columns=2, even_columns=True, even_rows=True, align=True)
    grid.scale_y = 1.5
    for entry in group:
        re_entries.draw_entry(grid, entry, previews=previews)


class BFACW_PT_pan_zoom_sidebar(Panel):
    """Pan and Zoom in the Sequencer's and the Preview's sidebar, Tool tab (Blender; Bforartists with its toolshelf tabs off),
    above Reframe"""
    bl_label = PAN_LABEL
    bl_idname = "BFACW_PT_pan_zoom_sidebar"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "UI"
    bl_category = places.TOOL_CATEGORY
    bl_order = places.TOOL_ORDER["pan_zoom"]

    @classmethod
    def poll(cls, context: Any) -> bool:
        return places.sidebar_poll(context.space_data, re_entries.PREVIEW_VIEWS)

    def draw(self, context: Any) -> None:
        _draw_pan_buttons(self.layout, context)


class BFACW_PT_pan_zoom_toolshelf(Panel):
    """Pan and Zoom in Bforartists' toolshelf, tab Strip, right above Reframe: the same grid"""
    bl_label = PAN_LABEL
    bl_idname = "BFACW_PT_pan_zoom_toolshelf"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "TOOLS"
    bl_category = places.SHELF_CATEGORY
    bl_order = places.SHELF_ORDER["pan_zoom"]
    bl_options = {"HIDE_BG"}

    @classmethod
    def poll(cls, context: Any) -> bool:
        return places.shelf_poll(context.space_data, re_entries.PREVIEW_VIEWS)

    def draw(self, context: Any) -> None:
        re_entries.draw_toolshelf(self.layout, context, "", None, "", re_entries.PAN_PANEL)


# Zoom To: a parent panel and one sub-panel per zoom ("2x", "1.5x"), each with its five regions as standard toolshelf
# entries: the pattern of Bforartists' UV toolshelf panels (``bl_parent_id``, ``HIDE_BG``, ``draw_entries``).  The parent
# draws the dialog entry; the second sub-panel starts closed.

def _zoom_poll_sidebar(context: Any) -> bool:
    return places.sidebar_poll(context.space_data, re_entries.PREVIEW_VIEWS)


def _zoom_poll_shelf(context: Any) -> bool:
    return places.shelf_poll(context.space_data, re_entries.PREVIEW_VIEWS)


def _zoom_children(zoom_id: str) -> list:
    from . import reframe_zoom
    return reframe_zoom.region_buttons(zoom_id)


class BFACW_PT_zoom_to_sidebar(Panel):
    """Zoom To in the Sequencer's and the Preview's sidebar, Tool tab (Blender; Bforartists with its toolshelf tabs off): the
    dialog entry, then a sub-panel per zoom with its regions as buttons"""
    bl_label = "Zoom To"
    bl_idname = "BFACW_PT_zoom_to_sidebar"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "UI"
    bl_category = places.TOOL_CATEGORY
    bl_order = places.TOOL_ORDER["zoom_to"]
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context: Any) -> bool:
        return places.sidebar_poll(context.space_data, re_entries.PREVIEW_VIEWS)

    def draw(self, context: Any) -> None:
        from . import reframe_zoom
        reframe_zoom.draw_column(self.layout, [reframe_zoom.dialog_button()])


class BFACW_PT_zoom_to_2x_sidebar(Panel):
    bl_label = "2x"
    bl_idname = "BFACW_PT_zoom_to_2x_sidebar"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "UI"
    bl_category = places.TOOL_CATEGORY
    bl_parent_id = "BFACW_PT_zoom_to_sidebar"
    zoom = "2.0"

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _zoom_poll_sidebar(context)

    def draw(self, context: Any) -> None:
        from . import reframe_zoom
        reframe_zoom.draw_column(self.layout, _zoom_children(self.zoom))


class BFACW_PT_zoom_to_15x_sidebar(Panel):
    bl_label = "1.5x"
    bl_idname = "BFACW_PT_zoom_to_15x_sidebar"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "UI"
    bl_category = places.TOOL_CATEGORY
    bl_parent_id = "BFACW_PT_zoom_to_sidebar"
    bl_options = {"DEFAULT_CLOSED"}
    zoom = "1.5"

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _zoom_poll_sidebar(context)

    def draw(self, context: Any) -> None:
        from . import reframe_zoom
        reframe_zoom.draw_column(self.layout, _zoom_children(self.zoom))


class BFACW_PT_zoom_to_toolshelf(Panel):
    """Zoom To in Bforartists' toolshelf, tab Strip: a parent panel (the dialog entry) with a sub-panel per zoom"""
    bl_label = "Zoom To"
    bl_idname = "BFACW_PT_zoom_to_toolshelf"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "TOOLS"
    bl_category = places.SHELF_CATEGORY
    bl_order = places.SHELF_ORDER["zoom_to"]
    bl_options = {"HIDE_BG"}

    @classmethod
    def poll(cls, context: Any) -> bool:
        return places.shelf_poll(context.space_data, re_entries.PREVIEW_VIEWS)

    def draw(self, context: Any) -> None:
        from . import reframe_zoom
        reframe_zoom.draw_toolshelf_entries(self.layout, context, [reframe_zoom.dialog_button()])


class BFACW_PT_zoom_to_2x_toolshelf(Panel):
    bl_label = "2x"
    bl_idname = "BFACW_PT_zoom_to_2x_toolshelf"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "TOOLS"
    bl_category = places.SHELF_CATEGORY
    bl_parent_id = "BFACW_PT_zoom_to_toolshelf"
    bl_options = {"HIDE_BG"}
    zoom = "2.0"

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _zoom_poll_shelf(context)

    def draw(self, context: Any) -> None:
        from . import reframe_zoom
        reframe_zoom.draw_toolshelf_entries(self.layout, context, _zoom_children(self.zoom))


class BFACW_PT_zoom_to_15x_toolshelf(Panel):
    bl_label = "1.5x"
    bl_idname = "BFACW_PT_zoom_to_15x_toolshelf"
    bl_space_type = "SEQUENCE_EDITOR"
    bl_region_type = "TOOLS"
    bl_category = places.SHELF_CATEGORY
    bl_parent_id = "BFACW_PT_zoom_to_toolshelf"
    bl_options = {"HIDE_BG", "DEFAULT_CLOSED"}
    zoom = "1.5"

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _zoom_poll_shelf(context)

    def draw(self, context: Any) -> None:
        from . import reframe_zoom
        reframe_zoom.draw_toolshelf_entries(self.layout, context, _zoom_children(self.zoom))


class BFACW_MT_reframe_layout(Menu):
    """Strip > Reframe Layout: the split layouts and Swap, drawn from the one list of entries (#742)"""
    bl_idname = "BFACW_MT_reframe_layout"
    bl_label = "Reframe Layout"

    def draw(self, context: Any) -> None:
        draw_menu(self.layout, context, "layout")


# -- the agent's tool ------------------------------------------------------------------------

_ALIASES = {"half": "split_half", "half_and_half": "split_half", "split": "split_half", "top": "split_top",
            "top_bias": "split_top", "bottom": "split_bottom", "bottom_bias": "split_bottom", "crop": "full",
            "centre": "full", "center": "full", "full_frame": "full", "blur": "full_blur", "blur_fill": "full_blur",
            "tracked": "full_tracked", "track": "full_tracked", "full_frame_blur_fill": "full_blur",
            "full_frame_tracked": "full_tracked", "follow_subject": "full_tracked", "follow": "full_tracked"}


def layout_id(text: Any) -> str:
    """``"Split, Half and Half"``, ``"split-top"``, ``"blur"``... -> a layout id, or ``""``."""
    key = re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")
    key = _ALIASES.get(key, key)
    for item in rl.LAYOUTS:
        if key in (item.id, re.sub(r"[^a-z0-9]+", "_", item.label.lower()).strip("_")):
            return item.id
    return ""


def tool_reframe_strips(layout: Any = "", strips: Any = None, swap: bool = False, pan_x: Any = None,
                        pan_y: Any = None, zoom: Any = None, key: bool = False, zoom_to: Any = "",
                        punch_in: bool = False) -> dict[str, Any]:
    """``reframe_strips`` (MCP): the operators' work without a UI, one undo step.  *layout* ``""`` with
    *swap* only swaps; both builds the layout, then swaps; neither answers each strip's current layout.
    *pan_x*, *pan_y*, *zoom* (Frame Inside, #625) set the picture's framing inside each split part named, after
    the layout and the swap; *key* keys it at the current frame.  *zoom_to* (#542) is a region: after those
    steps each strip is zoomed into it (with *zoom* as the factor, 2 when not given): with *key* it is keyed at the current
    frame, else it sets an unkeyed strip and a keyed one is refused (#769); it cannot be combined with *pan_x* or *pan_y*.
    *punch_in* (removed) is ignored with a note."""
    wanted = layout_id(layout) if str(layout or "").strip() else ""
    if str(layout or "").strip() and not wanted:
        return {"status": "error", "message": "Unknown layout '{!s}'. Use one of: {:s}.".format(
            layout, ", ".join(rl.buildable()))}
    from . import reframe_zoom
    region = reframe_zoom.region_id(zoom_to)
    if str(zoom_to or "").strip() and not region:
        return {"status": "error", "message": "Unknown zoom_to '{!s}'. Use one of: centre, top_left, top_right, "
                                              "bottom_left, bottom_right.".format(zoom_to)}
    zoom_factor = 2.0
    if region and zoom is not None:
        try:
            zoom_factor = float(zoom)
        except (TypeError, ValueError):
            zoom_factor = 0.0
        if not 1.0 < zoom_factor <= 4.0:
            return {"status": "error", "message": "With zoom_to, zoom is the factor: more than 1 and up to 4 "
                                                  "(1.5 and 2 are the presets; 2 when not given)."}
    scene = _wand._tool_scene()  # pylint: disable=protected-access
    if scene is None or scene.sequence_editor is None:
        return {"status": "error", "message": "The Sequencer's scene has no strips"}
    if isinstance(strips, str):
        strips = [strips] if strips else []
    names = [str(n) for n in strips or ()] or _selected_names(scene)
    if not names:
        return {"status": "nothing", "message": "No strips named and none selected: name the movie, image or scene "
                                                 "strips (strips=[...])", "scene": scene.name}
    inside = {k: float(v) for k, v in (("x", pan_x), ("y", pan_y), ("zoom", zoom)) if v is not None}
    if region and (pan_x is not None or pan_y is not None):
        return {"status": "error", "message": "zoom_to zooms into a region and cannot be combined with pan_x or pan_y "
                                              "(those frame the picture inside a split's part). Use one or the other."}
    if region:
        inside = {}
    ignored = "punch_in is ignored: call zoom_to with key=true at two frames (set the frame first)." if punch_in else ""
    if not wanted and not swap and not inside and not key and not region:   # read mode: what layout the strips are in
        found = ra.layouts_of(scene, _level_strips(scene), names, BlenderBackend(scene))
        text = ", ".join("{:s}: {:s}".format(n, row["layout"] or "none") for n, row in found.items())
        text = text or "No movie, image or scene strip among them"
        return {"status": "ok", "message": text + (". " + ignored if ignored else ""), "layouts": found, "scene": scene.name}
    out: dict[str, Any] = {"status": "ok", "message": "", "changed": []}
    if wanted:
        out = build(scene, wanted, names)
    if swap and out["status"] == "ok":
        try:
            swapped = ra.swap_parts(scene, _level_strips(scene), names, BlenderBackend(scene))
        except ra.LayoutError as ex:
            swapped = {"status": "error", "message": str(ex)}
        out["swapped"] = swapped.get("changed", [])
        out["message"] = (out["message"] + ". " if out["message"] else "") + swapped["message"]
        if swapped["status"] != "ok" and not wanted:
            out["status"] = swapped["status"]
    elif swap:
        out["swapped"] = []
    if (inside or (key and not region)) and out["status"] == "ok":
        framed = ra.set_inside(scene, _level_strips(scene), names, BlenderBackend(scene), key=bool(key), **inside)
        out["framed"] = framed.get("changed", [])
        out["message"] = (out["message"] + ". " if out["message"] else "") + framed["message"]
        if framed["status"] != "ok" and not wanted and not swap:
            out["status"] = framed["status"]
        if framed.get("skipped"):
            out["skipped"] = list(out.get("skipped", [])) + framed["skipped"]
    if region and out["status"] == "ok":
        by_name = {s.name: s for s in _level_strips(scene)}
        zoomed = reframe_zoom.zoom_strips(scene, [by_name[n] for n in names if n in by_name], region, zoom_factor,
                                          bool(key) or reframe.auto_keying(scene), tool=True)
        out["zoomed"] = zoomed["done"]
        if zoomed["skipped"]:
            out["skipped"] = list(out.get("skipped") or []) + zoomed["skipped"]
        out["message"] = (out["message"] + ". " if out.get("message") else "") + zoomed["message"]
        if zoomed["done"]:
            out["changed"] = sorted(set(out.get("changed") or []) | set(zoomed["done"]))
        elif not wanted and not swap:
            out["status"] = "nothing"
    if out["status"] == "ok" and (out.get("changed") or out.get("swapped") or out.get("framed")):
        _wand._push_undo("Reframe")  # pylint: disable=protected-access
    if ignored:
        out["message"] = (out["message"] + ". " if out.get("message") else "") + ignored
    out["scene"] = scene.name
    return out


# -- registration ----------------------------------------------------------------------------

_CLASSES = (BFACW_OT_reframe_layout, BFACW_OT_reframe_swap, BFACW_OT_reframe_reset, BFACW_OT_reframe_inside_key,
            BFACW_MT_reframe_layout,
            BFACW_PT_pan_zoom_sidebar, BFACW_PT_reframe_sidebar, BFACW_PT_zoom_to_sidebar, BFACW_PT_zoom_to_2x_sidebar,
            BFACW_PT_zoom_to_15x_sidebar)
_TOOLSHELF = (BFACW_PT_pan_zoom_toolshelf, BFACW_PT_reframe_toolshelf, BFACW_PT_zoom_to_toolshelf, BFACW_PT_zoom_to_2x_toolshelf,
              BFACW_PT_zoom_to_15x_toolshelf)       # Bforartists only: Blender refuses a TOOLS category
_DONE: list[type] = []


def register() -> None:
    _register_sliders()
    classes = list(_CLASSES)
    if _wand._has_toolshelf_tabs():                       # pylint: disable=protected-access
        classes += _TOOLSHELF
    for cls in classes:
        bpy.utils.register_class(cls)
        _DONE.append(cls)


def unregister() -> None:
    for cls in reversed(_DONE):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
    _DONE.clear()
    _unregister_sliders()
