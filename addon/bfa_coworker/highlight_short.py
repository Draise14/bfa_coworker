# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Highlights H5 (#615), Make Short: a pick becomes a ready-to-render vertical scene.

The long edit is never touched.  The short is a **copy of the scene** (``reframe.copy_scene``, the method Make
Vertical uses) whose frame range is the pick, with the borders in the pauses.  Its strips are **trimmed to the pick
plus a handle of 2 s on each side** (#694; ``short_plan.HANDLE_SECONDS``), and what lies outside is removed from the
copy: a short that kept the whole 2-hour strips made Auto Captions caption 2 hours and every scene cost gigabytes
(#695).  The handles let the artist drag the range a little; the short keeps its place on the timeline (it does not
move to frame 1: captions, the hook, Remove Silences and the render range all work with the frames as they are).
The operator runs as one undo step, so one undo removes the whole short.

The polish chain, each step optional and each an existing tool, limited to the range:

1. **Remove Silences** (``frame_range`` mode, tighter settings than for a long edit);
2. **Make Vertical** inside the short (9:16, not a second copy), the layout the kind of video suggests;
3. **Auto Captions** in the style last used, for the speech inside the range;
4. a **hook title** over the first three seconds (a text strip, the pick's hook line).

Then the **output preset**: an MP4 file, H.264 video and AAC sound, named after the short, next to the .blend.
Rendering stays the artist's click.  One report line per step; a step that cannot run says why and the chain goes on.

The decisions (names, borders, settings, file name) are ``short_plan.py`` (no ``bpy``).  Highlight picks stay as
they are; Trim to Range (cut the short down to its range) is a follow-up.
"""

from __future__ import annotations

__all__ = (
    "ShortError",
    "build",
    "make_short",
)

import os
import tempfile
from typing import Any

import bpy  # pylint: disable=import-error

from . import highlight_picks as hp
from . import highlight_picks_ops as ops
from . import reframe
from . import scene_reader_ops
from . import short_plan as sp
from .wand import prefetch as _prefetch
from .wand import sequencer as _wand


class ShortError(Exception):
    """The short can't be built (nothing was changed, or the half-made copy was taken away again)."""


def _fps(scene: Any) -> float:
    return scene.render.fps / (scene.render.fps_base or 1.0)


def _media(ed: Any, first: int, end: int) -> list[Any]:
    """The sound and movie strips (top level, not muted) that play inside the frames ``first..end``."""
    return [s for s in ed.strips if s.type in ("SOUND", "MOVIE") and not s.mute
            and s.right_handle > first and s.left_handle < end]


def _show(window: Any, scene: Any, short: Any) -> None:
    """Make the Sequencer of *window* show *short* (the way Make Vertical does, and its undo handler too)."""
    if window is None:
        return
    ws = getattr(window, "workspace", None)
    if ws is not None:
        if window.scene == scene:
            window.scene = short
        ws.sequencer_scene = short
        reframe._SHOWN_BEFORE[ws.name] = scene.name       # pylint: disable=protected-access
    else:
        window.scene = short


# -- the steps -------------------------------------------------------------------------------------

def _trim(short: Any, first: int, last: int) -> str:
    """Cut the short's strips to the pick and the handles; what lies outside goes from the short (not the long edit).
    Returns the report line."""
    ed = short.sequence_editor
    handle = sp.handle_frames(_fps(short))
    plan = sp.trim_plan([(s.name, int(s.left_handle), int(s.right_handle)) for s in ed.strips], first, last, handle)
    before = {name for name, _a, _l, _r in plan}
    # Blender's strips.remove() also removes every effect (Cross, Wipe, Glow, ...) whose input goes, so a strip is
    # looked up by name each time and skipped when it is already gone; those count as removed too.  An effect that
    # crosses a border is kept and cut like any strip (its inputs are cut with it); one whose inputs go, goes.
    for name, action, _l, _r in plan:
        if action == "remove":
            strip = ed.strips.get(name)
            if strip is not None:
                _prefetch.remove_strips(ed.strips, [strip])
    trimmed = 0
    for name, action, left, right in plan:
        strip = ed.strips.get(name) if action == "trim" else None
        if strip is None:
            continue
        try:
            if left > int(strip.left_handle):
                strip.left_handle = left
            if right < int(strip.right_handle):
                strip.right_handle = right
        except (AttributeError, TypeError, ValueError, RuntimeError):
            pass                     # an effect's ends follow its inputs: they were cut, so it is cut with them
        trimmed += 1
    after = {s.name for s in ed.strips}
    gone = sorted(before - after)
    removed, kept = len(gone), len(after & before)
    if gone:
        try:                        # the animation of the removed strips (the long edit is often captioned already)
            from . import captions_ops
            captions_ops._drop_fcurves(short, gone)     # pylint: disable=protected-access
        except Exception:  # pylint: disable=broad-exception-caught
            pass
    return sp.step_line("Trim", "done", "{:d} strip{:s} kept ({:d} cut at the ends), {:d} outside removed; handles of {:.0f} s on "
                        "each side, drag the range's ends to use them".format(
                            kept, "" if kept == 1 else "s", trimmed, removed, handle / _fps(short)))


def _silences(short: Any, first: int, last: int) -> tuple[str, int]:
    """Remove Silences inside the range.  ``(report line, frames removed)``."""
    names = [s.name for s in _media(short.sequence_editor, first, last + 1)]
    if not names:
        return sp.step_line("Remove Silences", "skipped", "no sound in the range"), 0
    out = _wand.remove_silences(short, sp.SILENCES, names, ripple=True, update_end=False, context=bpy.context,
                                report_progress=True, frame_range=(first, last + 1),
                                max_share=sp.SILENCES_MAX_SHARE, min_keep_s=sp.SILENCES_MIN_KEEP_S)
    if out["status"] == "too_much":
        # A pick shorter than SILENCES_MIN_KEEP_S refuses every cut (less than that would stay).  make_short shows
        # this line as a warning (sp.TOO_MUCH): the artist should know the polish did not happen.
        return sp.step_line("Remove Silences", "skipped", "{:s}: the short keeps the whole pick. If people speak there, "
                            "their sound may be below {:.0f} dB: try Remove Silences by hand with a lower threshold.{:s}".format(
                                out["message"], sp.SILENCES[0], out.get("unread", ""))), 0
    if out["status"] == "ok":
        return sp.step_line("Remove Silences", "done", out["message"].replace(" from the edit", "")), int(out["frames_removed"])
    if out["status"] == "nothing":
        return sp.step_line("Remove Silences", "skipped", "no pause long enough to remove"), 0
    if out.get("changed"):
        raise ShortError(out["message"])
    return sp.step_line("Remove Silences", "failed", out["message"]), 0


def _vertical(short: Any, kind: str) -> str:
    mode = sp.layout_for(kind)
    try:
        done = reframe.make_vertical(short, mode, in_copy=False, resolution="1080x1920")
    except reframe.ReframeError as ex:
        return sp.step_line("Make Vertical", "failed", str(ex))
    count = len(done["added"]) + len(done["converted"]) + len(done["reset"]) + len(done["kept"])
    return sp.step_line("Make Vertical", "done", "9:16, {:s}, {:d} strip{:s}".format(
        "Blur Fill" if mode == "BLUR_FILL" else "Centre Crop", count, "" if count == 1 else "s"))


def _last_caption_style(*scenes: Any) -> str:
    """The style Auto Captions was last run with (the memory it keeps on the scene, the same for Auto Captions and Make
    Captions; the first of *scenes* that has one), else Clean."""
    from . import captions
    from . import captions_memory
    for scene in scenes:
        try:
            style = captions_memory.MEMORY.recall(scene).get("style")
        except (AttributeError, TypeError, RuntimeError):
            continue
        if isinstance(style, str) and captions.style_key(style) == style:
            return style
    return "CLEAN"


def _captions(short: Any, first: int, last: int, source: Any = None) -> str:
    from . import captions_ops
    sources = _media(short.sequence_editor, first, last + 1)
    if not sources:
        return sp.step_line("Auto Captions", "skipped", "no sound in the range")
    style = _last_caption_style(source, short)
    try:
        result = captions_ops.add_captions(short, sources, style=style, frame_range=(first, last + 1))
    except captions_ops.CaptionsError as ex:
        return sp.step_line("Auto Captions", "failed", str(ex))
    return sp.step_line("Auto Captions", "done", "{:d} caption line{:s}, {:s}".format(
        result["lines_created"], "" if result["lines_created"] == 1 else "s", result.get("style", style)))


# What the hook title takes from the short's captions (#694): the font and the conventions of the look.  Not the colour,
# the size, the place or the animation: those are the title's own.
_CAPTION_LOOK = ("use_bold", "use_italic", "use_outline", "outline_color", "outline_width", "use_shadow", "shadow_color",
                 "shadow_offset", "shadow_angle", "shadow_blur", "use_box", "box_color", "box_margin", "box_roundness")


def _hook_measure(font: Any, bold: bool) -> Any:
    """``measure(text, px)`` in the title's font (bold as the strip draws it), or None when it can't be measured."""
    from . import captions
    from . import captions_ops
    try:
        base = captions_ops._measure(font or captions_ops._font())      # pylint: disable=protected-access
        if base is None or not bold:
            return base
        face = font or captions_ops._font()                              # pylint: disable=protected-access
        return captions.bold_measure(base, captions.font_family(face.filepath if face is not None else ""))
    except Exception:  # pylint: disable=broad-exception-caught
        return None


def _font_usable(font: Any) -> bool:
    """Whether *font* is a font Blender can draw with: Blender's built-in one, or a file that is there."""
    if font is None:
        return False
    path = str(getattr(font, "filepath", "") or "")
    if path.startswith("<builtin"):
        return True
    try:
        return os.path.isfile(bpy.path.abspath(path))
    except (AttributeError, TypeError, ValueError):
        return False


def _hook(short: Any, pick: dict[str, Any], first: int, last: int, with_captions: bool = True,
          exclude: Any = frozenset()) -> str:
    """The hook title: a text strip over the first three seconds, in the upper part of the frame.  At most three lines, sized
    to fit the frame (``short_plan.fit_hook``), in the font of the captions Make Short added when it added some (#694).
    *exclude*: names of caption strips that were there before the captions step (the long edit's, kept in the handles):
    they are not the short's captions.  A title with a character Inter may not have (CJK, emoji) gets no explicit
    font, so that Blender's fallback fonts draw it, and its width is estimated."""
    text = sp.hook_text(pick)
    if not text:
        return sp.step_line("Hook Title", "skipped", "the pick has no hook line")
    from . import captions_ops
    ed = short.sequence_editor
    a, b = sp.hook_frames(_fps(short), first, last)
    try:
        caption = next((c for c in captions_ops.caption_lines(short) if c.name not in exclude), None) if with_captions else None
    except Exception:  # pylint: disable=broad-exception-caught
        caption = None
    bold = bool(getattr(caption, "use_bold", True)) if caption is not None else True
    covered = sp.font_covers(text)
    font = None
    own_font = False
    if covered:
        font = getattr(caption, "font", None) if caption is not None else None
        if font is not None and not _font_usable(font):
            font = None
        own_font = font is not None
        if font is None:
            font = captions_ops._font()       # pylint: disable=protected-access  # Blender's bundled Inter: what the captions use by default, and what is measured
    fit = sp.fit_hook(text, short.render.resolution_x, short.render.resolution_y,
                      _hook_measure(font, bold) if covered else None, bold)
    channel = min(128, max((s.channel for s in ed.strips), default=0) + 1)
    strip = ed.strips.new_effect("Hook Title", 'TEXT', channel, a, length=max(1, b - a))
    strip.text = fit["text"]
    props = [("font_size", fit["size"]), ("color", (1.0, 1.0, 1.0, 1.0)),
             ("use_outline", True), ("outline_color", (0.0, 0.0, 0.0, 1.0)), ("outline_width", 0.12),
             ("use_bold", True), ("location", (0.5, 0.78)), ("anchor_x", "CENTER"), ("anchor_y", "CENTER"),
             ("alignment_x", "CENTER"), ("wrap_width", 1.0)]       # the lines are broken by fit_hook; wrap_width 1.0 is only a safety net
    if caption is not None:
        props += [(key, getattr(caption, key)) for key in _CAPTION_LOOK if hasattr(caption, key)]
    if font is not None:
        props.append(("font", font))
    for key, value in props:
        try:
            setattr(strip, key, value)
        except (AttributeError, TypeError, ValueError):
            pass                     # a Blender build without that property: the default stays
    strip.select = False
    if not covered:
        which = "no explicit font, so Blender's fallback fonts draw the characters"
    elif own_font:
        which = "in the font of the captions"
    else:
        which = "in Blender's bundled font"
    how = "{:d} line{:s} at {:d} px{:s}, {:s}".format(
        len(fit["lines"]), "" if len(fit["lines"]) == 1 else "s", fit["size"], ", shortened" if fit["shortened"] else "", which)
    return sp.step_line("Hook Title", "done", "\"{:s}\" over the first {:.0f} s ({:s})".format(
        " / ".join(fit["lines"]), (b - a) / _fps(short), how))


def _caption_names(short: Any) -> frozenset:
    """The names of the caption strips already in *short* (the long edit's, cut to the pick and its handles)."""
    try:
        from . import captions_ops
        return frozenset(c.name for c in captions_ops.caption_lines(short))
    except Exception:  # pylint: disable=broad-exception-caught
        return frozenset()


def output_preset(short: Any, name: str) -> str:
    """MP4, H.264 video, AAC sound, named after the short, next to the .blend.  Returns the report line."""
    r = short.render
    if hasattr(r.image_settings, "media_type"):          # Blender 5: video is a media type of its own first
        r.image_settings.media_type = 'VIDEO'
    r.image_settings.file_format = 'FFMPEG'
    ff = r.ffmpeg
    ff.format = 'MPEG4'
    ff.codec = 'H264'
    ff.audio_codec = 'AAC'
    for key, value in (("constant_rate_factor", 'MEDIUM'), ("ffmpeg_preset", 'GOOD'), ("audio_channels", 'STEREO'),
                       ("audio_mixrate", 48000), ("audio_bitrate", 192), ("pixel_format", 'YUV420P')):
        try:
            setattr(ff, key, value)
        except (AttributeError, TypeError, ValueError):
            pass
    r.use_file_extension = True
    file_name = sp.file_stem(name) + ".mp4"
    if bpy.data.filepath:
        r.filepath = "//" + file_name                    # relative: it follows the .blend when that is moved
        where = "next to the .blend"
    else:
        r.filepath = sp.output_path(tempfile.gettempdir(), name)
        where = "in the temp folder (the .blend is not saved yet: set the folder in Output properties)"
    return sp.step_line("Output", "done", "MP4, H.264 + AAC, {:s}, {:s}".format(file_name, where))


# -- the whole -------------------------------------------------------------------------------------

def build(scene: Any, pick: dict[str, Any], steps: dict[str, bool], window: Any = None) -> dict[str, Any]:
    """Make the short for *pick* (a stored pick that is placed, state ``ok``) from *scene*.

    *steps*: ``silences``, ``vertical``, ``captions``, ``hook``.  Returns ``{"scene", "first", "last", "lines"}``.
    Raises :class:`ShortError` (and leaves nothing behind) when the short can't be made.  No undo step of its own:
    the operator's is the one that removes it."""
    ed = scene.sequence_editor
    if ed is None:
        raise ShortError("This scene has no strips.")
    if len(ed.meta_stack):
        raise ShortError("Leave the meta strip first (Tab): a short is made from the top level of the edit.")
    problem = sp.range_problem(pick["start"], pick["end"], scene.frame_start, scene.frame_end)
    if problem:
        raise ShortError(problem)
    before = ops.edit_signature(scene)
    try:
        got = scene_reader_ops.read(scene)
    except Exception as ex:  # pylint: disable=broad-exception-caught
        raise ShortError("Couldn't read the edit's speech: {!s}".format(ex)) from ex
    prev_end, next_start = sp.neighbours(got["sentences"], pick["start"], pick["end"])
    first, last = sp.borders(pick["start"], pick["end"], prev_end, next_start, _fps(scene),
                             scene.frame_start, scene.frame_end)
    store = ops.load(scene)
    name = sp.short_name(sp.next_number([s.name for s in bpy.data.scenes]), pick["title"])
    short = reframe.copy_scene(scene, name, {sp.TAG_FROM: scene.name, sp.TAG_WORDS: sp.tag(scene.name, pick)})
    try:
        for key in (hp.PROP, reframe.VERTICAL_TAG):          # what a short does not inherit
            if key in short:
                del short[key]
        mine = set(store.get("markers") or [])
        for m in [m for m in short.timeline_markers if m.name in mine]:
            short.timeline_markers.remove(m)
        short.use_preview_range = False
        short.frame_start, short.frame_end, short.frame_current = first, last, first
        lines = ["Range: frames {:d}-{:d} of '{:s}', {:.0f} s ({:s} to {:s})".format(
            first, last, scene.name, (last - first + 1) / _fps(scene), hp.clock(first - scene.frame_start, _fps(scene)),
            hp.clock(last + 1 - scene.frame_start, _fps(scene)))]
        lines.append(_trim(short, first, last))
        if steps.get("silences"):
            line, removed = _silences(short, first, last)
            last -= removed
            short.frame_end = last
            lines.append(line)
        if steps.get("vertical"):
            lines.append(_vertical(short, pick.get("kind", "")))
        captioned = False
        before_captions = _caption_names(short)
        if steps.get("captions"):
            lines.append(_captions(short, first, last, scene))
            captioned = lines[-1].startswith("Auto Captions: done")
        if steps.get("hook"):
            lines.append(_hook(short, pick, first, last, captioned, before_captions))
        lines.append(output_preset(short, name))
    except Exception:
        _discard(short)
        raise
    if ops.edit_signature(scene) != before:
        lines.append("Warning: the long edit's strips changed while the short was made. Press Ctrl+Z.")
    _show(window, scene, short)
    lines = lines + [m for m in (got.get("report") or {}).get("messages", []) if m.startswith("Not transcribed")]
    return {"scene": short, "first": first, "last": last, "lines": lines}


def _discard(short: Any) -> None:
    try:
        bpy.data.scenes.remove(short)
    except (RuntimeError, ReferenceError):
        pass


def make_short(op: Any, scene: Any, pick: dict[str, Any]) -> set[str]:
    """What the Make Short button does (``highlight_picks_ops``): the steps are the operator's switches."""
    steps = {k: bool(getattr(op, k, True)) for k in ("silences", "vertical", "captions", "hook")}
    try:
        got = build(scene, pick, steps, getattr(bpy.context, "window", None))
    except ShortError as ex:
        op.report({'ERROR'}, str(ex))
        return {'CANCELLED'}
    except Exception as ex:  # pylint: disable=broad-exception-caught
        op.report({'ERROR'}, "Make Short stopped: {!s}".format(ex))
        return {'CANCELLED'}
    for line in got["lines"]:
        if "failed" in line or line.startswith("Warning") or sp.TOO_MUCH in line:
            op.report({'WARNING'}, line)
        else:
            op.report({'INFO'}, line)
    ops._redraw()      # pylint: disable=protected-access
    return {'FINISHED'}
