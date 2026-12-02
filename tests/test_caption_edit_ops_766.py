# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Edit Captions (#766), the Blender glue (``caption_edit_ops``) on a stand-in ``bpy``: open (and a document with edits not
applied), Apply (clean; a flagged line or a timeline that moved on changes nothing and leaves the text as typed; removing most
of the captions asks), Insert Caption at Playhead, the mode switch both ways, the no-audio bridge, the keymap and the handler,
and Remove Filler Words reading the selected clip's transcript from the Sequencer without making anything.

Run with::

    python -m unittest tests.test_caption_edit_ops_766 -v
"""

__all__ = ()

import importlib
import json
import sys
import types
import unittest
from unittest import mock

import test_captions as TC
from test_captions import _OpsCase, _clip, _STATE


class _Line:
    def __init__(self, body):
        self.body = body


class _Text(dict):
    """A Text data-block: a body, a cursor and custom properties."""

    def __init__(self, name):
        super().__init__()
        self.name, self.body, self.current_line_index = name, "", 0
        self.selected = None

    def as_string(self):
        return self.body

    def from_string(self, body):
        self.body = body

    @property
    def lines(self):
        return [_Line(x) for x in self.body.split("\n")]

    def cursor_set(self, line, character=0):
        self.current_line_index = line

    def select_set(self, a, b, c, d):
        self.selected = (a, b, c, d)

    def to_dict(self):
        return dict(self)

    def __setitem__(self, key, value):
        super().__setitem__(key, dict(value) if isinstance(value, dict) else value)


class _Texts(list):
    def new(self, name):
        t = _Text(name)
        self.append(t)
        return t

    def get(self, name, default=None):
        return next((t for t in self if t.name == name), default)


class _Items:
    def __init__(self):
        self.items, self.removed = [], []

    def new(self, *a, **k):
        item = types.SimpleNamespace(args=a, kwargs=k)
        self.items.append(item)
        return item

    def remove(self, item):
        self.removed.append(item)


class _Keymaps:
    def __init__(self):
        self.maps = []

    def new(self, name, space_type=""):
        km = types.SimpleNamespace(name=name, space_type=space_type, keymap_items=_Items())
        self.maps.append(km)
        return km


class _Env(_OpsCase):
    """captions_ops, transcript_edit_ops and caption_edit_ops on one stand-in bpy."""

    def setUp(self):
        super().setUp()
        bpy = self.ops.bpy
        self.bpy = bpy
        self._restore(bpy)
        bpy.data.texts = _Texts()
        bpy.data.filepath = ""
        bpy.types.Operator = type("Operator", (), {"poll_message_set": classmethod(lambda cls, msg: None)})
        bpy.types.Panel = type("Panel", (), {})
        bpy.types.Menu = type("Menu", (), {})
        bpy.app.handlers.depsgraph_update_post = []
        bpy.app.handlers.frame_change_post = []
        bpy.app.handlers.load_post = []
        self.keymaps = _Keymaps()
        bpy.context = types.SimpleNamespace(
            scene=self.scene, sequencer_scene=self.scene, workspace=None, window_manager=types.SimpleNamespace(
                keyconfigs=types.SimpleNamespace(addon=types.SimpleNamespace(keymaps=self.keymaps)), windows=[]))
        names = ("bpy", "bpy.props", "bpy.types", "bpy_extras", "bpy_extras.io_utils")
        saved = {n: sys.modules.get(n) for n in names}
        sys.modules.update({"bpy": bpy, "bpy.props": bpy.props, "bpy.types": bpy.types})
        try:
            for mod in ("transcript_edit_ops", "caption_edit_ops"):
                sys.modules.pop(TC._PKG + "." + mod, None)
            self.tops = importlib.import_module(TC._PKG + ".transcript_edit_ops")
            self.cops = importlib.import_module(TC._PKG + ".caption_edit_ops")
        finally:
            for n, m in saved.items():
                if m is None:
                    sys.modules.pop(n, None)
                else:
                    sys.modules[n] = m
        self.A = importlib.import_module(TC._PKG + ".caption_edit_apply")
        self.reports = []
        self.addCleanup(self.cops.unregister)

    def _restore(self, bpy):
        """The stand-in bpy is shared with the other caption tests: put back what this one changes."""
        missing = object()
        places = [(bpy.data, "texts"), (bpy.data, "filepath"), (bpy.types, "Operator"), (bpy.types, "Panel"),
                  (bpy.types, "Menu"), (bpy.app.handlers, "depsgraph_update_post"), (bpy.app.handlers, "frame_change_post"),
                  (bpy.app.handlers, "load_post"), (bpy, "context")]
        saved = [(obj, name, getattr(obj, name, missing)) for obj, name in places]

        def back():
            for obj, name, value in saved:
                if value is missing:
                    if hasattr(obj, name):
                        delattr(obj, name)
                else:
                    setattr(obj, name, value)
        self.addCleanup(back)

    def made(self, style="CLEAN"):
        self.clip = _clip(self.scene)
        with self._measured():
            self.ops.add_captions(self.scene, [self.clip], style, None, self.transcript)
        return self.lines()

    def opened(self):
        self.made()
        text, note = self.cops.open_captions(self.scene, [])
        return text

    def ctx(self, text):
        space = types.SimpleNamespace(type='TEXT_EDITOR', text=text, top=0, visible_lines=30)
        return types.SimpleNamespace(space_data=space, scene=self.scene, sequencer_scene=self.scene, screen=None,
                                     window=None, area=None, preferences=types.SimpleNamespace(
                                         system=types.SimpleNamespace(ui_scale=1.0)))

    def op(self, cls, **props):
        op = cls()
        op.text_name = ""
        for k, v in props.items():
            setattr(op, k, v)
        op.report = lambda kind, msg: self.reports.append((kind, msg))
        return op


class TestOpen(_Env):

    def test_the_document_has_one_line_per_caption_and_its_state(self):
        text = self.opened()
        state = self.tops.state_of(text)
        self.assertEqual(state["mode"], "captions")
        self.assertEqual(len(json.loads(state["ids"])), len(self.lines()))
        self.assertEqual(len(text.body.splitlines()), len(self.lines()))
        self.assertFalse(state["live"])
        self.assertFalse(self.tops.pending(text, state))

    def test_a_document_with_edits_not_applied_is_kept_as_typed(self):
        text = self.opened()
        text.body = "[0:01.0 - 0:02.0] my own typing\n" + text.body
        before = text.body
        again, note = self.cops.open_captions(self.scene, [])
        self.assertIs(again, text)
        self.assertEqual(text.body, before)
        self.assertIn("edits not applied yet", note)

    def test_a_clean_document_is_made_again_from_the_timeline(self):
        text = self.opened()
        self.lines()[0].text = "changed on the timeline"
        again, note = self.cops.open_captions(self.scene, [])
        self.assertEqual(note, "")
        self.assertIn("changed on the timeline", again.body)

    def test_open_gives_every_caption_an_id_and_the_state_remembers_the_timeline(self):
        self.made()
        text, _ = self.cops.open_captions(self.scene, [])
        self.assertTrue(all(s.get("bfacw_cid") for s in self.lines()))
        self.assertEqual(self.cops.timeline_signature(self.tops.state_of(text)), self.tops.state_of(text)["sig"])


class TestApply(_Env):

    def test_a_clean_apply_changes_the_strips_and_makes_the_text_again(self):
        text = self.opened()
        rows = text.body.split("\n")
        rows[0] += " and more"
        text.body = "\n".join(rows)
        out = self.cops.apply(text)
        self.assertEqual(out["status"], "ok")
        self.assertTrue(self.lines()[0].text.endswith("and more"))
        self.assertFalse(self.tops.pending(text))
        self.assertIn("and more", text.body)
        self.assertIn("Captions:", out["message"])

    def test_no_change_is_nothing(self):
        text = self.opened()
        out = self.cops.apply(text)
        self.assertEqual((out["status"], out["changed"]), ("nothing", False))

    def test_a_flagged_line_applies_nothing_and_leaves_the_text_as_typed(self):
        text = self.opened()
        before = [(s.name, s.text, s.left_handle) for s in self.lines()]
        rows = text.body.split("\n")
        rows[0] = rows[0].replace("[0:", "[soon:", 1)          # a time that can't be read
        rows[1] += " also edited"                              # and another edit that would apply on its own
        typed = "\n".join(rows)
        text.body = typed
        out = self.cops.apply(text)
        self.assertEqual(out["status"], "flagged")
        self.assertFalse(out["changed"])
        self.assertIn("fixing first", out["message"])
        self.assertEqual([f["reason"] for f in out["flags"]], ["bad_time"])
        self.assertEqual(text.body, typed)                      # exactly as typed
        self.assertEqual(before, [(s.name, s.text, s.left_handle) for s in self.lines()])

    def test_an_absorbed_line_with_a_typo_deletes_nothing(self):
        text = self.opened()
        rows = text.body.split("\n")
        rows[0] = rows[0].replace(" - ", " - 0:0x", 1)
        del rows[1]
        text.body = "\n".join(rows)
        n = len(self.lines())
        out = self.cops.apply(text)
        self.assertEqual(out["status"], "flagged")
        self.assertEqual(len(self.lines()), n)

    def test_a_timeline_that_changed_since_the_text_was_made_applies_nothing(self):
        text = self.opened()
        rows = text.body.split("\n")
        rows[0] += " typed"
        text.body = "\n".join(rows)
        self.lines()[2].text = "changed by someone else"
        out = self.cops.apply(text)
        self.assertEqual(out["status"], "stale")
        self.assertIn("The captions changed on the timeline since this text was made (1 line)", out["message"])
        self.assertIn("press Refresh from Timeline", out["message"])
        self.assertIn("copy them first", out["message"])
        self.assertTrue(text.body.split("\n")[0].endswith("typed"))
        self.assertEqual(self.lines()[2].text, "changed by someone else")
        self.assertEqual(self.cops.stale_lines(self.tops.state_of(text)), 1)

    def test_every_kind_of_change_on_the_timeline_makes_it_stale(self):
        for change in (lambda s: setattr(s.scene, "frame_start", 10),
                       lambda s: s.scene.sequence_editor.strips.remove(s.lines()[0]),
                       lambda s: setattr(s.lines()[1], "right_handle", s.lines()[1].right_handle - 2)):
            _STATE["scenes"].clear()
            self.setUp()
            text = self.opened()
            self.assertEqual(self.cops.timeline_signature(self.tops.state_of(text)), self.tops.state_of(text)["sig"])
            change(self)
            self.assertNotEqual(self.cops.timeline_signature(self.tops.state_of(text)), self.tops.state_of(text)["sig"])
            self.assertEqual(self.cops.apply(text)["status"], "stale")

    def test_removing_most_of_the_captions_asks_first(self):
        text = self.opened()
        total = len(self.lines())
        text.body = text.body.split("\n")[0] + "\n"
        dry = self.cops.apply(text, dry_run=True)
        self.assertTrue(dry["needs_confirm"])
        self.assertEqual((dry["removed"], dry["total"]), (total - 1, total))
        self.assertEqual(len(self.lines()), total)
        out = self.cops.apply(text)
        self.assertEqual(out["status"], "confirm")
        self.assertIn("removes {:d} of {:d} captions".format(total - 1, total), out["message"])
        self.assertEqual(len(self.lines()), total)
        out = self.cops.apply(text, confirm=True)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(len(self.lines()), 1)

    def test_removing_a_few_does_not_ask(self):
        text = self.opened()
        total = len(self.lines())
        text.body = "\n".join(text.body.split("\n")[1:])
        out = self.cops.apply(text)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(len(self.lines()), total - 1)

    def test_there_is_no_live_path(self):
        text = self.opened()
        rows = text.body.split("\n")
        rows[0] += " x"
        text.body = "\n".join(rows)
        out = self.cops.apply(text, keep_text=True)                 # Live's argument: ignored, the text is made again
        self.assertEqual(out["status"], "ok")
        self.assertEqual(text.body, self.cops.ce.make_document(self.A.captions_of(self.scene))[0])

    def test_a_retime_onto_a_foreign_strip_is_flagged_on_its_line_before_anything_changes(self):
        lines = self.made()
        self.opened_text = self.cops.open_captions(self.scene, [])[0]
        text = self.opened_text
        title = TC._Strip("Title", "TEXT", lines[0].channel, 2000, 2060)
        self.scene.sequence_editor.strips.append(title)
        state = self.tops.state_of(text)
        state["sig"] = self.cops.timeline_signature(state)          # the title is not one of the document's captions
        text[self.tops.te.PROP] = state
        rows = text.body.split("\n")
        rows[0] = "[1:23.5 - 1:24.0] " + rows[0].split("] ", 1)[1]
        text.body = "\n".join(rows)
        out = self.cops.apply(text)
        self.assertEqual(out["status"], "flagged")
        self.assertEqual(out["flags"][0]["reason"], "no_strip_room")
        self.assertEqual(out["flags"][0]["line"], 1)
        self.assertEqual(lines[0].left_handle, 36)


class TestInsertAtPlayhead(_Env):

    def _insert(self, text, frame):
        self.scene.frame_current = frame
        op = self.op(self.cops.BFACW_OT_captions_insert_at_playhead)
        self.assertEqual(op.execute(self.ctx(text)), {'FINISHED'})
        return op

    def test_in_a_gap_it_puts_a_selected_placeholder_line_at_its_place(self):
        text = self.opened()
        self._insert(text, 200)                                  # between the second and third captions
        rows = text.body.split("\n")
        self.assertEqual(rows[2], "[0:08.3 - 0:09.5] New caption")
        self.assertEqual(text.current_line_index, 2)
        self.assertEqual(text.selected, (2, 18, 2, 29))
        self.assertIn("type its text", self.reports[-1][1])

    def test_it_changes_the_text_only(self):
        text = self.opened()
        before = [(s.name, s.text) for s in self.lines()]
        self._insert(text, 200)
        self.assertEqual(before, [(s.name, s.text) for s in self.lines()])
        self.assertTrue(self.tops.pending(text))

    def test_before_the_first_and_after_the_last(self):
        text = self.opened()
        self._insert(text, 2)
        self.assertTrue(text.body.split("\n")[0].endswith("New caption"))
        self.assertEqual(text.current_line_index, 0)
        text = self.opened()
        self._insert(text, 5000)
        rows = [r for r in text.body.split("\n") if r]
        self.assertTrue(rows[-1].endswith("New caption"))

    def test_inside_a_caption_the_cursor_goes_there_and_the_message_says_to_split_it(self):
        text = self.opened()
        before = text.body
        self._insert(text, 60)
        self.assertEqual(text.body, before)
        self.assertEqual(text.current_line_index, 0)
        self.assertIn("press Enter", self.reports[-1][1])
        self.assertIn("line 1", self.reports[-1][1])

    def test_it_is_an_undo_step_and_only_for_captions_documents(self):
        self.assertIn('UNDO', self.cops.BFACW_OT_captions_insert_at_playhead.bl_options)
        self.assertIn('UNDO', self.cops.BFACW_OT_transcript_add_as_caption.bl_options)
        plain = _Text("notes")
        self.assertFalse(self.cops.BFACW_OT_captions_insert_at_playhead.poll(self.ctx(plain)))

    def test_what_is_typed_applies_as_a_new_caption(self):
        text = self.opened()
        self._insert(text, 200)
        text.body = text.body.replace("New caption", "typed by me")
        out = self.cops.apply(text)
        self.assertEqual(out["status"], "ok")
        self.assertTrue([s for s in self.lines() if s.text == "typed by me"])


class TestModeSwitch(_Env):

    def _transcript_text(self, clip):
        text = self.bpy.data.texts.new("talk transcript")
        text.body = "[0:01.0] hello\n"
        text[self.tops.te.PROP] = {"schema": 1, "source": self.tops._norm(self.tops.strip_path(clip)), "scene": "Scene",
                                   "path": "x", "applied": self.tops._hash(text.body), "follow": True, "live": False}
        return text

    def test_from_the_transcript_to_the_captions_of_the_same_clip(self):
        self.made()
        text = self._transcript_text(self.clip)
        ctx = self.ctx(text)
        op = self.op(self.cops.BFACW_OT_text_mode, mode="CAPTIONS")
        self.assertEqual(op.execute(ctx), {'FINISHED'})
        shown = ctx.space_data.text
        self.assertEqual(self.tops.state_of(shown)["mode"], "captions")
        self.assertEqual(len(shown.body.splitlines()), len(self.lines()))
        self.assertEqual(json.loads(self.tops.state_of(shown)["keys"]), [self.ops.source_key("//media/talk.wav")])

    def test_the_active_mode_is_a_no_op(self):
        self.made()
        text = self._transcript_text(self.clip)
        op = self.op(self.cops.BFACW_OT_text_mode, mode="TRANSCRIPT")
        ctx = self.ctx(text)
        self.assertEqual(op.execute(ctx), {'FINISHED'})
        self.assertIs(ctx.space_data.text, text)

    def test_with_no_captions_yet_it_says_so_and_offers_auto_captions(self):
        clip = _clip(self.scene)
        text = self._transcript_text(clip)
        asked = []
        self.cops._auto_captions_dialog = lambda context: asked.append(True)
        op = self.op(self.cops.BFACW_OT_text_mode, mode="CAPTIONS")
        ctx = self.ctx(text)
        self.assertEqual(op.execute(ctx), {'CANCELLED'})
        self.assertIs(ctx.space_data.text, text)                 # nothing was opened
        self.assertEqual(asked, [True])
        self.assertIn("No captions on these clips yet", self.reports[-1][1])

    def test_from_the_captions_to_the_transcript_of_their_clip(self):
        text = self.opened()
        made = self._transcript_text(self.clip)
        seen = []
        self.tops.open_transcript = lambda scene, strip, path="": seen.append(strip.name) or (made, "")
        ctx = self.ctx(text)
        op = self.op(self.cops.BFACW_OT_text_mode, mode="TRANSCRIPT")
        self.assertEqual(op.execute(ctx), {'FINISHED'})
        self.assertEqual(seen, [self.clip.name])
        self.assertIs(ctx.space_data.text, made)

    def test_from_the_captions_when_the_transcript_is_missing_it_says_why_and_stays(self):
        text = self.opened()

        def problem(scene, strip, path=""):
            raise self.tops._Problem("“speech” hasn't been transcribed yet")
        self.tops.open_transcript = problem
        ctx = self.ctx(text)
        op = self.op(self.cops.BFACW_OT_text_mode, mode="TRANSCRIPT")
        self.assertEqual(op.execute(ctx), {'CANCELLED'})
        self.assertIs(ctx.space_data.text, text)
        self.assertIn("hasn't been transcribed", self.reports[-1][1])


class TestBridge(_Env):

    def _flagged(self, line_text, flag_text):
        self.made()
        text = self.bpy.data.texts.new("talk transcript")
        text.body = "[0:01.5] Hello\n[0:03.0] {:s}\n[0:09.5] Today we\n".format(line_text)
        flags = [{"line": 2, "reason": "no_audio", "text": flag_text, "message": "x"}]
        text[self.tops.te.PROP] = {"schema": 1, "source": self.tops._norm(self.tops.strip_path(self.clip)), "scene": "Scene",
                                   "path": "x", "applied": self.tops._hash(text.body), "flags": json.dumps(flags),
                                   "follow": True, "live": False}
        text.current_line_index = 1
        return text

    def test_the_typed_part_and_the_time_of_a_line(self):
        text = self._flagged("some words zebra crossing", "zebra crossing")
        state = self.tops.state_of(text)
        self.assertEqual(self.cops._typed_part(text, state, text.body.split("\n")[1]), "zebra crossing")
        self.assertEqual(self.cops._line_time(text, state, 1, self.scene), 3.0)
        self.assertEqual(self.cops._line_time(text, state, 5, self.scene), 9.5 + 0.1)    # no mark of its own: the one before
        self.assertEqual(self.cops.no_audio_line(text), 1)
        text.current_line_index = 0
        self.assertIsNone(self.cops.no_audio_line(text))

    def test_the_line_becomes_a_caption_after_the_one_it_stands_inside_and_leaves_the_transcript(self):
        text = self._flagged("some words zebra crossing", "zebra crossing")
        ctx = self.ctx(text)
        op = self.op(self.cops.BFACW_OT_transcript_add_as_caption)
        self.assertTrue(self.cops.BFACW_OT_transcript_add_as_caption.poll(ctx))
        self.assertEqual(op.execute(ctx), {'FINISHED'})
        self.assertEqual(text.body.split("\n")[1], "[0:03.0] some words")                # the typed text is gone from it
        shown = ctx.space_data.text
        self.assertEqual(self.tops.state_of(shown)["mode"], "captions")
        rows = shown.body.split("\n")
        k = [i for i, r in enumerate(rows) if r.endswith("zebra crossing")][0]
        start = float(rows[k].split(" - ")[0].split(":")[1].rstrip("]").replace("[", ""))
        first = self.lines()[0]                                                           # the caption 3.0 s is inside
        self.assertAlmostEqual(start, (first.right_handle - 1) / 24.0, delta=0.06)
        self.assertEqual(shown.current_line_index, k)
        self.assertTrue(self.tops.pending(shown))                                         # nothing is on the timeline yet
        self.assertIn("zebra crossing", self.reports[-1][1])

    def test_a_whole_line_typed_with_no_audio_is_removed_from_the_transcript(self):
        text = self._flagged("zebra", "zebra")
        op = self.op(self.cops.BFACW_OT_transcript_add_as_caption)
        self.assertEqual(op.execute(self.ctx(text)), {'FINISHED'})
        self.assertNotIn("zebra", text.body)

    def test_the_operator_is_not_offered_off_a_flagged_line_or_in_captions(self):
        text = self._flagged("zebra", "zebra")
        text.current_line_index = 0
        self.assertFalse(self.cops.BFACW_OT_transcript_add_as_caption.poll(self.ctx(text)))
        cap_text, _ = self.cops.open_captions(self.scene, [])
        self.assertFalse(self.cops.BFACW_OT_transcript_add_as_caption.poll(self.ctx(cap_text)))


class TestRegistration(_Env):

    def test_register_and_unregister_leave_nothing_behind(self):
        self.cops.register()
        handlers = self.bpy.app.handlers.depsgraph_update_post
        self.assertEqual(len(handlers), 1)
        km = self.keymaps.maps[0]
        self.assertEqual((km.name, km.space_type), ("Text", 'TEXT_EDITOR'))
        item = km.keymap_items.items[0]
        self.assertEqual(item.args[:3], ("bfacw.captions_insert_at_playhead", 'I', 'PRESS'))
        self.assertEqual(item.kwargs, {"ctrl": True, "shift": True})
        self.cops.unregister()
        self.assertEqual(handlers, [])
        self.assertEqual(km.keymap_items.removed, [item])
        self.cops.unregister()                                    # twice is fine

    def test_a_timeline_change_marks_the_timer_to_look_once(self):
        self.cops.take_dirty()
        self.assertFalse(self.cops.take_dirty())
        self.cops._on_depsgraph(self.scene)
        self.assertTrue(self.cops.take_dirty())
        self.assertFalse(self.cops.take_dirty())


class TestFillersFromTheSequencer(_Env):
    """Remove Filler Words from the Strip menu: the selected clip's transcript, nothing made before the dialog is confirmed."""

    def setUp(self):
        super().setUp()
        self.view_calls = []
        self.tops.find_transcript = lambda media, strips=None: "t.json"
        self.tops.covered_problem = lambda scene, strip, path, **_kw: ""
        patch = mock.patch("os.path.isfile", lambda p: True)
        patch.start()
        self.addCleanup(patch.stop)

    def _op(self):
        return self.op(self.tops.BFACW_OT_transcript_remove_fillers, text_name="")

    def test_no_selected_clip_is_said_plainly_and_an_unselected_active_strip_is_not_used(self):
        clip = _clip(self.scene)
        clip.select = False
        self.scene.sequence_editor.active_strip = clip
        ctx = self.ctx(_Text("notes"))
        self.assertFalse(self.tops.BFACW_OT_transcript_remove_fillers.poll(ctx))
        with self.assertRaises(self.tops._Problem):
            self._op()._target(ctx)

    def test_two_clips_of_different_files_say_select_one_clip(self):
        _clip(self.scene, "a", "//a.wav")
        _clip(self.scene, "b", "//b.wav", channel=2)
        with self.assertRaises(self.tops._Problem) as caught:
            self._op()._target(self.ctx(_Text("notes")))
        self.assertIn("Select one clip", str(caught.exception))

    def test_a_movie_and_its_sound_are_one_clip_and_nothing_is_made_by_looking(self):
        _clip(self.scene, "snd", "//media/talk.wav")
        _clip(self.scene, "mov", "//media/talk.wav", channel=2, type_="MOVIE")
        texts = len(self.bpy.data.texts)
        text, state, scene, strip = self._op()._target(self.ctx(_Text("notes")))
        self.assertIsNone(text)
        self.assertEqual((state["source"], state["transcript"], scene), (self.tops._norm("//media/talk.wav"), "t.json", self.scene))
        self.assertEqual(len(self.bpy.data.texts), texts)                      # no text block, no strip property
        self.assertEqual([s.get("bfacw_transcript_text") for s in self.scene.sequence_editor.strips], [None, None])

    def test_an_open_document_with_unapplied_edits_is_named_in_the_refusal(self):
        clip = _clip(self.scene, "snd", "//media/talk.wav")
        text = self.bpy.data.texts.new("talk transcript")
        text.body = "[0:01.0] changed words\n"
        text[self.tops.te.PROP] = {"schema": 1, "source": self.tops._norm("//media/talk.wav"), "scene": "Scene", "path": "x",
                                   "applied": "something else", "follow": True, "live": False}
        op = self._op()
        wm = types.SimpleNamespace(invoke_props_dialog=lambda *a, **k: self.fail("no dialog"))
        ctx = self.ctx(_Text("notes"))
        ctx.window_manager = wm
        self.assertEqual(op.invoke(ctx, None), {'CANCELLED'})
        self.assertIn("“talk transcript” has unapplied edits: apply or undo them in the Text Editor first", self.reports[-1][1])
        del clip

    def test_in_a_captions_document_it_polls_on_the_selected_clip_not_the_document(self):
        self.made()
        cap_text, _ = self.cops.open_captions(self.scene, [])
        self.assertTrue(self.tops.BFACW_OT_transcript_remove_fillers.poll(self.ctx(cap_text)))     # the clip is selected
        self.clip.select = False
        self.assertFalse(self.tops.BFACW_OT_transcript_remove_fillers.poll(self.ctx(cap_text)))

    def test_the_transcript_only_operators_are_not_offered_in_a_captions_document(self):
        cap_text = self.opened()
        for cls in (self.tops.BFACW_OT_transcript_remove_silences, self.tops.BFACW_OT_transcript_make_captions):
            self.assertFalse(cls.poll(self.ctx(cap_text)), cls.__name__)


class TestWords(_Env):

    def test_the_apply_tooltip_and_the_toggle_say_what_the_mode_does(self):
        text = self.opened()
        cls = self.tops.BFACW_OT_transcript_apply
        got = cls.description(self.ctx(text), None)
        self.assertIn("Change the captions on the timeline", got)
        self.assertIn("The cut is not touched", got)
        self.assertEqual(self.tops.BFACW_OT_transcript_toggle.bl_label, "Document Option")
        live = self.tops.BFACW_OT_transcript_toggle.description(self.ctx(text), types.SimpleNamespace(option="live"))
        self.assertIn("Live is for Edit by Transcript; in Edit Captions press Apply", live)

    def test_live_cannot_be_turned_on_in_a_captions_document(self):
        text = self.opened()
        op = self.op(self.tops.BFACW_OT_transcript_toggle, option="live", text_name="")
        self.assertEqual(op.execute(self.ctx(text)), {'CANCELLED'})
        self.assertFalse(self.tops.state_of(text).get("live"))
        self.assertIn("press Apply", self.reports[-1][1])


if __name__ == "__main__":
    unittest.main()
