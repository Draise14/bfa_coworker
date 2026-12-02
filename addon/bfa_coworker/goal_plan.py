# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Pinned goal & plan memory (Tier 3 hardening).

Compaction summarizes old turns into a lossy memory note, and the request
builder trims the oldest messages to fit a small local window.  Both used to
erase the one thing a long task needs most: *what the user asked for* and
*how far along the agent is*.  This module keeps that state OUTSIDE the
compactable conversation:

* ``session_goal`` -- the first real request of the thread (the intent).
* ``turn_goal``    -- the request the user sent most recently.
* ``steps``        -- a short plan the model maintains through the local
  ``update_plan`` tool (never sent to the MCP server).
* ``user_notes``   -- free text the user adds by editing the plan file.

The state is rendered into a small block appended to the system prompt of
every request, so no compaction, trim or memory-writer failure can lose it.
It is mirrored to an editable ``Coworker Plan.md`` text datablock by the UI
(see ``ui_chat``), and parsed back when the user edits that file.

Deliberately free of ``bpy`` so it can be unit-tested outside Blender.
"""

from __future__ import annotations

import json
import re
from typing import Any

__all__ = (
    "CARRY_OUT_PREFIX",
    "GoalPlan",
    "PROPOSED_LABEL",
    "PLAN_DONE",
    "PLAN_PROPOSED",
    "PLAN_RUNNING",
    "active_for_turn",
    "auto_progress",
    "carry_out_message",
    "finish",
    "propose",
    "start",
    "PLAN_TOOL_NAME",
    "PLAN_TOOL_SCHEMA",
    "PLAN_TEXT_NAME",
    "request_text",
)

# Name of the local plan tool (intercepted by the turn loop like
# ``load_tools``; never forwarded to the MCP server).
PLAN_TOOL_NAME = "update_plan"

# Text datablock the plan is mirrored to.  Deliberately NOT ``Coworker_*``:
# those code-history texts are wiped by "New Thread" and ignored by entity
# tracking under that prefix.
PLAN_TEXT_NAME = "Coworker Plan.md"

# Size caps.  The goal is kept generously (a detailed brief must survive), the
# plan is kept short (small models follow 3-8 steps far better than 20).
_SESSION_GOAL_CHARS = 700
_TURN_GOAL_CHARS = 500
_STEP_CHARS = 120
_MAX_STEPS = 12
_NOTES_CHARS = 500

# The plan's state (#736).  A plan made in Plan mode is only PROPOSED; it RUNS once it is carried
# out; it is DONE when every step is.  (A Stop, in Auto mode or not, leaves it running.)
PLAN_PROPOSED = "proposed"
PLAN_RUNNING = "running"
PLAN_DONE = "done"
_PLAN_STATES = (PLAN_PROPOSED, PLAN_RUNNING, PLAN_DONE)

# What a request in another mode is told about a proposed plan, above its steps.
PROPOSED_LABEL = ("Proposed plan, NOT started: carry it out only if the current request asks for it "
                  "(for example 'go ahead'); then call update_plan(current=1) first. Otherwise ignore it.")
# How the message of "Carry Out the Plan" begins: seeing it as a request starts the plan.
CARRY_OUT_PREFIX = "Carry out the plan now ("

_STATUSES = ("todo", "doing", "done")
_MARK = {"todo": " ", "doing": ">", "done": "x"}
_MARK_TO_STATUS = {" ": "todo", "": "todo", ">": "doing", "~": "doing",
                   "x": "done", "X": "done"}

PLAN_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": PLAN_TOOL_NAME,
        "description": (
            "Keep a short step plan for multi-step requests (3+ steps). "
            "Call once with `steps` to set the plan, then call with `done` "
            "(step numbers) as you finish steps. The plan is pinned in your "
            "instructions and survives context compaction."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Full ordered list of short steps (replaces the plan).",
                },
                "done": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "1-based numbers of steps that are now finished.",
                },
                "current": {
                    "type": "integer",
                    "description": "1-based number of the step you are working on now.",
                },
            },
        },
    },
}


def request_text(content: Any) -> str:
    """Flatten a user message ``content`` into goal text.

    Multimodal content keeps its text blocks and notes attached images (the
    image itself cannot be pinned, but knowing one was attached matters:
    "make it look like the image" is meaningless without that hint).
    """
    if isinstance(content, list):
        texts: list[str] = []
        images = 0
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "image_url" or "image_url" in block:
                images += 1
            elif block.get("text"):
                texts.append(str(block.get("text")))
        text = " ".join(texts).strip()
        if images:
            text = "{:s} (+{:d} image{:s} attached)".format(
                text, images, "" if images == 1 else "s").strip()
        return text
    return str(content or "").strip()


def _norm(text: str) -> str:
    """Normalize step text for matching (case, punctuation, spacing)."""
    return " ".join(re.sub(r"[^\w\s]", " ", str(text or "").lower()).split())


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


_HIDDEN = "***"


def restore_hidden(new: str, old: str, shown: Any) -> str:
    """*new* is what the plan text showed for *old* (``shown(old)``), maybe edited.  Unchanged:
    *old* itself.  Edited but with the same number of ``***`` as *old* has hidden keys: those
    ``***`` get the keys back, in order.  Anything else: *new*, as typed."""
    hidden = shown(old)
    if new == hidden:
        return old
    parts = hidden.split(_HIDDEN)
    count = len(parts) - 1
    if count < 1 or new.count(_HIDDEN) != count or not old.startswith(parts[0]):
        return new
    keys: list[str] = []
    pos = len(parts[0])
    for n in range(1, len(parts)):
        sep = parts[n]
        if n == len(parts) - 1:
            if not old.endswith(sep) or len(old) - len(sep) < pos + 1:
                return new
            keys.append(old[pos:len(old) - len(sep)])
        else:
            at = old.find(sep, pos + 1) if sep else -1
            if at < 0:
                return new
            keys.append(old[pos:at])
            pos = at + len(sep)
    pieces = new.split(_HIDDEN)
    return "".join(pieces[i] + (keys[i] if i < len(keys) else "") for i in range(len(pieces)))


def active_for_turn(plan: Any) -> bool:
    """The one question every path asks before it feeds the plan to a model or acts on it
    (the pinned block, the round and wrap-up notes, ticking by the model's words, Auto mode):
    True only while the plan RUNS (#736)."""
    return bool(getattr(plan, "steps", None)) and getattr(plan, "state", "") == PLAN_RUNNING


def auto_progress(plan: Any) -> tuple[int, int]:
    """``(done, total)`` as Auto mode sees the plan: a plan that is not running (only
    proposed) is no plan to carry on, so total is 0 and Auto stops with "no plan" (#736)."""
    done, total = plan.progress()
    if total and not active_for_turn(plan) and getattr(plan, "state", "") != PLAN_DONE:
        return done, 0
    return done, total


def carry_out_message(plan: Any) -> str:
    """The message of Carry Out the Plan.  Making it changes nothing: the plan runs when it is
    sent as a request (:meth:`GoalPlan.set_request` sees :data:`CARRY_OUT_PREFIX`), so a send that
    is cancelled leaves the plan as it was (#736)."""
    done, total = plan.progress()
    step = (plan.next_step() or {}).get("text", "")
    return ("{:s}{:d}/{:d} done), step by step, starting with: {:s}. "
            "Keep the plan updated as you finish each step.".format(CARRY_OUT_PREFIX, done, total, step))


def propose(plan: Any, replaces: bool = False) -> None:
    """Plan mode made or refined the plan: it is proposed, unless it already runs (a plan under
    way that is refined stays running).  A NEW plan (*replaces*: none of its steps is one of the
    running plan's) takes the place of the running one and is proposed."""
    if plan.steps and plan.state != PLAN_PROPOSED and (plan.state != PLAN_RUNNING or replaces):
        plan.state = PLAN_PROPOSED
        plan.revision += 1


def start(plan: Any) -> bool:
    """The plan is carried out: Carry Out the Plan went out, Auto mode was started for it, or the
    model works it with update_plan in a normal turn.  True if the state changed."""
    if plan.steps and plan.state != PLAN_RUNNING:
        plan.state = PLAN_RUNNING
        plan.revision += 1
        return True
    return False


def finish(plan: Any) -> None:
    """Every step is done."""
    if plan.steps and not plan.pending_steps() and plan.state != PLAN_DONE:
        plan.state = PLAN_DONE
        plan.revision += 1


class GoalPlan:
    """Pinned goal + plan state for one chat thread."""

    def __init__(self) -> None:
        self.session_goal: str = ""
        self.turn_goal: str = ""
        self.steps: list[dict[str, str]] = []
        self.user_notes: str = ""
        # Bumped on every change so the UI knows when to rewrite the file.
        self.revision: int = 0
        # Steps completed during the CURRENT request (progress signal for the
        # auto-continue decision).
        self.done_this_request: int = 0
        # The plan's one state (#736): "" (no plan), proposed / running / done.  It
        # changes only through propose / start / finish below; every path that feeds the
        # plan to a model or acts on it asks active_for_turn().
        self.state: str = ""
        self.request_mode: str = ""     # the mode of the latest real request (not saved)

    # -- lifecycle ---------------------------------------------------------

    def reset(self) -> None:
        self.__init__()  # type: ignore[misc]

    def _touch(self) -> None:
        self.revision += 1

    def note_mode(self, mode: str) -> None:
        """A turn that is no goal (an Ask question) is in *mode*: later reads of the plan see it."""
        self.request_mode = str(mode or "")

    def set_request(self, content: Any, mode: str = "") -> None:
        """Record a new real user request (goal capture).

        The first request of the thread becomes the session goal.  Each
        request becomes the turn goal.  A plan whose steps are all done is
        cleared (a new request starts a new plan); an unfinished plan is kept
        so "continue" picks up where it left off -- the model can replace it.
        """
        text = request_text(content)
        if not text:
            return
        if text.startswith("[Auto mode]") or text.startswith("[Helpers]"):
            return          # Auto mode's "continue" (#177), helper results (#479): the goal stays yours
        self.request_mode = str(mode or "")
        if not self.session_goal:
            self.session_goal = _clip(text, _SESSION_GOAL_CHARS)
        self.turn_goal = _clip(text, _TURN_GOAL_CHARS)
        if self.steps and not self.pending_steps():
            self.steps = []
            self.state = ""
        if text.startswith(CARRY_OUT_PREFIX):
            start(self)         # Carry Out the Plan really went out (#736)
        self.done_this_request = 0
        self._touch()

    # -- plan --------------------------------------------------------------

    def pending_steps(self) -> list[dict[str, str]]:
        return [s for s in self.steps if s.get("status") != "done"]

    def clear_plan(self) -> None:
        """Clear in the Plan panel: the steps and notes go (the goals stay pinned)."""
        self.steps = []
        self.user_notes = ""
        self.state = ""
        self._touch()

    def next_step(self) -> dict[str, str] | None:
        for s in self.steps:
            if s.get("status") == "doing":
                return s
        pend = self.pending_steps()
        return pend[0] if pend else None

    def progress(self) -> tuple[int, int]:
        """``(done, total)`` step counts."""
        return (sum(1 for s in self.steps if s.get("status") == "done"),
                len(self.steps))

    def apply_update(self, args: dict[str, Any] | None, mode: str | None = None) -> str:
        """Handle an ``update_plan`` tool call.  Returns the tool result text.

        Lenient by design (small models send odd shapes): ``steps`` may be a
        list of strings or of ``{"text"/"step", "status"/"done"}`` dicts, or
        one newline-separated string; ``done`` may be ints or numeric strings;
        markdown checkboxes in step text are honoured.

        *mode* is the chat mode of the turn that made the update (default: the latest
        request's): in Plan mode the plan is proposed (a running plan stays running); in
        another mode the model is working the plan, so it runs (#736).
        """
        args = args if isinstance(args, dict) else {}
        mode = self.request_mode if mode is None else str(mode or "")
        changed = False
        was_state = self.state
        old_texts = {_norm(s["text"]) for s in self.steps}
        sent_steps = False          # the call carried steps ...
        same_steps = False          # ... and every one is a step the plan already had
        raw_steps = args.get("steps")
        if isinstance(raw_steps, str):
            raw_steps = [ln for ln in raw_steps.splitlines() if ln.strip()]
        if isinstance(raw_steps, list) and raw_steps:
            new_steps: list[dict[str, str]] = []
            # Re-sending the same plan must not undo progress: a step whose
            # text matches an existing one keeps its status unless the new
            # item states one explicitly (small models often re-send the
            # whole list as their way of "updating" it).
            _known = {_norm(s["text"]): s["status"] for s in self.steps}
            for item in raw_steps[:_MAX_STEPS]:
                status = ""
                if isinstance(item, dict):
                    text = str(item.get("text") or item.get("step")
                               or item.get("title") or "")
                    st = str(item.get("status") or "").lower()
                    if item.get("done") is True or st in ("done", "complete", "completed"):
                        status = "done"
                    elif st in ("doing", "in_progress", "active", "current"):
                        status = "doing"
                else:
                    text = str(item)
                m = re.match(r"^\s*(?:[-*]\s*)?(?:\d+[.)]\s*)?\[([ xX>~]?)\]\s*(.*)$", text)
                if m:
                    status = _MARK_TO_STATUS.get(m.group(1), "todo")
                    text = m.group(2)
                else:
                    text = re.sub(r"^\s*(?:[-*]\s*)?\d+[.)]\s*", "", text)
                text = _clip(text, _STEP_CHARS)
                if text:
                    if not status:
                        status = _known.get(_norm(text), "todo")
                    new_steps.append({"text": text, "status": status})
            if new_steps:
                sent_steps = True
                same_steps = all(_norm(s["text"]) in old_texts for s in new_steps)
                self.steps = new_steps
                changed = True
        done = args.get("done")
        if isinstance(done, (int, str)):
            done = [done]
        if isinstance(done, list):
            for n in done:
                i = self._step_index(n)
                if i is not None and self.steps[i]["status"] != "done":
                    self.steps[i]["status"] = "done"
                    self.done_this_request += 1
                    changed = True
        current = args.get("current")
        if current is not None:
            ci = self._step_index(current)
            if ci is not None and self.steps[ci]["status"] != "done":
                for j, s in enumerate(self.steps):
                    if s["status"] == "doing":
                        # Moving on to a LATER step means the earlier one is
                        # finished; jumping back just pauses it.
                        if j < ci:
                            s["status"] = "done"
                            self.done_this_request += 1
                        else:
                            s["status"] = "todo"
                self.steps[ci]["status"] = "doing"
                changed = True
        if changed and self.steps and not any(
                s["status"] == "doing" for s in self.steps):
            # Always show which step is being worked on.
            nxt = next((s for s in self.steps if s["status"] == "todo"), None)
            if nxt is not None:
                nxt["status"] = "doing"
        if changed:
            if self.steps:
                if mode in ("PLAN", "ASK"):
                    # a plan with none of the running plan's steps is a NEW plan, not a refinement
                    propose(self, replaces=sent_steps and not any(
                        _norm(s["text"]) in old_texts for s in self.steps))
                else:
                    start(self)
                if self.state == PLAN_RUNNING and not self.pending_steps():
                    finish(self)
            self._touch()
        if not self.steps:
            return ("No plan set. Call update_plan with `steps` (a short "
                    "ordered list) to create one.")
        d, t = self.progress()
        result = "Plan updated ({:d}/{:d} done):\n{:s}".format(d, t, self._steps_text())
        if (changed and was_state == PLAN_PROPOSED and self.state == PLAN_RUNNING
                and (same_steps or not sent_steps)):
            result = "The proposed plan is now started.\n" + result     # the model chose it (#736)
        return result

    def _step_index(self, ref: Any) -> int | None:
        """Resolve a step reference: a 1-based number, or (part of) its text."""
        try:
            i = int(str(ref).strip().rstrip(".")) - 1
            return i if 0 <= i < len(self.steps) else None
        except (TypeError, ValueError):
            pass
        key = _norm(str(ref or ""))
        if not key:
            return None
        for i, s in enumerate(self.steps):
            if _norm(s["text"]) == key:
                return i
        for i, s in enumerate(self.steps):
            nt = _norm(s["text"])
            if key in nt or nt in key:
                return i
        # Every word of the reference appears in the step ("ground posts"
        # -> "Ground the posts").
        words = set(key.split())
        for i, s in enumerate(self.steps):
            if words and words <= set(_norm(s["text"]).split()):
                return i
        return None

    # Progress the model REPORTS in its own words -- "Step 2 is done",
    # "Completed step 3", "\u2713 4", "[x] Fix the roof", "All steps are done".
    # Small models narrate progress far more reliably than they call a
    # bookkeeping tool, so the plan ticks off from the narration too.
    _DONE_PATTERNS = (
        re.compile(r"\bsteps?\s*#?(\d+)(?:\s*(?:,|and|&)\s*#?(\d+))*\s*(?:is|are|has been|have been|now)?\s*"
                   r"(?:done|complete[d]?|finished)\b", re.IGNORECASE),
        re.compile(r"\b(?:completed|finished|done with)\s+step\s*#?(\d+)", re.IGNORECASE),
        re.compile(r"[\u2713\u2714\u2705]\s*(?:step\s*)?#?(\d+)\b", re.IGNORECASE),
    )
    _ALL_DONE_RE = re.compile(
        r"\ball (?:\w+ )?(?:steps|plan steps|of the steps)\s+(?:are|have been)\s+"
        r"(?:done|complete[d]?|finished)\b", re.IGNORECASE)
    _CHECKED_RE = re.compile(r"^\s*(?:[-*]\s*)?\[[xX]\]\s*(.+)$", re.MULTILINE)

    def note_progress_from_text(self, text: str) -> int:
        """Tick off steps the model reported finished in *text*.  Returns count."""
        if not text or not active_for_turn(self):
            return 0            # a plan only proposed is never ticked by the model's words (#736)
        hits: set[int] = set()
        for pat in self._DONE_PATTERNS:
            for m in pat.finditer(text):
                for g in m.groups():
                    if g:
                        i = self._step_index(g)
                        if i is not None:
                            hits.add(i)
        for m in self._CHECKED_RE.finditer(text):
            i = self._step_index(m.group(1))
            if i is not None:
                hits.add(i)
        if self._ALL_DONE_RE.search(text):
            hits.update(range(len(self.steps)))
        newly = [i for i in sorted(hits) if self.steps[i]["status"] != "done"]
        if not newly:
            return 0
        self.apply_update({"done": [i + 1 for i in newly]})
        return len(newly)

    def mark_active_if_idle(self) -> bool:
        """After real work happened, make sure some open step shows as active."""
        if not self.steps or any(s["status"] == "doing" for s in self.steps):
            return False
        nxt = next((s for s in self.steps if s["status"] == "todo"), None)
        if nxt is None:
            return False
        nxt["status"] = "doing"
        self._touch()
        return True

    def _steps_text(self, collapse_done: bool = False, marks: bool = True) -> str:
        if not marks:               # a proposed plan: the steps, no progress marks
            return "\n".join(" {:d}. {:s}".format(i, s["text"]) for i, s in enumerate(self.steps, 1))
        lines: list[str] = []
        done_run: list[int] = []
        for i, s in enumerate(self.steps, 1):
            if collapse_done and s["status"] == "done":
                done_run.append(i)
                continue
            if done_run:
                lines.append(" [x] steps {:s} done".format(
                    "{:d}-{:d}".format(done_run[0], done_run[-1])
                    if len(done_run) > 1 else str(done_run[0])))
                done_run = []
            lines.append(" [{:s}] {:d}. {:s}".format(_MARK[s["status"]], i, s["text"]))
        if done_run:
            lines.append(" [x] steps {:s} done".format(
                "{:d}-{:d}".format(done_run[0], done_run[-1])
                if len(done_run) > 1 else str(done_run[0])))
        return "\n".join(lines)

    # -- rendering ---------------------------------------------------------

    def is_empty(self) -> bool:
        return not (self.session_goal or self.turn_goal or self.steps or self.user_notes)

    def render_block(self, max_chars: int = 1600, with_tool_hint: bool = False,
                     mode: str | None = None) -> str:
        """The pinned block appended to the system prompt of every request.  *mode*: the chat
        mode of this request (default: the latest one's)."""
        if self.is_empty():
            return ""
        header = "[Goal & plan -- pinned; this survives context compaction]"
        # A proposed plan: shown to a refinement in Plan mode as the plan; to any other request
        # under a label that says it is not started (#736), steps without progress marks.
        mode = self.request_mode if mode is None else mode
        proposed = bool(self.steps) and self.state == PLAN_PROPOSED
        refining = proposed and mode == "PLAN"
        shown = bool(self.steps) and (self.state in (PLAN_RUNNING, PLAN_DONE) or refining)
        held = proposed and not refining
        session = self.session_goal
        request = self.turn_goal
        if request and request == _clip(session, _TURN_GOAL_CHARS):
            request = ""  # same request -- show it once
        hint = (
            "For multi-step work (3+ steps) call update_plan first with "
            "short steps. As soon as a step's work succeeds, mark it in "
            "the SAME reply: update_plan(done=[n]) -- the user watches "
            "the plan tick off live. Stay on the current request; reply "
            "to the user when it is done: briefly what you did, then ONE "
            "suggested next step as a short question -- do not keep "
            "polishing once the request is met."
        ) if with_tool_hint else ""
        notes = _clip(self.user_notes, _NOTES_CHARS) if self.user_notes else ""

        def _assemble(sess: str, req: str, collapse: bool, nts: str) -> str:
            lines = [header]
            if sess:
                lines.append("Session goal: {:s}".format(sess))
            if req:
                lines.append("Current request: {:s}".format(req))
            if shown:
                d, t = self.progress()
                if refining:
                    lines.append("Proposed plan, not started ({:d} steps):".format(t))
                else:
                    lines.append("Plan ({:d}/{:d} done):".format(d, t))
                lines.append(self._steps_text(collapse_done=collapse))
            elif held:
                lines.append(PROPOSED_LABEL)
                lines.append(self._steps_text(marks=False))
            if nts:
                lines.append("User notes: {:s}".format(nts))
            if hint:
                lines.append(hint)
            return "\n".join(lines)

        block = _assemble(session, request, False, notes)
        if len(block) <= max_chars:
            return block
        # Over budget, in priority order: the OPEN plan steps matter most
        # (they say what to do next), so finished steps collapse first, then
        # the goal texts shrink to the room left (current request keeps a
        # larger share), then notes go.
        block = _assemble(session, request, True, notes)
        if len(block) <= max_chars:
            return block
        fixed = len(_assemble("", "", True, notes)) + 40
        room = max(120, max_chars - fixed)
        if request:
            req_room = max(60, int(room * 0.55))
            sess_room = max(60, room - req_room)
        else:
            req_room, sess_room = 0, room
        block = _assemble(_clip(session, sess_room), _clip(request, req_room) if request else "",
                          True, notes)
        if len(block) > max_chars and notes:
            block = _assemble(_clip(session, sess_room), _clip(request, req_room) if request else "",
                              True, "")
        if len(block) > max_chars:
            block = block[: max(0, max_chars - 3)].rstrip() + "..."
        return block

    def status_line(self) -> str:
        """Short one-liner for the UI (e.g. ``Plan 2/5 -- next: add roof``)."""
        if not self.steps:
            return ""
        d, t = self.progress()
        nxt = self.next_step()
        if nxt is None:
            return "Plan {:d}/{:d} done".format(d, t)
        return "Plan {:d}/{:d} -- next: {:s}".format(d, t, _clip(nxt["text"], 60))

    # -- editable text mirror ---------------------------------------------

    def render_markdown(self, shown: Any = None, shown_step: Any = None) -> str:
        """Editable mirror written to the ``Coworker Plan.md`` text block.  *shown*
        (text -> text) is how the text block shows the goals and the steps: keys as ``***``
        (#528).  :meth:`parse_markdown` takes it back the same way."""
        show = shown or (lambda text: text)
        show_step = shown_step or show
        out = [
            "# Coworker Plan",
            "<!-- Edit freely: the goal, the steps ([ ] todo, [>] doing, [x] done)",
            "     and the notes are sent to the coworker on its next request. -->",
            "",
            "## Session goal",
            show(self.session_goal) or "(set by your first request)",
            "",
            "## Current request",
            show(self.turn_goal) or "(none yet)",
            "",
            "## Steps",
        ]
        if self.steps:
            for s in self.steps:
                out.append("- [{:s}] {:s}".format(_MARK[s["status"]], show_step(s["text"])))
        else:
            out.append("(no plan yet -- the coworker creates one for multi-step requests)")
        out += ["", "## Notes", self.user_notes or ""]
        return "\n".join(out).rstrip() + "\n"

    def parse_markdown(self, text: str, shown: Any = None, shown_step: Any = None) -> bool:
        """Apply the user's edits from the text mirror.  Returns True if changed.

        *shown*: how :meth:`render_markdown` showed the goals and steps (keys as ``***``).
        A text you did not change keeps the stored one; an edited one that still has the
        same number of ``***`` as the stored one has keys gets them back in order; any other
        text is taken as typed (#528)."""
        keep = (lambda new, old: restore_hidden(new, old, shown)) if shown else (lambda new, _old: new)
        keep_step = ((lambda new, old: restore_hidden(new, old, shown_step or shown)) if shown or shown_step
                     else (lambda new, _old: new))
        old_steps = [dict(s) for s in self.steps]
        sections: dict[str, list[str]] = {}
        current = None
        for raw in str(text or "").splitlines():
            line = raw.rstrip()
            if line.startswith("<!--") or line.startswith("     ") and line.endswith("-->"):
                continue
            if line.startswith("## "):
                current = line[3:].strip().lower()
                sections[current] = []
                continue
            if line.startswith("# "):
                continue
            if current is not None:
                sections[current].append(line)

        def _body(name: str) -> str:
            body = "\n".join(sections.get(name, [])).strip()
            return "" if body.startswith("(") and body.endswith(")") else body

        before = json.dumps(self.to_dict(), sort_keys=True)
        if "session goal" in sections:
            self.session_goal = keep(_clip(_body("session goal"), _SESSION_GOAL_CHARS), self.session_goal)
        if "current request" in sections:
            self.turn_goal = keep(_clip(_body("current request"), _TURN_GOAL_CHARS), self.turn_goal)
        if "steps" in sections:
            steps: list[dict[str, str]] = []
            for ln in sections["steps"]:
                m = re.match(r"^\s*[-*]\s*\[([ xX>~]?)\]\s*(.+)$", ln)
                if m:
                    steps.append({"text": _clip(m.group(2), _STEP_CHARS),
                                  "status": _MARK_TO_STATUS.get(m.group(1), "todo")})
                elif ln.strip().startswith(("- ", "* ")) and ln.strip()[2:].strip():
                    steps.append({"text": _clip(ln.strip()[2:], _STEP_CHARS), "status": "todo"})
            self.steps = steps[:_MAX_STEPS]
            for step, old in zip(self.steps, old_steps):        # by position
                step["text"] = keep_step(step["text"], old.get("text", ""))
            if not self.steps:
                self.state = ""
            elif not self.state:
                start(self)     # steps you wrote into the file are yours: they run (#736)
            elif self.state == PLAN_DONE and self.pending_steps():
                self.state = PLAN_RUNNING       # a step added to a finished plan
            elif self.state == PLAN_RUNNING and not self.pending_steps():
                self.state = PLAN_DONE          # every step ticked in the file
        if "notes" in sections:
            self.user_notes = _clip(_body("notes"), _NOTES_CHARS)
        changed = json.dumps(self.to_dict(), sort_keys=True) != before
        if changed:
            self._touch()
        return changed

    # -- persistence -------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_goal": self.session_goal,
            "turn_goal": self.turn_goal,
            "steps": [dict(s) for s in self.steps],
            "user_notes": self.user_notes,
            "state": self.state if self.steps else "",
        }

    def load_dict(self, data: Any) -> None:
        if not isinstance(data, dict):
            return
        self.session_goal = str(data.get("session_goal", "") or "")
        self.turn_goal = str(data.get("turn_goal", "") or "")
        steps = data.get("steps")
        self.steps = []
        if isinstance(steps, list):
            for s in steps[:_MAX_STEPS]:
                if isinstance(s, dict) and s.get("text"):
                    st = str(s.get("status", "todo"))
                    self.steps.append({"text": str(s["text"]),
                                       "status": st if st in _STATUSES else "todo"})
        self.user_notes = str(data.get("user_notes", "") or "")
        self.state = self._loaded_state(data)
        self._touch()

    def _loaded_state(self, data: dict[str, Any]) -> str:
        """The state of a stored plan.  One saved with a state keeps it.  An older chat has none:
        a plan with a step ticked was being carried out (running; all ticked: done); one with no
        step ticked is proposed -- the old file does not say which mode made it, and a plan nobody
        has ticked a step of has not been shown to do anything yet; Carry Out the Plan (or any
        update_plan in a normal turn) runs it.  ("In progress" does not count: the first step is
        marked so as the plan is made.)  A draft's ``proposed`` flag is read as proposed."""
        if not self.steps:
            return ""
        saved = str(data.get("state", "") or "")
        if saved in _PLAN_STATES:
            return saved
        if str(data.get("turn_goal", "") or "").startswith(CARRY_OUT_PREFIX):
            return PLAN_DONE if all(s["status"] == "done" for s in self.steps) else PLAN_RUNNING
        if data.get("proposed"):
            return PLAN_PROPOSED
        if all(s["status"] == "done" for s in self.steps):
            return PLAN_DONE
        if any(s["status"] == "done" for s in self.steps):
            return PLAN_RUNNING
        return PLAN_PROPOSED
