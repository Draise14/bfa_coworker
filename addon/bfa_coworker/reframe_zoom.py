# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Zoom To (#542): zoom the selected shots into a region -- the centre or a corner -- with a quick preset.

It reuses Reframe's own framing (#632): a strip's *crop and transform*, made by :func:`reframe_plain.plain_part`, so
the shot stays covered with no black areas whatever the zoom and corner.  Offset X / Y are the modifier's units:
-1 is the picture's left (bottom) edge, 1 its right (top) edge.  A corner is the offsets (-1 or 1, -1 or 1); the
zoom is 1.5 or 2 over what just covers the frame.

It sets the framing by the same keys rule as Reframe's Pan and Zoom buttons (:mod:`wand.reframe_rule`, #769):

* Auto Keying on: the preset's framing is keyed at the current frame (all four channels), so a punch-in is Zoom To at one
  frame and Zoom To again at another.  The keys are straight lines, which keep the picture covering the frame between them.
* Auto Keying off: a strip with no keys is set; a keyed one is refused (a preset is an absolute framing: it would not stay
  the preset between keys), and the message says to turn Auto Keying on or Reset Framing.

On a part of a split (#741) the same preset is applied inside that part, in Frame Inside's terms, with anchors for the keys.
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
    "region_id",
    "register",
    "unregister",
    "zoom_offsets",
    "zoom_strips",
    "zoom_to",
)

from typing import Any, Iterable

import bpy  # pylint: disable=import-error
from bpy.props import BoolProperty, EnumProperty  # pylint: disable=import-error
from bpy.types import Menu, Operator  # pylint: disable=import-error

from .shared import icon
from .wand import reframe_apply as _layouts
from .wand import reframe_rule as rr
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


def region_id(text: Any) -> str:
    """The id of a region as an agent or a dialog writes it (``top left``, ``Top-Left``, ``TOP_LEFT``, ``center``), or ``""``."""
    word = str(text or "").strip().upper().replace("-", "_").replace(" ", "_").replace("CENTRE", "CENTER")
    return word if word in _OFFSETS else ""


def zoom_offsets(region: str) -> tuple[float, float]:
    """Offset X, Offset Y (the modifier's units) of *region*."""
    return _OFFSETS[region]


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


def _zoom_part(scene: Any, strip: Any, region: str, zoom: float, auto_key: bool, keyed_at: list[int],
               notes: list[str]) -> str:
    """Zoom To inside *strip*, a part of a split (#741): the region at *zoom* in Frame Inside's terms (the same units as the
    preset's offsets), by the keys rule of Pan and Zoom; the other part is untouched."""
    from .wand import reframe_inside as ri
    if zoom > ri.MAX_ZOOM:
        raise _error("Inside a part of a split the zoom goes up to {:g}.".format(ri.MAX_ZOOM))
    from . import reframe_layouts
    ox, oy = _OFFSETS[region]
    out = _layouts.zoom_inside(scene, [strip], [strip.name], reframe_layouts.BlenderBackend(scene), ox, oy, zoom, auto_key)
    if out["status"] != "ok":
        reason = out["skipped"][0]["reason"] if out.get("skipped") else out["message"]
        raise _error("'{:s}' {:s}".format(strip.name, reason))
    if out.get("keyed"):
        keyed_at.append(int(scene.frame_current))
    return "zoomed"


def zoom_to(scene: Any, strip: Any, region: str, zoom: float = 2.0, auto_key: bool = False,
            keyed_at: list[int] | None = None, notes: list[str] | None = None) -> str:
    """Zoom *strip* into *region* by *zoom* (1.5 or 2), by the keys rule of Pan and Zoom (see the module): *auto_key* is Auto
    Keying.  *keyed_at* gets the frame when a key was written, *notes* the sentences the report line adds.  Returns
    ``"zoomed"``.  Raises ``reframe.ReframeError`` when it cannot."""
    from . import reframe
    keyed_at = [] if keyed_at is None else keyed_at
    notes = [] if notes is None else notes
    if region not in _OFFSETS:
        raise _error("Unknown region {!r}: use one of {:s}.".format(region, ", ".join(_OFFSETS)))
    zoom = float(zoom)
    if not 1.0 < zoom <= 10.0:
        raise _error("The zoom is more than 1 and up to 10 (1.5 and 2 are the presets).")
    if _layouts.is_split_part(strip):
        return _zoom_part(scene, strip, region, zoom, auto_key, keyed_at, notes)
    _plain_ready(scene, strip)
    ox, oy = _OFFSETS[region]
    return reframe.zoom_plain(scene, strip, {"Offset X": ox, "Offset Y": oy, "Zoom": zoom}, auto_key, keyed_at, notes)


def zoom_strips(scene: Any, strips: Iterable[Any], region: str, zoom: float = 2.0, auto_key: bool = False,
                tool: bool = False) -> dict[str, Any]:
    """:func:`zoom_to` for each of *strips*: ``{"done": [names], "skipped": [{strip, reason}], "message": text}``.  *tool*: the
    refusal of a keyed framing names the chat tool's ``key=true`` instead of Auto Keying."""
    from .reframe import ReframeError
    done, skipped, parts, keyed, notes = [], [], [], [], []
    for strip in strips:
        try:
            zoom_to(scene, strip, region, zoom, auto_key, keyed, notes)
            done.append(strip.name)
            if _layouts.is_split_part(strip):
                parts.append(_layouts.part_label(strip))
        except ReframeError as ex:
            reason = str(ex)
            if tool:
                reason = reason.replace("turn Auto Keying on", "call zoom_to with key=true")
            skipped.append({"strip": strip.name, "reason": reason})
    label = next((r[1] for r in REGIONS if r[0] == region), region)
    message = ""
    if done:
        message = "Zoomed {:d} strip{:s} to {:s} at {:g}x".format(len(done), "" if len(done) == 1 else "s", label, float(zoom))
        if parts:
            message += " (inside the " + ", ".join(parts) + ")"
        if keyed:
            message += ", keyed at frame {:d}".format(keyed[-1]) if len(set(keyed)) == 1 else ", keyed"
        for note in dict.fromkeys(notes):
            message += "; " + note
    if skipped:
        message += ("; " if message else "") + "left alone: " + "; ".join(s["reason"] for s in skipped[:3])
    return {"done": done, "skipped": skipped, "message": message or "Nothing to zoom"}


# -- the operator and its menu -----------------------------------------------------------------

def _items(rows: Iterable[tuple]) -> list[tuple]:
    return [(ident, label, tip, icon(name), number) for number, (ident, label, tip, name) in enumerate(rows)]


class BFACW_OT_reframe_zoom_to(Operator):
    """Zoom the selected shots into a region (the centre or a corner) at 1.5x or 2x, the picture still covering the frame"""
    bl_idname = "bfacw.reframe_zoom_to"
    bl_label = "Zoom To"
    bl_description = agent_line(__doc__)
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def description(cls, _context: Any, properties: Any) -> str:
        """The tooltip names the region and the zoom of the button (#742): "Zoom to the top left corner of the picture, 2x"."""
        if getattr(properties, "dialog", False):
            return agent_line("Zoom To a region and zoom you choose. " + rr.ZOOM_TO_NOTE)
        region = next((r for r in REGIONS if r[0] == getattr(properties, "region", "")), None)
        zoom = next((z for z in ZOOMS if z[0] == getattr(properties, "zoom", "")), None)
        if region is None or zoom is None:
            return cls.__doc__ or ""
        where = "the centre" if region[0] == "CENTER" else "the {:s} corner".format(region[1].lower())
        return agent_line("Zoom to {:s} of the picture, {:s}. {:s}".format(where, zoom[1], rr.ZOOM_TO_NOTE))

    region: EnumProperty(name="Region", items=_items(REGIONS), default="CENTER")  # type: ignore[valid-type]
    zoom: EnumProperty(name="Zoom", items=_items(ZOOMS), default="2.0")  # type: ignore[valid-type]
    dialog: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore[valid-type]
    punch_in: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})  # type: ignore[valid-type]  # removed (#769), ignored: old scripts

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
        out = zoom_strips(scene, strips, self.region, float(self.zoom), reframe.auto_keying(scene))
        self.report({'INFO'} if out["done"] else {'WARNING'}, out["message"])
        return {'FINISHED'} if out["done"] else {'CANCELLED'}


DIALOG_LABEL, DIALOG_ICON = "Zoom To...", "ZOOM_IN"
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
            op.region, op.zoom = self.region, self.zoom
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
