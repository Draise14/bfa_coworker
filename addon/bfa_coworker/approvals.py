# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Approvals: "may I?" questions answered in the chat (Tier 4, Engine 5 / Agent 5).

One model for every engine: an engine (today the External Agent) puts a
request here and waits; the chat shows the oldest one with **Allow once**,
**Allow this turn** ("always") and **Deny**, and the answer goes back through the
request's callback.  "Allow this turn" lets every tool run without asking until the
turn ends: the next message you send asks again.

bpy-free and thread-safe: requests arrive on the agent's reader thread, the
answer comes from a click on the main thread.
"""

from __future__ import annotations

__all__ = (
    "CHOICES",
    "ApprovalRequest",
    "ANSWER_WAIT_S",
    "Approvals",
    "unanswered_message",
    "unanswered_response",
)

import itertools
import json
import threading
from dataclasses import dataclass
from typing import Any, Callable

# What a click can answer; "cancel" is the engine's (Stop, the agent went away).
CHOICES = ("once", "always", "deny")

_DETAIL_CHARS = 160
_URL_CARD_CHARS = 500   # a web address on its card, before it is cut (#637)
_VALUE_CHARS = 48       # one argument's value on the card, before it is cut (#500)
_ids = itertools.count(1)

# #730: how long a call that came over the bridge waits for its card.  The MCP client gives up on its
# socket after 300 s and says "Blender may still be busy"; the add-on ends the wait first, so the call
# says what really happened and the card goes away with it.  One deadline for the whole request, counted
# from when it arrived (a claim wait or a repeat card before the risky card uses part of it).
ANSWER_WAIT_S = 270.0


def unanswered_message(seconds: float = ANSWER_WAIT_S) -> str:
    """The call's answer when nobody answered its approval card (#730).  Not a time-out of Blender:
    it must not read as "timed out" or "busy" (``agent_controller._step_may_still_run``)."""
    return ("Not run: the approval card was not answered in {:.0f} s. Nothing was changed. "
            "Tell the user; call it again only when they are back to answer the card.".format(seconds))


def unanswered_response(seconds: float = ANSWER_WAIT_S) -> dict[str, object]:
    return {"status": "error", "message": unanswered_message(seconds)}


def _redact(text: str) -> str:
    """*text* with keys and tokens as ``***``, as the chat's Copy does (#346)."""
    try:
        from .log import redact
    except ImportError:         # loaded on its own (tests): nothing to hide with
        return text
    return redact(text)


def _line(text: str, limit: int, cut: str = "...") -> str:
    """*text* redacted (before cutting: no half key) on one line, at most *limit* characters."""
    text = " ".join(_redact(text).split())
    return text if len(text) <= limit else text[:limit - len(cut)].rstrip() + cut


def _detail(args: Any, name: str = "") -> str:
    """The tool's input on one short line.

    Code (``{"code": ...}``: ``execute_blender_code``, a client without a tool name) shows
    as the code.  One of Coworker's tools (*name*, #500) shows as
    ``name(key=value, ...)``, each value cut with an ellipsis; another agent tool shows its
    value (one argument) or its ``key=value`` pairs.  The bridge's input is JSON text."""
    if isinstance(args, str) and args.lstrip().startswith("{"):
        try:
            args = json.loads(args)
        except ValueError:
            pass                        # cut short on the way: shown as text
    if not args:
        return ""
    if isinstance(args, dict) and set(args) == {"code"} and isinstance(args["code"], str):
        return _line(args["code"], _DETAIL_CHARS)
    if not isinstance(args, dict):
        text = args if isinstance(args, str) else json.dumps(args, ensure_ascii=False, default=str)
        return _line(text, _DETAIL_CHARS, "…")
    if not name and len(args) == 1:
        value = next(iter(args.values()))
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
        return _line(text, _DETAIL_CHARS, "…")
    pairs = ", ".join("{:s}={:s}".format(str(key), _line(json.dumps(value, ensure_ascii=False, default=str),
                                                          _VALUE_CHARS, "…"))
                      for key, value in args.items())
    return _line("{:s}({:s})".format(name, pairs) if name else pairs, _DETAIL_CHARS, "…")


@dataclass
class ApprovalRequest:
    """One question: who asks to run what."""

    tool: str                   # the tool's name, e.g. "execute_blender_code" or "bash"
    source: str = ""            # who asks, e.g. "Claude Code"
    args: Any = None            # the tool's input, for the detail line
    coworker_tool: bool = False   # one of Coworker's Blender tools
    reason: str = ""              # a risky step, in plain words (#166): "save over your .blend"
    note: str = ""                # the card's small print, when it isn't the usual one (#310)
    thread: str = ""              # the thread that asks (#357); "" = the default one
    name: str = ""                # the tool's own name, when *tool* is a "risky:" / "repeat:" kind (#500)
    id: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            self.id = "a{:d}".format(next(_ids))

    @property
    def title(self) -> str:
        who = self.source or "The agent"
        if self.reason:
            return _redact("{:s} wants to {:s}".format(who, self.reason))
        # An agent's own tool is named by its title, which can hold its input (a command line, #511).
        return _redact("{:s} wants to run {:s}".format(who, self.tool or "a tool"))

    @property
    def detail(self) -> str:
        """The card's line: the tool and its input (#500), or the code it runs."""
        if self.tool.startswith("web:"):        # #637: the address, up to 500 characters
            args = self.args
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    pass
            url = " ".join(str(args.get("url") or "").split()) if isinstance(args, dict) else ""
            if url:
                return url if len(url) <= _URL_CARD_CHARS else "{:s}... ({:d} more characters)".format(
                    url[:_URL_CARD_CHARS], len(url) - _URL_CARD_CHARS)
        name = self.name or (self.tool if self.coworker_tool and ":" not in self.tool else "")
        return _detail(self.args, name)


class Approvals:
    """The open questions (oldest first) and the tools allowed for the session.

    Threads 1 (#357): every request carries its thread; "Allow this turn", Stop and
    the card can be limited to one thread (``thread=None``: every thread, as before)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: list[tuple[ApprovalRequest, Callable[[str], None]]] = []
        self._always: set[str] = set()
        self._turn_all: set[str] = set()   # threads whose "Allow this turn" holds, until their turn ends
        self._turn_web: dict[str, set[str]] = {}   # per thread: the web hosts it allowed for this turn (#637)
        self.on_change: Callable[[], None] | None = None     # redraw hook (any thread)

    @staticmethod
    def _mine(request: ApprovalRequest, thread: str | None) -> bool:
        return thread is None or request.thread == thread

    # -- engine side ---------------------------------------------------------------
    def allowed_always(self, tool: str, thread: str = "") -> bool:
        """Allowed without asking: "Allow this turn" was picked in *thread*'s turn (any tool)."""
        with self._lock:
            return thread in self._turn_all

    def allowed_kind(self, kind: str, thread: str = "") -> bool:
        """*kind* (a web host, "web:<host>", #637) was allowed with "Allow this turn" in *thread*: until
        that chat's next turn.  A bare "web:" (no host) is never allowed."""
        with self._lock:
            return kind in self._turn_web.get(thread, ()) and kind != "web:"

    def new_turn(self, thread: str | None = None) -> None:
        """A new turn (your next message): ask again (in *thread*, or every thread)."""
        with self._lock:
            if thread is None:
                self._turn_all.clear()
                self._turn_web.clear()
            else:
                self._turn_all.discard(thread)
                self._turn_web.pop(thread, None)

    def ask(self, request: ApprovalRequest, respond: Callable[[str], None]) -> None:
        """Queue *request*; *respond* gets one of :data:`CHOICES` or "cancel", once."""
        with self._lock:
            self._pending.append((request, respond))
        self._changed()

    def expire(self, request_id: str) -> bool:
        """Take the open question *request_id* down without answering it (#730: its call has ended).
        False when it is no longer open (answered a moment ago); a late click then finds nothing."""
        with self._lock:
            index = next((i for i, (r, _f) in enumerate(self._pending) if r.id == request_id), None)
            if index is None:
                return False
            del self._pending[index]
        self._changed()
        return True

    def cancel_all(self, thread: str | None = None) -> None:
        """Stop or the agent went away: every open question (of *thread*) is answered "cancel"."""
        with self._lock:
            pending = [p for p in self._pending if self._mine(p[0], thread)]
            self._pending = [p for p in self._pending if p not in pending]
        for _request, respond in pending:
            respond("cancel")
        if pending:
            self._changed()

    def forget_always(self) -> None:
        """The approval mode changed (#240): every "Always" asks again."""
        with self._lock:
            self._always.clear()
            self._turn_all.clear()
            self._turn_web.clear()
        self._changed()

    def end_session(self) -> None:
        """A new agent session: cancel what's open and forget "Always"."""
        self.cancel_all()
        with self._lock:
            self._always.clear()
            self._turn_all.clear()
            self._turn_web.clear()

    # -- chat side -----------------------------------------------------------------
    def current(self, thread: str | None = None) -> ApprovalRequest | None:
        """The question the chat shows (the oldest open one, of *thread*)."""
        with self._lock:
            return next((r for r, _f in self._pending if self._mine(r, thread)), None)

    def count(self, thread: str | None = None) -> int:
        with self._lock:
            return sum(1 for r, _f in self._pending if self._mine(r, thread))

    def answer(self, choice: str, request_id: str = "", thread: str | None = None) -> bool:
        """Answer the oldest question (of *thread*, or *request_id*); False when there's none."""
        if choice not in CHOICES:
            raise ValueError("choice must be one of {!r}".format(CHOICES))
        with self._lock:
            index = next((i for i, (r, _) in enumerate(self._pending)
                          if (r.id == request_id if request_id else self._mine(r, thread))), None)
            if index is None:
                return False
            request, respond = self._pending.pop(index)
            web = request.tool.startswith("web:")      # #637: the button allows that host, for this turn
            if choice == "always":
                if web:
                    if request.tool != "web:":          # a bare "web:" is never remembered
                        self._turn_web.setdefault(request.thread, set()).add(request.tool)
                else:
                    self._always.add(request.tool)
                    self._turn_all.add(request.thread)
            # The rest of the turn is allowed: what else waits in that thread is answered too.
            # A web page's "Always" lets only its own host's waiting cards through.
            also = [(r, f) for r, f in self._pending if choice == "always" and (
                (r.tool == request.tool and r.thread == request.thread and request.tool != "web:") if web
                else r.thread == request.thread and not r.tool.startswith("web:"))]
            self._pending = [p for p in self._pending if p not in also]
        respond(choice)
        for _r, other in also:
            other("always")
        self._changed()
        return True

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()
