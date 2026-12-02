# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Reframe layouts on strips (#606): build a layout on the picture strips asked for, replacing the
earlier one, swap a split's two crops, and put a part back to its default crop.  Free of ``bpy``:
what needs Blender (strip duplicates, the Reframe modifier, removing strips with the prefetch
stopped, Follow Subject) is a *backend* object the caller passes; the geometry is
``reframe_layout``.

Every picture strip carries the layout it is in as a tag (``coworker_layout``): ``layout`` (the
id), ``part`` (0 = the strip itself, the top part; 1 = its duplicate, the bottom one), ``group``
(the name of the part-0 strip when the layout was made) and ``partner`` (the other part's name).
A strip without a tag but with the Reframe modifier is Make Vertical's: Centre Crop, or Blur Fill.

Changing a layout always starts from a clean strip: the partner strip is removed, the Reframe
modifier and its Follow Subject keys, the crop and the transform are cleared, then the new layout
is built.  So going through every layout and back leaves exactly what the last one gives directly.

A strip reference is never kept across a call that adds or removes strips (a freed strip read
from Python crashes Blender): groups are collected as names and each strip is looked up again.

A cut (Remove Silences, Edit by Transcript) cuts every strip at the level alike, so the two parts
are cut together; the pieces keep the tag, and a piece's partner is the strip of the same group,
the other part, over the same frames (:func:`find_partner`), not the name it had before the cut.
"""

from __future__ import annotations

__all__ = (
    "PICTURE_TYPES",
    "TAG",
    "Backend",
    "LayoutError",
    "apply_layout",
    "current_layout",
    "find_partner",
    "free_channel",
    "is_split_part",
    "layouts_of",
    "nudge_inside",
    "part_label",
    "pick_parts",
    "partners_of",
    "plan_channel",
    "inside_of",
    "key_inside",
    "reset_framing",
    "set_inside",
    "swap_parts",
    "tag_of",
    "zoom_inside",
)

from typing import Any, Callable

from . import reframe_inside as ri
from . import reframe_layout as rl
from . import reframe_rule as rr

TAG = "coworker_layout"
NOW = "coworker_framing_now"          # the framing a part was last given by Frame Inside, with the transform it produced (#741)
PICTURE_TYPES = frozenset({"MOVIE", "IMAGE", "SCENE"})
PARTNER_SUFFIX = " (bottom)"
MAX_CHANNEL = 128
FOLLOW_KEYED = "is keyed to follow a subject: Reset Framing first, then frame it"
NEEDS_SUBJECTS = "needs subject finding (coming)"


class LayoutError(Exception):
    """A reason the layout can't be built or can't start (shown to the artist as it is)."""


class Backend:
    """What the Blender side provides.  The methods raise ``LayoutError`` with the reason on failure."""

    def source_size(self, strip: Any) -> tuple[int, int]:
        raise NotImplementedError

    def canvas_size(self, scene: Any) -> tuple[int, int]:
        raise NotImplementedError

    def duplicate(self, strips: Any, strip: Any, name: str, channel: int) -> Any:
        """A second strip of the same source and timing on *channel* (no audio)."""
        raise NotImplementedError

    def remove(self, strips: Any, doomed: list) -> None:
        raise NotImplementedError

    def shift_channels(self, strips: Any, first: int) -> None:
        """Move every strip on channel *first* and above up by one channel (top one first), the whole level."""
        raise NotImplementedError

    def split_problem(self, strip: Any) -> str:
        """Why *strip* can't be copied exactly to a second part ("" when it can)."""
        return ""

    def align(self, strips: Any, top: Any, partner: Any) -> None:
        """Put *partner* over exactly the frames of *top* (content start and both handles)."""
        raise NotImplementedError

    def modifier_state(self, strip: Any) -> dict | None:
        """``None`` without the Reframe modifier, else ``{"blur": bool, "keyed": bool}``."""
        raise NotImplementedError

    def clear_modifier(self, scene: Any, strip: Any) -> None:
        """Take the Reframe modifier and its keys off *strip*."""
        raise NotImplementedError

    def make_full(self, scene: Any, strip: Any, mode: str) -> None:
        """Give *strip* a fresh Reframe modifier in *mode* (``CROP`` / ``BLUR_FILL``)."""
        raise NotImplementedError

    def reset_full(self, scene: Any, strip: Any) -> None:
        """Back to the centred framing, keys removed (the modifier's Reset Framing)."""
        raise NotImplementedError

    def start_tracking(self, scene: Any, strips: list) -> str:
        """Start Follow Subject on *strips*; the status line, or ``LayoutError`` with the reason."""
        raise NotImplementedError

    def clear_keys(self, scene: Any, strip: Any) -> None:
        """Take the crop and transform keys (a Track All part's) off *strip*, and its Frame Inside anchors;
        nothing to do where there are none."""

    # Frame Inside (#625)
    def anchors(self, strip: Any) -> dict[int, tuple[float, float, float]]:
        """The artist's Frame Inside keys on *strip*: ``frame -> (u, v, zoom)``."""
        return {}

    def has_keys(self, scene: Any, strip: Any) -> bool:
        """Whether *strip*'s crop or transform carries keys of any kind."""
        return False

    def key_part(self, scene: Any, strip: Any, anchors: dict[int, tuple[float, float, float]],
                 parts: list[tuple[int, rl.Part]]) -> None:
        """Replace *strip*'s keys by one key per ``(frame, part)`` of *parts* and remember *anchors*."""
        raise NotImplementedError

    def set_active(self, scene: Any, strip: Any) -> None:
        """Make *strip* the active strip (a split leaves both parts selected: the top part is the active one, #741)."""

    def current_frame(self, scene: Any) -> int:
        return 1


# -- tags ----------------------------------------------------------------------------------

def tag_of(strip: Any) -> dict | None:
    """The strip's layout tag as a plain dict, or ``None``."""
    try:
        raw = strip.get(TAG)
    except (AttributeError, TypeError):
        return None
    if raw is None or not hasattr(raw, "get"):
        return None
    layout_id = str(raw.get("layout", ""))
    if not layout_id:
        return None
    return {"layout": layout_id, "part": int(raw.get("part", 0) or 0), "group": str(raw.get("group", "")),
            "partner": str(raw.get("partner", ""))}


def _write_tag(strip: Any, layout_id: str, part: int, group: str, partner: str) -> None:
    strip[TAG] = {"layout": layout_id, "part": int(part), "group": group, "partner": partner}


def _clear_tag(strip: Any) -> None:
    try:
        del strip[TAG]
    except (KeyError, TypeError, AttributeError):
        pass


def _span(strip: Any) -> tuple[int, int]:
    return int(strip.left_handle), int(strip.right_handle)


def _overlap(a: tuple[int, int], b: tuple[int, int]) -> int:
    return min(a[1], b[1]) - max(a[0], b[0])


def _is_split(layout_id: str) -> bool:
    try:
        return bool(rl.layout(layout_id).parts[1:])
    except KeyError:
        return False


def is_split_part(strip: Any) -> bool:
    """True when *strip* carries a split layout's tag (Make Vertical and the old Reframe entries leave it alone)."""
    tag = tag_of(strip)
    return tag is not None and _is_split(tag["layout"])


def partners_of(strips: Any, strip: Any) -> list:
    """The other part(s) of *strip*'s split, best first: the strip of the same group and the other part over
    exactly the same frames; else one overlapping it in time (the artist trimmed a part, or dragged the top part
    and its sound but not the duplicate); else the one whose name the tag stores.  A strip that is exactly the
    partner of another one is not taken."""
    tag = tag_of(strip)
    if tag is None or not _is_split(tag["layout"]):
        return []
    span = _span(strip)
    peers = []
    for other in strips:
        if other is strip or other.name == strip.name:
            continue
        other_tag = tag_of(other)
        if other_tag is not None and other_tag["group"] == tag["group"] and other_tag["part"] != tag["part"]                 and _is_split(other_tag["layout"]):
            peers.append((other, other_tag))

    def exact_elsewhere(candidate: Any, candidate_tag: dict) -> bool:
        return any(o is not strip and o.name != strip.name and o is not candidate
                   and tag_of(o) is not None and tag_of(o)["group"] == tag["group"]
                   and tag_of(o)["part"] != candidate_tag["part"] and _span(o) == _span(candidate)
                   for o in strips)

    ranked = []
    for other, other_tag in peers:
        over = _overlap(span, _span(other))
        if _span(other) == span:
            ranked.append((0, 0, other))
        elif exact_elsewhere(other, other_tag):
            continue
        elif over > 0:
            ranked.append((1, -over, other))
        elif other.name == tag["partner"]:
            ranked.append((2, 0, other))
    ranked.sort(key=lambda row: (row[0], row[1]))
    return [row[2] for row in ranked]


def find_partner(strips: Any, strip: Any) -> Any:
    """The other part of *strip*'s split (:func:`partners_of`'s first), or ``None``."""
    found = partners_of(strips, strip)
    return found[0] if found else None


def current_layout(strip: Any, backend: Backend) -> str:
    """The layout *strip* is in: a split's tag, else what its Reframe modifier shows (Centre Crop, Blur Fill, or
    Follow Subject once Offset X is keyed), else ``""`` (a tag whose modifier the artist removed counts for nothing)."""
    tag = tag_of(strip)
    if tag is not None and _is_split(tag["layout"]):
        return tag["layout"]
    state = backend.modifier_state(strip)
    if state is None:
        return ""
    return "full_blur" if state.get("blur") else ("full_tracked" if state.get("keyed") else "full")


def plan_channel(strips: Any, strip: Any, ignore: Any = ()) -> tuple[int, bool]:
    """``(channel, shift)`` for the second part of *strip*'s split.  Opaque and above a caption it would hide
    it, so it goes below every text strip that overlaps the clip in time: on a free channel over the clip's
    frames above *strip*'s, else below it; with none, *shift* is True: every strip from that channel up moves up
    by one first (:meth:`Backend.shift_channels`) and the part takes the freed one.  ``LayoutError`` when the
    128 channels leave no room."""
    left, right = _span(strip)
    others = [o for o in strips if o is not strip and o.name != strip.name and o.name not in ignore
              and _span(o)[0] < right and left < _span(o)[1]]
    texts = [o.channel for o in others if o.type == "TEXT"]
    ceiling = min(texts) if texts else MAX_CHANNEL + 1
    taken = {o.channel for o in others}
    for channel in range(int(strip.channel) + 1, min(ceiling, MAX_CHANNEL + 1)):
        if channel not in taken:
            return channel, False
    for channel in range(min(int(strip.channel), ceiling) - 1, 0, -1):
        if channel not in taken:
            return channel, False
    insert = min(int(strip.channel) + 1, ceiling)
    for o in strips:
        if int(o.channel) >= insert and getattr(o, "lock", False) and o.name not in ignore:
            raise LayoutError("'{:s}' is locked and in the way of the second part of '{:s}': unlock it first".format(
                o.name, strip.name))
    highest = max((int(o.channel) for o in strips if o.name not in ignore), default=0)
    if highest + 1 > MAX_CHANNEL or insert > MAX_CHANNEL:
        raise LayoutError("There is no room for the second part of '{:s}': all {:d} channels are in use".format(
            strip.name, MAX_CHANNEL))
    return insert, True


def free_channel(strips: Any, strip: Any) -> int:
    """The channel :func:`plan_channel` finds without moving anything (``LayoutError`` when it would have to)."""
    channel, shift = plan_channel(strips, strip)
    if shift:
        raise LayoutError("No free channel for the second part of '{:s}'".format(strip.name))
    return channel


def _by_name(strips: Any) -> dict[str, Any]:
    return {s.name: s for s in strips}


def _partner_name(base: str, used: set[str]) -> str:
    stem = base[:63 - len(PARTNER_SUFFIX)]
    name = stem + PARTNER_SUFFIX
    n = 0
    while name in used:
        n += 1
        tail = " (bottom).{:03d}".format(n)
        name = base[:63 - len(tail)] + tail
    return name


# -- strip numbers ---------------------------------------------------------------------------

def _forget_now(strip: Any) -> None:
    try:
        del strip[NOW]
    except (KeyError, TypeError, AttributeError):
        pass


def _set_part(strip: Any, part: rl.Part) -> None:
    _forget_now(strip)                    # whoever sets the numbers, the remembered framing is no longer sure
    strip.transform.scale_x = strip.transform.scale_y = part.scale
    strip.transform.offset_x, strip.transform.offset_y = part.offset
    _no_rotation(strip)
    strip.crop.min_x, strip.crop.max_x, strip.crop.min_y, strip.crop.max_y = part.crop


def set_part(strip: Any, part: rl.Part) -> None:
    """Give *strip* the crop, scale and offset of *part* (Make Vertical's plain Centre Crop uses it too, #632)."""
    _set_part(strip, part)


def _no_rotation(strip: Any) -> None:
    t = strip.transform
    t.rotation = 0.0
    try:
        t.origin = (0.5, 0.5)
    except (AttributeError, TypeError):
        pass


def _neutral(strip: Any) -> None:
    t = strip.transform
    t.offset_x = t.offset_y = 0.0
    t.scale_x = t.scale_y = 1.0
    _no_rotation(strip)
    strip.crop.min_x = strip.crop.max_x = strip.crop.min_y = strip.crop.max_y = 0


def _problem(strip: Any) -> str:
    """Why *strip* can't be given a layout ("" when it can)."""
    if strip.type not in PICTURE_TYPES:
        return "is not a movie, image or scene strip"
    if getattr(strip, "lock", False):
        return "is locked"
    if len(getattr(strip, "retiming_keys", ()) or ()):
        if strip.get("bfacw_sped") is not None:      # Remove Silences > Speed Up made it (#542)
            return "was sped up by Speed Up: undo that first (Ctrl+Z), or use Cut instead"
        return "is retimed (its speed changed): reset its retiming first"
    return ""


def _groups(strips: Any, names: list[str], skipped: list[dict]) -> list[tuple[str, str]]:
    """``[(base name, partner name or "")]`` of the picture strips asked for; a part stands for its group."""
    found = _by_name(strips)
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name in names:
        strip = found.get(name)
        if strip is None:
            skipped.append({"strip": name, "reason": "no strip of that name here"})
            continue
        why = _problem(strip)
        if why:
            skipped.append({"strip": name, "reason": why})
            continue
        tag = tag_of(strip)
        base, partner = strip, None
        if tag is not None:
            other = find_partner(strips, strip)
            if other is not None:
                base, partner = (strip, other) if tag["part"] == 0 else (other, strip)
        if base.name in seen:
            continue
        seen.add(base.name)
        if partner is not None:
            seen.add(partner.name)
        out.append((base.name, partner.name if partner is not None else ""))
    return out


# -- build -----------------------------------------------------------------------------------

def _clean(scene: Any, strips: Any, base_name: str, backend: Backend, removed: list[str]) -> None:
    """Take everything the earlier layout made off the group (every other part over the strip's frames, the
    modifier and its keys, crop, transform, tag), leaving the base strip as it was before any layout."""
    base = _by_name(strips)[base_name]
    doomed = partners_of(strips, base)
    if doomed:
        names = [d.name for d in doomed]
        backend.remove(strips, doomed)
        removed.extend(names)
    base = _by_name(strips)[base_name]               # looked up again: the removal above freed strips
    backend.clear_modifier(scene, base)
    backend.clear_keys(scene, base)
    _neutral(base)
    _clear_tag(base)


def _build(scene: Any, strips: Any, base_name: str, layout_id: str, backend: Backend, created: list[str]) -> bool:
    """Build *layout_id* on the clean strip *base_name*; True when it is a tracked layout to start."""
    item = rl.layout(layout_id)
    base = _by_name(strips)[base_name]
    sw, sh = backend.source_size(base)
    fw, fh = backend.canvas_size(scene)
    parts = rl.plan(layout_id, sw, sh, fw, fh).parts
    if item.modifier:
        backend.make_full(scene, base, item.modifier)
        # The tag never says Tracked: that is read from the keys, once they exist.
        _write_tag(base, "full_blur" if item.modifier == "BLUR_FILL" else "full", 0, base_name, "")
        return item.tracked
    channel, shift = plan_channel(strips, base)
    if shift:
        backend.shift_channels(strips, channel)
        base = _by_name(strips)[base_name]
    twin_name = _partner_name(base_name, {s.name for s in strips})
    twin = backend.duplicate(strips, base, twin_name, channel)    # adds a strip: `base` is looked up again below
    twin_name = twin.name
    _set_part(twin, parts[1])
    _write_tag(twin, layout_id, 1, base_name, base_name)
    created.append(twin_name)
    twin.select = True
    base = _by_name(strips)[base_name]
    base.select = True
    _set_part(base, parts[0])
    _write_tag(base, layout_id, 0, base_name, twin_name)
    backend.set_active(scene, base)
    return item.tracked


def _summary(layout_id: str, done: list[str], created: list[str], skipped: list[dict], note: str) -> str:
    item = rl.layout(layout_id)
    text = "{:s}: {:d} strip{:s}".format(item.label, len(done), "" if len(done) == 1 else "s")
    if created:
        text += ", {:d} second part{:s} made".format(len(created), "" if len(created) == 1 else "s")
    if skipped:
        text += "; skipped " + ", ".join("'{:s}' ({:s})".format(s["strip"], s["reason"]) for s in skipped[:4])
    if note:
        text += ". " + note
    return text


def apply_layout(scene: Any, strips: Any, layout_id: str, names: list[str], backend: Backend,
                 on_step: Callable[[], None] | None = None) -> dict[str, Any]:
    """Give the picture strips *names* (of the level *strips*) the layout *layout_id*.

    ``status``: ``ok``, ``nothing`` (nothing usable, nothing changed) or ``error``.  The answer has
    ``changed`` (the strips that got the layout), ``created`` and ``removed`` (strip names), ``skipped``
    (``{"strip", "reason"}``), ``unchanged`` (already in that layout) and a ``message``."""
    try:
        item = rl.layout(layout_id)
    except KeyError:
        return {"status": "error", "message": "Unknown layout '{!s}'. Use {:s}.".format(
            layout_id, ", ".join(rl.buildable()))}
    if not item.ready:
        return {"status": "error", "message": "{:s} {:s}.".format(item.label, NEEDS_SUBJECTS)}
    skipped: list[dict] = []
    groups = _groups(strips, [str(n) for n in names], skipped)
    if not groups:
        why = "; ".join("'{:s}' {:s}".format(s["strip"], s["reason"]) for s in skipped[:3])
        return {"status": "nothing", "changed": [], "created": [], "removed": [], "skipped": skipped,
                "unchanged": [], "message": "Nothing to reframe: select movie, image or scene strips" +
                                            (" ({:s})".format(why) if why else "")}
    done: list[str] = []
    unchanged: list[str] = []
    created: list[str] = []
    removed: list[str] = []
    track: list[str] = []
    todo = []
    for base_name, partner_name in groups:
        base = _by_name(strips)[base_name]
        now = current_layout(base, backend)
        intact = bool(partner_name) or not item.parts[1:]
        if now == layout_id and intact and not item.tracked:     # already so; Tracked runs again
            unchanged.append(base_name)
        else:
            todo.append(base_name)
    if item.parts[1:]:                  # a second part that can be copied exactly, and room for it: before any change
        for base_name in list(todo):
            why = backend.split_problem(_by_name(strips)[base_name])
            if why:
                skipped.append({"strip": base_name, "reason": why})
                todo.remove(base_name)
        if not todo and not unchanged:
            return {"status": "nothing", "changed": [], "created": [], "removed": [], "skipped": skipped,
                    "unchanged": [], "message": "Nothing to reframe: " + "; ".join(
                        "'{:s}' {:s}".format(x["strip"], x["reason"]) for x in skipped[:3])}
        try:
            for base_name in todo:
                base = _by_name(strips)[base_name]
                plan_channel(strips, base, ignore={p.name for p in partners_of(strips, base)})
        except LayoutError as ex:
            return {"status": "error", "changed": [], "created": [], "removed": [], "skipped": skipped,
                    "unchanged": unchanged, "message": "Nothing changed: {!s}".format(ex)}
    for base_name in todo:
        try:
            _clean(scene, strips, base_name, backend, removed)
            if _build(scene, strips, base_name, layout_id, backend, created):
                track.append(base_name)
        except LayoutError as ex:
            return {"status": "error", "changed": done, "created": created, "removed": removed, "skipped": skipped,
                    "unchanged": unchanged, "partial": True,
                    "message": "{!s}. Stopped part-way: Ctrl+Z puts everything back".format(ex)}
        done.append(base_name)
        if on_step is not None:
            on_step()
    note = ""
    if track:
        try:
            status = backend.start_tracking(scene, [_by_name(strips)[n] for n in track])
            note = status
        except LayoutError as ex:
            note = "Tracking did not start ({!s}): the strips stay Centre Crop".format(ex)
    message = _summary(layout_id, done, created, skipped, note)
    if unchanged and not done:
        message = "{:s}: already in this layout ({:s})".format(item.label, ", ".join(unchanged[:4]))
    return {"status": "ok", "layout": layout_id, "changed": done, "created": created, "removed": removed,
            "skipped": skipped, "unchanged": unchanged, "tracking": note, "message": message}


# -- swap and reset --------------------------------------------------------------------------

def _rect_of(layout_id: str, index: int, fw: int, fh: int) -> rl.Rect:
    return rl.part_rects(layout_id, fw, fh)[index]


def _framing(strip: Any, layout_id: str, index: int, sw: int, sh: int, fw: int, fh: int) -> rl.Framing:
    """The framing *strip* shows.  The one Frame Inside last gave it is used as long as the strip's transform is still
    what that framing produced (within a source pixel): ``rl.part_for`` moves the picture by up to a pixel to keep an edge on
    the seam, and reading that back every time made the picture drift on each zoom step.  A part the artist moved by hand
    is read from its transform."""
    t = strip.transform
    rect = _rect_of(layout_id, index, fw, fh)
    try:
        raw = strip.get(NOW)
        if raw is not None:
            if (abs(float(raw["s"]) - float(t.scale_x)) * max(sw, sh) <= 1.0 and abs(float(raw["x"]) - float(t.offset_x)) <= 1.0
                    and abs(float(raw["y"]) - float(t.offset_y)) <= 1.0):
                return rl.Framing(float(raw["u"]), float(raw["v"]), float(raw["zoom"]))
    except (AttributeError, TypeError, ValueError, KeyError):
        pass
    return rl.framing_of(rect, float(t.scale_x), (float(t.offset_x), float(t.offset_y)), sw, sh, fw, fh)


def _show(strip: Any, layout_id: str, index: int, framing: rl.Framing, sw: int, sh: int, fw: int, fh: int) -> None:
    part = rl.part_for(index, _rect_of(layout_id, index, fw, fh), sw, sh, fw, fh, framing)
    _set_part(strip, part)
    strip[NOW] = {"u": float(framing.u), "v": float(framing.v), "zoom": float(framing.zoom), "s": float(part.scale),
                  "x": float(part.offset[0]), "y": float(part.offset[1])}


def _split_pairs(strips: Any, names: list[str], skipped: list[dict]) -> list[tuple[str, str]]:
    pairs = []
    for base_name, partner_name in _groups(strips, names, skipped):
        base = _by_name(strips).get(base_name)
        tag = tag_of(base) if base is not None else None
        if partner_name and tag is not None and rl.layout(tag["layout"]).parts[1:]:
            pairs.append((base_name, partner_name))
        else:
            skipped.append({"strip": base_name, "reason": "is not in a split layout"})
    return pairs


def swap_parts(scene: Any, strips: Any, names: list[str], backend: Backend) -> dict[str, Any]:
    """Exchange which framing of the picture is shown top and bottom in each split among *names*."""
    skipped: list[dict] = []
    pairs = _split_pairs(strips, [str(n) for n in names], skipped)
    if not pairs:
        return {"status": "nothing", "changed": [], "skipped": skipped,
                "message": "Nothing to swap: select the strips of a split (Split, Half and Half and the like)"}
    found_now = _by_name(strips)
    tracked = [b for b, p in pairs if tag_of(found_now[b])["layout"] == "track_all"          # type: ignore[index]
               or any(backend.has_keys(scene, found_now[n]) and not backend.anchors(found_now[n]) for n in (b, p))]
    if tracked:                          # a part is keyed to its subject: a swap would leave stale keys
        return {"status": "nothing", "changed": [], "skipped": skipped,
                "message": "Swap is not available for Track All or a part that follows a subject ({:s}): run Track All "
                           "again, or Reset Framing on the part first".format(", ".join(tracked[:3]))}
    fw, fh = backend.canvas_size(scene)
    done = []
    for base_name, partner_name in pairs:
        found = _by_name(strips)
        top, bottom = found[base_name], found[partner_name]
        if _span(top) != _span(bottom):                         # the artist moved or trimmed one: back in step
            backend.align(strips, top, bottom)
        layout_id = tag_of(top)["layout"]                       # type: ignore[index]
        sw, sh = backend.source_size(top)
        a_top, a_bottom = dict(backend.anchors(top)), dict(backend.anchors(bottom))
        if a_top or a_bottom:                                   # Frame Inside keys: the keys change places too
            first = min(list(a_top) + list(a_bottom))
            if not a_top:                                       # the unkeyed one holds its framing from the first key
                a_top = {first: tuple(_framing(top, layout_id, 0, sw, sh, fw, fh))}
            if not a_bottom:
                a_bottom = {first: tuple(_framing(bottom, layout_id, 1, sw, sh, fw, fh))}
            backend.key_part(scene, top, a_bottom, _keyed_parts(top, layout_id, 0, a_bottom, sw, sh, fw, fh))
            backend.key_part(scene, bottom, a_top, _keyed_parts(bottom, layout_id, 1, a_top, sw, sh, fw, fh))
            done.append(base_name)
            continue
        f_top = _framing(top, layout_id, 0, sw, sh, fw, fh)
        f_bottom = _framing(bottom, layout_id, 1, sw, sh, fw, fh)
        _show(top, layout_id, 0, f_bottom, sw, sh, fw, fh)
        _show(bottom, layout_id, 1, f_top, sw, sh, fw, fh)
        done.append(base_name)
    return {"status": "ok", "changed": done, "skipped": skipped,
            "message": "Swapped top and bottom in {:d} split{:s}".format(len(done), "" if len(done) == 1 else "s")}


def reset_framing(scene: Any, strips: Any, names: list[str], backend: Backend) -> dict[str, Any]:
    """Put each strip named back to the default framing of its part (a Centre Crop strip: the centred
    framing of its Reframe modifier, Follow Subject keys removed).  A split's partner is not touched
    unless it is named too."""
    found = _by_name(strips)
    fw, fh = backend.canvas_size(scene)
    done: list[str] = []
    skipped: list[dict] = []
    for name in [str(n) for n in names]:
        strip = found.get(name)
        if strip is None:
            skipped.append({"strip": name, "reason": "no strip of that name here"})
            continue
        why = _problem(strip)
        if why:
            skipped.append({"strip": name, "reason": why})
            continue
        tag = tag_of(strip)
        if tag is not None and rl.layout(tag["layout"]).parts[1:]:
            sw, sh = backend.source_size(strip)
            backend.clear_keys(scene, strip)                    # a Track All part: its keys go, then the default
            _show(strip, tag["layout"], tag["part"], rl.DEFAULT_FRAMING, sw, sh, fw, fh)
            done.append(name)
        elif backend.modifier_state(strip) is not None:
            backend.reset_full(scene, strip)
            done.append(name)
        else:
            skipped.append({"strip": name, "reason": "has no layout yet"})
    if not done:
        return {"status": "nothing", "changed": [], "skipped": skipped,
                "message": "Nothing to reset: select strips that have a layout"}
    return {"status": "ok", "changed": done, "skipped": skipped,
            "message": "Reset the framing of {:d} strip{:s}".format(len(done), "" if len(done) == 1 else "s")}


def layouts_of(scene: Any, strips: Any, names: list[str], backend: Backend) -> dict[str, Any]:
    """What the agent reads: for each picture strip named, its layout (``""``: none) and, in a split, which part
    it is and its partner."""
    found = _by_name(strips)
    out: dict[str, Any] = {}
    for name in names:
        strip = found.get(name)
        if strip is None or strip.type not in PICTURE_TYPES:
            continue
        row: dict[str, Any] = {"layout": current_layout(strip, backend)}
        tag = tag_of(strip)
        if tag is not None and _is_split(tag["layout"]):
            partner = find_partner(strips, strip)
            row.update(part=tag["part"], partner=partner.name if partner is not None else "")
            try:
                row["inside"] = inside_of(scene, strip, backend)
            except (LayoutError, KeyError, ValueError, ZeroDivisionError):
                pass
        out[name] = row
    return out


# -- Frame Inside (#625) ---------------------------------------------------------------------

def _inside_context(strip: Any, backend: Backend, scene: Any) -> tuple[str, int, rl.Rect, int, int]:
    """``(layout id, part index, window, source w, source h)`` of the split part *strip* (``LayoutError`` otherwise)."""
    tag = tag_of(strip)
    if tag is None or not _is_split(tag["layout"]):
        raise LayoutError("is not a part of a split: Frame Inside works on the parts of a split layout")
    fw, fh = backend.canvas_size(scene)
    sw, sh = backend.source_size(strip)
    return tag["layout"], tag["part"], _rect_of(tag["layout"], tag["part"], fw, fh), sw, sh


def inside_of(scene: Any, strip: Any, backend: Backend) -> dict[str, Any]:
    """The Frame Inside values the part *strip* shows now: ``{"x", "y", "zoom", "keyed"}`` (``LayoutError`` for a
    strip that is no split part)."""
    layout_id, index, rect, sw, sh = _inside_context(strip, backend, scene)
    fw, fh = backend.canvas_size(scene)
    framing = _framing(strip, layout_id, index, sw, sh, fw, fh)
    now = ri.inside_from_framing(framing, rect, sw, sh)
    return {"x": round(now.x, 4), "y": round(now.y, 4), "zoom": round(now.zoom, 4), "keyed": backend.has_keys(scene, strip)}


def _keyed_parts(strip: Any, layout_id: str, index: int, anchors: dict[int, tuple[float, float, float]],
                 sw: int, sh: int, fw: int, fh: int) -> list[tuple[int, rl.Part]]:
    rect = _rect_of(layout_id, index, fw, fh)
    return [(frame, rl.part_for(index, rect, sw, sh, fw, fh, framing, margin=True)) for frame, framing in ri.bake(anchors)]


def set_inside(scene: Any, strips: Any, names: list[str], backend: Backend, x: float | None = None,
               y: float | None = None, zoom: float | None = None, key: bool = False) -> dict[str, Any]:
    """Pan and zoom the picture inside each split part named (the strip itself, not its partner).

    Only the values given change.  A part that has Frame Inside keys gets its framing keyed at the current
    frame (the anchor is added or replaced); *key* True keys an unkeyed part too (its first key, at the current frame).  A part keyed by something else (Track All) is refused: Reset it first."""
    found = _by_name(strips)
    done: list[str] = []
    skipped: list[dict] = []
    frame = int(backend.current_frame(scene))
    for name in [str(n) for n in names]:
        strip = found.get(name)
        if strip is None:
            skipped.append({"strip": name, "reason": "no strip of that name here"})
            continue
        why = _problem(strip)
        if why:
            skipped.append({"strip": name, "reason": why})
            continue
        try:
            layout_id, index, rect, sw, sh = _inside_context(strip, backend, scene)
            fw, fh = backend.canvas_size(scene)
            anchors = dict(backend.anchors(strip))
            if backend.has_keys(scene, strip) and not anchors:
                raise LayoutError(FOLLOW_KEYED)
            now = ri.inside_from_framing(_framing(strip, layout_id, index, sw, sh, fw, fh), rect, sw, sh)
            wanted = ri.Inside(now.x if x is None else float(x), now.y if y is None else float(y),
                               now.zoom if zoom is None else float(zoom))
            framing = ri.framing_from_inside(wanted, rect, sw, sh)
            if anchors or key:
                anchors[frame] = (framing.u, framing.v, framing.zoom)
                backend.key_part(scene, strip, anchors, _keyed_parts(strip, layout_id, index, anchors, sw, sh, fw, fh))
            else:
                _show(strip, layout_id, index, framing, sw, sh, fw, fh)
        except LayoutError as ex:
            skipped.append({"strip": name, "reason": str(ex)})
            continue
        done.append(name)
    if not done:
        return {"status": "nothing", "changed": [], "skipped": skipped,
                "message": "Nothing to frame: select the parts of a split" +
                           ("".join(" ('{:s}' {:s})".format(s["strip"], s["reason"]) for s in skipped[:2]))}
    return {"status": "ok", "changed": done, "skipped": skipped,
            "message": "Framed inside {:d} part{:s}".format(len(done), "" if len(done) == 1 else "s")}


# -- Pan, Zoom, Zoom To and Reset Framing on a part (#741) -----------------------------------

_NUDGE_WORDS = {"LEFT": "Panned", "RIGHT": "Panned", "UP": "Panned", "DOWN": "Panned", "ZOOM_IN": "Zoomed", "ZOOM_OUT": "Zoomed"}


def _inside_result(word: str, done: list[str], skipped: list[dict]) -> dict[str, Any]:
    if not done:
        return {"status": "nothing", "changed": [], "skipped": skipped,
                "message": "Nothing to frame: select the parts of a split" +
                           ("".join(" ('{:s}' {:s})".format(s["strip"], s["reason"]) for s in skipped[:2]))}
    return {"status": "ok", "changed": done, "skipped": skipped,
            "message": "{:s} inside {:d} part{:s}".format(word, len(done), "" if len(done) == 1 else "s")}


def nudge_inside(scene: Any, strips: Any, names: list[str], backend: Backend, action: str,
                 step: float = 0.1, auto_key: bool = False) -> dict[str, Any]:
    """Strip > Reframe > Pan / Zoom on split parts: one step of *action* (``LEFT`` .. ``ZOOM_OUT``) of the Frame Inside values
    of each part named, the strip itself (its partner is not touched).  The step is the plain strip's: a share of the room
    the picture leaves (pan), a factor of ``1 + step`` (zoom).  Keys follow :func:`reframe_rule.rule` (#745): with *auto_key*
    (Auto Keying on) a pan or zoom adds an anchor at the current frame, on a part with or without keys, and a zoom adds one with
    the new zoom instead of rescaling the others; without it a part that has no keys stays unkeyed and a keyed one moves as a
    whole: every anchor pans by the step or zooms, none is added (``every``: part -> anchors moved).  A part keyed by Follow Subject or Track All is refused: Reset Framing first.
    ``keyed`` in the answer: the parts that got a key at the current frame."""
    found = _by_name(strips)
    done: list[str] = []
    keyed: list[str] = []
    every: dict[str, int] = {}
    notes: list[str] = []                                  # limits said out loud (#759)
    skipped: list[dict] = []
    frame = int(backend.current_frame(scene))
    for name in [str(n) for n in names]:
        strip = found.get(name)
        if strip is None:
            skipped.append({"strip": name, "reason": "no strip of that name here"})
            continue
        why = _problem(strip)
        if why:
            skipped.append({"strip": name, "reason": why})
            continue
        try:
            layout_id, index, rect, sw, sh = _inside_context(strip, backend, scene)
            fw, fh = backend.canvas_size(scene)
            anchors = dict(backend.anchors(strip))
            if backend.has_keys(scene, strip) and not anchors:
                raise LayoutError(FOLLOW_KEYED)
            now = ri.inside_from_framing(_framing(strip, layout_id, index, sw, sh, fw, fh), rect, sw, sh)
            wanted = ri.nudged(now, action, float(step))
            how = rr.rule(action, bool(auto_key), bool(anchors))
            if action in rr.ZOOM_ACTIONS and (ri.zoom_stopped(anchors, action, step, rect, sw, sh) if how.scope == rr.ALL
                                              else abs(wanted.zoom - now.zoom) < 1e-9):
                notes.append(rr.ZOOM_LIMIT[action])
            if how.scope == rr.ALL and action in rr.PAN_ACTIONS:
                stopped = ri.edge_count(anchors, action, float(step), rect, sw, sh)
                if stopped:
                    notes.append(rr.edge_note(stopped))
            if not how.key:
                _show(strip, layout_id, index, ri.framing_from_inside(wanted, rect, sw, sh), sw, sh, fw, fh)
            else:
                if how.scope == rr.ALL:                   # Auto Keying off: every anchor moves by the step, none is added
                    move = ri.zoom_anchors if action in rr.ZOOM_ACTIONS else ri.pan_anchors
                    anchors = move(anchors, action, float(step), rect, sw, sh)
                    every[name] = len(anchors)
                else:
                    framing = ri.framing_from_inside(wanted, rect, sw, sh)
                    anchors[frame] = (framing.u, framing.v, framing.zoom)
                    keyed.append(name)
                backend.key_part(scene, strip, anchors, _keyed_parts(strip, layout_id, index, anchors, sw, sh, fw, fh))
        except (LayoutError, ValueError) as ex:
            skipped.append({"strip": name, "reason": str(ex)})
            continue
        done.append(name)
    out = _inside_result(_NUDGE_WORDS.get(action, "Framed"), done, skipped)
    out["keyed"] = keyed
    out["every"] = every
    out["notes"] = list(dict.fromkeys(notes))
    return out


def zoom_inside(scene: Any, strips: Any, names: list[str], backend: Backend, x: float, y: float,
                zoom: float, auto_key: bool = False) -> dict[str, Any]:
    """Zoom To on split parts: the region (*x*, *y* as Frame Inside's: -1 .. 1, a corner is +-1 +-1) at *zoom* inside each
    part named, by the keys rule of Pan and Zoom (:func:`reframe_rule.rule`, #769): with *auto_key* (Auto Keying on) the
    framing is keyed as an anchor at the current frame, on a part with or without keys; without it a part that has no keys is
    set, and a keyed one moves as a whole so the framing now becomes the preset's (``every``: part -> anchors moved).  A part
    keyed by Follow Subject or Track All is refused (its keys stay), as by Pan and Zoom.  ``keyed`` in the answer: the parts
    keyed at the current frame."""
    found = _by_name(strips)
    done: list[str] = []
    keyed: list[str] = []
    every: dict[str, int] = {}
    notes: list[str] = []
    skipped: list[dict] = []
    frame = int(backend.current_frame(scene))
    for name in [str(n) for n in names]:
        strip = found.get(name)
        why = "no strip of that name here" if strip is None else _problem(strip)
        if not why:
            try:
                layout_id, index, rect, sw, sh = _inside_context(strip, backend, scene)
                fw, fh = backend.canvas_size(scene)
                anchors = dict(backend.anchors(strip))
                if backend.has_keys(scene, strip) and not anchors:
                    why = FOLLOW_KEYED
            except LayoutError as ex:
                why = str(ex)
        if why:
            skipped.append({"strip": name, "reason": why})
            continue
        wanted = ri.Inside(float(x), float(y), float(zoom))
        framing = ri.framing_from_inside(wanted, rect, sw, sh)
        how = rr.rule(rr.SET_FRAMING, bool(auto_key), bool(anchors))
        if not how.key:
            _show(strip, layout_id, index, framing, sw, sh, fw, fh)
        else:
            if how.scope == rr.ALL:
                now = ri.inside_from_framing(_framing(strip, layout_id, index, sw, sh, fw, fh), rect, sw, sh)
                anchors, stopped = ri.moved_to(anchors, now, wanted, rect, sw, sh)
                every[name] = len(anchors)
                if stopped:
                    notes.append(rr.edge_note(stopped))
            else:
                anchors[frame] = (framing.u, framing.v, framing.zoom)
                keyed.append(name)
            backend.key_part(scene, strip, anchors, _keyed_parts(strip, layout_id, index, anchors, sw, sh, fw, fh))
        done.append(name)
    out = _inside_result("Zoomed", done, skipped)
    out["keyed"] = keyed
    out["every"] = every
    out["notes"] = list(dict.fromkeys(notes))
    return out


def key_inside(scene: Any, strip: Any, backend: Backend, anchors: dict[int, tuple[float, float, float]]) -> None:
    """Key the split part *strip* at the Frame Inside *anchors* (``frame -> (u, v, zoom)``), replacing its keys: what Key Framing
    does, for a framing found by Follow Subject."""
    layout_id, index, _rect, sw, sh = _inside_context(strip, backend, scene)
    fw, fh = backend.canvas_size(scene)
    backend.key_part(scene, strip, dict(anchors), _keyed_parts(strip, layout_id, index, anchors, sw, sh, fw, fh))


def pick_parts(strips: Any, selected: list[str], active: str | None, only_fixed: bool = False) -> tuple[list[str], list[str]]:
    """Which of the *selected* names to change (#741).  The two parts of a split are connected strips, so a click on one
    selects both.  Both parts of one split selected: the active one alone when one of them is the active strip, else both
    (``refused`` then names the pairs when *only_fixed*: Follow Subject takes one part).  A single part: that part.  Strips that
    are no part go through.  *only_fixed*: the rule is for the parts of Half and Half, Top and Bottom Bias only; Track All's
    parts and plain strips go through.  Returns ``(names, refused pairs)``."""
    found = _by_name(strips)
    chosen = set(str(n) for n in selected)
    out: list[str] = []
    refused: list[str] = []
    for name in selected:
        strip = found.get(name)
        tag = tag_of(strip) if strip is not None else None
        pair = tag is not None and _is_split(tag["layout"]) and not (only_fixed and tag["layout"] == "track_all")
        partner = find_partner(strips, strip) if pair else None
        if partner is None or partner.name not in chosen:
            out.append(name)
        elif active == name:
            out.append(name)
        elif active == partner.name:
            continue
        elif only_fixed:
            if tag["group"] not in refused:           # type: ignore[index]
                refused.append(tag["group"])          # type: ignore[index]
        else:
            out.append(name)
    return out, refused


def part_label(strip: Any) -> str:
    """``top part of 'clip'`` for the report line."""
    tag = tag_of(strip)
    if tag is None:
        return "'{:s}'".format(strip.name)
    return "{:s} part of '{:s}'".format("top" if tag["part"] == 0 else "bottom", tag["group"] or strip.name)
