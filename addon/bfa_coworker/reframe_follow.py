# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Follow subject for Reframe (#333): ask the vision model where the subject is.

Each sampled frame (a small PNG of the whole shot) goes to the model the way chat
attachments do -- an OpenAI-style ``image_url`` block with a base64 ``data:`` URI
(``chat_attachments._encode_file``), sent through ``ask_json`` (#612: the answer is checked against a
schema, one retry) to the engine Coworker is set to (Local LLM: llama-server; Remote API: its URL, key
and model).  The answer is one number: the subject's horizontal centre, 0 = the
image's left edge, 1 = its right edge.

External Agent and External Harness engines run their own model loop, so there is no
direct request to make there: Follow subject says so instead.  :data:`STUB` replaces
the model with a function (tests, and the scripted live check).

Free of ``bpy``: the asker runs on a worker thread.
"""

from __future__ import annotations

__all__ = (
    "BOXES_PROMPT",
    "BOXES_SCHEMA",
    "BOX_STUB",
    "PROMPT",
    "STUB",
    "Unavailable",
    "X_SCHEMA",
    "build_messages",
    "engine_notice",
    "parse_boxes",
    "parse_x",
    "resolve_asker",
    "resolve_box_asker",
    "run",
    "vision_target",
)

import base64
import json
import re
from typing import Any, Callable, Iterable

from . import ask_json

PROMPT = (
    "This is one frame of a video shot. Find the main subject (the person, or else the thing the shot is "
    "about) and say where its centre is horizontally, as a number from 0 (the image's left edge) to 1 "
    "(its right edge). Answer with JSON only, like {\"x\": 0.42}. If there is no clear subject, answer "
    "{\"x\": null}."
)
# The answer's shape; ``ask_json`` checks it and asks once more when it is wrong.
X_SCHEMA = {"type": "object", "properties": {"x": {"type": ["number", "null"], "minimum": 0, "maximum": 1}},
            "required": ["x"],
            "additionalProperties": False}
BOXES_PROMPT = (
    "This is one frame of a video. List every face and every whole person that is clearly visible, as boxes. "
    "A box is [left, top, right, bottom], each a number from 0 to 1 across the picture (0 = the left / top "
    "edge, 1 = the right / bottom edge). Answer with JSON only, like "
    "{\"faces\": [[0.71, 0.08, 0.83, 0.30]], \"people\": []}. Use empty lists when there is none. "
    "Do not list drawings, logos or text."
)
_BOX = {"type": "array", "items": {"type": "number", "minimum": 0, "maximum": 1}, "minItems": 4, "maxItems": 4}
BOXES_SCHEMA = {"type": "object",
                "properties": {"faces": {"type": "array", "items": _BOX, "maxItems": 6},
                               "people": {"type": "array", "items": _BOX, "maxItems": 6}},
                "required": ["faces", "people"],
                "additionalProperties": False}
_LIMIT_BYTES = 2_000_000
# Replace the model for boxes: ``BOX_STUB(png_path, strip_name, frame) -> (faces, people)``, boxes as 4-tuples.
BOX_STUB: Callable[[str, str, int], tuple[list, list]] | None = None
# Replace the model: ``STUB(png_path, strip_name, frame) -> x | None``.
STUB: Callable[[str, str, int], float | None] | None = None


# No vision-capable engine to ask (the message says what to do).
Unavailable = ask_json.Unavailable


def parse_x(text: Any) -> float | None:
    """The subject's x (0..1) from the model's answer, or ``None``."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        value = float(text)
    else:
        s = str(text).strip()
        value = None
        for m in re.finditer(r"\{[^{}]*\}", s):
            try:
                obj = json.loads(m.group(0))
            except ValueError:
                continue
            if isinstance(obj, dict) and "x" in obj:
                if obj["x"] is None:
                    return None
                try:
                    value = float(obj["x"])
                except (TypeError, ValueError):
                    return None
                break
        if value is None:
            if re.search(r"\bnull\b|\bnone\b", s, re.I):
                return None
            m = re.search(r"-?\d+(?:\.\d+)?\s*%?", s)
            if not m:
                return None
            token = m.group(0).strip()
            value = float(token.rstrip("%").strip()) / (100.0 if token.endswith("%") else 1.0)
    if value > 1.0 and value <= 100.0:
        value /= 100.0                     # "42" meaning 42 %
    if value != value or value < 0.0 or value > 1.0:
        return None
    return value


def build_messages(data_uri: str, prompt: str = PROMPT) -> list[dict[str, Any]]:
    """One user message: the frame and the question (like a chat attachment)."""
    return [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": data_uri}},
        {"type": "text", "text": prompt},
    ]}]


def _clean_boxes(raw: Any) -> list[tuple[float, float, float, float]]:
    """Boxes ``(x0, y0, x1, y1)`` in 0..1 from a model's list; a box that is not four numbers, is empty or
    covers nearly the whole picture (not a face) is dropped."""
    out: list[tuple[float, float, float, float]] = []
    for item in raw if isinstance(raw, (list, tuple)) else []:
        try:
            x0, y0, x1, y1 = (float(v) for v in item)
        except (TypeError, ValueError):
            continue
        if max(x0, y0, x1, y1) > 1.0 and max(x0, y0, x1, y1) <= 100.0:
            x0, y0, x1, y1 = x0 / 100.0, y0 / 100.0, x1 / 100.0, y1 / 100.0     # percent
        x0, x1, y0, y1 = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)
        if min(x0, y0) < 0.0 or max(x1, y1) > 1.0 or x1 - x0 < 0.01 or y1 - y0 < 0.01:
            continue
        if (x1 - x0) * (y1 - y0) > 0.9:
            continue
        out.append((x0, y0, x1, y1))
    return out


def parse_boxes(text: Any) -> tuple[list[tuple[float, float, float, float]], list[tuple[float, float, float, float]]]:
    """``(faces, people)`` from the model's answer (an object or the text holding one); unusable -> ``([], [])``."""
    obj = text
    if not isinstance(obj, dict):
        obj = None
        s = str(text or "")
        start = s.find("{")
        while start != -1 and obj is None:
            depth = 0
            for i in range(start, len(s)):
                depth += s[i] == "{"
                depth -= s[i] == "}"
                if depth == 0:
                    try:
                        cand = json.loads(s[start:i + 1])
                    except ValueError:
                        break
                    if isinstance(cand, dict) and ("faces" in cand or "people" in cand):
                        obj = cand
                    break
            start = s.find("{", start + 1)
    if not isinstance(obj, dict):
        return [], []
    return _clean_boxes(obj.get("faces")), _clean_boxes(obj.get("people"))


def vision_target(operating_mode: str, cfg: Any, running: bool,
                  fetch: Callable[[str], dict[str, Any]] | None = None) -> tuple[str, str, str]:
    """``(url, api_key, model)`` to ask, or :class:`Unavailable` with what to do."""
    return ask_json.engine_target(operating_mode, cfg, running, purpose="Follow subject", vision=True,
                                  fetch=fetch)


def _data_uri(path: str) -> str:
    try:
        from . import chat_attachments
        data, mime = chat_attachments._encode_file(path, _LIMIT_BYTES)  # pylint: disable=protected-access
    except ImportError:
        with open(path, "rb") as fh:
            data, mime = fh.read(), "image/png"
    return "data:{:s};base64,{:s}".format(mime, base64.b64encode(data).decode("ascii"))


def make_asker(target: tuple[str, str, str], transport: Callable[..., Any]) -> Callable[[str, str, int], float | None]:
    """An asker that sends one frame and parses the answer (through :func:`ask_json.ask_json`)."""
    ask_checked = ask_json.make_asker(target, transport)

    def ask(path: str, _strip: str, _frame: int) -> float | None:
        try:
            return ask_checked(build_messages(_data_uri(path)), X_SCHEMA, name="subject_x", max_tokens=256).value["x"]
        except ask_json.AskFailed as ex:
            return parse_x(ex.text)        # a frame the model can't answer cleanly counts as "no subject"
    return ask


def make_box_asker(target: tuple[str, str, str], transport: Callable[..., Any]) -> Callable[[str, str, int], tuple[list, list]]:
    """An asker that sends one frame and returns ``(faces, people)`` boxes (through :func:`ask_json.ask_json`)."""
    ask_checked = ask_json.make_asker(target, transport)

    def ask(path: str, _strip: str, _frame: int) -> tuple[list, list]:
        try:
            value = ask_checked(build_messages(_data_uri(path), BOXES_PROMPT), BOXES_SCHEMA, name="subject_boxes",
                                max_tokens=400).value
            return _clean_boxes(value.get("faces")), _clean_boxes(value.get("people"))
        except ask_json.AskFailed as ex:
            return parse_boxes(ex.text)    # a frame the model can't answer cleanly counts as "nobody"
    return ask


def _engine() -> tuple[tuple[str, str, str], Callable[..., Any]]:
    """``(target, transport)`` for the faces questions: the chat's Local server or Remote API, else the helper model."""
    return ask_json.resolve_engine("Follow subject", True)


def resolve_asker() -> Callable[[str, str, int], float | None]:
    """The asker for Coworker's current engine (or :data:`STUB`); raises :class:`Unavailable`."""
    if STUB is not None:
        return STUB
    target, transport = _engine()
    return make_asker(target, transport)


def resolve_box_asker() -> Callable[[str, str, int], tuple[list, list]]:
    """The faces-and-people asker for Coworker's current engine (or :data:`BOX_STUB`); raises :class:`Unavailable`."""
    if BOX_STUB is not None:
        return BOX_STUB
    target, transport = _engine()
    return make_box_asker(target, transport)


def frame_asker(follow: str) -> tuple[Callable[[str, str, int], tuple[list, list]] | None, str]:
    """Whether Frame Subject (#758), a one-click button, may ask a model for faces, and what to say when it does not: ``(asker or
    None, a few words for the report)``.  It asks only a model that is already running on this machine (the chat's Local server:
    the pictures stay here) and never starts one; it never sends pictures to a Remote API from a button that has no dialog saying
    so (Follow Subject has one).  The helper Local model (``helper_llm``) is used here only when it is ready right now: never started, never waited for.  *follow*
    ``screen`` never asks; ``face`` with nobody to ask raises :class:`Unavailable`."""
    if follow == "screen":
        return None, ""
    if BOX_STUB is not None:
        return BOX_STUB, ""
    import bpy  # pylint: disable=import-error
    from . import llm_manager
    try:
        mode = str(bpy.context.preferences.addons[__package__].preferences.operating_mode)
    except (KeyError, AttributeError):
        mode = ""
    cfg = llm_manager.get_config()
    kind = ask_json.engine_kind(mode, cfg)
    running = bool(llm_manager.get_state().is_running)
    if kind == "remote":
        why = "Follow Subject can ask the Remote model for faces"
    elif running and kind != "external":
        try:
            return resolve_box_asker(), ""
        except Unavailable as ex:
            why = "{:s}: looked at what moves".format(str(ex).rstrip("."))
    else:
        from . import helper_llm
        ready = helper_llm.ready_target(True)           # the Local model a video tool started, only if it is up right now (#757)
        if ready is not None:
            import threading
            import types
            from . import llm_transport
            scratch = types.SimpleNamespace(error="", error_full="", error_kind="", is_thinking=False)

            def transport(*args: Any, **kwargs: Any) -> Any:
                with llm_transport.using(scratch, threading.Event()):
                    return llm_transport.openai_chat_completions(*args, **kwargs)
            transport.error_kind = lambda: str(getattr(scratch, "error_kind", "") or "")    # type: ignore[attr-defined]
            return make_box_asker(ready, helper_llm.use_ready(transport)), "asked the Local model that was running"
        why = ("no face finding with an agent: looked at what moves" if kind == "external"
               else "no model running: looked at what moves")
    if follow == "face":
        raise Unavailable("Frame Subject: {:s}.".format(why))
    return None, why


def engine_notice(operating_mode: str) -> str:
    """One line for the dialog: where the sampled frames go (they are small pictures of the shot)."""
    if operating_mode == "REMOTE_API":
        return "Remote engine: a few small pictures of each shot are sent to it to find faces."
    if operating_mode in ("EXTERNAL_AGENT", "EXTERNAL_HARNESS"):
        try:
            from . import helper_llm
            if helper_llm.privacy_kind("external", True) == "local":      # #757: a Local model Coworker starts for it
                return "Local engine: the pictures stay on this machine."
        except Exception:  # pylint: disable=broad-exception-caught  # no Blender (tests), or the preferences not ready
            pass
        return "No face finding here (an agent runs its own model); screen activity only."
    return "Local engine: the pictures stay on this machine."


def run(jobs: Iterable[tuple[str, int, str]],
        ask: Callable[[str, str, int], float | None]) -> dict[str, list[tuple[int, float | None]]]:
    """Ask for every ``(strip, frame, png)``; returns ``{strip: [(frame, x or None), ...]}``.

    A frame the model can't place counts as ``None`` (smoothing skips it); a failing
    engine stops the run with its message.
    """
    out: dict[str, list[tuple[int, float | None]]] = {}
    for strip, frame, path in jobs:
        out.setdefault(strip, []).append((int(frame), ask(path, strip, int(frame))))
    return out
