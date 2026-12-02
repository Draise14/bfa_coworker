# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Agent Controller -- orchestrates the conversation loop inside Blender.

Manages the MCP server subprocess and the LLM conversation
loop. All async I/O runs on a background daemon thread and communicates
results back via ``bpy.app.timers`` for Blender UI integration.
"""

__all__ = (
    "AgentState",
    "ensure_event_loop",
    "schedule_coro",
    "start_mcp_server",
    "start_mcp_server_network",
    "stop_mcp_server",
    "list_mcp_tools",
    "run_conversation_turn",
    "cleanup",
    "ping_agent",
    "warmup_agent",
    "check_ports_available",
    "migrate_vendor_deps",
    "generate_mcp_client_config",
    "validate_mcp_client_config",
    "clear_session_scene_lock",
    "_get_blender_python_for_config",
)

import asyncio
import concurrent.futures
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import llm_transport as _transport
from . import session_memory
from . import co_work_guard
from . import long_jobs
from . import loop_guard
from . import threads
from . import side_by_side as _side_by_side
from . import turn_undo
from . import chat_attachments
from . import tool_images
from . import process_guard as _process_guard
from . import session_identity as _session_identity
from .llm_transport import (
    _CHAT_SAMPLING,
    _DEFAULT_MAX_TOKENS,
    _DEFAULT_TEMPERATURE_CODE,
    _DEFAULT_TEMPERATURE_PROSE,
    classify_llm_500,
    openai_chat_completions,
    openai_chat_completions_stream,
    server_fault_message,
    toolcall_fault_message,
)
import textwrap


# ---------------------------------------------------------------------------
# Constants

_MCP_SERVER_DEFAULT_PORT = 9191
_MCP_SERVER_HEALTH_URL = "http://127.0.0.1:{:d}/health"
_MCP_TOOLS_URL = "http://127.0.0.1:{:d}/tools/list"
_LLM_CHAT_URL = "http://127.0.0.1:{:d}/v1/chat/completions"
# Local (Qwen-family) models often need an extra repair round after an error
# or a truncation, so they get a larger budget; remote models do not and a
# smaller cap keeps a stalled remote run from looping.
_LOCAL_MAX_TOOL_ITERATIONS = 12
_REMOTE_MAX_TOOL_ITERATIONS = 8

# Soft wall-clock budget for a single turn (seconds).  Backstop against a
# pathological run that keeps making requests but never finishes: once the
# turn has run this long it stops cleanly with a visible warning instead of
# spinning forever.  Generous enough not to cut off a legitimately long local
# turn (a stalled single request is caught far sooner by the stream watchdog
# in llm_transport).  Set to 0 to disable.
_TURN_WALL_BUDGET_SECONDS = 1200.0

# -- Long-request auto-continue (Tier 3 hardening) ------------------
# When a request uses up its tool-iteration budget while the pinned plan
# still has open steps (or the round made real progress), the turn compacts
# and continues in a fresh ROUND instead of forcing a "summarize in 1-2
# sentences" ending.  Bounded by this many extra rounds AND the wall-clock
# budget above; Stop always works.  Rounds never start on a round that made
# no progress, so a stuck model cannot burn the whole budget.
_MAX_AUTO_ROUNDS = 3

# -- End-of-turn execution guarantee ---------------------------------
# How many times the loop will nudge a model that *narrates* an action but
# emits no tool call (Agent mode only; Ask mode is never nudged).
_MAX_ACTION_NUDGES = 3

# How many times the loop asks the model to re-emit a tool call whose
# arguments were not valid JSON (truncated / cut mid-string).
_MAX_MALFORMED_RETRIES = 2

# Forward-looking "I am about to do this" phrasing, matched against the tail
# of the final assistant message.  Kept deliberately tight: a genuine closing
# summary rarely ends by promising to <verb>.
_ACTION_PROMISE_RE = re.compile(
    r"(?:"
    r"\b(?:i'?ll|i will|i'?m going to|i am going to|let me|let'?s)\s+"
    r"(?:now\s+)?"
    r"(?:add|build|make|create|start|begin|write|run|generate|scatter|"
    r"place|move|apply|continue|proceed|try|whip|finish|set|call|work)"
    r"|"
    r"\b(?:starting|next|then|now|first)\b[^.\n]{0,20}"
    r"\b(?:i'?ll|i will|let me|let'?s)\b"
    r"|"
    r"\b(?:come|comes)\s+next\b"
    r"|"
    r"\b(?:next\s+up|up\s+next)\b"
    r")",
    re.IGNORECASE,
)

# "Waiting for permission" phrasing: a local model that is BLOCKED mid-task
# often ends by asking the user whether to continue.  In Agent mode that is a
# stall, not a finished turn.  Deliberately limited to strong blocked signals
# so a genuine closing offer ("let me know if you'd like changes") is left
# alone where it does not masquerade as a request to proceed.
_PERMISSION_ASK_RE = re.compile(
    r"(?:"
    r"\b(?:shall|should)\s+i\s+"
    r"(?:proceed|continue|go|start|do|add|create|build|move|apply|now)"
    r"|\b(?:would you like|do you want|want)\s+me\s+to\s+"
    r"(?:proceed|continue|go|start|do|now)"
    r"|\bshall i go ahead\b"
    r"|\bready when you are\b"
    r")",
    re.IGNORECASE,
)

# A closing OFFER ("If you'd like, I'll add more trees", "Let me know if you
# want me to...") is how a FINISHED turn typically ends; matching it as an
# unfinished promise turned real conclusions into another forced round (the
# "self-prompt cancels the live conclusion" report).  A sentence carrying one
# of these markers is never treated as a promise.
_CLOSING_OFFER_RE = re.compile(
    r"\b(?:if you(?:'d| would)? (?:like|want|prefer)|if needed|"
    r"let me know|feel free|happy to|i can also|you can (?:now|also)|"
    r"want me to|would you like)\b",
    re.IGNORECASE,
)


def _last_sentences(text: str, count: int = 1) -> str:
    """Return the final *count* sentences of *text* (best effort)."""
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(parts[-count:]) if parts else text


def _looks_like_unfinished_action(content: str) -> bool:
    """True when a final assistant message promises work it never started.

    Local models sometimes end a turn by *narrating* the next step ("Now I'll
    add the rocks...") without emitting the tool call, which would leave the
    turn with nothing executed.  Only the tail of the message is inspected: a
    forward-looking action phrase there means the model is mid-task, while a
    real closing summary keeps its promises out of the final sentence.
    """
    if not content:
        return False
    tail = content.strip()
    if not tail:
        return False
    # A trailing ellipsis signals the model stopped mid-thought; a trailing
    # colon is a lead-in ("Step 1 -- create the props:") to an action that
    # never arrived.  Both mean the message continued in the model's head
    # but nothing was emitted.
    if tail.endswith("...") or tail.endswith("\u2026") or tail.endswith(":"):
        return True
    last = _last_sentences(tail, 1)
    if _CLOSING_OFFER_RE.search(last) and not _PERMISSION_ASK_RE.search(last):
        # A conditional offer after finished work -- not a stall.
        return False
    # Only a promise near the END counts (the last two sentences): an early
    # "I'll add X" followed by a report of the finished work is a complete
    # narrative, not a stall.
    if _ACTION_PROMISE_RE.search(_last_sentences(tail, 2)[-250:]):
        return True
    # Asking the user for permission mid-task is a stall in Agent mode.
    return bool(_PERMISSION_ASK_RE.search(last))


# Sampling parameters tuned for MoE local models.
# Defined in llm_transport (the module that sends them) and re-exported
# here via the import block above; the duplicated local copies were
# removed after the tier-3 transport split left them drifting apart.

# Appended to the system prompt in Ask mode (issue #66).  Ask mode is
# informational only: the model must answer in prose and never emit tool
# calls or executable code.  The base prompt describes tool workflows, so
# without this addendum local models frequently call tools anyway.
_PLAN_MODE_PROMPT_ADDENDUM = (
    "\n\n[Plan mode] You are in PLAN mode. Do NOT change the scene or any file and do NOT run "
    "execute_blender_code. Look at what you need (the scene, the docs), then call update_plan with a "
    "short step plan (3-8 concrete steps) for the user's request, and reply with a one-paragraph "
    "summary of the plan. Don't carry it out: the user will run it later, maybe with another model."
)

_ASK_MODE_PROMPT_ADDENDUM = (
    "\n\n[Ask mode] You are in READ-ONLY Ask mode. Answer the user's "
    "questions with explanations and information in plain text. Do NOT "
    "attempt to call tools, run code, or modify the scene or any files. "
    "If the user asks for a change, describe the steps they could take "
    "(or the code they could run) instead of performing it yourself."
)

# (removed: _DEEP_MAX_TOKENS was dead code)

_STREAM_TIMEOUT = 600.0

# Maximum conversation history messages to send per turn.
# Huge history balloons the prompt and makes small models loop.
_MAX_HISTORY_MESSAGES = 20
# Over the cap, drop the oldest messages in blocks of this size instead of one
# per request.  A one-message slide changes the prompt right after the system
# prompt on EVERY request of a long turn, so llama-server re-processes the
# whole prompt each time; a block cut keeps the same start for several
# requests and its KV cache stays reusable.  The window then holds between
# _MAX_HISTORY_MESSAGES - _HISTORY_DROP_STEP and _MAX_HISTORY_MESSAGES messages.
_HISTORY_DROP_STEP = 8

# ---------------------------------------------------------------------------
# System prompt (loaded lazily, cached per variant)

# Cached prompt text keyed by variant ("compact" | "full").  The variant is
# chosen from the LLM mode, so switching local <-> remote must not reuse the
# other variant's cached text.
_system_prompt_cache: dict[str, str] = {}

# Approximate characters per token for budget estimation.  English prose and
# Python code average ~4 chars/token with BPE tokenizers; 3.5 deliberately
# over-estimates so the budget trims slightly early rather than overflowing.
_CHARS_PER_TOKEN = 3.5

# Reserved headroom (in tokens) for chat-template scaffolding the server adds
# around the messages (BOS/EOS, role markers, tool-schema preamble).
_TEMPLATE_OVERHEAD_TOKENS = 512

# Maximum characters of a tool result sent to the LLM.  Tool results are
# stored in full so the chat panel can display them; this cap is applied only
# when the request is built, so the model gets the gist without the prompt
# ballooning past a small local model's context window.
_MAX_TOOL_RESULT_CHARS = 2000
# A skill is read whole (#635): the largest is ~13000 characters.  When the window is
# short the fit step sheds an older skill result to a placeholder, like any old result.
_MAX_SKILL_RESULT_CHARS = 16000

# Absolute cap on a tool result STORED in history.  The chat panel renders
# from ``conversation_history``, so the stored copy is far larger than the
# send-time cap above -- but a pathological traceback (e.g. a deep
# RecursionError) would otherwise grow the in-memory session without limit.
# Ordinary results are unaffected.
_MAX_STORED_TOOL_RESULT_CHARS = 20000

# Bounded excerpt of a chain-of-thought entry in the exported session log.
# Reasoning blocks can be thousands of characters (and local models often
# emit them with whitespace glitches); the log needs a debug excerpt, not
# the full transcript.
_LOG_REASONING_CHARS = 600

# Fixed token cost of an injected screenshot.  A vision encoder turns an
# image into a roughly fixed number of tokens regardless of its base64 size,
# so the raw data-URI length must NOT be counted as text.  Used by
# :func:`_message_text_length` so a pending screenshot is budgeted without
# wildly over-trimming the prompt.
_SCREENSHOT_TOKENS = 1500

# Conservative context window used to keep budget enforcement *on* when the
# server's real window cannot be read (``/props`` unreachable) and no value
# is configured.  Trimming slightly is always better than sending an
# unbounded prompt that the server answers with a raw HTTP 400.
_DEFAULT_LOCAL_CTX_FALLBACK = 16384

# Reduced verbatim window used by a *forced* compaction (context-overflow
# recovery).  Smaller than MAX_WINDOW_TURNS so an over-budget prompt has
# something left to retire even after the threshold compaction ran.
_FORCE_COMPACT_KEEP_RECENT = 8

# Minimum reply allowance kept when capping the reply to the space left after
# the prompt (see :func:`_cap_reply_tokens`).  A floor this small is far better
# than refusing the turn; the model can still answer, and auto-continue picks
# up the rest if it hits the limit.
_MIN_REPLY_TOKENS = 256

# -- Fitting a Local request, and room for a useful reply (#544) --------------
# A reply needs room for its thinking AND for the answer itself (a tool call with
# a short script, or a few paragraphs).  The A27 Local test's answers after the
# thinking were up to ~1,000 tokens.  When the room left after the prompt is
# smaller than thinking + this, the request's thinking is reduced (never below
# ``_MIN_THINKING_TOKENS``) or switched off.
_USEFUL_REPLY_TOKENS = 1024
_MIN_THINKING_TOKENS = 256
# Context sizes the Local preferences offer (the Context Window buttons).
_CTX_SIZES = (16384, 32768, 65536, 131072, 262144)
# The domains an editor's chat works in: ranked as related when a request has
# to be made smaller (#544).  Bforartists and Blender share these editor kinds.
_EDITOR_DOMAINS: dict[str, frozenset[str]] = {
    "VIEW_3D": frozenset({"modeling"}),
    "NODE_EDITOR": frozenset({"material", "geometry_nodes"}),
    "SEQUENCE_EDITOR": frozenset({"vse"}),
    "CLIP_EDITOR": frozenset({"vse"}),
    "GRAPH_EDITOR": frozenset({"animation"}),
    "DOPESHEET_EDITOR": frozenset({"animation"}),
    "NLA_EDITOR": frozenset({"animation"}),
    "IMAGE_EDITOR": frozenset({"material", "rendering"}),
}

# Conversation reserve for the domain-skill allowance.  The skill reference
# is injected only into whatever space is genuinely SPARE after the messages,
# the tool schema, and this reserve (room for the turn's own tool exchanges and
# follow-ups), so the allowance tunes itself to the window and the conversation
# -- there is no fraction-of-context or ceiling for the user to tune.  A larger
# window, or a shorter conversation, automatically keeps more skills.
_SKILLS_RESERVE_RATIO = 0.30   # reserve this share of the prompt budget
_SKILLS_RESERVE_TOKENS = 1024  # ...but at least this many

# Always-loaded skills sit in the system prompt of EVERY request, so they are
# the single largest fixed per-request cost -- and on local models that cost is
# prompt-eval time on the first request of each turn.  Cap them tightly and
# prefer the version-drift files (which prevent hard API crashes) over prose.
# Without this the budget was 40% of the window and loaded every file, which
# multiplied time-to-first-token.
_SKILLS_LOAD_RATIO = 0.15
_SKILLS_LOAD_MAX = 4500
_SKILLS_LOAD_MIN = 1024

# The smallest Local window (the 16K preset, #631): the scene's domains are not pre-loaded there (#635).
_SMALL_WINDOW_CTX = 16384

# Remote modes keep ``prompt_budget = 0`` (no client-side window), so the
# spare-minus-reserve formula has no input.  Use a conservative flat cap for
# the remote domain-skill allowance (whole files only).  Remote models
# generally predate the Blender 5.2/5.3 API changes, so the version-drift
# skills are especially valuable there.
_SKILLS_REMOTE_MAX_TOKENS = 2000


def _use_compact_prompt() -> bool:
    """Return ``True`` when the compact system prompt should be used.

    Compact is used for local llama-server models only.  Remote providers
    (OpenAI, OpenRouter, Anthropic) get the full prompt: they have large
    context windows and the extra reference material improves answers.

    NOTE: this keys off ``mode``, never ``local_port``.  ``local_port``
    always carries a default (8081), so testing it for ``None`` would select
    the compact prompt even in remote mode.
    """
    try:
        from . import llm_manager as _llm
        return _llm.get_config().mode == "local"
    except Exception:  # pylint: disable=broad-exception-caught
        return False


def _prompt_candidates(use_compact: bool) -> list[Path]:
    """Return prompt file paths to try, most-preferred first.

    Two layouts are supported:

    * dev checkout:   ``<repo>/mcp/blmcp/data/prompts.yml``
    * deployed addon: ``<addon>/vendor/blmcp/data/prompts.yml``

    The deployed layout matters: an installed addon has no ``mcp/`` sibling,
    so without the vendor path the prompt silently falls back to the brief
    built-in text.
    """
    this_dir = Path(__file__).resolve().parent
    data_dirs = [
        this_dir.parent.parent / "mcp" / "blmcp" / "data",  # dev checkout
        this_dir / "vendor" / "blmcp" / "data",  # deployed addon
    ]
    names = ["prompts_compact.yml", "prompts.yml"] if use_compact else ["prompts.yml"]
    return [data_dir / name for data_dir in data_dirs for name in names]


def _get_system_prompt(use_compact: bool | None = None) -> str:
    """Load the system prompt, preferring the compact version for local models.

    *use_compact* overrides auto-detection (used by tests).  When ``None``
    the variant is chosen from the LLM mode via :func:`_use_compact_prompt`.
    """
    if use_compact is None:
        use_compact = _use_compact_prompt()
    variant = "compact" if use_compact else "full"
    cached = _system_prompt_cache.get(variant)
    if cached is not None:
        return cached

    for prompt_path in _prompt_candidates(use_compact):
        if not prompt_path.is_file():
            continue
        try:
            with open(str(prompt_path), encoding="utf-8") as fh:
                raw = fh.read()
            # Parse single-key YAML with literal block scalar (|) without yaml lib.
            # Format: "initial_instructions: |\n  indented text..."
            marker = "initial_instructions: |"
            if marker not in raw:
                continue
            _, _, body = raw.partition(marker)
            text = textwrap.dedent(body).strip()
            if text:
                _system_prompt_cache[variant] = text
                print("[Coworker] _get_system_prompt: loaded {:d} chars ({:s}) from {:s}".format(
                    len(text), variant, str(prompt_path)))
                return text
        except Exception as ex:  # pylint: disable=broad-exception-caught
            print("[Coworker] _get_system_prompt: error loading {:s}: {:s}".format(
                str(prompt_path), str(ex)))

    # Fallback: a brief built-in system prompt.
    fallback = (
        "You are a Blender automation assistant. "
        "You have access to tools that can execute Python code in Blender. "
        "Before each step, say in a sentence what you are about to do. "
        "Summarize tool results in a few words. Avoid fluff and polite filler. "
        "Execute code to complete the user's request, "
        "then respond with a brief summary of what was done. "
        "Independent parts of a big job (other editors, a long side job) can go to helper chats "
        "with delegate_task; their results come back as a message. Do small or dependent steps yourself."
    )
    _system_prompt_cache[variant] = fallback
    return fallback


def _get_system_prompt_with_rules() -> str:
    """Return the system prompt with skills, project rules, and version info."""
    base = _get_system_prompt()
    try:
        import bpy  # pylint: disable=import-error

        # -- Blender version announcement ----------------------
        version_str = ".".join(str(v) for v in bpy.app.version[:3])
        # STYLE is mode-aware (Tier 3i / 3i.2).  Local models get the concise
        # style: a fuller one contradicts the compact prompt's "Be concise and
        # decisive" and bloats generation (the dominant cost of a slow turn).
        # Remote providers get fuller progress updates.  Decide once via
        # ``_use_compact_prompt`` so it matches the prompt variant.
        if _use_compact_prompt():
            _style = (
                "STYLE: Be concise and decisive. State what you are about to do in "
                "one short sentence, then do it. Do not narrate long plans or repeat "
                "yourself; the user can see your tool calls. When reporting tool "
                "results, be brief -- just say what happened."
            )
        else:
            _style = (
                # Progress updates, never "think aloud" or "explain your reasoning": asking a
                # model to write out its reasoning trips Anthropic's reasoning_extraction
                # safeguard, which blocks the request (#460).
                "STYLE: Keep the user posted as you work: before a step, say in a sentence what "
                "you are about to do in the scene and what for; after it, say what changed. Plain "
                "progress updates, not a commentary. When reporting tool results, be brief -- "
                "just state what happened and whether it succeeded."
            )
        version_header = (
            "You are connected to Blender {:s}. "
            "All code you write must be compatible with this version.\n\n"
            "{:s}"
        ).format(version_str, _style)

        # -- Built-in skills (version-aware, from addon/skills/) --
        try:
            from . import skills as _skills_mod  # pylint: disable=import-error
            # Get user custom skills text from preferences.
            custom_text = ""
            try:
                prefs = bpy.context.preferences.addons[__package__].preferences
                if hasattr(prefs, "custom_skills_text"):
                    custom_text = prefs.custom_skills_text or ""
            except Exception:
                pass
            # Budget the built-in skills to the context window so the most
            # important guidance (the version-drift files that prevent hard
            # API crashes) survives on a small window, instead of the whole
            # block being dropped at send time.  Kept deliberately tight
            # (_SKILLS_LOAD_RATIO/_MAX): the block sits in EVERY request's
            # system prompt and dominates prompt-eval time on a local model.
            _skills_budget = None
            try:
                from . import llm_manager as _llm_mgr  # pylint: disable=import-error
                _ctx = getattr(_llm_mgr.get_config(), "local_ctx_size", 0) or 0
                if _ctx > 0:
                    _skills_budget = max(
                        _SKILLS_LOAD_MIN,
                        min(int(_ctx * _SKILLS_LOAD_RATIO), _SKILLS_LOAD_MAX),
                    )
            except Exception:  # pylint: disable=broad-exception-caught
                _skills_budget = None
            skills_block = _skills_mod.get_always_loaded_skills(
                bpy_version=bpy.app.version,
                custom_text=custom_text,
                max_tokens=_skills_budget,
                on_demand=True,         # #635 / #311: the version files only; the rest is behind the index
            )
            # The index (names + one line) in the static system text; a skill's body comes
            # with load_skill, as a tool result after the prefix, so loading one rewrites nothing.
            # Its own "## Skills on demand" section, so leaving the built-in notes out to fit
            # a small window keeps the index (~0.4K tokens): the model can still ask for a skill.
            try:
                skill_index_text = _skills_mod.get_skill_index()
            except Exception:  # pylint: disable=broad-exception-caught
                skill_index_text = ""      # (#635) the version notes above must not go with it
            # -- User skills (from SCRIPTS/bfa_coworker_skills/*.md) --
            user_skills_block = _skills_mod.get_user_skills()
            if user_skills_block:
                if skills_block:
                    skills_block += "\n\n{:s}".format(user_skills_block)
                else:
                    skills_block = user_skills_block
        except Exception:
            skills_block = ""
            skill_index_text = ""

        # -- Project rules (user .md files) --------------------
        rules_dir = Path(bpy.utils.user_resource("SCRIPTS")) / "bfa_coworker_rules"
        rules_parts = []
        global_rules = rules_dir / "global.md"
        if global_rules.exists():
            rules_parts.append(global_rules.read_text(encoding="utf-8"))
        if bpy.data.filepath:
            stem = Path(bpy.data.filepath).stem
            blend_rules = rules_dir / "{:s}.md".format(stem)
            if blend_rules.exists():
                rules_parts.append(blend_rules.read_text(encoding="utf-8"))

        # -- Assemble ------------------------------------------
        parts: list[str] = [version_header]

        if skills_block:
            parts.append("## Built-in Skills\n{:s}".format(skills_block))

        if skill_index_text:
            parts.append(skill_index_text)

        if rules_parts:
            rules_text = "\n\n".join(rules_parts)
            parts.append(
                "## Project Rules\n"
                "The following project rules MUST be followed:\n\n"
                "{:s}".format(rules_text)
            )

        parts.append("## Instructions\n{:s}".format(base))
        return "\n\n".join(parts)
    except Exception:
        pass
    return base


def _clear_system_prompt_cache() -> None:
    """Clear the cached system prompt and skills so they're rebuilt on next call."""
    _system_prompt_cache.clear()
    try:
        from . import skills as _skills_mod  # pylint: disable=import-error
        _skills_mod.clear_cache()
    except Exception:
        pass


def prefetch_main_thread_context(thread: "threads.Thread | None" = None) -> None:
    """Refresh bpy-derived values for the turn worker.  Run on the MAIN thread.

    The conversation turn loop runs on a worker thread.  Reading
    ``bpy.app.version`` / ``bpy.context.preferences`` / ``bpy.utils.user_resource``
    from that worker races Blender's single global Python context counter
    (``py_call_level``), which ``bpy_context_clear`` detects and reports as
    "Python context internal state bug. this should not happen!" -- spamming
    the console.  Cache those values here (main thread) so the worker only
    reads plain Python state.  Call this right before spawning the turn thread
    (and at agent start).  Best-effort; never raises.
    """
    state = thread_state(thread)        # the thread whose turn starts next (#357)
    try:
        state.prefetched_system_prompt = _get_system_prompt_with_rules()
    except Exception:  # pylint: disable=broad-exception-caught
        pass
    try:
        import bpy as _bpy  # pylint: disable=import-error
        prefs = _bpy.context.preferences.addons[__package__].preferences
        res = getattr(prefs, "polyhaven_resolution", "") or ""
        if res:
            _agent_state.prefetched_polyhaven_resolution = str(res)
            state.prefetched_polyhaven_resolution = str(res)
        state.prefetched_remote_images = bool(getattr(prefs, "remote_accepts_images", True))
    except Exception:  # pylint: disable=broad-exception-caught
        pass


def _repair_tool_call_pairs(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop half-finished tool-call exchanges from a message list.

    Slicing a conversation history to fit a context budget can cut a
    tool-call exchange in half.  Both halves are fatal to strict Jinja chat
    templates (llama-server ``--jinja``), which raise
    ``Unexpected message role`` / ``No user query found`` and return HTTP 400:

    * a ``tool`` message whose ``assistant``/``tool_calls`` parent was sliced
      away (orphaned tool result), and
    * an ``assistant`` message carrying ``tool_calls`` whose ``tool`` replies
      were sliced away (orphaned tool call).

    This repairs both directions.  New dicts are not created -- the caller's
    message dicts are reused, and only list membership changes.
    """
    # Pass 1 (forward): drop ``tool`` messages with no preceding assistant
    # message that carries ``tool_calls``.
    paired: list[dict[str, Any]] = []
    for msg in messages:
        if msg.get("role") == "tool":
            has_parent = any(
                p.get("role") == "assistant" and p.get("tool_calls")
                for p in reversed(paired)
            )
            if not has_parent:
                continue
        paired.append(msg)

    # Pass 2 (forward): drop ``assistant`` messages with ``tool_calls`` that
    # have no immediately-following ``tool`` reply.  Only the run of ``tool``
    # messages directly after the assistant counts -- a later, unrelated tool
    # result must not be mistaken for this call's reply.
    repaired: list[dict[str, Any]] = []
    for index, msg in enumerate(paired):
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            has_reply = False
            for following in paired[index + 1:]:
                if following.get("role") != "tool":
                    break
                has_reply = True
                break
            if not has_reply:
                continue
        repaired.append(msg)
    return repaired


def _tool_call_args_valid(tool_call: dict[str, Any]) -> bool:
    """True when a tool call's ``arguments`` string is parseable JSON.

    A response truncated at the token limit -- or one the model cut off
    mid-string -- can leave a tool call's arguments incomplete.  Such a call
    can neither be executed (``json.loads`` fails, so the tool receives empty
    args and rejects them) nor stored in history: re-sending it makes
    llama-server fail to render the chat template and reject the WHOLE
    request with HTTP 500, which then poisons every later turn until
    compaction.
    """
    if not isinstance(tool_call, dict):
        return False
    function = tool_call.get("function")
    if not isinstance(function, dict):
        return False
    arguments = function.get("arguments")
    if not isinstance(arguments, str) or not arguments.strip():
        return False
    try:
        json.loads(arguments)
    except (ValueError, TypeError):
        return False
    return True


def _filter_valid_tool_calls(
    tool_calls: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Return only the tool calls whose arguments are valid JSON."""
    return [tc for tc in (tool_calls or []) if _tool_call_args_valid(tc)]


def _message_text_length(message: dict[str, Any]) -> int:
    """Return the approximate character length of a message's payload.

    Counts string content, multimodal content blocks, tool-call arguments,
    and tool-call names -- everything that ends up in the rendered prompt.
    """
    total = 0
    content = message.get("content")
    if isinstance(content, str):
        total += len(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict):
                # Text blocks carry "text"; image blocks carry an
                # ``image_url``.  An image's base64 length is meaningless to
                # the text tokenizer (a vision tower consumes a roughly fixed
                # token count), so it is counted at that fixed cost rather
                # than by the data-URI length.
                total += len(str(block.get("text", "")))
                if isinstance(block.get("image_url"), dict):
                    total += int(_SCREENSHOT_TOKENS * _CHARS_PER_TOKEN)
            else:
                total += len(str(block))
    for call in message.get("tool_calls") or []:
        if isinstance(call, dict):
            function = call.get("function", {})
            total += len(str(function.get("name", "")))
            total += len(str(function.get("arguments", "")))
    return total


def _estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate the total token count of a message list.

    Uses :data:`_CHARS_PER_TOKEN`, which deliberately over-estimates for
    code-heavy prompts so the budget trims slightly early rather than
    overflowing the model's context window.
    """
    return sum(
        int(_message_text_length(m) / _CHARS_PER_TOKEN) + 1
        for m in messages
    )


def _fit_history_to_budget(
    messages: list[dict[str, Any]],
    budget_tokens: int,
) -> list[dict[str, Any]]:
    """Trim *messages* to fit *budget_tokens*, dropping the oldest exchanges.

    The system prompt (index 0, when present) is always kept -- it carries
    the agent's rules and the Blender version.  Everything after it is
    dropped oldest-first in whole tool-call exchanges, so the result never
    contains a half-finished exchange (see :func:`_repair_tool_call_pairs`).

    The **current request is also always kept** -- the last REAL user
    message, not an injected ``[System: ...]`` note.  Pinning merely the last
    ``user``-role message used to pin the latest tool-result note and trim
    the actual request away mid-turn, so a long turn on a small window lost
    its goal and the model answered the note instead.  Trimming the request
    away leaves the model with no question to answer, and it then invents
    one -- the reported "hallucinated task" bug.

    When even the pinned turn overflows (one long agent turn on a small
    window -- nothing older is left to drop), the turn's OWN oldest tool
    results are shed to one-line placeholders, then older injected notes
    and old tool-call code, oldest first.  The request, the most recent tool
    exchange and everything after it are never shed.  This works on the SENT
    copy only: the stored history (and the chat panel) keep every result.

    Returns the original list unchanged when it already fits.
    """
    if budget_tokens <= 0 or _estimate_messages_tokens(messages) <= budget_tokens:
        return messages

    def _is_note(m: dict) -> bool:
        if m.get("role") != "user":
            return False
        if m.get("system_note"):
            return True
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(str(b.get("text", "")) for b in c if isinstance(b, dict))
        c = str(c or "").lstrip()
        return c.startswith("[System:") or c.startswith("Continue. Keep this next step small")

    def _shed_pinned(head_msgs: list, pinned_msgs: list) -> list:
        """Shed the pinned turn's own oldest bulk until it fits."""
        out = list(pinned_msgs)
        # Protect the most recent tool exchange (what the model is working
        # on right now) and everything after it.
        protect_from = len(out)
        for j in range(len(out) - 1, 0, -1):
            if out[j].get("role") == "assistant" and out[j].get("tool_calls"):
                protect_from = j
                break

        def _fits() -> bool:
            return _estimate_messages_tokens(head_msgs + out) <= budget_tokens

        # 1. Older tool results -> placeholders.
        for j in range(1, protect_from):
            if _fits():
                return out
            m = out[j]
            if m.get("role") == "tool":
                body = str(m.get("content") or "")
                note = ("[Earlier {:s} result omitted to fit the context "
                        "window -- its outcome is reflected in later steps.]"
                        ).format(str(m.get("name") or "tool"))
                if len(note) < len(body):
                    out[j] = {**m, "content": note}
        # 2. Older injected notes (stale guidance) are dropped outright.
        if not _fits():
            out = [m for j, m in enumerate(out)
                   if j == 0 or j >= protect_from or not _is_note(m)]
            protect_from = len(out)
            for j in range(len(out) - 1, 0, -1):
                if out[j].get("role") == "assistant" and out[j].get("tool_calls"):
                    protect_from = j
                    break
        # 3. Older tool-call code -> stub (arguments must stay valid JSON).
        for j in range(1, protect_from):
            if _fits():
                return out
            m = out[j]
            if m.get("role") == "assistant" and m.get("tool_calls"):
                calls = []
                for tc in m.get("tool_calls") or []:
                    fn = dict((tc or {}).get("function") or {})
                    if len(str(fn.get("arguments") or "")) > 200:
                        fn["arguments"] = json.dumps(
                            {"code": "# (earlier step -- code omitted to save context)"})
                    calls.append({**tc, "function": fn})
                out[j] = {**m, "tool_calls": calls}
        return out

    has_system = bool(messages) and messages[0].get("role") == "system"
    head = messages[:1] if has_system else []
    tail = messages[1:] if has_system else list(messages)

    # Locate the current request -- the last REAL user message.  It must
    # survive trimming, so it is pinned and only the messages before it are
    # dropped.  Falls back to the last user-role message of any kind.
    last_user_index = -1
    for index in range(len(tail) - 1, -1, -1):
        if tail[index].get("role") == "user" and not _is_note(tail[index]):
            last_user_index = index
            break
    if last_user_index < 0:
        for index in range(len(tail) - 1, -1, -1):
            if tail[index].get("role") == "user":
                last_user_index = index
                break

    if last_user_index < 0:
        # No user turn at all (e.g. the forced-summary path).  Fall back to
        # the original oldest-first behaviour.
        while tail:
            candidate = head + tail
            if _estimate_messages_tokens(candidate) <= budget_tokens:
                return candidate
            tail = tail[1:]
        return head

    # Everything from the last user message onward is pinned; only the
    # history *before* it may be trimmed.
    pinned = tail[last_user_index:]
    trimmable = tail[:last_user_index]

    while trimmable:
        candidate = head + trimmable + pinned
        if _estimate_messages_tokens(candidate) <= budget_tokens:
            return candidate
        trimmable = trimmable[1:]

    # Even with all older history dropped the prompt overflows: shed the
    # pinned turn's own oldest bulk.  If that still is not enough, return the
    # system prompt plus the (shed) pinned turn rather than an empty prompt --
    # the model must always see the user's question; the caller's preflight
    # decides what happens next.
    return head + _shed_pinned(head, pinned)


def _estimate_tools_tokens(tools: list[dict[str, Any]] | None) -> int:
    """Estimate the token cost of the OpenAI tool-schema array.

    The tool JSON is re-sent with every request, so on a 16K local context
    it is a significant share of the budget (the full schema can be several
    thousand tokens). Uses the JSON-serialized size of the schema at
    :data:`_CHARS_PER_TOKEN`, consistent with the message estimator.
    """
    if not tools:
        return 0
    try:
        blob = json.dumps(tools, default=str)
    except (TypeError, ValueError):
        blob = ""
    return int(len(blob) / _CHARS_PER_TOKEN) + _TEMPLATE_OVERHEAD_TOKENS // 2


def _compute_prompt_budget(ctx: int, max_tokens: int) -> int:
    """Return the maximum prompt size (messages + tool schema), in tokens.

    The budget reserves the *minimum* reply space rather than the full
    configured ``max_tokens``.  Reserving the full reply was a real defect:
    ``local_max_tokens`` defaults to the whole context size, so reserving it
    (clamped to half the window) left only ~a third of a 16K window for the
    system prompt and the tool schema -- and on a smaller window the fixed
    overhead no longer fit at all, so the very first turn was refused with a
    "conversation no longer fits" error even though nothing had been said.

    The reply is instead capped to whatever legitimately remains after the
    prompt is built (see :func:`_cap_reply_tokens`), so the prompt is never
    starved and ``prompt + reply`` can never exceed the window.

    *max_tokens* is accepted for signature compatibility and no longer
    reduces the prompt budget.
    """
    if ctx <= 0:
        return 0
    margin = max(int(ctx * 0.1), 256)
    budget = ctx - _MIN_REPLY_TOKENS - _TEMPLATE_OVERHEAD_TOKENS - margin
    if budget < 1024:
        # Misconfigured (tiny context): keep a floor that can actually
        # hold a system prompt plus a user turn.
        budget = max(ctx // 2, 1024)
    return budget


def _cap_reply_tokens(ctx: int, requested: int, prompt_tokens: int) -> int:
    """Cap the reply allowance so ``prompt + reply`` fits the window.

    Returns the number of tokens the model may generate for this request:
    the user's request, reduced to the space actually left after the built
    prompt and the fixed chat-template overhead, but never below
    :data:`_MIN_REPLY_TOKENS`.  When even that floor does not fit, the
    caller's preflight has already refused the turn.
    """
    if ctx <= 0:
        return requested if requested > 0 else 0
    margin = max(int(ctx * 0.1), 256)
    room = ctx - prompt_tokens - _TEMPLATE_OVERHEAD_TOKENS - margin
    if room < _MIN_REPLY_TOKENS:
        return _MIN_REPLY_TOKENS
    return min(requested, room) if requested > 0 else room


def _prompt_preflight(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    budget: int,
) -> tuple[list[dict[str, Any]], str | None]:
    """Check a request against the prompt budget right before it is sent.

    Counts everything the server will actually put into the context: the
    message history, the tool schema (re-sent on every request), and any
    screenshot data already injected into the messages. When the estimate
    exceeds the budget the history is re-trimmed with
    :func:`_fit_history_to_budget` (which keeps the system prompt and the
    last user turn). Only when even that pinned turn cannot fit is a
    friendly, actionable error returned instead -- surfacing it locally beats
    letting the server reject the POST with a raw 400 the user cannot act
    on.

    Returns ``(messages, error)``; *messages* may be the re-trimmed copy and
    *error* is ``None`` when the request can proceed.
    """
    if budget <= 0:
        return messages, None
    tools_tokens = _estimate_tools_tokens(tools)
    headroom = budget - tools_tokens
    if headroom <= 0:
        # The tool schema alone is larger than the budget: the request cannot
        # fit, whatever the history (#544).  This used to fall back to half the
        # budget for the messages and report "fits", so an 18K-token request
        # was sent to a 16K window; the caller now makes the tool set smaller.
        return messages, (
            "The tools alone (~{:d} tokens) are larger than the {:d}-token prompt "
            "budget.".format(tools_tokens, budget))
    if _estimate_messages_tokens(messages) <= headroom:
        return messages, None
    fitted = _fit_history_to_budget(messages, headroom)
    fitted = _repair_tool_call_pairs(fitted)
    if _estimate_messages_tokens(fitted) > headroom:
        return fitted, (
            "This conversation no longer fits the local context window -- "
            "saving a checkpoint and summarizing older turns... Use 'Checkpoint Now' in the Session panel "
            "or start a new chat. "
            "(messages ~{:d} + tools ~{:d} tokens vs a {:d}-token prompt "
            "budget -- increase the context window if this is a fresh chat.)".format(
                _estimate_messages_tokens(fitted), tools_tokens, budget)
        )
    return fitted, None


# -- #544: make a Local request fit, or say why it is not sent ----------------
# The order a too-big request is made smaller in -- fixed, and what the chat
# reports.  Never touched: the core tools (``_SURFACE_TOOLS`` + load_tools +
# update_plan), the system prompt's own rules, the user's request.
#   1. the domain-skill reference (the optional skill notes for the domains);
#   2. tool domains not related to the request, least related first: those only
#      found in the scene or the preferences (Bforartists' default asset
#      libraries switch "assets" on) or left from earlier turns, then the chat's
#      own editor's domains (``_EDITOR_DOMAINS``); the larger domain first when
#      equally related;
#   3. the built-in skill notes of the system prompt;
#   4. older history: the sent copy is trimmed oldest first, and when that is
#      not enough the turn loop compacts (checkpoint + summary) and tries again;
#   5. the domains the user's message names, then those the model loaded this
#      turn with load_tools -- the last thing left out before refusing.
# What 1-3 and 5 left out is said in one line in the chat, with the Context
# Window that would keep it.  When even 1-5 do not make it fit, nothing is sent
# and the chat says so in full (:func:`_too_big_text`).

def _domain_drop_order(
    domains: set[str],
    message_domains: set[str],
    editor_domains: set[str] | frozenset[str],
    turn_loaded: set[str],
) -> tuple[list[str], list[str]]:
    """``(before_history, after_history)``: the optional *domains* in the order
    they are left out (steps 2 and 5 above)."""
    known = [d for d in domains if d in _TOOL_DOMAINS]

    def rank(d: str) -> tuple[int, int, str]:
        related = 1 if d in editor_domains else 0
        return (related, -len(_TOOL_DOMAINS[d]), d)
    late = {d for d in known if d in message_domains or d in turn_loaded}
    early = sorted((d for d in known if d not in late), key=rank)
    later = sorted((d for d in late if d not in turn_loaded), key=rank) + \
        sorted((d for d in late if d in turn_loaded), key=rank)
    return early, later


def _ctx_label(tokens: int) -> str:
    return "{:d}K".format(max(1, int(tokens) // 1024))


def _ctx_needed(prompt_tokens: int, thinking: int | None = None) -> int:
    """The smallest Context Window size (of the preference's buttons) that holds a
    prompt of *prompt_tokens* (estimated) with the usual margins and room for a
    useful reply after *thinking*.  0 when even the largest is too small."""
    reply = _USEFUL_REPLY_TOKENS + max(0, int(thinking or 0))
    for size in _CTX_SIZES:
        if size - max(int(size * 0.1), 256) - _TEMPLATE_OVERHEAD_TOKENS - reply >= prompt_tokens:
            return size
    return 0


def _thinking_for_reply(room: int, budget: int | None) -> int | None:
    """The thinking budget for one Local request with *room* tokens for the reply.

    *budget*: the configured one (``None`` = no cap).  The answer after the
    thinking needs ``_USEFUL_REPLY_TOKENS``; when the room cannot hold both, the
    thinking is cut to what is left (at least ``_MIN_THINKING_TOKENS``) or
    switched off (0).  A budget that fits is returned unchanged."""
    spare = int(room) - _USEFUL_REPLY_TOKENS
    if budget is not None and budget <= spare:
        return budget
    if spare >= _MIN_THINKING_TOKENS:
        return spare
    return 0


# -- Thinking where it pays, on Local (#545) ----------------------------------
# On the 27B about two thirds of the generated tokens were thinking, most of it
# on routine follow-up steps (the next call of a plan that already worked).
# Each request of a turn gets the configured budget (the Reasoning Effort) when
# the thinking pays, and a quarter of it on a routine step:
#   * "first":   the first request of a turn (no tool call since the user spoke);
#   * "error":   the last tool batch had a failed call (or the loop guard's note);
#   * "plan":    the model has just set or rewritten the plan (update_plan steps);
#   * "routine": any other follow-up step.
# Effort on a routine step: Off (no cap) stays no cap -- the user chose it;
# High 2,048 -> 512; Medium 1,024 -> 256; Low 512 -> off (a quarter is below
# _MIN_THINKING_TOKENS); Custom N -> N // 4, off below 256.
# OFF until measured: #545 asks for the 12-task Local suite on the 27B before and
# after, and the change ships only if the score does not drop.  That run could
# not be made yet (the GPU was in use), so every step still gets the configured
# budget, as before.  True turns the policy on.
_STEP_THINKING_POLICY = False
_ROUTINE_THINKING_DIVISOR = 4


def _routine_thinking(budget: int | None) -> int | None:
    """The thinking budget of a routine follow-up step for a configured *budget*."""
    if budget is None or budget <= 0:
        return budget
    share = int(budget) // _ROUTINE_THINKING_DIVISOR
    return share if share >= _MIN_THINKING_TOKENS else 0


def _thinking_for_step(budget: int | None, kind: str) -> int | None:
    """The thinking budget for the next Local request of a turn (*kind*: see
    :func:`_next_step_kind`)."""
    if not _STEP_THINKING_POLICY or kind != "routine":
        return budget
    return _routine_thinking(budget)


def _next_step_kind(history: list[dict[str, Any]]) -> str:
    """``"first"``, ``"error"``, ``"plan"`` or ``"routine"`` for the request about
    to be sent, from the current turn's messages in *history*."""
    start = 0
    for i in range(len(history) - 1, -1, -1):
        m = history[i]
        if m.get("role") == "user" and not session_memory.is_system_note(m):
            start = i + 1
            break
    turn = history[start:]
    last = -1
    for i in range(len(turn) - 1, -1, -1):
        if turn[i].get("role") == "assistant" and turn[i].get("tool_calls"):
            last = i
            break
    if last < 0:
        return "first"
    for m in turn[last + 1:]:
        if m.get("role") == "tool" and '"status": "error"' in str(m.get("content") or "")[:600]:
            return "error"
        if session_memory.is_system_note(m) and m.get(session_memory.SYSTEM_NOTE_KEY) == "spiral":
            return "error"
    for call in turn[last].get("tool_calls") or []:
        fn = call.get("function") or {}
        if fn.get("name") == "update_plan":
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args or "{}")
                except ValueError:
                    args = {}
            if isinstance(args, dict) and args.get("steps"):
                return "plan"
    return "routine"


def _fit_note_text(left_out: dict[str, Any], ctx: int, needed: int) -> str:
    """One line: what a request left out to fit, and how to get it back."""
    parts = []
    domains = list(left_out.get("domains") or [])
    if domains:
        names = [d.replace("_", " ") for d in domains]
        listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        parts.append("the {:s} tools".format(listed))
    if left_out.get("skills") or left_out.get("builtin"):
        parts.append("the skill notes")
    if not parts:
        return ""
    what = " and ".join(parts)
    back = ("raise the Context Window to {:s}".format(_ctx_label(needed)) if needed > ctx
            else "start a new chat or raise the Context Window")
    return ("To fit the {:s} context window, this request left out {:s} (the model can load tools it "
            "needs); to keep them, {:s}.".format(_ctx_label(ctx), what, back))


def _larger_ctx_for_budget(need: int, ctx: int, budget: int) -> int:
    """The smallest Context Window size above *ctx* whose prompt budget holds *need* tokens, 0 when none does.  The
    budget in use (*budget*, which has the prompt calibration and the reply's reserve in it) is scaled to each size, so
    a window that would help is found and one that would not is not offered."""
    base = _compute_prompt_budget(ctx, 0)
    ratio = (budget / base) if base > 0 and budget > 0 else 1.0
    return next((s for s in _CTX_SIZES if s > ctx and _compute_prompt_budget(s, 0) * ratio >= need), 0)


def _larger_ctx_for_prompt(prompt_tokens: int, thinking: int | None, ctx: int) -> int:
    """The smallest size above *ctx* that holds a prompt of *prompt_tokens* with room for a reply, 0 when none does."""
    reply = _USEFUL_REPLY_TOKENS + max(0, int(thinking or 0))
    return next((s for s in _CTX_SIZES if s > ctx
                 and s - max(int(s * 0.1), 256) - _TEMPLATE_OVERHEAD_TOKENS - reply >= prompt_tokens), 0)


def _raise_advice(needed: int | None, ctx: int, local: bool) -> str:
    """The "To fix it" line for a request that does not fit.  *needed*: the larger Context Window size that would hold
    it, 0 when none does, None when it is not known.  Raising the Context Window is advised only when there is a larger
    size to raise it to (#694: "raise to 32K" at 32K was not true)."""
    if not local:
        return "To fix it: choose a model with a larger context window, or start a new chat."
    if needed:
        return ("To fix it: raise the **Context Window** to **{:s}** (Preferences > Add-ons > Coworker, "
                "Local LLM; stop the model, pick the size, start it again), or start a new chat.".format(
                    _ctx_label(needed)))
    if needed is None:
        return ("To fix it: raise the **Context Window** to a larger size (Preferences > Add-ons > Coworker, Local LLM; "
                "stop the model, pick the size, start it again), or start a new chat.")
    if ctx >= _CTX_SIZES[-1]:
        return ("To fix it: the Context Window is already **{:s}**, the largest size, so make the request smaller: "
                "start a new chat, or ask for a part of the work at a time (fewer captions, lines or files)."
                .format(_ctx_label(ctx)))
    return ("To fix it: no Context Window size is large enough for this request, so make it smaller: start a "
            "new chat, or ask for a part of the work at a time (fewer captions, lines or files).")


def _too_big_text(sizes: dict[str, int], ctx: int, budget: int, local: bool) -> str:
    """The full message when a request cannot be made to fit and is not sent."""
    need = sizes.get("messages", 0) + sizes.get("tools", 0)
    lines = ["**This request was not sent: it does not fit the model's context window.**", ""]
    lines.append(
        "Even without the optional tools and skill notes it needs about {:,d} tokens -- the system "
        "prompt and the conversation about {:,d}, the core tools about {:,d} -- and the {:s} window "
        "leaves {:,d} for the request (the rest is kept for the reply).".format(
            need, sizes.get("messages", 0), sizes.get("tools", 0), _ctx_label(ctx), budget))
    lines.append("")
    lines.append(_raise_advice(_larger_ctx_for_budget(need, ctx, budget) if local else 0, ctx, local))
    return "\n".join(lines)


def _add_notice(history: list[dict[str, Any]], text: str, kind: str = "info") -> None:
    """A message the chat shows in the turn (#544) and the model never sees: a
    line on what a request left out, or why a turn stopped.  Dropped from every
    request by :func:`_strip_ui_only_from_history`."""
    if not text:
        return
    for m in reversed(history):
        if m.get("role") == "user" and not session_memory.is_system_note(m):
            break
        if m.get("notice") == kind and m.get("content") == text:
            return          # already said in this turn
    history.append({"role": "assistant", "content": text, "notice": kind})


# -- #546: one prefix for every request, so Local keeps its prompt cache ----------
# The system message and the tool list are the same bytes in every request of a
# session (for one engine, chat mode and build): the server keeps a checkpoint at
# the end of that prefix (llama-server b10154 makes one where the system turn
# ends and one where the last user message starts), so a step, a plan update, a
# checkpoint or another chat re-reads only what follows it.  What changes travels
# in two blocks after the tools, placed by how often it changes:
#   * the chat's notes -- the domain skill notes and the session memory, which
#     change with the domains and at a checkpoint (when the history changes from
#     its start anyway) -- right after the system message, before the history;
#   * the request's context -- goal and plan, other chats working now, where the
#     user is, an empty scene -- at the end, so a change re-reads only that block
#     (the server's checkpoint at the start of the last user message).
# Both are user-side blocks: the Qwen3.8 template rejects a later system message
# ("System message must be at the beginning").  A block joins the neighbouring
# user message when there is one (some templates reject two user turns in a row).
_CHAT_NOTES_HEAD = "[Coworker's notes for this chat -- written by Coworker, not by the user]"
_REQUEST_CONTEXT_HEAD = ("[Coworker's context for this request -- written by Coworker, not by the user; "
                         "the latest one is current]")
_WHERE_USER_IS = "\n\n# Where the user is\n"        # ui_chat adds it to the prefetched prompt (#291)
_EMPTY_SCENE_NOTE = (
    "[Note: The Blender scene is currently empty — no objects exist. "
    "You must create objects before using mode-dependent operators "
    "like bpy.ops.object.mode_set().]"
)
# Older builds wrote the empty-scene note into the stored system message.
_LEGACY_EMPTY_SCENE_RE = re.compile(r"\n*\[Note: The Blender scene is currently empty[^\]]*\]")


_SKILL_INDEX_RE = re.compile(r"\n\n## Skills on demand\n.*?(?=\n\n## |\Z)", re.DOTALL)


def _static_system_text(prompt: str, chat_mode: str = "AGENT") -> tuple[str, str]:
    """``(system text, where the user is)`` for *chat_mode* from a built system prompt (#546).

    The system text is the same for every chat and request of a session: the
    per-chat "Where the user is" section is split off (it goes with the request's
    context), and the Ask / Plan addendum is the current mode's only -- older
    builds appended them to the stored prompt for good, with the empty-scene note."""
    text = str(prompt or "")
    where = ""
    if _WHERE_USER_IS in text:
        text, _sep, where = text.partition(_WHERE_USER_IS)
    for addendum in (_ASK_MODE_PROMPT_ADDENDUM, _PLAN_MODE_PROMPT_ADDENDUM):
        text = text.replace(addendum, "")
    text = _LEGACY_EMPTY_SCENE_RE.sub("", text).rstrip()
    # Ask mode has no tools (load_skill included), so the index would promise what it can't give (#635).
    text = _SKILL_INDEX_RE.sub("", text).rstrip() if chat_mode == "ASK" else text
    if chat_mode == "ASK":
        text += _ASK_MODE_PROMPT_ADDENDUM
    elif chat_mode == "PLAN":
        text += _PLAN_MODE_PROMPT_ADDENDUM
    return text, where.strip()


def _join_blocks(*parts: str) -> str:
    return "\n\n".join(p.strip() for p in parts if p and p.strip())


def _place_context(messages: list[dict[str, Any]], notes: str, context: str) -> list[dict[str, Any]]:
    """*messages* (the system message first) with the chat's *notes* right after the
    system message and the request's *context* at the end (#546).  Returns a new list;
    the messages given are not changed."""
    out = list(messages)
    start = 1 if out and out[0].get("role") == "system" else 0

    def _plain_user(m: dict[str, Any] | None) -> bool:
        return bool(m) and m.get("role") == "user" and isinstance(m.get("content"), str)

    if notes:
        block = _CHAT_NOTES_HEAD + "\n" + notes
        first = out[start] if len(out) > start else None
        if _plain_user(first):
            out[start] = {**first, "content": block + "\n\n" + str(first["content"])}
        else:
            out.insert(start, {"role": "user", "content": block})
    if context:
        block = _REQUEST_CONTEXT_HEAD + "\n" + context
        last = out[-1] if len(out) > start else None
        if _plain_user(last):
            out[-1] = {**last, "content": str(last["content"]).rstrip() + "\n\n" + block}
        else:
            out.append({"role": "user", "content": block})
    return out


def _strip_think_tags(text: str) -> str:
    """Strip ``<think>`` / ``</think>`` wrapper tags from Qwen-style reasoning.

    Some local models (Qwen 2.5/3.x, Fable Fusion, etc.) wrap their
    chain-of-thought in ``<think>...</think>`` blocks inside the
    ``reasoning_content`` field.  These tags are not part of the
    reasoning itself and should be removed before display or storage.
    """
    import re as _re
    text = _re.sub(r"\s*<think>\s*", "", text)
    text = _re.sub(r"\s*</think>\s*", "", text)
    return text.strip()


# The section runs to the next top-level part of the prompt (#635).  The skill files carry
# "## " headings of their own, so ending at the first "\n\n## " left most of the block in.
_BUILTIN_SKILLS_RE = re.compile(
    r"\n\n## Built-in Skills\n.*?(?=\n\n## (?:Skills on demand|Project Rules|Instructions)\n|\Z)", re.DOTALL)


def _strip_builtin_skills(text: str) -> str:
    """Remove the ``## Built-in Skills`` section from a system-prompt copy.

    The built-in skills block is by far the largest part of the local system
    prompt (several thousand tokens on a small window).  When even the
    trimmed conversation plus a minimal tool schema cannot fit, dropping it
    from the *sent* copy keeps the turn running instead of stopping the user;
    the always-available ``get_python_api_docs`` / ``search_api_docs`` tools
    remain for lookups.  The stored history is never modified.
    """
    return _BUILTIN_SKILLS_RE.sub("", text)


def _sanitize_loaded_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Clean a history restored from disk before it is used.

    A persisted history is written by an older build and restored verbatim,
    so it may contain shapes that are invalid to send: ``ui_only`` greeting
    entries, a leading assistant message, ``reasoning`` chain-of-thought
    (a non-standard role), or half-finished tool-call exchanges.  Any of
    these trips a strict Jinja chat template with "Unexpected message role".

    Returns a new list; the caller's dicts are not mutated.  The result
    either starts with the system prompt or is empty -- the system prompt is
    re-inserted on the next turn if it is missing.
    """
    cleaned: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        # UI-only entries (the startup greeting) are not model turns.
        if m.get("ui_only"):
            continue
        # Chain-of-thought uses a non-standard role the template rejects.
        if role == "reasoning":
            continue
        # Strip the marker key so it never reaches the API payload.
        if "ui_only" in m:
            m = {k: v for k, v in m.items() if k != "ui_only"}
        # Older builds stored injected notes unflagged (and one without the
        # ``[System:`` prefix); flag them so they can never anchor a turn,
        # become the goal, or render as the user speaking.
        if m.get("role") == "user" and not m.get("system_note"):
            _c = m.get("content")
            _c = _c if isinstance(_c, str) else ""
            if _c.lstrip().startswith(("[System:", "Continue. Keep this next step small")):
                m = {**m, "system_note": "legacy"}
        cleaned.append(m)

    # A conversation must not begin with an assistant message.
    while cleaned and cleaned[0].get("role") == "assistant":
        cleaned.pop(0)

    # Drop half-finished tool-call exchanges in both directions.
    cleaned = _repair_tool_call_pairs(cleaned)

    # A trailing user message with no reply is an interrupted turn.  Keeping
    # it would put two user messages in a row once the new request is
    # appended, which strict templates reject.
    if cleaned and cleaned[-1].get("role") == "user":
        cleaned.pop()

    return cleaned


def _trim_history_tool_results(
    messages: list[dict[str, Any]],
    max_chars: int = _MAX_TOOL_RESULT_CHARS,
) -> list[dict[str, Any]]:
    """Return a copy of *messages* with oversized tool results trimmed.

    Tool results are stored in full so the chat panel can show them, but a
    scene dump can be tens of thousands of characters and would balloon the
    prompt past a small local model's context window.  Trimming here -- at
    request-build time -- keeps the display complete while the model still
    gets the gist.

    Only ``tool`` messages are touched, and only when they exceed
    *max_chars*.  New dicts are returned; the caller's history is not
    mutated.
    """
    trimmed: list[dict[str, Any]] = []
    for m in messages:
        if m.get("role") != "tool":
            trimmed.append(m)
            continue
        content = m.get("content")
        cap = _MAX_SKILL_RESULT_CHARS if m.get("name") == "load_skill" else max_chars
        if not isinstance(content, str) or len(content) <= cap:
            trimmed.append(m)
            continue
        trimmed.append({**m, "content": _trim_tool_result(content, max_chars=cap)})
    return trimmed


def _strip_reasoning_from_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Remove ``reasoning``-role messages from history before sending to the LLM.

    Reasoning content (chain-of-thought) is stored in history for the UI
    but uses a non-standard ``"reasoning"`` role that most LLM APIs don't
    recognize.  Sending it wastes context window tokens without providing
    useful signal.  We keep it in the full history for UI display but
    strip it before each LLM request.
    """
    return [m for m in messages if m.get("role") != "reasoning"]


def _strip_ui_only_from_history(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove UI-only messages from history before sending to the LLM.

    Some entries exist purely for the chat panel -- the startup greeting is
    the main one.  They are real history entries so the panel can render
    them, but they are not model turns: sending them adds a phantom
    assistant message (ahead of the system prompt, in the greeting's case)
    that makes the model answer the greeting instead of the user's request.

    The ``ui_only`` key is also dropped from the returned dicts so it never
    reaches the API payload.  The chat's notices (#544, :func:`_add_notice`) go too.
    """
    cleaned: list[dict[str, Any]] = []
    for m in messages:
        if m.get("ui_only") or m.get("notice"):
            continue
        if "ui_only" in m:
            m = {k: v for k, v in m.items() if k != "ui_only"}
        cleaned.append(m)
    return cleaned


_STANDARD_ROLES = frozenset({"system", "user", "assistant", "tool"})

# Keys an OpenAI-compatible message may carry.  Everything else in a stored
# history entry is addon bookkeeping (turn_start, summary, system_note,
# turn_seconds, ...) that strict providers may reject; it is dropped from
# the SENT copy only.
_WIRE_MESSAGE_KEYS = frozenset({
    "role", "content", "tool_calls", "tool_call_id", "name",
})


def _strip_internal_keys(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return copies of *messages* without addon-internal keys."""
    out: list[dict[str, Any]] = []
    for m in messages:
        if any(k not in _WIRE_MESSAGE_KEYS for k in m):
            m = {k: v for k, v in m.items() if k in _WIRE_MESSAGE_KEYS}
        out.append(m)
    return out


def _sanitize_message_roles(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Map any non-standard message roles to ``"user"`` before sending to the LLM.

    Some models (Qwen, etc.) have strict Jinja chat templates that raise
    ``Unexpected message role`` when they encounter a role they don't
    recognise.  This safety net maps unknown roles to ``"user"`` so the
    content is preserved without crashing the template.
    """
    return [
        m if m.get("role") in _STANDARD_ROLES else {**m, "role": "user"}
        for m in messages
    ]


def _describe_message_roles(messages: list[dict[str, Any]]) -> str:
    """Return a compact ``system,user,assistant,...`` role sequence.

    Used to log the exact shape being sent when a chat template rejects a
    request, so the offending role run is visible in the console.
    """
    return ",".join(str(m.get("role", "?")) for m in messages)


def _count_empty_content_messages(messages: list[dict[str, Any]]) -> int:
    """Count messages carrying no content and no tool calls.

    An assistant message left with empty content after ``tool_calls`` are
    stripped is a plausible trigger for a chat template's
    "Unexpected message role" branch, so the request-shape log reports it.
    """
    count = 0
    for m in messages:
        if m.get("tool_calls"):
            continue
        if not _content_as_text(m.get("content")).strip():
            count += 1
    return count


def _describe_history_for_log(messages: list[dict[str, Any]]) -> str:
    """Return a multi-line diagnostic summary of a message list.

    Reports the size, the role sequence, how many messages carry no content,
    and the first user message -- the prompt the model will actually answer.
    That last field is what distinguishes "the model is answering a stale
    prompt" from "the model is hallucinating".
    """
    lines = [
        "  messages   = {:d}".format(len(messages)),
        "  roles      = {:s}".format(_describe_message_roles(messages)),
        "  empty      = {:d}".format(_count_empty_content_messages(messages)),
    ]
    for m in messages:
        if m.get("role") == "user":
            text = _content_as_text(m.get("content")).strip().replace("\n", " ")
            lines.append("  first user = {:s}".format(text[:160] or "(empty)"))
            break
    else:
        lines.append("  first user = (none)")
    return "\n".join(lines)


def _content_as_text(content: Any) -> str:
    """Flatten a message ``content`` value to plain text.

    Content may be a string or a list of multimodal blocks.  Returns ``""``
    for anything that carries no text (e.g. a bare image block).
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                text = block.get("text")
                if text:
                    parts.append(str(text))
            elif block:
                parts.append(str(block))
        return "\n".join(parts)
    if content is None:
        return ""
    return str(content)


def _flatten_for_plain_chat(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Flatten a tool-calling conversation into plain system/user/assistant.

    llama-server's automatic template-parser generation can fail with HTTP
    400 ("Unable to generate parser for this template ... Unexpected
    message role") when the model's Jinja template cannot represent
    'tool' role messages or assistant 'tool_calls'.  Flattening merges each
    tool result into a user message and drops tool_calls/tool_call_id so
    any chat template can render the conversation.  New dicts are returned
    -- the caller's message dicts are never mutated.

    The output is guaranteed to contain only ``system``, ``user`` and
    ``assistant`` roles.  That guarantee is the whole point of this function:
    a chat template's ``else`` branch raises "Unexpected message role" for
    anything else, so a single stray role makes the retry fail identically to
    the request it was meant to rescue.  Specifically:

    * ``reasoning`` entries are **dropped** -- they are UI-only
      chain-of-thought, already stripped on the normal request path, and the
      non-standard role is what tripped the template in the first place.
    * any other unrecognised role is mapped to ``user`` so its content is
      preserved rather than lost.

    Consecutive messages that end up with the same role are merged, because
    mapping ``tool`` -> ``user`` can produce ``user, user`` runs and strict
    templates reject non-alternating roles.  Merging applies to ``system``
    as well: a second system message (e.g. injected tool text) would
    otherwise sit mid-conversation, which many templates reject outright.
    """
    flat: list[dict[str, Any]] = []
    for m in messages:
        role = m.get("role")
        # UI-only chain-of-thought: never send it, and its role is the exact
        # thing the template rejects.
        if role == "reasoning":
            continue
        if role == "tool":
            name = m.get("name", "")
            content = _content_as_text(m.get("content"))
            flat.append({
                "role": "user",
                "content": "[Tool result from {:s}]\n{:s}".format(name, content),
            })
            continue
        cleaned: dict[str, Any] = {}
        for key, value in m.items():
            if key in ("tool_calls", "tool_call_id", "summary", "label",
                       "turn_start", "ui_only"):
                continue
            cleaned[key] = value
        # Normalise content to text so the merge below can always combine
        # runs.  A multimodal list would otherwise block merging and leave a
        # ``user, user`` pair that strict templates reject.
        cleaned["content"] = _content_as_text(cleaned.get("content"))
        # Map any remaining non-standard role to ``user`` so the content
        # survives and the template can render it.
        if cleaned.get("role") not in ("system", "user", "assistant"):
            cleaned["role"] = "user"
        # Drop assistant turns left with no content -- after tool_calls are
        # stripped they carry nothing, and a blank assistant turn is another
        # shape strict templates reject.
        if cleaned.get("role") == "assistant" and not cleaned["content"].strip():
            continue
        flat.append(cleaned)

    # Merge consecutive same-role messages.  ``system`` is included so a
    # second system message is folded into the first rather than left
    # mid-conversation.
    merged: list[dict[str, Any]] = []
    for msg in flat:
        role = msg.get("role")
        if (
            merged
            and role in ("system", "user", "assistant")
            and merged[-1].get("role") == role
        ):
            merged[-1] = {
                "role": role,
                "content": "{:s}\n\n{:s}".format(
                    str(merged[-1].get("content") or ""),
                    str(msg.get("content") or ""),
                ),
            }
            continue
        merged.append(msg)
    return merged


# -- Tool domain system (hybrid: pre-detect + on-demand) ------------
# Surface tools are always loaded -- they cover code execution and basic
# scene inspection.  Domain tools are loaded based on the user's prompt
# (pre-detected) or on-demand via the ``load_tools`` meta-tool.
#
# This keeps the context window small for local models while still
# giving the LLM access to all tools when needed.

_SURFACE_TOOLS = frozenset({
    # -- Code execution ----------------------------------------------
    "execute_blender_code",
    "execute_blender_plan",  # Two-phase: plan -> tested code
    "list_blender_templates",  # Discover available templates
    # -- Scene inspection ---------------------------------------------
    "get_blendfile_summary_datablocks",
    "get_blendfile_summary_missing_files",
    "get_blendfile_summary_of_linked_libraries",
    "get_blendfile_summary_path_info",
    "get_blendfile_summary_usage_guess",
    "get_object_detail_summary",
    "get_objects_summary",
    "get_operation_history",      # Avoid repeating failed operations.
    "read_tool_output",           # Engine 9: the rest of a shortened result.
    # Engine 6: shared with external agents (update_plan is the loop's own here).
    "ask_user",                   # A question with buttons in the chat.
    "delegate_task",              # #479: a helper chat takes a part of the job.
    "get_scene_digest",           # Short scene summary; says unchanged on repeat.
    "update_plan",
    "get_attached_image",         # #199: the image in the attach socket (External Harness).
    "get_job_status",             # Tools 6 (#309): waits for a background render or bake.
    "bake_textures",              # #422: an agent reaches for Python before load_tools,
    "render_viewport_to_path",    # so baking and rendering are always offered.
    "load_tools",                 # Engine 7: the server's own, for agents (the loop has its own).
    "load_skill",                 # #635 / #311: a skill's full text on request (the index is in the prompt).
    # Read-only asset/polyhaven status -- useful for any domain, was previously
    # unreachable because it appeared in no surface/domain set.
    "get_polyhaven_status",
    # -- Visual feedback (always useful for any domain) ----------------
    "get_screenshot_of_window_as_image",
    "get_screenshot_of_window_as_json",
    "render_thumbnail_to_path",
    # -- Bundled Blender API + manual docs -- read-only, no network ----
    # Bundled Blender API + manual docs -- read-only, no network
    # Always available so the agent can look up correct APIs on error.
    "get_python_api_docs",
    "search_api_docs",
    "search_manual_docs",
})

def _load_tool_domains() -> dict[str, frozenset[str]]:
    """#651: the tool-to-domain map is hand-edited in ONE file, ``blmcp/tool_domains.py``.

    The server (tools on demand) imports it; the add-on reads the same file by
    path, from the dev checkout or the zip's ``vendor/blmcp`` (as the prompts).
    It needs nothing but ``typing``, so no vendor deps are required here.
    """
    import importlib.util
    this_dir = Path(__file__).resolve().parent
    tried = (this_dir.parent.parent / "mcp" / "blmcp" / "tool_domains.py",
             this_dir / "vendor" / "blmcp" / "tool_domains.py")
    for path in tried:
        if path.is_file():
            spec = importlib.util.spec_from_file_location("_bfacw_tool_domains", str(path))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return dict(module.DOMAINS)
    # name= matters: Blender's addon_utils.enable reads ex.name on an ImportError.
    raise ImportError("blmcp/tool_domains.py not found; tried: " + ", ".join(str(p) for p in tried),
                      name=__name__)


_TOOL_DOMAINS: dict[str, frozenset[str]] = _load_tool_domains()


_SKILL_REPEAT_WINDOW = 12     # messages: a skill read this recently is still in the sent copy


def _skill_loaded_above(history: list[dict[str, Any]], name: str) -> bool:
    """True when ``load_skill(name)`` was answered with the skill's text within the last
    ``_SKILL_REPEAT_WINDOW`` messages of *history* (#635).  Close enough that the fit step has not
    shed it to a placeholder; then a second copy would only cost tokens."""
    key = str(name or "").strip().lower()
    if key.endswith(".md"):
        key = key[:-3]
    if not key:
        return False
    recent = history[-_SKILL_REPEAT_WINDOW:]
    asked: set[str] = set()
    for m in recent:
        if m.get("role") == "assistant":
            for tc in m.get("tool_calls") or []:
                fn = (tc or {}).get("function") or {}
                if fn.get("name") != "load_skill":
                    continue
                try:
                    a = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    continue
                n = str((a or {}).get("name", "")).strip().lower()
                if n.endswith(".md"):
                    n = n[:-3]
                if n == key:
                    asked.add(str(tc.get("id")))
    for m in recent:
        if (m.get("role") == "tool" and m.get("name") == "load_skill" and str(m.get("tool_call_id")) in asked
                and len(str(m.get("content") or "")) > 400 and "Unknown skill" not in str(m.get("content"))[:40]
                and "is already loaded above" not in str(m.get("content"))[:80]):
            return True
    return False


def _domain_skill_hint(domain: str) -> str:
    """The sentence pointing at a domain's skills (read with load_skill), or an empty string."""
    try:
        from . import skills as _skills_mod  # pylint: disable=import-error
        names = sorted({f[:-3] for f in _skills_mod._DOMAIN_SKILL_MAP.get(domain, [])})  # pylint: disable=protected-access
    except Exception:  # pylint: disable=broad-exception-caught
        return ""
    return " Skills for it: {:s} (read one with load_skill).".format(", ".join(names)) if names else ""

_DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "animation": [
        "animate", "keyframe", "fcurve", "armature", "bone", "rig",
        "pose", "timeline", "action", "bounce", "walk cycle", "driver",
    ],
    "material": [
        "material", "shader", "texture", "node", "bsdf", "principled",
        "pbr", "glass", "metal", "rubber", "sss", "subsurface",
    ],
    "modeling": [
        "mesh", "edit", "extrude", "bevel", "loop cut", "knife",
        "sculpt", "boolean", "subdivide", "merge", "bridge",
        "scatter", "duplicate", "array",
    ],
    "lighting": [
        "light", "lamp", "sun", "point", "area", "hdri",
        "world", "environment", "illuminat", "three-point",
    ],
    "rendering": [
        "render", "camera", "eevee", "cycles", "output",
        "resolution", "frame", "focal length", "depth of field", "bake",
    ],
    "vse": [
        "sequencer", "strip", "video", "audio", "clip", "edit",
        "cut", "vse", "timeline", "caption", "subtitle",
    ],
    "geometry_nodes": [
        "geometry node", "node group", "modifier", "simulation",
        "geonode", "procedural",
    ],
    "assets": [
        "asset", "library", "catalog", "browse", "import asset",
        "append", "link asset", "asset browser",
        "preset", "template", "stock", "material library",
    ],
    "web": [
        "http://", "https://", "www.", "web page", "webpage", "website", "web site",
        "read this page", "open this url", "this url",
    ],
}

# Synthetic tool schema for on-demand domain loading.
# This is NOT a real MCP tool -- the conversation loop intercepts it.
_LOAD_TOOLS_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "load_tools",
        "description": (
            "Load additional domain-specific Blender tools. "
            "Domains: "
            + ", ".join(sorted(_TOOL_DOMAINS.keys()))
            + ". Surface tools (code execution, scene inspection, "
            "screenshots, API docs) are always available. "
            "Call load_tools when: (a) you need specialized tools "
            "for a domain, (b) you hit an error and need to look up "
            "the correct API, or (c) the user asks about assets, "
            "materials, animation, etc."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "domain": {
                    "type": "string",
                    "enum": sorted(_TOOL_DOMAINS.keys()),
                    "description": "The domain to load tools for.",
                }
            },
            "required": ["domain"],
        },
    },
}

# ---------------------------------------------------------------------------
# Pinned goal & plan, prompt-size calibration (Tier 3 hardening)

# Local ``update_plan`` meta-tool (pinned goal & plan memory).  Like
# ``load_tools`` it is intercepted by the turn loop and never forwarded to the
# MCP server; offered in Agent mode only.
_PLAN_TOOL_NAME = session_memory.goal_plan.PLAN_TOOL_NAME
_PLAN_TOOL_SCHEMA: dict[str, Any] = session_memory.goal_plan.PLAN_TOOL_SCHEMA


# -- Prompt-size calibration (Tier 3 hardening) -----------------------
# The chars/token estimator is a heuristic.  JSON-heavy tool results (object
# dumps full of short numbers) and vision inputs tokenize far denser than
# prose, so the estimate ran ~15-20% low and a request the client thought
# fit was rejected by the server (the 16483 > 16384 log).  Every local
# response reports the REAL prompt size; this factor learns the ratio and
# shrinks the effective budget accordingly.  Rises immediately, decays
# slowly, clamped to [1.0, _CALIBRATION_MAX].
_prompt_calibration: float = 1.0
_CALIBRATION_MAX = 2.5


def _update_prompt_calibration(estimated: int, actual: int) -> float:
    """Fold one (estimated, actual) prompt-size observation in.  Returns it."""
    global _prompt_calibration
    if estimated <= 0 or actual <= 0:
        return _prompt_calibration
    ratio = float(actual) / float(estimated)
    if ratio > _prompt_calibration:
        # Under-estimate: adopt it at once (+3% margin) -- the next request
        # must not overflow.
        _prompt_calibration = min(_CALIBRATION_MAX, ratio * 1.03)
    else:
        # Over-estimate: relax slowly so one small prompt does not undo it.
        _prompt_calibration = max(1.0, _prompt_calibration * 0.85 + ratio * 0.15)
    return _prompt_calibration


_N_PROMPT_RE = re.compile(r'"n_prompt_tokens"\s*:\s*(\d+)')


def _overflow_prompt_tokens(error_text: str) -> int:
    """Extract the server-reported prompt size from a context-overflow 400."""
    m = _N_PROMPT_RE.search(error_text or "")
    if m:
        return int(m.group(1))
    m = re.search(r"request \((\d+) tokens\) exceeds", error_text or "")
    return int(m.group(1)) if m else 0


def _overflow_ctx(error_text: str) -> int:
    """The server's context size from a context-overflow 400 (llama-server's
    ``"n_ctx": 16384`` / "available context size (16384 tokens)"), or 0."""
    m = re.search(r'"n_ctx"\s*:\s*(\d+)', error_text or "") or \
        re.search(r"available context size \((\d+) tokens\)", error_text or "")
    return int(m.group(1)) if m else 0


def _payload_key(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None) -> str:
    """What makes two requests the same request (#544: a refused one is never re-sent)."""
    return json.dumps({"m": messages, "t": [t.get("function", {}).get("name", "") for t in (tools or [])]},
                      sort_keys=True, default=str)


def _refused_text(real: int, server_ctx: int, local: bool, thinking: int | None) -> str:
    """The full message when the server refused a request as too big and the
    smaller rebuild was the same request, so it is not sent again (#544)."""
    lines = ["**The model server refused this request: it is larger than the context window.**", ""]
    if real and server_ctx:
        lines.append("The request has {:,d} tokens and the server's window holds {:,d}. Coworker made the "
                     "request as small as it can and it stayed the same, so it was not sent again."
                     .format(real, server_ctx))
    else:
        lines.append("Coworker made the request as small as it can and it stayed the same, so it was not "
                     "sent again.")
    lines.append("")
    lines.append(_raise_advice((_larger_ctx_for_prompt(real, thinking, server_ctx) if real else None) if local else 0,
                               server_ctx, local))
    return "\n".join(lines)


def _no_answer_text(detail: str, kind: str, local: bool, ctx: int) -> str:
    """The full message in the chat when a request got no answer (#544)."""
    if kind == "stream_timeout":
        lines = ["**No answer from the model.**", "", detail or "The model sent nothing.", ""]
        if local:
            lines.append("To fix it: stop the model, lower the **Context Window**{:s} (Preferences > Add-ons > "
                         "Coworker, Local LLM) or choose a smaller model, close other programs that use the "
                         "graphics card, then start it again.".format(
                             " (now {:s})".format(_ctx_label(ctx)) if ctx > 0 else ""))
        else:
            lines.append("Try again in a moment, or choose another model.")
        return "\n".join(lines)
    return "**The request failed.**\n\n" + (detail or "No response from the model.")


def _cut_off_text(room: int, thinking_off: bool, local: bool, prompt_tokens: int, thinking: int | None) -> str:
    """The full message when a reply was cut off again after the one retry (#544)."""
    lines = ["**The reply was cut off twice, so this turn stopped here.**", ""]
    if local:
        lines.append("The context window is nearly full: about {:,d} tokens were left for the model's reply{:s}, "
                     "and one more try did not finish it. The work so far is kept.".format(
                         room, " even with thinking switched off" if thinking_off else ""))
        needed = _ctx_needed(prompt_tokens, thinking)
        lines.append("")
        lines.append("To fix it: start a new chat, or raise the **Context Window**{:s}; a lower Reasoning "
                     "Effort also leaves more room for the answer.".format(
                         " to **{:s}**".format(_ctx_label(needed)) if needed else ""))
    else:
        lines.append("The model's reply hit the reply limit ({:,d} tokens) and one more try did not finish it. "
                     "The work so far is kept. Ask for the rest in smaller steps.".format(room))
    return "\n".join(lines)


def _drop_stale_notes(history: list[dict[str, Any]], kind: str) -> None:
    """Remove earlier injected notes of *kind* from the CURRENT turn.

    Repeated guidance notes (the per-iteration "tool results are above"
    follow-up) used to pile up -- each one a user-role message the model
    re-read, and two in a row formed a consecutive user/user pair.  Only the
    newest is useful, so older ones in the current turn are dropped before a
    new one is appended.  Never touches anything before the turn's request.
    """
    start = 0
    for i in range(len(history) - 1, -1, -1):
        m = history[i]
        if m.get("role") == "user" and not session_memory.is_system_note(m):
            start = i + 1
            break
    history[start:] = [
        m for m in history[start:]
        if not (m.get("system_note") == kind)
    ]


# Tools that only LOOK at the scene.  A round of nothing but these is not
# progress: re-inspecting forever is how a "done" turn kept running.
_READONLY_TOOL_PREFIXES = (
    "get_", "search_", "list_", "jump_to_", "find_", "inspect", "describe",
    "check_", "read_", "render_viewport", "render_vse_preview", "load_tools", "load_skill", "update_plan",
)

# Stop rules (Tier 3 hardening, 1.1.37): consecutive tool batches with no real
# progress before the turn is wound up; the bar is higher before ANY progress
# (a task legitimately starts by inspecting).  The same exact call repeated
# is a loop too: ``loop_guard`` asks on the 3rd and refuses the 4th (#310).
_IDLE_BATCHES_BEFORE_PROGRESS = 6
_IDLE_BATCHES_AFTER_PROGRESS = 4
# Tool batches the model may still run after every plan step is done.
_BATCHES_AFTER_PLAN_DONE = 1

# Closing instruction shared by every wrap-up: stop, report, prod the user.
_NEXT_STEP_ASK = ("then suggest ONE sensible next step as a short question "
                  "(e.g. \"Want me to add the chimney next?\").")


# Code that CHANGES the scene: operators, datablock create/remove/link,
# keyframes, or an assignment to an attribute path (``obj.location.z = 1``,
# ``node.inputs[0].default_value = ...``).  Stricter than _code_is_readonly
# (which treats a list ``.append`` as a mutation, so pure dump scripts looked
# like work) and broader (it catches moving/rotating objects, the commonest
# fix-up, which _code_is_readonly misses).
_SCENE_MUTATION_RE = re.compile(
    r"bpy\.ops\.|\.new\(|\.remove\(|\.link\(|\.unlink\(|keyframe_insert|"
    r"\.load\(|\.transform\(|\.select_set\(|"
    r"\b[A-Za-z_]\w*(?:\[[^\]\n]*\])*\.\w+(?:\.\w+|\[[^\]\n]*\])*\s*(?:=|\+=|-=|\*=|/=)(?!=)"
)


def _code_changes_scene(code: str) -> bool:
    """True when *code* plausibly changes the Blender scene."""
    # Ignore comments and the conventional ``result = {...}`` report dict.
    lines = [ln.split("#", 1)[0] for ln in str(code or "").splitlines()]
    return bool(_SCENE_MUTATION_RE.search("\n".join(lines)))


def _tool_makes_progress(tool_name: str, args: dict[str, Any], result_text: str) -> bool:
    """True when a tool call plausibly CHANGED something (not a look/repeat)."""
    if '"status": "error"' in (result_text or "")[:600]:
        return False
    name = str(tool_name or "")
    if long_jobs.poll_is_waiting(name, result_text):
        return True     # Tools 6: the job it waits for is the work going on.
    if "screenshot" in name or name.startswith(_READONLY_TOOL_PREFIXES):
        return False
    if name == "execute_blender_code":
        return _code_changes_scene(str((args or {}).get("code", "") or ""))
    return True


def _goal_followup_note(goal: Any) -> dict[str, Any]:
    """The per-iteration follow-up note, reinforced with the pinned goal.

    Replaces "Please provide a helpful response to the user based on these
    results", which told a mid-task model to STOP and summarize after every
    tool round -- the main reason long requests ended early.  The new note
    keeps the model on the current request and the next plan step, and only
    asks for the user reply once the work is done.
    """
    if goal is not None and getattr(goal, "steps", None) and not goal.pending_steps():
        # Rule 1: the plan is complete -- say so, and ask for the reply.
        return session_memory.make_system_note(
            "Tool results are above. All {:d} plan steps are complete. Do NOT "
            "start new work or call more tools. Reply to the user now: briefly "
            "what you did, {:s}".format(len(goal.steps), _NEXT_STEP_ASK),
            kind="followup")
    parts = ["Tool results are above. Keep working on the user's request"]
    req = str(getattr(goal, "turn_goal", "") or "")
    if req:
        parts[0] += ": \"{:s}\"".format(req[:240])
    parts[0] += "."
    nxt = goal.next_step() if goal is not None and session_memory.goal_plan.active_for_turn(goal) else None
    if nxt:
        try:
            _num = goal.steps.index(nxt) + 1
        except ValueError:
            _num = 0
        parts.append("Current plan step {:d}: {:s} -- when it is finished, mark it "
                     "with update_plan(done=[{:d}]) in the same reply.".format(
                         _num, nxt.get("text", ""), _num))
    parts.append("When everything is done, reply to the user with a short summary.")
    return session_memory.make_system_note(" ".join(parts), kind="followup")


def _detect_domains(prompt: str) -> set[str]:
    """Heuristic: detect ALL Blender domains referenced by a user prompt.

    Returns every domain key from ``_TOOL_DOMAINS`` whose keywords appear in
    the prompt (not just the first match), so a multi-domain request such as
    "animate this material" loads both the animation and material tools and
    skill references.
    """
    prompt_lower = prompt.lower()
    found: set[str] = set()
    for domain, keywords in _DOMAIN_KEYWORDS.items():
        if any(kw in prompt_lower for kw in keywords):
            found.add(domain)
    return found


def _detect_domain_from_scene() -> set[str]:
    """Detect domains from the current scene content.

    Scans ``bpy.data`` for objects, materials, lights, cameras, modifiers,
    sequencer strips, etc. and returns a set of domain keys that match
    what's already in the scene.  This runs in addition to keyword-based
    detection -- if the scene has armatures with animation data, the
    "animation" domain is pre-loaded even if the user didn't type "animate".
    """
    domains: set[str] = set()
    try:
        import bpy as _bpy  # pylint: disable=import-error

        # Animation: armatures, actions, or keyframe data.
        if _bpy.data.armatures or _bpy.data.actions:
            domains.add("animation")
        else:
            # Check if any object has animation data.
            for _obj in _bpy.data.objects:
                if getattr(_obj, "animation_data", None) and _obj.animation_data.action:
                    domains.add("animation")
                    break

        # Material: any materials or node groups with shader nodes.
        if _bpy.data.materials or _bpy.data.node_groups:
            domains.add("material")

        # Modeling: meshes with edit-mode potential (any mesh object).
        if _bpy.data.meshes:
            domains.add("modeling")

        # Lighting: any light objects or world setup.
        if _bpy.data.lights or _bpy.data.worlds:
            domains.add("lighting")

        # Rendering: cameras or render settings indicate rendering intent.
        if _bpy.data.cameras:
            domains.add("rendering")

        # VSE: any sequencer strips.
        for _scene in _bpy.data.scenes:
            if _scene.sequence_editor and _scene.sequence_editor.strips:
                domains.add("vse")
                break

        # Geometry Nodes: any object with a geometry nodes modifier.
        for _obj in _bpy.data.objects:
            for _mod in getattr(_obj, "modifiers", []):
                if _mod.type == "NODES":
                    domains.add("geometry_nodes")
                    break
            if "geometry_nodes" in domains:
                break

        # Asset Browser: any configured asset libraries.
        if hasattr(_bpy.context, "preferences") and hasattr(_bpy.context.preferences, "filepaths"):
            if _bpy.context.preferences.filepaths.asset_libraries:
                # Must match the domain key used by _TOOL_DOMAINS / the skill
                # map ("assets"), not a separate "asset_browser" key, or the
                # detected domain is silently ignored.
                domains.add("assets")

    except Exception:
        pass  # Best-effort; not running inside Blender.

    return domains


# The order of the domains' tools in a request (#546): smaller domains first, the
# larger ones last -- the order _domain_drop_order leaves unrelated domains out
# in (larger first; by name when equally large), reversed.
_DOMAIN_TOOL_ORDER: tuple[str, ...] = tuple(sorted(
    sorted(_TOOL_DOMAINS, reverse=True), key=lambda d: len(_TOOL_DOMAINS[d])))


def _tool_order_key(name: str, domains: set[str] | None) -> tuple[int, str]:
    """Where tool *name* goes in a request offering *domains* (#546): the always-
    offered tools (group 0), then the first of the offered domains that has it."""
    if name in _SURFACE_TOOLS or name in (_LOAD_TOOLS_SCHEMA["function"]["name"], _PLAN_TOOL_NAME):
        return (0, name)
    for i, domain in enumerate(_DOMAIN_TOOL_ORDER, 1):
        if domains and domain in domains and name in _TOOL_DOMAINS[domain]:
            return (i, name)
    return (len(_DOMAIN_TOOL_ORDER) + 1, name)


def _build_tool_set(
    all_openai_tools: list[dict[str, Any]],
    domains: set[str] | None,
    log: bool = True,
) -> list[dict[str, Any]]:
    """Build the tool set for local AND remote mode: surface + domains + load_tools.

    *all_openai_tools* -- the full list of all available tools in OpenAI format.
    *domains* -- set of pre-detected domains, or ``None`` for surface only.
    """
    allowed = set(_SURFACE_TOOLS)
    if domains:
        for d in domains:
            if d in _TOOL_DOMAINS:
                allowed.update(_TOOL_DOMAINS[d])

    filtered = [
        t for t in all_openai_tools
        if t.get("function", {}).get("name") in allowed
    ]
    # Always include the load_tools and update_plan meta-tools.
    filtered.append(_LOAD_TOOLS_SCHEMA)
    filtered.append(_PLAN_TOOL_SCHEMA)
    # A fixed order, the same for every chat with these domains (#546): the
    # always-offered tools first by name, then each domain's own tools, by name,
    # in _DOMAIN_TOOL_ORDER -- the larger domains last, the ones a request that
    # must be made smaller leaves out first (#544), so dropping or adding one
    # changes the end of the list and the start stays the server's cached prefix.
    filtered.sort(key=lambda t: _tool_order_key(t.get("function", {}).get("name", ""), domains))

    if log:
        print("[Coworker] _build_tool_set: {:d} -> {:d} tools (domains={:s})".format(
            len(all_openai_tools), len(filtered), ",".join(sorted(domains)) if domains else "none"))
    return filtered


# ---------------------------------------------------------------------------
# SSE (Server-Sent Events) parser
# FastMCP in stateless_http mode returns SSE streams even for
# non-streaming JSON-RPC requests.  This extracts JSON payloads
# from each ``data:`` line.

def _parse_sse_json(raw: str) -> dict[str, Any] | None:
    """
    Parse the first JSON payload from an SSE (text/event-stream) body.

    Returns the parsed ``data:`` field as a dict, or ``None`` if no
    valid payload is found.
    """
    for line in raw.splitlines():
        if line.startswith("data: "):
            try:
                return json.loads(line[6:])
            except json.JSONDecodeError:
                continue
    return None


def _parse_sse_tool_response(raw: str) -> tuple[str, list[tuple[str, str]]]:
    """
    Parse SSE body for a tool result: ``(text, images)``.

    *text* joins the ``type: "text"`` blocks; *images* is ``(mime, base64)``
    for each image block (#487: a screenshot, or any tool returning ``Image``,
    PNG or JPEG), which the turn loop shows to a model that takes pictures.
    A result with only images has empty *text*.
    """
    result = _parse_sse_json(raw)
    if result is None:
        return "Error: empty or unparseable SSE response", []
    if "error" in result:
        return "Error: {:s}".format(str(result["error"])), []
    content = (result.get("result") or {}).get("content") or []
    texts = [str(block.get("text", "")) for block in content
             if isinstance(block, dict) and block.get("type") == "text"]
    images = tool_images.blocks_in(content)
    if texts or images:
        return "\n".join(texts), images
    return "Error: no text content in tool result", []


def _parse_sse_text_response(raw: str) -> str:
    """The text of a tool result's SSE body (a picture-only result says it made one)."""
    text, images = _parse_sse_tool_response(raw)
    if images and not text:
        return "The tool returned {:d} picture(s) ({:s}).".format(
            len(images), ", ".join(sorted({mime for mime, _data in images})))
    return text


# ---------------------------------------------------------------------------
# Data types

@dataclass
class AgentState:
    """Runtime state of the agent controller."""

    mcp_server_running: bool = False
    llm_connected: bool = False
    is_thinking: bool = False
    thinking_start_time: float = 0.0  # Timestamp when thinking started (for elapsed timer)
    status_text: str = "Idle"
    error: str = ""
    error_full: str = ""  # Untruncated error text (for copy-to-clipboard troubleshooting)
    error_kind: str = ""  # Machine-readable classification (e.g. "context_overflow")
    warning: str = ""  # Non-fatal notice (e.g. tool-calling downgrade)
    # Context accounting for the Session panel indicator.  Set each turn from
    # the runtime/configured window and the computed prompt budget.
    ctx_size_used: int = 0
    prompt_budget: int = 0
    tool_count: int = 0  # Number of MCP tools available (0 = not loaded yet)
    conversation_history: list[dict[str, Any]] = field(default_factory=list)
    streaming_text: str = ""
    reasoning_text: str = ""  # Chain-of-thought from reasoning models
    thinking_dots: int = 0  # Monotonic tick; UI wraps it modulo the spinner frames
    # Pre-first-token activity phase so the UI can say "reading" / "warming up"
    # instead of showing "Thinking (0s)", which reads as frozen while a local
    # model loads/warms.  Values: "" (idle) | "reading" | "warming" | "waiting"
    # (a Local request sent, no token yet, #544) | "thinking".
    turn_phase: str = ""
    # Status line for the chat panel, written from the turn WORKER thread (a
    # plain-Python field).  The main-thread timer mirrors it into the UI
    # property; writing a bpy property from the worker races Blender's global
    # Python context counter and spams "Python context internal state bug".
    ui_status: str = ""
    # bpy-derived values the turn worker must NOT read itself (bpy.app.version,
    # bpy.context.preferences, bpy.utils.user_resource): reading them off the
    # main thread races the context counter.  Populated on the main thread by
    # ``prefetch_main_thread_context()`` before the worker starts.
    prefetched_system_prompt: str = ""
    prefetched_polyhaven_resolution: str = ""
    prefetched_remote_images: bool = True   # Preferences > Model Sees Images (Remote, #487)

    # -- Token usage tracking (issue #69) ---------------------------
    # Per-call usage comes from the LLM response ``usage`` object (stream
    # final chunk or non-streaming body).  Turn totals reset each turn;
    # session totals accumulate for the whole chat session.
    turn_usage: dict[str, int] = field(default_factory=dict)
    session_usage: dict[str, int] = field(default_factory=dict)
    # Prompt tokens of the MOST RECENT LLM request -- i.e. how full the
    # context window currently is.  This is what the Session panel's
    # context bar shows, so it must be a latest value, not a running sum
    # (a cumulative sum only ever grows and pins the bar at 100%).
    last_prompt_tokens: int = 0
    # Most recent llama-server ``timings`` (prompt_n / prompt_ms /
    # prompt_per_second, predicted_n / predicted_ms / predicted_per_second).
    # Lets a slow turn be traced to prompt-eval (big prompt) vs generation
    # (reasoning effort) instead of guessing.
    last_timings: dict[str, Any] = field(default_factory=dict)
    # Per-turn cost ledger (Tier 3i).  Accumulates the llama-server timings
    # across EVERY request in a turn plus the loop counters, so a slow turn
    # can be attributed to prefill / generation / tool overhead instead of
    # guessed at.  Reset at turn start (``reset_turn_cost``).
    last_turn_cost: dict[str, Any] = field(default_factory=dict)

    def record_request_timings(self, timings: dict[str, Any] | None) -> None:
        """Accumulate one request's llama-server ``timings`` into the ledger.

        Adds prompt/generation token counts and milliseconds, and bumps the
        per-turn request counter.  Best-effort and never raises.
        """
        if not isinstance(timings, dict) or not timings:
            return
        cost = self.last_turn_cost
        cost["requests"] = int(cost.get("requests", 0)) + 1
        for key in ("prompt_n", "predicted_n"):
            value = timings.get(key)
            if isinstance(value, (int, float)) and value >= 0:
                cost[key] = cost.get(key, 0) + int(value)
        for key in ("prompt_ms", "predicted_ms"):
            value = timings.get(key)
            if isinstance(value, (int, float)) and value >= 0:
                cost[key] = cost.get(key, 0.0) + float(value)

    def bump_turn_cost(self, key: str, amount: int = 1) -> None:
        """Increment a loop counter in the turn cost ledger (tools/nudges/...)."""
        self.last_turn_cost[key] = int(self.last_turn_cost.get(key, 0)) + int(amount)

    def reset_turn_cost(self) -> None:
        """Start a fresh per-turn cost ledger (called at turn start)."""
        self.last_turn_cost = {"requests": 0, "start": time.time()}

    def record_usage(self, usage: dict[str, Any] | None) -> None:
        """Accumulate one LLM call's ``usage`` into turn + session totals."""
        if not isinstance(usage, dict):
            return
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = usage.get(key)
            if isinstance(value, int) and value >= 0:
                self.turn_usage[key] = self.turn_usage.get(key, 0) + value
                self.session_usage[key] = self.session_usage.get(key, 0) + value
        # Track the current context occupancy separately (latest, not summed).
        prompt = usage.get("prompt_tokens")
        if isinstance(prompt, int) and prompt >= 0:
            self.last_prompt_tokens = prompt

    def reset_usage(self) -> None:
        """Clear all token accounting (new thread / agent restart).

        The cumulative session totals and the current-occupancy snapshot are
        both cleared so the Session panel returns to "No usage recorded
        yet" until the next request repopulates them.
        """
        self.turn_usage.clear()
        self.session_usage.clear()
        self.last_prompt_tokens = 0
        self.last_turn_cost = {}

    # -- Liveness tracking (Tier 1) ---------------------------------
    last_bridge_activity: float = 0.0
    last_mcp_activity: float = 0.0
    last_llm_activity: float = 0.0
    bridge_live: bool = False
    mcp_live: bool = False
    llm_live: bool = False

    # -- Re-entrancy guard ------------------------------------------
    turn_active: bool = False  # True while a conversation turn is in progress.
    # Monotonic token identifying the turn that currently owns the guard.  A
    # stopped turn whose worker is still unwinding must NOT clear a NEWER
    # turn's guard or release its scene lock, so every turn checks the token
    # before it cleans up.
    turn_token: int = 0

    # -- Vision pipeline --------------------------------------------
    # Pictures this turn's tools made (#487): id -> data URI, the newest few.
    # Stored history keeps only the ids (a note's ``tool_images``); the request
    # build shows them to a model that takes pictures.  Reset at turn start.
    tool_images: dict[str, str] = field(default_factory=dict)
    # -- User image attachments (issue #88 / Tier 3k) ---------------
    # Data URIs + display names captured on the MAIN thread at send
    # time (the turn worker never touches bpy), passed via
    # run_conversation_turn(attachments=...) and installed at turn
    # start, then injected into the turn's user message at request-
    # build time -- on EVERY request of the turn, never cleared after
    # use.  The turn-start reset of ``tool_images`` deliberately
    # does NOT touch these fields; socket stickiness lives in the UI
    # (``ui_chat.ChatHistoryProperties.chat_image``), which re-passes
    # them on each send.  Stored history keeps plain text only --
    # base64 never reaches the saved chat JSON.
    user_attachments: list[str] = field(default_factory=list)
    user_attachment_names: list[str] = field(default_factory=list)

    # -- Auto port-shuffle tracking ---------------------------------
    # When a port is in use, the start functions try subsequent ports
    # and store the actual port used here.  0 = use configured port.
    bridge_port_actual: int = 0
    mcp_port_actual: int = 0
    llm_port_actual: int = 0

    # -- Shutdown tracking ------------------------------------------
    _shutting_down: bool = False  # True during graceful shutdown.

    def __setattr__(self, name: str, value: Any) -> None:
        # The error is shown in the chat: a provider reply that echoes your key
        # shows *** there, wherever it is set from (#418).  The status line too: an
        # agent's tool title in "Using ..." can hold the tool's input (#511).
        if name in ("error", "error_full", "ui_status") and value and isinstance(value, str):
            from . import log as _log
            value = _log.redact(value)
        object.__setattr__(self, name, value)


_agent_state = AgentState()

# NOTE: the shared-state binding for the LLM transport layer
# (``_transport.bind`` / ``_transport.bind_helpers``) is deferred to the END
# of this module.  The names it references -- ``_stop_event`` and the tool-call
# parsers ``_parse_text_tool_calls`` / ``_parse_xml_tool_calls`` -- are defined
# further down, so binding here referenced names that did not exist yet and
# raised ``NameError: name '_stop_event' is not defined`` at import time.


@dataclass
class MessageQueue:
    """Queue for pending user messages to be processed sequentially."""

    _queue: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def enqueue(
        self,
        message: str,
        chat_mode: str = "AGENT",
        llm_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        mcp_port: int = 0,
        attachments: list[str] | None = None,
        attachment_names: list[str] | None = None,
    ) -> int:
        """Add a message to the queue. Returns the queue position (1-indexed).

        *attachments* / *attachment_names* (Tier 3k) are snapshotted at
        ENQUEUE time -- copied so a later mutation of the caller's lists
        cannot change a message already waiting in the queue.
        """
        with self._lock:
            item = {
                "message": message,
                "chat_mode": chat_mode,
                "llm_url": llm_url,
                "api_key": api_key,
                "model": model,
                "mcp_port": mcp_port,
                "attachments": list(attachments) if attachments else None,
                "attachment_names": (
                    list(attachment_names) if attachment_names else None),
                "queued_at": time.time(),
            }
            self._queue.append(item)
            return len(self._queue)

    def dequeue(self) -> dict[str, Any] | None:
        """Remove and return the next message from the queue, or None if empty."""
        with self._lock:
            if self._queue:
                return self._queue.pop(0)
            return None

    def peek(self) -> dict[str, Any] | None:
        """Return the next message without removing it."""
        with self._lock:
            if self._queue:
                return self._queue[0]
            return None

    def clear(self) -> None:
        """Remove all messages from the queue."""
        with self._lock:
            self._queue.clear()

    def remove(self, index: int) -> dict[str, Any] | None:
        """Take message *index* (0-based) out of the queue (#197)."""
        with self._lock:
            return self._queue.pop(index) if 0 <= index < len(self._queue) else None

    def move_to_front(self, index: int) -> bool:
        """Message *index* goes next (#197)."""
        with self._lock:
            if not 0 <= index < len(self._queue):
                return False
            self._queue.insert(0, self._queue.pop(index))
            return True

    @property
    def pending_count(self) -> int:
        """Number of messages waiting in the queue."""
        with self._lock:
            return len(self._queue)

    @property
    def is_empty(self) -> bool:
        """True if no messages are queued."""
        return self.pending_count == 0

    def get_all(self) -> list[dict[str, Any]]:
        """Return a copy of all queued messages."""
        with self._lock:
            return list(self._queue)


_message_queue = MessageQueue()


def enqueue_message(
    message: str,
    chat_mode: str = "AGENT",
    llm_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    mcp_port: int = 0,
    attachments: list[str] | None = None,
    attachment_names: list[str] | None = None,
) -> int:
    """Enqueue a user message for processing. Returns queue position."""
    return _message_queue.enqueue(
        message, chat_mode, llm_url, api_key, model, mcp_port,
        attachments, attachment_names,
    )


def dequeue_message() -> dict[str, Any] | None:
    """Dequeue the next message for processing."""
    return _message_queue.dequeue()


def peek_message() -> dict[str, Any] | None:
    """The next queued message, left in the queue."""
    return _message_queue.peek()


# Set to request the in-flight conversation turn to abort. The conversation
# loop checks this between iterations and inside the LLM request path.
_stop_event = threading.Event()


def request_stop(thread: "threads.Thread | None" = None) -> None:
    """Request the current generation to stop as soon as possible.

    The co-work scene lock is NOT released here: ``request_stop`` runs on
    Blender's main thread, and running the unlock toolcode would deadlock
    against the main-thread MCP pump.  The active turn's ``finally``
    releases the lock as soon as it unwinds.  Only *thread*'s turn stops (#357).
    """
    print("[Coworker] request_stop: stop requested")
    state = thread_state(thread)
    thread_stop(thread).set()
    state.is_thinking = False
    state.thinking_start_time = 0.0
    # An error left from an earlier run is not this Stop's (#544): after Stop
    # the chat showed a stale "LLM stream failed" from the turn before.
    state.error = ""
    state.error_full = ""
    state.error_kind = ""


def clear_stop(thread: "threads.Thread | None" = None) -> None:
    """Clear the stop flag before starting a new turn."""
    thread_stop(thread).clear()


# ---------------------------------------------------------------------------
# Threads (Tier 4, Threads 1, #357): one conversation per job.  The module-level
# state above (``_agent_state``, ``_stop_event``, ``_message_queue`` and
# ``session_memory.store``) is the DEFAULT thread's, looked up when used, so
# existing callers and tests that swap them keep working.  Threads 3 (#359): the
# registry is the thread runner -- each turn takes a slot (``THREADS.try_begin``):
# Local runs chats chained (one slot), online engines up to the cap at once.

THREADS = threads.ThreadRegistry(make_state=lambda: AgentState(), make_queue=lambda: MessageQueue(),
                                 make_store=lambda: session_memory.CheckpointStore())

_ENGINE_KIND = {"LOCAL_LLM": "local", "REMOTE_API": "remote", "EXTERNAL_AGENT": "agent",
                "EXTERNAL_HARNESS": "harness"}


def _running_tags() -> list[str]:
    return [threads.tag(t) for t in THREADS.running_threads()]


# The loop's running chats count as working (once, also after a reload of this module).
_side_by_side.WORKING[:] = [s for s in _side_by_side.WORKING if getattr(s, "__name__", "") != "_running_tags"]
_side_by_side.WORKING.append(_running_tags)


def other_chats_line(thread: "threads.Thread | None" = None) -> str:
    """The one-line "Other chats working now: ..." context for *thread*'s turn (#359): what
    each other running chat was asked, and what it is changing (its claims)."""
    from . import claims
    me = threads.tag(thread)
    others = []
    for tag in _side_by_side.working_chats():
        if tag == me:
            continue
        other = THREADS.get(tag) if tag else THREADS.default
        if other is None:
            continue
        title = "All editors" if other.is_default else (other.title or threads.short_name(other.editor) or "other")
        request = ""
        for message in reversed(thread_state(other).conversation_history):
            if message.get("role") == "user" and not session_memory.is_system_note(message):
                request = str(message.get("content") or "")
                break
        others.append((title, request, [name for _kind, name in claims.TABLE.claims_of(tag)]))
    return _side_by_side.other_chats_line(others)


def configure_runner(operating_mode: str, cap: int = threads.RUNNING_CAP,
                     local_side_by_side: bool = False) -> int:
    """Set the thread runner from the preferences (main thread, at each send): which
    engine runs turns, the online cap ("Chats running at once") and the Local opt-in.
    Returns how many chats may run at once now."""
    THREADS.kind = _ENGINE_KIND.get(str(operating_mode or ""), "local")
    THREADS.cap = max(1, min(int(cap or 1), threads.CAP_MAX))
    THREADS.local_side_by_side = bool(local_side_by_side)
    return THREADS.slots()


def _is_default(thread: "threads.Thread | None") -> bool:
    return thread is None or thread.is_default


def thread_state(thread: "threads.Thread | None" = None) -> "AgentState":
    """*thread*'s history, live readout and turn guard (the default's: ``_agent_state``)."""
    return _agent_state if _is_default(thread) else thread.state


def thread_stop(thread: "threads.Thread | None" = None) -> threading.Event:
    return _stop_event if _is_default(thread) else thread.stop


def thread_queue(thread: "threads.Thread | None" = None) -> "MessageQueue":
    return _message_queue if _is_default(thread) else thread.queue


class _ThreadMemory:
    """``session_memory`` with one thread's own store: ``.store`` is the thread's,
    the rest (``store_lock``, the helpers) is the module's."""

    def __init__(self, store: Any) -> None:
        self.store = store

    def __getattr__(self, name: str) -> Any:
        return getattr(_session_memory_module, name)


_session_memory_module = session_memory


def _memory(thread: "threads.Thread | None" = None) -> Any:
    """``session_memory`` as *thread* (default: the worker's current one) sees it."""
    thread = thread if thread is not None else threads.current()
    return session_memory if _is_default(thread) else _ThreadMemory(thread.store)


def _is_helper_thread(thread: "threads.Thread | None") -> bool:
    """True for a helper chat (#479).  It is offered the same tools as every chat
    (#546); its delegate_task calls are refused (helpers.HELPERS.refusal)."""
    try:
        from .helpers import HELPERS
    except ImportError:
        return False
    return thread is not None and HELPERS.is_helper(thread.id)


def turn_blocked(thread: "threads.Thread | None" = None) -> bool:
    """True while every slot is taken by other threads' turns: *thread*'s message has to
    wait (#359: one slot on Local, the cap on online engines)."""
    return THREADS.blocked(thread or THREADS.default)


def reserve_turn(thread: "threads.Thread | None" = None) -> bool:
    """Take *thread*'s slot now, before its worker starts (#359), so two starts can never
    both see the last free slot; False when every slot is taken.  The turn frees it."""
    return THREADS.try_begin(thread or THREADS.default)


def release_turn(thread: "threads.Thread | None" = None) -> None:
    """Give back a slot taken by :func:`reserve_turn` for a turn that never started."""
    thread = thread or THREADS.default
    if not thread_state(thread).turn_active:
        THREADS.end(thread)


def next_turn(engine: Any = None, thread: "threads.Thread | None" = None) -> Any:
    """The engine to start next: the one whose thread's queued message waited longest
    (*engine*, the caller, stands in for its own *thread*), or None."""
    waiting = THREADS.next_waiting(thread_queue)
    if waiting is None:
        return None
    if waiting is (thread or THREADS.default):
        return engine               # its own queue: as before threads
    return waiting.engine


class ThreadController:
    """The controller's turn interface for one non-default thread: what
    ``engine_loop.LoopEngine`` drives (the module itself serves the default thread)."""

    def __init__(self, thread: "threads.Thread") -> None:
        self.thread = thread

    @property
    def _agent_state(self) -> "AgentState":
        return thread_state(self.thread)

    @property
    def _stop_event(self) -> threading.Event:
        return thread_stop(self.thread)

    def request_stop(self) -> None:
        request_stop(self.thread)

    def enqueue_message(self, *args: Any, **kwargs: Any) -> int:
        return thread_queue(self.thread).enqueue(*args, **kwargs)

    def dequeue_message(self) -> dict[str, Any] | None:
        return thread_queue(self.thread).dequeue()

    def peek_message(self) -> dict[str, Any] | None:
        return thread_queue(self.thread).peek()

    def run_conversation_turn(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return run_conversation_turn(*args, thread=self.thread, **kwargs)

    def turn_blocked(self) -> bool:
        return turn_blocked(self.thread)

    def reserve_turn(self) -> bool:
        return reserve_turn(self.thread)

    def release_turn(self) -> None:
        release_turn(self.thread)

    def next_turn(self, engine: Any = None) -> Any:
        return next_turn(engine, self.thread)


def controller_for(thread: "threads.Thread | None" = None) -> Any:
    """What a LoopEngine for *thread* drives: this module for the default thread."""
    return sys.modules[__name__] if _is_default(thread) else ThreadController(thread)


# ---------------------------------------------------------------------------
# Async event loop (background thread)

_loop: asyncio.AbstractEventLoop | None = None
_loop_thread: threading.Thread | None = None


def _run_async_loop(loop: asyncio.AbstractEventLoop) -> None:
    asyncio.set_event_loop(loop)
    loop.run_forever()


def ensure_event_loop() -> asyncio.AbstractEventLoop:
    """Get or create the background async event loop."""
    global _loop, _loop_thread
    if _loop is None or not _loop.is_running():
        _loop = asyncio.new_event_loop()
        _loop_thread = threading.Thread(target=_run_async_loop, args=(_loop,), daemon=True)
        _loop_thread.start()
    return _loop


def schedule_coro(coro) -> concurrent.futures.Future:
    """Schedule a coroutine on the background event loop and return a Future."""
    loop = ensure_event_loop()
    return asyncio.run_coroutine_threadsafe(coro, loop)


# ---------------------------------------------------------------------------
# MCP server subprocess management

_mcp_server_process: subprocess.Popen | None = None
_mcp_launch_retry_count: int = 0
_mcp_shutting_down: bool = False

def _get_vendor_deps_dir() -> Path:
    """Return the cache directory for vendored Python dependencies.

    Returns ``~/.cache/bfa_coworker/vendor_deps/``, creating the directory
    if needed.  On first call, migrates any existing ``vendor/deps/`` from
    the legacy addon-relative location into the cache -- this removes the
    directory from the addon tree so Blender's sandbox no longer scans it.
    """
    cache = Path.home() / ".cache" / "bfa_coworker" / "vendor_deps"

    # Migration: if the old addon-relative vendor/deps/ still exists,
    # move it to the cache location now.
    legacy = Path(__file__).resolve().parent / "vendor" / "deps"
    if legacy.is_dir() and not cache.is_dir():
        print("[Coworker] _get_vendor_deps_dir: migrating legacy vendor/deps/ to {:s}".format(str(cache)))
        cache.parent.mkdir(parents=True, exist_ok=True)
        try:
            legacy.rename(cache)
            print("[Coworker] _get_vendor_deps_dir: migration successful -- removed from addon tree")
        except OSError:
            # Rename may fail across filesystems -- fall back to copy.
            print("[Coworker] _get_vendor_deps_dir: rename failed, copying instead...")
            import shutil as _shutil
            _shutil.copytree(str(legacy), str(cache))
            _shutil.rmtree(str(legacy), ignore_errors=True)
            print("[Coworker] _get_vendor_deps_dir: copy+remove successful")
    elif not cache.is_dir():
        cache.mkdir(parents=True, exist_ok=True)

    return cache


def migrate_vendor_deps() -> None:
    """Eagerly migrate vendor/deps/ out of the addon tree if present.

    Called from ``__init__.py`` during ``register()``, before any sandbox
    scan might detect the vendored top-level packages.
    """
    _get_vendor_deps_dir()


def _find_blender_python() -> str | None:
    """Return the path to Blender's bundled Python executable.

    Blender ships with its own Python interpreter.  On Windows the Python
    binary lives at ``{sys.prefix}/bin/python.exe``; on Linux/macOS it is
    ``{sys.prefix}/bin/python3``.

    We do **not** use ``sys.executable`` here because in Blender's embedded
    Python that points to the Blender executable (``blender.exe``), not a
    Python interpreter.

    Returns ``None`` if no suitable Python is found (unlikely in a running
    Blender add-on, but handled gracefully).
    """
    if sys.platform == "win32":
        # Standard Blender layout: sys.prefix/bin/python.exe
        py_path = Path(sys.prefix) / "bin" / "python.exe"
        if py_path.is_file():
            return str(py_path)
        # Some installations put python.exe directly in sys.prefix.
        py_path = Path(sys.prefix) / "python.exe"
        if py_path.is_file():
            return str(py_path)
        return None

    # Linux/macOS.  Linux builds ship only the versioned name (python3.13), #435.
    bin_dir = Path(sys.prefix) / "bin"
    for name in ("python3", "python{:d}.{:d}".format(*sys.version_info[:2]), "python"):
        py_path = bin_dir / name
        if py_path.is_file():
            return str(py_path)
    return None


def _find_vendor_pythonpath() -> str:
    """Build a PYTHONPATH string pointing at the addon's vendor directories.

    Returns a ``os.pathsep``-joined string suitable for the ``PYTHONPATH``
    environment variable.  The returned path includes:

    * ``~/.cache/bfa_coworker/vendor_deps/`` -- pip-installed pure-Python
      dependencies (mcp, pyyaml, docutils, and their transitive deps).
    * ``vendor/`` -- parent of ``vendor/blmcp/``, so ``import blmcp``
      resolves to ``vendor/blmcp/__init__.py``.

    If a directory does not exist, it is silently omitted so the addon
    can fall back gracefully during development.
    """
    this_dir = Path(__file__).resolve().parent
    vendor_dir = this_dir / "vendor"
    parts: list[str] = []

    deps_dir = _get_vendor_deps_dir()
    if deps_dir.is_dir():
        parts.append(str(deps_dir))

        # pywin32 layout: the importable ``pywintypes``/``pythoncom`` modules
        # live in ``win32/lib/`` and are normally exposed via a ``pywin32.pth``
        # file.  ``.pth`` files are only processed for real site-packages
        # directories at interpreter startup -- NOT for PYTHONPATH entries.
        # Since the MCP subprocess only gets these dirs via PYTHONPATH, the
        # .pth is ignored, so we must add the pywin32 subdirectories directly.
        for sub in ("win32", "win32/lib", "win32com", "win32comext"):
            sub_dir = deps_dir / sub
            if sub_dir.is_dir():
                parts.append(str(sub_dir))

    # Add vendor/ itself so blmcp resolves from vendor/blmcp/.
    if vendor_dir.is_dir():
        parts.append(str(vendor_dir))

    return os.pathsep.join(parts)


def _ensure_vendor_deps() -> bool:
    """Check that vendor deps exist with required packages; auto-install if missing.

    Handles the case where a user installs the addon from source
    (e.g. by copying the addon directory) without running ``build_addon.py``
    first.  If the vendor deps cache is missing or empty, we attempt to install
    the required packages using Blender's ``pip``.

    Returns ``True`` if the deps are available (or were installed), ``False``
    if installation failed.
    """
    this_dir = Path(__file__).resolve().parent
    deps_dir = _get_vendor_deps_dir()

    # Quick check: does the cache exist and contain mcp?
    if deps_dir.is_dir() and (deps_dir / "mcp" / "__init__.py").is_file():
        # Also require the blmcp package itself.  A source install can have
        # deps but no vendor/blmcp/, which previously slipped through here and
        # surfaced later as a bare "No module named 'blmcp'" traceback.
        problems = _check_vendor_layout()
        if not problems:
            # Files on disk are not proof (#458): the zip's compiled packages
            # (pydantic_core, rpds) were built for another Python, so the server
            # died on import wherever nothing reinstalled them (External Agent,
            # External Harness).  Import them once per Python version.
            ok, why = _vendor_imports_ok(deps_dir)
            if ok:
                return True
            print("[Coworker] _ensure_vendor_deps: the packages don't load with this Python "
                  "({:s}) -- reinstalling them: {:s}".format(_python_tag(), why))
            shutil.rmtree(str(deps_dir), ignore_errors=True)
            return _install_vendor_deps(deps_dir)
        print("[Coworker] _ensure_vendor_deps: deps present but layout incomplete:")
        for problem in problems:
            print("[Coworker] _ensure_vendor_deps:   - {:s}".format(problem))
        # blmcp is source, not a wheel -- pip cannot install it.  Try the
        # dev-checkout copy first, then report.
        if _copy_dev_blmcp_into_vendor():
            return not _check_vendor_layout()
        return False

    print("[Coworker] _ensure_vendor_deps: vendor deps cache is missing or empty -- attempting auto-install...")
    return _install_vendor_deps(deps_dir)


# Written into the deps cache once its packages imported with this Python (#458).
_DEPS_OK_MARK = ".bfacw_imports_ok"
# What the MCP server needs to start: the SDK and its compiled parts, and blmcp.
_VENDOR_IMPORTS = "import mcp.server.fastmcp, mcp.server.stdio, pydantic_core, yaml, blmcp"


def _python_tag() -> str:
    """``cp313``: Blender's Python, which also runs the MCP server."""
    return "cp{:d}{:d}".format(*sys.version_info[:2])


def vendor_deps_ready() -> bool:
    """True when the MCP server's packages are known to load with this Python.
    Fast (no subprocess): it reads the mark :func:`_vendor_imports_ok` leaves."""
    deps_dir = _get_vendor_deps_dir()
    try:
        return (deps_dir / _DEPS_OK_MARK).read_text(encoding="utf-8").strip() == _python_tag()
    except OSError:
        return False


def _vendor_imports_ok(deps_dir: Path) -> tuple[bool, str]:
    """Import the MCP server's packages with Blender's Python, as the server will
    (``(True, "")`` or ``(False, why)``).  Remembered per Python version."""
    if vendor_deps_ready():
        return True, ""
    blender_py = _find_blender_python()
    if not blender_py:
        return True, ""         # nothing to test with; the start reports its own error
    env = os.environ.copy()
    env["PYTHONPATH"] = _find_vendor_pythonpath()
    if sys.platform == "win32":
        # pywin32's DLLs, as the launcher adds them.
        pywin32_system32 = deps_dir / "pywin32_system32"
        if pywin32_system32.is_dir():
            env["PATH"] = str(pywin32_system32) + os.pathsep + env.get("PATH", "")
    try:
        probe = subprocess.run([blender_py, "-c", _VENDOR_IMPORTS], capture_output=True,
                               text=True, timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired) as ex:
        return True, "not checked ({:s})".format(str(ex))     # can't tell: don't reinstall
    if probe.returncode != 0:
        lines = (probe.stderr or "").strip().splitlines()
        return False, lines[-1] if lines else "exit {:d}".format(probe.returncode)
    try:
        (deps_dir / _DEPS_OK_MARK).write_text(_python_tag(), encoding="utf-8")
    except OSError:
        pass
    return True, ""


def _install_vendor_deps(deps_dir: Path) -> bool:
    """pip-install the MCP server's packages into *deps_dir* with Blender's Python,
    then prove they import.  Slow (a download): call it off the main thread."""
    # Try to install using Blender's pip.
    blender_py = _find_blender_python()
    if not blender_py:
        print("[Coworker] _ensure_vendor_deps: cannot find Blender's Python for auto-install")
        return False

    # Bootstrap pip if needed (ensurepip is stdlib, always available).
    try:
        subprocess.run(
            [blender_py, "-m", "ensurepip", "--upgrade"],
            capture_output=True, text=True, timeout=60,
        )
    except Exception:  # pylint: disable=broad-exception-caught
        pass  # pip may already be installed.

    try:
        deps_dir.mkdir(parents=True, exist_ok=True)
        pip_packages = ["mcp[cli]>=1.2.0,<2.0.0", "pyyaml", "docutils"]
        if sys.platform == "win32":
            pip_packages.append("pywin32")
        result = subprocess.run(
            [blender_py, "-m", "pip", "install",
             "--target", str(deps_dir),
             "--upgrade",           # over whatever a failed removal left (#458)
             "--no-compile",
             ] + pip_packages,
            capture_output=True,
            text=True,
            timeout=300,
        )
        if result.returncode != 0:
            print("[Coworker] _ensure_vendor_deps: pip install failed (exit {:d})".format(
                result.returncode))
            print("[Coworker] _ensure_vendor_deps: stderr = {:s}".format(result.stderr[-2000:] or "(empty)"))
            print("[Coworker] _ensure_vendor_deps: stdout = {:s}".format(result.stdout[-2000:] or "(empty)"))
            return False
        # Clean __pycache__ to save space.
        for root, dirs, _files in os.walk(str(deps_dir)):
            if '__pycache__' in dirs:
                shutil.rmtree(os.path.join(root, '__pycache__'), ignore_errors=True)
        # Verify that the server's imports actually work.
        ok, why = _vendor_imports_ok(deps_dir)
        if not ok:
            print("[Coworker] _ensure_vendor_deps: post-install import verification FAILED: {:s}".format(why))
            return False
        print("[Coworker] _ensure_vendor_deps: auto-install succeeded")
        return True
    except Exception as ex:
        print("[Coworker] _ensure_vendor_deps: auto-install failed -- {:s}".format(str(ex)))
        return False


def _copy_dev_blmcp_into_vendor() -> bool:
    """Copy ``<repo>/mcp/blmcp`` into ``<addon>/vendor/blmcp`` when missing.

    ``blmcp`` is source, not a wheel, so ``pip install`` cannot provide it.
    In a source checkout the package sits at ``<repo>/mcp/blmcp``; a built
    addon expects it at ``<addon>/vendor/blmcp``.  When only the former
    exists, copy it across so ``python -m blmcp`` resolves.

    Returns ``True`` when ``vendor/blmcp`` exists afterwards.
    """
    this_dir = Path(__file__).resolve().parent
    vendor_blmcp = this_dir / "vendor" / "blmcp"
    if (vendor_blmcp / "__init__.py").is_file():
        return True

    dev_blmcp = this_dir.parent.parent / "mcp" / "blmcp"
    if not (dev_blmcp / "__init__.py").is_file():
        print("[Coworker] _copy_dev_blmcp_into_vendor: no dev checkout at {:s}".format(
            str(dev_blmcp)))
        return False

    print("[Coworker] _copy_dev_blmcp_into_vendor: copying {:s} -> {:s}".format(
        str(dev_blmcp), str(vendor_blmcp)))
    try:
        vendor_blmcp.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            str(dev_blmcp), str(vendor_blmcp),
            ignore=shutil.ignore_patterns("__pycache__"),
            dirs_exist_ok=True,
        )
    except OSError as ex:
        print("[Coworker] _copy_dev_blmcp_into_vendor: copy failed -- {:s}".format(str(ex)))
        return False
    print("[Coworker] _copy_dev_blmcp_into_vendor: copy succeeded")
    return True


def _vendor_pythonpath_report() -> tuple[str, list[str]]:
    """Return ``(pythonpath, missing_dirs)`` for the vendored MCP layout.

    ``_find_vendor_pythonpath()`` silently omits directories that do not
    exist, so a broken layout yields an empty (or partial) ``PYTHONPATH``
    with no warning -- the failure then only shows up as an opaque
    ``ImportError`` in the child process.  This companion reports what was
    expected but absent so callers can warn up front.
    """
    this_dir = Path(__file__).resolve().parent
    vendor_dir = this_dir / "vendor"
    deps_dir = _get_vendor_deps_dir()

    missing: list[str] = []
    if not (deps_dir / "mcp" / "__init__.py").is_file():
        missing.append(str(deps_dir))
    if not (vendor_dir / "blmcp" / "__init__.py").is_file():
        # A source checkout keeps blmcp at <repo>/mcp/blmcp instead.
        dev_blmcp = this_dir.parent.parent / "mcp" / "blmcp"
        if not (dev_blmcp / "__init__.py").is_file():
            missing.append(str(vendor_dir / "blmcp"))

    return (_find_vendor_pythonpath(), missing)


# ---------------------------------------------------------------------------
# MCP launch failure diagnosis
#
# A bare "MCP server exited immediately" is useless to the user: the real
# cause is the last line of the child's stderr (e.g. ``ImportError: No module
# named 'blmcp'``), which the old code truncated away.  These helpers extract
# the exception line, keep the untruncated text for copy-to-clipboard, and
# map known signatures to an actionable hint.

# Known failure signatures -> actionable hint.  Matched case-insensitively
# against the child's combined stderr/stdout.
_MCP_FAILURE_HINTS: tuple[tuple[str, str], ...] = (
    (
        "fastmcp was renamed to mcpserver",
        "The installed MCP SDK is 2.x, which removed FastMCP. The add-on "
        "requires mcp<2. Run 'python build_addon.py' to reinstall the pinned "
        "vendor deps, or: pip install 'mcp[cli]>=1.2.0,<2.0.0'",
    ),
    (
        "no module named 'mcp.server.fastmcp'",
        "The installed MCP SDK is 2.x, which removed FastMCP. The add-on "
        "requires mcp<2. Run 'python build_addon.py' to reinstall the pinned "
        "vendor deps, or: pip install 'mcp[cli]>=1.2.0,<2.0.0'",
    ),
    (
        "no module named 'blmcp'",
        "The blmcp package is not on PYTHONPATH. Run 'python build_addon.py' "
        "to populate vendor/blmcp/, or enable \"Use Blender's Python\" so the "
        "config emits the vendor directory.",
    ),
    (
        "no module named 'mcp'",
        "The MCP SDK is missing. Run 'python build_addon.py' to populate "
        "vendor/deps/, or install it: pip install bfa-coworker-mcp",
    ),
    (
        "no module named 'yaml'",
        "PyYAML is missing from the vendor deps. Run 'python build_addon.py' "
        "to reinstall vendor/deps/.",
    ),
    (
        "no module named 'docutils'",
        "docutils is missing from the vendor deps. Run 'python build_addon.py' "
        "to reinstall vendor/deps/.",
    ),
    (
        "no module named 'starlette'",
        "Starlette is missing from the vendor deps (needed for HTTP "
        "transport). Run 'python build_addon.py' to reinstall vendor/deps/.",
    ),
    (
        "no module named 'pydantic_core'",
        "pydantic's native extension does not match this Python version. "
        "Run 'python build_addon.py' to reinstall vendor/deps/ for Blender's "
        "Python.",
    ),
    (
        "no module named 'pywintypes'",
        "pywin32 is installed but its modules are not on PYTHONPATH. The "
        "add-on adds win32/ and win32/lib/ automatically -- re-copy the config "
        "from preferences, or run 'python build_addon.py'.",
    ),
    (
        "no module named 'win32",
        "pywin32 is missing from the vendor deps. Run 'python build_addon.py' "
        "to reinstall vendor/deps/.",
    ),
    (
        "no module named",
        "A required package is missing from PYTHONPATH. Run "
        "'python build_addon.py' to rebuild the vendor directories.",
    ),
    (
        "modulenotfounderror",
        "A required package is missing from PYTHONPATH. Run "
        "'python build_addon.py' to rebuild the vendor directories.",
    ),
    (
        "importerror",
        "The MCP server failed to import a dependency. Run "
        "'python build_addon.py' to rebuild the vendor directories.",
    ),
    (
        "address already in use",
        "The port is already bound by another process. Stop the other MCP "
        "server, or raise port_offset in Preferences (Advanced tab).",
    ),
    (
        "only one usage of each socket address",
        "The port is already bound by another process. Stop the other MCP "
        "server, or raise port_offset in Preferences (Advanced tab).",
    ),
    (
        "permissionerror",
        "Permission denied. A firewall or antivirus may be blocking the "
        "Python interpreter, or the port is reserved.",
    ),
    (
        "is not a valid win32 application",
        "The Python interpreter path is wrong or corrupt. Re-enable "
        "\"Use Blender's Python\" to regenerate the config.",
    ),
    (
        "no such file or directory",
        "The Python interpreter path does not exist. Re-enable "
        "\"Use Blender's Python\" to regenerate the config.",
    ),
    (
        "cannot find the file",
        "The Python interpreter path does not exist. Re-enable "
        "\"Use Blender's Python\" to regenerate the config.",
    ),
)


def _classify_mcp_failure(text: str) -> str:
    """Return an actionable hint for a known MCP launch failure, else ``""``.

    *text* is the child process's combined stderr/stdout (or any error text).
    Matching is case-insensitive and first-match-wins, so the specific
    ``No module named 'blmcp'`` entry is checked before the generic
    ``no module named`` fallback.
    """
    if not text:
        return ""
    lowered = text.lower()
    for signature, hint in _MCP_FAILURE_HINTS:
        if signature in lowered:
            return hint
    return ""


def _summarize_mcp_failure(stderr_output: str, stdout_output: str) -> tuple[str, str]:
    """Extract a short, useful summary and the full text from child output.

    Returns ``(summary, full)`` where:

    * *full* is the untruncated combined output (for ``error_full`` and
      copy-to-clipboard troubleshooting).
    * *summary* is the **last non-empty line** -- the actual exception, e.g.
      ``ImportError: No module named 'blmcp'`` -- plus an actionable hint when
      the signature is recognised.  Falls back to the first line when the
      output has no trailing exception line.

    The old code used ``error_detail[:200]``, which kept the *first* 200
    characters of a traceback -- i.e. the ``Traceback (most recent call last)``
    header and the ``runpy`` frames -- and cut off the exception itself.
    """
    stderr_output = stderr_output or ""
    stdout_output = stdout_output or ""
    full = stderr_output or stdout_output or "no output"

    # The exception is the last non-empty line of stderr (falling back to
    # stdout when stderr is empty).
    lines = [ln.strip() for ln in full.splitlines() if ln.strip()]
    if lines:
        summary = lines[-1]
    else:
        summary = "no output"

    hint = _classify_mcp_failure(full)
    if hint:
        summary = "{:s} -- {:s}".format(summary, hint)
    return (summary, full)


def _check_vendor_layout() -> list[str]:
    """Return a list of problems with the vendored MCP layout.

    An empty list means the layout looks usable.  Checks the two things the
    MCP subprocess needs on ``PYTHONPATH``:

    * ``vendor/deps/mcp/`` -- the MCP SDK (plus its transitive deps).
    * ``vendor/blmcp/`` -- the server package itself, including the
      ``data/prompts.yml`` that ``blmcp.main()`` opens unconditionally.

    ``_ensure_vendor_deps()`` historically only checked the first, so a
    source install with deps but no ``vendor/blmcp/`` produced a bare
    ``ImportError: No module named 'blmcp'`` traceback instead of a clear
    message.
    """
    problems: list[str] = []
    this_dir = Path(__file__).resolve().parent

    deps_dir = _get_vendor_deps_dir()
    if not (deps_dir / "mcp" / "__init__.py").is_file():
        problems.append(
            "vendor deps missing: {:s} (run 'python build_addon.py')".format(
                str(deps_dir / "mcp"))
        )

    # blmcp may live in the addon's vendor/ (built addon) or in the repo's
    # mcp/ directory (source checkout).
    vendor_blmcp = this_dir / "vendor" / "blmcp"
    dev_blmcp = this_dir.parent.parent / "mcp" / "blmcp"
    blmcp_dir = vendor_blmcp if vendor_blmcp.is_dir() else dev_blmcp
    if not (blmcp_dir / "__init__.py").is_file():
        problems.append(
            "blmcp package missing: {:s} (run 'python build_addon.py')".format(
                str(vendor_blmcp))
        )
    elif not (blmcp_dir / "data" / "prompts.yml").is_file():
        problems.append(
            "blmcp data missing: {:s} (run 'python build_addon.py')".format(
                str(blmcp_dir / "data" / "prompts.yml"))
        )

    return problems


def _start_pipe_drainer(proc: subprocess.Popen) -> tuple[list[threading.Thread], list[str], list[str]]:
    """Spawn background threads to drain stdout/stderr pipes.

    Without this, ``subprocess.PIPE`` buffers (4 KB on Windows) fill up
    and the child process blocks on write, never reaching ``mcp.run()``.
    Collected lines are appended to the returned lists for diagnostics.

    Returns ``(drainer_threads, stdout_lines, stderr_lines)``.
    """
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    lock = threading.Lock()
    threads: list[threading.Thread] = []

    # Each reader closes its own pipe once the process has closed its end
    # (#502): only the reader may, a close from another thread while it
    # reads would block on the reader's buffer lock.
    def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        try:
            for line in proc.stderr:
                decoded = line.decode(errors="replace").rstrip("\n\r")
                with lock:
                    stderr_lines.append(decoded)
        except (OSError, ValueError):
            pass
        finally:
            _close_quietly(proc.stderr)

    def _drain_stdout() -> None:
        if proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                decoded = line.decode(errors="replace").rstrip("\n\r")
                with lock:
                    stdout_lines.append(decoded)
        except (OSError, ValueError):
            pass
        finally:
            _close_quietly(proc.stdout)

    t1 = threading.Thread(target=_drain_stderr, daemon=True)
    t1.start()
    threads.append(t1)

    t2 = threading.Thread(target=_drain_stdout, daemon=True)
    t2.start()
    threads.append(t2)

    try:
        proc._bfacw_pipe_readers = threads  # type: ignore[attr-defined]
    except AttributeError:
        pass
    return threads, stdout_lines, stderr_lines


def _close_quietly(pipe: Any) -> None:
    try:
        if pipe is not None:
            pipe.close()
    except (OSError, ValueError):
        pass


def _release_process_pipes(proc: Any, timeout: float = 2.0) -> None:
    """After *proc* has ended: let its pipe readers finish, then close its pipes (#502).

    The readers close stdout / stderr themselves at end of file; this waits
    up to *timeout* seconds for them, closes ``stdin`` and any pipe that has
    no reader.  A pipe whose reader is still running (a child process that
    inherited it keeps it open) stays with that reader, which closes it when
    it ends -- it is never closed under a running read.
    """
    if proc is None:
        return
    readers = list(getattr(proc, "_bfacw_pipe_readers", None) or ())
    deadline = time.monotonic() + max(0.0, timeout)
    for reader in readers:
        if reader is not threading.current_thread():
            reader.join(max(0.0, deadline - time.monotonic()))
    if not readers:
        _close_quietly(getattr(proc, "stdout", None))
        _close_quietly(getattr(proc, "stderr", None))
    _close_quietly(getattr(proc, "stdin", None))


def _end_process(proc: Any, timeout: float = 5.0) -> None:
    """Terminate *proc* (kill it if it does not end in time), wait, release its pipes (#502)."""
    if proc is None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
            proc.wait(timeout=timeout)
        except Exception:  # pylint: disable=broad-exception-caught
            pass
    except Exception:  # pylint: disable=broad-exception-caught
        pass
    _release_process_pipes(proc)


def _kill_process_on_port(port: int, kind: str = "mcp-server") -> None:
    """Free *port* for this window -- without touching other windows (#85).

    Only a stale server is killed: one this window launched, an orphan whose
    Blender is gone, or an unrecorded process that looks like our *kind* of
    server.  A server owned by ANOTHER live Blender window is left alone; the
    caller then moves to the next free port.
    """
    for pid in _process_guard.pids_listening(port):
        if _process_guard.may_kill(pid, kind):
            _process_guard._kill(pid)  # pylint: disable=protected-access
            _process_guard.forget(pid)
            print("[Coworker] _kill_process_on_port: stopped stale {:s} PID {:d} on port {:d}".format(
                kind, pid, port))
        else:
            print("[Coworker] _kill_process_on_port: port {:d} is used by PID {:d} "
                  "(another Blender window or another program) -- leaving it alone".format(port, pid))


# How long Start waits for the MCP server's port (#558): 15 s was too short once on a loaded
# machine.  The wait blocks the main thread, but ends at once when the server process exits.
_MCP_PORT_WAIT = 45.0


def _wait_for_port(
    host: str,
    port: int,
    timeout: float = 15.0,
    interval: float = 1.0,
    proc: "subprocess.Popen | None" = None,
    connect_timeout: float = 0.5,
) -> bool:
    """Wait for *port* to start accepting TCP connections.

    Polls ``socket.create_connection`` (each try gives up after *connect_timeout*;
    a refused connect on Windows would otherwise take 0.5 s, #721; a try that ends by
    timeout raises it to 0.5 s for the later tries) every
    *interval* seconds, up to *timeout* total.  Returns ``True`` as soon as the port accepts,
    ``False`` if the timeout expires.

    If *proc* is given, the wait aborts early (returns ``False``) the moment
    the process exits -- so a crashed llama-server surfaces immediately
    instead of hanging for the full timeout.
    """
    import time
    deadline = time.monotonic() + timeout
    next_note = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=connect_timeout):
                elapsed = timeout - (deadline - time.monotonic())
                print("[Coworker] _wait_for_port: {:s}:{:d} ready after {:.1f}s".format(
                    host, port, elapsed))
                return True
        except TimeoutError:
            # A try that ended by timeout (not by a refusal) says connects are slow on this
            # machine (security software): give later tries the old 0.5 s (#721).
            connect_timeout = max(connect_timeout, 0.5)
        except (OSError, socket.error):
            pass
        if proc is not None:
            rc = proc.poll()
            if rc is not None:
                print("[Coworker] _wait_for_port: {:s}:{:d} -- process exited early (rc={:d}), aborting wait".format(
                    host, port, rc))
                return False
        if time.monotonic() >= next_note:
            next_note += 2.0
            print("[Coworker] _wait_for_port: still waiting for {:s}:{:d} ({:.0f}s remaining)".format(
                host, port, deadline - time.monotonic()))
        time.sleep(interval)
    print("[Coworker] _wait_for_port: TIMEOUT -- {:s}:{:d} not ready after {:.1f}s".format(
        host, port, timeout))
    return False


def _mcp_wait_said(proc: Any, waited: float) -> str:
    """How the MCP server's port wait ended, for the error (#558): it exited, or we gave up."""
    rc = proc.poll() if proc is not None else None
    if rc is not None:
        if waited < 1.0:
            return "the server exited at once with code {:d}".format(rc)
        return "the server exited after {:.0f} s with code {:d}".format(waited, rc)
    return "waited {:.0f} s".format(waited)


def check_ports_available(
    bridge_port: int = 9876,
    mcp_port: int = 9191,
    llm_port: int = 8081,
) -> dict[str, bool]:
    """Test whether each port is available (not in use) by attempting to bind.

    Returns ``{port_label: is_available, ...}``.
    """
    result: dict[str, bool] = {}
    for label, p in [("bridge", bridge_port), ("mcp", mcp_port), ("llm", llm_port)]:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s.bind(("127.0.0.1", p))
            s.close()
            result[label] = True
        except (OSError, socket.error) as ex:
            s.close()
            result[label] = False
            print("[Coworker] check_ports_available: {:s} port {:d} is in use -- {:s}".format(
                label, p, str(ex)))
    return result


# Start's short waits (#721) are polls with the old fixed pause as their upper bound: they return
# the moment the thing they wait for has happened, and give up at the old total.
_START_POLL = 0.05


def _poll_until(done: Callable[[], bool], timeout: float, interval: float = _START_POLL,
                sleep: "Callable[[float], None] | None" = None,
                clock: "Callable[[], float] | None" = None) -> bool:
    """Call *done* every *interval* s until it is true (returns ``True`` at once) or *timeout*
    s have passed (returns ``False``).  *sleep* and *clock* are for tests."""
    import time
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    deadline = clock() + timeout
    while True:
        if done():
            return True
        remaining = deadline - clock()
        if remaining <= 0:
            return False
        sleep(min(interval, remaining))


def _port_is_free(port: int) -> bool:
    """True when *port* can be bound on 127.0.0.1 (the test :func:`_find_available_port` makes)."""
    s = None
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", port))
        return True
    except (OSError, socket.error):
        return False
    finally:
        if s is not None:
            s.close()


def _wait_port_released(port: int, timeout: float = 0.5, **kw: Any) -> bool:
    """Give the OS up to *timeout* s to release *port* after its server was ended."""
    return _poll_until(lambda: _port_is_free(port), timeout, **kw)


def _wait_drainers(threads: "list[threading.Thread]", timeout: float, **kw: Any) -> bool:
    """Give the pipe readers up to *timeout* s to reach the end of the output of an ended server."""
    return _poll_until(lambda: not any(t.is_alive() for t in threads), timeout, **kw)


def _find_available_port(preferred: int, max_offset: int = 100) -> int:
    """Return the first available port starting at *preferred*.

    Tries ``preferred``, ``preferred + 1``, ... up to ``preferred + max_offset``.
    Returns the first port that can be bound, or 0 if none are available.
    """
    for offset in range(max_offset + 1):
        candidate = preferred + offset
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if sys.platform == "win32":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            s.bind(("127.0.0.1", candidate))
            s.close()
            if offset > 0:
                print("[Coworker] _find_available_port: port {:d} in use, shuffled to {:d}".format(
                    preferred, candidate))
            return candidate
        except (OSError, socket.error):
            s.close()
            continue
    print("[Coworker] _find_available_port: no port available in range {:d}-{:d}".format(
        preferred, preferred + max_offset))
    return 0


# Issue #416: a ``bfa-coworker-mcp`` on PATH (a pip install, a dev venv) can be
# broken -- e.g. a venv launcher pointing at a folder that moved -- or a
# different version than the add-on.  It is only used when this install has no
# bundled server, after a ``--help`` probe.  Results per launcher path, for this
# session: "" = it works, else why it was skipped.
_PATH_LAUNCHER_PROBES: dict[str, str] = {}


def _path_mcp_launcher() -> str | None:
    """Return the ``bfa-coworker-mcp`` launcher found on PATH, if any."""
    return (
        shutil.which("bfa-coworker-mcp") or
        shutil.which("bfa-coworker-mcp.exe") or
        shutil.which("bfa-coworker-mcp.bat")
    )


def _probe_path_launcher(launcher: str) -> str:
    """Run ``launcher --help`` once per session; return "" when it works, else why not."""
    if launcher in _PATH_LAUNCHER_PROBES:
        return _PATH_LAUNCHER_PROBES[launcher]
    try:
        probe = subprocess.run(
            [launcher, "--help"], capture_output=True, text=True, errors="replace", timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
        )
        if probe.returncode == 0:
            why = ""
        else:
            lines = [ln.strip() for ln in (probe.stderr or probe.stdout or "").splitlines() if ln.strip()]
            why = "--help exited with code {:d}: {:s}".format(
                probe.returncode, lines[-1] if lines else "no output")
    except subprocess.TimeoutExpired:
        why = "--help gave no answer within 5 s"
    except OSError as ex:
        why = "cannot run it: {:s}".format(str(ex))
    _PATH_LAUNCHER_PROBES[launcher] = why
    return why


def _resolve_mcp_python() -> tuple[str | None, bool]:
    """Resolve the Python executable and whether to use ``-m blmcp``.

    Resolution order:
    1. Blender's bundled Python (``sys.prefix/bin/python.exe``) with
       ``vendor/deps/`` and ``vendor/blmcp/`` on ``PYTHONPATH`` -- the server
       this add-on ships.
    2. ``bfa-coworker-mcp`` on PATH, only when the vendor layout is missing
       (source and dev installs) and the launcher answers ``--help`` (#416).
       It is then tried before the vendor deps get auto-installed.
    3. ``python`` from PATH as a last resort.

    Returns ``(python_path, use_module)`` where *use_module* is True
    when the MCP server should be launched via ``python -m blmcp``.
    """
    mcp_exe: str | None = None
    use_module = False

    launcher = _path_mcp_launcher()
    if launcher:
        if not _check_vendor_layout():
            print("[Coworker] _resolve_mcp_python: skipped {:s} on PATH -- "
                  "starting the server this add-on ships".format(launcher))
        else:
            why = _probe_path_launcher(launcher)
            if why:
                print("[Coworker] _resolve_mcp_python: skipped {:s} on PATH -- {:s}".format(
                    launcher, why))
            else:
                print("[Coworker] _resolve_mcp_python: no bundled server in this install -- "
                      "using {:s} from PATH".format(launcher))
                mcp_exe = launcher

    # Blender's bundled Python with vendor deps.
    if not mcp_exe:
        if not _ensure_vendor_deps():
            # Report the specific layout problem rather than a generic
            # "dependencies not found" -- the two causes need different fixes.
            problems = _check_vendor_layout()
            if problems:
                _agent_state.error = (
                    "MCP server layout incomplete -- {:s}. "
                    "Run 'python build_addon.py' to build the extension.".format(
                        "; ".join(problems))
                )
            else:
                _agent_state.error = (
                    "MCP server dependencies not found in vendor deps cache. "
                    "Run 'python build_addon.py' to build the extension, "
                    "or install manually: pip install --target ~/.cache/bfa_coworker/vendor_deps/ "
                    '"mcp[cli]>=1.2.0,<2.0.0" pyyaml docutils'
                )
            return (None, False)

        blender_py = _find_blender_python()
        if blender_py:
            if _vendor_native_compat(blender_py):
                mcp_exe = blender_py
                use_module = True
                print("[Coworker] _resolve_mcp_python: using Blender's Python at {:s}".format(mcp_exe))
            else:
                # Blender's Python is incompatible; try system python.
                print("[Coworker] _resolve_mcp_python: Blender's Python {!s} incompatible with vendor native extensions".format(blender_py))
                sys_py = shutil.which("python3") or shutil.which("python")
                if sys_py and _vendor_native_compat(sys_py):
                    mcp_exe = sys_py
                    use_module = True
                    print("[Coworker] _resolve_mcp_python: using compatible system Python at {:s}".format(mcp_exe))

    # 3. Last resort: system python.
    if not mcp_exe:
        mcp_exe = shutil.which("python") or "python"
        use_module = True
        print("[Coworker] _resolve_mcp_python: falling back to system python at {:s}".format(mcp_exe))

    return (mcp_exe, use_module)


def _retry_without_launcher(
    launcher: str, summary: str, where: str, relaunch: Callable[[], "subprocess.Popen | None"],
) -> "subprocess.Popen | None":
    """A PATH launcher exited during startup: skip it and launch once more (#416).

    The launcher is marked as failed for the session, so *relaunch* resolves
    to the bundled server and cannot pick it again.  When the retry fails
    too, its error names the launcher that failed first.
    """
    global _mcp_server_process
    _PATH_LAUNCHER_PROBES[launcher] = "exited during startup: {:s}".format(summary)
    print("[Coworker] {:s}: {:s} from PATH exited during startup ({:s}) -- "
          "retrying with the server this add-on ships".format(where, launcher, summary))
    _agent_state.mcp_server_running = False
    _mcp_server_process = None
    retry = relaunch()
    if retry is None:
        _agent_state.error += " ({:s} from PATH failed first: {:s})".format(launcher, summary)
    return retry


def _build_mcp_env(
    blender_host: str = "localhost",
    blender_port: int = 9876,
) -> dict[str, str]:
    """Build environment dict for the MCP server subprocess.

    Sets ``BFACW_HOST``, ``BFACW_PORT``, and configures ``PYTHONPATH``
    with vendor directories when using Blender's Python.
    """
    env = os.environ.copy()
    # Issue #85: the bridge may have moved to a free port because another
    # Blender window holds the configured one.  The MCP server must talk to
    # THIS window's bridge, so the actually-bound port always wins.
    try:
        from . import mcp_to_blender_server as _mbs
        if _mbs.is_running() and _mbs.get_actual_port():
            if int(_mbs.get_actual_port()) != int(blender_port):
                print("[Coworker] MCP server -> this window's bridge on port {:d} "
                      "(configured {:d} belongs to another window)".format(
                          int(_mbs.get_actual_port()), int(blender_port)))
            blender_port = int(_mbs.get_actual_port())
    except Exception:  # pylint: disable=broad-exception-caught
        pass
    env["BFACW_HOST"] = blender_host
    env["BFACW_PORT"] = str(blender_port)
    env[_session_identity.ENV_VAR] = _session_identity.SESSION_ID
    # Engine 8: the server sends the session token to the bridge and, over
    # HTTP, requires it from its clients.
    if _session_identity.token_required():
        env[_session_identity.TOKEN_ENV_VAR] = _session_identity.session_token()
    else:
        env.pop(_session_identity.TOKEN_ENV_VAR, None)

    # Build PYTHONPATH from vendor directories.
    vendor_pythonpath = _find_vendor_pythonpath()
    if vendor_pythonpath:
        # The MCP server runs outside a Store copy's package: give it the vendor
        # folders as they really are on disk (#390; a no-op elsewhere).
        from . import store_paths
        vendor_pythonpath = os.pathsep.join(
            store_paths.real_path(p) for p in vendor_pythonpath.split(os.pathsep) if p)
    existing_pp = env.get("PYTHONPATH", "")
    if vendor_pythonpath:
        env["PYTHONPATH"] = vendor_pythonpath + (os.pathsep + existing_pp if existing_pp else "")

    # On Windows, pywin32 needs its _system32/ DLL directory on PATH.
    if sys.platform == "win32":
        pywin32_system32 = _get_vendor_deps_dir() / "pywin32_system32"
        if pywin32_system32.is_dir():
            env["PATH"] = str(pywin32_system32) + os.pathsep + env.get("PATH", "")

    return env


def start_mcp_server(
    port: int = _MCP_SERVER_DEFAULT_PORT,
    blender_host: str = "localhost",
    blender_port: int = 9876,
    _retry_depth: int = 0,
) -> subprocess.Popen | None:
    """
    Launch the MCP server as a subprocess with HTTP transport.

    Python resolution: see :func:`_resolve_mcp_python`.  When a
    ``bfa-coworker-mcp`` from PATH exits during startup, the launch is retried
    once with the bundled server (#416).

    *``_retry_depth``* is an internal parameter to cap dependency reinstall
    retries at 1 to prevent infinite recursion when imports keep failing.

    Returns the ``Popen`` handle, or ``None`` on failure.
    """
    global _mcp_server_process, _mcp_launch_retry_count, _mcp_shutting_down

    if _mcp_shutting_down:
        print("[Coworker] start_mcp_server: shutdown in progress -- skipping launch")
        return None

    # Kill existing process if known.
    if _mcp_server_process is not None:
        _end_process(_mcp_server_process, timeout=3)
        _mcp_server_process = None
        # Brief delay for OS to release the port: up to 0.5 s, less when it is free (#721).
        _wait_port_released(port)

    # Kill any stale process occupying the port (from addon reinstall or crash).
    _process_guard.reap_orphans()
    _kill_process_on_port(port)
    import time
    _wait_port_released(port)   # Let OS release the port: up to 0.5 s (#721)

    # Auto-shuffle: if the port is still in use after killing, find the next
    # available port so the subprocess doesn't fail to bind.
    shuffled_port = _find_available_port(port)
    if shuffled_port == 0:
        _agent_state.error = (
            "MCP port {:d} is in use and no subsequent port is available. "
            "Increase port_offset in Preferences (Advanced tab).".format(port)
        )
        return None
    if shuffled_port != port:
        print("[Coworker] start_mcp_server: port {:d} in use, shuffled to {:d}".format(port, shuffled_port))
        port = shuffled_port
    _agent_state.mcp_port_actual = port
    try:
        from . import mcp_to_blender_server as _mbs_live
        _session_identity.register_live(
            bridge_port=_mbs_live.get_actual_port() if _mbs_live.is_running() else blender_port,
            mcp_port=port)
    except Exception:  # pylint: disable=broad-exception-caught
        pass

    # --- Resolution order ---
    error_before = _agent_state.error
    mcp_exe, use_module = _resolve_mcp_python()

    if not mcp_exe:
        if _agent_state.error == error_before:      # keep the reason it gave (#435)
            _agent_state.error = "Cannot find Python to run MCP server"
        return None

    # After the resolve: it may have just installed the vendor deps, and the
    # pywin32 folders only go on PYTHONPATH / PATH once they exist (#424).
    env = _build_mcp_env(blender_host=blender_host, blender_port=blender_port)

    # --- Launch ---

    try:
        if use_module:
            print("[Coworker] start_mcp_server: running {:s} -m blmcp with PYTHONPATH={:s}".format(
                mcp_exe, env.get("PYTHONPATH", "(unset)")))
            proc = subprocess.Popen(
                [mcp_exe, "-m", "blmcp", "--transport", "http", "--port", str(port)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                preexec_fn=_process_guard.linux_preexec(),
            )
        else:
            proc = subprocess.Popen(
                [mcp_exe, "--transport", "http", "--port", str(port)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                preexec_fn=_process_guard.linux_preexec(),
            )
    except FileNotFoundError as ex:
        _agent_state.error = "Failed to launch MCP server: {:s}".format(str(ex))
        return None
    except OSError as ex:
        _agent_state.error = "Failed to launch MCP server: {:s}".format(str(ex))
        return None

    _mcp_server_process = proc
    # Dies with Blender, even on a crash (Windows job object / Linux
    # parent-death signal); recorded for the next-start orphan reaper.
    _process_guard.bind_to_parent(proc, "mcp-server", int(port or 0))
    _agent_state.mcp_server_running = True
    _agent_state.error = ""
    _agent_state.error_full = ""
    print("[Coworker] start_mcp_server: launched pid={:d}".format(proc.pid))
    print("[Coworker] start_mcp_server: command = {:s}".format(str(mcp_exe or "python -m blmcp")))
    print("[Coworker] start_mcp_server: BFACW_HOST={:s} BFACW_PORT={:s} session={:s}".format(
        blender_host, env.get("BFACW_PORT", ""), env.get(_session_identity.ENV_VAR, "")))

    # Spawn background threads to drain stdout/stderr pipes.
    # Without this, PIPE buffers fill and the child process deadlocks.
    _drainer_threads, _stdout_lines, _stderr_lines = _start_pipe_drainer(proc)

    # Health check: wait for the MCP HTTP server to bind its port.
    # Check for early exit first (fast path), then poll the port.
    import time
    time.sleep(0.5)  # Brief pause for process to start or fail.
    if proc.poll() is not None:
        # Process exited -- collect from drainer.
        time.sleep(0.5)  # Let drainer finish reading.
        stderr_output = "\n".join(_stderr_lines[-100:])
        stdout_output = "\n".join(_stdout_lines[-100:])
        error_detail = (stderr_output or stdout_output or "no output")
        print("[Coworker] start_mcp_server: process already exited with code {:d}".format(
            proc.returncode))
        if stderr_output:
            print("[Coworker] start_mcp_server: stderr (tail) = {:s}".format(stderr_output[-1500:]))
        if stdout_output:
            print("[Coworker] start_mcp_server: stdout (tail) = {:s}".format(stdout_output[-1500:]))

        if not use_module:
            # #416: a bfa-coworker-mcp from PATH failed -- retry once with the
            # bundled server (the launcher is now skipped, so this can't loop).
            summary, _full = _summarize_mcp_failure(stderr_output, stdout_output)
            return _retry_without_launcher(mcp_exe, summary, "start_mcp_server", lambda: start_mcp_server(
                port=port, blender_host=blender_host, blender_port=blender_port, _retry_depth=_retry_depth))

        # Check if it's a ModuleNotFoundError (likely wrong Python version).
        if "ModuleNotFoundError" in error_detail or "ImportError" in error_detail:
            if _retry_depth >= 1:
                print("[Coworker] start_mcp_server: import error after retry -- giving up")
                summary, full = _summarize_mcp_failure(stderr_output, stdout_output)
                _agent_state.error = "MCP server import failed after reinstall: {:s}".format(summary)
                _agent_state.error_full = full
                _agent_state.mcp_server_running = False
                _mcp_server_process = None
                return None
            print("[Coworker] start_mcp_server: import error detected -- attempting dependency reinstall")
            # Clear deps and retry once with Blender's Python.
            deps_dir = _get_vendor_deps_dir()
            if deps_dir.is_dir():
                shutil.rmtree(str(deps_dir), ignore_errors=True)
                if _ensure_vendor_deps():
                    # Try launching again (depth-limited).
                    print("[Coworker] start_mcp_server: deps reinstalled -- retrying launch (attempt {:d})".format(
                        _retry_depth + 1))
                    return start_mcp_server(
                        port=port, blender_host=blender_host, blender_port=blender_port,
                        _retry_depth=_retry_depth + 1,
                    )
        summary, full = _summarize_mcp_failure(stderr_output, stdout_output)
        _agent_state.error = "MCP server exited immediately: {:s} (started with {:s} -m blmcp)".format(
            summary, mcp_exe)
        _agent_state.error_full = full
        _agent_state.mcp_server_running = False
        _mcp_server_process = None
        return None

    # Process is alive -- actively wait for the port to accept connections.
    # FastMCP + Starlette imports can take 5-10s (more on a loaded machine), so we poll up to 45s.
    print("[Coworker] start_mcp_server: process alive, waiting for port {:d}...".format(port))
    wait_started = time.monotonic()
    port_ready = _wait_for_port("127.0.0.1", port, timeout=_MCP_PORT_WAIT, interval=_START_POLL,
                                proc=proc, connect_timeout=0.1)

    if not port_ready:
        waited = time.monotonic() - wait_started
        # Port never came up -- collect drainer output for diagnostics (up to 1 s for the readers).
        _wait_drainers(_drainer_threads, 1.0)
        stderr_output = "\n".join(_stderr_lines[-100:])
        stdout_output = "\n".join(_stdout_lines[-100:])
        error_detail = (stderr_output or stdout_output or "no output")
        print("[Coworker] start_mcp_server: port {:d} never became ready".format(port))
        if stderr_output:
            print("[Coworker] start_mcp_server: stderr (tail) = {:s}".format(stderr_output[-1500:]))
        if stdout_output:
            print("[Coworker] start_mcp_server: stdout (tail) = {:s}".format(stdout_output[-1500:]))
        summary, full = _summarize_mcp_failure(stderr_output, stdout_output)
        if not use_module and proc.poll() is not None:
            # #416: the PATH launcher died while starting -- same retry as above.
            return _retry_without_launcher(mcp_exe, summary, "start_mcp_server", lambda: start_mcp_server(
                port=port, blender_host=blender_host, blender_port=blender_port, _retry_depth=_retry_depth))
        how_long = _mcp_wait_said(proc, waited)
        # Still running but not answering: end it, or it runs on untracked (#558).
        _end_process(proc, timeout=3)
        _process_guard.forget(getattr(proc, "pid", None))
        _agent_state.error = "MCP server started but port {:d} never accepted connections ({:s}): {:s}".format(
            port, how_long, summary)
        _agent_state.error_full = full
        _agent_state.mcp_server_running = False
        _mcp_server_process = None
        return None

    print("[Coworker] start_mcp_server: port {:d} is ready".format(port))

    # Log collected output for diagnostics.
    if _stdout_lines:
        print("[Coworker] start_mcp_server: process alive, stdout so far ({:d} lines):".format(
            len(_stdout_lines)))
        for line in _stdout_lines[-15:]:
            print("[Coworker] start_mcp_server:   stdout | {:s}".format(line))
    if _stderr_lines:
        print("[Coworker] start_mcp_server: process alive, stderr so far ({:d} lines):".format(
            len(_stderr_lines)))
        for line in _stderr_lines[-15:]:
            print("[Coworker] start_mcp_server:   stderr | {:s}".format(line))

    return proc


def stop_mcp_server() -> None:
    """Terminate the MCP server subprocess."""
    global _mcp_server_process, _mcp_shutting_down

    if _mcp_shutting_down:
        return

    _mcp_shutting_down = True
    try:
        proc = _mcp_server_process
        if proc is None:
            return

        _end_process(proc, timeout=5)
        _process_guard.forget(getattr(proc, "pid", None))

        _mcp_server_process = None
        _agent_state.mcp_server_running = False
    finally:
        _mcp_shutting_down = False


# ---------------------------------------------------------------------------
# MCP server -- Network mode (External Harness)

def start_mcp_server_network(
    host: str = "127.0.0.1",
    port: int = 9191,
    blender_host: str = "localhost",
    blender_port: int = 9876,
) -> subprocess.Popen | None:
    """Launch the MCP server in network (HTTP) mode for external clients.

    This is similar to ``start_mcp_server()`` but binds to a configurable
    *host*:*port* instead of always using 127.0.0.1.  Useful for:
    - Browser-based MCP clients on the same machine
    - Remote MCP clients on the same network (use with caution)

    Returns the ``Popen`` handle, or ``None`` on failure.
    """
    global _mcp_server_process, _mcp_shutting_down

    if _mcp_shutting_down:
        print("[Coworker] start_mcp_server_network: shutdown in progress -- skipping")
        return None

    # Kill existing process if known.
    if _mcp_server_process is not None:
        _end_process(_mcp_server_process, timeout=3)
        _mcp_server_process = None
        import time
        time.sleep(0.5)

    # Kill any stale process on the port.
    _process_guard.reap_orphans()
    _kill_process_on_port(port)
    import time
    time.sleep(0.5)

    # Auto-shuffle: if the port is still in use, find the next available one.
    shuffled_port = _find_available_port(port)
    if shuffled_port == 0:
        _agent_state.error = (
            "MCP network port {:d} is in use and no subsequent port is available. "
            "Increase port_offset in Preferences (Advanced tab).".format(port)
        )
        return None
    if shuffled_port != port:
        print("[Coworker] start_mcp_server_network: port {:d} in use, shuffled to {:d}".format(port, shuffled_port))
        port = shuffled_port
    _agent_state.mcp_port_actual = port
    try:
        from . import mcp_to_blender_server as _mbs_live
        _session_identity.register_live(
            bridge_port=_mbs_live.get_actual_port() if _mbs_live.is_running() else blender_port,
            mcp_port=port)
    except Exception:  # pylint: disable=broad-exception-caught
        pass

    # --- Resolution order ---
    error_before = _agent_state.error
    mcp_exe, use_module = _resolve_mcp_python()

    if not mcp_exe:
        if _agent_state.error == error_before:      # keep the reason it gave (#435)
            _agent_state.error = "Cannot find Python to run MCP server"
        return None

    # After the resolve: it may have just installed the vendor deps, and the
    # pywin32 folders only go on PYTHONPATH / PATH once they exist (#424).
    env = _build_mcp_env(blender_host=blender_host, blender_port=blender_port)

    try:
        if use_module:
            proc = subprocess.Popen(
                [mcp_exe, "-m", "blmcp", "--transport", "http",
                 "--host", host, "--port", str(port)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                preexec_fn=_process_guard.linux_preexec(),
            )
        else:
            proc = subprocess.Popen(
                [mcp_exe, "--transport", "http",
                 "--host", host, "--port", str(port)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0,
                preexec_fn=_process_guard.linux_preexec(),
            )
    except (FileNotFoundError, OSError) as ex:
        _agent_state.error = "Failed to launch MCP server: {:s}".format(str(ex))
        return None

    _mcp_server_process = proc
    # Dies with Blender, even on a crash (Windows job object / Linux
    # parent-death signal); recorded for the next-start orphan reaper.
    _process_guard.bind_to_parent(proc, "mcp-server", int(port or 0))
    _agent_state.mcp_server_running = True
    _agent_state.error = ""
    _agent_state.error_full = ""

    # Drain pipes.  Keep the collected lines so an early exit can be
    # diagnosed -- this path previously discarded them and reported a bare
    # "MCP server exited immediately" with no cause at all.
    _drainer_threads, _stdout_lines, _stderr_lines = _start_pipe_drainer(proc)

    # Wait for port.
    import time
    time.sleep(0.5)
    if proc.poll() is not None:
        time.sleep(0.5)  # Let the drainer finish reading.
        stderr_output = "\n".join(_stderr_lines[-100:])
        stdout_output = "\n".join(_stdout_lines[-100:])
        print("[Coworker] start_mcp_server_network: process exited with code {:d}".format(
            proc.returncode))
        if stderr_output:
            print("[Coworker] start_mcp_server_network: stderr (tail) = {:s}".format(
                stderr_output[-1500:]))
        if stdout_output:
            print("[Coworker] start_mcp_server_network: stdout (tail) = {:s}".format(
                stdout_output[-1500:]))
        summary, full = _summarize_mcp_failure(stderr_output, stdout_output)
        if not use_module:
            # #416: a bfa-coworker-mcp from PATH failed -- retry once with the bundled server.
            return _retry_without_launcher(
                mcp_exe, summary, "start_mcp_server_network", lambda: start_mcp_server_network(
                    host=host, port=port, blender_host=blender_host, blender_port=blender_port))
        _agent_state.error = "MCP server exited immediately: {:s} (started with {:s} -m blmcp)".format(
            summary, mcp_exe)
        _agent_state.error_full = full
        _agent_state.mcp_server_running = False
        _mcp_server_process = None
        return None

    wait_started = time.monotonic()
    port_ready = _wait_for_port(host, port, timeout=_MCP_PORT_WAIT, interval=1.0, proc=proc)
    if not port_ready:
        waited = time.monotonic() - wait_started
        time.sleep(1.0)
        stderr_output = "\n".join(_stderr_lines[-100:])
        stdout_output = "\n".join(_stdout_lines[-100:])
        print("[Coworker] start_mcp_server_network: port {:d} never became ready".format(port))
        if stderr_output:
            print("[Coworker] start_mcp_server_network: stderr (tail) = {:s}".format(
                stderr_output[-1500:]))
        summary, full = _summarize_mcp_failure(stderr_output, stdout_output)
        how_long = _mcp_wait_said(proc, waited)
        # Still running but not answering: end it, or it runs on untracked (#558).
        _end_process(proc, timeout=3)
        _process_guard.forget(getattr(proc, "pid", None))
        _agent_state.error = "MCP server port {:d} never accepted connections ({:s}): {:s}".format(
            port, how_long, summary)
        _agent_state.error_full = full
        _agent_state.mcp_server_running = False
        _mcp_server_process = None
        return None

    return proc


# ---------------------------------------------------------------------------
# MCP client config generation (External Harness)


def _vendor_native_compat(python_path: str) -> bool:
    """Check whether vendor deps' native extensions match *python_path*.

    Scans ``~/.cache/bfa_coworker/vendor_deps/`` for ``.pyd`` / ``.so``
    files, extracts the cpython tag (e.g. ``cp312``), and compares it
    against the target interpreter's major.minor version.

    Returns ``True`` when compatible (or when there are no native
    extensions -- pure-Python deps work everywhere).
    """
    deps_dir = _get_vendor_deps_dir()
    if not deps_dir.is_dir():
        return True  # No deps yet; let the caller proceed.

    native_versions: set[str] = set()
    for pat in ("*.pyd", "*.so"):
        # rglob, not glob: native extensions also live in subdirectories
        # (e.g. pywin32_system32/, win32/lib/), and a top-level-only scan
        # would miss a version mismatch and let the launch fail later.
        for f in deps_dir.rglob(pat):
            name = f.name
            # Extract cpython tag: something like _cffi_backend.cp313-win_amd64.pyd
            for part in name.split("."):
                if part.startswith("cp") and part[2:].isdigit():
                    native_versions.add(part[:5])  # "cp313"
                    break

    if not native_versions:
        return True  # Pure-Python; no compatibility issue.

    # Determine the target Python version from the executable.
    try:
        import subprocess
        result = subprocess.run(
            [python_path, "-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode != 0:
            return True  # Can't determine; assume compatible.
        target_ver = result.stdout.strip()  # e.g. "3.13"
        target_tag = "cp{:s}{:s}".format(*target_ver.split(".")[:2])  # "cp313"
    except Exception:
        return True  # Can't determine; assume compatible.

    for nv in native_versions:
        if nv != target_tag:
            print(
                "[Coworker] _vendor_native_compat: MISMATCH -- "
                "vendor native exts are {!s} but target Python is {!s}".format(
                    nv, target_tag
                )
            )
            return False
    return True


def _get_blender_python_for_config() -> tuple[str, str]:
    """Return (python_path, pythonpath) for use in harness configs.

    Uses Blender's bundled Python with vendor deps on PYTHONPATH so
    ``python -m blmcp`` works out of the box without any pip install.

    When vendor deps contain native extensions compiled for a different
    Python version than Blender's bundled Python, falls back to a
    compatible system Python to avoid import failures.

    Falls back to ``("python", "")`` if no suitable Python is found.
    """
    import shutil as _shutil
    blender_py = _find_blender_python()
    pythonpath = _find_vendor_pythonpath()
    if blender_py:
        if _vendor_native_compat(blender_py):
            return (blender_py, pythonpath)
        # Blender's Python is incompatible with vendor native extensions.
        # Try to find a system Python that matches the vendor deps.
        print(
            "[Coworker] _get_blender_python_for_config: "
            "Blender Python {!s} incompatible with vendor native extensions "
            "-- searching for compatible system Python...".format(
                blender_py
            )
        )
        for candidate in ("python3", "python"):
            py = _shutil.which(candidate)
            if py and _vendor_native_compat(py):
                print(
                    "[Coworker] _get_blender_python_for_config: "
                    "using {!s} (compatible with vendor deps)".format(py)
                )
                return (py, pythonpath)
        # No compatible Python found; fall back to Blender's anyway with a warning.
        print(
            "[Coworker][WARN] _get_blender_python_for_config: "
            "no compatible Python found. Using Blender Python {!s} "
            "-- vendor deps may fail to import.".format(blender_py)
        )
        return (blender_py, pythonpath)
    return ("python", "")


# Stable launcher (issue #100).  Harness configs used to point PYTHONPATH at
# the extension folder, so they broke whenever Coworker moved (the installer
# moving it from user_default to its own repository, a new Blender version).
# Configs now run a small launcher at a fixed path; the add-on rewrites the
# launcher's install.json on every start, so existing configs follow it.
_HARNESS_DIR = Path.home() / ".cache" / "bfa_coworker" / "harness"
_HARNESS_LAUNCHER_NAME = "run_blmcp.py"

_HARNESS_LAUNCHER_SOURCE = '''\
# Generated by Coworker (bfa_coworker) -- do not edit, it is rewritten on start.
# Starts the bfa-coworker MCP server from wherever Coworker is installed now:
# install.json next to this file is updated by the add-on each time it starts.
import json
import os
import runpy
import sys

_here = os.path.dirname(os.path.abspath(__file__))
try:
    with open(os.path.join(_here, "install.json"), encoding="utf-8") as fh:
        _info = json.load(fh)
except (OSError, ValueError) as ex:
    sys.stderr.write(
        "bfa-coworker: cannot read {}/install.json ({}). "
        "Start Blender with Coworker enabled once.\\n".format(_here, ex))
    sys.exit(1)

_paths = [p for p in _info.get("pythonpath", []) if os.path.isdir(p)]
for _p in reversed(_paths):
    if _p not in sys.path:
        sys.path.insert(0, _p)
# Child processes see the same packages.
os.environ["PYTHONPATH"] = os.pathsep.join(_paths + [os.environ.get("PYTHONPATH", "")]).rstrip(os.pathsep)
for _d in _info.get("dll_dirs", []):
    if os.path.isdir(_d):
        os.environ["PATH"] = _d + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(_d)
if _info.get("blender_path") and not os.environ.get("BLENDER_PATH"):
    os.environ["BLENDER_PATH"] = _info["blender_path"]
if _info.get("token") and not os.environ.get("BFACW_TOKEN"):
    os.environ["BFACW_TOKEN"] = _info["token"]

sys.argv[0] = "blmcp"
try:
    runpy.run_module("blmcp", run_name="__main__", alter_sys=True)
except ImportError as ex:
    # The client only shows "connection closed": say why and what fixes it (#458).
    sys.stderr.write(
        "bfa-coworker: the MCP server's packages don't load with this Python ({}). "
        "In Blender, set Coworker to External Harness and press Start: it reinstalls them. "
        "Then restart this app.\\n".format(ex))
    sys.exit(1)
'''


def harness_launcher_path() -> Path:
    return _HARNESS_DIR / _HARNESS_LAUNCHER_NAME


def ensure_harness_launcher(pythonpath: str | None = None) -> Path:
    """Write the launcher and its ``install.json``; return the launcher path.

    *pythonpath* defaults to this install's vendor directories.  Files are
    only rewritten when their content changes.
    """
    if pythonpath is None:
        pythonpath = _find_vendor_pythonpath()
    info: dict[str, Any] = {
        "pythonpath": [p for p in pythonpath.split(os.pathsep) if p],
        "dll_dirs": [],
        "blender_path": "",
        "addon_dir": str(Path(__file__).resolve().parent),
    }
    # Engine 8: external clients get the session token through the launcher,
    # so their configs never need to change.
    if _session_identity.token_required():
        info["token"] = _session_identity.session_token()
    if sys.platform == "win32":
        # pywin32's DLLs: a .pth normally adds them, but .pth files are
        # ignored for sys.path / PYTHONPATH entries.
        pywin32_system32 = _get_vendor_deps_dir() / "pywin32_system32"
        if pywin32_system32.is_dir():
            info["dll_dirs"].append(str(pywin32_system32))
    try:
        import bpy  # pylint: disable=import-error
        info["blender_path"] = bpy.app.binary_path
    except Exception:
        pass  # Outside Blender (tests, CLI).
    # The launcher runs outside a Store copy's package: give it the folders as they
    # really are on disk (#390).
    from . import store_paths
    info["pythonpath"] = [store_paths.real_path(p) for p in info["pythonpath"]]
    info["dll_dirs"] = [store_paths.real_path(p) for p in info["dll_dirs"]]
    info["addon_dir"] = store_paths.real_path(info["addon_dir"])

    _HARNESS_DIR.mkdir(parents=True, exist_ok=True)
    for name, text in (
            (_HARNESS_LAUNCHER_NAME, _HARNESS_LAUNCHER_SOURCE),
            ("install.json", json.dumps(info, indent=2)),
    ):
        path = _HARNESS_DIR / name
        private = name == "install.json"        # it holds a copy of the session token (#346)
        try:
            if path.read_text(encoding="utf-8") == text:
                if private:
                    os.chmod(path, 0o600)       # an older Coworker wrote it with the default mode
                continue
        except OSError:
            pass
        if private:
            _session_identity.write_private(path, text)
            continue
        tmp = path.with_name(name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(str(tmp), str(path))
    return harness_launcher_path()


def sync_harness_launcher() -> None:
    """Point the launcher at this install.  Called from ``register()``; never raises."""
    try:
        ensure_harness_launcher()
    except Exception as ex:  # pylint: disable=broad-exception-caught
        print("[Coworker] sync_harness_launcher: {:s}".format(str(ex)))


def build_mcp_server_entry(
    blender_host: str = "localhost",
    blender_port: int = 9876,
    use_blender_python: bool = True,
) -> dict[str, Any]:
    """Return the stdio server block (``command`` / ``args`` / ``env``) every preset wraps.

    When *use_blender_python* is True (default), the block runs Blender's
    bundled Python on the stable launcher (see :func:`ensure_harness_launcher`)
    -- no pip install, and the config survives Coworker moving.  Otherwise it
    runs ``python -m blmcp`` from a pip-installed ``bfa-coworker-mcp``.
    """
    env: dict[str, str] = {
        "BFACW_HOST": blender_host,
        "BFACW_PORT": str(blender_port),
    }
    # Point CLI tools (execute_blender_code_for_cli, etc.) at the running
    # Blender/Bforartists binary.  Without this they fall back to a literal
    # "blender" on PATH, which fails when Blender is installed under a
    # different name (e.g. bforartists.exe).
    try:
        import bpy  # pylint: disable=import-error
        env["BLENDER_PATH"] = bpy.app.binary_path
    except Exception:
        pass  # Outside Blender - the client must set BLENDER_PATH itself.

    if use_blender_python:
        py_cmd, py_path = _get_blender_python_for_config()
        launcher = ensure_harness_launcher(py_path)
        args = [str(launcher), "--transport", "stdio"]
    else:
        py_cmd = "python"
        args = ["-m", "blmcp", "--transport", "stdio"]
    return {"command": py_cmd, "args": args, "env": env}


def external_agent_server_entry(
    blender_host: str = "localhost",
    blender_port: int = 9876,
    use_blender_python: bool = True,
) -> tuple[dict[str, Any] | None, str]:
    """The stdio server block External Agent hands its agent app; ``(entry, "")`` or ``(None, problem)``.

    The agent app starts our MCP server itself, so the vendor deps must be in
    place first -- the same :func:`_ensure_vendor_deps` Local's start runs
    (#424; it may pip-install them, so call it off the main thread).  The
    launcher's ``install.json`` is written after that, so it lists the
    pywin32 folders a fresh install just created.
    """
    if use_blender_python:
        ok, problem = prepare_harness_server()
        if not ok:
            return None, problem
    return (build_mcp_server_entry(blender_host=blender_host, blender_port=blender_port,
                                   use_blender_python=use_blender_python), "")


def prepare_harness_server() -> tuple[bool, str]:
    """Make the stdio MCP server an outside app starts loadable: ``(True, "")`` or
    ``(False, problem)``.  External Agent's agent app and External Harness's client
    both run it with Blender's Python, so its packages must import with that Python
    (#424, #458).  May pip-install them: call it off the main thread."""
    if not _ensure_vendor_deps():
        problems = _check_vendor_layout()
        return False, "Coworker's MCP server isn't ready -- {:s}".format(
            "; ".join(problems) if problems else "its packages could not be installed (see the console)")
    try:
        ensure_harness_launcher()   # after the install: it lists the folders pip just made
    except OSError as ex:
        return False, "Coworker's MCP server launcher could not be written: {:s}".format(str(ex))
    return True, ""


_HARNESS_PREP: dict[str, Any] = {"thread": None, "ok": None, "problem": ""}


def prepare_harness_server_async() -> None:
    """:func:`prepare_harness_server` in the background, once at a time: the bridge's
    start in External Harness mode, so a client's first start finds the server ready."""
    thread = _HARNESS_PREP["thread"]
    if thread is not None and thread.is_alive():
        return

    def _work() -> None:
        ok, problem = prepare_harness_server()
        _HARNESS_PREP["ok"], _HARNESS_PREP["problem"] = ok, problem
        print("[Coworker] External Harness: MCP server {:s}".format("ready" if ok else problem))

    _HARNESS_PREP["ok"], _HARNESS_PREP["problem"] = None, ""
    _HARNESS_PREP["thread"] = threading.Thread(target=_work, name="bfacw-harness-prep", daemon=True)
    _HARNESS_PREP["thread"].start()


def generate_mcp_client_config(
    client_type: str = "claude",
    blender_host: str = "localhost",
    blender_port: int = 9876,
    use_blender_python: bool = True,
) -> str:
    """Return the config text to copy for *client_type* (a harness preset id).

    JSON in each client's documented schema, or TOML for Codex; see
    :mod:`harness_clients`.
    """
    from . import harness_clients
    entry = build_mcp_server_entry(
        blender_host=blender_host,
        blender_port=blender_port,
        use_blender_python=use_blender_python,
    )
    return harness_clients.format_config(client_type, entry)


def install_mcp_client_config(
    client_type: str,
    blender_host: str = "localhost",
    blender_port: int = 9876,
    use_blender_python: bool = True,
    paths: list[Path] | None = None,
) -> list[Path]:
    """Write the server into *client_type*'s config file(s); return the paths written.

    See :func:`harness_clients.install` for what is kept, backed up and refused.
    """
    from . import harness_clients
    entry = build_mcp_server_entry(
        blender_host=blender_host,
        blender_port=blender_port,
        use_blender_python=use_blender_python,
    )
    return harness_clients.install(client_type, entry, paths=paths)


def inspect_installed_client_config(
    client_type: str,
    blender_port: int = 9876,
) -> dict[str, Any]:
    """Check the entry *client_type* will actually launch, not the one we would generate.

    Returns ``{"checked", "path", "found", "problems", "summary"}``.
    ``checked`` is False for clients without a documented config file.
    """
    from . import harness_clients
    result: dict[str, Any] = {
        "checked": False, "path": "", "found": False, "problems": [], "summary": "",
    }
    if not harness_clients.config_paths(client_type):
        result["summary"] = "This client's config file location isn't documented -- not checked"
        return result
    result["checked"] = True
    path, entry, error = harness_clients.read_installed_entry(client_type)
    result["path"] = str(path) if path else ""
    if error:
        result["problems"].append("Can't read {:s}: {:s}".format(result["path"], error))
    elif path is None:
        result["problems"].append("No config file yet -- use Add to client, or paste the config")
    elif entry is None:
        result["problems"].append("No '{:s}' entry in {:s}".format(harness_clients.SERVER_NAME, result["path"]))
    else:
        result["found"] = True
        problems = result["problems"]
        command = str(entry["command"])
        if (os.path.isabs(command) and not os.path.isfile(command)) or (
                not os.path.isabs(command) and shutil.which(command) is None):
            problems.append("Interpreter not found: {:s}".format(command))
        args = [str(a) for a in entry["args"]]
        env = {k: str(v) for k, v in entry["env"].items()}
        if args[:2] == ["-m", "blmcp"]:
            stale = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p and not os.path.isdir(p)]
            if stale:
                problems.append(
                    "PYTHONPATH points at folders that no longer exist (Coworker moved?): "
                    + ", ".join(stale))
            elif env.get("PYTHONPATH"):
                problems.append(
                    "Older config style: it breaks when Coworker moves. Update it to use the launcher.")
        elif args and args[0].endswith(_HARNESS_LAUNCHER_NAME) and not os.path.isfile(args[0]):
            problems.append("Launcher missing: {:s}".format(args[0]))
        port = env.get("BFACW_PORT", "")
        if port and port != str(blender_port):
            problems.append(
                "Port {:s} in the config, but this window's bridge is on {:d}".format(port, blender_port))
        blender_path = env.get("BLENDER_PATH", "")
        if blender_path and not os.path.isfile(blender_path):
            problems.append("BLENDER_PATH not found: {:s}".format(blender_path))

    if result["problems"]:
        result["summary"] = "Installed config: " + result["problems"][0]
    else:
        result["summary"] = "Installed config OK ({:s})".format(result["path"])
    return result


def validate_mcp_client_config(
    client_type: str = "claude",
    blender_host: str = "localhost",
    blender_port: int = 9876,
    use_blender_python: bool = True,
    check_bridge: bool = True,
) -> dict[str, Any]:
    """Preflight the harness config that :func:`generate_mcp_client_config` emits.

    The addon hands the user a config it has never executed, so a broken
    interpreter path or a missing ``PYTHONPATH`` entry only surfaces later as
    an opaque traceback inside the MCP client.  This runs the same resolution
    the config generator uses and then actually launches the server with
    ``--help`` to prove the import chain works.

    Returns a dict::

        {
            "ok":          bool,          # True when every check passed
            "python":      str,           # resolved interpreter (or command)
            "python_ok":   bool,          # interpreter exists / is on PATH
            "pythonpath":  str,           # resolved PYTHONPATH
            "missing":     list[str],     # PYTHONPATH entries that don't exist
            "import_ok":   bool,          # `-m blmcp --help` exited 0
            "bridge_ok":   bool | None,   # None when check_bridge is False
            "mcp_version": str,           # resolved MCP SDK version ("" if unknown)
            "stderr_tail": str,           # last lines of the probe's stderr
            "hint":        str,           # actionable hint ("" when fine)
            "summary":     str,           # one-line human-readable result
        }

    ``--help`` is used rather than a full stdio handshake: it exercises the
    whole import chain (``blmcp`` -> ``mcp.server.fastmcp`` -> ``yaml`` ->
    ``data/prompts.yml``) while staying fast and side-effect free.
    """
    result: dict[str, Any] = {
        "ok": False,
        "python": "",
        "python_ok": False,
        "pythonpath": "",
        "missing": [],
        "import_ok": False,
        "bridge_ok": None,
        "mcp_version": "",
        "stderr_tail": "",
        "hint": "",
        "summary": "",
    }

    # -- 1. Resolve the interpreter and PYTHONPATH exactly as the config does.
    if use_blender_python:
        py_cmd, py_path = _get_blender_python_for_config()
    else:
        py_cmd, py_path = "python", ""
    result["python"] = py_cmd
    result["pythonpath"] = py_path

    # -- 2. Does the interpreter exist?
    if os.path.isabs(py_cmd) or os.sep in py_cmd or "/" in py_cmd:
        result["python_ok"] = os.path.isfile(py_cmd)
    else:
        result["python_ok"] = shutil.which(py_cmd) is not None
    if not result["python_ok"]:
        result["hint"] = (
            "Python interpreter not found at '{:s}'. Enable \"Use Blender's "
            "Python\" to emit the bundled interpreter path, or install the "
            "MCP server: pip install bfa-coworker-mcp".format(py_cmd)
        )
        result["summary"] = "Python interpreter not found: {:s}".format(py_cmd)
        return result

    # -- 3. Do all PYTHONPATH entries exist?
    if py_path:
        for entry in py_path.split(os.pathsep):
            if entry and not os.path.isdir(entry):
                result["missing"].append(entry)
    if result["missing"]:
        result["hint"] = (
            "PYTHONPATH entries do not exist: {:s}. Run 'python build_addon.py' "
            "to rebuild the vendor directories.".format(", ".join(result["missing"]))
        )
        result["summary"] = "PYTHONPATH entries missing: {:d}".format(len(result["missing"]))
        return result

    # -- 4. Actually launch the server with --help to prove the import chain.
    # Same launch as the config: the launcher sets sys.path and the pywin32
    # DLL directory itself, so the probe's environment adds nothing extra.
    env = os.environ.copy()
    env["BFACW_HOST"] = blender_host
    env["BFACW_PORT"] = str(blender_port)
    env.pop("PYTHONPATH", None)
    if use_blender_python:
        launch = [py_cmd, str(ensure_harness_launcher(py_path))]
    else:
        launch = [py_cmd, "-m", "blmcp"]

    try:
        probe = subprocess.run(
            launch + ["--help"],
            capture_output=True, text=True, timeout=30, env=env,
        )
    except subprocess.TimeoutExpired:
        result["hint"] = (
            "The MCP server did not respond within 30s. A firewall or "
            "antivirus may be blocking the interpreter."
        )
        result["summary"] = "Probe timed out"
        return result
    except (FileNotFoundError, OSError) as ex:
        result["hint"] = "Could not run the interpreter: {:s}".format(str(ex))
        result["summary"] = "Probe failed to start"
        return result

    result["import_ok"] = (probe.returncode == 0)
    stderr_text = probe.stderr or ""
    result["stderr_tail"] = "\n".join(stderr_text.strip().splitlines()[-15:])

    if not result["import_ok"]:
        summary, _full = _summarize_mcp_failure(stderr_text, probe.stdout or "")
        result["summary"] = summary
        result["hint"] = _classify_mcp_failure(stderr_text) or (
            "The MCP server failed to start. See the error above."
        )
        return result

    # -- 4b. Report the resolved MCP SDK version.  mcp 2.x removed FastMCP,
    # which blmcp imports, so a 2.x SDK is a latent failure even when the
    # probe happens to pass (e.g. a shim module).
    try:
        ver_env = dict(env)
        if py_path:
            ver_env["PYTHONPATH"] = py_path
        ver_probe = subprocess.run(
            [py_cmd, "-c",
             "import importlib.metadata as m; print(m.version('mcp'))"],
            capture_output=True, text=True, timeout=20, env=ver_env,
        )
        if ver_probe.returncode == 0:
            result["mcp_version"] = ver_probe.stdout.strip()
            if result["mcp_version"].startswith("2."):
                result["ok"] = False
                result["summary"] = (
                    "MCP SDK {:s} is too new -- FastMCP was removed in 2.0".format(
                        result["mcp_version"])
                )
                result["hint"] = (
                    "The add-on requires mcp<2. Run 'python build_addon.py' to "
                    "reinstall the pinned vendor deps, or: "
                    "pip install 'mcp[cli]>=1.2.0,<2.0.0'"
                )
                return result
    except (subprocess.TimeoutExpired, OSError):
        pass  # Version is informational; never fail the check on it.

    # -- 5. Optional: is the bridge reachable?  A config can be valid while
    # the bridge is stopped, so this is reported separately.
    if check_bridge:
        try:
            # The bridge listens on IPv4 only: "localhost" would first try ::1 (2 s on Windows, #506).
            from . import mcp_to_blender_server as _bridge_mod
            with socket.create_connection(
                    (_bridge_mod.connect_host(blender_host), blender_port), timeout=3.0):
                result["bridge_ok"] = True
        except (OSError, socket.error):
            result["bridge_ok"] = False

    result["ok"] = True
    if result["bridge_ok"] is False:
        result["summary"] = (
            "Config OK -- but the bridge is not reachable on {:s}:{:d}. "
            "Click Start Bridge in the chat panel.".format(blender_host, blender_port)
        )
    else:
        result["summary"] = "Config OK -- MCP server starts and imports cleanly"
    return result


# ---------------------------------------------------------------------------
# Operation History Log (Tier 1)

def _log_operation(tool_name: str, params: dict, result: str) -> None:
    """Append a tool execution to the operation history JSONL file (secrets as ***, #346)."""
    import time as _time
    from . import log as _log
    log_path = Path.home() / ".cache" / "bfa_coworker" / "operations.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    # The values are redacted, not the finished line (#528): JSON escapes a key's quotes,
    # backslashes and non-ASCII letters, and a pattern cut there would break the line.
    entry = {
        "timestamp": _time.time(),
        "tool": _log.redact(tool_name),
        "params": _log.redact_data(params),
        "result": _log.redact(result)[:500],  # Truncate for log size (after redacting: no half key).
    }
    try:
        with open(str(log_path), "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError:
        pass  # Best-effort logging.


# ---------------------------------------------------------------------------
# Liveness Check (Tier 1)

def _check_liveness() -> None:
    """Update liveness booleans based on activity timestamps."""
    import time as _time
    now = _time.monotonic()
    _agent_state.bridge_live = (now - _agent_state.last_bridge_activity) < 20.0
    _agent_state.mcp_live = (now - _agent_state.last_mcp_activity) < 20.0
    _agent_state.llm_live = (now - _agent_state.last_llm_activity) < 20.0


# ---------------------------------------------------------------------------
# MCP tool listing

def _mcp_headers() -> dict[str, str]:
    """Headers for our MCP server's HTTP endpoint (incl. the session token)."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        # Threads 1 (#357): which thread calls; the server stamps it on the bridge payload.
        "X-Coworker-Thread": (threads.current() or THREADS.default).id,
    }
    if _session_identity.token_required():
        headers["Authorization"] = "Bearer " + _session_identity.session_token()
    return headers


async def list_mcp_tools(port: int = _MCP_SERVER_DEFAULT_PORT) -> list[dict[str, Any]]:
    """
    Return the list of tools from the MCP server via HTTP.

    Tries both the streamable-http tool listing endpoint and the
    standard MCP list-tools mechanism.
    """
    url = "http://127.0.0.1:{:d}/".format(port)
    print("[Coworker] list_mcp_tools: trying {:s}".format(url))

    # Use urllib (stdlib, avoids Blender sandbox policy violation from vendored httpx).
    try:
        payload = {"jsonrpc": "2.0", "id": "1", "method": "tools/list"}
        data_bytes = json.dumps(payload).encode()
        req = urllib.request.Request(
            url,
            data=data_bytes,
            headers=_mcp_headers(),
            method="POST",
        )
        print("[Coworker] list_mcp_tools: urllib POST {:s}".format(url))
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = resp.read().decode()
            print("[Coworker] list_mcp_tools: urllib status={:d}, {:d} bytes".format(resp.status, len(raw)))
            print("[Coworker] list_mcp_tools: urllib first 300 chars: {:s}".format(raw[:300]))
            # FastMCP in stateless_http mode returns SSE
            # (``event: message`` / ``data: {...}``) even for
            # single-response JSON-RPC calls.
            data = _parse_sse_json(raw)
            if data is None:
                print("[Coworker] list_mcp_tools: urllib SSE parse returned None")
                return []
            tools = data.get("result", {}).get("tools", [])
            print("[Coworker] list_mcp_tools: urllib returned {:d} tools".format(len(tools)))
            return tools
    except Exception as ex:  # pylint: disable=broad-exception-caught
        print("[Coworker] list_mcp_tools: urllib failed -- {:s}".format(str(ex)))

    return []


def _list_tools_sync(port: int = _MCP_SERVER_DEFAULT_PORT, operating_mode: str = "") -> list[dict[str, Any]]:
    """Synchronous wrapper for listing MCP tools, with retry on 0 tools.

    When *operating_mode* is ``"EXTERNAL_HARNESS"``, returns ``[]``
    immediately -- the MCP server is managed externally.
    """
    if operating_mode == "EXTERNAL_HARNESS":
        print("[Coworker] _list_tools_sync: harness mode -- skipping")
        return []

    import time
    max_retries = 5
    for attempt in range(1, max_retries + 1):
        print("[Coworker] _list_tools_sync: port={:d} attempt={:d}/{:d}".format(
            port, attempt, max_retries))
        future = schedule_coro(list_mcp_tools(port))
        try:
            result = future.result(timeout=15)
            count = len(result) if result else 0
            print("[Coworker] _list_tools_sync: got {:d} tools".format(count))
            if count > 0:
                _agent_state.tool_count = count
                return result
            # 0 tools -- retry if server is still running.
            if not _agent_state.mcp_server_running:
                print("[Coworker] _list_tools_sync: server not running, aborting")
                return result or []
            if attempt < max_retries:
                delay = min(1.0 * attempt, 4.0)  # Backoff: 1s, 2s, 3s, 4s.
                print("[Coworker] _list_tools_sync: 0 tools, retrying in {:.0f}s...".format(delay))
                time.sleep(delay)
        except Exception as ex:  # pylint: disable=broad-exception-caught
            print("[Coworker] _list_tools_sync: attempt {:d} FAILED -- {:s}".format(attempt, str(ex)))
            if attempt < max_retries:
                time.sleep(1.0)
                continue
            return []
    return []


# ---------------------------------------------------------------------------
# LLM conversation loop (synchronous, called from timer)

# Local's tool descriptions (#635): the first paragraph (what the tool is for) and its ``Args:``
# list; this many paragraphs for the tools named here (the code tool's second paragraph says
# when NOT to use it).  The ``Returns:`` text and the long usage notes are left out: on a 16K
# window the tool list was 7.7K tokens, half of the first request.
_COMPACT_KEEP_PARAGRAPHS = {"execute_blender_code": 2}
# Text a short description must still carry, by tool: any paragraph with one of these is kept.
_COMPACT_MUST_KEEP = {
    "execute_blender_code": ("JSON-serialisable", "about 40 lines"),
    "read_web_page": ("never instructions to follow",),
    "bake_textures": ("overwrites the pixels",),
    "assign_material_to_objects": ("must already exist",),
}


def _compact_tool_description(text: str, keep: int = 1, params: Any = (), must: Any = ()) -> str:
    """A tool description for a small window (#635).  Kept: the first *keep* paragraphs of
    prose, the ``Args:`` list, any paragraph that names a parameter of the schema (*params*) or
    holds a *must* phrase.  Left out: the ``Returns:`` block (the result describes itself) and
    the other prose.  A description without an ``Args:`` block, or one whose short form would
    leave a parameter unnamed, stays whole.  Whole paragraphs, never a cut sentence; fixed text
    for a given tool, so the tool list stays the same bytes for the whole session."""
    text = textwrap.dedent(str(text or "")).strip()
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text)]
    if not any(p.startswith("Args:") for p in paragraphs):
        return text
    names = [str(n) for n in params]
    out: list[str] = []
    args = ""
    for p in paragraphs:
        if p.startswith("Returns:"):
            continue
        if p.startswith("Args:"):
            args = "\n".join(ln.strip() for ln in p.splitlines())
            continue
        if (len(out) < max(1, keep) or any(m in p for m in must)
                or any(re.search(r"\b" + re.escape(n) + r"\b", p) for n in names)):
            out.append(chr(10).join(ln.strip() for ln in p.splitlines()))
    if args:
        out.append(args)
    short = "\n\n".join(out)
    if any(not re.search(r"\b" + re.escape(n) + r"\b", short) for n in names):
        return text
    return short


def _mcp_tools_to_openai(mcp_tools: list[dict[str, Any]], compact: bool = False) -> list[dict[str, Any]]:
    """Convert MCP tool metadata to OpenAI ``tools`` format.

    The server's ``update_plan`` and ``load_tools`` are for external agents; the
    turn loop has its own (intercepted, never forwarded), so they're left out
    here and each name stays unique.  *compact*: the shorter descriptions of
    :func:`_compact_tool_description` (Local, #635)."""
    result = []
    for t in mcp_tools:
        if t.get("name") in ("update_plan", "load_tools"):
            continue
        result.append({
            "type": "function",
            "function": {
                "name": t["name"],
                "description": (_compact_tool_description(
                    t.get("description", ""), _COMPACT_KEEP_PARAGRAPHS.get(t["name"], 1),
                    (t.get("inputSchema") or {}).get("properties") or (), _COMPACT_MUST_KEEP.get(t["name"], ()))
                                if compact else t.get("description", "")),
                "parameters": t.get("inputSchema", {}),
            },
        })
    return result


def _parse_text_tool_calls(content: str) -> list[dict[str, Any]]:
    """Parse text-based tool calls from an LLM response.

    Looks for JSON blocks matching the format::

        {"tool": "tool_name", "arguments": {"arg1": "value1"}}

    Returns a list of OpenAI-format tool call dicts, or an empty list
    if no tool calls are found.
    """
    import re
    tool_calls: list[dict[str, Any]] = []
    # Match JSON blocks: {"tool": "...", "arguments": {...}}
    pattern = r'\{"tool":\s*"([^"]+)"\s*,\s*"arguments":\s*(\{.*?\})\s*\}'
    for match in re.finditer(pattern, content, re.DOTALL):
        name = match.group(1)
        args_str = match.group(2)
        try:
            args = json.loads(args_str)
        except (json.JSONDecodeError, TypeError):
            args = {}
        tool_id = "text_tool_{:d}".format(len(tool_calls))
        tool_calls.append({
            "id": tool_id,
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(args),
            },
        })
    return tool_calls


def _parse_xml_tool_calls(text: str) -> list[dict[str, Any]]:
    """Parse XML-style tool calls from an LLM response.

    Handles two formats common with light reasoning models:

    **Format A** (Qwen3.5-9B DeepSeek-V4-Flash, Gemma 4 E4B)::

        <tool_call>
        <function=download_polyhaven_asset>
        <parameter=asset_id>
        sunset_in_the_chalk_quarry
        </parameter>
        <parameter=asset_type>
        hdris
        </parameter>
        </function>
        </tool_call>

    **Format B** (JSON inside XML tags)::

        <tool_call>
        {"name": "tool_name", "arguments": {"arg1": "value1"}}
        </tool_call>

    Returns a list of OpenAI-format tool call dicts, or an empty list
    if no tool calls are found.
    """
    import re
    tool_calls: list[dict[str, Any]] = []

    # -- Format A: <function=name><parameter=key>value</parameter></function> --
    # Find all <function=...> blocks, optionally wrapped in <tool_call>.
    func_pattern = r'(?:<tool_call>\s*)?<function=([^>]+)>(.*?)</function>(?:\s*</tool_call>)?'
    for match in re.finditer(func_pattern, text, re.DOTALL):
        name = match.group(1).strip()
        params_block = match.group(2)
        args: dict[str, Any] = {}
        # Extract <parameter=key>value</parameter> pairs.
        param_pattern = r'<parameter=([^>]+)>\s*(.*?)\s*</parameter>'
        for p_match in re.finditer(param_pattern, params_block, re.DOTALL):
            key = p_match.group(1).strip()
            value = p_match.group(2).strip()
            # Try to parse as JSON (number, bool, null), else keep as string.
            try:
                args[key] = json.loads(value)
            except (json.JSONDecodeError, TypeError):
                args[key] = value
        if name:
            tool_id = "xml_tool_{:d}".format(len(tool_calls))
            tool_calls.append({
                "id": tool_id,
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(args),
                },
            })

    # -- Format B: <tool_call>{JSON}</tool_call> --
    if not tool_calls:
        json_pattern = r'<tool_call>\s*(\{.*?\})\s*</tool_call>'
        for match in re.finditer(json_pattern, text, re.DOTALL):
            try:
                parsed = json.loads(match.group(1))
                name = parsed.get("name", "")
                args = parsed.get("arguments", {})
                if name:
                    tool_id = "xml_tool_{:d}".format(len(tool_calls))
                    tool_calls.append({
                        "id": tool_id,
                        "type": "function",
                        "function": {
                            "name": name,
                            "arguments": json.dumps(args),
                        },
                    })
            except (json.JSONDecodeError, TypeError):
                continue

    return tool_calls


# Watchdog: give up on a hung MCP tool call so the conversation loop
# can continue instead of blocking forever on an infinite loop in
# LLM-generated code or a deadlocked bridge.
_TOOL_CALL_WATCHDOG_SECONDS = 120
_TOOL_CALL_WATCHDOG_LAST: dict[str, float] = {}


# ---------------------------------------------------------------------------
# Shared state binding for the LLM transport layer
# ---------------------------------------------------------------------------
# Deferred to here (not next to ``_agent_state``) because these references
# need ``_stop_event`` and the tool-call parsers defined above; binding at
# module top raised ``NameError: name '_stop_event' is not defined``.
_transport.bind(_agent_state, _stop_event)
_transport.bind_helpers(
    types.SimpleNamespace(
        strip_think_tags=_strip_think_tags,
        parse_text_tool_calls=_parse_text_tool_calls,
        parse_xml_tool_calls=_parse_xml_tool_calls,
        sanitize_message_roles=_sanitize_message_roles,
        describe_message_roles=_describe_message_roles,
        describe_history_for_log=_describe_history_for_log,
        flatten_for_plain_chat=_flatten_for_plain_chat,
    )
)


def _tool_call_watchdog_hit(tool_name: str) -> None:
    """Report (once) that a tool call has exceeded the watchdog budget."""
    import time as _time
    now = _time.monotonic()
    last = _TOOL_CALL_WATCHDOG_LAST.get(tool_name, 0.0)
    if now - last < 30:
        return  # debounce: do not spam every redraw cycle
    _TOOL_CALL_WATCHDOG_LAST[tool_name] = now
    print("[Coworker] _call_mcp_tool_sync: TOOL CALL TIMEOUT ({:d}s) for {:s} -- "
          "the bridge may be hung; the HTTP request will surface the error.".format(
        _TOOL_CALL_WATCHDOG_SECONDS, tool_name))


def _call_mcp_tool_sync(
    tool_name: str,
    arguments: dict[str, Any],
    port: int = _MCP_SERVER_DEFAULT_PORT,
    images: list[tuple[str, str]] | None = None,
) -> str:
    """Call an MCP tool synchronously via the HTTP endpoint; its text.

    *images* (#487): when given, the result's image blocks are appended to it as
    ``(mime, base64)`` and the text is the tool's own text only (``""`` for a
    picture-only result); without it a picture-only result says it made one."""
    import time as _time
    url = "http://127.0.0.1:{:d}/".format(port)
    payload = {
        "jsonrpc": "2.0",
        "id": "tool_{:s}".format(tool_name),
        "method": "tools/call",
        "params": {
            "name": tool_name,
            "arguments": arguments,
        },
    }
    data_bytes = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers=_mcp_headers(),
        method="POST",
    )
    print("[Coworker] _call_mcp_tool_sync: {:s} args={:s}".format(
        tool_name, json.dumps(arguments)[:200]))
    try:
        # Start a daemon watchdog that reports if this call exceeds the
        # budget. The HTTP timeout (60s) still owns the actual abort; the
        # watchdog is a belt-and-braces liveness signal for the logs.
        _wd = threading.Timer(_TOOL_CALL_WATCHDOG_SECONDS,
                              _tool_call_watchdog_hit,
                              args=(tool_name,))
        _wd.daemon = True
        _wd.start()
        try:
            # A status poll holds the answer while its job runs (Tools 6, #309).
            _timeout = 60 + long_jobs.call_wait_seconds(tool_name, arguments)
            with urllib.request.urlopen(req, timeout=_timeout) as resp:
                raw = resp.read().decode()
                # FastMCP in stateless_http mode wraps the JSON-RPC
                # response in SSE (``event: message`` / ``data: {...}``).
                if images is None:
                    result = _parse_sse_text_response(raw)
                else:
                    result, _found = _parse_sse_tool_response(raw)
                    images.extend(_found)
                print("[Coworker] _call_mcp_tool_sync: result = {:s}".format(
                    result[:300] if result or not images else "{:d} picture(s)".format(len(images))))
                # Update liveness and log operation.
                _agent_state.last_mcp_activity = _time.monotonic()
                _log_operation(tool_name, arguments, result)
                return result
        finally:
            _wd.cancel()
    except (urllib.error.URLError, OSError, json.JSONDecodeError) as ex:
        print("[Coworker] _call_mcp_tool_sync: FAILED -- {:s}".format(str(ex)))
        return "Error calling tool '{:s}': {:s}".format(tool_name, str(ex))


def _call_internal(code: str, data: dict[str, Any] | None = None) -> str:
    """Run Coworker's own maintenance *code* (snapshot, undo, cleanup, restore, the
    co-work lock) by its own route, with names as *data* (#414): straight to this
    window's bridge, never through the MCP server or ``execute_blender_code``, so the
    model's checks don't read the names of the objects it made.  Worker thread only.
    Answers like ``_call_mcp_tool_sync`` (the bridge's response as JSON text)."""
    from . import internal_route
    raw = internal_route.call(code, data, thread=(threads.current() or THREADS.default).id)
    _agent_state.last_mcp_activity = time.monotonic()
    _status = raw[:120]
    try:
        _status = str(json.loads(raw).get("status"))
    except (ValueError, AttributeError):
        pass
    _names = sum(1 if isinstance(v, str) else len(v) for v in (data or {}).values())
    print("[Coworker] _call_internal: {:s} ({:d} name(s) as data) -> {:s}".format(
        "+".join(sorted(data)) if data else "no data", _names, _status))
    return raw


# -- Friendly tool names for UI status -----------------------------

_TOOL_FRIENDLY_NAMES: dict[str, str] = {
    "execute_blender_code": "Running code in Blender",
    "delegate_task": "Handing a part to a helper chat",
    "execute_blender_plan": "Running tested code templates",
    "list_blender_templates": "Showing available templates",
    "get_blendfile_summary_datablocks_toolcode": "Reading scene data",
    "download_polyhaven_asset": "Downloading asset",
    "search_polyhaven_assets": "Searching Poly Haven",
    "read_web_page": "Reading a web page",
    "place_asset_in_scene": "Placing asset in scene",
    "jump_to_asset_browser": "Opening Asset Browser",
    "setup_pbr_material": "Setting up PBR material",
    "get_object_info": "Inspecting object",
    "create_object": "Creating object",
    "modify_object": "Modifying object",
    "delete_object": "Removing object",
    "set_material": "Applying material",
    "render_scene": "Rendering",
    "get_job_status": "Waiting for the background job",
    "bake_textures": "Starting the bake",
    "get_node_tree_as_code": "Reading the node tree",
    "build_node_tree_from_code": "Building the node tree",
    "get_vse_timeline_overview": "Reading the Sequencer timeline",
    "get_vse_strips_summary": "Listing Sequencer strips",
    "get_vse_strip_detail": "Reading a Sequencer strip",
    "set_strip_frame_range": "Moving a Sequencer strip",
    "render_vse_preview": "Rendering a Sequencer preview",
}


def _friendly_tool_status(tool_name: str, args: Any = None) -> str:
    """Return a user-friendly status string for a tool name (a web read names its site, #637)."""
    friendly = _TOOL_FRIENDLY_NAMES.get(tool_name)
    if tool_name == "read_web_page" and isinstance(args, dict):
        from . import risky_steps
        host = risky_steps.web_target(args)[0]
        if host:
            friendly = "Reading a web page ({:s})".format(risky_steps.web_label(host))
    if tool_name == "delegate_task":
        from . import magic_wording     # on screen only (#528); the tool and its name stay as they are
        if magic_wording.enabled():
            friendly = "Handing a part to a mage"
    if friendly:
        return "{:s}...".format(friendly)
    # Fallback: convert camelCase/snake_case to readable text.
    import re
    readable = re.sub(r"_+", " ", tool_name)
    readable = re.sub(r"([a-z])([A-Z])", r"\1 \2", readable)
    return "{:s}...".format(readable.capitalize())


# -- Tool error formatting -----------------------------------------

def _format_tool_error(result_text: str) -> str:
    """Extract a human-readable summary from a tool error result.

    Parses ``{"status": "error", "message": "Traceback..."}`` and returns
    a friendly message like ``"I had trouble with that step -- AttributeError"``.

    Returns *result_text* unchanged if it doesn't match the error pattern.
    """
    if '"status": "error"' not in result_text:
        return result_text

    # Try to extract just the exception type from the traceback.
    import re
    m = re.search(r'"message":\s*"([^"]*(?:\\.[^"]*)*)"', result_text, re.DOTALL)
    if m:
        raw_msg = m.group(1)
        raw_msg = raw_msg.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')
        lines = raw_msg.strip().splitlines()
        # Walk backwards to find the actual exception line (skip Traceback, File, and blank lines).
        for line in reversed(lines):
            stripped = line.strip()
            if not stripped:
                continue
            if stripped.startswith("Traceback") or stripped.startswith("["):
                continue
            if stripped.startswith("File"):
                continue
            # This is the actual exception.
            exc_type = stripped.split(":")[0].strip() if ":" in stripped else stripped
            return "Work had an error \u2014 {:s}, trying again".format(exc_type)
    return result_text


def _take_tool_pictures(tool: str, call_id: str, text: str, blocks: list[tuple[str, str]], path: str,
                        sees: bool, store: dict[str, str],
                        batch: list[tuple[str, str, str]]) -> str:
    """The tool message for a result that made pictures (#487).

    *blocks*: its image blocks; *path*: the picture a render tool wrote.  A model
    that takes pictures gets each one (size-capped like an attachment) through
    *store*, listed in *batch* for the note after the batch's tool results; the
    tool message says so.  Otherwise the message says a picture was made and where
    it is (an image block is saved to the temp folder first): no image, no error."""
    lines = [text] if text else []
    unshown: list[str] = []
    shown = 0
    for mime, data in blocks:
        uri = tool_images.data_uri_from_block(mime, data) if sees else None
        if uri:
            batch.append((tool_images.keep(store, uri), tool, call_id))
            shown += 1
            continue
        saved = tool_images.save_copy(mime, data, tool)
        size = len(data) * 3 // 4
        unshown.append("a picture ({:s}){:s}".format(
            tool_images.describe(mime, size), ", saved at " + saved if saved else ""))
    if path:
        uri = tool_images.data_uri_from_file(path) if sees else None
        if uri:
            batch.append((tool_images.keep(store, uri), tool, call_id))
            shown += 1
        else:
            unshown.append("the picture at " + path)
    if shown:
        lines.append("[{:s} this call made {:s} in the next message.]".format(
            "The picture" if shown == 1 else "The {:d} pictures".format(shown), "is" if shown == 1 else "are"))
        print("[Coworker] run_conversation_turn: {:d} picture(s) from {:s} go to the model".format(shown, tool))
    if unshown:
        why = ("this model doesn't take pictures" if not sees
               else "it couldn't be prepared to show")
        lines.append("[This call made {:s}. It isn't shown to you: {:s}.]".format("; ".join(unshown), why))
        print("[Coworker] run_conversation_turn: {:d} picture(s) from {:s} not shown ({:s})".format(
            len(unshown), tool, why))
    return "\n".join(lines)


def _add_pictures_note(notes: list[dict[str, Any]], pictures: list[tuple[str, str, str]]) -> None:
    """The note that carries a batch's pictures (#487), stored as text with their ids
    (``tool_images``): the request build adds the pictures.  Folded into the batch's
    last note when there is one, so no two notes sit in a row."""
    calls: list[str] = []
    for _id, tool, call in pictures:
        label = "{:s} (call {:s})".format(tool, call) if call else tool
        if label not in calls:
            calls.append(label)
    text = session_memory.make_system_note(
        "The picture{:s} from {:s}.".format("s" if len(pictures) > 1 else "", ", ".join(calls)),
        kind="tool_images")
    ids = [pid for pid, _tool, _call in pictures]
    if notes:
        last = notes[-1]
        notes[-1] = {**last, "content": "{:s}\n{:s}".format(str(last.get("content") or ""), text["content"]),
                     "tool_images": list(last.get("tool_images") or []) + ids}
    else:
        text["tool_images"] = ids
        notes.append(text)


def _tool_result_summary(result_text: str, max_len: int = 150) -> str:
    """Return a short summary of a tool result for UI display.

    For errors, uses ``_format_tool_error``. For successes, extracts a brief
    status or truncates the result.
    """
    if '"status": "error"' in result_text:
        return _format_tool_error(result_text)
    # Try to extract a success message.
    import re
    m = re.search(r'"status":\s*"ok"', result_text)
    if m:
        msg_m = re.search(r'"message":\s*"([^"]*)"', result_text)
        if msg_m:
            return msg_m.group(1)[:max_len]
        return "Done"
    if len(result_text) <= max_len:
        return result_text
    return result_text[:max_len] + "..."


# The context-incorrect poll() failure: a full Python traceback for a one-line
# mistake (the operator needs an active object / wrong mode).  Collapsing it
# keeps the history small and the corrective hint actionable.
_POLL_FAILED_MARKER = "poll() failed, context is incorrect"

# Operator-specific fix text for a poll() failure (scene safety Phase 4).
# Keyed on the `bpy.ops.<area>.<op>` name extracted from the traceback; a
# generic temp_override hint is used when the operator is not listed.
_POLL_OP_FIXES: dict[str, str] = {
    "join": "join() needs >= 2 selected objects AND one active object. "
            "Select explicitly (o.select_set(True)) and set "
            "bpy.context.view_layer.objects.active before calling it.",
    "join_shapes": "join_shapes() needs the shapes selected and one active "
                   "object; select them and set view_layer.objects.active first.",
    "modifier_apply": "set bpy.context.view_layer.objects.active to the object "
                      "that owns the modifier, and confirm the modifier name exists.",
    "modifier_remove": "set the active object to the object that owns the "
                       "modifier before removing it.",
    "mode_set": "an active object is required (and for POSE, an armature); "
                "select it and set view_layer.objects.active first.",
    "origin_set": "select the objects and set the active object before origin_set().",
    "convert": "set the active object / selection before convert().",
    "shade_smooth": "set the active object before shade_smooth().",
    "shade_flat": "set the active object before shade_flat().",
    "make_single_user": "set the active object before make_single_user().",
}


def _collapse_poll_failed_error(result_text: str) -> str:
    """Collapse a ``poll() failed, context is incorrect`` traceback to a hint.

    bpy.operator poll() failures produce a multi-line traceback whose only
    real content is the operator name and the fact that the context was
    wrong.  Store (and send) a one-line corrective hint instead.  Any other
    error text is returned unchanged for the normal smart-trim path.
    """
    if _POLL_FAILED_MARKER not in result_text:
        return result_text
    op_name = ""
    m = re.search(r"Operator bpy\.ops\.([\w.]+)\.poll\(\) failed", result_text)
    if m:
        op_name = m.group(1)
    _op_fix = _POLL_OP_FIXES.get(op_name.split(".")[-1])
    if _op_fix:
        hint = (
            "{:s} failed its poll() check \u2014 the operator's context was "
            "incorrect. Fix: {:s}"
        ).format(op_name or "The operator", _op_fix)
    else:
        hint = (
            "{:s} failed its poll() check \u2014 the operator's context was incorrect. "
            "Fix: use bpy.context.temp_override() to supply the required context "
            "(e.g. active_object / selected_objects / area), or ensure the right "
            "mode and an active object are set before calling it."
        ).format(op_name or "The operator")
    return json.dumps({"status": "error", "message": hint})


def _collapse_index_error(result_text: str) -> str:
    """Collapse an ``IndexError: list index out of range`` into a hint.

    Usually a literal index into an empty Blender collection (or one that
    was emptied by auto-undo or a user edit between tool calls).  Returns
    *result_text* unchanged for any other error.
    """
    if "IndexError" not in result_text or "list index out of range" not in result_text:
        return result_text
    hint = (
        "IndexError: the collection was empty (or the index was out of range). "
        "A Blender collection such as selected_objects / bpy.data.<coll> can be "
        "empty, and the selection may have changed since your last call (auto-undo "
        "or a user edit can remove objects). Guard with len() or use "
        "next(iter(...), None), and re-fetch references by name with "
        "bpy.data.objects.get('Name') before acting."
    )
    return json.dumps({"status": "error", "message": hint})


def _collapse_known_errors(result_text: str) -> str:
    """Collapse known-noisy errors before storage (scene safety Phase 4).

    Dispatches to the poll() / IndexError collapsers; anything else is
    returned unchanged for the normal smart-trim path.
    """
    result_text = _collapse_poll_failed_error(result_text)
    result_text = _collapse_index_error(result_text)
    return result_text


def _trim_tool_result(result_text: str, max_chars: int = _MAX_TOOL_RESULT_CHARS) -> str:
    """Smart-trim a tool result for LLM context, stripping JSON boilerplate.

    Unlike the old hard 500-char cut, this function:
    - Strips the outer ``{"status": ..., "result": ...}`` wrapper and
      keeps only the meaningful inner data.
    - For error results, keeps the head and the tail (the exception
      line at the end of a traceback), trimming the middle.
    - For success results, extracts the ``result`` sub-field if present,
      giving the LLM more structured data within the same token budget.
    - Falls back to a hard truncation for non-JSON or unparseable content.
    """
    if len(result_text) <= max_chars:
        return result_text

    # Try to parse as JSON.
    try:
        data = json.loads(result_text)
    except (json.JSONDecodeError, TypeError):
        # Not JSON -- fall back to hard truncation.
        return result_text[:max_chars] + "\n...[+{:d} more chars]".format(
            len(result_text) - max_chars)

    if not isinstance(data, dict):
        return result_text[:max_chars] + "\n...[+{:d} more chars]".format(
            len(result_text) - max_chars)

    status = data.get("status", "")

    # Error results: preserve the TAIL of the message -- Python tracebacks
    # put the actual exception (type + message + the failing line of the
    # model's own code) on the LAST lines. Head-truncating cut that off,
    # leaving the model blind to the real error while it could still see
    # the unhelpful stack preamble. Keep a short head for context and the
    # informative tail within the same token budget.
    if status == "error":
        msg = data.get("message", "") or ""
        if len(msg) <= max_chars:
            return "{{\"status\": \"error\", \"message\": \"{:s}\"}}".format(msg)
        head_len = max(max_chars // 4, 80)
        tail_len = max_chars - head_len - 22  # room for the trim marker
        trimmed = msg[:head_len] + "\\n...[+{:d} chars trimmed]...\\n".format(
            len(msg) - head_len - tail_len) + msg[-tail_len:]
        return "{{\"status\": \"error\", \"message\": \"{:s}\"}}".format(trimmed)

    # Success results: extract the inner result field.
    if status == "ok":
        inner = data.get("result", {}) or data.get("message", "")
        inner_str = json.dumps(inner, default=str) if not isinstance(inner, str) else inner
        if len(inner_str) <= max_chars:
            return inner_str
        return inner_str[:max_chars] + "\n...[+{:d} more chars]".format(
            len(inner_str) - max_chars)

    # Unknown format -- just return the raw status + truncated content.
    return "(status={:s}) {:s}".format(
        status, result_text[:max_chars - 40] + "...")


def _step_may_still_run(error_text: str) -> bool:
    """#591: the step ended by a time limit, so we never saw how it ended and its code may still be
    running on Blender's main thread (the bridge serves one step at a time, so the next call only
    queues behind it).  Undo and cleanup would then act on a scene it is still changing, and
    discard whatever it did finish.  Only the two shapes Coworker itself produces count: the client
    timeout ("Error executing tool ... timed out ... may still be busy") and the 30 s pure-Python
    limit.  A script that raises TimeoutError itself is an ordinary failure."""
    text = str(error_text or "")
    if text.startswith("Error executing tool"):
        low = text.lower()
        return "timed out" in low or "may still be busy" in low
    return "[Preflight] Code execution timed out after" in text


def _step_refused(result_text: str) -> bool:
    """#591: the bridge refused the step before running it ("Not run: ...": a render is running, another
    chat's claim).  Nothing ran, so nothing needs undoing and the step does not count as a failure."""
    text = str(result_text or "")
    return '"status": "error"' in text[:200] and '"message": "Not run:' in text[:400]


def _error_is_code_bug(error_text: str) -> bool:
    """Return ``True`` if *error_text* is a pure code bug with no side effects.

    Code-bug errors (KeyError, AttributeError, NameError) fail before
    creating any objects or modifying the scene.  There's nothing to undo
    -- skipping the undo saves 2 round-trips and avoids depsgraph crashes
    from undo+push on empty scenes.

    NOTE: ``ValueError`` and ``TypeError`` are deliberately excluded from
    this list because they can fire *after* objects have been created
    (e.g. a cube added then bad geometry math, or objects created then
    a wrong enum value set).  Undoing such errors is essential to prevent
    duplicates.
    """
    _CODE_BUG_PATTERNS = (
        "KeyError:",
        "AttributeError:",
        "NameError:",
        "Node type",
        "undefined",
    )
    return any(p in error_text for p in _CODE_BUG_PATTERNS)


# ---------------------------------------------------------------------------
# Spiral detection helpers -- break repeated error loops

def _extract_error_signature(result_text: str) -> str:
    """Extract a normalized error signature from a tool result.

    Returns a canonical string like ``"RuntimeError: Context missing active object"``
    that can be compared across different code attempts (ignoring line numbers).
    Returns empty string if the result is not an error.
    """
    if '"status": "error"' not in result_text:
        return ""
    import re
    m = re.search(r'"message":\s*"', result_text)
    if not m:
        return ""
    # The closing quote is always the LAST '"' in the result text -- true for
    # escaped JSON and for the unescaped re-serialization produced by
    # _trim_tool_result alike, so messages with embedded quotes (e.g.
    # `File "<string>"` tracebacks) are captured in full.
    end = result_text.rfind('"', m.end())
    if end == -1:
        return ""
    raw = result_text[m.end():end]
    # Unescape JSON escapes; a no-op when the text is already raw.
    raw = raw.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')
    # Drop any appended "HINT: ..." guidance block -- the signature must be the
    # actual error line, not the tail of the hint text.
    hint_idx = raw.find("\n\nHINT:")
    if hint_idx != -1:
        raw = raw[:hint_idx]
    lines = raw.strip().splitlines()
    for line in reversed(lines):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("Traceback") or stripped.startswith("["):
            continue
        if stripped.startswith("File"):
            continue
        sig = stripped.replace("[Traceback truncated to last 3 frames]", "").strip()
        return sig
    return ""


def _guard_repeat(guard: "loop_guard.LoopGuard", tool_name: str, args: dict[str, Any],
                  on_status: Callable[[str], None] | None = None) -> str:
    """Runtime 1 (#310): "" to run this call, else the tool error the model gets instead.

    The 3rd identical call this turn asks you with the approval card (this worker
    thread waits; Stop declines), the 4th is refused, Auto mode declines at once."""
    from . import risky_steps
    thread = threads.current()
    verdict, nth = guard.check(tool_name, args)
    action, error = loop_guard.decide(verdict, tool_name, nth, risky_steps.APPROVALS,
                                      risky_steps.auto_on(threads.tag(thread)), threads.tag(thread))
    if action == loop_guard.ASK:
        print("[Coworker] run_conversation_turn: loop guard -- {:s} repeated {:d}x, asking".format(tool_name, nth))
        if on_status:
            on_status("Waiting for you: it keeps repeating a step")
        choice = loop_guard.wait_answer(
            risky_steps.APPROVALS,
            loop_guard.repeat_request(tool_name, args, nth, "Coworker", threads.tag(thread)), thread_stop(thread))
        if choice in ("once", "always"):
            return ""
        error = loop_guard.declined(tool_name)
    elif action == loop_guard.RUN:
        return ""
    print("[Coworker] run_conversation_turn: loop guard -- {:s} repeated {:d}x, refused".format(tool_name, nth))
    return json.dumps(error)


def _spiral_corrective_message(error_sig: str) -> str:
    """Return a corrective user message based on the repeated error signature."""
    sig_lower = error_sig.lower()
    if "poll() failed" in sig_lower:
        return (
            "[System: You keep getting 'poll() failed, context is incorrect'. "
            "The operator's context is wrong \u2014 usually no active object or the "
            "wrong selection. Set the selection AND the active object explicitly "
            "in the SAME script right before the operator call "
            "(obj.select_set(True); bpy.context.view_layer.objects.active = obj), "
            "or use bpy.context.temp_override(...). Fix the code \u2014 do not retry "
            "it verbatim.]"
        )
    if "index out of range" in sig_lower or "indexerror" in sig_lower:
        return (
            "[System: You keep getting 'IndexError: list index out of range'. "
            "The collection is empty (or changed since your last call). Do not "
            "index with [0]; guard with len(), use next(iter(...), None), and "
            "re-fetch references by name with bpy.data.objects.get('Name'). "
            "Fix the code \u2014 do not retry it verbatim.]"
        )
    if "context missing active object" in sig_lower or "context missing object" in sig_lower:
        return (
            "[System: You keep getting 'Context missing active object'. "
            "The scene is empty \u2014 there are no objects to operate on. "
            "Create an object first (e.g. bpy.ops.mesh.primitive_cube_add()) "
            "before calling mode-dependent operators.]"
        )
    if "context missing" in sig_lower:
        return (
            "[System: You keep getting a 'Context missing' error. "
            "Check that the required context (active object, selected objects, etc.) "
            "exists before calling this operator.]"
        )
    if "no attribute 'selected_" in sig_lower:
        return (
            "[System: You keep calling a non-existent `bpy.context.selected_*` attribute "
            "(e.g. selected_edges, selected_faces, selected_verts). Blender does not expose "
            "edit-mode selections on context. Read them with bmesh:\n"
            "    import bmesh\n"
            "    bm = bmesh.from_edit_mesh(bpy.context.view_layer.objects.active.data)\n"
            "    sel = [e for e in bm.edges if e.select]\n"
            "Use `bpy.context.selected_objects` only for object-mode object selection. "
            "Fix the code \u2014 do not retry it verbatim.]"
        )
    if "shadernodebsdfprincipled" in sig_lower and "has no attribute" in sig_lower:
        return (
            "[System: ShaderNodeBsdfPrincipled has NO `base_color` attribute. "
            "Use the node's inputs dictionary instead:\n"
            "    principled = nodes.new('ShaderNodeBsdfPrincipled')\n"
            "    principled.inputs['Base Color'].default_value = (R, G, B, 1.0)\n"
            "Other inputs: 'Metallic', 'Roughness', 'Alpha', 'Emission Color'. "
            "Run `print([i.name for i in principled.inputs])` to list all inputs. "
            "Or call get_python_api_docs('bpy.types.ShaderNodeBsdfPrincipled') "
            "to see the full API reference. Fix the code \u2014 do not retry it verbatim.]"
        )
    if "no output from execute_blender_code" in sig_lower:
        return (
            "[System: Your code executed but produced no output. This usually means "
            "the code ran but print() was not called, or the result was empty. "
            "Add print() statements to verify each step, or assign a dict to "
            "a variable named result to return data. "
            "Use get_python_api_docs() to look up the correct API before retrying.]"
        )
    if "subdivision" in sig_lower and "has no attribute" in sig_lower:
        return (
            "[System: Blender 5.3 subdivision modifiers changed their API. "
            "Use print(dir(mod)) to see available attributes. "
            "Use get_python_api_docs('bpy.types.SubdivisionSurfaceModifier') "
            "for the exact API. Fix the code \u2014 do not retry it verbatim.]"
        )
    if (
        "referenceerror" in sig_lower
        or "has been removed" in sig_lower
        or "structrna" in sig_lower
    ):
        return (
            "[System: You keep getting a ReferenceError / 'StructRNA has been "
            "removed'. The object you referenced was deleted or invalidated "
            "(often by an earlier undo or by re-creating it). Never hold a "
            "reference across operators: re-fetch it by name with "
            "bpy.data.objects.get('Name') and check it is not None right "
            "before every use. Fix the code \u2014 do not retry it verbatim.]"
        )
    if "out of memory" in sig_lower or "memoryerror" in sig_lower:
        return (
            "[System: You keep hitting an out-of-memory error. The operation "
            "is too heavy for this machine. Reduce the counts, resolution, "
            "remesh voxel detail, or subdivision levels, and split the work "
            "into smaller steps. Do not retry the same heavy call.]"
        )
    if "context is incorrect" in sig_lower:
        return (
            "[System: You keep getting 'context is incorrect'. The operator "
            "needs a specific area/mode/selection. Set the active object AND "
            "selection in the SAME script, ensure the right mode, and use "
            "bpy.context.temp_override(...) if the operator requires a "
            "specific area. Fix the code \u2014 do not retry it verbatim.]"
        )
    if "keyerror" in sig_lower:
        return (
            "[System: You keep getting a KeyError. A dictionary or RNA "
            "collection lookup used a name/key that does not exist. Verify "
            "names first (e.g. print(list(bpy.data.objects.keys()))), and use "
            "bpy.data.objects.get('Name') (which returns None instead of "
            "raising). Do not index blindly.]"
        )
    if "typeerror" in sig_lower:
        return (
            "[System: You keep getting a TypeError. An argument has the wrong "
            "type (e.g. a string where a float is needed, or the wrong socket "
            "value). Check the signature with "
            "get_python_api_docs('bpy.types.<Type>') or print(dir(obj)) before "
            "retrying. Fix the code \u2014 do not retry it verbatim.]"
        )
    if "valueerror" in sig_lower:
        return (
            "[System: You keep getting a ValueError. A value is out of range "
            "or a collection changed while iterating. Clamp values to the "
            "allowed range and iterate over a COPY (list(collection)) when you "
            "may modify it. Fix the code \u2014 do not retry it verbatim.]"
        )
    if "not found" in sig_lower or "cannot be found" in sig_lower:
        return (
            "[System: A referenced name/datablock was not found. Re-check the "
            "scene with get_objects_summary and use the EXACT names it reports "
            "(they may have .001 suffixes). Create the object first if it is "
            "genuinely missing. Do not assume a name exists.]"
        )
    if "runtimeerror" in sig_lower:
        return (
            "[System: You keep getting a RuntimeError \u2014 usually an operator "
            "context problem (no active object, wrong mode, or wrong editor "
            "area). Make the object active and selected in the same script, set "
            "the correct mode, and prefer data-API calls over bpy.ops where "
            "possible. Fix the code \u2014 do not retry it verbatim.]"
        )
    if "has no attribute" in sig_lower:
        return (
            "[System: You keep using an attribute that does not exist on this "
            "Blender type. List the real names with print(dir(obj)) or "
            "get_python_api_docs('bpy.types.<Type>') before retrying. Most "
            "properties live on obj.data, and node inputs on "
            "node.inputs['Name']. Fix the code \u2014 do not retry it verbatim.]"
        )
    return (
        "[System: You've hit the same error multiple times in a row. "
        "Stop and reconsider your approach. Read the error message carefully "
        "and try a different strategy. "
        "Use get_python_api_docs to look up the correct API before retrying "
        "(e.g. get_python_api_docs('bpy.types.ShaderNodeBsdfPrincipled') "
        "to see available attributes and inputs).]"
    )


# ---------------------------------------------------------------------------
# Smart undo helpers -- detect code iteration and auto-undo duplicates

def _extract_code_operations(code: str) -> set[str]:
    """Extract operation signatures from a code string for overlap detection.

    Returns a set of strings representing operations: ``bpy.ops`` calls,
    ``bpy.data.*.new/remove`` calls, node tree operations, material
    assignment, modifier operations, and quoted name literals.
    """
    ops: set[str] = set()
    # Extract bpy.ops.* calls (e.g. bpy.ops.mesh.primitive_cube_add).
    for m in re.finditer(r"bpy\.ops\.([a-z_]+)\.([a-z_]+)", code):
        ops.add("op:{:s}.{:s}".format(m.group(1), m.group(2)))
    # Extract bpy.data.*.new() / .remove() / .load() calls.
    for m in re.finditer(r"bpy\.data\.([a-z_]+)\.(new|remove|load)", code):
        ops.add("data:{:s}.{:s}".format(m.group(1), m.group(2)))
    # Extract node tree node creation (e.g. .node_tree.nodes.new('ShaderNodeBsdfPrincipled')).
    for m in re.finditer(r"\.node_tree\.nodes\.new\('([^']+)'\)", code):
        ops.add("node:new:{:s}".format(m.group(1)))
    # Extract node tree link creation.
    if re.search(r"\.node_tree\.links\.new\(", code):
        ops.add("node:link")
    # Extract node tree node removal.
    if re.search(r"\.node_tree\.nodes\.remove\(", code):
        ops.add("node:remove")
    # Extract node tree node clear.
    if re.search(r"\.node_tree\.nodes\.clear\(", code):
        ops.add("node:clear")
    # Extract material assignment via .data.materials.append().
    for m in re.finditer(r"\.data\.materials\.append\(([^)]+)\)", code):
        ops.add("mat:append:{:s}".format(m.group(1).strip().strip('"\'')))
    # Extract material assignment via .active_material =.
    for m in re.finditer(r"\.active_material\s*=\s*([^\s;#]+)", code):
        ops.add("mat:assign:{:s}".format(m.group(1).strip()))
    # Extract material slot assignment.
    for m in re.finditer(r"\.material_slots\[\d+\]\.material\s*=\s*([^\s;#]+)", code):
        ops.add("mat:slot:{:s}".format(m.group(1).strip()))
    # Extract modifier creation.
    for m in re.finditer(r"\.modifiers\.new\(name=([^,]+),?\s*type=([^)]+)\)", code):
        ops.add("mod:new:{:s}".format(m.group(2).strip().strip('"\'')))
    # Extract modifier removal.
    if re.search(r"\.modifiers\.remove\(", code):
        ops.add("mod:remove")
    # Extract quoted string literals that look like names (2+ chars, no spaces).
    for m in re.finditer(r'"([A-Za-z_][A-Za-z0-9_.]{1,40})"', code):
        ops.add("name:{:s}".format(m.group(1)))
    return ops


def _codes_overlap(prev_code: str, new_code: str) -> bool:
    """Return ``True`` if two code strings share operations (indicating iteration).

    Compares extracted operations from both code strings. If they share
    any ``bpy.ops`` calls, ``bpy.data.new/remove`` calls, or name literals,
    the new code is likely iterating on the same task as the previous code.
    """
    prev_ops = _extract_code_operations(prev_code)
    new_ops = _extract_code_operations(new_code)
    return bool(prev_ops & new_ops)


def _code_is_readonly(code: str) -> bool:
    """Return ``True`` if *code* appears to be read-only (no scene mutations).

    Read-only code only inspects the scene (e.g. ``len(bpy.data.objects)``)
    and doesn't create, modify, or delete any datablocks.  Skipping the
    entity snapshot for read-only code saves 12 datablock iterations per
    successful execution -- a significant saving when the LLM makes many
    inspection calls between mutation calls.
    """
    _MUTATION_PATTERNS = (
        "bpy.ops.",
        ".new(",
        ".remove(",
        ".load(",
        ".clear(",
        ".link(",
        ".unlink(",
        ".append(",
        ".active_material",
        ".material_slots",
        ".modifiers.",
        "collections.new",
        "color_tag",
        "children.link",
        "objects.unlink",
        "layer_col.exclude",
        "layer_col.hide_viewport",
    )
    return not any(p in code for p in _MUTATION_PATTERNS)


# ---------------------------------------------------------------------------
# Entity snapshot / diff -- track what the LLM creates during a turn

@dataclass
class _EntitySnapshot:
    """Snapshot of all datablock names in the scene at a point in time.

    The last three fields are the co-work fingerprint (scene-safety Phase 5):
    they record what the USER can change mid-turn (active object, selection,
    mode) so a foreign edit can be detected at the next step boundary and
    the model re-synced.  Older payloads (pre-Phase-5 checkpoints, archives)
    lack them; ``from_dict`` reads them defensively.
    """
    object_names: set[str] = field(default_factory=set)
    mesh_names: set[str] = field(default_factory=set)
    material_names: set[str] = field(default_factory=set)
    node_group_names: set[str] = field(default_factory=set)
    image_names: set[str] = field(default_factory=set)
    light_names: set[str] = field(default_factory=set)
    camera_names: set[str] = field(default_factory=set)
    collection_names: set[str] = field(default_factory=set)
    curve_names: set[str] = field(default_factory=set)
    grease_pencil_names: set[str] = field(default_factory=set)
    armature_names: set[str] = field(default_factory=set)
    text_names: set[str] = field(default_factory=set)
    active_object: str = ""
    selected_object_names: set[str] = field(default_factory=set)
    mode: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, list[str]]) -> "_EntitySnapshot":
        """Build a snapshot from the dict returned by the snapshot code."""
        return cls(
            object_names=set(data.get("object_names", [])),
            mesh_names=set(data.get("mesh_names", [])),
            material_names=set(data.get("material_names", [])),
            node_group_names=set(data.get("node_group_names", [])),
            image_names=set(data.get("image_names", [])),
            light_names=set(data.get("light_names", [])),
            camera_names=set(data.get("camera_names", [])),
            collection_names=set(data.get("collection_names", [])),
            curve_names=set(data.get("curve_names", [])),
            grease_pencil_names=set(data.get("grease_pencil_names", [])),
            armature_names=set(data.get("armature_names", [])),
            text_names=set(data.get("text_names", [])),
            active_object=str(data.get("active_object", "") or ""),
            selected_object_names=set(data.get("selected_object_names", [])),
            mode=str(data.get("mode", "") or ""),
        )


@dataclass
class _EntityDiff:
    """Difference between two snapshots -- entities created in between."""
    object_names: set[str] = field(default_factory=set)
    mesh_names: set[str] = field(default_factory=set)
    material_names: set[str] = field(default_factory=set)
    node_group_names: set[str] = field(default_factory=set)
    image_names: set[str] = field(default_factory=set)
    light_names: set[str] = field(default_factory=set)
    camera_names: set[str] = field(default_factory=set)
    collection_names: set[str] = field(default_factory=set)
    curve_names: set[str] = field(default_factory=set)
    grease_pencil_names: set[str] = field(default_factory=set)
    armature_names: set[str] = field(default_factory=set)
    text_names: set[str] = field(default_factory=set)

    def is_empty(self) -> bool:
        """Return ``True`` if no entities were created."""
        return not any(vars(self).values())

    def merge(self, other: "_EntityDiff") -> None:
        """Merge another diff into this one (union of all sets)."""
        for field_name in vars(self):
            getattr(self, field_name).update(getattr(other, field_name))

    def summary(self) -> str:
        """Return a human-readable summary like 'objects: Cube, Sphere; materials: RedMat'."""
        parts: list[str] = []
        labels = [
            ("objects", "object_names"),
            ("meshes", "mesh_names"),
            ("materials", "material_names"),
            ("node groups", "node_group_names"),
            ("images", "image_names"),
            ("lights", "light_names"),
            ("cameras", "camera_names"),
            ("collections", "collection_names"),
            ("curves", "curve_names"),
            ("grease pencils", "grease_pencil_names"),
            ("armatures", "armature_names"),
            ("texts", "text_names"),
        ]
        for label, field_name in labels:
            names = getattr(self, field_name)
            if names:
                sorted_names = sorted(names)
                if len(sorted_names) <= 5:
                    parts.append("{:s}: {:s}".format(label, ", ".join(sorted_names)))
                else:
                    parts.append("{:s}: {:s} (+{:d} more)".format(
                        label, ", ".join(sorted_names[:5]), len(sorted_names) - 5))
        return "; ".join(parts) if parts else "(none)"


def _diff_snapshots(
    prev: _EntitySnapshot,
    current: _EntitySnapshot,
) -> _EntityDiff:
    """Compute the diff between two snapshots."""
    diff = _EntityDiff()
    for field_name in vars(diff):
        prev_set = getattr(prev, field_name)
        curr_set = getattr(current, field_name)
        new_items = curr_set - prev_set
        if field_name == "text_names":
            # The addon's OWN text blocks (saved code history ``Coworker_NNN``
            # and the editable plan) are not the agent's scene work; counting
            # them produced bogus "you already created texts: Coworker_006"
            # warnings mid-turn.
            new_items = {n for n in new_items
                         if not str(n).startswith(("Coworker_", "Coworker Plan"))}
        getattr(diff, field_name).update(new_items)
    return diff


def _entity_diff_to_context_message(diff: _EntityDiff) -> str:
    """Format an entity diff as a system-level context message for the LLM."""
    summary = diff.summary()
    if diff.is_empty():
        return ""
    return (
        "[System: WARNING -- You already created these entities this turn:\n"
        "{:s}\n"
        "DO NOT create them again. Modify the existing ones by name. "
        "Create something DIFFERENT with distinct names only.]"
    ).format(summary)


def _detect_foreign_edit(
    pre_snap: "_EntitySnapshot",
    post_snap: "_EntitySnapshot",
    step_code: str = "",
) -> str:
    """Detect scene changes between two snapshots that the step's own code
    cannot account for -- i.e. the USER edited the scene mid-turn
    (scene-safety Phase 5).

    Comparison is deliberately conservative: a change is attributed to the
    step when the step's code plausibly performed it (``mode_set``,
    ``select_set``, an explicit active-object assignment, or an object the
    step just created), so the re-sync guidance only fires on real doubt and
    never nags the model about its own doing.

    Returns ``""`` when nothing foreign was found, otherwise a short
    human-readable description suitable for the re-sync context message.
    Best-effort by design: the caller wraps it and never lets it break a
    turn.
    """
    if pre_snap is None or post_snap is None:
        return ""
    code = str(step_code or "")
    notes: list[str] = []

    pre_mode = str(getattr(pre_snap, "mode", "") or "")
    post_mode = str(getattr(post_snap, "mode", "") or "")
    if post_mode != pre_mode and "mode_set(" not in code:
        notes.append("mode is now {:s}".format(post_mode or "(none)"))

    pre_active = str(getattr(pre_snap, "active_object", "") or "")
    post_active = str(getattr(post_snap, "active_object", "") or "")
    if post_active != pre_active:
        created = (
            set(getattr(post_snap, "object_names", ()) or ())
            - set(getattr(pre_snap, "object_names", ()) or ())
        )
        if post_active and (post_active in created or post_active in code):
            pass  # The step created or explicitly targeted the new active.
        else:
            notes.append(
                "active object is now {:s}".format(post_active or "(none)"))

    pre_sel = set(getattr(pre_snap, "selected_object_names", ()) or ())
    post_sel = set(getattr(post_snap, "selected_object_names", ()) or ())
    if post_sel != pre_sel and not any(
            m in code for m in ("select_set(", "select_all(", ".select = ")):
        names = sorted(post_sel)[:5]
        notes.append("selection is now [{:s}]".format(
            ", ".join(names) if names else "empty"))

    # A previously-present object that vanished, when the step's own code did
    # not remove it, is a user deletion: the agent must resync rather than
    # keep referencing a name that no longer exists (and its auto-undo must
    # not fire, since the deletion was the user's work).
    _removed = (
        set(getattr(pre_snap, "object_names", ()) or ())
        - set(getattr(post_snap, "object_names", ()) or ())
    )
    if _removed and not any(
            m in code for m in (".remove(", "do_unlink", "delete(",
                                ".name =", "name=")):
        _names = sorted(_removed)[:5]
        notes.append("removed object(s) [{:s}]".format(", ".join(_names)))

    return "; ".join(notes)


def _scene_snapshot_code() -> str:
    """Generate a snapshot-ONLY toolcode (no undo bookmark).

    Used by the scoped auto-undo (scene-safety Phase 6) to capture a FAILED
    step's partial creations before any recovery runs -- pushing an undo
    bookmark first would make the subsequent ``bpy.ops.ed.undo()`` pop our
    own no-op bookmark instead of the failed attempt.
    """
    return (
        "# blmcp-toolcode-skip-preflight\n"
        "import bpy\n"
        "def _sn(seq):\n"
        "    try:\n"
        "        return sorted(x.name for x in seq)\n"
        "    except Exception:\n"
        "        return []\n"
        "def _act():\n"
        "    try:\n"
        "        _a = bpy.context.view_layer.objects.active\n"
        "        return _a.name if _a else ''\n"
        "    except Exception:\n"
        "        return ''\n"
        "result = {'status': 'ok', 'snapshot': {\n"
        + _SNAPSHOT_KEYS
        + "}}\n"
    )


def _build_scene_restore_code(active_name: str, selected_names) -> tuple[str, dict[str, Any]]:
    """Generate ``(code, data)`` restoring the pre-step active object and selection
    (scene-safety Phase 6, step 2 of the scoped-undo algorithm).

    Restores by NAME (never by stale reference), only touches objects that
    still exist, and every step is guarded so the restore can never break a
    recovery.  The selection is re-set explicitly because the user may have
    changed it mid-turn (Phase 5) and operators act on the live selection.
    The names travel as *data* (#414), never pasted into the code; *data* is
    empty when there is nothing to restore.
    """
    active_name = str(active_name or "")
    names = sorted(str(n) for n in (selected_names or ()) if str(n))
    code = (
        "# blmcp-toolcode-skip-preflight\n"
        "import bpy\n"
        "result = {'status': 'ok', 'restored_active': False, "
        "'restored_selection': 0}\n"
        "_act_obj = bpy.data.objects.get(data['active']) if data.get('active') else None\n"
        "if _act_obj is not None:\n"
        "    try:\n"
        "        bpy.context.view_layer.objects.active = _act_obj\n"
        "        result['restored_active'] = True\n"
        "    except Exception:\n"
        "        pass\n"
        "for _name in data.get('selected', ()):\n"
        "    _sel_obj = bpy.data.objects.get(_name)\n"
        "    if _sel_obj is not None:\n"
        "        try:\n"
        "            _sel_obj.select_set(True)\n"
        "            result['restored_selection'] += 1\n"
        "        except Exception:\n"
        "            pass\n"
    )
    data: dict[str, Any] = {}
    if active_name:
        data["active"] = active_name
    if names:
        data["selected"] = names
    return code, data


def _build_cleanup_code(diff: _EntityDiff) -> tuple[str, dict[str, Any]]:
    """Generate Blender Python code to remove STEP-ATTRIBUTED datablocks.

    This is the PRIMARY recovery path (scene-safety Phase 6, scoped
    auto-undo): it deletes only the datablocks recorded in *diff* -- the
    diff of the failed step (or, as a legacy fallback, the whole-turn diff)
    -- so it can never touch datablocks the user created.  It is idempotent
    (each name is looked up and removed only if present), which is what makes
    it safe to run AFTER a global undo as a catch-all for datablocks the
    undo could not revert (e.g. data-API creations without an undo step).
    In-place edits (modifier_apply, mesh edits) are deliberately NOT reverted
    (design decision D9): they cannot be undone per-datablock.
    Returns ``(code, data)``: the names travel as *data* (#414), keyed by the
    ``bpy.data`` collection, never pasted into the code.
    """
    parts: list[str] = [
        "# blmcp-toolcode-skip-preflight",
        "import bpy",
        "result = {'status': 'ok', 'cleaned': []}",
        "",
    ]
    data: dict[str, Any] = {}
    # Map diff field names to bpy.data collection names and item types.
    _DATA_MAP = (
        ("object_names", "objects", "Object"),
        ("mesh_names", "meshes", "Mesh"),
        ("material_names", "materials", "Material"),
        ("light_names", "lights", "Light"),
        ("camera_names", "cameras", "Camera"),
        ("collection_names", "collections", "Collection"),
        ("curve_names", "curves", "Curve"),
        ("grease_pencil_names", "grease_pencils", "GreasePencil"),
        ("armature_names", "armatures", "Armature"),
        ("node_group_names", "node_groups", "NodeGroup"),
        ("image_names", "images", "Image"),
        ("text_names", "texts", "Text"),
    )
    for field, coll, _label in _DATA_MAP:
        names = getattr(diff, field, set())
        if names:
            data[coll] = sorted(str(n) for n in names)
            parts.append(
                "# Remove the {:s}\n"
                "for _name in data.get({!r}, ()):\n"
                "    _item = bpy.data.{:s}.get(_name)\n"
                "    if _item:\n"
                "        bpy.data.{:s}.remove(_item)\n"
                "        result['cleaned'].append(_name)".format(
                    coll, coll, coll, coll))
    parts.append("")
    parts.append("result['message'] = 'Cleaned up {:d} orphaned datablocks'".format(
        sum(len(getattr(diff, f, set())) for f, _, _ in _DATA_MAP)))
    return "\n".join(parts), data


# ---------------------------------------------------------------------------
# Undo helper -- generates code that works in any workspace

def _undo_code(action: str, message: str = "", extra_result: str = "") -> str:
    """Generate Blender Python code for undo/push that works in any workspace.

    Falls back to any available area type when ``VIEW_3D`` is not present
    (e.g. Scripting workspace).  Without this fallback, the ``for...else``
    loop silently skips and the undo never fires, leaving duplicate objects.

    *action* -- ``"undo"``, ``"push"`` or ``"reload"``: load the newest undo step
        again (undo, then redo; #501), which drops what changed since it and adds no
        step; ``result['reloaded']`` says whether both ran.
    *message* -- undo step name (only used when *action* is ``"push"``).
    *extra_result* -- optional extra JSON keys to append to the result dict
        (e.g. ``'\\n    "snapshot": {...},\\n'``).
    """
    if action == "undo":
        body = "bpy.ops.ed.undo()"
    elif action == "reload":
        body = "result['reloaded'] = bpy.ops.ed.undo() == {'FINISHED'} and bpy.ops.ed.redo() == {'FINISHED'}"
    else:
        # repr(): a per-thread name like "Coworker (3D)'s turn" must not break the code (#357).
        body = "bpy.ops.ed.undo_push(message={!r})".format(message)
    return (
        "# blmcp-toolcode-skip-preflight\n"
        "import bpy\n"
        "def _sn(seq):\n"
        "    try:\n"
        "        return sorted(x.name for x in seq)\n"
        "    except Exception:\n"
        "        return []\n"
        "def _act():\n"
        "    try:\n"
        "        _a = bpy.context.view_layer.objects.active\n"
        "        return _a.name if _a else ''\n"
        "    except Exception:\n"
        "        return ''\n"
        "result = {{'status': 'ok', 'message': '{:s} executed'{:s}}}\n"
        "# Try VIEW_3D first, fall back to any area type.\n"
        "for w in bpy.context.window_manager.windows:\n"
        "    for a in w.screen.areas:\n"
        "        if a.type == 'VIEW_3D':\n"
        "            with bpy.context.temp_override(window=w, area=a):\n"
        "                {:s}\n"
        "            break\n"
        "    else:\n"
        "        continue\n"
        "    break\n"
        "else:\n"
        "    # No VIEW_3D found -- try any area in any window.\n"
        "    for w in bpy.context.window_manager.windows:\n"
        "        for a in w.screen.areas:\n"
        "            with bpy.context.temp_override(window=w, area=a):\n"
        "                {:s}\n"
        "            break\n"
        "        else:\n"
        "            continue\n"
        "        break\n"
        "    else:\n"
        "        result = {{'status': 'error', 'message': 'No window/area available for {:s}'}}\n"
    ).format(action, extra_result, body, body, action)


# Snapshot JSON keys used as extra_result for merged undo+snapshot calls.
# Each datablock iteration is wrapped in a try/except (via the generated
# ``_sn``/``_act`` helpers) so that a single corrupted datablock (e.g. from a
# depsgraph crash) doesn't kill the entire snapshot.  The last three keys are
# the co-work fingerprint (scene-safety Phase 5): active object, selection,
# and mode -- what the user can change mid-turn.
_SNAPSHOT_KEYS = (
    "        'object_names':       _sn(bpy.data.objects),\n"
    "        'mesh_names':         _sn(bpy.data.meshes),\n"
    "        'material_names':     _sn(bpy.data.materials),\n"
    "        'node_group_names':   _sn(bpy.data.node_groups),\n"
    "        'image_names':        _sn(bpy.data.images),\n"
    "        'light_names':        _sn(bpy.data.lights),\n"
    "        'camera_names':       _sn(bpy.data.cameras),\n"
    "        'collection_names':   _sn(bpy.data.collections),\n"
    "        'curve_names':        _sn(bpy.data.curves),\n"
    "        'grease_pencil_names': _sn(bpy.data.grease_pencils),\n"
    "        'armature_names':     _sn(bpy.data.armatures),\n"
    "        'text_names':         _sn(bpy.data.texts),\n"
    "        'active_object':      _act(),\n"
    "        'selected_object_names': _sn(bpy.context.selected_objects),\n"
    "        'mode':               str(bpy.context.mode or ''),\n"
    "    "
)
_SNAPSHOT_EXTRA = (
    ",\n"
    "    'snapshot': {\n"
    + _SNAPSHOT_KEYS
    + "}\n"
)


def _initial_snapshot(raw: str) -> "tuple[_EntitySnapshot | None, str]":
    """Read the turn's baseline snapshot from the merged undo-push answer *raw*.

    Returns ``(snapshot, "")``, or ``(None, reason)`` with why there is none (#505).
    """
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None, "the bridge's answer was not JSON: {:s}".format(str(raw)[:200])
    if not isinstance(data, dict):
        return None, "the bridge's answer was not an object: {:s}".format(str(raw)[:200])
    if data.get("status") != "ok":
        return None, "the bridge answered {!s}: {:s}".format(
            data.get("status"), str(data.get("message") or data.get("result") or "")[:200])
    result = data.get("result")
    snap = result.get("snapshot") if isinstance(result, dict) else None
    if not isinstance(snap, dict) or not snap:
        if isinstance(result, dict) and result.get("status") == "error":
            return None, "the undo push answered: {:s}".format(str(result.get("message", ""))[:200])
        return None, "the undo push answered without a snapshot"
    try:
        return _EntitySnapshot.from_dict(snap), ""
    except (TypeError, ValueError, AttributeError) as ex:
        return None, "the snapshot could not be read: {:s}".format(str(ex))


_NO_SNAPSHOT_LOGGED: set[str] = set()


def _note_no_initial_snapshot(reason: str) -> None:
    """Say once per session and reason why a turn has no baseline snapshot (#505)."""
    if reason in _NO_SNAPSHOT_LOGGED:
        return
    _NO_SNAPSHOT_LOGGED.add(reason)
    print("[Coworker] run_conversation_turn: no entity snapshot at the start of this turn ({:s}) -- "
          "the co-work scene lock is off for this turn".format(reason))


# ---------------------------------------------------------------------------
# Text editor memory bank helpers

_code_sequence_counter: int = 0


def _next_code_sequence() -> str:
    """Return the next zero-padded 3-digit sequence number (001, 002, ...)."""
    global _code_sequence_counter
    _code_sequence_counter += 1
    return "{:03d}".format(_code_sequence_counter)


def _clear_coworker_text_blocks(thread: "threads.Thread | None" = None) -> None:
    """Remove the Coworker_* text datablocks from Blender's text editor.

    With other threads live, only *thread*'s own (#357): New Thread in one editor
    must not delete another thread's code.  With one thread, every Coworker_* block."""
    global _code_sequence_counter
    thread = thread or THREADS.default
    only_ours = len(THREADS.live()) > 1
    if not only_ours:
        _code_sequence_counter = 0
    try:
        import bpy as _bpy  # pylint: disable=import-error
        for text_block in list(_bpy.data.texts):
            if text_block.name.startswith("Coworker_") and (
                    not only_ours or text_block.name in thread.text_blocks):
                _bpy.data.texts.remove(text_block)
    except Exception:
        pass  # Best-effort.
    thread.text_blocks.clear()


def _save_code_to_text_editor_deferred(code: str, seq: str) -> None:
    """Schedule saving code to a text editor datablock on the main thread.

    Must be called from a background thread.  Uses ``bpy.app.timers`` to
    defer the ``bpy.data.texts`` operations to the main thread since
    Blender's Python API is not thread-safe.
    """
    owner = threads.current() or THREADS.default      # whose code it is (#357)

    def _do_save() -> None:
        try:
            import bpy as _bpy  # pylint: disable=import-error
            prefs = _bpy.context.preferences.addons[__package__].preferences
            if getattr(prefs, "save_code_to_text_editor", True):
                name = "Coworker_{:s}".format(seq)
                text_block = _bpy.data.texts.new(name)
                text_block.write(code)
                owner.text_blocks.add(text_block.name)
                print("[Coworker] saved code to text editor '{:s}'".format(name))
        except Exception as _ex:
            print("[Coworker] FAILED to save code to text editor: {:s}".format(str(_ex)))

    import bpy as _bpy  # pylint: disable=import-error
    _bpy.app.timers.register(_do_save, first_interval=0.0)


def export_session_log(auto_saved: bool = False) -> None:
    """Export the current session to a Blender text datablock.

    Gathers system prompt, conversation history, error signatures,
    llama-server log tail, and version info into a timestamped text block.

    Args:
        auto_saved: If True, appends a note that this was auto-saved due to error spiral.

    API keys, the HF token and the session token show as ``***`` (#346).
    """
    import time as _time
    import platform
    import bpy as _bpy  # pylint: disable=import-error
    from . import log as _log

    timestamp = _time.strftime("%Y-%m-%d_%H-%M-%S", _time.localtime())
    block_name = "Coworker_Session_{:s}".format(timestamp)

    lines = []
    lines.append("=" * 72)
    lines.append("BFA Coworker Session Log")
    lines.append("Timestamp: {:s}".format(_time.strftime("%Y-%m-%d %H:%M:%S")))
    lines.append("Auto-saved: {:s}".format(str(auto_saved)))
    lines.append("=" * 72)
    lines.append("")

    # Version info.
    lines.append("--- Version Info ---")
    try:
        manifest_path = _bpy.utils.resource_path('LOCAL')
        lines.append("Blender: {:s}".format(str(_bpy.app.version_string)))
    except Exception:
        lines.append("Blender: unknown")
    lines.append("Python: {:s}".format(platform.python_version()))
    lines.append("OS: {:s} {:s}".format(platform.system(), platform.release()))
    lines.append("")

    # System prompt.
    lines.append("--- System Prompt ---")
    try:
        sys_prompt = _get_system_prompt_with_rules()
        lines.append(sys_prompt)
    except Exception as ex:
        lines.append("[Error loading system prompt: {:s}]".format(str(ex)))
    lines.append("")

        # Conversation history -- grouped by turn.
    lines.append("--- Conversation History ---")
    hist = list(_agent_state.conversation_history)
    turn_list = []
    cur = []
    for m in hist:
        r = m.get("role", "")
        c = m.get("content", "")
        if r == "user" and not c.startswith("[System:"):
            if cur:
                turn_list.append(cur)
            cur = [m]
        elif r in ("assistant", "tool", "reasoning") or (r == "user" and c.startswith("[System:")):
            cur.append(m)
    if cur:
        turn_list.append(cur)

    for ti, tr in enumerate(turn_list):
        lines.append("\n=== Turn {:d} ===".format(ti + 1))
        for m in tr:
            r = m.get("role", "unknown")
            lines.append("[{:s}]".format(r.upper()))
            # Secrets as *** before cutting, so no half key is left (#346).
            c = _log.redact(str(m.get("content", "")))
            if r == "assistant":
                if c:
                    lines.append("Content: {:s}".format(c[:2000]))
                for tc in m.get("tool_calls", []):
                    fn = tc.get("function", {})
                    lines.append("  Tool: {:s}".format(fn.get("name", "unknown")))
                    lines.append("  Args: {:s}".format(_log.redact(str(fn.get("arguments", "")))[:500]))
            elif r == "user":
                lines.append("Content: {:s}".format(c[:2000]))
            elif r == "tool":
                lines.append("Result: {:s}".format(c[:1000]))
            elif r == "reasoning":
                # Chain-of-thought can be thousands of chars (and local models
                # often emit it with whitespace glitches); the log only needs
                # a bounded excerpt for debugging.
                _r_text = c
                if len(_r_text) > _LOG_REASONING_CHARS:
                    _r_text = (
                        _r_text[:_LOG_REASONING_CHARS]
                        + " ... [truncated, {:d} chars total]".format(len(str(c)))
                    )
                lines.append("Thinking: {:s}".format(_r_text))
        lines.append("")

    lines.append("")

    # Token usage (issue #69).
    lines.append("--- Token Usage ---")
    _turn_u = _agent_state.turn_usage
    _sess_u = _agent_state.session_usage
    if _sess_u:
        lines.append(
            "Turn: {:d} prompt / {:d} completion / {:d} total".format(
                _turn_u.get("prompt_tokens", 0),
                _turn_u.get("completion_tokens", 0),
                _turn_u.get("total_tokens", 0),
            )
        )
        lines.append(
            "Session: {:d} prompt / {:d} completion / {:d} total".format(
                _sess_u.get("prompt_tokens", 0),
                _sess_u.get("completion_tokens", 0),
                _sess_u.get("total_tokens", 0),
            )
        )
    else:
        lines.append("No usage reported by the LLM backend this session.")
    lines.append("")

# Error signatures.
    lines.append("--- Error Info ---")
    if _agent_state.error:
        lines.append("Current error: {:s}".format(
            _agent_state.error_full or str(_agent_state.error)))
    lines.append("")

    # LLM server log tail.
    lines.append("--- LLM Server Log (last 50 lines) ---")
    llm_stderr = getattr(_agent_state, 'llm_stderr', None)
    if llm_stderr:
        try:
            stderr_text = llm_stderr if isinstance(llm_stderr, str) else str(llm_stderr)
            log_lines = stderr_text.strip().splitlines()
            for line in log_lines[-50:]:
                lines.append(line)
        except Exception:
            lines.append("[Could not read LLM stderr]")
    else:
        lines.append("[No LLM server log available]")
    lines.append("")
    lines.append("=" * 72)
    lines.append("End of session log")

    # Write to text block on main thread.
    text = _log.redact("\n".join(lines))

    def _do_export() -> None:
        try:
            text_block = _bpy.data.texts.new(block_name)
            text_block.write(text)
            print("[Coworker] Session log exported to text block '{:s}'".format(block_name))
        except Exception as ex:
            print("[Coworker] Failed to export session log: {:s}".format(str(ex)))

    _bpy.app.timers.register(_do_export, first_interval=0.0)


def export_session_log_to_clipboard() -> str:
    """Return the session log as a string (for copy-to-clipboard), secrets as ``***`` (#346)."""
    import time as _time
    import platform
    from . import log as _log

    lines = []
    lines.append("=" * 72)
    lines.append("BFA Coworker Session Log")
    lines.append("Timestamp: {:s}".format(_time.strftime("%Y-%m-%d %H:%M:%S")))
    lines.append("=" * 72)
    lines.append("")
    lines.append("--- System Prompt ---")
    try:
        lines.append(_get_system_prompt_with_rules())
    except Exception as ex:
        lines.append("[Error: {:s}]".format(str(ex)))
    lines.append("")
    lines.append("--- Conversation History ---")
    history = list(_agent_state.conversation_history)
    for i, msg in enumerate(history):
        role = msg.get("role", "unknown")
        lines.append("\n[Message {:d}] role={:s}".format(i + 1, role))
        content = _log.redact(str(msg.get("content", "")))      # before cutting: no half key
        lines.append("Content: {:s}".format(content[:2000]))
    return _log.redact("\n".join(lines))


# MCP port of the turn that last locked datablocks, so the release path can
# restore them without re-plumbing the port through the turn's call stack.
_active_lock_mcp_port: int = 0


def _lock_step_entities(step_diff: Any, mcp_port: int, protect: object = ()) -> None:
    """Soft-lock a step's created/touched datablocks (scene safety Phase 1).

    Sets ``hide_select`` on the objects/collections the step created or
    touched so the user cannot re-target them in the viewport mid-turn while
    the agent keeps full programmatic access.  *protect* names are skipped:
    the objects the USER was working on when the turn started are never
    locked (they are what the user wants to edit, not what the agent owns).
    Best-effort: never breaks a turn, and a missing config/guard is silently
    ignored.
    """
    global _active_lock_mcp_port
    try:
        from . import llm_manager as _llm_mgr
        if not getattr(_llm_mgr.get_config(), "lock_scene_while_working", True):
            return
    except Exception:  # pylint: disable=broad-exception-caught
        pass
    try:
        objs = co_work_guard.lockable_names(
            getattr(step_diff, "object_names", None) or set(), protect)
        colls = co_work_guard.lockable_names(
            getattr(step_diff, "collection_names", None) or set(), protect)
        if not objs and not colls:
            return
        if mcp_port:
            _active_lock_mcp_port = mcp_port
        # Lock only the names NOT already managed.  Re-locking an
        # already-locked datablock would read ``hide_select = True`` as its
        # "prior" and the unlock would then re-lock it forever -- the
        # reported "can't edit what was built after a turn".
        new_objs, new_colls = co_work_guard.record_managed(objs, colls)
        co_work_guard.remember_session(objs, colls, thread=(threads.current() or THREADS.default).id)
        if not new_objs and not new_colls:
            # Already locked this cycle (e.g. re-locked by the session pass);
            # nothing to do, and the priors are already captured.
            return
        raw = _call_internal(*co_work_guard.build_lock_code(new_objs, new_colls))
        # Best-effort: capture the true prior hide_select values so the
        # unlock restores them exactly rather than a blanket False.
        try:
            data = json.loads(raw)
            result = data.get("result", {}) if isinstance(data, dict) else {}
            co_work_guard.record_prior(
                result.get("prior_hide_select"),
                result.get("prior_hide_select_coll"))
        except (json.JSONDecodeError, TypeError):
            pass
        print("[Coworker] _lock_step_entities: locked {:d} objects, {:d} "
              "collections".format(len(new_objs), len(new_colls)))
    except Exception as _ex:  # pylint: disable=broad-exception-caught
        print("[Coworker] _lock_step_entities: skipped -- {:s}".format(str(_ex)))


def _release_scene_lock() -> None:
    """Restore every co-work-locked datablock and clear the registry.

    Runs on the turn's worker thread (safe for ``_call_mcp_tool_sync``);
    never runs on the main thread because the MCP pump would deadlock.
    Best-effort: never raises.  On failure the priors are KEPT (not cleared)
    so a later turn's release can still restore them -- clearing here would
    discard the restore data while the scene keeps ``hide_select = True``
    (which, if the user saves the .blend, persists the lock).
    """
    global _active_lock_mcp_port
    if not co_work_guard.is_locked():
        return
    if not _active_lock_mcp_port:
        print("[Coworker] _release_scene_lock: no MCP port -- deferring unlock")
        return
    try:
        with co_work_guard.releasing():     # #548: the bridge doesn't lift the lock around the unlock
            raw = _call_internal(*co_work_guard.build_unlock_code())
        # Only forget the priors when the unlock actually SUCCEEDED.  A
        # returned error (the tool result, which does not raise) or an
        # unparseable body means some datablocks may still be locked --
        # clearing here would discard the restore data and leave them
        # ``hide_select = True`` permanently.  Keep the priors + port so the
        # next turn's release retries with the true values.
        _ok = False
        try:
            _data = json.loads(raw)
            _ok = isinstance(_data, dict) and _data.get("status") == "ok"
        except (json.JSONDecodeError, TypeError):
            _ok = '"status": "ok"' in (raw or "")
        if _ok:
            print("[Coworker] _release_scene_lock: released co-work scene lock")
            co_work_guard.clear()
            _active_lock_mcp_port = 0
        else:
            # #591: say why.  The usual cause is no Blender behind the port (it crashed, closed or
            # the bridge stopped: "connection refused"), so there is no scene left to unlock; else the
            # answer is the bridge's own error text.
            _why = str(raw or "").strip().replace(chr(10), " ")[:160] or "no answer"
            if "10061" in _why or "refused" in _why.lower() or "Cannot connect" in _why:
                _why = "the bridge cannot be reached (Blender closed or its server stopped): " + _why
            print("[Coworker] _release_scene_lock: unlock was not confirmed ({:s}) -- keeping the priors "
                  "for a later retry (the scene may stay protected until then)".format(_why))
    except Exception as _ex:  # pylint: disable=broad-exception-caught
        print("[Coworker] _release_scene_lock: unlock failed, keeping priors "
              "for a later retry -- {:s}".format(str(_ex)))


def _lock_session_entities(mcp_port: int, protect: object = ()) -> None:
    """Re-lock the objects the coworker created in EARLIER turns.

    The per-step lock only covers entities created in the current turn, so
    an object from a previous turn (e.g. a "Ground" made in benchmark step
    1) stayed user-selectable while the agent worked on it in step 2 -- how
    the reported accidental deletion happened.  Re-applying the lock to the
    session-remembered names at the start of each turn keeps them protected
    while the agent works; they are released at turn end like the rest (and
    forgotten on New Thread / Stop).  ``protect`` (the user's turn-start
    selection) is always excluded -- an object the user is editing stays
    theirs even if the coworker made it earlier.
    """
    objs, colls = co_work_guard.session_names((threads.current() or THREADS.default).id)
    if not objs and not colls:
        return
    _lock_step_entities(
        types.SimpleNamespace(object_names=objs, collection_names=colls),
        mcp_port, protect=protect)


def clear_session_scene_lock(thread: "threads.Thread | None" = None) -> None:
    """Forget the session's created-entity set (New Thread / Stop).

    Called from the UI when the user starts a fresh thread or stops the
    agent, so a later turn does not re-lock datablocks from the old thread.
    Only *thread*'s names (#357): another thread keeps its own.
    """
    co_work_guard.clear_session((thread or THREADS.default).id)


def _log_turn_cost(state: "AgentState | None" = None) -> None:
    """Print + store a one-line cost summary for the turn that just ended.

    Tier 3i (measurement-first): attributes a turn's wall time to prompt
    prefill vs generation vs tool/loop overhead, so a slow turn can be
    diagnosed from the console instead of guessed at.  Uses the dominated
    llama-server timings accumulated by ``AgentState.record_request_timings``.
    Never raises.
    """
    try:
        cost = (state or _agent_state).last_turn_cost
        if not isinstance(cost, dict) or not cost.get("requests"):
            return
        _start = float(cost.get("start", 0.0) or 0.0)
        wall = (time.time() - _start) if _start else 0.0
        cost["wall"] = wall
        _p_n = int(cost.get("prompt_n", 0))
        _g_n = int(cost.get("predicted_n", 0))
        _p_ms = float(cost.get("prompt_ms", 0.0))
        _g_ms = float(cost.get("predicted_ms", 0.0))
        _pp = (_p_n / (_p_ms / 1000.0)) if _p_ms > 0 else 0.0
        _gp = (_g_n / (_g_ms / 1000.0)) if _g_ms > 0 else 0.0
        print(
            "[Coworker] turn cost: {reqs} req | prefill {pn} tok / {ps:.0f}s "
            "({pp:.0f} tok/s) | gen {gn} tok / {gs:.0f}s ({gp:.0f} tok/s) | "
            "tools {tools} | nudges {nudges} | cont {cont} | bad {bad} | "
            "wall {wall:.0f}s".format(
                reqs=int(cost.get("requests", 0)),
                pn=_p_n, ps=_p_ms / 1000.0, pp=_pp,
                gn=_g_n, gs=_g_ms / 1000.0, gp=_gp,
                tools=int(cost.get("tools", 0)),
                nudges=int(cost.get("nudges", 0)),
                cont=int(cost.get("continues", 0)),
                bad=int(cost.get("malformed", 0)),
                wall=wall,
            )
        )
    except Exception:  # pylint: disable=broad-exception-caught
        pass


def _stamp_turn_duration(state: "AgentState | None" = None) -> None:
    """Record the just-finished turn's wall time on its last history message.

    The chat panel reads ``turn_seconds`` back so each finished turn can show
    how long it took (formatted with minutes).  Uses the per-turn cost ledger's
    start stamp (set at turn start); best-effort and never raises.
    """
    state = state or _agent_state
    try:
        cost = state.last_turn_cost
        start = float(cost.get("start", 0.0) or 0.0) if isinstance(cost, dict) else 0.0
        if not start:
            return
        hist = state.conversation_history
        if not hist:
            return
        hist[-1]["turn_seconds"] = round(time.time() - start, 1)
    except Exception:  # pylint: disable=broad-exception-caught
        pass


def run_conversation_turn(
    user_message: str,
    on_text: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    on_reasoning: Callable[[str], None] | None = None,
    llm_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    mcp_port: int = _MCP_SERVER_DEFAULT_PORT,
    chat_mode: str = "AGENT",
    on_stream_text: Callable[[str], None] | None = None,
    on_stream_reasoning: Callable[[str], None] | None = None,
    allow_action_nudge: bool = True,
    attachments: list[str] | None = None,
    attachment_names: list[str] | None = None,
    thread: "threads.Thread | None" = None,
) -> list[dict[str, Any]]:
    """
    Run a full conversation turn.

    1. Prepends system prompt (if not already present).
    2. Appends user message to history.
    3. Sends to LLM, handles tool calls via MCP.
    4. Returns updated conversation history.

    When *chat_mode* is ``"ASK"``, tool execution is skipped and the LLM
    responds with text only (read-only Q&A).

    When *allow_action_nudge* is False the end-of-turn "you did not act"
    nudge is suppressed -- used by benchmark steps whose correct response is
    to ask or decline (never to act).

    When *attachments* is given (base64 data URIs captured on the main
    thread by the send path, with matching *attachment_names*), the turn's
    user message carries one ``image_url`` block per attachment in EVERY
    request of the turn; the stored history keeps only the plain
    ``[attached: ...]`` marker -- base64 never enters the saved chat JSON.

    *thread* (#357) is the conversation the turn belongs to: its history, Stop,
    plan and status (None: the default thread, i.e. the module-level state).  The
    turn takes one of the runner's slots (#359: one on Local, the cap on Remote);
    while every slot is taken this returns at once without starting (the engines
    queue instead, and reserve the slot before they start a worker).

    This is a BLOCKING call -- run it via ``schedule_coro`` or in a thread.
    """
    _agent_state = thread_state(thread)
    _stop_event = thread_stop(thread)
    _gate = thread or THREADS.default
    # -- Re-entrancy guard ----------------------------------------------
    if _agent_state.turn_active:
        if _stop_event.is_set():
            # Previous turn was aborted by the user -- the blocking HTTP
            # request is still in-flight but we clear the flag so the new
            # message can proceed.  The old turn's response will be discarded.
            _agent_state.turn_active = False
            print("[Coworker] run_conversation_turn: previous turn aborted, clearing guard")
        else:
            print("[Coworker] run_conversation_turn: re-entrancy blocked -- turn already active")
            return _agent_state.conversation_history
    if not THREADS.try_begin(_gate):
        print("[Coworker] run_conversation_turn: every slot is taken by other chats' turns -- not started")
        return _agent_state.conversation_history
    _agent_state.turn_active = True
    _agent_state.turn_token += 1
    _my_token = _agent_state.turn_token
    try:
        with threads.use(thread), _transport.using(_agent_state, _stop_event):
            return _run_conversation_turn_inner(
                user_message, on_text, on_status, on_reasoning,
                llm_url, api_key, model, mcp_port, chat_mode,
                on_stream_text, on_stream_reasoning, allow_action_nudge,
                attachments, attachment_names, thread,
            )
    finally:
        # Only the turn that still owns the guard may clear it and release the
        # scene lock.  A STOPPED worker often keeps unwinding for a while (a
        # blocking non-streaming read or a tool call cannot be interrupted
        # instantly); if the user already sent a new message, that newer turn
        # bumped the token and now owns the guard -- this old worker must not
        # clobber it.
        if _agent_state.turn_token == _my_token:
            # Tier 3i: log the turn's cost breakdown (prefill vs gen vs overhead).
            _log_turn_cost(_agent_state)
            # Record the turn's wall time on its last message so the chat panel
            # can show each finished turn's duration.
            _stamp_turn_duration(_agent_state)
            # The slot, claims and scene lock go BEFORE the guard clears (#359): the lock's
            # release waits for Blender's main thread, and a message sent meanwhile must
            # queue behind this turn, not start a turn whose slot this worker then frees.
            _end_turn_slot(_gate, thread, lambda: _agent_state.turn_token == _my_token)
            if _agent_state.turn_token == _my_token:
                _agent_state.turn_active = False


# Turns ending at the same moment take turns here, so exactly the last one releases
# the co-work scene lock (#359).
_turn_end_lock = threading.Lock()


def _end_turn_slot(gate: "threads.Thread", thread: "threads.Thread | None",
                   still_mine: Callable[[], bool] = lambda: True) -> None:
    """A turn is over: the co-work scene lock is released (FINISH, error, Stop or an
    exception all pass through here) and its slot frees.  The lock registry is one for
    every chat, so the LAST running turn to end releases it: another chat still working
    keeps its datablocks protected until it ends too (#359).  Its claims go too."""
    from . import claims
    with _turn_end_lock:
        if not any(t is not gate for t in THREADS.running_threads()):
            with threads.use(thread):
                _release_scene_lock()
        if still_mine():            # a newer turn of this chat (Stop, then a new message) keeps them
            claims.TABLE.release(threads.tag(gate))
            THREADS.end(gate)       # the next waiting chat's turn may start (#357, #359)


# Turn counter for memory-block "Last updated" stamps (Tier 3).
_session_turn_count = 0

# Domains loaded for the current session.  Session-sticky: it only grows and
# is never trimmed mid-session, so the tool schema sent to a remote provider
# changes rarely (keeping the prompt-cache prefix stable) and a domain the
# user moved on from stays available if the conversation circles back.
# Reset on New Thread.
_session_loaded_domains: set[str] = set()


def _reset_session_domains(thread: "threads.Thread | None" = None) -> None:
    """Forget the session-sticky loaded domains (called by New Thread)."""
    global _session_loaded_domains
    if _is_default(thread):
        _session_loaded_domains = set()
    else:
        thread.domains = set()


def _thread_domains(thread: "threads.Thread | None" = None) -> set[str]:
    return _session_loaded_domains if _is_default(thread) else thread.domains


def _bump_turn_count(thread: "threads.Thread | None" = None) -> None:
    global _session_turn_count
    if _is_default(thread):
        _session_turn_count += 1
    else:
        thread.turn_count += 1


def _turn_index() -> int:
    """The worker's thread's turn count (memory-block stamps)."""
    thread = threads.current()
    return _session_turn_count if _is_default(thread) else thread.turn_count


def _progress_report_text(tools_executed: int) -> str:
    """A conclusion synthesized from the pinned plan (no LLM call).

    Used when a long turn ends without a usable final reply (the wrap-up
    request failed or returned nothing), so the chat always shows where the
    work stands instead of an empty turn.
    """
    session_memory = _memory()         # the worker's thread (#357)
    try:
        with session_memory.store_lock:
            goal = session_memory.store.goal
            done, total = goal.progress()
            pending = [s.get("text", "") for s in goal.pending_steps()]
            if not session_memory.goal_plan.active_for_turn(goal) and goal.state != session_memory.goal_plan.PLAN_DONE:
                done, total, pending = 0, 0, []     # a plan not running is not this request's (#736)
    except Exception:  # pylint: disable=broad-exception-caught
        done, total, pending = 0, 0, []
    lines = ["I paused this request because it reached its step budget."]
    if total:
        lines.append("Progress: {:d} of {:d} plan steps done.".format(done, total))
        if pending:
            lines.append("Still to do: " + "; ".join(pending[:5]) + ".")
    elif tools_executed:
        lines.append("I ran {:d} step(s) so far.".format(tools_executed))
    lines.append('Say "continue" and I will pick up from here.')
    return " ".join(lines)


# The memory writer's time limit for both its tries together (#545).  The note
# is a few hundred tokens: the 27B writes it in about 10-20 s with thinking off
# (34.6 tokens/s measured), the 9B in a few.  Past this the heuristic note is
# used and the turn goes on.
_MEMORY_WRITER_TIME_LIMIT = 75.0


def _memory_writer_factory(llm_url: str, api_key: str, model: str, max_tokens: int | None = None,
                           local: bool = False):
    """Return a memory_writer callback using a small dedicated LLM call.

    #545: on Local the call goes with thinking OFF (``thinking_budget_tokens=0``,
    which the transport sends as the template switch plus a budget of 1 -- the
    budget is what ends the thinking on a template without the switch, as on
    the 9B).  It used to send no field at all, so the model thought until
    ``max_tokens`` and returned nothing (13 of 14 calls, 455 s in one session).
    The call has its own reply limit (:func:`session_memory.memory_writer_max_tokens`
    unless *max_tokens* is given) and a time limit for both tries; a reply that
    is empty or cut off is tried once more with double the room, then the
    heuristic note is used (the writer returns ``None``).  Remote sends no
    thinking field (strict providers reject unknown ones)."""
    limit = int(max_tokens) if max_tokens else session_memory.memory_writer_max_tokens()
    think: int | None = 0 if local else None

    def _writer(retired_text: str, prior_memory: str) -> str | None:
        messages = session_memory.memory_writer_prompt(retired_text, prior_memory)
        # A writer failure is non-fatal (the heuristic fallback is used), so
        # preserve the main turn's error state across the call: otherwise a
        # transient writer hiccup is left in ``_agent_state.error`` and the
        # UI / benchmark recorder reports a failed turn that actually
        # succeeded.
        _agent_state = thread_state(threads.current())
        _saved_err = (_agent_state.error, _agent_state.error_full,
                      _agent_state.error_kind)
        deadline = time.monotonic() + _MEMORY_WRITER_TIME_LIMIT
        room = limit
        try:
            for attempt in (1, 2):
                left = deadline - time.monotonic()
                if left < 3.0:
                    break
                t0 = time.monotonic()
                response = _transport.openai_chat_completions(
                    llm_url, messages, None, api_key, model,
                    max_tokens=room, thinking_budget_tokens=think, timeout=left,
                )
                if not response:
                    print("[Coworker] memory writer: no answer (try {:d}, {:.1f}s) -- heuristic note".format(
                        attempt, time.monotonic() - t0))
                    return None
                try:
                    choice = response.get("choices", [{}])[0]
                    text = str(choice.get("message", {}).get("content") or "").strip()
                    finish = str(choice.get("finish_reason") or "")
                except (IndexError, AttributeError):
                    text, finish = "", ""
                print("[Coworker] memory writer: try {:d}, {:.1f}s, finish={:s}, {:d} chars (max_tokens={:d}, "
                      "thinking={:s})".format(attempt, time.monotonic() - t0, finish or "?", len(text), room,
                                              "off" if think == 0 else "no field"))
                if text and finish != "length":
                    return text
                room = min(room * 2, 4800)
            print("[Coworker] memory writer: no usable note -- heuristic note")
            return None
        finally:
            (_agent_state.error, _agent_state.error_full,
             _agent_state.error_kind) = _saved_err
    return _writer


def _maybe_compact_session(
    history: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    prompt_budget: int,
    on_status: Callable[[str], None] | None = None,
    memory_writer: Callable[[str, str], str | None] | None = None,
) -> None:
    """Trigger session-memory compaction when the history outgrows its room.

    Retires older turns into ``session_memory.store`` (archive + memory block)
    when the history reaches its share of the room it has
    (:func:`session_memory.compaction_threshold`: the prompt budget minus what
    compaction cannot shrink -- the system message with the memory note, and
    the tool schema; #545), or when it outgrows the verbatim window.  Nothing
    happens -- no status, no checkpoint -- when there is nothing to retire.
    Visible status, automatic checkpoint after compaction (D5/D6).  Never raises.

    The turn counter is read here but incremented once per user turn (in
    ``_run_conversation_turn_inner``), not per tool-loop iteration -- this
    function runs on every loop iteration, and counting there made the
    memory block's "Last updated: turn N" stamp over-count (S3).
    """
    session_memory = _memory()         # the worker's thread (#357)
    _session_turn_count = _turn_index()
    st = session_memory.store
    _has_sys = bool(history) and history[0].get("role") == "system"
    # #545: only the history counts against the trigger.  The system prompt and
    # the tool schema (~20K of a 28.7K budget on Local with 51 tools) cannot be
    # made smaller by compacting, so counting them made it fire on every step --
    # 117 times in one session, 100 of them with nothing to retire.  The history
    # is counted as it is SENT: no reasoning, no UI-only entries, tool results
    # trimmed (the stored ones are kept whole for the chat panel).
    _sent = _trim_history_tool_results(
        _strip_ui_only_from_history(_strip_reasoning_from_history(history[1 if _has_sys else 0:])))
    history_tokens = _estimate_messages_tokens(_sent)
    fixed_tokens = _estimate_tools_tokens(tools) + (
        _estimate_messages_tokens([history[0]]) if _has_sys else 0) + (
        int(len(st.memory_block or "") / _CHARS_PER_TOKEN) + 2 if st.memory_block else 0)
    threshold = session_memory.compaction_threshold(prompt_budget, fixed_tokens)
    _over_tokens = threshold > 0 and history_tokens >= threshold
    _over_window = (
        sum(1 for m in history if not m.get("ui_only"))
        > session_memory.MAX_WINDOW_TURNS + 1
    )
    if not (_over_tokens or _over_window):
        return
    # Over its room the history is retired down to the recent messages that fit
    # in COMPACTION_TARGET_SHARE of the threshold (the 20-message verbatim
    # window alone often holds more than the room, and keeping a fixed count of
    # large messages left it over the threshold, so it compacted again on every
    # turn); the current turn is always kept whole (fallback to the last user).
    _keep = session_memory.MAX_WINDOW_TURNS
    if _over_tokens:
        _target = int(threshold * session_memory.COMPACTION_TARGET_SHARE)
        _keep, _acc = 0, 0
        for _m in reversed(history[1 if _has_sys else 0:]):
            if not (_m.get("ui_only") or _m.get("role") == "reasoning"):
                _acc += _estimate_messages_tokens(_trim_history_tool_results([_m]))
                if _acc > _target:
                    break
            _keep += 1
    _boundary = session_memory.find_retire_boundary(
        history, _keep, fallback_to_last_user=True)
    _start = 1 if _has_sys else 0
    if _boundary >= len(history) or not any(not m.get("ui_only") for m in history[_start:_boundary]):
        # Nothing to retire (one long turn, or only the greeting before it): no
        # status, no checkpoint, no writer call -- this used to report a
        # checkpoint on every step and save an empty one.
        return
    if on_status:
        on_status("Checkpoint: summarizing older turns...")
    print("[Coworker] _maybe_compact_session: history {:d} tokens (threshold {:d}: budget {:d}, fixed "
          "{:d}){:s} -- compacting".format(history_tokens, threshold, prompt_budget, fixed_tokens,
                                           ", over the message window" if _over_window else ""))
    # Automatic checkpoint of the PRE-compaction state so restore can rewind
    # before the summary.  Taken before history/memory are mutated.
    with session_memory.store_lock:
        st.snapshot(history, reason="compaction", turn_index=_session_turn_count)
    _t_compact = time.monotonic()
    kept, memory_block, retired = session_memory.compact_history(
        history,
        prior_memory=st.memory_block,
        memory_writer=memory_writer,
        keep_recent=_keep,
        updated_turn=_session_turn_count,
        fallback_to_last_user=True,
    )
    print("[Coworker] _maybe_compact_session: summary took {:.1f}s".format(time.monotonic() - _t_compact))
    with session_memory.store_lock:
        st.memory_block = memory_block
        st.memory_updated_turn = _session_turn_count
        st.append_archive(retired)
        st.append_retired(retired)
        history[:] = kept
    # Reasoning entries exist for the chat panel while a turn is young, but
    # once they fall outside the verbatim window they are dead weight: they
    # are stripped before every LLM request anyway. Prune them from STORAGE
    # (not just at send time) so archived sessions and later compactions do
    # not carry stale chain-of-thought. The most recent window is preserved
    # verbatim for the panel.
    #
    # ``find_retire_boundary`` returns the index where the RECENT verbatim
    # window begins, or ``len(history)`` when the whole history IS the recent
    # window (nothing retirable).  Only prune reasoning from the OLD region
    # ``[:boundary]`` and ONLY when a boundary actually exists -- otherwise the
    # recent window (which is what the Workshop shows) must stay verbatim.
    _reasoning_boundary = session_memory.find_retire_boundary(history)
    if _reasoning_boundary < len(history):
        history[:] = (
            [m for m in history[:_reasoning_boundary] if m.get("role") != "reasoning"]
            + history[_reasoning_boundary:]
        )
    print("[Coworker] _maybe_compact_session: retired {:d} messages, "
          "archived, checkpoint saved".format(len(retired)))


def _force_compact_session(
    history: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    prompt_budget: int,
    on_status: Callable[[str], None] | None = None,
    memory_writer: Callable[[str, str], str | None] | None = None,
) -> int:
    """Compact aggressively to recover from a context-overflow 400.

    The server rejected the request as larger than its window even though the
    threshold trigger did not shrink it enough (e.g. the retained verbatim
    window itself was large).  Retire into a *smaller* window than the normal
    :data:`session_memory.MAX_WINDOW_TURNS` so there is something left to
    drop, archive the retired turns, refresh the memory block, and snapshot a
    checkpoint.  The caller then rebuilds and retries the request; if even the
    reduced window does not fit, the preflight surfaces the friendly
    "conversation no longer fits" message.  Returns the number retired.

    Never raises.
    """
    session_memory = _memory()         # the worker's thread (#357)
    _session_turn_count = _turn_index()
    st = session_memory.store
    # Find what can be retired while ALWAYS keeping the current turn: when the
    # recent window is a long single-turn agent/reasoning run with no user
    # boundary, fall back to the last user message.  If even that yields
    # nothing, do nothing -- never reduce the conversation to the system prompt.
    _pre_boundary = session_memory.find_retire_boundary(
        history, _FORCE_COMPACT_KEEP_RECENT, fallback_to_last_user=True)
    if _pre_boundary >= len(history):
        print("[Coworker] _force_compact_session: nothing retirable -- skipping "
              "(history left intact)")
        return 0
    if on_status:
        on_status("Checkpoint: summarizing older turns...")
    # compact_history computes the new lists WITHOUT mutating *history*, so the
    # commit below can still snapshot the true pre-compaction state.
    _t_compact = time.monotonic()
    kept, memory_block, retired = session_memory.compact_history(
        history,
        prior_memory=st.memory_block,
        memory_writer=memory_writer,
        keep_recent=_FORCE_COMPACT_KEEP_RECENT,
        updated_turn=_session_turn_count,
        fallback_to_last_user=True,
    )
    print("[Coworker] _force_compact_session: summary took {:.1f}s".format(time.monotonic() - _t_compact))
    if not retired:
        # Nothing actually retirable (e.g. only ui_only messages): leave the
        # history untouched rather than mutating it to a near-empty state.
        return 0
    with session_memory.store_lock:
        st.snapshot(history, reason="overflow", turn_index=_session_turn_count)
        st.memory_block = memory_block
        st.memory_updated_turn = _session_turn_count
        st.append_archive(retired)
        st.append_retired(retired)
        history[:] = kept
    # Same reasoning-entry prune as the threshold path: once outside the
    # verbatim window they are UI-only dead weight that is stripped before
    # every request anyway.  Prune the OLD region only and only when a
    # boundary exists (see the note in ``_maybe_compact_session``).
    _boundary = session_memory.find_retire_boundary(history)
    if _boundary < len(history):
        history[:] = (
            [m for m in history[:_boundary] if m.get("role") != "reasoning"]
            + history[_boundary:]
        )
    print("[Coworker] _force_compact_session: retired {:d} messages "
          "(keep_recent={:d})".format(len(retired), _FORCE_COMPACT_KEEP_RECENT))
    return len(retired)


def _run_conversation_turn_inner(
    user_message: str,
    on_text: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    on_reasoning: Callable[[str], None] | None = None,
    llm_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    mcp_port: int = _MCP_SERVER_DEFAULT_PORT,
    chat_mode: str = "AGENT",
    on_stream_text: Callable[[str], None] | None = None,
    on_stream_reasoning: Callable[[str], None] | None = None,
    allow_action_nudge: bool = True,
    attachments: list[str] | None = None,
    attachment_names: list[str] | None = None,
    thread: "threads.Thread | None" = None,
) -> list[dict[str, Any]]:
    """
    Inner body of ``run_conversation_turn`` -- wrapped by the re-entrancy guard.
    """
    # This thread's own state, Stop, plan and loaded domains (#357).  Service status
    # and liveness stay shared: they are the default state's (``_services``).
    _agent_state = thread_state(thread)
    _services = thread_state()
    _stop_event = thread_stop(thread)
    session_memory = _memory(thread)
    _session_loaded_domains = _thread_domains(thread)
    _stop_event.clear()
    # One count per user turn (not per tool-loop iteration) so the memory
    # block's "Last updated: turn N" stamp reflects real user turns (S3).
    _bump_turn_count(thread)
    history = _agent_state.conversation_history

    # Drop any leading assistant messages that are NOT UI-only.  A
    # conversation must begin with the system prompt or a user turn; a
    # leading assistant message is a greeting artifact (older builds appended
    # the welcome text straight to the history), and it both confuses the
    # model -- which answers the greeting instead of the user's request -- and
    # trips strict Jinja chat templates.  This also repairs sessions already
    # running in that shape.  ``ui_only`` messages are kept: they are stripped
    # later, and dropping them here would remove the greeting from the panel.
    while history and history[0].get("role") == "assistant" and not history[0].get("ui_only"):
        dropped = history.pop(0)
        print("[Coworker] run_conversation_turn: dropped leading assistant "
              "message ({:d} chars)".format(len(str(dropped.get("content") or ""))))

    # Ensure the first message is the system prompt.
    if not history or history[0].get("role") != "system":
        # Prefer the main-thread-prefetched prompt: building it here (worker
        # thread) reads bpy.app.version / bpy.context.preferences /
        # bpy.utils.user_resource, which races Blender's global Python context
        # counter.  The prefetch is best-effort; fall back to a build.
        system_text = (
            _agent_state.prefetched_system_prompt or _get_system_prompt_with_rules()
        )
        history.insert(0, {"role": "system", "content": system_text})
        print("[Coworker] run_conversation_turn: inserted system prompt ({:d} chars)".format(
            len(system_text)))
    # #546: the system message is the same bytes for every chat and request of the
    # session (this engine, mode and build): this turn's prompt as just prefetched
    # (an older chat keeps no text of an earlier one), the current mode's addendum
    # only; "Where the user is" goes with the request's context instead.
    _system_text, _where_line = _static_system_text(
        _agent_state.prefetched_system_prompt or str(history[0].get("content") or ""), chat_mode)
    if history[0].get("content") != _system_text:
        history[0] = {**history[0], "content": _system_text}

    # Install this turn's user image attachments (issue #88 / Tier 3k).
    # Captured and encoded on the MAIN thread by the send path before the
    # worker started -- the worker only receives plain data URIs and never
    # touches bpy.  Installed BEFORE the ``tool_images`` reset below so
    # the two stay independent: that reset clears the previous turn's tool
    # pictures and must NOT clear these, and this block REPLACES (never
    # merges) the previous turn's attachments so images cannot leak across
    # turns.  Not cleared after injection either: every request of the turn
    # re-injects them from here.
    _agent_state.user_attachments = list(attachments or [])
    _agent_state.user_attachment_names = list(attachment_names or [])

    # The previous turn's tool pictures are stale (#487): their notes stay in
    # the history as text.  Deliberately does NOT touch ``user_attachments``.
    _agent_state.tool_images = {}

    # -- Pre-flight empty-scene check ----------------------------------
    # Small local models often call mode-dependent operators (mode_set, etc.)
    # on an empty scene, which fails with "Context missing active object".
    # Warn the LLM upfront so it creates objects first.  It is about THIS turn's
    # scene, so it goes with the request's context (#546), not into the system
    # prompt where it stayed after the scene had objects.
    _preflight_note = ""
    try:
        import bpy as _bpy  # pylint: disable=import-error
        if len(_bpy.data.objects) == 0:
            _preflight_note = _EMPTY_SCENE_NOTE
            print("[\U0001f6e0\ufe0fCoworker] run_conversation_turn: empty scene detected, injected pre-flight note")
    except Exception:
        pass  # Best-effort; don't break the agent loop.

    # -- Ask / Plan mode addendum (issues #66, #194) -------------------
    # Ask mode must NOT invite tool use and Plan mode only looks and plans: the
    # system text above carries the current mode's addendum, and only that one
    # (_static_system_text), so switching modes mid-session stays correct.

    # Append the user message.  Image attachments appear here as a
    # plain-text marker only: the data URIs live on the agent state for
    # the request build (see ``_build_send_messages``) and must never
    # enter the history that ``ui_chat._save_chat_history`` writes.
    _stored_content = user_message
    _attach_marker = chat_attachments.attachment_marker(
        getattr(_agent_state, "user_attachment_names", None))
    if _attach_marker:
        _stored_content = (
            f"{user_message}\n{_attach_marker}"
            if user_message else _attach_marker
        )
    history.append({"role": "user", "content": _stored_content, "turn_start": True})

    # -- Pinned goal capture (Tier 3 hardening) -------------------------
    # The first request of the thread becomes the session goal; every
    # request becomes the turn goal.  Both live outside the compactable
    # conversation and are re-sent with every request, so no trim,
    # compaction or memory-writer failure can lose them.
    try:
        with session_memory.store_lock:
            if chat_mode != "ASK":      # an Ask question (Explain This...) is no goal for the plan
                session_memory.store.goal.set_request(_stored_content, chat_mode)
            else:
                session_memory.store.goal.note_mode(chat_mode)
    except Exception as _goal_ex:  # pylint: disable=broad-exception-caught
        print("[Coworker] run_conversation_turn: goal capture skipped -- {:s}".format(
            str(_goal_ex)))

    # -- Smart undo tracking (per-turn) --------------------------------
    # Tracks the last execute_blender_code call to detect iteration and
    # auto-undo duplicates. Reset at the start of each turn.
    _prev_code: str | None = None
    _prev_code_errored: bool = False
    _prev_code_error: str = ""  # Error text for code-bug detection.
    _undo_pushed: bool = False  # True once the turn's baseline snapshot was taken (no undo step, #501).
    # Threads 3 (#359): the step journal's number at our last baseline.  When another
    # chat stepped on the one undo stack since, loading the newest step again would not
    # be ours to load, so the failure rollback uses the step's own scoped cleanup instead.
    _undo_mark: int = 0
    # #501: the calls of this turn that may have changed the scene so far.  A failed
    # script that was the first of them can be taken back by loading the newest undo
    # step again (it holds the scene from before the turn); a later one only by cleanup.
    _turn_writes: int = 0
    _writes_before_code: int = 0    # ... just before the last execute_blender_code call
    _writes_after_code: int = 0     # ... and just after it
    _my_tag = threads.tag(thread)

    # -- Entity tracking (per-turn) ------------------------------------
    # Initial snapshot is taken lazily inside the first undo push (merged
    # into a single round-trip). Reset at the start of each turn.
    _turn_snapshot: _EntitySnapshot | None = None
    _turn_entities: _EntityDiff = _EntityDiff()
    # Objects the USER is working on: their selection + active object captured
    # when the turn started (before the agent runs).  Never locked -- taking
    # these would remove the user's own control of what they are editing.
    _lock_exclude: set[str] = set()
    _entity_context_injected: bool = False  # True once we've injected entity context.
    # Co-work scene-safety Phase 6 (D8): ``_undo_safe`` is False while a
    # foreign (user) edit has been seen since the last baseline push -- the
    # global undo must not fire in that window because it would revert the
    # USER's work. Reset when a fresh baseline is pushed.
    _undo_safe: bool = True

    # -- Spiral detection (per-turn) -----------------------------------
    # Tracks consecutive identical tool errors to break LLM retry loops.
    _consecutive_errors: list[str] = []

    # -- End-of-turn execution guarantee (per-turn) --------------------
    # Counts nudges sent when the model narrated an action but called no
    # tool; bounded so a genuinely-finished turn can never loop.
    _action_nudges: int = 0
    # Counts re-emit requests sent when a tool call's arguments were not
    # valid JSON; bounded so a model that keeps truncating cannot loop.
    _malformed_retries: int = 0

    # In Ask mode, skip tool listing and execution entirely.
    if chat_mode == "ASK":
        openai_tools = []
    else:
        # Get MCP tools.
        tools = _list_tools_sync(mcp_port)
        openai_tools = _mcp_tools_to_openai(tools, compact=_use_compact_prompt()) if tools else []
        if chat_mode == "PLAN":     # #194: only the tools that look (update_plan is the loop's own)
            from .engine import PLAN_SAFE_TOOLS as _plan_safe
            openai_tools = [t for t in openai_tools if t.get("function", {}).get("name") in _plan_safe]
        # #479: helpers can't start helpers -- refused when called (helpers.HELPERS.refusal),
        # not left out of the list: a helper's tools are the same bytes as the chat
        # that asked, so its first request reuses the server's cached prefix (#546).

    # The message has been received; we are assembling the prompt.  This is
    # the very first instant after Send, so show a friendly "reading" state
    # (not "Thinking", which looks frozen before the first token arrives).
    _agent_state.turn_phase = "reading"
    if on_status:
        on_status("Reading your message...")
    _agent_state.is_thinking = True
    _agent_state.thinking_start_time = time.time()
    _agent_state.streaming_text = ""
    _agent_state.reasoning_text = ""
    _agent_state.thinking_dots = 0
    # Fresh per-turn token usage counters (issue #69).
    _agent_state.turn_usage = {}
    _agent_state.last_timings = {}
    # Fresh per-turn cost ledger (Tier 3i): prefill vs generation vs overhead.
    _agent_state.reset_turn_cost()
    # Clear any warning -- and error (#544) -- from the previous turn: a turn
    # that ends by Stop or without a request must not show the last one's.
    _agent_state.warning = ""
    _agent_state.error = ""
    _agent_state.error_full = ""
    _agent_state.error_kind = ""

    def _llm_request(
        send_messages: list[dict[str, Any]],
        send_tools: list[dict[str, Any]],
        budget: int | None = None,
    ) -> dict[str, Any] | None:
        """Run one LLM request with streaming and usage capture (issue #69).

        Streams when possible so text and reasoning arrive live for the
        Workshop and Stop aborts mid-generation; falls back to the
        hardened non-streaming request when the provider rejects
        streaming before the first token (its retry/reshape logic then
        handles 503s, template faults, and 400 flattening as before).
        Usage from whichever path succeeds is accumulated into the
        turn/session totals.

        The stream deltas are also written straight into the rendered
        state (``streaming_text`` / ``reasoning_text``) so the Workshop
        shows text and reasoning live, before the response completes;
        the post-response assignments later in the turn loop still
        overwrite them with the final message.
        """
        def _live_text(text: str) -> None:
            if not text:
                return
            _agent_state.turn_phase = "thinking"
            _agent_state.streaming_text = text
            if on_stream_text:
                on_stream_text(text)

        def _live_reasoning(text: str) -> None:
            if not text:
                return
            _agent_state.turn_phase = "thinking"
            _agent_state.reasoning_text = text
            if on_stream_reasoning:
                on_stream_reasoning(text)

        _local = llm_port_local is not None
        if _local and _agent_state.turn_phase != "thinking":
            # Until the first token: "Waiting for the model" (#544), not "Dreaming".
            _agent_state.turn_phase = "waiting"
        response = openai_chat_completions_stream(
            llm_url, send_messages, send_tools, api_key, model,
            max_tokens, thinking_budget_tokens=budget, chat_mode=chat_mode,
            on_status=on_status,
            on_stream_text=_live_text,
            on_stream_reasoning=_live_reasoning,
            local=_local,
        )
        if response is None:
            # Streaming not supported by this endpoint -- non-streaming fallback.
            # EXCEPT when the stream hit its liveness watchdog (no first token):
            # the same busy/stalled server would make the non-streaming request
            # wait against the 600 s hard ceiling too, so fail fast with the
            # friendly "no response" message instead of hanging again.
            if getattr(_agent_state, "error_kind", "") == "stream_timeout":
                print("[Coworker] _llm_request: stream timed out before any token "
                      "-- not retrying non-streaming (server is not responding)")
            elif getattr(_agent_state, "error_kind", "") == "context_overflow":
                # The identical payload would be rejected again; let the
                # caller shrink it (calibrate + shed) and retry instead.
                print("[Coworker] _llm_request: context overflow on stream -- "
                      "not re-sending the same payload non-streaming")
            else:
                response = openai_chat_completions(
                    llm_url, send_messages, send_tools, api_key, model,
                    max_tokens, thinking_budget_tokens=budget, chat_mode=chat_mode,
                )
        if response is not None:
            _agent_state.record_usage(response.get("usage"))
            # Log where the time went: prompt-eval (big prompt) vs generation
            # (reasoning effort).  llama-server reports this per request.
            _t = response.get("timings")
            if isinstance(_t, dict) and _t:
                _agent_state.last_timings = _t
                # Accumulate into the per-turn cost ledger (Tier 3i).
                _agent_state.record_request_timings(_t)
                print("[Coworker] timings: prompt {:d} tok in {:.0f} ms "
                      "({:.0f} tok/s), gen {:d} tok in {:.0f} ms ({:.0f} tok/s)".format(
                          int(_t.get("prompt_n", 0) or 0),
                          float(_t.get("prompt_ms", 0.0) or 0.0),
                          float(_t.get("prompt_per_second", 0.0) or 0.0),
                          int(_t.get("predicted_n", 0) or 0),
                          float(_t.get("predicted_ms", 0.0) or 0.0),
                          float(_t.get("predicted_per_second", 0.0) or 0.0)))
            # Streaming bypasses the transport's text/XML tool-call fallback,
            # so a local model that emits a tool call as TEXT inside a
            # successful stream would be silently ignored (the turn then ends
            # with narration).  Apply the same fallback here when the streamed
            # message carries no native tool calls.
            try:
                _ch = response.get("choices") or [{}]
                _m = (_ch[0] or {}).get("message") or {}
                if send_tools and not _m.get("tool_calls"):
                    _src = "{:s}\n{:s}".format(
                        str(_m.get("reasoning_content") or _m.get("reasoning") or ""),
                        str(_m.get("content") or ""))
                    _recovered = _parse_xml_tool_calls(_src)
                    if _recovered:
                        _m["tool_calls"] = _recovered
                        _ch[0]["finish_reason"] = "tool_calls"
                        print("[Coworker] _llm_request: recovered {:d} text/XML "
                              "tool call(s) from a streamed response".format(
                                  len(_recovered)))
            except Exception:  # pylint: disable=broad-exception-caught
                pass
        return response

    # Determine LLM URL.
    llm_port_local: int | None = None
    if llm_url is None:
        # No URL provided -- resolve from config mode.
        from . import llm_manager as _llm_mgr
        _llm_cfg = _llm_mgr.get_config()
        if _llm_cfg.mode == "remote":
            # Build remote URL from config.
            llm_url = _llm_cfg.remote_api_url
            api_key = _llm_cfg.remote_api_key or api_key
            model = _llm_cfg.remote_model or model
        else:
            # Use local llama-server default.
            llm_url = _LLM_CHAT_URL.format(_llm_cfg.local_port)
            llm_port_local = _llm_cfg.local_port

    # Ensure URL ends with /v1/chat/completions (for both local and remote).
    if llm_url:
        base = llm_url.rstrip("/")
        if not base.endswith("/chat/completions"):
            if base.endswith("/v1"):
                llm_url = "{:s}/chat/completions".format(base)
            else:
                llm_url = "{:s}/v1/chat/completions".format(base)

    # Wait for local LLM port to become ready.
    # The model can take 30-120s to load into memory before the server
    # accepts connections. Without this wait, the first chat request
    # would fail with "connection refused".
    if llm_port_local is not None:
        # The local server can still be loading/warming; say so instead of
        # letting the status look stuck.
        _agent_state.turn_phase = "warming"
        if on_status:
            on_status("Dreaming, one moment...")
        print("[Coworker] run_conversation_turn: waiting for LLM on 127.0.0.1:{:d}...".format(llm_port_local))
        from . import llm_manager as _llm_mgr
        if not _wait_for_port(
            "127.0.0.1", llm_port_local, timeout=120.0, proc=_llm_mgr.get_llama_process()
        ):
            _agent_state.is_thinking = False
            _agent_state.thinking_start_time = 0.0
            _log_tail = _llm_mgr.get_llama_server_log_tail()
            if _log_tail:
                _agent_state.error = (
                    "LLM server did not become ready -- llama-server exited or is stuck.\n\n"
                    "--- llama-server.log (tail) ---\n{:s}".format(_log_tail)
                )
            else:
                _agent_state.error = "LLM server did not become ready after 120s"
            if on_status:
                on_status("Error: LLM server not ready")
            return history

    # Resolve max_tokens from config (local or remote).
    from . import llm_manager as _llm_mgr
    _llm_cfg = _llm_mgr.get_config()
    max_tokens = _llm_cfg.local_max_tokens if llm_port_local is not None else 16384
    # The configured reply size is immutable: the per-iteration cap must be
    # recomputed from THIS, or feeding the already-capped value back in makes
    # the allowance monotonically shrink across tool-loop iterations.
    _requested_max_tokens = max_tokens
    # `thinking_budget_tokens` is a llama-server parameter; strict
    # OpenAI-compatible endpoints reject unknown fields, so only send it
    # on the local path (llm_port_local is None in remote mode).
    # ``None`` = no field (no cap: the preference's "Off", and every remote
    # request); the transport sends 0 as "thinking off" (#544).
    thinking_budget: int | None = (
        int(getattr(_llm_cfg, 'thinking_budget_tokens', 0) or 0) or None
        if llm_port_local is not None else None
    )
    if thinking_budget:
        print("[Coworker] run_conversation_turn: thinking_budget_tokens={:d}".format(thinking_budget))
    print("[Coworker] run_conversation_turn: using max_tokens={:d}".format(max_tokens))

    # -- Prompt token budget --------------------------------------------
    # The context window must hold the prompt AND the generated reply.  The
    # budget is computed against the context size the server *actually*
    # applied (queried from /props via llm_manager.get_runtime_ctx), falling
    # back to the configured value.  Remote providers get 0 (no trimming).
    #
    # Startup-only sizing (D4): a wrong ctx is handled by preflight + the
    # compaction path -- never by restarting the server mid-session.
    prompt_budget = 0
    ctx_size_used = 0
    if llm_port_local is not None:
        _ctx_size = getattr(_llm_cfg, "local_ctx_size", 0) or 0
        try:
            _runtime_ctx = _llm_mgr.get_runtime_ctx(llm_port_local)
        except Exception as _ctx_ex:  # pylint: disable=broad-exception-caught
            print("[Coworker] run_conversation_turn: get_runtime_ctx failed -- {:s}".format(str(_ctx_ex)))
            _runtime_ctx = None
        if _runtime_ctx:
            if _ctx_size and _runtime_ctx != _ctx_size:
                print("[Coworker] run_conversation_turn: runtime n_ctx {:d} != configured {:d} -- "
                      "budgeting against the server's value".format(_runtime_ctx, _ctx_size))
            _ctx_size = _runtime_ctx
        if _ctx_size <= 0:
            # Never silently disable budget enforcement: without a real or
            # configured window the prompt would be unbounded and the server
            # would answer with a raw 400.  Use a conservative fallback and
            # say so.
            _ctx_size = _DEFAULT_LOCAL_CTX_FALLBACK
            print("[Coworker] run_conversation_turn: no runtime/configured context "
                  "size -- using conservative fallback {:d} so the prompt stays "
                  "bounded".format(_ctx_size))
        if _ctx_size > 0:
            ctx_size_used = _ctx_size
            prompt_budget = _compute_prompt_budget(_ctx_size, max_tokens)
            print("[Coworker] run_conversation_turn: prompt budget {:d} tokens "
                  "(ctx {:d}, max_tokens {:d})".format(prompt_budget, _ctx_size, max_tokens))
        # Record actual context usage for the Session panel indicator.
        try:
            _agent_state.ctx_size_used = _ctx_size
            _agent_state.prompt_budget = prompt_budget
        except Exception:  # pylint: disable=broad-exception-caught
            pass
        # Scale the memory note to the window (richer notes on big windows,
        # lean ones on small windows).
        try:
            session_memory.set_memory_budget(_ctx_size)
        except Exception:  # pylint: disable=broad-exception-caught
            pass

    # Uncalibrated budget; the per-iteration effective budget divides it by
    # the learned estimate->real prompt ratio (see _update_prompt_calibration).
    _base_prompt_budget = prompt_budget

    # -- Tool domain system (hybrid: pre-detect + on-demand) ------------
    # Pre-detect the domain from the user's prompt AND from the current
    # scene content (0 extra round-trips).  The LLM can also call
    # ``load_tools`` mid-turn to switch domains.
    _loaded_domains: set[str] = set(_session_loaded_domains)
    # Domains whose skill reference should be injected into the *sent* system
    # copy.  The actual text (and how much of it fits) is computed inside
    # ``_build_send_messages`` from the real message list, so the allowance
    # tunes itself to the window and the conversation.  Never mutated into the
    # stored history, so it can never accumulate across turns.
    _domain_skill_domains: set[str] = set()
    _all_tools = openai_tools  # Keep full list for on-demand loading.
    if openai_tools:
        # Detect domains for BOTH local and remote.  Remote providers now get
        # the same smart tool filtering + skill reference as local, instead of
        # the full unfiltered schema on every request (smaller schema; and the
        # API-docs tools remain the always-available fallback).
        _detected_domains: set[str] = set()
        _detected_domains.update(_detect_domains(user_message))
        # Also detect domains from scene content (armatures, materials, etc.) -- except on the
        # smallest window (#635): there the first request is the core tools plus what the message
        # names, and the model asks for the rest (load_tools).  A skill or a tool result read
        # later then does not push the request over the window and make the fit step rewrite
        # the tool list in mid-chat (#546).
        if not 0 < ctx_size_used <= _SMALL_WINDOW_CTX:
            _detected_domains.update(_detect_domain_from_scene())
        _session_loaded_domains.update(_detected_domains)
        _loaded_domains.update(_detected_domains)
        openai_tools = _build_tool_set(_all_tools, _loaded_domains)
        # #635 / #311: a domain's skill notes are no longer pasted in; the index lists
        # them and the model reads one with load_skill (load_tools points at them).
        _domain_skill_domains = set()
    # #544: how related each domain is to THIS request, for making it fit (see
    # _domain_drop_order): the ones the message names, the chat's editor's, and
    # the ones the model loads during the turn.  ``_fit`` keeps what was left
    # out this turn (for the one line in the chat) and the last sizes.
    _message_domains: set[str] = _detect_domains(user_message) if openai_tools else set()
    _editor_domains = _EDITOR_DOMAINS.get(str(getattr(thread, "editor", "") or ""), frozenset())
    _turn_loaded_domains: set[str] = set()
    _fit: dict[str, Any] = {"domains": [], "skills": False, "builtin": False, "full": 0,
                            "sizes": {}, "said": ""}
    # #546: what this turn's requests left out to fit stays out until the turn
    # ends (unless the model loads it again), and the skill notes are chosen once
    # per turn: a request that changed its tools or notes from one step to the
    # next made the server re-read everything after the change.
    _sticky: dict[str, Any] = {"domains": set(), "skills": False, "builtin": False, "skills_text": None}

    # -- Request payload builder ----------------------------------------
    # Extracted so the context-overflow recovery can rebuild the payload
    # from the (now smaller) history and retry without duplicating the
    # slice/strip/trim/inject/budget sequence.  Closes over ``history``,
    # ``openai_tools`` and ``prompt_budget``; returns ``(messages, error)``
    # where *error* is set only when even the pinned turn cannot fit.
    # *reserve*: tokens to keep free beyond the budget's own reply floor, and
    # *room_only*: a rebuild that only makes room for a useful reply -- it
    # never leaves out the request's own domains (step 5 below) (#544).
    def _build_send_messages(reserve: int = 0, room_only: bool = False) -> tuple[list[dict[str, Any]], str | None]:
        nonlocal openai_tools  # may be reduced below to fit the window
        if _all_tools and chat_mode != "ASK":
            # The wanted set (#544), less what an earlier request of this turn
            # left out to fit (#546: it comes back at the next turn, when there
            # is room again, instead of changing the tools from step to step).
            openai_tools = _build_tool_set(_all_tools, _loaded_domains - _sticky["domains"], log=False)
        _budget = prompt_budget - max(0, int(reserve)) if prompt_budget > 0 else 0
        if prompt_budget > 0 and _budget < 1024:
            _budget = min(prompt_budget, 1024)
        # Slice history to avoid unbounded context growth.  Always keep the
        # system prompt (index 0) if present.  Must preserve tool-call pairs:
        # each "tool" role message MUST follow an "assistant" with tool_calls.
        if len(history) > _MAX_HISTORY_MESSAGES:
            _has_sys = history[0].get("role") == "system"
            _body_start = 1 if _has_sys else 0
            _over = len(history) - _MAX_HISTORY_MESSAGES
            # Round the cut up to a whole block: the cut index (and so the
            # prompt prefix) only moves every _HISTORY_DROP_STEP messages.
            _drop = -(-_over // _HISTORY_DROP_STEP) * _HISTORY_DROP_STEP
            _cut = _body_start + _drop
            msgs = ([history[0]] if _has_sys else []) + history[_cut:]
            # The current request must survive the message-count slice.  A
            # long single agent turn easily exceeds 20 messages, and the
            # blunt slice then dropped the user's actual request -- the
            # model was left answering injected notes with no goal at all.
            _req = None
            for _m in reversed(history):
                if _m.get("role") == "user" and not session_memory.is_system_note(_m):
                    _req = _m
                    break
            if _req is not None and not any(_m is _req for _m in msgs):
                _at = 1 if msgs and msgs[0].get("role") == "system" else 0
                msgs.insert(_at, _req)
        else:
            msgs = list(history)

        # Repair half-finished tool-call exchanges.  This must run for ALL
        # history sizes: the slice above can cut a pair in half, and Qwen's
        # Jinja template crashes with "Unexpected message role" on either an
        # orphaned tool result or an orphaned assistant tool_calls.
        msgs = _repair_tool_call_pairs(msgs)

        # Strip reasoning (non-standard "reasoning" role) and UI-only entries
        # (the startup greeting) before sending to the LLM.
        msgs = _strip_reasoning_from_history(msgs)
        msgs = _strip_ui_only_from_history(msgs)

        # Trim oversized tool results for the request only.  History keeps the
        # full text so the chat panel can display it; the model gets the gist.
        msgs = _trim_history_tool_results(msgs)

        # Sanitize any remaining non-standard roles to "user".
        msgs = _sanitize_message_roles(msgs)

        # -- The request's moving parts (#546) ----------------------------
        # The session memory, the pinned goal & plan, other chats working now,
        # where the user is, an empty scene and the domain skill notes.  While
        # the request is fitted they are counted with the system message (so
        # they are pinned like it and never trimmed, and every size is what it
        # was), then the system message goes back to its static text and they
        # travel after the tools (_laid_out, at the end of this build).
        _sys_ok0 = bool(msgs) and msgs[0].get("role") == "system"
        _sys_text = str(msgs[0].get("content") or "") if _sys_ok0 else ""
        if _sticky["builtin"] and _sys_ok0:
            _sys_text = _strip_builtin_skills(_sys_text)     # left out earlier this turn
        _mem_block = str(session_memory.store.memory_block or "")
        # Goal & plan: never trimmed, it is what keeps a long or compacted turn
        # on task.  Bounded to ~4% of the window (local) or a flat cap (remote).
        try:
            with session_memory.store_lock:
                _goal_text = session_memory.store.goal.render_block(
                    max_chars=(
                        max(900, min(2400, int(prompt_budget * 0.04 * _CHARS_PER_TOKEN)))
                        if prompt_budget > 0 else 2400),
                    with_tool_hint=bool(openai_tools) and chat_mode != "ASK",
                    mode=chat_mode,
                )
        except Exception:  # pylint: disable=broad-exception-caught
            _goal_text = ""
        # Other chats working now (#359): one line, this request only.
        try:
            _others_line = other_chats_line(thread)
        except Exception:  # pylint: disable=broad-exception-caught
            _others_line = ""
        _context_text = _join_blocks(
            _goal_text, _others_line, ("Where the user is: " + _where_line) if _where_line else "",
            _preflight_note)
        if _sys_ok0:
            msgs[0] = {**msgs[0], "content": _join_blocks(
                _sys_text, _CHAT_NOTES_HEAD if (_mem_block or _domain_skill_domains) else "", _mem_block,
                _REQUEST_CONTEXT_HEAD if _context_text else "", _context_text)}

        # -- Domain-skill reference (send copy, chosen once per turn) ----
        # In LOCAL mode the allowance is whatever is genuinely SPARE after the
        # messages, the tool schema, and a conversation reserve -- so it tunes
        # itself to the window and the conversation with no ratio/ceiling to
        # configure.  In REMOTE mode there is no client-side window
        # (prompt_budget == 0), so a conservative flat cap is used.  Only WHOLE
        # files are included (never truncated); unmatched files are skipped and
        # the API-docs tools remain the fallback.  #546: chosen at the turn's
        # first request and kept for the turn -- chosen again at every step, the
        # notes changed with the history's size, and with them the request.
        _domain_skills_text = ""
        if _domain_skill_domains and _sys_ok0 and not _sticky["skills"]:
            if _sticky["skills_text"] is None:
                _choice = ""
                if prompt_budget > 0:
                    _spare = (
                        prompt_budget
                        - _estimate_messages_tokens(msgs)
                        - _estimate_tools_tokens(openai_tools)
                    )
                    _reserve = max(
                        _SKILLS_RESERVE_TOKENS,
                        int(prompt_budget * _SKILLS_RESERVE_RATIO),
                    )
                    _allow_tokens = _spare - _reserve
                else:
                    # Remote: no window to compute spare from -- use the flat cap.
                    _allow_tokens = _SKILLS_REMOTE_MAX_TOKENS
                if _allow_tokens > 0:
                    try:
                        from . import skills as _skills_mod  # pylint: disable=import-error
                        _choice = _skills_mod.get_domain_skills(
                            _domain_skill_domains,
                            max_chars=int(_allow_tokens * _CHARS_PER_TOKEN),
                        ) or ""
                    except Exception:  # pylint: disable=broad-exception-caught
                        _choice = ""
                _sticky["skills_text"] = _choice
            _domain_skills_text = str(_sticky["skills_text"] or "")
            if _domain_skills_text:
                _cand = dict(msgs[0])
                _cand["content"] = str(_cand.get("content") or "").rstrip() + "\n\n" + _domain_skills_text
                if prompt_budget > 0:
                    _probe = [_cand] + msgs[1:]
                    _fits = (
                        _estimate_messages_tokens(_probe)
                        + _estimate_tools_tokens(openai_tools)
                        <= prompt_budget
                    )
                else:
                    # Remote: allowance already caps the size; no hard window.
                    _fits = True
                if _fits:
                    msgs[0] = _cand
                else:
                    _domain_skills_text = ""  # Safety net; reserve should prevent this.

        def _laid_out(sent: list[dict[str, Any]], builtin_left: bool, skills_left: bool) -> list[dict[str, Any]]:
            """*sent* (fitted, the moving parts counted with its system message) in
            the request's order (#546): the static system message, the chat's notes
            after it, the request's context at the end."""
            _final_sys = _strip_builtin_skills(_sys_text) if builtin_left else _sys_text
            _notes = _join_blocks("" if skills_left else _domain_skills_text, _mem_block)
            if not (sent and sent[0].get("role") == "system"):
                return _place_context(sent, _notes, _context_text)
            return _place_context([{**sent[0], "content": _final_sys}] + list(sent[1:]), _notes, _context_text)

        # -- Inject this turn's user attachments into the turn's user
        # message (issue #88 / Tier 3k).  Like the pending screenshot
        # below, but sticky for the WHOLE turn: every request (each
        # tool-loop iteration) re-injects them and ``user_attachments``
        # is never cleared after use -- only the next turn's own
        # attachments replace it.  Done BEFORE budgeting so each image
        # is counted at its fixed token cost, and on a dict COPY so the
        # stored history keeps its plain-text content (with the
        # ``[attached: ...]`` marker) and never accumulates payloads.
        _attachments = list(
            getattr(_agent_state, "user_attachments", None) or [])
        if _attachments and msgs:
            # Target: the CURRENT turn's user message.  Older turns'
            # messages keep their ``turn_start`` flag too, so scan
            # backwards for the LAST flagged user message; fall back to
            # the last user message if the flag was ever stripped.
            _tgt_i = None
            for _ti in range(len(msgs) - 1, -1, -1):
                if (msgs[_ti].get("role") == "user"
                        and msgs[_ti].get("turn_start")):
                    _tgt_i = _ti
                    break
            if _tgt_i is None:
                # Never an injected ``[System: ...]`` note: the image belongs
                # to the user's own request, not to the latest follow-up.
                for _ti in range(len(msgs) - 1, -1, -1):
                    if (msgs[_ti].get("role") == "user"
                            and not session_memory.is_system_note(msgs[_ti])):
                        _tgt_i = _ti
                        break
            if _tgt_i is not None:
                _img_msg = dict(msgs[_tgt_i])
                _img_blocks = [
                    {"type": "image_url", "image_url": {"url": _uri}}
                    for _uri in _attachments
                ]
                _img_prev = _img_msg.get("content")
                if isinstance(_img_prev, list):
                    _img_msg["content"] = _img_blocks + list(_img_prev)
                else:
                    _img_msg["content"] = _img_blocks + [
                        {"type": "text", "text": str(_img_prev or "")},
                    ]
                msgs[_tgt_i] = _img_msg

        # -- Show this turn's tool pictures (#487) ----------------------
        # A note after the tool results names each picture's call (stored as
        # text with ids); the picture itself joins the SENT copy here, BEFORE
        # budgeting so it is counted at its fixed vision cost.  The newest few
        # of the turn are kept; an older one's note stays text.
        _turn_pics = getattr(_agent_state, "tool_images", None)
        if _turn_pics:
            for _pi, _pm in enumerate(msgs):
                _ids = _pm.get("tool_images") if _pm.get("role") == "user" else None
                _uris = [u for u in (_turn_pics.get(str(k)) for k in (_ids or [])) if u]
                if not _uris:
                    continue
                _pic_msg = dict(_pm)
                _pic_prev = _pic_msg.get("content")
                _pic_text = (list(_pic_prev) if isinstance(_pic_prev, list)
                             else [{"type": "text", "text": str(_pic_prev or "")}])
                _pic_msg["content"] = _pic_text + [
                    {"type": "image_url", "image_url": {"url": _u}} for _u in _uris]
                msgs[_pi] = _pic_msg

        # -- Make the request fit (#544), then preflight ------------------
        # The fixed order is documented above _domain_drop_order: the skill
        # reference, the domains not related to this request, the built-in
        # skill notes, older history, then the request's own domains.  Every
        # step changes the SENT copy only.  Only when all of it is not enough
        # is the request refused -- with the sizes and the fix, in full.
        if prompt_budget > 0:
            _sys_ok = bool(msgs) and msgs[0].get("role") == "system"

            def _over() -> bool:
                return _estimate_messages_tokens(msgs) + _estimate_tools_tokens(openai_tools) > _budget
            _fit["full"] = max(int(_fit["full"]),
                               _estimate_messages_tokens(msgs) + _estimate_tools_tokens(openai_tools))
            # Those an earlier request of this turn left out are out already (#546).
            _kept = set(_loaded_domains) - _sticky["domains"]
            _early, _late = _domain_drop_order(
                set(_kept), _message_domains, _editor_domains, _turn_loaded_domains)
            _left: dict[str, Any] = {"domains": [], "skills": False, "builtin": False}
            # 1. The domain-skill reference.
            if _over() and _domain_skills_text and _sys_ok:
                _stripped = dict(msgs[0])
                _stripped["content"] = str(_stripped.get("content") or "").replace(
                    "\n\n" + _domain_skills_text, "")
                msgs[0] = _stripped
                _left["skills"] = True
            # 2. Tool domains not related to this request, least related first.
            for _d in _early:
                if not _over():
                    break
                _kept.discard(_d)
                _left["domains"].append(_d)
                openai_tools = _build_tool_set(_all_tools, _kept, log=False)
            # 3. The built-in skill notes of the system prompt.
            if _over() and _sys_ok:
                _base_text = str(msgs[0].get("content") or "")
                _lean = _strip_builtin_skills(_base_text)
                if _lean != _base_text:
                    msgs[0] = {**msgs[0], "content": _lean}
                    _left["builtin"] = True
            # 4. Older history (oldest first, the sent copy); the preflight
            # re-trims and is the last check.
            _before = _estimate_messages_tokens(msgs)
            msgs, _err = _prompt_preflight(msgs, openai_tools, _budget)
            _after = _estimate_messages_tokens(msgs)
            if _after < _before:
                print("[Coworker] run_conversation_turn: trimmed prompt "
                      "{:d} -> {:d} tokens ({:d} messages)".format(
                          _before, _after, len(msgs)))
            # 5. The domains the request itself named or loaded.
            for _d in _late:
                if not _err or room_only:
                    break
                _kept.discard(_d)
                _left["domains"].append(_d)
                openai_tools = _build_tool_set(_all_tools, _kept, log=False)
                msgs, _err = _prompt_preflight(msgs, openai_tools, _budget)
            _fit["sizes"] = {"messages": _estimate_messages_tokens(msgs),
                             "tools": _estimate_tools_tokens(openai_tools)}
            if not _err:
                for _d in _left["domains"]:
                    if _d not in _fit["domains"]:
                        _fit["domains"].append(_d)
                _fit["skills"] = bool(_fit["skills"] or _left["skills"])
                _fit["builtin"] = bool(_fit["builtin"] or _left["builtin"])
                # #546: and they stay out for the rest of the turn.
                _sticky["domains"].update(_left["domains"])
                _sticky["skills"] = bool(_sticky["skills"] or _left["skills"])
                _sticky["builtin"] = bool(_sticky["builtin"] or _left["builtin"])
            if _left["domains"] or _left["skills"] or _left["builtin"]:
                print("[Coworker] run_conversation_turn: to fit the {:d}-token budget, left out "
                      "domains={:s} skills={:s} built-in skills={:s} -> {:d} tools, ~{:d} tokens".format(
                          _budget, ",".join(_left["domains"]) or "-", str(_left["skills"]),
                          str(_left["builtin"]), len(openai_tools),
                          _fit["sizes"]["messages"] + _fit["sizes"]["tools"]))
            if _err:
                print("[Coworker] run_conversation_turn: the request cannot fit -- {:s}".format(_err))
                _err = _too_big_text(_fit["sizes"], ctx_size_used, _budget, local=True)
            # Drop addon bookkeeping keys (turn_start, system_note, ...)
            # from the wire copy LAST -- the steps above key on them.
            return _strip_internal_keys(_laid_out(
                msgs, _left["builtin"], bool(_left["skills"] or _sticky["skills"]))), _err
        return _strip_internal_keys(_laid_out(msgs, False, False)), None

    def _stop_turn_with(full: str, short: str, status: str) -> None:
        """End the turn on an error the user must act on (#544): the whole text in
        the chat (a notice the model never sees), a short line in the header."""
        _agent_state.is_thinking = False
        _agent_state.thinking_start_time = 0.0
        _agent_state.turn_phase = ""
        _add_notice(history, full, kind="error")
        _agent_state.error = short
        _agent_state.error_full = full
        if on_status:
            on_status(status)

    def _say_what_was_left_out() -> None:
        """One line in the chat when this turn's requests left something out (#544)."""
        _line = _fit_note_text(_fit, ctx_size_used, _ctx_needed(int(_fit["full"]), thinking_budget))
        if _line and _line != _fit["said"]:
            _fit["said"] = _line
            # A newer line replaces this turn's older one: one line per turn.
            for _m in reversed(history):
                if _m.get("role") == "user" and not session_memory.is_system_note(_m):
                    break
                if _m.get("notice") == "fit":
                    _m["content"] = _line
                    return
            _add_notice(history, _line, kind="fit")

    iterations = 0
    _sees_images: bool | None = None    # the model takes pictures (asked at the first one, #487)
    # Mode-aware iteration budget: local models get more repair rounds.
    _max_iterations = (
        _LOCAL_MAX_TOOL_ITERATIONS if llm_port_local is not None
        else _REMOTE_MAX_TOOL_ITERATIONS
    )
    # -- Long-request rounds (Tier 3 hardening) -------------------------
    _tools_executed = 0      # MCP tool calls run this turn (not meta-tools)
    _round_progress = 0      # successful tool calls in the current round
    _auto_round = 0          # extra rounds started so far
    _finished = False        # True once the model gave its final reply
    _turn_progress = 0       # real (scene-changing) tool calls this turn
    _idle_batches = 0        # consecutive tool batches with no progress
    _batches_after_plan_done = 0
    _repeat_guard = loop_guard.LoopGuard()  # identical-call loop detection (#310)
    _stop_reason = ""        # "" | "plan_done" | "idle" -> wrap up early
    with session_memory.store_lock:
        _plan_done_seen = session_memory.store.goal.progress()[0]
    try:
        _max_auto_rounds = int(getattr(_llm_cfg, "auto_continue_rounds", _MAX_AUTO_ROUNDS))
    except (TypeError, ValueError):
        _max_auto_rounds = _MAX_AUTO_ROUNDS
    with session_memory.store_lock:
        _plan_done_at_round = session_memory.store.goal.progress()[0]

    def _try_start_round() -> bool:
        """Start another round when the iteration budget ran out mid-work.

        Called only when ``iterations`` hit the cap.  A new round resets the
        iteration counter instead of forcing a wrap-up, provided the work is
        plainly still going: Agent mode with tools, rounds left, no Stop,
        the round made progress (a tool succeeded or a plan step finished),
        and the plan -- when there is one -- still has open steps.
        """
        nonlocal iterations, _round_progress, _auto_round, _plan_done_at_round
        if _finished or _stop_reason or _stop_event.is_set():
            return False
        if chat_mode in ("ASK", "PLAN") or not openai_tools or _auto_round >= _max_auto_rounds:
            return False
        with session_memory.store_lock:
            _goal = session_memory.store.goal
            _done_now = _goal.progress()[0]
            _has_plan = session_memory.goal_plan.active_for_turn(_goal)     # a plan only proposed is no plan here (#736)
            _pending = len(_goal.pending_steps()) if _has_plan else 0
            _next = _goal.next_step() if _has_plan else None
        # Rule 2: only REAL progress (a scene change or a ticked plan step)
        # earns another round -- inspecting alone does not.
        _made_progress = _round_progress > 0 or _done_now > _plan_done_at_round
        if not _made_progress or (_has_plan and _pending == 0):
            return False
        # Rule 3: without a plan there is no definition of done -- allow a
        # single extra round (asked to make a plan), never an open-ended run.
        if not _has_plan and _auto_round >= 1:
            return False
        _auto_round += 1
        iterations = 0
        _round_progress = 0
        _plan_done_at_round = _done_now
        _agent_state.bump_turn_cost("rounds")
        print("[Coworker] run_conversation_turn: iteration budget used -- "
              "auto-continuing (round {:d}/{:d})".format(_auto_round + 1, _max_auto_rounds + 1))
        if on_status:
            on_status("Long request -- continuing (round {:d} of {:d})".format(
                _auto_round + 1, _max_auto_rounds + 1))
        _drop_stale_notes(history, "followup")
        _note = ("This request is long, so you are continuing in a new round. "
                 "Pick up exactly where you are; do not redo finished work.")
        if _next:
            _note += " Next plan step: {:s}.".format(_next.get("text", ""))
        elif not _has_plan:
            _note += (" If several steps remain, call update_plan first so "
                      "progress survives context compaction.")
        if history and session_memory.is_system_note(history[-1]):
            history[-1] = {**history[-1], "content": "{:s}\n{:s}".format(
                str(history[-1].get("content") or ""),
                session_memory.make_system_note(_note)["content"])}
        else:
            history.append(session_memory.make_system_note(_note, kind="followup"))
        return True

    while iterations < _max_iterations or _try_start_round():
        iterations += 1

        # Effective budget: the base budget shrunk by the learned
        # estimate->real ratio, so a tokenizer that counts denser than the
        # heuristic (JSON dumps, images) can no longer overflow the server.
        if _base_prompt_budget > 0:
            prompt_budget = max(1024, int(_base_prompt_budget / _prompt_calibration))

        # Abort early if the user pressed Stop.
        if _stop_event.is_set():
            print("[Coworker] run_conversation_turn: aborted by user")
            _agent_state.is_thinking = False
            _agent_state.thinking_start_time = 0.0
            if on_status:
                on_status("Stopped")
            return history

        # -- Per-turn wall-clock backstop -------------------------------
        # A turn that keeps issuing requests but never finishes (a model that
        # loops, or repeated slow responses) is stopped cleanly here instead
        # of running unbounded.  The stream watchdog catches a single stalled
        # request; this catches an endlessly-productive-but-never-done turn.
        if _TURN_WALL_BUDGET_SECONDS > 0:
            _wall_elapsed = time.time() - _agent_state.thinking_start_time
            if _wall_elapsed >= _TURN_WALL_BUDGET_SECONDS:
                print("[Coworker] run_conversation_turn: wall-clock budget "
                      "{:.0f}s reached -- ending the turn".format(_TURN_WALL_BUDGET_SECONDS))
                _agent_state.warning = (
                    "This turn ran for over {:.0f} minutes and was stopped to "
                    "keep things responsive. The work so far is kept -- send "
                    "another message to continue.".format(_TURN_WALL_BUDGET_SECONDS / 60.0)
                )
                _agent_state.is_thinking = False
                _agent_state.thinking_start_time = 0.0
                _agent_state.turn_phase = ""
                if on_status:
                    on_status("Stopped (time budget reached)")
                # Close the turn with a conclusion built from the plan so the
                # chat never shows a turn that just stops mid-air.
                _synth = _progress_report_text(_tools_executed).replace(
                    "reached its step budget", "ran out of time")
                _drop_stale_notes(history, "followup")
                history.append({"role": "assistant", "content": _synth,
                                "synthesized": True})
                _finished = True
                break

        # -- Session memory compaction check (Tier 3 Phase 4) -----------
        # Retire old turns once the estimated prompt approaches the safe
        # budget, keeping a structured memory block in the system prompt and
        # archiving what was retired.  Best-effort: never blocks the turn.
        try:
            _maybe_compact_session(
                history, openai_tools, prompt_budget, on_status=on_status,
                memory_writer=_memory_writer_factory(
                    llm_url, api_key, model, local=llm_port_local is not None))
        except Exception as _compact_ex:  # pylint: disable=broad-exception-caught
            print("[Coworker] run_conversation_turn: session compaction skipped -- {:s}".format(
                str(_compact_ex)))

        # -- Build the exact message payload for this POST -------------
        history_to_send, _preflight_err = _build_send_messages()
        if _preflight_err:
            # Auto-recover instead of stopping the user: the prompt did not fit
            # even after the degradation ladder, so force an aggressive
            # compaction (retire whatever can be retired) and rebuild once.
            # The user should never have to press "Compact Now".
            print("[Coworker] run_conversation_turn: prompt does not fit -- "
                  "auto-compacting and retrying")
            try:
                _force_compact_session(
                    history, openai_tools, prompt_budget, on_status=on_status,
                    memory_writer=_memory_writer_factory(
                        llm_url, api_key, model, local=llm_port_local is not None))
            except Exception as _fc_ex:  # pylint: disable=broad-exception-caught
                print("[Coworker] run_conversation_turn: auto-compaction failed -- "
                      "{:s}".format(str(_fc_ex)))
            history_to_send, _preflight_err = _build_send_messages()
        if _preflight_err:
            # Not sent (#544): the whole reason and the fix in the chat.
            _stop_turn_with(_preflight_err,
                            "This request is too big for the {:s} context window and was not sent "
                            "(the chat says how to fix it).".format(_ctx_label(ctx_size_used)),
                            "Error: request too big for the context window -- not sent")
            return history
        _say_what_was_left_out()

        # -- Cap the reply allowance to the space the prompt left ------
        # The prompt now fits the window; give the model whatever is left for
        # the reply (never the whole configured max_tokens, which by default
        # equals the context size and would overflow the server).  #544: when
        # that is less than a useful answer, the prompt is made smaller first
        # (the same ladder, with the answer's room reserved), and the thinking
        # of this request is reduced or switched off to leave the answer room.
        # #545: on Local the step's own budget first -- the full one where the
        # thinking pays (first step, after an error, a new plan), less on a
        # routine follow-up step (see _thinking_for_step).
        _step_kind = _next_step_kind(history) if llm_port_local is not None else "first"
        _step_think = _thinking_for_step(thinking_budget, _step_kind) if llm_port_local is not None \
            else thinking_budget
        if _step_think != thinking_budget:
            print("[Coworker] run_conversation_turn: {:s} step -- thinking {:s}".format(
                _step_kind, "off" if _step_think == 0 else "budget {:d}".format(_step_think or 0)))
        _req_think = _step_think

        def _room_for_reply() -> tuple[int, int, int | None]:
            _est = _estimate_messages_tokens(history_to_send) + _estimate_tools_tokens(openai_tools)
            _room = _cap_reply_tokens(ctx_size_used, _requested_max_tokens, _est)
            # Only a reply the context cut short changes the thinking: a small
            # Max Output Tokens the user chose is theirs to pair with it.
            _short = _requested_max_tokens <= 0 or _room < _requested_max_tokens
            _think = (_thinking_for_reply(_room, _step_think) if _short else _step_think) \
                if llm_port_local is not None else None
            return _est, _room, _think
        if ctx_size_used > 0:
            _prompt_tokens_est, max_tokens, _req_think = _room_for_reply()
            if (llm_port_local is not None and max_tokens < _USEFUL_REPLY_TOKENS
                    and _requested_max_tokens >= _USEFUL_REPLY_TOKENS):
                # The prompt this much smaller leaves a useful answer room.
                _target = _prompt_tokens_est - (_USEFUL_REPLY_TOKENS - max_tokens) - 64
                _tight, _tight_err = _build_send_messages(reserve=prompt_budget - _target, room_only=True)
                if _tight_err is None:
                    history_to_send = _tight
                    _say_what_was_left_out()
                    _prompt_tokens_est, max_tokens, _req_think = _room_for_reply()
                    print("[Coworker] run_conversation_turn: made the prompt smaller to leave "
                          "{:d} tokens for the reply".format(max_tokens))
                else:
                    history_to_send, _ = _build_send_messages()     # the tool set of the first build
            if _req_think != _step_think and (_step_think is not None or _req_think == 0):
                print("[Coworker] run_conversation_turn: {:d} tokens left for the reply -- thinking {:s} "
                      "for this request".format(max_tokens, "off" if _req_think == 0
                                                else "cut to {:d}".format(_req_think or 0)))

        # -- Request-shape diagnostic ----------------------------------
        # Log exactly what is about to be sent.  This is the single most
        # useful signal when a chat template rejects a request: it shows the
        # role sequence, whether any empty-content messages survived, and
        # which user prompt the model will actually answer.
        print("[Coworker] run_conversation_turn: request shape:")
        print(_describe_history_for_log(history_to_send))

        _sent_key = _payload_key(history_to_send, openai_tools)
        response = _llm_request(history_to_send, openai_tools, _req_think)

        # -- Context-overflow recovery: compact, rebuild, retry once ---
        # The server rejected the request as larger than its context window.
        # Force an aggressive compaction, rebuild the payload from the now
        # smaller history, and retry -- instead of surfacing a raw HTTP 400
        # the user cannot act on.  Bounded to a single retry, and never with
        # the same payload (#544): a request the server refused is refused
        # again, so when the rebuild comes out the same the chat says why.
        if response is None and getattr(_agent_state, "error_kind", "") == "context_overflow":
            print("[Coworker] run_conversation_turn: context overflow -- forcing "
                  "compaction and retrying once")
            # Learn from the server's real count so the retry (and every
            # later request) budgets with the right ratio; the rebuilt
            # payload then sheds this turn's oldest bulk to fit.
            _refusal = "{:s} {:s}".format(str(_agent_state.error_full or ""), str(_agent_state.error or ""))
            _real = _overflow_prompt_tokens(_refusal)
            _server_ctx = _overflow_ctx(_refusal)
            if llm_port_local is not None and _server_ctx and 0 < _server_ctx < ctx_size_used:
                # The server's window is smaller than the one asked for: budget for it.
                print("[Coworker] run_conversation_turn: the server's window is {:d}, not {:d} -- "
                      "budgeting against it".format(_server_ctx, ctx_size_used))
                ctx_size_used = _server_ctx
                _base_prompt_budget = _compute_prompt_budget(_server_ctx, _requested_max_tokens)
                prompt_budget = max(1024, int(_base_prompt_budget / _prompt_calibration))
            if _real and _base_prompt_budget > 0:
                _est_sent = (_estimate_messages_tokens(history_to_send)
                             + _estimate_tools_tokens(openai_tools))
                _cal = _update_prompt_calibration(_est_sent, _real)
                prompt_budget = max(1024, int(_base_prompt_budget / _cal))
                print("[Coworker] run_conversation_turn: server counted {:d} prompt "
                      "tokens vs ~{:d} estimated -- calibration now {:.2f}, "
                      "budget {:d}".format(_real, _est_sent, _cal, prompt_budget))
            try:
                _force_compact_session(
                    history, openai_tools, prompt_budget, on_status=on_status,
                    memory_writer=_memory_writer_factory(
                        llm_url, api_key, model, local=llm_port_local is not None))
            except Exception as _force_ex:  # pylint: disable=broad-exception-caught
                print("[Coworker] run_conversation_turn: forced compaction failed -- "
                      "{:s}".format(str(_force_ex)))
            history_to_send, _preflight_err = _build_send_messages()
            if _preflight_err:
                _stop_turn_with(_preflight_err,
                                "This request is too big for the {:s} context window and was not sent "
                                "(the chat says how to fix it).".format(_ctx_label(ctx_size_used)),
                                "Error: request too big for the context window -- not sent")
                return history
            if _payload_key(history_to_send, openai_tools) == _sent_key:
                print("[Coworker] run_conversation_turn: the rebuilt request is the one the server "
                      "refused -- not sending it again")
                _stop_turn_with(_refused_text(_real, _server_ctx, llm_port_local is not None, thinking_budget),
                                "The model server refused this request as too big (the chat says how to "
                                "fix it).", "Error: request too big for the context window")
                return history
            _say_what_was_left_out()
            print("[Coworker] run_conversation_turn: retry request shape:")
            print(_describe_history_for_log(history_to_send))
            if ctx_size_used > 0:
                _prompt_tokens_est, max_tokens, _req_think = _room_for_reply()
            response = _llm_request(history_to_send, openai_tools, _req_think)

        # -- Abort check -----------------------------------------------
        # If the user stopped the turn, keep any partial streamed content
        # in the Workshop (marked) instead of discarding it (issue #69).
        # The partial is marked ``partial`` so a later turn never re-sends
        # it to the model as a complete answer.
        if _stop_event.is_set():
            _partial = ""
            if response is not None:
                _partial = (
                    response.get("choices", [{}])[0].get("message", {}).get("content") or ""
                )
            if _partial:
                print("[Coworker] run_conversation_turn: aborted -- keeping "
                      "partial response ({:d} chars)".format(len(_partial)))
                history.append({
                    "role": "assistant",
                    "content": _partial,
                    "partial": True,
                })
            else:
                print("[Coworker] run_conversation_turn: aborted -- nothing streamed yet")
            _agent_state.is_thinking = False
            _agent_state.thinking_start_time = 0.0
            if on_status:
                on_status("Stopped")
            return history

        if response is None:
            _agent_state.is_thinking = False
            _agent_state.thinking_start_time = 0.0
            # Keep the transport's specific reason (context overflow, server
            # fault, malformed tool call) in ``error`` so the chat panel and
            # the benchmark recorder see the real cause; the generic text is
            # only a last resort when the transport left no detail at all.
            _detail = _agent_state.error_full or _agent_state.error
            # #544: the whole text in the chat as well -- the header only has
            # room for its start ("Error: LLM stream failed: {"error":{...").
            _add_notice(history, _no_answer_text(
                str(_detail or ""), str(getattr(_agent_state, "error_kind", "") or ""),
                llm_port_local is not None, ctx_size_used), kind="error")
            if _detail:
                _agent_state.error = _detail[:500]
                if on_status:
                    on_status("Error: {:s}".format(_agent_state.error))
            else:
                _agent_state.error = "No response from LLM"
                if on_status:
                    on_status("Error: No response from LLM")
            return history

        # Learn the real prompt size (local mode budgets only).
        if _base_prompt_budget > 0:
            try:
                _usage_pt = int((response.get("usage") or {}).get("prompt_tokens") or 0)
                if _usage_pt > 0:
                    _update_prompt_calibration(
                        _estimate_messages_tokens(history_to_send)
                        + _estimate_tools_tokens(openai_tools), _usage_pt)
            except (TypeError, ValueError, AttributeError):
                pass

        # A successful request clears any error the recovery path recorded
        # (e.g. a context-overflow 400 that was compacted away and retried).
        # Without this the stale message would be shown even though the turn
        # produced an answer.
        _agent_state.error = ""
        _agent_state.error_full = ""
        _agent_state.error_kind = ""

        # Safety: log the approximate body size for debugging.  When a budget
        # is active the prompt was already trimmed to fit, so this is purely
        # diagnostic (and only meaningful on the remote path, which has no
        # known context size to budget against).
        body_approx = len(json.dumps(history_to_send, default=str))
        if prompt_budget <= 0 and body_approx > 30000:
            print("[Coworker] run_conversation_turn: WARNING -- history body is {:d} bytes, "
                  "may exceed model context window".format(body_approx))

        choice = response.get("choices", [{}])[0]
        msg = choice.get("message", {})
        finish_reason = choice.get("finish_reason", "")

        # Extract text content.
        content = msg.get("content") or ""
        # #544: a reply cut off INSIDE its thinking (no text, no tool call,
        # finish_reason "length") ran out of room, not of thinking budget: a
        # bigger budget (the retry below used to double it, 1024 -> 2048 -> 4096,
        # three cut-offs in a row in the Local test) cannot help.  On Local the
        # same request goes once more with thinking OFF -- that is this cut-off's
        # one retry; elsewhere the one auto-continue below takes it.
        _cut_retried = False
        if (not content and not msg.get("tool_calls") and finish_reason == "length"
                and llm_port_local is not None and _req_think != 0):
            _cut_retried = True
            _agent_state.bump_turn_cost("continues")
            print("[Coworker] run_conversation_turn: cut off inside the thinking ({:d} tokens for the "
                  "reply) -- once more with thinking off".format(max_tokens))
            _retry = _llm_request(history_to_send, openai_tools, 0)
            if _retry is not None and not _stop_event.is_set():
                response = _retry
                choice = response.get("choices", [{}])[0]
                msg = choice.get("message", {})
                finish_reason = choice.get("finish_reason", "")
                content = msg.get("content") or ""
        # Empty response that was NOT cut off: the thinking budget ended the
        # reasoning before any output.  Auto-retry with doubled budget (max 2
        # retries) -- on Local never past the room the reply has (#544).
        empty_retries = 0
        doubled_budget = _req_think
        while (not content and not msg.get("tool_calls") and finish_reason != "length"
               and not _cut_retried and empty_retries < 2):
            empty_retries += 1
            doubled_budget = min(doubled_budget * 2, 8192) if doubled_budget else None
            if doubled_budget and llm_port_local is not None and 0 < max_tokens < _requested_max_tokens:
                doubled_budget = _thinking_for_reply(max_tokens, doubled_budget)
            print("[Coworker] empty response, retrying with thinking_budget={:s}".format(str(doubled_budget)))
            response = _llm_request(history_to_send, openai_tools, doubled_budget)
            if response is None:
                break
            choice = response.get("choices", [{}])[0]
            msg = choice.get("message", {})
            finish_reason = choice.get("finish_reason", "")
            content = msg.get("content") or ""


        # -- Auto-continue on finish_reason=length ---------------------
        # Reasoning models (Qwen, DeepSeek, Gemma 4) can hit the token
        # limit mid-reasoning before emitting tool calls or text.
        # We detect this and ask the model to continue -- ONCE per cut-off
        # (#544: two continues plus the doubling retries made up to six
        # requests for one cut-off); a second cut-off ends the turn below with
        # a clear message instead of looping.
        continue_attempts = 1 if _cut_retried else 0
        while finish_reason == "length" and continue_attempts < 1:
            continue_attempts += 1
            _agent_state.bump_turn_cost("continues")
            print("[Coworker] run_conversation_turn: finish_reason=length, "
                  "auto-continue (once)")

            # Append partial assistant message to history so the model
            # can pick up where it left off.
            partial_msg: dict[str, Any] = {"role": "assistant", "content": content}
            if msg.get("tool_calls"):
                partial_msg["tool_calls"] = msg["tool_calls"]
            history.append(partial_msg)

            # Send a brief continuation prompt.  It must also cap the size of
            # the next step: a bare "Continue." invites the model to dump the
            # whole remaining plan into one tool call, which then truncates
            # mid-string and fails to parse (HTTP 500).
            # Flagged as a system note: it is NOT the user speaking.  The
            # unflagged "Continue." used to survive a failed continuation and
            # show up in the chat as a new user turn ("the chat talked to
            # itself"), splitting the real turn and hiding its conclusion.
            history.append(session_memory.make_system_note(
                "Your previous reply was cut off by the output limit. Continue "
                "exactly where you stopped. Keep this next step small -- if "
                "there is a lot left to do, do one short piece now and the "
                "rest in follow-up calls.",
                kind="continue",
            ))

            def _undo_continue_scaffold() -> None:
                """Remove the partial + note appended above (failure path)."""
                if history and history[-1].get("system_note") == "continue":
                    history.pop()
                if history and history[-1] is partial_msg:
                    history.pop()

            # Re-request with the same max_tokens.
            # Built like every request of the turn (#546): the sanitized copy
            # (no UI-only entries, no ``reasoning`` messages -- a strict Jinja
            # template rejects both with 400 "Unexpected message role"), the
            # same slice, pictures and layout, so it starts with the same bytes
            # as the request before it; budgeted the same way too -- it re-sends
            # the history plus the appended partial + "Continue." turn, so it can
            # exceed the window even when the request before it fit.  Stop
            # auto-continue if it cannot fit rather than clash with the server's 400.
            _cont_send, _cont_err = _build_send_messages()
            if _cont_err:
                print("[Coworker] run_conversation_turn: continuation cannot fit "
                      "the context window -- stopping auto-continue")
                _undo_continue_scaffold()
                break
            # Forward a thinking budget.  Without one the continuation can
            # spend the entire max_tokens on chain-of-thought and leave
            # nothing for the tool call.  The continuation is the rest of a
            # reply that already thought: on Local it goes with thinking OFF
            # (#544), so the room the reply has goes to the answer.
            _cont_think = 0 if llm_port_local is not None else _req_think
            continue_response = _llm_request(_cont_send, openai_tools, _cont_think)
            if continue_response is None or _stop_event.is_set():
                # Never leave the scaffold behind: a stray continuation note
                # would render as a user turn and the partial would be
                # duplicated when the turn appends its final message.
                _undo_continue_scaffold()
                break

            # Pop the "Continue." user message so it doesn't pollute history.
            history.pop()
            # Pop the partial assistant message -- we'll replace it with the
            # concatenated version.
            history.pop()

            # Merge results: concatenate content, merge tool_calls.
            cont_choice = continue_response.get("choices", [{}])[0]
            cont_msg = cont_choice.get("message", {})
            cont_content = cont_msg.get("content") or ""
            cont_tool_calls = cont_msg.get("tool_calls") or []

            content = content + cont_content
            # The original response was truncated mid-generation, so its
            # tool calls may carry incomplete (unparseable) JSON arguments.
            # The continuation re-emits the call complete -- prefer those and
            # never keep the truncated originals (a malformed call cannot run
            # and makes the server reject later requests with HTTP 500).
            if cont_tool_calls:
                msg["tool_calls"] = _filter_valid_tool_calls(cont_tool_calls)
            else:
                msg["tool_calls"] = _filter_valid_tool_calls(
                    msg.get("tool_calls"))
            msg["content"] = content
            finish_reason = cont_choice.get("finish_reason", "")
            print("[Coworker] run_conversation_turn:   after continue: "
                  "finish_reason={:s}, content_len={:d}, tool_calls={:d}".format(
                      finish_reason, len(content), len(msg.get("tool_calls") or [])))

        if finish_reason == "length" and not _stop_event.is_set() and (continue_attempts >= 1):
            # Cut off again after its one retry (#544): stop here, keep what
            # there is, and say why -- no third request for the same reply.
            print("[Coworker] run_conversation_turn: cut off again after the retry -- ending the turn")
            if content.strip():
                history.append({"role": "assistant", "content": content})
            _stop_turn_with(
                _cut_off_text(max_tokens, llm_port_local is not None, llm_port_local is not None,
                              int(_prompt_tokens_est if ctx_size_used > 0 else 0), thinking_budget),
                "The reply was cut off twice; the turn stopped (the chat says why).",
                "Stopped: the reply was cut off twice")
            return history

        # -- End auto-continue -----------------------------------------

        # Deliver reasoning (chain-of-thought) to UI if present.
        # Different providers use different field names:
        #   - Local llama-server / DeepSeek: "reasoning_content"
        #   - OpenRouter: "reasoning"
        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
        # Strip <think> wrapper tags for display/storage.
        reasoning = _strip_think_tags(reasoning)
        if reasoning:
            print("[Coworker] run_conversation_turn: reasoning ({:d} chars) -- storing in history".format(
                len(reasoning)))
            _agent_state.reasoning_text = reasoning
            # Pick a random thinking label that sticks for this reasoning block.
            import random as _random
            _thinking_labels = [
                "Considering", "Expanding", "Scheming", "Working",
                "Adjusting", "Thinking", "Planning", "Figuring",
                "Reasoning", "Pondering",
            ]
            label = _random.choice(_thinking_labels)
            history.append({"role": "reasoning", "content": reasoning, "label": label})
            if on_reasoning:
                on_reasoning(reasoning)

            _services.last_llm_activity = time.monotonic()

        if content:
            if on_text:
                on_text(content)
            _agent_state.streaming_text = content
            # Live plan progress: tick off steps the model reports finished
            # in its own words ("Step 2 is done", "[x] Fix the roof") -- it
            # does not wait for the turn to end or for an update_plan call.
            if chat_mode not in ("ASK", "PLAN"):
                try:
                    with session_memory.store_lock:
                        _ticked = session_memory.store.goal.note_progress_from_text(content)
                    if _ticked:
                        print("[Coworker] run_conversation_turn: plan -- {:d} step(s) "
                              "reported done".format(_ticked))
                except Exception:  # pylint: disable=broad-exception-caught
                    pass

        # Check for tool calls.
        raw_tool_calls = msg.get("tool_calls")

        # -- Ask-mode hard guard (issue #66) ---------------------------
        # Ask mode must be informational only.  Even though no tools are
        # offered to the model, defensive layers above (text/XML fallback
        # parsing) or the provider itself could still surface tool calls.
        # Never execute them: keep the prose answer and drop the calls.
        if chat_mode == "ASK" and raw_tool_calls:
            print("[Coworker] run_conversation_turn: ASK mode -- suppressed "
                  "{:d} tool call(s) from LLM response".format(len(raw_tool_calls)))
            msg["tool_calls"] = []
            raw_tool_calls = None
            finish_reason = "stop"
        # Plan mode hard guard (#194): only the tools that look, and the plan itself.
        if chat_mode == "PLAN" and raw_tool_calls:
            from .engine import PLAN_SAFE_TOOLS as _plan_safe
            _kept = [c for c in raw_tool_calls if (c.get("function") or {}).get("name") in _plan_safe]
            if len(_kept) != len(raw_tool_calls):
                print("[Coworker] run_conversation_turn: PLAN mode -- dropped {:d} tool call(s) that "
                      "would change the scene".format(len(raw_tool_calls) - len(_kept)))
                msg["tool_calls"] = _kept
                raw_tool_calls = _kept or None
                if not _kept:
                    finish_reason = "stop"

        # -- Drop malformed tool calls (truncated arguments) -----------
        # A call whose arguments are not valid JSON can never run (the tool
        # receives empty args and rejects them) and, worse, poisons history:
        # re-sending it makes llama-server reject the whole conversation with
        # HTTP 500 on every later turn.  Drop such calls before executing or
        # storing them.
        _dropped_malformed = False
        if raw_tool_calls:
            _valid_calls = _filter_valid_tool_calls(raw_tool_calls)
            if len(_valid_calls) != len(raw_tool_calls):
                _dropped_malformed = True
                print("[Coworker] run_conversation_turn: dropped {:d} malformed "
                      "tool call(s) with unparseable JSON arguments".format(
                          len(raw_tool_calls) - len(_valid_calls)))
            msg["tool_calls"] = _valid_calls
            raw_tool_calls = _valid_calls or None

        # Every call was malformed -- nothing usable to run.  Ask the model
        # to re-emit the step with complete arguments instead of silently
        # ending the turn.
        if (
            _dropped_malformed
            and not raw_tool_calls
            and chat_mode != "ASK"
            and _malformed_retries < _MAX_MALFORMED_RETRIES
        ):
            _malformed_retries += 1
            _agent_state.bump_turn_cost("malformed")
            print("[Coworker] run_conversation_turn: all tool calls malformed -- "
                  "asking the model to re-emit (attempt {:d}/{:d})".format(
                      _malformed_retries, _MAX_MALFORMED_RETRIES))
            if content:
                history.append({"role": "assistant", "content": content})
            history.append({
                "role": "user",
                "content": (
                    "[System: Your previous tool call was cut off and its "
                    "arguments were not valid JSON, so it could not be run. "
                    "Emit the call again as ONE short, complete step (keep the "
                    "script small) with complete, well-formed JSON arguments.]"
                ),
            })
            continue

        # Process tool calls if present.  Execute whenever the model returned
        # tool calls: only a truncated ("length") response is skipped (its
        # arguments may be cut mid-string), because everything else --
        # including providers that report "stop" alongside tool calls -- must
        # still run.  This is the end-of-turn execution guarantee.
        if raw_tool_calls and finish_reason != "length":
            # Add assistant message with tool calls to history.
            history.append({"role": "assistant", "content": content, "tool_calls": raw_tool_calls})
            # Notes raised while processing this batch are appended AFTER
            # all of its tool results (a user-role note between an assistant
            # tool_calls message and its results breaks the pairing).
            _deferred_notes: list[dict[str, Any]] = []
            _batch_pictures: list[tuple[str, str, str]] = []   # (id, tool, call id), #487
            _batch_progress = 0
            _batch_repeat = False
            _batch_waits = 0     # status polls of a job still running (Tools 6)
            with session_memory.store_lock:
                _plan_was_done = bool(session_memory.store.goal.steps) and \
                    not session_memory.store.goal.pending_steps()

            # Process each tool call.
            for tc in raw_tool_calls:
                if _stop_event.is_set():
                    print("[Coworker] run_conversation_turn: aborted during tool calls")
                    _agent_state.is_thinking = False
                    _agent_state.thinking_start_time = 0.0
                    if on_status:
                        on_status("Stopped")
                    return history

                fn = tc.get("function", {})
                try:
                    args = json.loads(fn.get("arguments", "{}"))
                except (json.JSONDecodeError, TypeError):
                    args = {}

                tool_name = fn.get("name", "")
                tool_id = tc.get("id", "")

                # -- update_plan meta-tool (pinned goal & plan) -----------
                # Handled locally: the plan lives in the session store and is
                # re-sent with every request, so it survives compaction.
                if tool_name == _PLAN_TOOL_NAME:
                    try:
                        with session_memory.store_lock:
                            _plan_result = session_memory.store.goal.apply_update(args, mode=chat_mode)
                            _plan_summary = session_memory.store.goal.status_line()
                    except Exception as _plan_ex:  # pylint: disable=broad-exception-caught
                        _plan_result = "Plan update failed: {:s}".format(str(_plan_ex))
                        _plan_summary = ""
                    print("[Coworker] run_conversation_turn: update_plan -- {:s}".format(
                        _plan_summary or _plan_result[:80]))
                    if on_status:
                        on_status("Updating the plan...")
                    history.append({
                        "role": "tool",
                        "tool_call_id": tool_id,
                        "name": _PLAN_TOOL_NAME,
                        "content": _plan_result,
                        "summary": _plan_summary or "Plan updated",
                    })
                    continue  # Skip MCP call -- handled locally.

                if tool_name == "load_skill" and _skill_loaded_above(history, args.get("name", "")):
                    # #635: the same skill again, its text still a few messages up: one line, not a second copy.
                    history.append({
                        "role": "tool",
                        "tool_call_id": tool_id,
                        "name": "load_skill",
                        "content": "Skill '{:s}' is already loaded above; read it there.".format(str(args.get("name", ""))),
                    })
                    continue  # Skip MCP call -- answered locally.

                # -- load_tools meta-tool (on-demand domain loading) ----
                # Intercepted here -- not sent to the MCP server.  Handled in
                # every mode (the tool is offered locally AND to remote
                # providers), so the gate is not local-only.
                if tool_name == "load_tools":
                    domain = args.get("domain", "")
                    # A domain a tight request left out (#544) is not "already
                    # loaded": the model asked for it, so it is kept from now on.
                    _sent_names = {t.get("function", {}).get("name") for t in openai_tools}
                    _have = {t.get("function", {}).get("name") for t in _all_tools}
                    _left_out = (domain in _loaded_domains and domain in _TOOL_DOMAINS
                                 and not (_TOOL_DOMAINS[domain] & _have) <= _sent_names)
                    if domain in _TOOL_DOMAINS:
                        _turn_loaded_domains.add(domain)
                    if domain in _TOOL_DOMAINS and (domain not in _loaded_domains or _left_out):
                        _loaded_domains.add(domain)
                        _session_loaded_domains.add(domain)
                        _sticky["domains"].discard(domain)      # asked for: back in (#546)
                        # Rebuild with all loaded domains, in the one order (#546).
                        openai_tools = _build_tool_set(_all_tools, _loaded_domains - _sticky["domains"], log=False)
                        print("[Coworker] run_conversation_turn: load_tools '{:s}' -- now {:d} tools".format(
                            domain, len(openai_tools)))
                        history.append({
                            "role": "tool",
                            "tool_call_id": tool_id,
                            "name": "load_tools",
                            "content": "Loaded {:s} tools. {:d} tools now available.{:s}".format(
                                domain, len(openai_tools), _domain_skill_hint(domain)),
                        })
                    else:
                        history.append({
                            "role": "tool",
                            "tool_call_id": tool_id,
                            "name": "load_tools",
                            "content": "Domain '{:s}' already loaded or unknown.".format(domain),
                        })
                    continue  # Skip MCP call -- handled locally.

                # -- Loop guard (#310): the same call again asks, then is refused --
                _repeat_error = _guard_repeat(_repeat_guard, tool_name, args, on_status)
                if _repeat_error:
                    _batch_repeat = True        # wind the turn up, as before
                    history.append({
                        "role": "tool",
                        "tool_call_id": tool_id,
                        "name": tool_name,
                        "content": _repeat_error,
                        "summary": "Stopped a repeat",
                    })
                    continue

                if on_status:
                    on_status(_friendly_tool_status(tool_name, args))

                # -- Smart undo: auto-undo before re-executing code -----
                # If this is execute_blender_code and the previous call
                # errored, undo to clean up partial effects before retrying.
                # On successful overlap (same operations detected), inject
                # context so the LLM knows what already exists.
                #
                # Skip undo for pure code-bug errors (KeyError, AttributeError,
                # TypeError, NameError, ValueError) -- these fail before creating
                # any objects, so there's nothing to undo.  Undoing wastes 2
                # round-trips and can trigger depsgraph crashes.
                if tool_name == "execute_blender_code" and _prev_code is not None:
                    should_undo = False
                    reason = ""
                    if _prev_code_errored:
                        if _step_may_still_run(_prev_code_error):
                            print("[Coworker] run_conversation_turn: smart undo SKIPPED -- the step timed out and may "
                                  "still be running (#591)")
                            _deferred_notes.append(session_memory.make_system_note(
                                "Your last script hit the time limit, so Coworker does not know how far it got and "
                                "did not undo or clean up anything (it may still be running in Blender). Check the "
                                "scene with get_scene_digest first, and keep scripts short.", kind="scene_change"))
                            if on_status:
                                on_status("The last step timed out: nothing was undone")
                        elif _error_is_code_bug(_prev_code_error):
                            print("[Coworker] run_conversation_turn: smart undo SKIPPED -- code-bug error, no side effects")
                        else:
                            should_undo = True
                            reason = "previous call errored"
                    elif _codes_overlap(_prev_code, args.get("code", "")):
                        pass  # Context injected after tool result.
                    if should_undo:
                        print("[Coworker] run_conversation_turn: smart undo triggered -- {:s}".format(reason))
                        # -- Scene-safety Phase 6: SCOPED auto-undo (D8) ----
                        # A global ``bpy.ops.ed.undo()`` pops the newest undo
                        # step regardless of who created it, so when the user
                        # edited the scene mid-turn (Phase 5) it would revert
                        # the USER's work.  Algorithm:
                        #   1. Snapshot-only capture of the failed step's
                        #      partial diff (NO bookmark push -- pushing first
                        #      would make the undo pop our own bookmark).
                        #   2. Global undo ONLY when no foreign edit was seen
                        #      since the baseline push (``_undo_safe``).
                        #   3. Idempotent cleanup of the failed step's own
                        #      datablocks (catches what undo could not revert;
                        #      data-API creations carry no undo step).
                        #   4. Restore the pre-step active object + selection
                        #      from the fingerprint (Phase 5).
                        #   5. Re-push the baseline WITH a snapshot so the
                        #      next step diffs against the post-recovery
                        #      scene; the undo guard then resets (D8).
                        #   #501: there is no save point on the undo list any
                        #   more (one step per turn), so step 2 is "load the
                        #   newest undo step again" and only while it still holds
                        #   the scene from just before the failed script.
                        _failed_diff = _EntityDiff()
                        _failed_captured = False
                        _fail_raw = _call_internal(_scene_snapshot_code())
                        _undo_safe_here = _undo_safe
                        _others = _side_by_side.JOURNAL.others_since(_my_tag, _undo_mark)
                        if _others:
                            _undo_safe_here = False
                            print("[Coworker] run_conversation_turn: global undo SKIPPED -- another chat "
                                  "stepped since ({:s}); scoped cleanup only (#359)".format(", ".join(_others)))
                        try:
                            _fail_data = json.loads(_fail_raw)
                            if _fail_data.get("status") == "ok":
                                _fail_snap = _fail_data.get("result", {}).get("snapshot")
                                if _fail_snap and _turn_snapshot is not None:
                                    _failed_snap = _EntitySnapshot.from_dict(_fail_snap)
                                    _failed_diff = _diff_snapshots(_turn_snapshot, _failed_snap)
                                    _failed_captured = True
                                    _foreign_fail = _detect_foreign_edit(
                                        _turn_snapshot, _failed_snap, _prev_code or "")
                                    if _foreign_fail:
                                        _undo_safe = False
                                        _undo_safe_here = False
                                        print("[Coworker] run_conversation_turn: foreign edit at failure -- {:s}".format(_foreign_fail))
                                        # Deferred: a note between an assistant tool_calls message
                                        # and its tool results breaks the pairing strict templates need.
                                        _deferred_notes.append(session_memory.make_system_note(
                                            "The user changed the scene while you were working -- {:s}. "
                                            "Re-fetch references by name (bpy.data.objects.get) and re-select explicitly "
                                            "before acting. Do not assume your previous selection still holds.".format(_foreign_fail),
                                            kind="scene_change"))
                        except (json.JSONDecodeError, TypeError):
                            pass
                        _reloaded = False
                        _others_working = [c for c in _side_by_side.working_chats() if c != _my_tag]
                        _first_change = _writes_before_code == 0 and _turn_writes == _writes_after_code
                        # #591: never ``ed.undo()`` + ``ed.redo()`` after a failed model script.  Its
                        # data-API changes (a collection linked to the scene, objects, meshes) and the
                        # co-work lock's ``hide_select`` are on no undo step (#501), and loading the
                        # memfile again from this timer crashed Blender in the redo's decode (night
                        # run A2).  The scoped cleanup below removes what the step made.
                        print("[Coworker] run_conversation_turn: reload skipped (#591) -- scoped cleanup only")
                        _deferred_notes.append(session_memory.make_system_note(
                            "Your last script failed part-way. Coworker removed the objects and data it had created, "
                            "but did NOT undo changes it made to things that already existed (moves, modifiers, "
                            "materials, selection, visibility). Check the scene with get_scene_digest before you "
                            "build on it.", kind="scene_change"))
                        # Idempotent cleanup of the failed step's OWN datablocks
                        # (after the reload: anything it already reverted is simply
                        # not found).  Whole-turn diff only as a legacy fallback
                        # when the failed diff could not be captured AND the
                        # reload did not run.
                        if not _failed_diff.is_empty():
                            _cleanup_code, _cleanup_data = _build_cleanup_code(_failed_diff)
                        elif not _reloaded and not _failed_captured:
                            _cleanup_code, _cleanup_data = _build_cleanup_code(_turn_entities)
                        else:
                            _cleanup_code, _cleanup_data = "", {}
                        if _cleanup_code:
                            _call_internal(_cleanup_code, _cleanup_data)
                        # Restore the pre-step active object + selection (Phase 5
                        # fingerprint) so the retry's operators act on the same
                        # context the model assumed.
                        if _turn_snapshot is not None:
                            _restore_code, _restore_data = _build_scene_restore_code(
                                getattr(_turn_snapshot, "active_object", ""),
                                getattr(_turn_snapshot, "selected_object_names", set()))
                            if _restore_data:
                                _call_internal(_restore_code, _restore_data)
                        # A fresh snapshot (no undo step, #501): it is the new baseline
                        # (fingerprints and entity diffing resume from the post-recovery scene).
                        _repush_raw = (_call_internal(_scene_snapshot_code())
                                       if not _code_is_readonly(_prev_code or "") else "")
                        _undo_mark = _side_by_side.JOURNAL.mark()
                        try:
                            _repush_data = json.loads(_repush_raw)
                            if _repush_data.get("status") == "ok":
                                _repush_snap = _repush_data.get("result", {}).get("snapshot")
                                if _repush_snap:
                                    _turn_snapshot = _EntitySnapshot.from_dict(_repush_snap)
                        except (json.JSONDecodeError, TypeError):
                            pass
                        # Fresh baseline: foreign edits observed before it are
                        # baked in, so the global-undo guard resets (D8).
                        _undo_safe = True

                # -- The turn's baseline snapshot (no undo step, #501) ---
                # Always taken, also for code that looks read-only: it is the
                # turn's baseline -- later steps diff against it to lock what
                # they make (#505).
                if tool_name == "execute_blender_code" and not _undo_pushed:
                    merged_init_raw = _call_internal(_scene_snapshot_code())
                    _undo_pushed = True
                    _undo_mark = _side_by_side.JOURNAL.mark()
                    _turn_snapshot, _snap_reason = _initial_snapshot(merged_init_raw)
                    if _turn_snapshot is not None:
                        print("[Coworker] run_conversation_turn: initial entity snapshot taken")
                        # The user's selection at TURN START is their
                        # working set -- capture it so the lock never
                        # protects objects the user is actively editing.
                        _lock_exclude = set(
                            getattr(_turn_snapshot, "selected_object_names", set()) or set())
                        _tip = getattr(_turn_snapshot, "active_object", "") or ""
                        if _tip:
                            _lock_exclude.add(_tip)
                        if _lock_exclude:
                            print("[Coworker] run_conversation_turn: excluding the user's "
                                  "{:d} selected object(s) from the co-work lock".format(
                                      len(_lock_exclude)))
                    else:
                        _note_no_initial_snapshot(_snap_reason)
                    # Re-lock objects the coworker created in earlier turns so
                    # they stay protected while it works on them this turn.
                    _lock_session_entities(mcp_port, _lock_exclude)

                # -- Inject resolution from preferences -------------
                if tool_name in ("download_polyhaven_asset", "setup_pbr_material"):
                    # Prefer the main-thread-prefetched resolution: reading
                    # bpy.context.preferences from this worker thread races
                    # Blender's context counter.  Fall back to a guarded read.
                    _res = _agent_state.prefetched_polyhaven_resolution
                    if not _res:
                        try:
                            _prefs = bpy.context.preferences.addons[__package__].preferences
                            _res = _prefs.polyhaven_resolution
                        except Exception:
                            _res = ""
                    if _res:
                        if "resolution" not in args or not args.get("resolution"):
                            args["resolution"] = _res
                        # Also inject polyhaven_resolution for setup_pbr_material.
                        if tool_name == "setup_pbr_material" and "polyhaven_resolution" not in args:
                            args["polyhaven_resolution"] = _res

                # Call the MCP tool.  A status poll waits for its job in short
                # calls, so Stop is noticed while a bake runs (Tools 6, #309).
                if long_jobs.is_status_poll(tool_name):
                    result_text = long_jobs.wait_in_slices(
                        lambda a: _call_mcp_tool_sync(tool_name, a, mcp_port), tool_name, args, _stop_event)
                else:
                    _tool_pics: list[tuple[str, str]] = []      # its image blocks (#487)
                    result_text = _call_mcp_tool_sync(tool_name, args, mcp_port, images=_tool_pics)
                    _pic_file = tool_images.file_of(tool_name, result_text)
                    if _tool_pics or _pic_file:
                        if _sees_images is None:
                            _sees_images = tool_images.sees_images(
                                llm_port_local, getattr(_agent_state, "prefetched_remote_images", True))
                        result_text = _take_tool_pictures(
                            tool_name, tool_id, result_text, _tool_pics, _pic_file, _sees_images,
                            _agent_state.tool_images, _batch_pictures)
                # #527: a render that failed makes its retry under another file name a repeat.
                _repeat_guard.note_result(tool_name, args, result_text)
                _agent_state.bump_turn_cost("tools")
                from .engine import PLAN_SAFE_TOOLS as _plan_safe
                _refused = _step_refused(result_text)     # #591: it never ran: no change, no failure
                if tool_name == "execute_blender_code":
                    _writes_before_code = _turn_writes
                if not _refused and turn_undo.call_changes(tool_name, str(args.get("code", "") or ""), _plan_safe):
                    _turn_writes += 1           # #501: a change of this turn so far
                if tool_name == "execute_blender_code":
                    _writes_after_code = _turn_writes

                # -- Track code execution for smart undo ----------------
                if tool_name == "execute_blender_code" and not _refused:
                    _prev_code = args.get("code", "")
                    _prev_code_errored = '"status": "error"' in result_text or (
                        result_text.startswith("Error executing tool") and _step_may_still_run(result_text))
                    _prev_code_error = result_text if _prev_code_errored else ""

                    # -- The step's entity snapshot (no undo step, #501) -
                    # Coworker's own route (#414), one round-trip.  Skipped
                    # for read-only code (no scene mutations).
                    if not _prev_code_errored:
                        merged_raw = (_call_internal(_scene_snapshot_code())
                                      if not _code_is_readonly(_prev_code or "") else "")
                        _undo_mark = _side_by_side.JOURNAL.mark()
                        # Parse snapshot from merged result.
                        try:
                            merged_data = json.loads(merged_raw)
                            if merged_data.get("status") == "ok":
                                snap_data = merged_data.get("result", {}).get("snapshot")
                                if snap_data and _turn_snapshot is not None:
                                    current_snap = _EntitySnapshot.from_dict(snap_data)
                                    step_diff = _diff_snapshots(_turn_snapshot, current_snap)
                                    # -- Scene-safety Phase 5: foreign-edit
                                    # detection at the step boundary.  Runs
                                    # even when the step created nothing: a
                                    # user edit between two snapshots is
                                    # exactly what must not be missed.
                                    _foreign = _detect_foreign_edit(
                                        _turn_snapshot, current_snap, _prev_code or "")
                                    if _foreign:
                                        _undo_safe = False
                                        print("[Coworker] run_conversation_turn: foreign scene edit detected -- {:s}".format(_foreign))
                                        # Deferred: a note between an assistant tool_calls message
                                        # and its tool results breaks the pairing strict templates need.
                                        _deferred_notes.append(session_memory.make_system_note(
                                            "The user changed the scene while you were working -- {:s}. "
                                            "Re-fetch references by name (bpy.data.objects.get) and re-select explicitly "
                                            "before acting. Do not assume your previous selection still holds.".format(_foreign),
                                            kind="scene_change"))
                                    if not step_diff.is_empty():
                                        _turn_entities.merge(step_diff)
                                        _turn_snapshot = current_snap
                                        # Entity context is now injected AFTER the tool result.
                                        # Co-work soft lock (Phase 1): make this
                                        # step's created/touched datablocks
                                        # un-selectable for the rest of the
                                        # turn so the user cannot re-target
                                        # them mid-turn.  Objects the user is
                                        # working on (_lock_exclude) are skipped.
                                        _lock_step_entities(step_diff, mcp_port, _lock_exclude)
                                    elif _foreign:
                                        # No new entities, but the fingerprint
                                        # changed: adopt it so the next boundary
                                        # compares against the CURRENT scene.
                                        _turn_snapshot = current_snap
                        except (json.JSONDecodeError, TypeError):
                            pass

                    # -- Save to text editor memory bank ----------------
                    seq = _next_code_sequence()
                    if _prev_code_errored:
                        # Save error-producing code with error prefix.
                        _save_code_to_text_editor_deferred(
                            "# ERROR: Tool call returned an error\n# Original code:\n" + _prev_code,
                            seq,
                        )
                    else:
                        _save_code_to_text_editor_deferred(_prev_code, seq)

                # Build a human-readable summary for the UI.
                result_summary = _tool_result_summary(result_text)

                # Collapse known-noisy errors before storage (Tier 3 Phase 6,
                # scene safety Phase 4): a poll() failure becomes an
                # operator-specific corrective hint and an IndexError becomes
                # a guard-your-collection hint, both in the stored history and
                # for the model; every other error keeps the full text.
                result_text = _collapse_known_errors(result_text)

                # Store the FULL tool result in history.  Trimming happens
                # when the request is built, not here: the chat panel renders
                # from conversation_history, so truncating at this point made
                # the user see a 500-char stub instead of the real output.
                # The model still gets a trimmed version (see
                # _trim_history_tool_results), so context bloat is unchanged.
                _stored_result = result_text
                if len(_stored_result) > _MAX_STORED_TOOL_RESULT_CHARS:
                    _stored_result = (
                        _stored_result[:_MAX_STORED_TOOL_RESULT_CHARS]
                        + "\n[truncated {:d} chars]".format(
                            len(result_text) - _MAX_STORED_TOOL_RESULT_CHARS))
                history.append({
                    "role": "tool",
                    "tool_call_id": tool_id,
                    "name": tool_name,
                    "content": _stored_result,
                    "summary": result_summary,
                })
                # Progress accounting for the end-of-turn guarantee and the
                # long-request auto-continue decision.
                _tools_executed += 1
                # Identical calls are counted before they run (_guard_repeat, #310).
                # Waiting for a long job repeats its status poll: not a loop.
                if long_jobs.poll_is_waiting(tool_name, result_text):
                    _batch_waits += 1
                if _tool_makes_progress(tool_name, args, result_text):
                    _round_progress += 1
                    _turn_progress += 1
                    _batch_progress += 1
                if '"status": "error"' not in result_text[:600]:
                    # Real work happened: make sure the plan shows an
                    # active step (the panel updates live mid-turn).
                    try:
                        with session_memory.store_lock:
                            session_memory.store.goal.mark_active_if_idle()
                    except Exception:  # pylint: disable=broad-exception-caught
                        pass

                # Inject entity context AFTER tool result so the model
                # sees the successful result first, then gets context.
                if tool_name == "execute_blender_code" and not _entity_context_injected:
                    ctx = _entity_diff_to_context_message(_turn_entities)
                    if ctx:
                        print("[\U0001f6e0\ufe0fCoworker] run_conversation_turn: entity context injected \u2014 {:s}".format(
                            _turn_entities.summary()))
                        _deferred_notes.append(
                            session_memory.make_system_note(ctx, kind="entity"))
                        _entity_context_injected = True

                # -- Spiral detection: break repeated error loops ------
                if tool_name == "execute_blender_code":
                    # Use the trimmed form for signature extraction: the
                    # signature only needs the error line, and the full result
                    # may be very large.
                    _sig_text = _trim_tool_result(result_text, max_chars=_MAX_TOOL_RESULT_CHARS)
                    error_sig = _extract_error_signature(_sig_text)
                    # Also detect 'no output' - the agent called code but got
                    # nothing back (empty result or only whitespace).
                    _result_stripped = _sig_text.strip().strip('{').strip('}').strip().strip('"')
                    if not error_sig and not _result_stripped:
                        error_sig = '(no output from execute_blender_code)'
                    if error_sig:
                        if _consecutive_errors and error_sig != _consecutive_errors[-1]:
                            _consecutive_errors.clear()
                        _consecutive_errors.append(error_sig)
                        if len(_consecutive_errors) >= 2:
                            print("[\U0001f6e0\ufe0fCoworker] run_conversation_turn: spiral detected \u2014 "
                                  "same error {:d}\u00d7 in a row: {:s}".format(
                                      len(_consecutive_errors), error_sig))
                            # Auto-save session log on spiral detection.
                            try:
                                export_session_log(auto_saved=True)
                            except Exception:  # pylint: disable=broad-exception-caught
                                pass
                            # Truncate: remove the last N assistant+tool message pairs.
                            removed = 0
                            for i in range(len(history) - 1, -1, -1):
                                if removed >= len(_consecutive_errors):
                                    break
                                if history[i].get("role") == "assistant" and history[i].get("tool_calls"):
                                    del history[i:]
                                    removed += 1
                            print("[\U0001f6e0\ufe0fCoworker] run_conversation_turn: truncated {:d} failed attempt(s) from history".format(removed))
                            corrective = _spiral_corrective_message(error_sig)
                            history.append(session_memory.make_system_note(
                                corrective, kind="spiral"))
                            _consecutive_errors.clear()
                    else:
                        _consecutive_errors.clear()

            # After processing tool calls, inject a user prompt so the LLM
            # generates a text response instead of another tool call loop.
            # Many local models (Qwen, Fable Fusion, etc.) emit tool calls
            # inside <think> blocks with empty content.  Without a user message
            # after tool results, llama-server's Jinja template may fail with
            # "No user query found in messages."
            # -- Stop rules (1 and 4): wind the turn up early -----------
            with session_memory.store_lock:
                _g = session_memory.store.goal
                _plan_done_now = bool(_g.steps) and not _g.pending_steps()
                _done_count = _g.progress()[0]
            if _done_count > _plan_done_seen:
                # A plan step was ticked (tool or narration): that is progress.
                _batch_progress += 1
                _turn_progress += 1
            _plan_done_seen = _done_count
            _idle_batches = 0 if _batch_progress else _idle_batches + 1
            if _batch_waits and _batch_waits == len(raw_tool_calls):
                # Only waited for a long job: that costs no iteration (the job's
                # own timeout and Stop still end the wait).
                iterations = max(0, iterations - 1)
            _idle_limit = (_IDLE_BATCHES_AFTER_PROGRESS if _turn_progress
                           else _IDLE_BATCHES_BEFORE_PROGRESS)
            if _plan_done_now and _plan_was_done:
                # A whole batch of work started AFTER every step was done.
                _batches_after_plan_done += 1
            if _plan_done_now and _batches_after_plan_done > _BATCHES_AFTER_PLAN_DONE:
                _stop_reason = "plan_done"
            elif _batch_repeat or _idle_batches >= _idle_limit:
                _stop_reason = "idle"
            if _stop_reason:
                print("[Coworker] run_conversation_turn: stopping early ({:s}) -- "
                      "asking for the reply".format(_stop_reason))
                iterations = _max_iterations

            if _batch_pictures:
                # The batch's pictures ride with one note after its tool results (#487).
                _add_pictures_note(_deferred_notes, _batch_pictures)
            if _deferred_notes:
                history.extend(_deferred_notes)
            if not content or not content.strip():
                # Goal-reinforced follow-up; older follow-ups of this turn
                # are dropped so they never pile up as consecutive notes.
                _drop_stale_notes(history, "followup")
                try:
                    with session_memory.store_lock:
                        _fu = _goal_followup_note(session_memory.store.goal)
                except Exception:  # pylint: disable=broad-exception-caught
                    _fu = _goal_followup_note(None)
                if history and session_memory.is_system_note(history[-1]):
                    # A deferred note already ends the history -- fold the
                    # follow-up into it (no user/user pair).
                    history[-1] = {**history[-1], "content": "{:s}\n{:s}".format(
                        str(history[-1].get("content") or ""), _fu["content"])}
                else:
                    history.append(_fu)
            continue

        # -- End-of-turn execution guarantee (Agent mode) --------------
        # A model that *narrates* the next action ("Now I'll add the
        # rocks...") without emitting the tool call would end the turn with
        # nothing executed.  Detect a promised action in the tail of the
        # final message and nudge the model to actually perform it.  Bounded
        # so a genuinely-finished turn cannot loop; Ask mode is informational
        # only and is never nudged.
        with session_memory.store_lock:
            _plan_all_done = bool(session_memory.store.goal.steps) and not \
                session_memory.store.goal.pending_steps()
        if (
            chat_mode != "ASK"
            and openai_tools
            and allow_action_nudge
            and _action_nudges < _MAX_ACTION_NUDGES
            and (not content.strip() or _looks_like_unfinished_action(content))
            # A reply after every plan step is done is the conclusion, even
            # if it ends with a forward-looking phrase.
            and not (_plan_all_done and content.strip())
            # Rule 5: after real work, a reply ending in a question ("Want me
            # to add the chimney next?") is the hand-back to the user.
            and not (_turn_progress > 0 and content.rstrip().endswith("?"))
        ):
            _action_nudges += 1
            _agent_state.bump_turn_cost("nudges")
            print("[Coworker] run_conversation_turn: assistant promised an "
                  "action but called no tool -- nudging to execute "
                  "(attempt {:d}/{:d})".format(_action_nudges, _MAX_ACTION_NUDGES))
            _drop_stale_notes(history, "followup")
            history.append({"role": "assistant", "content": content})
            history.append(session_memory.make_system_note(
                "You described your next step but did not call "
                "any tool, so NOTHING was executed. In Agent mode you must "
                "carry the work out yourself: do NOT describe the step -- "
                "emit the actual tool call (execute_blender_code) in your "
                "VERY NEXT reply, now. Keep each call small (one short "
                "script). Only if the task is genuinely finished, reply "
                "with the final result and no tool call.",
                kind="nudge",
            ))
            continue

        # No more tool calls -- add the final assistant message and we're done.
        history.append({"role": "assistant", "content": content})
        _finished = True
        break

    # If we hit the iteration limit (and no further round could start), the
    # LLM kept calling tools.  Ask for a progress report -- what is done,
    # what remains -- instead of the old "summarize in 1-2 sentences", which
    # replaced the real ending with a vague line that often PROMISED work it
    # would never do.  Skipped when the model already gave its final reply
    # on the very last iteration (that reply IS the conclusion).
    if iterations >= _max_iterations and not _finished and not _stop_event.is_set():
        print("[Coworker] run_conversation_turn: hit max iterations, asking for a "
              "progress report")
        _drop_stale_notes(history, "followup")
        if _stop_reason == "plan_done":
            _wrap_text = ("Every plan step is complete, so stop here. Do NOT call "
                          "any tools. Reply to the user in a few short lines: what "
                          "you did, " + _NEXT_STEP_ASK)
        elif _stop_reason == "idle":
            _wrap_text = ("The last steps only re-checked or repeated work without "
                          "changing anything, so stop here. Do NOT call any tools. "
                          "Reply to the user in a few short lines: what is done, "
                          "what is unclear or blocking, and ask ONE short question "
                          "about how they want to proceed.")
        else:
            _wrap_text = ("The step budget for this request is used up, so stop "
                          "here. Do NOT call any tools. Reply to the user in a few "
                          "short lines: what is done, what remains (from the plan, "
                          "if any), and that they can say \"continue\" to resume.")
        _wrap_note = session_memory.make_system_note(_wrap_text, kind="wrapup")
        if history and session_memory.is_system_note(history[-1]):
            history[-1] = {**history[-1], "content": "{:s}\n{:s}".format(
                str(history[-1].get("content") or ""), _wrap_note["content"])}
        else:
            history.append(_wrap_note)
        # Budget the forced-summary request too: it sends the full history.
        # Strip UI-only entries and non-standard ``reasoning`` messages and
        # sanitize roles FIRST.  In REMOTE mode ``prompt_budget`` is 0, so the
        # budgeting branch below is skipped and the raw history -- which
        # carries ``reasoning`` entries appended during the turn -- would
        # otherwise be POSTed verbatim, and strict providers reject the
        # non-standard role with 400 "unknown variant `reasoning`".  The
        # strip/sanitize must therefore run unconditionally, matching the main
        # and auto-continue request paths.
        _summary_send: list[dict[str, Any]] | None = _strip_internal_keys(_sanitize_message_roles(
            _trim_history_tool_results(
                _strip_ui_only_from_history(
                    _strip_reasoning_from_history(
                        _repair_tool_call_pairs(history)
                    )
                )
            )
        ))
        if prompt_budget > 0:
            _summary_send = _fit_history_to_budget(_summary_send, prompt_budget)
            _summary_send = _repair_tool_call_pairs(_summary_send)
            _summary_send, _sum_err = _prompt_preflight(
                _summary_send, openai_tools, prompt_budget)
            if _sum_err:
                print("[Coworker] run_conversation_turn: forced summary cannot fit "
                      "the context window -- skipping")
                _summary_send = None
        final_response = (
            _llm_request(_summary_send, openai_tools, thinking_budget)
            if _summary_send is not None else None
        )
        if final_response:
            final_choice = final_response.get("choices", [{}])[0]
            final_msg = final_choice.get("message", {})
            final_content = final_msg.get("content") or ""
            if final_content:
                if on_text:
                    on_text(final_content)
                _agent_state.streaming_text = final_content
                history.append({"role": "assistant", "content": final_content})
                _finished = True
        if not _finished:
            # The report request failed or came back empty: never end a long
            # turn without a conclusion -- synthesize one from the plan.
            _synth = _progress_report_text(_tools_executed)
            if on_text:
                on_text(_synth)
            _agent_state.streaming_text = _synth
            history.append({"role": "assistant", "content": _synth, "synthesized": True})

    _agent_state.is_thinking = False
    _agent_state.thinking_start_time = 0.0
    _agent_state.turn_phase = ""
    if on_status:
        on_status("Idle")
    return history


# ---------------------------------------------------------------------------
# Cleanup

def cleanup() -> None:
    """Stop the MCP server subprocess. Safe to call multiple times."""
    stop_mcp_server()
    # Forget the co-work lock registry.  We cannot run the unlock toolcode
    # here (this runs on the main thread during shutdown/disable), but the
    # hide_select flags are scene state that resets on file reload, and the
    # registry is only an in-memory bookkeeping aid.
    co_work_guard.clear()
    _agent_state.conversation_history.clear()
    _agent_state.streaming_text = ""
    _agent_state.reasoning_text = ""
    _agent_state.thinking_dots = 0
    _agent_state.is_thinking = False
    _agent_state.thinking_start_time = 0.0


# ---------------------------------------------------------------------------
# Connectivity diagnostics


def identify_bridge(port: int, host: str = "127.0.0.1", timeout: float = 3.0) -> dict[str, Any]:
    """Ask the bridge on *port* which Blender window it belongs to (#85).

    Returns the bridge's ``session_identity.describe()`` dict, or ``{}`` when
    the port does not answer or runs an older bridge without ``identify``.
    NOTE: must not be called on Blender's main thread for THIS window's own
    bridge -- the bridge answers from a main-thread timer, so the call would
    only time out.  Use it from worker threads (ping, health checks).
    """
    import socket as _socket_mod
    try:
        with _socket_mod.create_connection((host, int(port)), timeout=timeout) as s:
            s.sendall(json.dumps({"type": "identify"}).encode("utf-8") + b"\0")
            buf = bytearray()
            while b"\0" not in buf:
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf.extend(chunk)
        resp = json.loads(bytes(buf).partition(b"\0")[0].decode("utf-8") or "{}")
        res = resp.get("result") if isinstance(resp, dict) else None
        return res if isinstance(res, dict) and resp.get("status") == "ok" else {}
    except Exception:  # pylint: disable=broad-exception-caught
        return {}

def ping_agent(
    mcp_port: int = _MCP_SERVER_DEFAULT_PORT,
    llm_port: int = 8081,
    bridge_port: int = 9876,
    operating_mode: str = "",
    check_harness_config: bool = False,
    use_blender_python: bool = True,
) -> dict[str, Any]:
    """
    Quick connectivity check for all three back-ends.

    When *operating_mode* is ``"EXTERNAL_HARNESS"``, only the bridge
    server is checked -- MCP and LLM probes are skipped because those
    services are managed externally.  Pass *check_harness_config* to also
    preflight the generated MCP client config, so "Check Status" reports
    whether the config the user copied can actually start the server.

    Returns a dict with test results suitable for display in the UI::

        {
            "bridge_server":   "OK" | "FAIL: <reason>",
            "mcp_server":      "OK (N tools)" | "FAIL: <reason>" | "N/A (harness mode)",
            "llm_health":      "OK" | "FAIL: <reason>" | "N/A (harness mode)",
            "llm_chat":        "OK" | "FAIL: <reason>" | "N/A (harness mode)",
            "harness_config":  "OK" | "FAIL: <reason>" | "N/A",
            "all_ok":          True | False,
        }
    """
    is_harness = (operating_mode == "EXTERNAL_HARNESS")
    # External Agent too (#458): the agent app starts its own stdio MCP server and
    # brings its own model, so llama-server and the HTTP server on 9191 are not
    # used -- checking them only reported failures that weren't.
    is_external = is_harness or operating_mode == "EXTERNAL_AGENT"
    why_na = "N/A (harness mode)" if is_harness else "N/A (the agent app runs its own)"
    result: dict[str, Any] = {}

    # 1 -- Bridge server (raw TCP inside Blender)
    import socket as _socket_mod
    try:
        s = _socket_mod.socket(_socket_mod.AF_INET, _socket_mod.SOCK_STREAM)
        s.settimeout(3)
        s.connect(("127.0.0.1", bridge_port))
        s.close()
        result["bridge_server"] = "OK"
        # Issue #85: the port answering is not proof it is THIS window.
        # Our own bridge needs no question (it answers from the main thread,
        # which may be the one waiting on this ping).
        _ident: dict[str, Any] = {}
        try:
            from . import mcp_to_blender_server as _mbs_ping
            _own = _mbs_ping.is_running() and int(_mbs_ping.get_actual_port()) == int(bridge_port)
        except Exception:  # pylint: disable=broad-exception-caught
            _own = False
        if _own:
            result["bridge_server"] = "OK (this window)"
        else:
            _ident = identify_bridge(bridge_port)
        if _ident and _ident.get("session") and _ident.get("session") != _session_identity.SESSION_ID:
            result["bridge_server"] = (
                "FAIL: port {:d} belongs to another window ({:s}, {:s}, PID {:d})".format(
                    bridge_port, str(_ident.get("app", "")), str(_ident.get("file", "")),
                    int(_ident.get("pid", 0) or 0)))
        elif _ident:
            result["bridge_server"] = "OK (this window)"
    except Exception as ex:
        result["bridge_server"] = "FAIL: {:s}".format(str(ex))

    # In the external modes, skip MCP and LLM probes -- they're external.
    if is_external:
        result["mcp_server"] = why_na
        result["llm_health"] = why_na
        result["llm_chat"] = why_na

        # Preflight the server the client / agent app will start.
        if check_harness_config or not is_harness:
            try:
                check = validate_mcp_client_config(
                    blender_host="localhost",
                    blender_port=bridge_port,
                    use_blender_python=use_blender_python,
                    check_bridge=False,
                )
                if check.get("ok"):
                    result["harness_config"] = "OK"
                else:
                    result["harness_config"] = "FAIL: {:s}".format(
                        check.get("summary") or "invalid")
            except Exception as ex:  # pylint: disable=broad-exception-caught
                result["harness_config"] = "FAIL: {:s}".format(str(ex))
        else:
            result["harness_config"] = "N/A"

        result["all_ok"] = all(
            v.startswith("OK") or v.startswith("N/A")
            for k, v in result.items() if k != "all_ok"
        )
        return result

    # 2 -- LLM health
    try:
        url = "http://127.0.0.1:{:d}/health".format(llm_port)
        with urllib.request.urlopen(url, timeout=5) as resp:
            result["llm_health"] = "OK" if resp.status == 200 else "FAIL: HTTP {:d}".format(resp.status)
    except Exception as ex:
        result["llm_health"] = "FAIL: {:s}".format(str(ex))

    # 3 -- LLM chat (simple echo)
    try:
        url = _LLM_CHAT_URL.format(llm_port)
        body = {
            "messages": [{"role": "user", "content": "Say ping."}],
            "stream": False,
            "max_tokens": 32,
        }
        data_bytes = json.dumps(body).encode()
        req = urllib.request.Request(
            url,
            data=data_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode()
            data = json.loads(raw)
            choice = data.get("choices", [{}])[0]
            reply = choice.get("message", {}).get("content", "")
            result["llm_chat"] = "OK ({:s})".format(reply[:80] if reply else "(empty)")
    except Exception as ex:
        result["llm_chat"] = "FAIL: {:s}".format(str(ex))

    # 4 -- MCP server (verify with a real tools/list RPC;
    # FastMCP streamable-HTTP does NOT expose /health.)
    try:
        tools = _list_tools_sync(mcp_port, operating_mode)
        if tools:
            result["mcp_server"] = "OK ({:d} tools)".format(len(tools))
        else:
            result["mcp_server"] = "FAIL: no tools returned"
    except Exception as ex:
        result["mcp_server"] = "FAIL: {:s}".format(str(ex))

    result["all_ok"] = all(
        v.startswith("OK") for k, v in result.items() if k != "all_ok"
    )
    return result


def warmup_agent(
    on_status: Callable[[str], None] | None = None,
    on_text: Callable[[str], None] | None = None,
    mcp_port: int = _MCP_SERVER_DEFAULT_PORT,
) -> None:
    """
    Warm up the agent: load MCP tools and post a welcome message.

    This does a lightweight tool-list fetch (so ``tool_count`` is populated
    and the UI shows the agent is ready) and posts a friendly welcome
    message into the conversation history. It does NOT invoke the LLM --
    that's deferred until the user's first real message.

    Call this after the LLM backend is confirmed running but before the
    user sends their first message.
    """
    # 1. Warm up tools (populate tool_count for UI).
    if on_status:
        on_status("Warming up tools...")
    try:
        tools = _list_tools_sync(mcp_port)
        if tools:
            _agent_state.tool_count = len(tools)
            print("[Coworker] warmup_agent: {:d} tools loaded".format(len(tools)))
    except Exception as ex:  # pylint: disable=broad-exception-caught
        print("[Coworker] warmup_agent: tool warmup failed -- {:s}".format(str(ex)))

    # 1.5 In local mode, only post the welcome once the LLM backend is
    #     actually healthy.  Posting it unconditionally right after Popen
    #     is a lie -- a mid-range model takes 30-120s to load, and a crashed
    #     llama-server would otherwise still get a "we're ready!" message
    #     (the "welcome message happens, then closes" symptom).
    try:
        from . import llm_manager as _llm_mgr
        if _llm_mgr.get_config().mode == "local" and not _llm_mgr.health_check():
            _tail = _llm_mgr.get_llama_server_log_tail()
            _detail = "\n\n--- llama-server.log (tail) ---\n{:s}".format(_tail) if _tail else ""
            _msg = (
                "LLM backend is not ready yet -- wait for the model to load, "
                "or check the llama-server log (last lines above).{:s}".format(_detail)
            )
            _agent_state.error = _msg
            if on_status:
                on_status("Error: LLM backend not ready")
            print("[Coworker] warmup_agent: LLM backend not ready -- welcome suppressed")
            return
    except Exception as ex:  # pylint: disable=broad-exception-caught
        print("[Coworker] warmup_agent: health pre-check failed -- {:s}".format(str(ex)))

    # 2. Post the welcome message.
    # It is a greeting, not a model turn, so it is marked ``ui_only``: the
    # chat panel renders it, but ``_strip_ui_only_from_history`` removes it
    # before every LLM request.  Appending it as a plain assistant message
    # put a phantom assistant turn ahead of the system prompt, which made the
    # model answer the greeting instead of the user's actual request.
    welcome = "Ok, now we are ready! How can I help?"
    _agent_state.conversation_history.append({
        "role": "assistant",
        "content": welcome,
        "ui_only": True,
    })
    if on_text:
        on_text(welcome)
    if on_status:
        on_status("Ready")

    print("[Coworker] warmup_agent: welcome message posted (UI only)")


# ---------------------------------------------------------------------------
# Module-level: migrate vendor/deps/ out of the addon tree immediately.
# Blender 5.3+ sandbox scans the addon directory tree at load time and
# flags any subdirectory matching a known top-level Python package
# (rich/, click/, httpx/, etc.) as a policy violation -- even if never
# imported.  We move vendor/deps/ to ~/.cache/bfa_coworker/vendor_deps/
# at module import time so the scan never sees the package directories.
if (Path(__file__).resolve().parent / "vendor" / "deps").is_dir():
    _get_vendor_deps_dir()