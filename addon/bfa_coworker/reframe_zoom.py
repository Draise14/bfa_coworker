# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Zoom To (#542): zoom the selected shots into a region -- the centre or a corner -- with a quick preset, and
optionally key it as a punch-in over the shot (ease in, hold, ease out) for tutorials.

It reuses Reframe's own framing (#632): a strip's *crop and transform*, made by :func:`reframe_plain.plain_part`, so
the shot stays covered with no black areas whatever the zoom and corner.  Offset X / Y are the modifier's units:
-1 is the picture's left (bottom) edge, 1 its right (top) edge.  A corner is the offsets (-1 or 1, -1 or 1); the
zoom is 1.5 or 2 over what just covers the frame.

* **Static**: the framing is set on the strip (``reframe.build_plain``); Reframe's Pan and Zoom buttons go on from
  it.
* **Punch In**: over the strip's range, keys on ``transform.scale_x / scale_y / offset_x / offset_y`` at the
  strip's first frame (the plain Centre Crop framing), after the ease-in (the zoomed framing), before the
  ease-out (the same) and at its last frame (the plain framing).  Every key is the framing's own numbers and the
  picture is covered at each: a pan range grows in step with the scale, so a straight blend between two covered
  framings stays covered.  The crop is zero while keyed (a crop that fits the zoomed key would cut into the picture
  at the ends).  The strip carries ``coworker_punch_in`` so Reframe's nudges leave it alone and Reset Framing takes
  every key and the tag away.

On a part of a split (#741) the same preset is applied inside that part, in Frame Inside's terms (static only: no Punch In).

Reframe's Follow Subject keys the same strip (its pan); a strip that is followed is not zoomed (Reset Framing
first), and one that is zoomed is not followed.
"""

from __future__ import annotations

__all__ = (
    "BFACW_MT_reframe_zoom_to",
    "BFACW_OT_reframe_zoom_to",
    "REGIONS",
    "ZOOMS",
    "buttons",
    "dialog_button",
    "draw_column",
    "draw_toolshelf_entries",
    "region_buttons",
    "zoom_label",
    "preset_rows",
    "punch_frames",
    "redo_punch",
    "region_id",
    "register",
    "unregister",
    "zoom_offsets",
    "zoom_strips",
    "zoom_to",
)

from typing import Any, Iterable

import bpy  # pylint: disable=import-error
from bpy.props import BoolProperty, EnumProperty, FloatProperty  # pylint: disable=import-error
from bpy.types import Menu, Operator  # pylint: disable=import-error

from . import reframe_plain as rp
from .shared import icon
from .wand import reframe_apply as _layouts
from .wand import scene as _seq
from .wand.spec import agent_line

# (id, label, tooltip, icon): the corners share an icon with the edge they touch (Blender has no corner icon);
# the label says which.
REGIONS = (
    ("CENTER", "Centre", "Zoom into the middle of the shot", 'ANCHOR_CENTER'),
    ("TOP_LEFT", "Top Left", "Zoom into the top left corner of the shot", 'ANCHOR_TOP'),
    ("TOP_RIGHT", "Top Right", "Zoom into the top right corner of the shot", 'ANCHOR_TOP'),
    ("BOTTOM_LEFT", "Bottom Left", "Zoom into the bottom left corner of the shot", 'ANCHOR_BOTTOM'),
    ("BOTTOM_RIGHT", "Bottom Right", "Zoom into the bottom right corner of the shot", 'ANCHOR_BOTTOM'),
)
ZOOMS = (
    ("2.0", "2x", "Twice as close as the frame just covering the shot", 'ZOOM_IN'),
    ("1.5", "1.5x", "One and a half times as close as the frame just covering the shot", 'ZOOM_IN'),
)
# The picture fraction the frame is pushed to, in the modifier's units: -1 left / bottom edge, 1 right / top edge.
_OFFSETS = {"CENTER": (0.0, 0.0), "TOP_LEFT": (-1.0, 1.0), "TOP_RIGHT": (1.0, 1.0),
            "BOTTOM_LEFT": (-1.0, -1.0), "BOTTOM_RIGHT": (1.0, -1.0)}
DEFAULT_EASE_S = 0.5
MIN_PUNCH_FRAMES = 6            # a shot shorter than this cannot ease in and out
_KEYED = ("scale_x", "scale_y", "offset_x", "offset_y")


def region_id(text: Any) -> str:
    """The id of a region as an agent or a dialog writes it (``top left``, ``Top-Left``, ``TOP_LEFT``, ``center``), or ``""``."""
    word = str(text or "").strip().upper().replace("-", "_").replace(" ", "_").replace("CENTRE", "CENTER")
    return word if word in _OFFSETS else ""


def zoom_offsets(region: str) -> tuple[float, float]:
    """Offset X, Offset Y (the modifier's units) of *region*."""
    return _OFFSETS[region]


def punch_frames(left: int, right: int, fps: float, ease_s: float = DEFAULT_EASE_S) -> list[int] | None:
    """The four key frames of a punch-in over the shot ``left..right`` (``right`` exclusive): the first frame, the end
    of the ease-in, the start of the ease-out and the last frame; ``None`` when the shot is too short to ease in and out.
    The ease is *ease_s* seconds, at most a third of the shot."""
    first, last = int(left), int(right) - 1
    if last - first + 1 < MIN_PUNCH_FRAMES:
        return None
    ease = max(1, min(int(round(float(ease_s) * float(fps))), (last - first) // 3))
    return [first, first + ease, last - ease, last]


def _error(message: str) -> Exception:
    from .reframe import ReframeError
    return ReframeError(message)


def _plain_ready(scene: Any, strip: Any) -> None:
    """Give *strip* the plain Centre Crop framing Zoom To works on, or say why it cannot."""
    from . import reframe
    if strip.type not in reframe.STRIP_TYPES:
        raise _error("'{:s}' is not a movie, image or scene strip.".format(strip.name))
    if reframe.find_modifier(strip) is not None and not reframe.to_plain(scene, strip):
        raise _error("'{:s}' has Blur Fill or keys on its Reframe modifier: Zoom To works on Centre Crop "
                     "(Reset Framing first).".format(strip.name))
    if reframe.plain_marker(strip) is None:
        reframe.reframe_strip(scene, strip, "CROP")
    if reframe.plain_keyed(scene, strip) and strip.get(rp.PUNCH) is None:
        raise _error("'{:s}' has framing keys (Follow Subject, Auto Keying): Reset Framing first, then zoom."
                     .format(strip.name))


def _zoom_part(scene: Any, strip: Any, region: str, zoom: float, punch_in: bool) -> str:
    """Zoom To inside *strip*, a part of a split (#741): the region at *zoom* in Frame Inside's terms (the same units as the
    preset's offsets), the part's own framing and keys replaced; the other part is untouched."""
    from .wand import reframe_inside as ri
    if punch_in:
        raise _error("'{:s}' is part of a split: Punch In is not available inside a part. Zoom To without it, or key Frame "
                     "Inside at two frames.".format(strip.name))
    if zoom > ri.MAX_ZOOM:
        raise _error("Inside a part of a split the zoom goes up to {:g}.".format(ri.MAX_ZOOM))
    from . import reframe_layouts
    ox, oy = _OFFSETS[region]
    out = _layouts.zoom_inside(scene, [strip], [strip.name], reframe_layouts.BlenderBackend(scene), ox, oy, zoom)
    if out["status"] != "ok":
        reason = out["skipped"][0]["reason"] if out.get("skipped") else out["message"]
        raise _error("'{:s}' {:s}".format(strip.name, reason))
    return "zoomed"


def zoom_to(scene: Any, strip: Any, region: str, zoom: float = 2.0, punch_in: bool = False,
            ease_s: float = DEFAULT_EASE_S) -> str:
    """Zoom *strip* into *region* by *zoom* (1.5 or 2).  Static: the framing of the strip.  *punch_in*: keyed over the
    strip's range, easing in and out (:func:`punch_frames`).  Returns ``"zoomed"`` or ``"punched"``.  Raises
    ``reframe.ReframeError`` when it cannot."""
    from . import reframe
    if region not in _OFFSETS:
        raise _error("Unknown region {!r}: use one of {:s}.".format(region, ", ".join(_OFFSETS)))
    zoom = float(zoom)
    if not 1.0 < zoom <= 10.0:
        raise _error("The zoom is more than 1 and up to 10 (1.5 and 2 are the presets).")
    if _layouts.is_split_part(strip):
        return _zoom_part(scene, strip, region, zoom, punch_in)
    frames = None
    if punch_in:
        fps = float(scene.render.fps) / (float(scene.render.fps_base) or 1.0)
        frames = punch_frames(int(strip.left_handle), int(strip.right_handle), fps, ease_s)
        if frames is None:
            raise _error("'{:s}' is too short to punch in ({:d} frames): zoom it without Punch In.".format(
                strip.name, MIN_PUNCH_FRAMES - 1))
    _plain_ready(scene, strip)
    tag = strip.get(rp.PUNCH)
    if tag is not None and tag.get("base") is not None:
        base_f = dict(zip(("Offset X", "Offset Y", "Zoom"), (float(v) for v in tag["base"])))   # the framing it had
    else:
        base_f = reframe.plain_framing_of(scene, strip)
    reframe.clear_framing_keys(scene, strip, all_keys=True)
    ox, oy = _OFFSETS[region]
    if frames is None:
        reframe.build_plain(scene, strip, {"Offset X": ox, "Offset Y": oy, "Zoom": zoom})
        return "zoomed"
    sw, sh = reframe.source_size(strip)
    fw, fh = reframe.frame_size(scene)
    base = rp.plain_part(sw, sh, fw, fh, base_f["Offset X"], base_f["Offset Y"], base_f["Zoom"])
    near = rp.plain_part(sw, sh, fw, fh, ox, oy, zoom)
    _layouts.set_part(strip, base._replace(crop=(0, 0, 0, 0)))       # no crop while keyed: it would fit one key only
    t = strip.transform
    for frame, part in zip(frames, (base, near, near, base)):
        t.scale_x = t.scale_y = part.scale
        t.offset_x, t.offset_y = part.offset
        for prop in _KEYED:
            t.keyframe_insert(prop, frame=frame)
    reframe.ease_framing_keys(scene, strip)
    t.scale_x = t.scale_y = base.scale
    t.offset_x, t.offset_y = base.offset
    reframe.set_plain_marker(scene, strip)
    strip[rp.PUNCH] = {"region": region, "zoom": zoom, "ease": float(ease_s),
                       "base": [base_f["Offset X"], base_f["Offset Y"], base_f["Zoom"]]}
    return "punched"


def redo_punch(scene: Any, strip: Any) -> str:
    """Key a punch-in strip again from its tag (the frame size changed, as in Make Vertical's second run): the same region,
    zoom and ease, from and back to the framing it had."""
    tag = strip.get(rp.PUNCH)
    return zoom_to(scene, strip, str(tag.get("region", "CENTER")), float(tag.get("zoom", 2.0)), True,
                   float(tag.get("ease", DEFAULT_EASE_S)))


def zoom_strips(scene: Any, strips: Iterable[Any], region: str, zoom: float = 2.0, punch_in: bool = False,
                ease_s: float = DEFAULT_EASE_S) -> dict[str, Any]:
    """:func:`zoom_to` for each of *strips*: ``{"done": [names], "skipped": [{strip, reason}], "message": text}``."""
    from .reframe import ReframeError
    done, skipped, parts = [], [], []
    for strip in strips:
        try:
            zoom_to(scene, strip, region, zoom, punch_in, ease_s)
            done.append(strip.name)
            if _layouts.is_split_part(strip):
                parts.append(_layouts.part_label(strip))
        except ReframeError as ex:
            skipped.append({"strip": strip.name, "reason": str(ex)})
    label = next((r[1] for r in REGIONS if r[0] == region), region)
    message = ""
    if done:
        message = "Zoomed {:d} strip{:s} to {:s} at {:g}x{:s}".format(
            len(done), "" if len(done) == 1 else "s", label, float(zoom), " as a punch-in (eases in, holds, eases out)" if punch_in else "")
        if parts:
            message += " (inside the " + ", ".join(parts) + ")"
    if skipped:
        message += ("; " if message else "") + "left alone: " + "; ".join(s["reason"] for s in skipped[:3])
    return {"done": done, "skipped": skipped, "message": message or "Nothing to zoom"}


# -- the operator and its menu -----------------------------------------------------------------

def _items(rows: Iterable[tuple]) -> list[tuple]:
    return [(ident, label, tip, icon(name), number) for number, (ident, label, tip, name) in enumerate(rows)]


class BFACW_OT_reframe_zoom_to(Operator):
    """Zoom the selected shots into a region (the centre or a corner) at 1.5x or 2x, the picture still covering the frame; optionally keyed as a punch-in that eases in, holds and eases out"""
    bl_idname = "bfacw.reframe_zoom_to"
    bl_label = "Zoom To"
    bl_description = agent_line(__doc__)
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def description(cls, _context: Any, properties: Any) -> str:
        """The tooltip names the region and the zoom of the button (#742): "Zoom to the top left corner of the picture, 2x"."""
        if getattr(properties, "dialog", False):
            return agent_line("Zoom To with its options: the region, the zoom, and a punch-in that eases in and out")
        region = next((r for r in REGIONS if r[0] == getattr(properties, "region", "")), None)
        zoom = next((z for z in ZOOMS if z[0] == getattr(properties, "zoom", "")), None)
        if region is None or zoom is None:
            return cls.__doc__ or ""
        where = "the centre" if region[0] == "CENTER" else "the {:s} corner".format(region[1].lower())
        return agent_line("Zoom to {:s} of the picture, {:s}".format(where, zoom[1]))

    region: EnumProperty(name="Region", items=_items(REGIONS), default="CENTER")  # type: ignore[valid-type]
    zoom: EnumProperty(name="Zoom", items=_items(ZOOMS), default="2.0")  # type: ignore[valid-type]
    punch_in: BoolProperty(  # type: ignore[valid-type]
        name="Punch In", default=False,
        description="Key the zoom over the shot: it eases in, holds, and eases out to the framing it had")
    ease: FloatProperty(  # type: ignore[valid-type]
        name="Ease", default=DEFAULT_EASE_S, min=0.1, max=5.0, unit='TIME_ABSOLUTE',
        description="Seconds the zoom takes to ease in and again to ease out (at most a third of the shot each)")
    dialog: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore[valid-type]

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _seq.poll(cls, context)

    def invoke(self, context: Any, _event: Any) -> set[str]:
        if self.dialog:
            return context.window_manager.invoke_props_dialog(self, width=340, confirm_text="Zoom To")
        return self.execute(context)

    def draw(self, _context: Any) -> None:
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        box = layout.box()
        box.label(text="Where: the part of the shot to zoom into", icon=icon('ANCHOR_CENTER'))
        box.prop(self, "region", text="")
        box.prop(self, "zoom", expand=True)
        box = layout.box()
        box.label(text="Punch In: key it over the shot", icon=icon('KEYFRAME_HLT'))
        box.prop(self, "punch_in")
        row = box.row()
        row.active = self.punch_in
        row.prop(self, "ease")

    def execute(self, context: Any) -> set[str]:
        from . import reframe
        scene = reframe.sequencer_scene(context)
        editor = scene.sequence_editor
        strips = [s for s in editor.strips_all if s.select and s.type in reframe.STRIP_TYPES]
        if not strips:
            self.report({'WARNING'}, "Select movie, image or scene strips to zoom.")
            return {'CANCELLED'}
        active = getattr(getattr(editor, "active_strip", None), "name", None)
        names, _refused = _layouts.pick_parts(editor.strips_all, [s.name for s in strips], active)   # one part of a split (#741)
        strips = [s for s in strips if s.name in names]
        out = zoom_strips(scene, strips, self.region, float(self.zoom), self.punch_in, self.ease)
        self.report({'INFO'} if out["done"] else {'WARNING'}, out["message"])
        return {'FINISHED'} if out["done"] else {'CANCELLED'}


DIALOG_LABEL, DIALOG_ICON = "Zoom To...", "KEYFRAME_HLT"
# The regions in the order of the frame (top row, middle, bottom row), the same in the submenu and the panels; each has
# its own full-colour icon (Coworker's, ``_misc/build_reframe_icons.py``), so the narrow, icons-only toolshelf can be read.
PANEL_ORDER = ("TOP_LEFT", "TOP_RIGHT", "CENTER", "BOTTOM_LEFT", "BOTTOM_RIGHT")
REGION_ICONS = {"TOP_LEFT": "reframe_zoom_top_left", "TOP_RIGHT": "reframe_zoom_top_right",
                "CENTER": "reframe_zoom_center", "BOTTOM_LEFT": "reframe_zoom_bottom_left",
                "BOTTOM_RIGHT": "reframe_zoom_bottom_right"}


def _region(region_id: str) -> tuple:
    return next(r for r in REGIONS if r[0] == region_id)


def preset_rows() -> list[tuple | None]:
    """The presets of Zoom To, once, for the submenu (#742): ``(label, region, zoom, Blender icon, Coworker icon)`` per
    preset in the frame's order, ``None`` between the zoom blocks, and the dialog (``region`` and ``zoom`` ``""``) last."""
    out: list[tuple | None] = []
    for z_id, z_label, _tip, _icon in ZOOMS:
        for r_id in PANEL_ORDER:
            _r, r_label, _t, r_icon = _region(r_id)
            out.append(("{:s} {:s}".format(r_label, z_label), r_id, z_id, r_icon, REGION_ICONS[r_id]))
        out.append(None)
    out.append((DIALOG_LABEL, "", "", DIALOG_ICON, ""))
    return out


class ZoomButton:
    """One preset as an entry for Bforartists' ``draw_entries`` (icon only when the toolshelf is narrow) and for a plain
    layout: its own colour icon (Coworker's PNG, else the Blender fallback)."""

    __slots__ = ("label", "region", "zoom", "icon", "png", "poll")

    def __init__(self, label: str, region: str, zoom: str, icon_name: str, png: str = ""):
        self.label, self.region, self.zoom, self.icon, self.png, self.poll = label, region, zoom, icon_name, png, True

    def draw(self, layout: Any, *, as_icon: bool) -> None:
        from .wand import icons as wand_icons
        value = wand_icons.icon_id(self.png) if self.png else 0
        text = "" if as_icon else self.label
        if value:
            op = layout.operator("bfacw.reframe_zoom_to", text=text, icon_value=value)
        else:
            op = layout.operator("bfacw.reframe_zoom_to", text=text, icon=icon(self.icon))
        if self.region:
            op.region, op.zoom, op.punch_in = self.region, self.zoom, False
        else:
            op.dialog = True


def buttons() -> list[ZoomButton | None]:
    """The presets as buttons for the submenu, ``None`` between the zoom blocks."""
    return [None if row is None else ZoomButton(*row) for row in preset_rows()]


def zoom_label(zoom_id: str) -> str:
    """The title of a zoom's sub-panel: "2x", "1.5x"."""
    return next(z[1] for z in ZOOMS if z[0] == zoom_id)


def region_buttons(zoom_id: str) -> list[ZoomButton]:
    """One sub-panel's entries: the five regions of a zoom, in the frame's order, as standard responsive toolshelf entries."""
    return [ZoomButton(_region(r)[1], r, zoom_id, _region(r)[3], REGION_ICONS[r]) for r in PANEL_ORDER]


def dialog_button() -> ZoomButton:
    return ZoomButton(DIALOG_LABEL, "", "", DIALOG_ICON)


def draw_toolshelf_entries(layout: Any, context: Any, entries: list, tools: Any = None) -> None:
    """Bforartists' own grid for *entries*: icons in 1 to 3 columns when narrow, full-width buttons with names at four (the
    pattern of its UV toolshelf panels); a plain column where the helper is not there."""
    if tools is None:
        try:
            from bl_ui import space_toolsystem_common as tools  # pylint: disable=import-error
        except ImportError:
            tools = None
    draw = getattr(tools, "draw_entries", None)
    if draw is not None:
        try:
            draw(layout, context, entries)
            return
        except Exception:  # pylint: disable=broad-exception-caught
            pass
    draw_column(layout, entries)


def draw_column(layout: Any, entries: list) -> None:
    """*entries* as full-width buttons with names (the sidebar, and the fallback)."""
    col = layout.column(align=True)
    col.scale_y = 1.4
    for entry in entries:
        entry.draw(col, as_icon=False)


class BFACW_MT_reframe_zoom_to(Menu):
    bl_idname = "BFACW_MT_reframe_zoom_to"
    bl_label = "Zoom To"

    def draw(self, _context: Any) -> None:
        layout = self.layout
        for button in buttons():
            if button is None:
                layout.separator()
                continue
            layout.operator_context = 'INVOKE_DEFAULT' if not button.region else 'EXEC_DEFAULT'
            button.draw(layout, as_icon=False)


_CLASSES = (BFACW_OT_reframe_zoom_to, BFACW_MT_reframe_zoom_to)
_DONE: list[type] = []


def register() -> None:
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
        _DONE.append(cls)


def unregister() -> None:
    for cls in reversed(_DONE):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
    _DONE.clear()
