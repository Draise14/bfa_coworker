# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Make Vertical (9:16) and Reframe in the Sequencer (Video 3, #333).

*Make Vertical* sets the output to 9:16 -- in a copy of the scene by default, so the
16:9 edit stays -- and frames every visible movie, image and scene strip: Centre Crop
with the strip's own crop and transform (no compositor, so preview playback keeps its
speed, #632), or *Blur Fill* (the whole shot over a blurred, dimmed copy of itself)
with a **Reframe** compositor modifier, which Blur Fill needs.  The framing stays
editable: for Blur Fill it is the modifier's inputs (Properties editor > Strip
Modifiers tab, or Strip > Reframe), for Centre Crop the strip's Transform and Crop
(or Strip > Reframe), one value set per shot.  Scenes made before #632 have a modifier
on every strip: both forms are read, and a Centre Crop modifier that is not keyed is
turned into the plain crop the next time Make Vertical runs.
Coworker captions in the edit are laid out again for the new frame (#497,
``captions_ops.relayout_captions``); text strips get no Reframe modifier.

The node group ``Coworker Reframe v1`` is built once and shared; each modifier keeps
its own values (``mod.properties.inputs.<socket identifier>.value``).  Blender 5.2.4
crashes when a ``mod.properties.inputs`` handle is kept across an interface change,
so: the interface is finished before any modifier uses the group, it is never changed
afterwards (a new layout gets a new name: ``... v2``), and ``mod.properties.inputs``
is fetched again on every access, never stored.

The maths live in :mod:`reframe_math` (bpy-free, tested); Follow subject's request
in :mod:`reframe_follow`.
"""

from __future__ import annotations

__all__ = (
    "GROUP_NAME",
    "STRIP_TYPES",
    "clear_framing_keys",
    "release_punch",
    "zoom_plain",
    "set_plain_marker",
    "source_size",
    "frame_size",
    "reframe_strip",
    "build_plain",
    "to_plain",
    "plain_framing_of",
    "plain_keyed",
    "framing_keyed",
    "auto_keying",
    "plain_marker",
    "ReframeError",
    "ensure_group",
    "find_modifier",
    "get_inputs",
    "copy_scene",
    "make_vertical",
    "register",
    "set_inputs",
    "unregister",
)

import os
from typing import Any, Iterable

import bpy  # pylint: disable=import-error
from bpy.props import BoolProperty, EnumProperty, FloatProperty  # pylint: disable=import-error
from bpy.types import Menu, Operator  # pylint: disable=import-error

from . import follow_motion as fmo
from . import helper_llm
from . import reframe_follow
from . import reframe_math as rm
from . import reframe_plain as rp
from .shared import icon
from .strip_file import movie_filepath
from .wand import reframe_apply as _layouts
from .wand import reframe_inside as _ri
from .wand import reframe_layout as _rl
from .wand import reframe_rule as rr
from .wand import scene as _seq
from .wand.spec import agent_line, model_line

GROUP_NAME = "Coworker Reframe v1"
GROUP_TAG = "coworker_reframe"          # custom property on the group: its layout version
GROUP_VERSION = 1
MOD_NAME = "Reframe"
VERTICAL_TAG = "coworker_vertical_of"   # on a vertical copy: the scene it was made from
STRIP_TYPES = {"MOVIE", "IMAGE", "SCENE"}
# Blur Fill blurs a quarter-size copy (much less work for the same look), then scales it back up.
BLUR_DOWNSCALE = 0.25

# Drop-down entries: (id, label, tooltip, Blender icon).  Every entry has an icon (wand rules, #610).
RESOLUTIONS = (
    ("1080x1920", "1080 x 1920 (Full HD)", "9:16 at 1080 x 1920, the usual size for short-form video",
     'SEQ_PREVIEW'),
    ("720x1280", "720 x 1280 (HD)", "9:16 at 720 x 1280: smaller files, faster renders", 'SEQ_PREVIEW'),
    ("2160x3840", "2160 x 3840 (4K)", "9:16 at 2160 x 3840", 'SEQ_PREVIEW'),
)
MODES = (
    ("CROP", "Centre Crop", "Fill the 9:16 frame with the middle of each shot, with the strip's own crop and transform (pan it afterwards with Strip > Reframe)",
     'FULLSCREEN_ENTER'),
    ("BLUR_FILL", "Blur Fill", "Show each whole shot over a blurred, dimmed copy of itself", 'MATFLUID'),
)


def _enum_items(entries: Iterable[tuple]) -> list[tuple]:
    """Drop-down items ``(id, label, tooltip, icon, number)`` from ``(id, label, tooltip, icon name)`` rows."""
    return [(ident, label, tip, icon(name), number) for number, (ident, label, tip, name) in enumerate(entries)]

# The group's inputs: (name, socket type, default, min, max, description, in the Frame panel).
INPUTS = (
    ("Offset X", "NodeSocketFloat", 0.0, -1.0, 1.0,
     "Pan the frame across the picture: -1 shows its left edge, 1 its right edge, 0 is centred. "
     "Inside -1..1 the picture always covers the frame", False),
    ("Offset Y", "NodeSocketFloat", 0.0, -1.0, 1.0,
     "Pan the frame up and down: -1 shows the picture's bottom edge, 1 its top edge "
     "(no room to pan until you zoom in, for a 16:9 shot)", False),
    ("Zoom", "NodeSocketFloat", 1.0, 0.1, 10.0,
     "1 = the picture just covers the frame (Blur Fill: the whole picture just fits); higher zooms in", False),
    ("Blur Fill", "NodeSocketBool", False, None, None,
     "Show the whole picture over a blurred, dimmed copy of itself instead of cropping it", False),
    ("Blur Amount", "NodeSocketFloat", 40.0, 0.0, 400.0,
     "How soft the Blur Fill background is, in pixels of the picture", False),
    ("Background Dim", "NodeSocketFloat", 0.3, 0.0, 1.0,
     "How much darker the Blur Fill background is than the shot (0 = as bright, 1 = black)", False),
    ("Frame Width", "NodeSocketFloat", 0.5625, 0.001, 1000.0,
     "The output frame's width relative to this strip's picture (set by Make Vertical: 1080 / 1920 for a "
     "Full HD shot on a 9:16 frame). Make Vertical again after changing the resolution", True),
    ("Frame Height", "NodeSocketFloat", 1.7778, 0.001, 1000.0,
     "The output frame's height relative to this strip's picture (set by Make Vertical)", True),
)


class ReframeError(Exception):
    """A clear, user-facing reason Make Vertical / Reframe can't run."""


# -- The node group -------------------------------------------------------------------

def _input_ids(ng: Any) -> dict[str, str]:
    return {item.name: item.identifier for item in ng.interface.items_tree
            if item.item_type == 'SOCKET' and item.in_out == 'INPUT'}


def _is_ours(ng: Any) -> bool:
    try:
        return ng is not None and int(ng.get(GROUP_TAG, 0)) == GROUP_VERSION
    except (TypeError, ValueError):
        return False


def _build_interface(ng: Any) -> None:
    it = ng.interface
    it.new_socket("Image", in_out='INPUT', socket_type='NodeSocketColor')
    panel = None
    for name, kind, default, lo, hi, desc, in_panel in INPUTS:
        parent = None
        if in_panel:
            if panel is None:
                panel = it.new_panel("Frame (set by Make Vertical)", default_closed=True)
            parent = panel
        sock = it.new_socket(name, in_out='INPUT', socket_type=kind, parent=parent) if parent is not None \
            else it.new_socket(name, in_out='INPUT', socket_type=kind)
        sock.description = desc
        sock.default_value = default
        if lo is not None:
            sock.min_value, sock.max_value = lo, hi
        if name == "Background Dim":
            try:
                sock.subtype = 'FACTOR'
            except (AttributeError, TypeError):
                pass
    it.new_socket("Image", in_out='OUTPUT', socket_type='NodeSocketColor')


def _socket(sockets: Any, name: str, kind: str | None = None) -> Any:
    for s in sockets:
        if s.name == name and (kind is None or s.type == kind) and getattr(s, "enabled", True):
            return s
    raise KeyError(name)


def _build_nodes(ng: Any) -> None:
    """Offset / zoom / Blur Fill, everything derived from the inputs (see reframe_math)."""
    nodes, links = ng.nodes, ng.links
    gi = nodes.new("NodeGroupInput")
    go = nodes.new("NodeGroupOutput")
    gi.location, go.location = (-1400, 0), (900, 0)
    g = {s.name: s for s in gi.outputs if s.name}
    x = [-1100]

    def node(kind: str, **inputs: Any) -> Any:
        n = nodes.new(kind)
        n.location = (x[0], 0)
        x[0] += 180
        for key, value in inputs.items():
            sock = n.inputs[key]
            if hasattr(value, "is_output"):
                links.new(value, sock)
            else:
                sock.default_value = value
        return n

    def math(op: str, a: Any, b: Any = 0.0) -> Any:
        n = nodes.new("ShaderNodeMath")
        n.operation = op
        n.location = (x[0], -300)
        x[0] += 90
        for sock, value in zip(n.inputs, (a, b)):
            if hasattr(value, "is_output"):
                links.new(value, sock)
            else:
                sock.default_value = value
        return n.outputs[0]

    info = node("ShaderNodeSeparateXYZ")
    image_info = node("CompositorNodeImageInfo", Image=g["Image"])
    links.new(image_info.outputs["Dimensions"], info.inputs[0])
    width, height = info.outputs["X"], info.outputs["Y"]
    fw, fh = g["Frame Width"], g["Frame Height"]
    cover = math('MAXIMUM', fw, fh)
    fit = math('MINIMUM', fw, fh)
    crop_scale = math('MULTIPLY', cover, rm.BLEED)
    # base = crop_scale + BlurFill * (fit - crop_scale)
    base = math('ADD', crop_scale, math('MULTIPLY', g["Blur Fill"], math('SUBTRACT', fit, crop_scale)))
    scale = math('MULTIPLY', base, g["Zoom"])
    # Pan range in the picture's pixels: |scale - frame| * size / 2, one pixel short so the picture's
    # soft last row never shows at -1 / 1; the picture moves against the offset.
    def pan(frame: Any, size: Any) -> Any:
        half = math('MULTIPLY', math('MULTIPLY', math('ABSOLUTE', math('SUBTRACT', scale, frame)), size), 0.5)
        return math('MAXIMUM', math('SUBTRACT', half, 1.0), 0.0)
    range_x, range_y = pan(fw, width), pan(fh, height)
    clamp_x = node("ShaderNodeClamp", Value=g["Offset X"], Min=-1.0, Max=1.0)
    clamp_y = node("ShaderNodeClamp", Value=g["Offset Y"], Min=-1.0, Max=1.0)
    fg = node("CompositorNodeTransform", Image=g["Image"],
              X=math('MULTIPLY', math('MULTIPLY', clamp_x.outputs[0], range_x), -1.0),
              Y=math('MULTIPLY', math('MULTIPLY', clamp_y.outputs[0], range_y), -1.0), Scale=scale)
    # Blur Fill background: quarter size, blurred, back up to cover (a little past the edges), dimmed.
    down = node("CompositorNodeScale", Image=g["Image"], X=BLUR_DOWNSCALE, Y=BLUR_DOWNSCALE)
    blur_px = math('MULTIPLY', g["Blur Amount"], BLUR_DOWNSCALE)
    size = node("ShaderNodeCombineXYZ", X=blur_px, Y=blur_px)
    blur = node("CompositorNodeBlur", Image=down.outputs[0])
    links.new(size.outputs[0], blur.inputs["Size"])
    up = node("CompositorNodeTransform", Image=blur.outputs[0],
              Scale=math('MULTIPLY', cover, rm.BACKGROUND_OVERSCAN / BLUR_DOWNSCALE))
    dim = nodes.new("ShaderNodeMix")
    dim.data_type = 'RGBA'
    dim.location = (x[0], 300)
    x[0] += 180
    links.new(g["Background Dim"], _socket(dim.inputs, "Factor", 'VALUE'))
    links.new(up.outputs[0], _socket(dim.inputs, "A", 'RGBA'))
    _socket(dim.inputs, "B", 'RGBA').default_value = (0.0, 0.0, 0.0, 1.0)
    over = node("CompositorNodeAlphaOver", Background=_socket(dim.outputs, "Result", 'RGBA'),
                Foreground=fg.outputs[0])
    switch = node("CompositorNodeSwitch", Switch=g["Blur Fill"], Off=fg.outputs[0], On=over.outputs[0])
    links.new(switch.outputs[0], go.inputs[0])


def ensure_group() -> Any:
    """The shared Reframe group, built once (interface first, then nodes)."""
    ng = bpy.data.node_groups.get(GROUP_NAME)
    if ng is not None and _is_ours(ng) and ng.bl_idname == "CompositorNodeTree":
        return ng
    for ng in bpy.data.node_groups:         # renamed, or the name was taken by another group
        if ng.bl_idname == "CompositorNodeTree" and _is_ours(ng) and ng.library is None:
            return ng
    ng = bpy.data.node_groups.new(GROUP_NAME, "CompositorNodeTree")
    _build_interface(ng)
    _build_nodes(ng)
    ng[GROUP_TAG] = GROUP_VERSION
    ng.use_fake_user = False
    return ng


# -- Per-modifier values (fetch mod.properties.inputs every time) ------------------------

def find_modifier(strip: Any) -> Any:
    for mod in getattr(strip, "modifiers", ()):
        if mod.type == 'COMPOSITOR' and _is_ours(getattr(mod, "node_group", None)):
            return mod
    return None


def get_inputs(mod: Any) -> dict[str, Any]:
    out = {}
    for name, ident in _input_ids(mod.node_group).items():
        if name == "Image":
            continue
        item = getattr(mod.properties.inputs, ident, None)
        if item is not None:
            out[name] = item.value
    return out


def set_inputs(mod: Any, values: dict[str, Any]) -> None:
    ids = _input_ids(mod.node_group)
    for name, value in values.items():
        item = getattr(mod.properties.inputs, ids[name])
        item.value = bool(value) if name == "Blur Fill" else float(value)


def _data_path(mod: Any, name: str) -> str:
    item = getattr(mod.properties.inputs, _input_ids(mod.node_group)[name])
    return item.path_from_id("value")


def _channelbags(scene: Any) -> list[Any]:
    ad = getattr(scene, "animation_data", None)
    act = ad.action if ad else None
    if act is None:
        return []
    bags = []
    for layer in getattr(act, "layers", ()):
        for st in layer.strips:
            bags.extend(getattr(st, "channelbags", ()))
    return bags


def clear_keys(scene: Any, mod: Any, names: Iterable[str] | None = None) -> int:
    """Remove the keyframes of *mod*'s inputs (all, or *names*); returns how many curves went."""
    paths = {_data_path(mod, n) for n in (names or [n for n in _input_ids(mod.node_group) if n != "Image"])}
    gone = 0
    for bag in _channelbags(scene):
        for fc in list(bag.fcurves):
            if fc.data_path in paths:
                bag.fcurves.remove(fc)
                gone += 1
    return gone


def fcurve_for(scene: Any, mod: Any, name: str) -> Any:
    path = _data_path(mod, name)
    for bag in _channelbags(scene):
        for fc in bag.fcurves:
            if fc.data_path == path:
                return fc
    return None


# -- Strips and sizes ----------------------------------------------------------------------

def sequencer_scene(context: Any) -> Any:
    """The scene the Sequencer shows (``wand.scene``, #504), else the context scene (tools, timers)."""
    return _seq.sequencer_scene(context) or getattr(context, "scene", None)


def source_size(strip: Any) -> tuple[int, int]:
    """The strip's picture size in pixels (what the modifier receives)."""
    if strip.type in {"MOVIE", "IMAGE"}:
        elems = getattr(strip, "elements", None)
        if elems and elems[0].orig_width and elems[0].orig_height:
            return int(elems[0].orig_width), int(elems[0].orig_height)
        if strip.type == "IMAGE" and elems:
            path = bpy.path.abspath(os.path.join(strip.directory, elems[0].filename))
            img = bpy.data.images.load(path, check_existing=True)
            try:
                if img.size[0] and img.size[1]:
                    return int(img.size[0]), int(img.size[1])
            finally:
                if img.users == 0:
                    bpy.data.images.remove(img)
        if strip.type == "MOVIE":
            clip = bpy.data.movieclips.load(bpy.path.abspath(movie_filepath(strip)))
            try:
                if clip.size[0] and clip.size[1]:
                    return int(clip.size[0]), int(clip.size[1])
            finally:
                bpy.data.movieclips.remove(clip)
    elif strip.type == "SCENE" and strip.scene is not None:
        r = strip.scene.render
        pct = r.resolution_percentage / 100.0
        return max(1, int(round(r.resolution_x * pct))), max(1, int(round(r.resolution_y * pct)))
    raise ReframeError("Can't tell the picture size of '{:s}'.".format(strip.name))


def canvas_size(scene: Any) -> tuple[int, int]:
    r = scene.render
    pct = r.resolution_percentage / 100.0
    return max(1, int(round(r.resolution_x * pct))), max(1, int(round(r.resolution_y * pct)))


def _visible(ed: Any, strip: Any) -> bool:
    if strip.mute or strip.type not in STRIP_TYPES:
        return False
    try:
        if strip in ed.strips.values() and ed.channels[strip.channel].mute:
            return False
    except (IndexError, KeyError, AttributeError):
        pass
    return True


def target_strips(ed: Any, names: Iterable[str] | None = None) -> tuple[list[Any], list[str]]:
    """The strips to reframe and the names asked for that aren't reframable."""
    if names:
        wanted, missing = [], []
        for n in names:
            s = ed.strips_all.get(n)
            if s is None or s.type not in STRIP_TYPES:
                missing.append(n)
            else:
                wanted.append(s)
        return wanted, missing
    return [s for s in ed.strips_all if _visible(ed, s)], []


def _reset_transform(strip: Any) -> None:
    t = strip.transform
    t.offset_x = t.offset_y = 0.0
    t.scale_x = t.scale_y = 1.0
    t.rotation = 0.0
    try:
        t.origin = (0.5, 0.5)
    except (AttributeError, TypeError):
        pass


# -- Centre Crop without the modifier (#632) -------------------------------------------------

def frame_size(scene: Any) -> tuple[int, int]:
    """The frame in whole-frame pixels, whatever Resolution % says (what strip transforms are in)."""
    return max(1, int(scene.render.resolution_x)), max(1, int(scene.render.resolution_y))


def plain_marker(strip: Any) -> Any:
    """The strip's plain-crop marker (``{"w", "h"}``: the frame it was made for), or ``None``."""
    try:
        raw = strip.get(rp.MARKER)
    except (AttributeError, TypeError):
        return None
    return raw if raw is not None and hasattr(raw, "get") else None


def _offset_path(strip: Any) -> str:
    return strip.transform.path_from_id("offset_x")


def plain_keyed(scene: Any, strip: Any) -> bool:
    """True when the strip's pan is keyed (Follow Subject)."""
    path = _offset_path(strip)
    return any(fc.data_path == path for bag in _channelbags(scene) for fc in bag.fcurves)


def _clear_plain_keys(scene: Any, strip: Any, all_keys: bool = False) -> int:
    """The strip's framing keys: its pan (Follow Subject), and, with *all_keys*, its offset_y and scale keys too: a zoom the
    artist keyed by hand on a plain strip stays otherwise (#542)."""
    names = ("offset_x", "offset_y", "scale_x", "scale_y") if all_keys else ("offset_x",)
    paths = {strip.transform.path_from_id(p) for p in names}
    gone = 0
    for bag in _channelbags(scene):
        for fc in list(bag.fcurves):
            if fc.data_path in paths:
                bag.fcurves.remove(fc)
                gone += 1
    return gone


def clear_framing_keys(scene: Any, strip: Any, all_keys: bool = False) -> int:
    """Take the keys of the strip's framing off it, and the old Zoom To punch-in marker; the numbers stay as they are.  The pan
    keys always; the zoom and vertical keys with *all_keys*."""
    gone = _clear_plain_keys(scene, strip, all_keys)
    _forget_punch(strip)
    return gone


def _forget_punch(strip: Any) -> None:
    try:
        del strip[rp.PUNCH]
    except (KeyError, TypeError, AttributeError):
        pass


def release_punch(scene: Any, strip: Any, notes: list[str] | None = None) -> bool:
    """A strip that Zoom To keyed in an earlier version carries a punch-in marker (#769).  Its keys are ordinary framing keys
    from now on: the marker goes, the four curves share their frames, and a key that is eased becomes LINEAR so the picture
    covers the frame between keys (*notes* says so).  False when the strip has no marker.  Called on the first touch of a
    framing tool; a strip nobody touches plays as it did."""
    if strip.get(rp.PUNCH) is None:
        return False
    if framing_keyed(scene, strip) and plain_marker(strip) is not None:
        _check_unlocked(scene, strip)
        before = _interpolations(scene, strip)
        _forget_punch(strip)
        _share_frames(scene, strip)
        _straight(scene, strip, before, notes)
    else:
        _forget_punch(strip)
    return True


def clear_plain(scene: Any, strip: Any) -> int:
    """Take the plain crop off *strip*: keys (every framing key: the pan, and the vertical offset and scale that Pan and Zoom
    keyed with Auto Keying, #745), marker, crop and transform back to neutral.  How many keys went."""
    gone = framing_key_count(scene, strip)
    clear_framing_keys(scene, strip, all_keys=True)
    try:
        del strip[rp.MARKER]
    except (KeyError, TypeError, AttributeError):
        pass
    _reset_transform(strip)
    c = strip.crop
    c.min_x = c.max_x = c.min_y = c.max_y = 0
    return gone


def plain_framing_of(scene: Any, strip: Any) -> dict[str, float]:
    """Offset X / Y and Zoom of a plain-crop strip, read from its crop and transform (so a picture
    dragged by hand is read as it is now), in the frame the strip was made for."""
    sw, sh = source_size(strip)
    fw, fh = rp.marker_canvas(plain_marker(strip), frame_size(scene))
    t = strip.transform
    return rp.plain_framing(sw, sh, fw, fh, float(t.scale_x), (float(t.offset_x), float(t.offset_y)))


def _apply_part(strip: Any, part: Any) -> None:
    _layouts.set_part(strip, part)


def set_plain_marker(scene: Any, strip: Any) -> None:
    """Say which frame size the strip's numbers are for (public name of :func:`_set_marker`: Zoom To uses it)."""
    _set_marker(scene, strip)


def _set_marker(scene: Any, strip: Any) -> None:
    """Say which frame size the strip's numbers are for (so a later read uses the right cover scale)."""
    fw, fh = frame_size(scene)
    strip[rp.MARKER] = {"w": fw, "h": fh}


def _offset_fcurves(scene: Any, strip: Any) -> list[Any]:
    path = _offset_path(strip)
    return [fc for bag in _channelbags(scene) for fc in bag.fcurves if fc.data_path == path]


def _key_fractions(scene: Any, strip: Any) -> list[tuple[Any, list[float]]]:
    """Each pan key of a followed plain strip as the picture fraction at the frame's middle (0..1), read
    with the strip's scale as it is now: call before the numbers change."""
    sw, _sh = source_size(strip)
    span = max(1e-9, sw * float(strip.transform.scale_x))
    return [(fc, [0.5 - float(kp.co[1]) / span for kp in fc.keyframe_points]) for fc in _offset_fcurves(scene, strip)]


def _restore_keys(scene: Any, strip: Any, saved: list[tuple[Any, list[float]]]) -> None:
    """Write the saved subject fractions back as pan keys for the strip's new scale and frame."""
    sw, sh = source_size(strip)
    fw, fh = frame_size(scene)
    f = plain_framing_of(scene, strip)
    for fc, fractions in saved:
        for kp, u in zip(fc.keyframe_points, fractions):
            part = rp.subject_part(sw, sh, fw, fh, u, f["Offset Y"], f["Zoom"])
            delta = part.offset[0] - float(kp.co[1])
            kp.co[1] = part.offset[0]
            kp.handle_left[1] += delta
            kp.handle_right[1] += delta
        fc.update()


def build_plain(scene: Any, strip: Any, framing: dict[str, float] | None = None, tracked: bool = False) -> None:
    """Give *strip* a plain Centre Crop for the scene's frame, at *framing* (default centred).
    *tracked*: a followed strip (no horizontal crop): its pan keys are kept, in the new frame's pixels."""
    sw, sh = source_size(strip)
    fw, fh = frame_size(scene)
    f = framing or {}
    saved = _key_fractions(scene, strip) if tracked else []
    part = rp.plain_part(sw, sh, fw, fh, f.get("Offset X", 0.0), f.get("Offset Y", 0.0), f.get("Zoom", 1.0),
                         tracked=tracked)
    _apply_part(strip, part)
    _set_marker(scene, strip)
    if saved:
        _restore_keys(scene, strip, saved)


def _key_free(scene: Any, mod: Any) -> bool:
    """No keyframes on the three framing inputs of *mod*."""
    return all(fcurve_for(scene, mod, n) is None for n in ("Offset X", "Offset Y", "Zoom"))


def _modifier_framing(mod: Any) -> dict[str, float]:
    vals = get_inputs(mod)
    return {k: float(vals.get(k, rm.DEFAULTS[k])) for k in ("Offset X", "Offset Y", "Zoom")}


def to_plain(scene: Any, strip: Any, from_blur: bool = False) -> bool:
    """Turn a Centre Crop modifier (not Blur Fill, nothing keyed) into the plain crop at the same framing.
    *from_blur*: a Blur Fill one too (the user asked for Centre Crop).  False when the strip has to keep
    its modifier."""
    mod = find_modifier(strip)
    if mod is None or (get_inputs(mod).get("Blur Fill") and not from_blur) or not _key_free(scene, mod):
        return False
    framing = _modifier_framing(mod)
    strip.modifiers.remove(mod)
    _reset_transform(strip)
    build_plain(scene, strip, framing)
    return True


def reframe_strip(scene: Any, strip: Any, mode: str, reset: bool = False, notes: list[str] | None = None) -> str:
    """Frame *strip* in *mode*; returns added / kept / reset / converted.

    ``CROP`` is the strip's own crop and transform (no modifier, #632); ``BLUR_FILL`` is the Reframe
    modifier.  A Centre Crop modifier from before #632 is turned into the plain crop (``converted``,
    same framing) unless it is Blur Fill or keyed."""
    if _layouts.is_split_part(strip):          # a split's parts have crop and transform, not the modifier (#606)
        raise ReframeError("'{:s}' is part of a split: Strip > Reframe > {:s} makes it one picture again.".format(
            strip.name, "Blur Fill" if mode == "BLUR_FILL" else "Centre Crop"))
    mod = find_modifier(strip)
    plain = plain_marker(strip) is not None
    if mode == "CROP":
        if mod is None:
            if plain and not reset:
                release_punch(scene, strip, notes)         # an old Zoom To punch-in is ordinary framing keys now (#769)
            if plain and not reset and _hand_keyed(scene, strip):
                _rekey_for_frame(scene, strip)             # keys of the Reframe buttons (#745): each is made again for this frame
                return "kept"
            if plain and not reset:
                # A followed strip keeps its pan keys (rescaled to this frame), not a horizontal crop.
                build_plain(scene, strip, plain_framing_of(scene, strip), tracked=plain_keyed(scene, strip))
                return "kept"
            if plain:
                clear_plain(scene, strip)
            _reset_transform(strip)
            build_plain(scene, strip)
            return "reset" if plain else "added"
        if reset:
            clear_keys(scene, mod)
            strip.modifiers.remove(mod)
            _reset_transform(strip)
            build_plain(scene, strip)
            return "reset"
        if to_plain(scene, strip):
            return "converted"
        # Blur Fill or keyed: the modifier stays, its sizes follow the frame (as before).
        w, h = canvas_size(scene)
        sw, sh = source_size(strip)
        _action, values = rm.plan_modifier(get_inputs(mod), mode, sw, sh, w, h, False)
        set_inputs(mod, values)
        return "kept"
    ng = ensure_group()
    w, h = canvas_size(scene)
    sw, sh = source_size(strip)
    if mod is None and plain:
        gone = clear_plain(scene, strip)                    # the plain crop goes: so do its keys, and the report says so (#745)
        if gone and notes is not None:
            notes.append("removed {:d} framing key{:s}".format(gone, "" if gone == 1 else "s"))
    action, values = rm.plan_modifier(get_inputs(mod) if mod else None, mode, sw, sh, w, h, reset)
    if mod is None:
        mod = strip.modifiers.new(MOD_NAME, type='COMPOSITOR')
        mod.node_group = ng
    elif action == "reset":
        clear_keys(scene, mod)
    # The framing maths assume the picture sits unscaled in the middle (the modifier
    # works in the picture's pixels, before the strip's own transform).
    _reset_transform(strip)
    set_inputs(mod, values)
    return action


def copy_scene(scene: Any, name: str, tags: dict[str, Any] | None = None) -> Any:
    """A copy of *scene* called *name* that survives a save, with its own animation action and the custom
    properties *tags* (Make Vertical's " Vertical" copy and Make Short's scene, #615, are made with it)."""
    copy = scene.copy()
    # ID.copy() hands back a copy with no user (the caller is meant to assign it), and
    # nothing counts as a scene's user -- not the window, not the workspace's Sequencer --
    # so a 0-user copy is dropped on save (#537).  Give it the extra user Blender gives
    # every scene it makes itself (bpy.data.scenes.new, Scene > New): not a fake user, so
    # deleting the copy by hand still removes it and leaves nothing behind.
    copy.use_extra_user = True
    copy.name = name
    _drop_picks(copy)
    for key, value in (tags or {}).items():
        copy[key] = value
    # scene.copy() shares the action: keyframes on the copy's modifiers would land in
    # the original's.  Give the copy its own.
    ad = copy.animation_data
    if ad is not None and ad.action is not None:
        ad.action = ad.action.copy()
    return copy


def _drop_picks(copy: Any) -> None:
    """A copy does not carry the long edit's Highlights picks (#694): their frames are the edit's, in the copy they
    would show wrong times, and the markers the picks made go with them.  The panel of the copy says where they live."""
    from . import highlight_picks as hp
    try:
        mine = set(hp.loads(copy.get(hp.PROP, "")).get("markers") or [])
        if hp.PROP in copy:
            del copy[hp.PROP]
        for m in [m for m in copy.timeline_markers if m.name in mine]:
            copy.timeline_markers.remove(m)
    except (AttributeError, KeyError, TypeError, RuntimeError):
        pass


def _copy_scene(scene: Any) -> Any:
    return copy_scene(scene, scene.name + " Vertical", {VERTICAL_TAG: scene.name})


# Make Vertical frames the whole edit (every visible shot), not the selection: said in the dialog and the result (#541).
SCOPE_NOTE = "Make Vertical frames every visible shot in the edit, not only the selected ones."
# Centre Crop keeps the middle of the picture: a subject in a corner (a facecam) needs the pan (#541).
CROP_HINT = ("Centre Crop keeps the middle of each shot. If the subject is off-centre (a facecam in a corner), "
             "pan it with Strip > Reframe > Pan Left / Right / Up / Down, or use Follow Subject.")


def make_vertical(scene: Any, mode: str = "CROP", in_copy: bool = True, resolution: str = "1080x1920",
                  reset: bool = False, names: Iterable[str] | None = None, window: Any = None) -> dict[str, Any]:
    """Make *scene*'s edit 9:16; returns what was done (see the MCP tool's Result)."""
    if mode not in rm.MODES:
        raise ReframeError("mode must be CROP or BLUR_FILL, not {!r}.".format(mode))
    if scene is None or scene.sequence_editor is None:
        raise ReframeError("This scene has no Sequencer strips to make vertical.")
    try:
        w, h = (int(v) for v in resolution.lower().split("x"))
    except ValueError:
        raise ReframeError("resolution must look like 1080x1920, not {!r}.".format(resolution)) from None
    strips, missing = target_strips(scene.sequence_editor, names)
    if missing:
        raise ReframeError("No movie, image or scene strip named {:s} in '{:s}'.".format(
            ", ".join(repr(n) for n in missing), scene.name))
    # Parts of a split (#606) have crop and transform, not the modifier: Make Vertical leaves them alone.
    left_alone = [s.name for s in strips if _layouts.is_split_part(s)]
    strips = [s for s in strips if s.name not in left_alone]
    if not strips and left_alone:
        raise ReframeError("Each strip here is part of a split: Make Vertical leaves them alone. Frame a part with "
                           "Strip > Reframe, or change the split with Strip > Reframe Layout.")
    if not strips:
        raise ReframeError("No visible movie, image or scene strips in '{:s}'.".format(scene.name))
    names = [s.name for s in strips]
    target, copied = scene, False
    if in_copy and not scene.get(VERTICAL_TAG):
        target, copied = _copy_scene(scene), True
    old_res = (target.render.resolution_x, target.render.resolution_y)
    target.render.resolution_x, target.render.resolution_y = w, h
    ed = target.sequence_editor
    done: dict[str, list[str]] = {"added": [], "kept": [], "reset": [], "converted": []}
    for name in names:
        strip = ed.strips_all.get(name)
        if strip is not None:
            done[reframe_strip(target, strip, mode, reset)].append(name)
    # Coworker captions laid out again for the new frame (#497); text strips get no Reframe.
    from .captions_ops import relayout_captions
    captions = relayout_captions(target, old_res)
    if copied and window is not None:
        ws = getattr(window, "workspace", None)
        if ws is not None:
            if window.scene == scene:
                window.scene = target
            ws.sequencer_scene = target
            # Undo removes the copy but leaves the workspace's Sequencer pointing at
            # nothing (5.2.4): remember what it showed, the undo handler puts it back.
            _SHOWN_BEFORE[ws.name] = scene.name
        else:
            window.scene = target
    return {"scene": target.name, "source_scene": scene.name, "copied": copied, "mode": mode,
            "resolution": [w, h], "added": done["added"], "kept": done["kept"], "reset": done["reset"],
            "converted": done["converted"], "captions": captions, "left_alone": left_alone,
            "scope": SCOPE_NOTE, "hint": CROP_HINT if mode == "CROP" else ""}


# -- Nudge / mode / reset ------------------------------------------------------------------

def auto_keying(context_or_scene: Any) -> bool:
    """Whether Auto Keying is on in *context_or_scene* (``tool_settings.use_keyframe_insert_auto``).  Pass the scene the Sequencer
    shows: the Auto Keying button of its timeline toggles that scene's flag, not the window scene's (tried in Bforartists 5.2.3)."""
    try:
        return bool(context_or_scene.tool_settings.use_keyframe_insert_auto)
    except AttributeError:
        return False


def _keyed(keyed_at: list[int] | None, scene: Any, keyed: bool) -> None:
    if keyed and keyed_at is not None:
        keyed_at.append(int(scene.frame_current))


def _nudge_input(scene: Any, mod: Any, name: str, change: Any, auto_key: bool, keyed_at: list[int] | None,
                 notes: list[str] | None, strip: Any, raw: Any = None, zoom_action: str = "") -> None:
    """One pan or zoom step of a Blur Fill / modifier input, by :func:`reframe_rule`'s rule per input: Auto Keying on keys the
    current frame; off, an input with a curve moves every key of it by the step (no key is added), one without changes its value."""
    now = float(get_inputs(mod)[name])
    fc = fcurve_for(scene, mod, name)
    if notes is not None:                                   # the limits said out loud (#759)
        seen = [now] if fc is None or auto_key else [float(kp.co[1]) for kp in fc.keyframe_points] + [now]
        if zoom_action and all(abs(change(v) - v) < 1e-9 for v in seen):
            notes.append(rr.ZOOM_LIMIT[zoom_action])
        if raw is not None and fc is not None and not auto_key:
            stopped = sum(1 for kp in fc.keyframe_points if abs(raw(float(kp.co[1])) - change(float(kp.co[1]))) > 1e-9)
            if stopped:
                notes.append(rr.edge_note(stopped))
    if auto_key:
        _keyed(keyed_at, scene, _set_animated(scene, mod, name, change(now), True))
    elif fc is None:
        set_inputs(mod, {name: change(now)})
    else:
        for kp in fc.keyframe_points:
            _move_key(kp, change(float(kp.co[1])))
        fc.update()
        set_inputs(mod, {name: change(now)})
        if notes is not None:
            notes.append("every key of '{:s}' moved ({:d} keys)".format(strip.name, len(fc.keyframe_points)))


def _set_animated(scene: Any, mod: Any, name: str, value: Any, auto_key: bool = False) -> bool:
    """Set an input; key it on the current frame when Auto Keying is on (*auto_key*) or the input is animated already.
    True when it keyed."""
    set_inputs(mod, {name: value})
    if auto_key or fcurve_for(scene, mod, name) is not None:
        item = getattr(mod.properties.inputs, _input_ids(mod.node_group)[name])
        item.keyframe_insert("value", frame=scene.frame_current)
        return True
    return False


# -- Pan and zoom of a plain strip: keyed (#745) -------------------------------------------

_FRAME_PROPS = ("offset_x", "offset_y", "scale_x", "scale_y")
_PAN_STEPS = {"LEFT": ("Offset X", -1.0), "RIGHT": ("Offset X", 1.0), "UP": ("Offset Y", 1.0), "DOWN": ("Offset Y", -1.0)}
LINEAR_NOTE = "framing keys made linear so the picture covers the frame between keys"


def _framing_curves(scene: Any, strip: Any) -> dict[str, Any]:
    """The strip's framing F-curves by property name (``offset_x`` .. ``scale_y``)."""
    paths = {strip.transform.path_from_id(p): p for p in _FRAME_PROPS}
    return {paths[fc.data_path]: fc for bag in _channelbags(scene) for fc in bag.fcurves if fc.data_path in paths}


def framing_keyed(scene: Any, strip: Any) -> bool:
    """True when the plain strip's offsets or scale carry keys (Follow Subject's, Zoom To's, or this module's)."""
    return bool(_framing_curves(scene, strip))


def framing_key_count(scene: Any, strip: Any) -> int:
    """How many framing keys (points on the offset and scale curves) the plain strip has."""
    return sum(len(fc.keyframe_points) for fc in _framing_curves(scene, strip).values())


def frames_shared(scene: Any, strip: Any) -> bool:
    """A framing key always carries all four channels (#745): the four curves are there and have keys on the same frames
    (True for a strip without framing keys)."""
    curves = _framing_curves(scene, strip)
    if not curves:
        return True
    if set(curves) != set(_FRAME_PROPS):
        return False
    sets = [{int(round(kp.co[0])) for kp in fc.keyframe_points} for fc in curves.values()]
    return all(s == sets[0] for s in sets)


def _hand_keyed(scene: Any, strip: Any) -> bool:
    """The strip's vertical offset or scale is keyed: not a Follow Subject strip (that keys the pan alone)."""
    curves = _framing_curves(scene, strip)
    return "offset_y" in curves or "scale_x" in curves


def _evaluate(fc: Any, frame: int) -> float:
    return float(fc.evaluate(frame))


def _part_value(part: Any, prop: str) -> float:
    return float(part.offset[0] if prop == "offset_x" else part.offset[1] if prop == "offset_y" else part.scale)


def _key_frames(curves: dict[str, Any]) -> list[int]:
    return sorted({int(round(kp.co[0])) for fc in curves.values() for kp in fc.keyframe_points})


def _key_value(strip: Any, prop: str, value: float, frame: int) -> None:
    """Key *prop* at *frame* with *value* (a key is always written, whatever the preference "Only Insert Needed" says: the four
    curves must share their frames)."""
    setattr(strip.transform, prop, float(value))
    if strip.transform.keyframe_insert(prop, frame=frame) is False:
        raise ReframeError("'{:s}': Blender did not write the {:s} key at frame {:d}.".format(strip.name, prop, frame))


def _check_unlocked(scene: Any, strip: Any) -> None:
    """Nothing is written to a strip whose framing curve is locked (a half-written key set would be worse than none)."""
    for prop, fc in _framing_curves(scene, strip).items():
        if getattr(fc, "lock", False):
            raise ReframeError("'{:s}' has a locked {:s} curve: unlock it (Graph Editor), or Reset Framing.".format(strip.name, prop))


def _move_key(kp: Any, value: float) -> None:
    delta = float(value) - float(kp.co[1])
    kp.co[1] = float(value)
    kp.handle_left[1] += delta
    kp.handle_right[1] += delta


def _write_keys(scene: Any, strip: Any, parts: dict[int, Any]) -> None:
    """Write the strip numbers of each ``frame -> Part`` of *parts* on all four curves: a key that is there moves in place (its
    handles with it), a frame without one gets a key."""
    curves = _framing_curves(scene, strip)
    for prop in _FRAME_PROPS:
        fc = curves.get(prop)
        for fr, part in sorted(parts.items()):
            value = _part_value(part, prop)
            kp = next((k for k in (fc.keyframe_points if fc is not None else ()) if round(k.co[0]) == fr), None)
            if kp is not None:
                _move_key(kp, value)
            else:
                _key_value(strip, prop, value, fr)
                fc = _framing_curves(scene, strip).get(prop)
        if fc is not None:
            fc.update()


def _shift_in_place(curves: dict[str, Any], parts: dict[int, Any], props: Iterable[str]) -> bool:
    """Move the values of the keys that are there (*parts*: ``frame -> Part``) on the curves of *props*, adding no key and leaving
    every interpolation as it is: what Auto Keying off does to a keyed framing (#745).  False, and nothing moved, when a property
    that has no curve would need a different value at different frames (then the caller keys it)."""
    props = tuple(props)
    for prop in props:
        if prop not in curves:
            values = [_part_value(part, prop) for part in parts.values()]
            if values and max(values) - min(values) > 1e-6 * max(1.0, abs(max(values))):
                return False
    for prop in props:
        fc = curves.get(prop)
        if fc is None:
            continue
        for kp in fc.keyframe_points:
            part = parts.get(int(round(kp.co[0])))
            if part is not None:
                _move_key(kp, _part_value(part, prop))
        fc.update()
    return True


def _share_frames(scene: Any, strip: Any, old: dict[int, dict[str, float]] | None = None) -> None:
    """Give every framing curve a key on every frame any of them has one (a holding key with the value the strip has there:
    *old* by frame, else the curve, else the static value), so the picture covers the frame between keys (#745)."""
    curves = _framing_curves(scene, strip)
    if not curves:
        return
    frames = _key_frames(curves)
    for prop in _FRAME_PROPS:
        fc = curves.get(prop)
        have = {int(round(kp.co[0])) for kp in fc.keyframe_points} if fc is not None else set()
        for fr in frames:
            if fr in have:
                continue
            if old is not None and fr in old:
                value = old[fr][prop]
            elif fc is not None:
                value = _evaluate(fc, fr)
            else:
                value = float(getattr(strip.transform, prop))
            _key_value(strip, prop, value, fr)
        fc = _framing_curves(scene, strip).get(prop)
        if fc is not None:
            fc.update()


def _interpolations(scene: Any, strip: Any) -> dict[tuple[str, int], str]:
    return {(p, int(round(kp.co[0]))): kp.interpolation for p, fc in _framing_curves(scene, strip).items()
            for kp in fc.keyframe_points}


def _straight(scene: Any, strip: Any, before: dict[tuple[str, int], str], notes: list[str] | None) -> None:
    """The four keys of one frame share an interpolation, and it is a straight line or a hold: the picture covers the frame
    when its offsets and scale each stay inside a limit that is itself a straight line of the scale, and a hold keeps the key's
    own values, which cover.  Bezier curves bend each channel its own way and the picture can leave the frame between two keys
    (measured in Blender 5.2.4: 78 pixels of black after four keys).  A hold (CONSTANT) stays a hold; every other key becomes
    LINEAR, and *notes* says so once when a key that was there before the call changed."""
    curves = _framing_curves(scene, strip)
    changed = False
    for fr in _key_frames(curves):
        kps = {p: kp for p, fc in curves.items() for kp in fc.keyframe_points if int(round(kp.co[0])) == fr}
        hold = any(kp.interpolation == 'CONSTANT' for kp in kps.values())
        want = 'CONSTANT' if hold else 'LINEAR'
        for prop, kp in kps.items():
            if kp.interpolation != want:
                if before.get((prop, fr), want) != want:
                    changed = True
                kp.interpolation = want
    for fc in curves.values():
        fc.update()
    if changed and notes is not None and LINEAR_NOTE not in notes:
        notes.append(LINEAR_NOTE)


def _show_part(scene: Any, strip: Any, part: Any) -> None:
    """The strip shows *part* now: no crop (its offsets and scale can all be keyed), the frame it was made for noted."""
    _apply_part(strip, part)
    _set_marker(scene, strip)


class _Reader:
    """What a plain strip shows at a frame, in the frame size *canvas* it was made for: its own values on the current frame (so a
    picture dragged by hand counts), the curves' values elsewhere."""

    def __init__(self, scene: Any, strip: Any, curves: dict[str, Any], canvas: tuple[int, int]):
        self.strip, self.curves, self.canvas = strip, curves, canvas
        self.now = int(scene.frame_current)

    def values(self, frame: int) -> dict[str, float]:
        t = self.strip.transform
        return {p: (float(getattr(t, p)) if frame == self.now or p not in self.curves else _evaluate(self.curves[p], frame))
                for p in _FRAME_PROPS}

    def framing(self, frame: int) -> Any:
        """The framing (``u``, ``v``, ``zoom`` with its bleed) at *frame*."""
        v = self.values(frame)
        sw, sh = source_size(self.strip)
        w, h = self.canvas
        return _rl.framing_of((0, 0, w, h), v["scale_x"], (v["offset_x"], v["offset_y"]), sw, sh, w, h)


def _rekey_for_frame(scene: Any, strip: Any, notes: list[str] | None = None) -> None:
    """A keyed plain strip made for another frame size: every key is made again for this one (each keeps what it looks at)."""
    sw, sh = source_size(strip)
    fw, fh = frame_size(scene)
    marker = rp.marker_canvas(plain_marker(strip), (fw, fh))
    curves = _framing_curves(scene, strip)
    if marker == (fw, fh) or not curves:
        return
    _check_unlocked(scene, strip)
    read = _Reader(scene, strip, curves, marker)
    frames = _key_frames(curves)
    old = {fr: read.values(fr) for fr in frames}
    before = _interpolations(scene, strip)
    again = {fr: rp.free_framing_part(sw, sh, fw, fh, read.framing(fr)) for fr in frames}
    shown = rp.free_framing_part(sw, sh, fw, fh, read.framing(int(scene.frame_current)))
    _write_keys(scene, strip, again)
    _share_frames(scene, strip, old)
    _show_part(scene, strip, shown)
    _straight(scene, strip, before, notes)


def _key_plain(scene: Any, strip: Any, action: str, step: float, how: Any, notes: list[str] | None = None,
               target: dict[str, float] | None = None) -> None:
    """Pan or zoom a plain strip with keys (#745).  *action* ``rr.SET_FRAMING`` (Zoom To, #769): the same rule for the *target*
    framing (``Offset X``, ``Offset Y``, ``Zoom``): ``FRAME`` keys it at the current frame, ``ALL`` moves and zooms every key by
    the difference between the framing now and the target, so the framing now becomes the target.  A framing key always carries all four channels.  ``how.scope`` ``FRAME``: the
    change is keyed on the current frame (the four values there), every other key stays as it is; ``ALL`` (a zoom with Auto
    Keying off on a keyed strip): every key pans by the step (each clamped to its own limit) or zooms and keeps its own subject,
    none is added.  The strip has no crop while it is
    keyed: crop is a whole number, so a crop and a keyed offset would not meet between two keys."""
    sw, sh = source_size(strip)
    fw, fh = frame_size(scene)
    frame = int(scene.frame_current)
    _check_unlocked(scene, strip)
    _rekey_for_frame(scene, strip, notes)                  # (a no-op unless keyed and the frame size changed)
    mw, mh = rp.marker_canvas(plain_marker(strip), (fw, fh))        # an unkeyed strip is read in the frame it was made for
    curves = _framing_curves(scene, strip)
    frames = _key_frames(curves)
    read = _Reader(scene, strip, curves, (mw, mh))
    old = {fr: read.values(fr) for fr in sorted(set(frames) | {frame})}      # read before anything is written
    before = _interpolations(scene, strip)
    if how.scope == rr.ALL:                                # Auto Keying off: every key moves by the step, none is added
        factor = (1.0 + step) if action == "ZOOM_IN" else 1.0 / (1.0 + step)
        parts = {}
        stopped_at = 0
        if action == rr.SET_FRAMING:
            here = old[frame]
            at_now = rp.plain_framing(sw, sh, mw, mh, here["scale_x"], (here["offset_x"], here["offset_y"]))
            dx, dy = target["Offset X"] - at_now["Offset X"], target["Offset Y"] - at_now["Offset Y"]
            zoom_by = target["Zoom"] / at_now["Zoom"]
        for fr in sorted(set(frames) | {frame}):
            if action == rr.SET_FRAMING:                   # every key moves and zooms by what the framing now needs
                v = old[fr]
                at = rp.plain_framing(sw, sh, mw, mh, v["scale_x"], (v["offset_x"], v["offset_y"]))
                ox, oy, z = at["Offset X"] + dx, at["Offset Y"] + dy, at["Zoom"] * zoom_by
                if fr in frames and (abs(ox) > 1.0 + 1e-6 or abs(oy) > 1.0 + 1e-6 or not 1.0 - 1e-6 <= z <= 10.0 + 1e-6):
                    stopped_at += 1
                parts[fr] = rp.plain_part(sw, sh, fw, fh, rm.clamp(ox), rm.clamp(oy), min(10.0, max(1.0, z)), free=True)
            elif action in rr.ZOOM_ACTIONS:                # every key zooms and keeps what it looks at
                fm = read.framing(fr)
                zoom = min(10.0, max(1.0, fm.zoom / rm.BLEED * factor)) * rm.BLEED
                parts[fr] = rp.free_framing_part(sw, sh, fw, fh, _rl.Framing(fm.u, fm.v, zoom))
            else:                                          # every key pans by the step, clamped to its own limit
                v = old[fr]
                at = rp.plain_framing(sw, sh, mw, mh, v["scale_x"], (v["offset_x"], v["offset_y"]))
                name, d = _PAN_STEPS[action]
                at[name] = rm.clamp(at[name] + d * step)
                part = rp.plain_part(sw, sh, fw, fh, at["Offset X"], at["Offset Y"], at["Zoom"], free=True)
                parts[fr] = part._replace(scale=v["scale_x"]) if (mw, mh) == (fw, fh) else part
        shown = parts[frame]
        if frame not in frames:
            del parts[frame]
        if notes is not None:
            notes.append("every key of '{:s}' moved ({:d} keys)".format(strip.name, len(frames)))
            if action == rr.SET_FRAMING:
                if stopped_at:
                    notes.append(rr.edge_note(stopped_at))
            elif action in rr.PAN_ACTIONS:
                name, d = _PAN_STEPS[action]
                stopped = 0
                for fr in frames:
                    v = old[fr]
                    at = rp.plain_framing(sw, sh, mw, mh, v["scale_x"], (v["offset_x"], v["offset_y"]))
                    if abs(at[name] + d * step) > 1.0 + 1e-9:
                        stopped += 1
                if stopped:
                    notes.append(rr.edge_note(stopped))
            elif all(abs(min(10.0, max(1.0, read.framing(fr).zoom / rm.BLEED * factor)) - read.framing(fr).zoom / rm.BLEED)
                     < 1e-9 for fr in frames):
                notes.append(rr.ZOOM_LIMIT[action])
        props = _FRAME_PROPS if action in rr.ZOOM_ACTIONS or action == rr.SET_FRAMING else ("offset_x" if action in ("LEFT", "RIGHT") else "offset_y",)
        if _shift_in_place(curves, parts, props):
            _show_part(scene, strip, shown)                # the keys are where they were, only their values moved
            return
        _write_keys(scene, strip, parts)
    elif action == rr.SET_FRAMING:
        shown = rp.plain_part(sw, sh, fw, fh, target["Offset X"], target["Offset Y"], target["Zoom"], free=True)
        _write_keys(scene, strip, {frame: shown})
    else:
        here = old[frame]
        now = rp.plain_framing(sw, sh, mw, mh, here["scale_x"], (here["offset_x"], here["offset_y"]))
        if action in rr.PAN_ACTIONS:
            name, d = _PAN_STEPS[action]
            now[name] = rm.clamp(now[name] + d * step)
        else:
            z = now["Zoom"] * ((1.0 + step) if action == "ZOOM_IN" else 1.0 / (1.0 + step))
            if notes is not None and abs(min(10.0, max(1.0, z)) - now["Zoom"]) < 1e-9:
                notes.append(rr.ZOOM_LIMIT[action])
            now["Zoom"] = min(10.0, max(1.0, z))
        shown = rp.plain_part(sw, sh, fw, fh, now["Offset X"], now["Offset Y"], now["Zoom"], free=True)
        if action in rr.PAN_ACTIONS and (mw, mh) == (fw, fh):      # a pan keeps the zoom the strip has: its scale as it is
            shown = shown._replace(scale=here["scale_x"])
        _write_keys(scene, strip, {frame: shown})
    _share_frames(scene, strip, old)
    _show_part(scene, strip, shown)
    _straight(scene, strip, before, notes)


def _nudge_plain(scene: Any, strip: Any, action: str, step: float, auto_key: bool = False,
                 keyed_at: list[int] | None = None, notes: list[str] | None = None) -> str:
    """Pan / zoom a plain-crop strip: the same steps as the modifier's inputs.  Keys follow :func:`reframe_rule.rule` (#745):
    with Auto Keying on (*auto_key*) a pan or zoom keys what it changed on the current frame; with it off a strip that has no
    keys stays unkeyed and a keyed one moves as a whole (every key pans by the step, or zooms), no key is added.  *keyed_at*
    gets the frame when a key was written, *notes* the sentences the report line adds."""
    release_punch(scene, strip, notes)              # an old Zoom To punch-in is ordinary framing keys now (#769)
    how = rr.rule(action, auto_key, framing_keyed(scene, strip))
    result = "zoomed" if action in rr.ZOOM_ACTIONS else "nudged"
    if how.key:
        _key_plain(scene, strip, action, step, how, notes)
        if keyed_at is not None and how.scope == rr.FRAME:         # (Auto Keying off adds no key: "every key moved")
            keyed_at.append(int(scene.frame_current))
        return result
    f = plain_framing_of(scene, strip)
    if action in rr.PAN_ACTIONS:
        name, d = {"LEFT": ("Offset X", -step), "RIGHT": ("Offset X", step), "UP": ("Offset Y", step),
                   "DOWN": ("Offset Y", -step)}[action]
        f[name] = rm.clamp(f[name] + d)
    else:
        z = f["Zoom"] * ((1.0 + step) if action == "ZOOM_IN" else 1.0 / (1.0 + step))
        if notes is not None and abs(min(10.0, max(1.0, z)) - f["Zoom"]) < 1e-9:
            notes.append(rr.ZOOM_LIMIT[action])
        f["Zoom"] = min(10.0, max(1.0, z))
    build_plain(scene, strip, f)
    return result


def zoom_plain(scene: Any, strip: Any, framing: dict[str, float], auto_key: bool = False,
               keyed_at: list[int] | None = None, notes: list[str] | None = None) -> str:
    """Set a plain strip's framing (Zoom To, #769: *framing* is ``Offset X``, ``Offset Y``, ``Zoom``) by the keys rule of the Pan
    and Zoom buttons (:func:`reframe_rule.rule`): Auto Keying on keys it at the current frame (all four channels), off sets an
    unkeyed strip and moves a keyed one as a whole so the framing now becomes *framing*.  *keyed_at* / *notes* as in
    :func:`apply_reframe`."""
    release_punch(scene, strip, notes)              # an old Zoom To punch-in is ordinary framing keys now
    how = rr.rule(rr.SET_FRAMING, auto_key, framing_keyed(scene, strip))
    if not how.key:
        build_plain(scene, strip, framing)
        return "zoomed"
    _key_plain(scene, strip, rr.SET_FRAMING, 0.0, how, notes, framing)
    if keyed_at is not None and how.scope == rr.FRAME:
        keyed_at.append(int(scene.frame_current))
    return "zoomed"


_PART_ACTIONS = {"LEFT", "RIGHT", "UP", "DOWN", "ZOOM_IN", "ZOOM_OUT"}


def _reframe_part(scene: Any, strip: Any, action: str, step: float, auto_key: bool = False,
                  keyed_at: list[int] | None = None, notes: list[str] | None = None) -> str:
    """Pan, zoom or reset the picture inside *strip*, a part of a split (#741): its Frame Inside values, the other part
    untouched.  Centre Crop and Blur Fill make the strip one picture again, as the layout buttons do (``single``)."""
    if action in {"CROP", "BLUR_FILL"}:
        from . import reframe_layouts
        out = reframe_layouts.build(scene, "full_blur" if action == "BLUR_FILL" else "full", [strip.name])
        if out.get("status") != "ok":
            raise ReframeError("'{:s}' {:s}".format(strip.name, out.get("message", "could not be made one picture")))
        return "single"
    if action != "RESET_FRAMING" and action not in _PART_ACTIONS:
        raise ReframeError("Unknown Reframe action {!r}.".format(action))
    from . import reframe_layouts
    backend = reframe_layouts.BlenderBackend(scene)
    try:
        if action == "RESET_FRAMING":
            out = _layouts.reset_framing(scene, [strip], [strip.name], backend)
        else:
            out = _layouts.nudge_inside(scene, [strip], [strip.name], backend, action, step, auto_key)
    except _layouts.LayoutError as ex:
        raise ReframeError("'{:s}' {:s}".format(strip.name, str(ex))) from None
    if out["status"] != "ok":
        reason = out["skipped"][0]["reason"] if out.get("skipped") else out["message"]
        raise ReframeError("'{:s}' {:s}".format(strip.name, reason))
    if keyed_at is not None and out.get("keyed"):
        keyed_at.append(int(scene.frame_current))
    if notes is not None:
        for name, count in (out.get("every") or {}).items():
            notes.append("every key of '{:s}' moved ({:d} keys)".format(name, count))
        notes.extend(out.get("notes") or [])
    return "reset" if action == "RESET_FRAMING" else "nudged" if action in {"LEFT", "RIGHT", "UP", "DOWN"} else "zoomed"


def apply_reframe(scene: Any, strip: Any, action: str, step: float = 0.1, auto_key: bool = False,
                  keyed_at: list[int] | None = None, notes: list[str] | None = None) -> str:
    """Do one Reframe *action* on *strip*; returns what happened (``nudged``, ``zoomed``, ``reset``...).  *auto_key*: Auto Keying is
    on (a pan or zoom keys what it changed, :mod:`wand.reframe_rule`); *keyed_at* gets the frame of every key the call wrote, *notes* the sentences for the report line."""
    if _layouts.is_split_part(strip):          # a split's parts have crop and transform, not the modifier (#606, #741)
        return _reframe_part(scene, strip, action, step, auto_key, keyed_at, notes)
    mod = find_modifier(strip)
    if mod is None and plain_marker(strip) is None and action == "RESET_FRAMING":
        return "none"                           # never framed: nothing to reset (#742)
    if mod is None and plain_marker(strip) is None:
        reframe_strip(scene, strip, "BLUR_FILL" if action == "BLUR_FILL" else "CROP")
        if action in {"CROP", "BLUR_FILL"}:
            return "added"
        mod = find_modifier(strip)
    if mod is None:                             # the plain crop (#632)
        if action == "RESET_FRAMING":
            reframe_strip(scene, strip, "CROP", reset=True)
            return "reset"
        if action == "CROP":
            return "mode"
        if action == "BLUR_FILL":
            reframe_strip(scene, strip, "BLUR_FILL", notes=notes)
            return "mode"
        if action in {"LEFT", "RIGHT", "UP", "DOWN", "ZOOM_IN", "ZOOM_OUT"}:
            return _nudge_plain(scene, strip, action, step, auto_key, keyed_at, notes)
        raise ReframeError("Unknown Reframe action {!r}.".format(action))
    vals = get_inputs(mod)
    if action == "RESET_FRAMING":
        reframe_strip(scene, strip, "BLUR_FILL" if vals.get("Blur Fill") else "CROP", reset=True)
        return "reset"
    if action == "CROP":
        if not to_plain(scene, strip, from_blur=True):          # keyed: the modifier stays, Blur Fill off
            _set_animated(scene, mod, "Blur Fill", False)
        return "mode"
    if action == "BLUR_FILL":
        _set_animated(scene, mod, "Blur Fill", True)
        return "mode"
    if action in _PAN_STEPS:
        name, d = _PAN_STEPS[action]
        _nudge_input(scene, mod, name, lambda v: rm.clamp(v + d * step), auto_key, keyed_at, notes, strip,
                     raw=lambda v: v + d * step)
        return "nudged"
    if action in {"ZOOM_IN", "ZOOM_OUT"}:
        factor = (1.0 + step) if action == "ZOOM_IN" else 1.0 / (1.0 + step)
        _nudge_input(scene, mod, "Zoom", lambda v: min(10.0, max(0.1, v * factor)), auto_key, keyed_at, notes, strip,
                     zoom_action=action)
        return "zoomed"
    raise ReframeError("Unknown Reframe action {!r}.".format(action))


# -- Follow subject ------------------------------------------------------------------------

def render_samples(strip: Any, frames: list[int], outdir: str, width: int = 384) -> list[tuple[int, str]]:
    """Render *strip*'s own picture (no Reframe, the whole frame) at *frames*, small, to PNGs.

    A scene strip's 3D scene renders under the preview profile's caps (samples, time limit,
    Simplify, the passes; #527), put back when the samples are done."""
    sw, sh = source_size(strip)
    tmp = bpy.data.scenes.new("Coworker Reframe Sample")
    out = []
    capped: list[Any] = []
    try:
        r = tmp.render
        r.resolution_x, r.resolution_y = width, max(2, int(round(width * sh / sw)))
        r.resolution_percentage = 100
        r.image_settings.file_format = 'PNG'
        tmp.view_settings.view_transform = 'Standard'
        ed = tmp.sequence_editor_create()
        if strip.type == "MOVIE":
            src = ed.strips.new_movie("src", bpy.path.abspath(movie_filepath(strip)), 1, 1, fit_method='FIT')
        elif strip.type == "IMAGE":
            first = bpy.path.abspath(os.path.join(strip.directory, strip.elements[0].filename))
            src = ed.strips.new_image("src", first, 1, 1, fit_method='FIT')
            for el in list(strip.elements)[1:]:
                src.elements.append(el.filename)
        else:
            src = ed.strips.new_scene("src", strip.scene, 1, 1)
            src.transform.scale_x = src.transform.scale_y = width / float(sw)
        src.right_handle = max(src.right_handle, 2 + max(int(f - strip.content_start) for f in frames))
        capped = _cap_strip_scenes(tmp)
        for f in frames:
            tmp.frame_set(1 + int(f - strip.content_start))
            path = os.path.join(outdir, "{:s}_{:05d}.png".format(bpy.path.clean_name(strip.name), f))
            r.filepath = path
            # render.render(scene=...) renders the context scene's frame, not tmp's (5.2.4).
            with bpy.context.temp_override(scene=tmp):
                bpy.ops.render.render(write_still=True)
            if os.path.isfile(path):
                out.append((f, path))
    finally:
        _uncap(capped)
        bpy.data.scenes.remove(tmp)
    return out


def _cap_strip_scenes(scene: Any) -> list[Any]:
    """The preview profile on the scenes *scene*'s scene strips pull in (#527); the undo list
    for :func:`_uncap`.  The profile is the tool-code's own file (``chat_attachments`` reads
    it); without it nothing is capped and the render runs as before."""
    from . import chat_attachments
    apply = chat_attachments._preview_profile().get("_preview_profile_apply_strip_scenes")
    if apply is None:
        return []
    saved, _names = apply(scene)
    return saved


def _uncap(saved: list[Any]) -> None:
    """Put back what :func:`_cap_strip_scenes` changed."""
    from . import chat_attachments
    restore = chat_attachments._preview_profile().get("_preview_profile_restore")
    if restore is not None:
        restore(saved)


def _follow_targets(scene: Any, strips: Iterable[Any]) -> tuple[list[Any], list[str]]:
    ok, skipped = [], []
    for s in strips:
        mod = find_modifier(s)
        if mod is None and plain_marker(s) is not None:
            ok.append(s)                                   # the plain crop (#632)
        elif mod is None:
            skipped.append("{:s} (not reframed yet)".format(s.name))
        elif get_inputs(mod).get("Blur Fill"):
            skipped.append("{:s} (Blur Fill shows the whole shot: press Centre Crop first)".format(s.name))
        else:
            ok.append(s)
    return ok, skipped


def frame_unframed(scene: Any, strips: Iterable[Any]) -> list[str]:
    """Give each strip that was never framed (no Reframe modifier, no plain crop, not a part of a split) a Centre Crop, so
    Follow Subject has something to follow (#742); the names of the strips that got one."""
    done = []
    for s in strips:
        if find_modifier(s) is None and plain_marker(s) is None and not _layouts.is_split_part(s):
            reframe_strip(scene, s, "CROP")
            done.append(s.name)
    return done


def start_follow(scene: Any, strips: Iterable[Any], follow: str = "auto", layout: str = "single",
                 on_done: Any = None, motion: str = "auto") -> str:
    """Find the subject(s) of the shots and key the framing (``reframe_subjects.start``, #592): faces and people
    from the vision model when one is connected, what moves (screen activity, the pointer) without one.

    Returns a short status line; raises :class:`ReframeError` when it can't start."""
    from . import reframe_subjects
    return reframe_subjects.start(scene, strips, follow, layout, on_done, motion)


def _follow_motion(samples: Any, fps: float, smooth: bool, view_x: float, motion: str) -> Any:
    """Static or keys (#758) for the horizontal track *samples* of a strip whose frame shows *view_x* of its picture's width:
    ``follow_samples`` from Follow Subject (sampled, smoothed per shot, the subject's size), or plain ``(frame, x)`` samples."""
    if isinstance(samples, fmo.Samples) and samples.segments:
        return fmo.decide_segments([fmo.Segment(tuple((int(fr), None if x is None else (float(x),)) for fr, x in r),
                                                tuple((int(fr), (float(x),)) for fr, x in k)) for r, k in samples.segments],
                                   (view_x,), motion, None if samples.size is None else (samples.size / max(view_x, 1e-9),))
    if isinstance(samples, fmo.Samples):
        raw, keys, size = list(samples.raw), list(samples.keys), samples.size
    else:
        raw = [(int(fr), None if x is None else float(x)) for fr, x in samples]
        keys = rm.smooth_track(raw, fps) if smooth else [(fr, float(x)) for fr, x in raw if x is not None]
        size = None
    return fmo.decide([(fr, None if x is None else (x,)) for fr, x in raw], [(fr, (x,)) for fr, x in keys], (view_x,), motion,
                      None if size is None else (size / max(view_x, 1e-9),))


def _follow_plain(scene: Any, strip: Any, samples: Any, fps: float, smooth: bool = True,
                  replaced: dict[str, int] | None = None, motion: str = "auto", kinds: dict[str, str] | None = None) -> int:
    """Frame a plain-crop strip on the subject's horizontal positions (#758): one static framing (``transform.offset_x``, no
    keys) when the subject stays put, else the simplified pan keys.  Follow Subject replaces the framing animation (#745): on a
    strip with framing keys (Follow Subject's own, Pan and Zoom with Auto Keying, a zoom keyed by hand) every one of them goes
    first, the strip keeps the framing it shows on the current frame as a static one, and *replaced* says how many keys went.
    *kinds* gets ``"static"`` or ``"keys"`` under the strip's name; returns the key frames written (0 for static)."""
    sw, sh = source_size(strip)
    fw, fh = frame_size(scene)
    f = plain_framing_of(scene, strip)
    view_x = min(1.0, fw / (rm.cover_scale(sw, sh, fw, fh) * max(1.0, float(f["Zoom"])) * rm.BLEED * sw))
    result = _follow_motion(samples, fps, smooth, view_x, motion)
    if result.kind == "none":
        return 0
    gone = framing_key_count(scene, strip)
    _clear_plain_keys(scene, strip, all_keys=True)
    _forget_punch(strip)
    if gone and replaced is not None:
        replaced[strip.name] = gone
    if kinds is not None:
        kinds[strip.name] = result.kind
    if result.kind == "static":
        _apply_part(strip, rp.subject_part(sw, sh, fw, fh, result.position[0], f["Offset Y"], f["Zoom"]))
        _set_marker(scene, strip)
        return 0
    for frame, (x,) in result.keys:
        _apply_part(strip, rp.subject_part(sw, sh, fw, fh, x, f["Offset Y"], f["Zoom"]))
        strip.transform.keyframe_insert("offset_x", frame=frame)
    for fc in _offset_fcurves(scene, strip):                 # straight lines: the keys were simplified as lines (an eased key
        for kp in fc.keyframe_points:                        # misses the subject by up to a fifth of the frame between two keys)
            kp.interpolation = 'LINEAR'
    _set_marker(scene, strip)
    return len(result.keys)


def apply_follow(scene: Any, results: dict[str, Any], smooth: bool = True,
                 replaced: dict[str, int] | None = None, motion: str = "auto",
                 kinds: dict[str, str] | None = None) -> dict[str, int]:
    """Frame each strip on the sampled subject positions; returns the key frames written per strip (0: a static framing, see
    *kinds*).  A strip's value is ``(frame, x)`` samples or ``follow_motion.Samples``.  *smooth* False: the positions are
    already keys (smoothed per shot by ``subject_find``, which never smooths across a cut).  *motion* (#758): ``auto`` (a subject
    that stays put gets one framing and no keys, else the keys are simplified), ``static`` or ``follow``."""
    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    w, h = canvas_size(scene)
    keyed = {}
    for name, samples in results.items():
        strip = scene.sequence_editor.strips_all.get(name) if scene.sequence_editor else None
        if strip is None:
            continue
        mod = find_modifier(strip)
        if mod is None:
            if plain_marker(strip) is not None:
                keyed[name] = _follow_plain(scene, strip, samples, fps, smooth, replaced, motion, kinds)
            continue
        sw, sh = source_size(strip)
        zoom = float(get_inputs(mod).get("Zoom", 1.0))
        scale = rm.mode_scale("CROP", sw, sh, w, h, zoom)
        result = _follow_motion(samples, fps, smooth, min(1.0, w / (scale * sw)), motion)
        if result.kind == "none":
            keyed[name] = 0
            continue
        clear_keys(scene, mod, ["Offset X"])
        ident = _input_ids(mod.node_group)["Offset X"]
        item = getattr(mod.properties.inputs, ident)
        if kinds is not None:
            kinds[name] = result.kind
        if result.kind == "static":
            item.value = rm.track_to_offsets([(0, result.position[0])], sw, w, scale)[0][1]
            keyed[name] = 0
            continue
        for f, o in rm.track_to_offsets([(fr, x) for fr, (x,) in result.keys], sw, w, scale):
            item.value = o
            item.keyframe_insert("value", frame=f)
        fc = fcurve_for(scene, mod, "Offset X")
        for kp in (fc.keyframe_points if fc is not None else ()):
            kp.interpolation = 'LINEAR'
        keyed[name] = len(result.keys)
    return keyed


# -- Frame Subject (#758): the framing once, no track --------------------------------------------

_STEP_EPS = 1e-4


def _moved_note(notes: list[str]) -> str:
    """``moved the whole framing (N keys)`` from the pans' ``every key of 'x' moved (N keys)`` sentences ('' when none)."""
    import re
    counts = [int(m.group(1)) for n in notes for m in [re.search(r"\((\d+) keys?\)", n)] if m]
    return "moved the whole framing ({:d} keys)".format(max(counts)) if counts else ""


def _pan_to(scene: Any, strip: Any, amount: float, plus: str, minus: str, auto_key: bool, keyed_at: list[int],
            notes: list[str]) -> None:
    if abs(amount) > _STEP_EPS:
        apply_reframe(scene, strip, plus if amount > 0 else minus, abs(amount), auto_key, keyed_at, notes)


def is_unframed(strip: Any) -> bool:
    """A strip never framed (no Reframe modifier, no plain crop, not a part of a split)."""
    return find_modifier(strip) is None and plain_marker(strip) is None and not _layouts.is_split_part(strip)


def _frame_plain(scene: Any, strip: Any, spot: tuple, auto_key: bool, keyed_at: list[int], notes: list[str],
                 edge: list[int]) -> None:
    """Pan a plain strip (or a Reframe modifier's) so the subject at picture fraction ``spot[0]`` is at the frame's middle: the
    pan the Pan buttons make (same code, same keys rule), by the difference between the framing now and the framing wanted.  The
    zoom of a plain strip is never changed.  *edge* gets how many keys of a keyed framing stopped at the edge."""
    sw, sh = source_size(strip)
    fw, fh = frame_size(scene)
    mod = find_modifier(strip)
    if mod is None:
        f = plain_framing_of(scene, strip)
        now, scale = f["Offset X"], rm.cover_scale(sw, sh, fw, fh) * max(1.0, float(f["Zoom"])) * rm.BLEED
    else:
        vals = get_inputs(mod)
        now, scale = float(vals.get("Offset X", 0.0)), rm.mode_scale("CROP", sw, sh, fw, fh, float(vals.get("Zoom", 1.0)))
    amount = rm.subject_to_offset(spot[0], sw, fw, scale) - now
    if mod is None and not auto_key and abs(amount) > _STEP_EPS:
        for _fc, fractions in _key_fractions(scene, strip):         # a keyed framing moves as a whole: keys at their edge stay
            edge.append(sum(1 for u in fractions if abs(rm.subject_to_offset(u, sw, fw, scale) + amount) > 1.0 + 1e-6))
    _pan_to(scene, strip, amount, "RIGHT", "LEFT", auto_key, keyed_at, notes)


def part_look(scene: Any, strip: Any) -> tuple[float, float] | None:
    """Where the picture inside *strip*, a part of a split, looks now: the middle of its window as picture fractions
    ``(u, v)`` (``v`` from the bottom), or ``None`` when it cannot be read."""
    from . import reframe_layouts
    backend = reframe_layouts.BlenderBackend(scene)
    try:
        _layout_id, _index, rect, sw, sh = _layouts._inside_context(strip, backend, scene)         # pylint: disable=protected-access
        now = _layouts.inside_of(scene, strip, backend)
    except _layouts.LayoutError:
        return None
    framing = _ri.framing_from_inside(_ri.Inside(now["x"], now["y"], now["zoom"]), rect, sw, sh)
    return framing.u, framing.v


def _frame_part(scene: Any, strip: Any, kind: str, spot: tuple, auto_key: bool, keyed_at: list[int], notes: list[str],
                edge: list[int]) -> str:
    """Frame the picture inside *strip*, a part of a split, on the subject: a zoom out only when the subject's box does not fit
    inside the part at the zoom it has (the zoom is never raised), then the pans.  Returns ``"zoomed out to fit"`` or ``""``."""
    from . import reframe_layouts
    from . import subject_find as sf
    backend = reframe_layouts.BlenderBackend(scene)
    try:
        _layout_id, _index, rect, sw, sh = _layouts._inside_context(strip, backend, scene)         # pylint: disable=protected-access
        now = _layouts.inside_of(scene, strip, backend)
    except _layouts.LayoutError as ex:
        raise ReframeError("'{:s}' {:s}".format(strip.name, str(ex))) from None
    cx, cy, w, h = spot
    zoom_note = ""
    fit = sf.fit_zoom(kind, w, h, rect[2] - rect[0], rect[3] - rect[1], sw, sh, 1.0)         # the box itself, no composed margin
    if fit < now["zoom"] / 1.02:
        apply_reframe(scene, strip, "ZOOM_OUT", now["zoom"] / fit - 1.0, auto_key, keyed_at, notes)
        zoom_note = "zoomed out to fit"
        now = _layouts.inside_of(scene, strip, backend)
    want = _ri.inside_from_framing(_rl.Framing(cx, 1.0 - cy, now["zoom"]), rect, sw, sh)
    dx, dy = want.x - now["x"], want.y - now["y"]
    anchors = backend.anchors(strip) if not auto_key else {}
    if anchors:                                              # a keyed part moves as a whole: anchors at their edge stay
        stopped = 0
        for u, v, z in anchors.values():
            was = _ri.inside_from_framing(_rl.Framing(u, v, z), rect, sw, sh)
            stopped += int(abs(was.x + dx) > 1.0 + 1e-6 or abs(was.y + dy) > 1.0 + 1e-6)
        edge.append(stopped)
    _pan_to(scene, strip, dx, "RIGHT", "LEFT", auto_key, keyed_at, notes)
    _pan_to(scene, strip, dy, "UP", "DOWN", auto_key, keyed_at, notes)
    return zoom_note


def frame_subject(scene: Any, strip: Any, kind: str, spot: tuple, auto_key: bool = False, at: int | None = None) -> str:
    """Frame *strip* (a plain strip, a Reframe modifier's, or a part of a split) once on a subject of *kind* at *spot*
    (``subject_find.subject_spot``): the framing at the frame *at* (the current frame when ``None``: the frame the subject was
    looked for at) lands on it, no track is written.  Auto Keying off: an unkeyed framing is set, a keyed one moves as a whole
    (the Pan rule); on: frame *at* is keyed.  Returns what happened in a few words (``"moved the whole framing (3 keys)"``,
    ``"keyed at frame 12"``, ``"zoomed out to fit"``, ``"2 keys stopped at the edge"``, ``""``); ``ReframeError`` when the strip
    cannot take it."""
    keyed_at: list[int] = []
    notes: list[str] = []
    edge: list[int] = []
    extra = ""
    here = scene.frame_current
    if at is not None and int(at) != int(here):
        scene.frame_current = int(at)
    try:
        if _layouts.is_split_part(strip):
            extra = _frame_part(scene, strip, kind, spot, auto_key, keyed_at, notes, edge)
        else:
            _frame_plain(scene, strip, spot, auto_key, keyed_at, notes, edge)
    finally:
        if int(scene.frame_current) != int(here):
            scene.frame_current = here
    stopped = max(edge) if edge else 0
    said = [x for x in (_moved_note(notes), "keyed at frame {:d}".format(keyed_at[0]) if keyed_at else "", extra,
                        "{:d} key{:s} stopped at the edge".format(stopped, "" if stopped == 1 else "s") if stopped else "") if x]
    return "; ".join(said)


def _tell(msg: str) -> None:
    wm = bpy.context.window_manager
    if bpy.app.background or wm is None or not wm.windows:
        return

    def draw(self: Any, _context: Any) -> None:
        self.layout.label(text=msg)
    try:
        wm.popup_menu(draw, title="Coworker", icon='INFO')
    except Exception:  # pylint: disable=broad-exception-caught
        pass


# -- Operators -----------------------------------------------------------------------------

def _seq_poll(context: Any, cls: Any) -> bool:
    """The Sequencer's scene, with strips; else greyed out with the reason (#504)."""
    return _seq.poll(cls, context)


def follow_made(done: dict[str, Any], follow: str = "auto", layout: str = "auto") -> str:
    """Start Follow Subject on the strips Make Vertical just framed (``done``: its answer); the status line."""
    target = bpy.data.scenes.get(done["scene"])
    if target is None or target.sequence_editor is None:
        raise ReframeError("The vertical scene was not found.")
    found = target.sequence_editor.strips_all
    strips = [found[n] for n in done["added"] + done["kept"] + done["reset"] if n in found]
    return start_follow(target, strips, follow, layout)


MOTION_ITEMS = [("auto", "Automatic", "A subject that stays put is framed once with no keys; a subject that moves gets only the keys it needs"),
                ("static", "Always Static", "One framing at the subject's usual place, no keys"),
                ("follow", "Always Follow", "Keys that follow the subject, simplified to the ones the movement needs; small movements "
                 "(under 2 % of the frame, up to a quarter of it on a noisy track) are not followed")]


def _engine_notice(follow: str) -> str:
    """One line for the dialog: where the sampled pictures go."""
    if follow == "screen":
        return "Nothing is sent anywhere: only what moves is looked at."
    try:
        mode = str(bpy.context.preferences.addons[__package__].preferences.operating_mode)
    except (KeyError, AttributeError):
        mode = ""
    return reframe_follow.engine_notice(mode)


class BFACW_OT_make_vertical(Operator):
    """Make this edit vertical (9:16): every shot is framed and editable, Centre Crop (the strip's own crop, fast) or Blur Fill (a Reframe modifier)"""
    bl_idname = "bfacw.make_vertical"
    bl_label = "Make Vertical (9:16)"
    bl_description = agent_line(__doc__, "Follow Subject, if ticked, which needs a connected vision model")
    bl_options = {'REGISTER', 'UNDO'}

    mode: EnumProperty(name="Mode", items=_enum_items(MODES), default="CROP")  # type: ignore[valid-type]
    in_copy: BoolProperty(  # type: ignore[valid-type]
        name="In a Copy of the Scene", default=True,
        description="Make a vertical copy of the scene ('<name> Vertical') and switch the Sequencer to it, "
                    "so the 16:9 edit stays as it is")
    resolution: EnumProperty(name="Resolution", items=_enum_items(RESOLUTIONS), default="1080x1920")  # type: ignore[valid-type]
    reset: BoolProperty(  # type: ignore[valid-type]
        name="Reset Framing", default=False,
        description="Strips that already have a framing get a fresh one too "
                    "(otherwise they keep what you set)")
    follow: BoolProperty(  # type: ignore[valid-type]
        name="Follow Subject", default=False,
        description="Centre Crop only: look at a few frames per shot for the subject (a face, a person, what "
                    "changes on a screen, the pointer) and key the crop to follow it. Faces need a connected "
                    "vision-capable engine; what moves needs nothing")
    follow_kind: EnumProperty(  # type: ignore[valid-type]
        name="Find", items=[("auto", "Faces and Screen", "Faces and people when a vision model is connected, and what moves"),
                            ("face", "Faces Only", "Faces and people only (needs a connected vision model)"),
                            ("screen", "Screen Only", "What moves on screen and the pointer: no model, nothing is sent")],
        default="auto")
    subject_layout: EnumProperty(  # type: ignore[valid-type]
        name="Layout", items=[("auto", "Automatic", "Two crops, top and bottom, when two subjects are apart; else one"),
                              ("single", "One Crop", "One crop that follows the main subject"),
                              ("split", "Two Crops", "Top and bottom: each crop follows its own subject")],
        default="auto")

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _seq_poll(context, cls)

    def invoke(self, context: Any, _event: Any) -> set[str]:
        return context.window_manager.invoke_props_dialog(self, width=340)

    def draw(self, _context: Any) -> None:
        layout = self.layout
        layout.use_property_split = True
        layout.label(text="Frames every visible shot, not only the selection.", icon='INFO')
        layout.prop(self, "mode", expand=True)
        if self.mode == "CROP":
            layout.label(text="Centre Crop keeps the middle: pan off-centre subjects", icon='INFO')
            layout.label(text="(Strip > Reframe > Pan Left / Right ...) or tick Follow Subject.")
        layout.prop(self, "resolution")
        layout.prop(self, "in_copy")
        layout.prop(self, "reset")
        row = layout.row()
        row.active = self.mode == "CROP"
        row.prop(self, "follow")
        if self.follow and self.mode == "CROP":
            layout.prop(self, "follow_kind")
            layout.prop(self, "subject_layout")
            layout.label(text=_engine_notice(self.follow_kind), icon='INFO')
            if self.follow_kind != "screen":
                helper_llm.draw_line(layout, True)           # #757: what will happen with the Local model

    def execute(self, context: Any) -> set[str]:
        scene = sequencer_scene(context)
        try:
            done = make_vertical(scene, self.mode, self.in_copy, self.resolution, self.reset,
                                 window=context.window)
        except ReframeError as ex:
            self.report({'ERROR'}, str(ex))
            return {'CANCELLED'}
        parts = ["{:s} at {:d} x {:d}".format(done["scene"], *done["resolution"])]
        if done["added"] or done["reset"]:
            parts.append("{:d} shot(s) reframed".format(len(done["added"]) + len(done["reset"])))
        if done["kept"]:
            parts.append("{:d} kept their framing".format(len(done["kept"])))
        if done.get("left_alone"):
            parts.append("{:d} part(s) of a split left alone".format(len(done["left_alone"])))
        if done.get("captions", {}).get("message"):
            parts.append(done["captions"]["message"])
        # the scope and (Centre Crop, no Follow Subject) the pan hint go in the same status line (#541)
        extra = [done.get("scope", "")] + ([done["hint"]] if done.get("hint") and not self.follow else [])
        self.report({'INFO'}, "Make Vertical: " + ", ".join(parts) + ". " + " ".join(x for x in extra if x))
        if self.follow and self.mode == "CROP":
            try:
                self.report({'INFO'}, follow_made(done, self.follow_kind, self.subject_layout))
            except (ReframeError, reframe_follow.Unavailable) as ex:
                self.report({'WARNING'}, "Follow subject: {!s}".format(ex))
        return {'FINISHED'}


_ACTIONS = (
    ("LEFT", "Pan Left", "Pan the frame left (Offset X down)", 'TRIA_LEFT'),
    ("RIGHT", "Pan Right", "Pan the frame right (Offset X up)", 'TRIA_RIGHT'),
    ("UP", "Pan Up", "Pan the frame up (Offset Y up)", 'TRIA_UP'),
    ("DOWN", "Pan Down", "Pan the frame down (Offset Y down)", 'TRIA_DOWN'),
    ("ZOOM_IN", "Zoom In", "Zoom in", 'ZOOM_IN'),
    ("ZOOM_OUT", "Zoom Out", "Zoom out", 'ZOOM_OUT'),
    ("CROP", "Centre Crop", "Crop the shot to fill the frame", 'FULLSCREEN_ENTER'),
    ("BLUR_FILL", "Blur Fill", "Show the whole shot over a blurred copy of itself", 'MATFLUID'),
    ("RESET_FRAMING", "Reset Framing", "Centre the shot again with zoom 1 (removes its framing keyframes)",
     'LOOP_BACK'),
)


class BFACW_OT_reframe(Operator):
    """Change the framing of the selected strips: pan, zoom, Centre Crop, Blur Fill (also in Properties > Strip Modifiers)"""
    bl_idname = "bfacw.reframe"
    bl_label = "Reframe"
    bl_description = agent_line(__doc__)
    bl_options = {'REGISTER', 'UNDO'}

    action: EnumProperty(name="Action", items=_enum_items(_ACTIONS), default="RIGHT")  # type: ignore[valid-type]
    # SKIP_SAVE (#759): without it the step of the last click is the base of the next one (measured in Bforartists 5.2.3, the
    # property still reported not set: after a Shift click (0.025) the next plain click moved by 0.025, a Ctrl click after it
    # by 0.1).  So a Step set in the redo panel is not remembered for the next click either.
    step: FloatProperty(name="Step", default=0.1, min=0.01, max=1.0, options={"SKIP_SAVE"})  # type: ignore[valid-type]

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _seq_poll(context, cls)

    @classmethod
    def description(cls, _context: Any, properties: Any) -> str:
        """The tooltip of the action this button runs (#742): Pan Left, Zoom In, Centre Crop... each their own."""
        row = next((r for r in _ACTIONS if r[0] == getattr(properties, "action", "")), None)
        if row is None:
            return cls.__doc__ or ""
        text = row[2]
        if row[0] in ("CROP", "BLUR_FILL"):
            text += ". On a part of a split the strip becomes one picture again with this framing"
        elif row[0] in rr.PAN_ACTIONS or row[0] in rr.ZOOM_ACTIONS:
            text += ". " + rr.key_note(row[0]) + " " + rr.STEP_NOTE
        return agent_line(text)

    def invoke(self, context: Any, event: Any) -> set[str]:
        """Shift: a small step, Ctrl: a large one (#759), from the toolshelf, the sidebar and the menus alike; only for a pan
        or zoom, and not when the caller set ``step`` itself."""
        self._held = ""
        self._held_step = None
        if self.action in rr.PAN_ACTIONS or self.action in rr.ZOOM_ACTIONS:
            shift, ctrl = bool(getattr(event, "shift", False)), bool(getattr(event, "ctrl", False))
            if not self.properties.is_property_set("step"):
                self.step = rr.modified_step(self.step, shift, ctrl)
                self._held = rr.step_label(shift, ctrl)
                self._held_step = self.step              # (as the property stores it: the redo panel changes it)
        return self.execute(context)

    def execute(self, context: Any) -> set[str]:
        scene = sequencer_scene(context)
        strips = [s for s in scene.sequence_editor.strips_all if s.select and s.type in STRIP_TYPES]
        if not strips:
            self.report({'WARNING'}, "Select movie, image or scene strips to reframe.")
            return {'CANCELLED'}
        ed = scene.sequence_editor
        active = getattr(getattr(ed, "active_strip", None), "name", None)
        # the two parts of a split are connected strips: one click selects both, so the active one stands for its split
        names, _refused = _layouts.pick_parts(ed.strips_all, [s.name for s in strips], active)
        plain: list[str] = []
        parts: list[str] = []
        singles: list[str] = []
        refused: list[str] = []
        nothing: list[str] = []                          # Reset Framing on a strip that was never framed (#742)
        gone: set[str] = set()
        auto_key = auto_keying(scene)             # the record button of the Sequencer's own timeline: its scene's flag (#745)
        keyed: list[int] = []
        notes: list[str] = []
        for name in names:
            s = ed.strips_all.get(name)
            if s is None or name in gone:                  # made one picture with its partner a moment ago
                continue
            part = _layouts.is_split_part(s)
            label = _layouts.part_label(s) if part else name
            base = (_layouts.tag_of(s) or {}).get("group") or name
            if part and self.action in {"CROP", "BLUR_FILL"}:
                partner = _layouts.find_partner(ed.strips_all, s)
                gone.update([partner.name] if partner is not None else [])
            try:
                result = apply_reframe(scene, s, self.action, self.step, auto_key, keyed, notes)
            except ReframeError as ex:                  # each strip by its own rule; the others go on
                refused.append(str(ex))
                continue
            if result == "none":
                nothing.append(name)
            elif result == "single":
                singles.append(base)
            elif part:
                parts.append(label)
            else:
                plain.append(name)
        if not (plain or parts or singles) and nothing and not refused:
            self.report({'WARNING'}, "Nothing to reset: the selected strips were never framed.")
            return {'CANCELLED'}
        if not (plain or parts or singles):
            self.report({'ERROR'}, refused[0] if len(refused) == 1 else "{:s} (and {:d} more)".format(refused[0], len(refused) - 1))
            return {'CANCELLED'}
        label = next((a[1] for a in _ACTIONS if a[0] == self.action), self.action)
        held, held_step = getattr(self, "_held", ""), getattr(self, "_held_step", None)
        # the word belongs to the click: not once the redo panel changed the Step or the action
        if held and held_step is not None and self.action in (rr.PAN_ACTIONS | rr.ZOOM_ACTIONS)                 and abs(self.step - held_step) < 1e-9:
            label += " ({:s})".format(held)
        pieces = []
        if plain:
            pieces.append("{:s}: {:d} strip{:s}".format(label, len(plain), "" if len(plain) == 1 else "s"))
        if parts:
            pieces.append("{:s}: {:s}".format(label, ", ".join(parts)))
        for base in singles:
            pieces.append("'{:s}' is one picture again ({:s})".format(base, label))
        line = "; ".join(pieces)
        if keyed:
            line += ", keyed at frame {:d}".format(keyed[-1]) if len(set(keyed)) == 1 else ", keyed"
        for note in dict.fromkeys(notes):
            line += "; " + note
        if refused:
            line += ". Not changed: " + refused[0] + (" (and {:d} more)".format(len(refused) - 1) if len(refused) > 1 else "")
        self.report({'WARNING'} if refused else {'INFO'}, line)
        return {'FINISHED'}


class BFACW_OT_reframe_follow_subject(Operator):
    """Key the crop so the frame follows the subject: looks at a few frames of each selected shot for a face, a person, what moves on the screen or the pointer"""
    bl_idname = "bfacw.reframe_follow_subject"
    bl_label = "Follow Subject"
    bl_description = model_line(
        "Key the crop so the frame follows the subject: looks at a few frames of each selected shot for a face, a "
        "person, what moves on the screen or the pointer",
        "Faces need a vision model: a Remote one, or Coworker started with a Local one that can see. What moves "
        "needs none.")
    bl_options = {'REGISTER', 'UNDO'}

    follow_kind: EnumProperty(  # type: ignore[valid-type]
        name="Find", items=[("auto", "Faces and Screen", "Faces and people when a vision model is connected, and what moves"),
                            ("face", "Faces Only", "Faces and people only (needs a connected vision model)"),
                            ("screen", "Screen Only", "What moves on screen and the pointer: no model, nothing is sent")],
        default="auto")
    subject_layout: EnumProperty(  # type: ignore[valid-type]
        name="Layout", items=[("single", "One Crop", "One crop that follows the main subject"),
                              ("auto", "Automatic", "Two crops, top and bottom, when two subjects are apart; else one"),
                              ("split", "Two Crops", "Top and bottom: each crop follows its own subject")],
        default="single")
    motion: EnumProperty(  # type: ignore[valid-type]
        name="Motion", items=MOTION_ITEMS, default="auto")

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _seq_poll(context, cls)

    def invoke(self, context: Any, _event: Any) -> set[str]:
        return context.window_manager.invoke_props_dialog(self, width=340)

    def draw(self, _context: Any) -> None:
        layout = self.layout
        layout.use_property_split = True
        layout.prop(self, "follow_kind")
        layout.prop(self, "subject_layout")
        layout.prop(self, "motion")
        layout.label(text=_engine_notice(self.follow_kind), icon='INFO')
        if self.follow_kind != "screen":
            helper_llm.draw_line(layout, True)               # #757: what will happen with the Local model

    def execute(self, context: Any) -> set[str]:
        scene = sequencer_scene(context)
        strips = [s for s in scene.sequence_editor.strips_all if s.select and s.type in STRIP_TYPES]
        framed = frame_unframed(scene, strips)
        first = ("Centre Crop added to {:s} first. ".format(", ".join(framed[:3]) + (", ..." if len(framed) > 3 else ""))
                 if framed else "")
        try:
            self.report({'INFO'}, first + start_follow(scene, strips, self.follow_kind, self.subject_layout, None, self.motion))
        except (ReframeError, reframe_follow.Unavailable) as ex:
            self.report({'WARNING'}, first + str(ex))
            return {'FINISHED'} if framed else {'CANCELLED'}       # the Centre Crop stays: one undo step with it
        return {'FINISHED'}


class BFACW_OT_reframe_frame_subject(Operator):
    """Find the subject near the current frame and frame it once; no keys"""
    bl_idname = "bfacw.reframe_frame_subject"
    bl_label = "Frame Subject"
    bl_description = model_line(
        "Find the subject near the current frame and frame it once; no keys. Asks the Local model for faces when it is running.",
        "Faces need the Local model running and able to see; without it what moves on screen is used, which needs none.")
    bl_options = {'REGISTER'}          # the undo step is pushed when the framing is written, and not when nothing was found

    follow_kind: EnumProperty(  # type: ignore[valid-type]
        name="Find", items=[("auto", "Faces and Screen", "Faces and people when a vision model is connected, and what moves"),
                            ("face", "Faces Only", "Faces and people only (needs a connected vision model)"),
                            ("screen", "Screen Only", "What moves on screen and the pointer: no model, nothing is sent")],
        default="auto")

    @classmethod
    def poll(cls, context: Any) -> bool:
        return _seq_poll(context, cls)

    def draw(self, _context: Any) -> None:
        self.layout.use_property_split = True
        self.layout.prop(self, "follow_kind")

    def execute(self, context: Any) -> set[str]:
        from . import reframe_subjects
        scene = sequencer_scene(context)
        strips = [s for s in scene.sequence_editor.strips_all if s.select and s.type in STRIP_TYPES]
        try:                                  # a strip never framed gets its Centre Crop when a subject was found, not before
            self.report({'INFO'}, reframe_subjects.start_frame(scene, strips, self.follow_kind, auto_keying(scene)))
        except (ReframeError, reframe_follow.Unavailable) as ex:
            self.report({'WARNING'}, str(ex))
            return {'CANCELLED'}
        return {'FINISHED'}


class BFACW_OT_reframe_follow_stop(Operator):
    """Stop the running Follow Subject after the sample it is on; nothing is keyed"""
    bl_idname = "bfacw.reframe_follow_stop"
    bl_label = "Stop Follow Subject"
    bl_description = agent_line(__doc__)
    bl_options = {'REGISTER'}

    @classmethod
    def poll(cls, _context: Any) -> bool:
        from . import reframe_subjects
        return bool(reframe_subjects.progress())

    def execute(self, _context: Any) -> set[str]:
        from . import reframe_subjects
        reframe_subjects.cancel()
        return {'FINISHED'}


class BFACW_MT_reframe(Menu):
    """Strip > Reframe: drawn from the one list of Reframe entries (``wand/reframe_entries.py``), so it carries the same
    names and icons as the toolshelf panel (#742)."""
    bl_idname = "BFACW_MT_reframe"
    bl_label = "Reframe"

    def draw(self, context: Any) -> None:
        from . import reframe_layouts
        reframe_layouts.draw_menu(self.layout, context, "reframe")


_CLASSES = (BFACW_OT_make_vertical, BFACW_OT_reframe, BFACW_OT_reframe_follow_subject, BFACW_OT_reframe_frame_subject,
            BFACW_OT_reframe_follow_stop, BFACW_MT_reframe)
# Make Vertical and the Reframe menu are drawn by wand.sequencer's Coworker section of the
# Strip menu and its Video panel (one place for every Coworker video tool, each once).
_MENUS: tuple = ()
_HOOKED: list[tuple[Any, Any]] = []


# workspace name -> the scene its Sequencer showed before Make Vertical switched it to a copy.
_SHOWN_BEFORE: dict[str, str] = {}


@bpy.app.handlers.persistent
def _after_undo(*_args: Any) -> None:
    """Ctrl+Z after Make Vertical (copy) removes the copy; show the 16:9 edit again
    instead of an empty Sequencer."""
    if not _SHOWN_BEFORE:
        return
    for ws in bpy.data.workspaces:
        name = _SHOWN_BEFORE.get(ws.name)
        if name and getattr(ws, "sequencer_scene", True) is None:
            scene = bpy.data.scenes.get(name)
            if scene is not None:
                ws.sequencer_scene = scene


_UNDO_HANDLERS = ("undo_post", "redo_post")


def register() -> None:
    for kind in _UNDO_HANDLERS:
        handlers = getattr(bpy.app.handlers, kind)
        if _after_undo not in handlers:
            handlers.append(_after_undo)
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    for name, draw in _MENUS:
        menu = getattr(bpy.types, name, None)
        if menu is not None:
            menu.append(draw)
            _HOOKED.append((menu, draw))
    from . import reframe_layouts           # #606: Reframe layouts
    reframe_layouts.register()
    from . import reframe_zoom              # #542: Zoom To a region
    reframe_zoom.register()
    from . import reframe_subjects          # #694: a file load ends a Follow Subject run
    reframe_subjects.register()


def unregister() -> None:
    from . import reframe_layouts, reframe_zoom
    reframe_zoom.unregister()
    reframe_layouts.unregister()
    for menu, draw in _HOOKED:
        try:
            menu.remove(draw)
        except (ValueError, RuntimeError):
            pass
    _HOOKED.clear()
    for kind in _UNDO_HANDLERS:
        handlers = getattr(bpy.app.handlers, kind)
        while _after_undo in handlers:
            handlers.remove(_after_undo)
    from . import reframe_subjects
    reframe_subjects.unregister()
    for cls in reversed(_CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except RuntimeError:
            pass
