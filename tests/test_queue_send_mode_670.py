# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
A queued wand request sent with the queue's Send button (#670): the item's own mode (Ask)
is for that send only, and the chat's mode box is afterwards what the user had, also when
the send fails.  The queue operator runs from ``ui_chat.py``'s own source over stand-ins.
"""

__all__ = ()

import types
import unittest
from pathlib import Path

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"


def _operator(items, chat_send, state=None, external=False):
    src = (_ADDON / "ui_chat.py").read_text(encoding="utf-8")
    a = src.index("def send_in_mode(")
    b = src.index("class BFACW_OT_queue_item(")
    c = src.index("\n\nclass BFACW_OT_queue_clear(")
    props = types.SimpleNamespace(chat_mode="PLAN", chat_input="")
    queue = types.SimpleNamespace(remove=lambda i: items.pop(i) if i < len(items) else None)
    acp = types.SimpleNamespace(remove_queued=queue.remove)
    ac = types.SimpleNamespace(thread_queue=lambda _t: queue)
    bpy = types.SimpleNamespace(types=types.SimpleNamespace(Context=object), ops=types.SimpleNamespace(bfacw=types.SimpleNamespace(
        chat_send=lambda: chat_send(props))))
    state = {"normal": "", "syncing": ""} if state is None else state
    ns = {"bpy": bpy, "Operator": object, "EnumProperty": lambda **kw: None,
          "IntProperty": lambda **kw: None, "agent_controller": ac, "_acp": acp if external else None,
          "_AGENT_MODE": state, "_is_external_agent": lambda _c: external,
          "_ui_thread": lambda _c: None, "_redraw_areas": lambda _c: None}
    exec(compile(src[a:src.index("\n\n\n", a)] + "\n\n\n" + src[b:c], "ui_chat.py", "exec"), ns)  # noqa: S102
    op = ns["BFACW_OT_queue_item"]()
    op.action, op.index = "SEND", 0
    ctx = types.SimpleNamespace(window_manager=types.SimpleNamespace(bfacw_chat_props=props))
    return op, ctx, props


class TestQueueSendKeepsTheChatsMode(unittest.TestCase):

    def test_the_send_runs_in_the_items_mode_and_the_chat_is_the_users_again(self):
        seen = []
        items = [{"message": "translate", "chat_mode": "ASK"}]
        op, ctx, props = _operator(items, lambda p: seen.append((p.chat_mode, p.chat_input)))
        self.assertEqual(op.execute(ctx), {"FINISHED"})
        self.assertEqual(seen, [("ASK", "translate")])
        self.assertEqual(props.chat_mode, "PLAN")

    def test_the_external_agent_branch_restores_the_mode_too(self):
        seen = []
        items = [types.SimpleNamespace(text="translate", chat_mode="ASK")]
        op, ctx, props = _operator(items, lambda p: seen.append((p.chat_mode, p.chat_input)), external=True)
        self.assertEqual(op.execute(ctx), {"FINISHED"})
        self.assertEqual(seen, [("ASK", "translate")])
        self.assertEqual(props.chat_mode, "PLAN")

    def test_a_failing_send_restores_the_mode_too(self):
        def boom(p):
            raise RuntimeError("Operator failed")
        op, ctx, props = _operator([{"message": "x", "chat_mode": "ASK"}], boom)
        with self.assertRaises(RuntimeError):
            op.execute(ctx)
        self.assertEqual(props.chat_mode, "PLAN")

    def test_the_restore_does_not_sync_the_agents_mode(self):
        state = {"normal": "", "syncing": ""}
        log = []
        op, ctx, _p = _operator([{"message": "x", "chat_mode": "ASK"}],
                                lambda p: log.append(("send", ctx.window_manager.bfacw_chat_props.chat_mode)), state=state)

        class Props:
            chat_input = ""

            def __init__(self):
                self._m = "PLAN"

            @property
            def chat_mode(self):
                return self._m

            @chat_mode.setter
            def chat_mode(self, v):
                log.append(("set", v, state["syncing"]))
                self._m = v
        ctx.window_manager.bfacw_chat_props = Props()
        op.execute(ctx)
        self.assertEqual(log, [("set", "ASK", ""), ("send", "ASK"), ("set", "PLAN", "1")])
        self.assertEqual(state["syncing"], "")

    def test_the_automatic_path_never_touches_the_mode_box(self):
        """The next queued item starts from the engine with the mode in its prompt: no
        code in the queue drain sets the chat's mode (so nothing to restore)."""
        for name in ("engine.py", "engine_loop.py", "engine_acp.py"):
            src = (_ADDON / name).read_text(encoding="utf-8")
            self.assertNotIn("props.chat_mode =", src, name)
            self.assertNotIn(".chat_mode = ", src.replace("self.chat_mode = ", ""), name)


if __name__ == "__main__":
    unittest.main()
