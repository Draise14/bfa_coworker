# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Follow Subject on the real Sequencer (#592): the Blender side of :mod:`subject_find`.

``start`` renders a few small pictures per shot (and the same moment a fraction of a second later, so
what moves can be seen), turns them into small grey grids, and on a worker thread asks the vision model
for faces and people (when asked for and connected) and runs ``subject_find.analyse``.  When the
worker is done a timer applies the result on the main thread:

* one subject (or ``layout="single"``): the pan of the strip is keyed on its centre (the same keys as
  the earlier Follow Subject, ``reframe.apply_follow``);
* two subjects apart (or ``layout="split"``): the strip becomes a *Track All* split (``reframe_layouts``:
  two ordinary strips of the same footage, top and bottom) and each part is keyed to its own subject:
  scale, offset and crop, so each part shows its subject at its usual size;
* a selected part of a Half and Half or bias split (#741): that part alone is keyed to the main subject (Frame Inside's
  framing, the other part untouched);
* nothing found: the shot keeps its centre crop and the message says so.

A face camera (a small picture in a corner that changes a little all the time, seen in a third picture a second later, #732) is
only a hint on its own: with *Faces and Screen* and layout Automatic a face the model found inside it puts the face on top and the
screen below; every other choice frames as it would without the camera and the message says what to try.

Nothing leaves the machine except, on a Remote engine, the small sampled pictures sent for face
finding; ``Follow = screen`` sends nothing.  Frames are never downloaded or saved outside the
temporary folder.
"""

from __future__ import annotations

__all__ = (
    "FOLLOWS",
    "LAYOUTS",
    "apply_split",
    "cancel",
    "clear_strip_keys",
    "last_result",
    "progress",
    "start",
    "take_ready",
)

import tempfile
import threading
from typing import Any, Iterable

import bpy  # pylint: disable=import-error

from . import follow_motion as fmo
from . import helper_llm, reframe, reframe_follow
from . import reframe_math as rm
from . import short_plan
from . import subject_find as sf
from .wand import reframe_apply as ra
from .wand import reframe_layout as rl
from .wand_progress import StatusBar, WandProgress, about_text

FOLLOWS = ("auto", "face", "screen")
LAYOUTS = ("auto", "single", "split")
GRID_W = 96
MAX_RUN_SAMPLES = 120        # the cap for a whole run: each sample is two renders on the main thread, and one model request
_KINDS = {"face": ("face", "person"), "screen": ("pip", "screen", "pointer"), "auto": None}
_RUN: dict[str, Any] = {}
# #694: the pictures are made in one block on the main thread, which holds the window (the 10 to 15 s pause at the start on
# a long video).  The line says so before it starts; then, while the model is asked (off the main thread, the window is free),
# it counts: "asking the model, request 5 of 40, 14 s. Stop: Reframe menu."
FRAME_SPAN_S = 0.5           # Frame Subject (#758) looks at the playhead and this many seconds either side of it: three moments, each with the picture an eighth of a second later (what the screen finder needs to see movement)
MOMENT_S = 0.22              # measured order of magnitude: seconds the window is held per sampled moment (three small renders: the moment, an eighth of a second later, a second later)
SLOW_S = 1.0                 # #732: a third picture this long after the moment: a facecam changes too little in an eighth of a second
_PROGRESS = WandProgress("Follow Subject", "Stop: Reframe menu.", video_panel=True)
# Analyses ready for a strip whose Track All split is being built (the build asks for tracking once more).
_READY: dict[str, Any] = {}
_READY_MOTION: dict[str, str] = {}
_KEYED_PROPS = (("transform", "scale_x"), ("transform", "scale_y"), ("transform", "offset_x"),
                ("transform", "offset_y"), ("crop", "min_x"), ("crop", "max_x"), ("crop", "min_y"), ("crop", "max_y"))


class _Job:
    """One shot to analyse."""

    def __init__(self, name: str, fps: float) -> None:
        self.name = name
        self.fps = fps
        self.part = False                                    # a part of a Half and Half / bias split: one crop of its own (#741)
        self.moments: list[tuple[int, Any, Any, str]] = []   # (frame, grid, later grid, png of the frame)
        self.slow: dict[int, Any] = {}                       # frame -> grid about SLOW_S later (only the camera finder uses it)


def last_result() -> dict[str, Any]:
    """What the last run said (``message``, ``layouts``): for the tool's answer and the tests."""
    return dict(_RUN.get("last", {}))


def take_ready(name: str) -> Any:
    """The analysis waiting for strip *name*'s split (taken once), else ``None``."""
    return _READY.pop(name, None)


def _is_fixed_part(strip: Any) -> bool:
    """A part of Half and Half, Top Bias or Bottom Bias (not Track All's, which Follow Subject keys as a split)."""
    tag = ra.tag_of(strip)
    return tag is not None and tag["layout"] != "track_all" and bool(rl.layout(tag["layout"]).parts[1:])


# -- pictures -------------------------------------------------------------------------------------

def _grid(path: str, width: int = GRID_W) -> list[list[float]]:
    """A small grey grid (top row first) of the picture at *path*."""
    import numpy as np  # shipped with Blender
    img = bpy.data.images.load(path, check_existing=False)
    try:
        img.colorspace_settings.name = "Non-Color"            # the picture's own values, not linearised
        w, h = int(img.size[0]), int(img.size[1])
        px = np.empty(w * h * 4, dtype=np.float32)
        img.pixels.foreach_get(px)
    finally:
        bpy.data.images.remove(img)
    gray = px.reshape(h, w, 4)[:, :, :3].mean(axis=2)[::-1]
    k = max(1, w // width)
    gh, gw = h // k, w // k
    small = gray[:gh * k, :gw * k].reshape(gh, k, gw, k).mean(axis=(1, 3))
    return small.tolist()


def shown(strip: Any, scene: Any) -> tuple[int, int]:
    """The frames ``[left, right)`` Follow Subject samples in *strip*: its visible range, inside the frame range when
    *scene* is a short (#694; the preview range is ignored)."""
    limit = short_plan.tool_range(scene)          # a short only; any other scene: the visible range, as always
    return rm.shown_span(int(strip.left_handle), int(strip.right_handle),
                         None if limit is None else limit[0], None if limit is None else limit[1])


def _plan(strip: Any, scene: Any) -> int:
    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    left, right = shown(strip, scene)
    return sf.sample_plan(right - left, fps)


def _budget(plans: list[int], cap: int = MAX_RUN_SAMPLES) -> list[int]:
    """How many samples each shot gets so the whole run stays within *cap*: a shot gets its plan, or an even share of
    what is left when that is less (never below the minimum); ``0`` for the shots that no longer fit."""
    out: list[int] = []
    left = cap
    for i, want in enumerate(plans):
        shots = len(plans) - i
        n = min(want, max(sf.MIN_SAMPLES, left // shots))
        if n > left:
            n = 0
        out.append(n)
        left -= n
    return out


def around_frames(left: int, right: int, frame: int, fps: float) -> list[int]:
    """The moments Frame Subject looks at (#758): the playhead (the nearest shown frame when it is outside ``[left, right)``) and
    half a second either side of it, kept inside the strip; fewer when the strip is shorter."""
    at = min(max(int(frame), left), right - 1)
    half = max(1, int(round(fps * FRAME_SPAN_S)))
    return sorted({min(max(at + d, left), right - 1) for d in (-half, 0, half)})


def _moments(strip: Any, scene: Any, outdir: str, count: int, around: int | None = None) -> _Job:
    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    left, right = shown(strip, scene)
    frames = rm.sample_frames(left, right, count) if around is None else around_frames(left, right, around, fps)
    gap = max(1, int(round(fps / 8.0)))
    later = [f + gap if f + gap < right else max(left, f - gap) for f in frames]
    step = max(gap + 1, int(round(fps * SLOW_S)))
    slow = [f + step if f + step < right else (f - step if f - step >= left else None) for f in frames]
    if around is not None:
        slow = [None] * len(frames)                 # the camera finder is not asked for
    wanted = sorted(set(frames) | set(later) | {x for x in slow if x is not None})
    rendered = dict(reframe.render_samples(strip, wanted, outdir))
    job = _Job(strip.name, fps)
    job.part = _is_fixed_part(strip)
    for f, g, x in zip(frames, later, slow):
        if f in rendered and g in rendered:
            job.moments.append((f, _grid(rendered[f]), _grid(rendered[g]), rendered[f]))
            if x is not None and x in rendered:
                job.slow[f] = _grid(rendered[x])
    return job


# -- the worker ---------------------------------------------------------------------------------------

def _start_line(text: str, state: dict[str, Any]) -> None:
    """The line while the helper Local model starts (#757): "starting the Local model, 12 s"; the first answer ends it."""
    state["starting"] = True
    _PROGRESS.step(text)


def _work(jobs: list[_Job], follow: str, layout: str, ask: Any, state: dict[str, Any]) -> None:
    try:
        helper_llm.bind_job(lambda: bool(state.get("cancel")), lambda text: _start_line(text, state))
        out: dict[str, Any] = {}
        state["total"] = sum(len(j.moments) for j in jobs)
        state["done"] = 0
        for job in jobs:
            samples = []
            for frame, grid, later, png in job.moments:
                if state.get("cancel"):
                    state["cancelled"] = True
                    return
                faces: list = []
                people: list = []
                if ask is not None:
                    try:
                        got_faces, got_people = ask(png, job.name, frame)
                        state.pop("starting", None)
                        faces, people = [sf.Box(*b) for b in got_faces], [sf.Box(*b) for b in got_people]
                    except Exception as ex:  # pylint: disable=broad-exception-caught  # Unavailable: no answer
                        # the model is gone for this run: go on with what moves, which needs no model
                        ask = None
                        state["faces_lost"] = str(ex) or ex.__class__.__name__
                samples.append(sf.Sample(frame, grid, later, tuple(faces), tuple(people), job.slow.get(frame)))
                state["done"] += 1
            out[job.name] = sf.analyse(samples, job.fps, "single" if job.part else layout, _KINDS.get(follow))
        state["results"] = out
    except Exception as ex:  # pylint: disable=broad-exception-caught
        state["error"] = str(ex)


def _words(once: Any) -> tuple[str, str]:
    """The tool that runs, for the messages: ``("Frame subject", "framed")`` or ``("Follow subject", "keyed")``."""
    return ("Frame subject", "framed") if once else ("Follow subject", "keyed")


def cancel() -> bool:
    """Stop the running Follow Subject after the sample it is on; ``False`` when none runs."""
    state = _RUN.get("state")
    if state is None:
        return False
    if _RUN.get("pending"):                  # before the pictures: they are not made
        state["cancel"] = True
        return True
    if _RUN.get("thread") is None or not _RUN["thread"].is_alive():
        return False
    state["cancel"] = True
    return True


def progress() -> str:
    """``"3/40"`` while a run is going, else ``""``."""
    state = _RUN.get("state")
    thread = _RUN.get("thread")
    if state is not None and _RUN.get("pending"):
        return "0/{:d}".format(_RUN["pending"]["total"])
    if state is None or thread is None or not thread.is_alive():
        return ""
    return "{:d}/{:d}".format(state.get("done", 0), state.get("total", 0))


def start_frame(scene: Any, strips: Iterable[Any], follow: str = "auto", auto_key: bool = False, on_done: Any = None) -> str:
    """Frame Subject (#758): look at three moments around the playhead and frame the strips (or parts) on what is found, once, no
    track.  *auto_key*: Auto Keying is on (a framing is keyed at the current frame, as a pan does).  The status line, or
    ``ReframeError`` / ``reframe_follow.Unavailable`` when it cannot start."""
    return start(scene, strips, follow, "auto", on_done, fmo.STATIC, {"auto_key": bool(auto_key), "frame": int(scene.frame_current)})


def start(scene: Any, strips: Iterable[Any], follow: str = "auto", layout: str = "auto",
          on_done: Any = None, motion: str = fmo.AUTOMATIC, once: dict[str, Any] | None = None) -> str:
    """Find the subject(s) of *strips* and key the vertical framing to them; the status line, or
    ``ReframeError`` / ``reframe_follow.Unavailable`` with the reason when it can't start.

    *follow*: ``auto`` (faces when a vision model is connected, and what moves), ``face`` (faces and
    people only: needs the model) or ``screen`` (what moves: no model, nothing sent).  *layout*:
    ``auto`` (two crops when two subjects are apart), ``single`` or ``split``.  *motion* (#758): ``auto`` (a subject that stays put
    is framed once with no keys, a moving one gets simplified keys), ``static`` or ``follow``."""
    follow, layout = str(follow or "auto").lower(), str(layout or "auto").lower()
    motion = str(motion or fmo.AUTOMATIC).lower()
    if motion not in fmo.MODES:
        raise reframe.ReframeError("motion must be one of {:s}, not {!r}.".format(", ".join(fmo.MODES), motion))
    if follow not in FOLLOWS:
        raise reframe.ReframeError("follow must be one of {:s}, not {!r}.".format(", ".join(FOLLOWS), follow))
    if layout not in LAYOUTS:
        raise reframe.ReframeError("layout must be one of {:s}, not {!r}.".format(", ".join(LAYOUTS), layout))
    if _RUN.get("pending") or (_RUN.get("thread") is not None and _RUN["thread"].is_alive()):
        raise reframe.ReframeError("{:s} is already running.".format("Frame subject" if once else "Follow subject"))
    pairs: list[str] = []
    targets, skipped = _frame_targets(scene, strips, pairs) if once else _targets(scene, strips)
    if once and len(targets) > 1:                 # several strips selected: only those under the playhead (#758)
        under = [s for s in targets if shown(s, scene)[0] <= once["frame"] < shown(s, scene)[1]]
        if under and len(under) < len(targets):
            n = len(targets) - len(under)
            skipped.append("{:d} strip{:s} not under the playhead: left as {:s}".format(
                n, " is" if n == 1 else "s are", "it was" if n == 1 else "they were"))
            targets = under
    outside = [s.name for s in targets if shown(s, scene)[1] <= shown(s, scene)[0]]
    if outside:                    # a shot the scene's range does not show is not worth a sample (#694)
        skipped.append("{:d} shot(s) outside the scene's frame range: {:s}".format(
            len(outside), ", ".join(outside[:5]) + (", ..." if len(outside) > 5 else "")))
        targets = [s for s in targets if s.name not in outside]
    if not targets:
        if len(skipped) == 1 and skipped[0].startswith("Select one part"):
            raise reframe.ReframeError(skipped[0] + ".")
        raise reframe.ReframeError("Nothing to {:s}: ".format("frame" if once else "follow") + (
            "; ".join(skipped) or ("select a strip" if once else "select strips that Make Vertical has framed")))
    ask = None
    note = ""
    if once:                         # a button with no dialog: only a model that already runs here (reframe_follow.frame_asker)
        ask, why = reframe_follow.frame_asker(follow)
        note = " ({:s})".format(why) if why else ""
    elif follow != "screen":
        try:
            ask = reframe_follow.resolve_box_asker()
        except reframe_follow.Unavailable as ex:
            if follow == "face":
                raise
            note = " No faces: {!s}".format(ex).rstrip(".") + ". Looking at what moves only."
    outdir = tempfile.mkdtemp(prefix="bfacw_subjects_", dir=bpy.app.tempdir or None)
    counts = [3] * len(targets) if once else _budget([_plan(s, scene) for s in targets])
    over = [s.name for s, n in zip(targets, counts) if n == 0]
    if over:
        skipped.append("{:d} shot(s) over the cap of {:d} samples per run, select fewer: {:s}".format(
            len(over), MAX_RUN_SAMPLES, ", ".join(over[:5]) + (", ..." if len(over) > 5 else "")))
    plans = [(s.name, n) for s, n in zip(targets, counts) if n]
    total = sum(n for _name, n in plans)
    state: dict[str, Any] = {"results": None, "error": "", "scene": scene.name, "skipped": skipped,
                             "on_done": on_done, "layout": layout, "note": note, "faces": ask is not None, "motion": motion,
                             "once": once, "pairs": pairs}
    _RUN.clear()
    _RUN.update(state=state, pending={"plans": plans, "total": total, "outdir": outdir, "follow": follow,
                                      "layout": layout, "ask": ask, "scene": scene.name, "once": once})
    # say it first, let the window draw it, and start the block on the next timer tick (#694)
    notice = "sampling {:d} moments of the video{:s}. The window will not respond for {:s}, then {:s}".format(
        total, " around the playhead" if once else "", about_text(total * MOMENT_S),
        "it asks the model" if ask is not None else "it works out the framing")
    _PROGRESS.tool = "Frame Subject" if once else "Follow Subject"
    _PROGRESS.begin(notice, seconds=False)
    _PROGRESS.refresh()
    bpy.app.timers.register(_begin, first_interval=0.15)
    where = " " + reframe._engine_notice(follow) if ask is not None else ""   # pylint: disable=protected-access
    return "{:s}: {:s}. Looking for the subject in {:d} shot(s) ({:d} sampled moments){:s}...{:s}".format(
        "Frame Subject" if once else "Follow Subject", notice, len(plans), total, note, where)


def _begin() -> None:
    """The block: the pictures of every shot (the window is held), then the worker asks the model."""
    pending, state = _RUN.pop("pending", None), _RUN.get("state")
    if pending is None or state is None:
        return None
    if state.get("cancel"):
        _RUN.clear()
        _PROGRESS.finish("stopped after {elapsed}: nothing was " + _words(pending.get("once"))[1])
        print("[Coworker] {:s}: stopped, nothing {:s}.".format(*_words(pending.get("once"))))
        return None
    try:
        scene = bpy.data.scenes.get(pending["scene"])
        editor = scene.sequence_editor
        jobs = []
        for name, n in pending["plans"]:
            if pending.get("once"):
                jobs.append(_moments(editor.strips_all[name], scene, pending["outdir"], n, pending["once"]["frame"]))
            else:
                jobs.append(_moments(editor.strips_all[name], scene, pending["outdir"], n))
    except Exception as ex:  # pylint: disable=broad-exception-caught
        _RUN.clear()
        msg = "{:s} failed while looking at the shots: {!s}".format(_words(pending.get("once"))[0], ex)
        print("[Coworker] " + msg)
        _PROGRESS.finish("stopped after {elapsed}: the pictures failed")
        reframe._tell(msg)                                       # pylint: disable=protected-access
        return None
    thread = threading.Thread(target=_work, args=(jobs, pending["follow"], pending["layout"], pending["ask"], state),
                              name="bfacw-subjects", daemon=True)
    _RUN.update(thread=thread, asked=-1)
    _PROGRESS.step("asking the model, request 1 of {:d}".format(sum(len(j.moments) for j in jobs)) if pending["ask"]
                   is not None else "working out the framing")
    thread.start()
    bpy.app.timers.register(_poll, first_interval=0.5)
    return None


def _targets(scene: Any, strips: Iterable[Any]) -> tuple[list[Any], list[str]]:
    """Strips Follow Subject can work on: a Make Vertical centre crop, a part of a Track All split (the top one: the run
    keys both) or a part of the other splits (half, top or bias: that part alone, #741)."""
    ok, skipped = [], []
    level = list(scene.sequence_editor.strips_all) if scene.sequence_editor else []
    strips = list(strips)
    # Half and Half / bias parts: one part at a time.  Both selected and one of them active: that one; neither: refused (#741).
    active = getattr(getattr(scene.sequence_editor, "active_strip", None), "name", None)
    keep, pairs = ra.pick_parts(level, [s.name for s in strips], active, only_fixed=True)
    if pairs:
        skipped.append("Select one part to follow its subject, or use Track All for both")
    strips = [s for s in strips if s.name in keep]
    for s in strips:
        tag = ra.tag_of(s)
        if _is_fixed_part(s):
            why = ra._problem(s)                                  # pylint: disable=protected-access
            if why:
                skipped.append("{:s} ({:s})".format(s.name, why))
            elif s not in ok:
                ok.append(s)
            continue
        if tag is not None and tag["layout"] == "track_all":
            base = s if tag["part"] == 0 else ra.find_partner(level, s)
            if base is not None and base.name not in {o.name for o in ok}:
                ok.append(base)
            elif base is None:
                skipped.append("{:s} (its other part is missing)".format(s.name))
            continue
        more, why = reframe._follow_targets(scene, [s])          # pylint: disable=protected-access
        ok.extend(more)
        skipped.extend(why)
    return ok, skipped


def _frame_targets(scene: Any, strips: Iterable[Any], pairs: list[str]) -> tuple[list[Any], list[str]]:
    """The strips Frame Subject works on (#758): as :func:`_targets`, except that both parts of a Half and Half or bias split
    selected with neither active are one target (the top part, named in *pairs*): each part is framed on its own subject, and a
    strip never framed is a target too (it gets its Centre Crop when a subject is found)."""
    strips = list(strips)
    level = list(scene.sequence_editor.strips_all) if scene.sequence_editor else []
    active = getattr(getattr(scene.sequence_editor, "active_strip", None), "name", None)
    _keep, refused = ra.pick_parts(level, [s.name for s in strips], active, only_fixed=True)
    bare = [s for s in strips if reframe.is_unframed(s)]
    ok, skipped = _targets(scene, [s for s in strips if (ra.tag_of(s) or {}).get("group") not in refused and s not in bare])
    ok.extend(bare)
    for s in strips:
        tag = ra.tag_of(s)
        if tag is not None and tag["group"] in refused and tag["part"] == 0:
            why = ra._problem(s)                                  # pylint: disable=protected-access
            if why:
                skipped.append("{:s} ({:s})".format(s.name, why))
            else:
                ok.append(s)
                pairs.append(s.name)
    return ok, skipped


# -- applying ----------------------------------------------------------------------------------------------

_WORDS = {"face": "the face", "person": "the person", "pointer": "the pointer", "pip": "what moves", "screen": "what moves"}


def _spot_line(scene: Any, strip: Any, track: Any, auto_key: bool, at: int | None = None) -> tuple[str, bool]:
    """Frame *strip* on *track*'s subject at frame *at*; ``(the words for the report line, whether anything changed)``.  A strip
    never framed gets its Centre Crop only now that there is a subject."""
    spot = sf.subject_spot(track)
    if spot is None:
        return "no subject found near this frame: left as it was", False
    try:
        if reframe.is_unframed(strip):
            reframe.frame_unframed(scene, [strip])
        how = reframe.frame_subject(scene, strip, track.kind, spot, auto_key, at)
    except reframe.ReframeError as ex:
        return str(ex), False
    return "framed on {:s}{:s}".format(_WORDS.get(track.kind, "the subject"), "; " + how if how else ""), True


def _assign(looks: list, spots: list) -> list[int | None]:
    """Which subject goes to which part, by where each part looks now (#758, so a Swap stays): the subject nearer to what a part
    shows goes to that part.  *looks*: ``(u, v)`` of each part (``None``: unknown), *spots*: the subjects' ``(cx, cy, ...)`` (``cy``
    from the top).  Returns, per part, the index of its subject or ``None`` (left as it was)."""
    def dist(look: Any, spot: Any) -> float:
        return 0.0 if look is None else ((look[0] - spot[0]) ** 2 + (look[1] - (1.0 - spot[1])) ** 2) ** 0.5
    parts = len(looks)
    have = [i for i, sp in enumerate(spots) if sp is not None]
    if len(have) >= parts:
        straight = sum(dist(looks[i], spots[i]) for i in range(parts))
        crossed = sum(dist(looks[i], spots[parts - 1 - i]) for i in range(parts))
        return list(range(parts)) if straight <= crossed else list(range(parts - 1, -1, -1))
    if not have:
        return [None] * parts
    near = min(range(parts), key=lambda i: dist(looks[i], spots[have[0]]))
    return [have[0] if i == near else None for i in range(parts)]


def apply_frame(scene: Any, results: dict[str, Any], auto_key: bool, pairs: Iterable[str] = (),
                frame: int | None = None) -> tuple[list[str], bool]:
    """Frame each shot once on what was found (#758); the lines for the report and whether anything changed.  The subject is the
    one of the segment that holds the playhead's moment (*frame*, kept inside the strip: the frame it was looked at).  A part of
    a Half and Half / bias split is framed alone; both parts (*pairs*, or Track All's) each on the subject nearer to what it
    shows."""
    lines: list[str] = []
    changed = False
    level = list(scene.sequence_editor.strips_all) if scene.sequence_editor else []
    for name, analysis in results.items():
        strip = scene.sequence_editor.strips_all.get(name) if scene.sequence_editor else None
        if strip is None:
            continue
        left, right = shown(strip, scene)
        at = None if frame is None else min(max(int(frame), left), right - 1)
        tag = ra.tag_of(strip)
        both = tag is not None and (name in pairs or tag["layout"] == "track_all")
        first = (sf.track_at(analysis, at) if at is not None else (analysis.primary[0] if analysis.primary else None))
        second = (sf.track_at(analysis, at, True) if at is not None else (analysis.secondary[0] if analysis.secondary else None))
        if not both:
            text, did = _spot_line(scene, strip, first, auto_key, at)
            lines.append("{:s}: {:s}".format(name, text))
            changed = changed or did
            continue
        other = ra.find_partner(level, strip)
        if other is None:
            lines.append("{:s}: its other part is missing".format(name))
            continue
        parts = [strip, other]
        spots = [sf.subject_spot(first), sf.subject_spot(second)]
        looks = [reframe.part_look(scene, p) for p in parts]
        words = []
        for label, part, pick in zip(("top", "bottom"), parts, _assign(looks, spots)):
            if pick is None:
                words.append("{:s} no subject found near this frame: left as it was".format(label))
                continue
            text, did = _spot_line(scene, part, (first, second)[pick], auto_key, at)
            words.append("{:s} {:s}".format(label, text))
            changed = changed or did
        lines.append("{:s}: {:s}".format(name, "; ".join(words)))
    return lines, changed


def _frame_found(scene: Any, results: dict[str, Any], state: dict[str, Any]) -> tuple[list[str], bool]:
    once = state["once"]
    return apply_frame(scene, results, once["auto_key"], state.get("pairs", ()), once["frame"])


def clear_strip_keys(scene: Any, strip: Any) -> int:
    """Remove the keys on *strip*'s transform and crop (a Track All part's); how many curves went."""
    prefixes = tuple(getattr(strip, group).path_from_id() + "." for group in ("transform", "crop"))
    gone = 0
    for bag in reframe._channelbags(scene):                       # pylint: disable=protected-access
        for fc in list(bag.fcurves):
            if fc.data_path.startswith(prefixes):
                bag.fcurves.remove(fc)
                gone += 1
    return gone


def _key_part(scene: Any, strip: Any, index: int, tracks: list, fps: float, sw: int, sh: int,
              fw: int, fh: int, motion: str = fmo.AUTOMATIC) -> fmo.Motion:
    """Frame the Track All part *strip* on its subject (#758): one static framing and no keys when the subject stays put, else
    the simplified keys.  What was written (``kind`` ``none``: nothing found, the part is left as it is)."""
    rect = rl.part_rects("track_all", fw, fh)[index]
    result, zoom = sf.part_motion(tracks, rect[2] - rect[0], rect[3] - rect[1], sw, sh, fps, motion)
    if result.kind == "none":
        clear_strip_keys(scene, strip)
        return result
    clear_strip_keys(scene, strip)
    if result.kind == "static":
        u, v = result.position
        ra._show(strip, "track_all", index, rl.Framing(u, v, zoom), sw, sh, fw, fh)          # pylint: disable=protected-access
        return result
    for frame, (u, v) in result.keys:
        part = rl.part_for(index, rect, sw, sh, fw, fh, rl.Framing(u, v, zoom), margin=True)      # keyed: a pixel of margin (#741)
        ra.set_part(strip, part)
        for group, prop in _KEYED_PROPS:
            getattr(strip, group).keyframe_insert(prop, frame=frame)
    for bag in reframe._channelbags(scene):                       # pylint: disable=protected-access
        for fc in bag.fcurves:
            if fc.data_path.startswith((strip.transform.path_from_id() + ".", strip.crop.path_from_id() + ".")):
                for kp in fc.keyframe_points:
                    kp.interpolation = 'LINEAR'
    return result


def apply_split(scene: Any, base_name: str, analysis: Any, motion: str = fmo.AUTOMATIC) -> str:
    """Key the two parts of the Track All split of *base_name*: the top follows the main subject, the bottom
    the second one; without a second one the bottom keeps its fixed crop.  The status text."""
    from . import reframe_layouts
    level = reframe_layouts._level_strips(scene)                  # pylint: disable=protected-access
    base = {s.name: s for s in level}.get(base_name)
    other = ra.find_partner(level, base) if base is not None else None
    if base is None or other is None:
        return "{:s}: the split's two parts were not found".format(base_name)
    backend = reframe_layouts.BlenderBackend(scene)
    sw, sh = backend.source_size(base)
    fw, fh = backend.canvas_size(scene)
    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    top = _key_part(scene, base, 0, list(analysis.primary), fps, sw, sh, fw, fh, motion)
    other = {s.name: s for s in reframe_layouts._level_strips(scene)}[other.name]   # pylint: disable=protected-access
    second = [t for t in analysis.secondary if t is not None]
    bottom = _key_part(scene, other, 1, second, fps, sw, sh, fw, fh, motion) if second else fmo.Motion("none")
    return split_status(base_name, analysis, second, top, bottom)


def follow_part(scene: Any, strip: Any, tag: dict, analysis: Any, layout: str = "single", motion: str = fmo.AUTOMATIC) -> str:
    """Frame *strip*, a part of Half and Half or a bias split, on the main subject (#741): the part's own Frame Inside framing,
    the way Track All frames its top part; the other part is untouched.  A subject that stays put gets one static framing and
    no keys (#758), else the simplified keys.  The status text."""
    if not analysis.primary:
        return "{:s}: no subject found, the part keeps its framing".format(strip.name)
    from . import reframe_layouts
    backend = reframe_layouts.BlenderBackend(scene)
    try:
        sw, sh = backend.source_size(strip)
    except ra.LayoutError as ex:
        return "{:s}: {!s}".format(strip.name, ex)
    fw, fh = backend.canvas_size(scene)
    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    rect = rl.part_rects(tag["layout"], fw, fh)[tag["part"]]
    result, zoom = sf.part_motion(list(analysis.primary), rect[2] - rect[0], rect[3] - rect[1], sw, sh, fps, motion)
    if result.kind == "none":
        return "{:s}: no subject found, the part keeps its framing".format(strip.name)
    kind = analysis.primary[0].kind
    note = " (the Layout choice is ignored: a part follows one subject)" if layout != "single" else ""
    if result.kind == "static":
        u, v = result.position
        backend.clear_keys(scene, strip)
        ra._show(strip, tag["layout"], tag["part"], rl.Framing(u, v, zoom), sw, sh, fw, fh)      # pylint: disable=protected-access
    else:
        # The keys are the part's Frame Inside keys (Pan and Zoom go on from them): the zoom is one per part so a straight line
        # between two keys is exact, and the keyed part has a pixel of margin at the seam.
        ra.key_inside(scene, strip, backend, {int(f): (u, v, zoom) for f, (u, v) in result.keys})
    return "{:s}: this part: {:s}; the other part is untouched. Reset Framing gives it back{:s}".format(
        strip.name, fmo.sentence(result, kind), note)


def split_status(base_name: str, analysis: Any, second: list, top: fmo.Motion, bottom: fmo.Motion) -> str:
    """The status text of a framed split: what each part does (#758), or which of the two was not found (#732)."""
    kind = analysis.primary[0].kind
    if not second:
        if getattr(analysis, "forced", False):          # a face is confirmed in the camera box, the screen below did not move
            return "{:s}: top: {:s}; no screen activity found, so the bottom keeps its centre crop".format(
                base_name, fmo.sentence(top, kind))
        return "{:s}: one subject found; top: {:s}; the bottom keeps its crop".format(base_name, fmo.sentence(top, kind))
    return "{:s}: top: {:s}; bottom: {:s}".format(base_name, fmo.sentence(top, kind), fmo.sentence(bottom, second[0].kind))


def _single(scene: Any, results: dict[str, Any], replaced: dict[str, int] | None = None, motion: str = fmo.AUTOMATIC,
            kinds: dict[str, str] | None = None) -> dict[str, int]:
    """Frame the shots that stay one crop on the subject's pan (smoothed per shot, never across a cut)."""
    fps = scene.render.fps / (scene.render.fps_base or 1.0)
    samples = {name: sf.follow_samples(list(a.primary), fps) for name, a in results.items()}
    return reframe.apply_follow(scene, samples, smooth=False, replaced=replaced, motion=motion, kinds=kinds)


def _camera_hint(analysis: Any, layout: str) -> str:
    """#732: a small picture in a corner changes like a face camera but no face was found in it: say what to try.  Only said for
    Layout Automatic; the framing is never changed by it."""
    if getattr(analysis, "camera", None) is None or getattr(analysis, "forced", False) or layout != "auto":
        return ""
    return "; a small picture in a corner may be a face camera: Faces and Screen splits on it when the model finds a face in it"


def apply_results(scene: Any, results: dict[str, Any], layout: str, motion: str = fmo.AUTOMATIC) -> list[str]:
    """Apply each shot's analysis; the lines to tell the artist."""
    from . import reframe_layouts
    lines: list[str] = []
    singles: dict[str, Any] = {}
    for name, analysis in results.items():
        strip = scene.sequence_editor.strips_all.get(name) if scene.sequence_editor else None
        if strip is None:
            continue
        tagged = ra.tag_of(strip)
        if _is_fixed_part(strip):
            lines.append(follow_part(scene, strip, tagged, analysis, layout, motion))
            continue
        in_split = tagged is not None and tagged["layout"] == "track_all"
        if not analysis.primary:
            lines.append("{:s}: no subject found, it keeps the centre crop{:s}".format(name, _camera_hint(analysis, layout)))
            continue
        want_split = in_split or analysis.layout == "split"
        if want_split and not in_split:
            _READY[name] = analysis
            _READY_MOTION[name] = motion
            out = reframe_layouts.build(scene, "track_all", [name])
            _READY.pop(name, None)
            _READY_MOTION.pop(name, None)
            if out.get("status") != "ok":
                lines.append("{:s}: could not build the split ({:s})".format(name, out.get("message", "")))
                continue
            lines.append(out.get("tracking") or "{:s}: split".format(name))
        elif want_split:
            lines.append(apply_split(scene, name, analysis, motion))
        else:
            singles[name] = analysis
            if layout == "split" and not any(analysis.secondary):
                lines.append("{:s}: only one subject found, so it stays one crop".format(name))
    if singles:
        replaced: dict[str, int] = {}
        kinds: dict[str, str] = {}
        keyed = _single(scene, singles, replaced, motion, kinds)
        for name, n in keyed.items():
            kind = singles[name].primary[0].kind
            gone = replaced.get(name, 0)
            static = kinds.get(name) == "static"
            lines.append("{:s}: {:s}{:s}{:s}{:s}".format(
                name, "" if static else "one crop ", fmo.describe(static, n, kind), "; replaced {:d} framing key{:s}".format(gone, "" if gone == 1 else "s") if gone else "",
                _camera_hint(singles[name], layout)))
    return lines


def consume_ready(scene: Any, names: list[str]) -> str:
    """The Track All build asks for tracking: if the analysis is ready, apply it now (else ``""``)."""
    done = []
    for name in names:
        analysis = take_ready(name)
        motion = _READY_MOTION.pop(name, fmo.AUTOMATIC)
        if analysis is not None:
            done.append(apply_split(scene, name, analysis, motion))
    return "; ".join(done)


# -- the timer ------------------------------------------------------------------------------------------------

def _poll() -> float | None:
    thread, state = _RUN.get("thread"), _RUN.get("state")
    if thread is None or state is None:
        return None
    if thread.is_alive():
        done, total = state.get("done", 0), state.get("total", 0)
        if state.get("faces") and done != _RUN.get("asked") and not state.get("starting"):
            _RUN["asked"] = done             # a new request is out: the line counts it and its seconds start again
            _PROGRESS.step("asking the model, request {:d} of {:d}".format(min(done + 1, total), total))
        _PROGRESS.refresh()
        return 0.5
    _RUN.clear()
    scene = bpy.data.scenes.get(state["scene"])
    msg = state["error"]
    lines: list[str] = []
    changed = True                                              # Frame Subject: False when it found nothing (no undo step then)
    who, did = _words(state.get("once"))
    if state.get("cancelled"):
        msg = "{:s}: stopped, nothing {:s}.".format(who, did)
    elif not msg and scene is None:
        msg = who + ": the scene {!r} was not found (removed or undone), nothing {:s}.".format(state["scene"], did)
    elif not msg and state["results"] is not None:
        try:
            if state.get("once"):
                lines, changed = _frame_found(scene, state["results"], state)
                msg = "Frame subject: " + ("; ".join(lines) or "nothing to frame") + "."
            else:
                lines = apply_results(scene, state["results"], state["layout"], state.get("motion", fmo.AUTOMATIC))
                msg = "Follow subject: " + ("; ".join(lines) or "nothing to key") + "."
        except Exception as ex:  # pylint: disable=broad-exception-caught
            msg = "{:s} failed part-way, what was changed stays (Ctrl+Z takes it back): {!s}".format(who, ex)
        try:
            if changed:
                bpy.ops.ed.undo_push(message="Frame Subject" if state.get("once") else "Follow Subject")      # also after a failure: one step to take back
        except Exception:  # pylint: disable=broad-exception-caught
            pass
    elif msg:
        msg = who + " failed: " + msg
    if state.get("faces_lost"):
        msg += " The model gave no answer ({:s}): faces were dropped from that point, only what moves was used.".format(
            state["faces_lost"])
    if state["note"]:
        msg += state["note"]
    if state["skipped"]:
        msg += " Skipped: " + "; ".join(state["skipped"]) + "."
    print("[Coworker] " + msg)
    if state.get("cancelled"):
        _PROGRESS.finish("stopped after {elapsed}: nothing was " + did)
    elif state["error"] or state["results"] is None:
        _PROGRESS.finish("stopped after {elapsed}: it did not finish, nothing was " + did)
    else:
        _PROGRESS.finish("done in {elapsed}")
    _RUN["last"] = {"message": msg, "lines": lines}
    if state.get("on_done"):
        try:
            state["on_done"](msg, lines)
        except Exception:  # pylint: disable=broad-exception-caught
            pass
    reframe._tell(msg)                                           # pylint: disable=protected-access
    return None


def _on_load(*_args: Any) -> None:
    """A file is loading: a run belongs to the old file.  The worker is told to stop, its answer dropped, the line ends
    (nothing was done, so no done line) and Follow Subject works again."""
    state = _RUN.get("state")
    if state is not None:
        state["cancel"] = True
    _RUN.clear()
    _PROGRESS.reset()


_HANDLER: list[Any] = []


def register() -> None:
    handlers = getattr(getattr(getattr(bpy, "app", None), "handlers", None), "load_pre", None)
    if handlers is not None and not _HANDLER:
        persistent = getattr(bpy.app.handlers, "persistent", lambda fn: fn)
        _HANDLER.append(persistent(lambda *_a: _on_load()))
        handlers.append(_HANDLER[0])


def unregister() -> None:
    handlers = getattr(getattr(getattr(bpy, "app", None), "handlers", None), "load_pre", None)
    while handlers is not None and _HANDLER and _HANDLER[0] in handlers:
        handlers.remove(_HANDLER[0])
    _HANDLER.clear()
    for timer in (_poll, _begin):
        if bpy.app.timers.is_registered(timer):
            bpy.app.timers.unregister(timer)
    _on_load()
    StatusBar.forget()
