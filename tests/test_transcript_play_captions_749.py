# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
#749: the transcript header's play button plays from the text cursor's line (pressed, with a pause icon, while the
Sequencer plays), Jump to Playhead keeps a button of its own; Auto Captions and Make Captions share one memory of the
last run (on the Sequencer's scene), a regenerate starts from what the captions on the timeline were made with, and
Reset to Defaults.  No Blender: the stand-in ``bpy`` of ``test_captions``.

Run with::

    python -m unittest discover -s tests -p "test_transcript_play_captions_749.py" -v
"""

__all__ = ()

import re
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

import test_captions as C
import test_transcript_edit_dead_strips as D


class _Row:
    def __init__(self):
        self.calls = []

    def operator(self, idname, **kw):
        self.calls.append((idname, kw))
        return types.SimpleNamespace()

    def __getattr__(self, name):
        return lambda *a, **k: self.calls.append((name, k)) or types.SimpleNamespace()


class _PlayRig(D.TestPlayFromLineAndMakeCaptions):
    """The rig of #595's play tests (screen, Sequencer area, play stand-in) without its tests."""


for _name in [n for n in dir(_PlayRig) if n.startswith("test")]:
    setattr(_PlayRig, _name, None)


class TestPlayButton(_PlayRig):
    """The play icon is Play from Line; Jump to Playhead is its own button."""

    def setUp(self):
        super().setUp()
        self.ops._context_text = lambda ctx: self.text
        self.ops.state_of = lambda text: {"scene": "Scene", "source": "c:/talk.mp4", "transcript": "t.json"}

    def _header(self):
        seen = []

        class _Layout:
            emboss = 'NORMAL'

            def separator(self_):
                pass

            def row(self_, align=False):
                row = _Row()
                seen.append(row)
                return row

        self.ops._draw_header(types.SimpleNamespace(layout=_Layout()), self.ctx)
        return {idname: kw for idname, kw in seen[0].calls}

    def test_the_play_icon_is_play_from_line_and_jump_to_playhead_is_a_button_of_its_own(self):
        buttons = self._header()
        play, jump = buttons["bfacw.transcript_seek"], buttons["bfacw.transcript_jump_to_playhead"]
        self.assertEqual(play["icon"], self.ops.safe_icon('PLAY'))
        self.assertFalse(play["depress"])
        self.assertEqual(play["text"], "")
        self.assertEqual(jump["icon"], self.ops.safe_icon('CURSOR'))        # "go to", not "play"
        self.assertNotIn(jump["icon"], (self.ops.safe_icon('PLAY'), self.ops.safe_icon('PAUSE')))

    def test_the_button_shows_pressed_with_a_pause_icon_while_the_sequencer_plays_wherever_it_was_started(self):
        self.screen.is_animation_playing = True                  # started in the Sequencer, not by this button
        play = self._header()["bfacw.transcript_seek"]
        self.assertTrue(play["depress"])
        self.assertEqual(play["icon"], self.ops.safe_icon('PAUSE'))
        self.screen.is_animation_playing = False
        self.assertFalse(self._header()["bfacw.transcript_seek"]["depress"])

    def test_a_press_plays_from_the_cursor_line_and_the_next_press_stops_it(self):
        self.text.current_line_index = 4
        op = self.ops.BFACW_OT_transcript_seek()
        op.line, op.play, op.text_name = -1, True, ""                      # the header button passes nothing
        op.text = lambda ctx: self.text
        op.report = lambda *a: self.log.append(("report", a))
        self.assertEqual(op.execute(self.ctx), {'FINISHED'})
        self.assertEqual(self.log, [("seek", 4), ("play", self.sequencer)])
        self.assertTrue(self._header()["bfacw.transcript_seek"]["depress"])
        self.log.clear()
        self.assertEqual(op.execute(self.ctx), {'FINISHED'})
        self.assertEqual(self.log, [("play", self.sequencer)])             # stopped, no seek
        self.assertFalse(self._header()["bfacw.transcript_seek"]["depress"])

    def test_a_line_without_audio_says_so_and_plays_nothing(self):
        self.ops.seek_line = lambda text, line: False
        op = self.ops.BFACW_OT_transcript_seek()
        op.line, op.play, op.text_name = -1, True, ""
        op.text = lambda ctx: self.text
        said = []
        op.report = lambda kind, msg: said.append(msg)
        self.assertEqual(op.execute(self.ctx), {'CANCELLED'})
        self.assertIn("has no audio behind it", said[0])
        self.assertFalse(self.screen.is_animation_playing)

    def test_the_tooltips_say_what_each_button_does(self):
        self.assertIn("Play", self.ops.BFACW_OT_transcript_seek.bl_description)
        self.assertIn("Jump to the playhead", self.ops.BFACW_OT_transcript_jump_to_playhead.bl_description)


class _PScene(C._Scene):
    """A scene with custom properties (what the dialogs keep their settings in)."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._props = {}

    def get(self, key, default=None):
        return self._props.get(key, default)

    def __setitem__(self, key, value):
        self._props[key] = value


class _Case(C._OpsCase):

    def setUp(self):
        super().setUp()
        self.cm = self.ops.cm
        self.scene = _PScene()
        C._STATE["scenes"]["Scene"] = self.scene
        self.ops.bpy.context.scene = self.scene
        self.cm.MEMORY.forget_session()
        self.addCleanup(self.cm.MEMORY.forget_session)
        self.clip = C._clip(self.scene)
        saved = sys.modules.get(C._PKG + ".transcript_edit_ops")
        sys.modules[C._PKG + ".transcript_edit_ops"] = types.SimpleNamespace(captions_made=lambda *a: None)
        self.addCleanup(lambda: sys.modules.pop(C._PKG + ".transcript_edit_ops", None) if saved is None
                        else sys.modules.update({C._PKG + ".transcript_edit_ops": saved}))

    def _op(self):
        return C.TestCaptionStrips._operator(self)[0]

    def _run(self, op, **look):
        for name, value in look.items():
            setattr(op, name, value)
        op.transcript_path = self.transcript
        with self._measured():
            self.assertEqual(op.execute(types.SimpleNamespace(scene=self.scene)), {'FINISHED'})
        return op

    def _invoke(self, op, **given):
        op.properties = types.SimpleNamespace(is_property_set=lambda name: name in given)
        wm = types.SimpleNamespace(invoke_props_dialog=lambda *a, **k: {'RUNNING_MODAL'})
        self.assertEqual(op.invoke(types.SimpleNamespace(window_manager=wm, scene=self.scene), None), {'RUNNING_MODAL'})
        return op


LOOK = dict(style="BOLD_POP", position="TOP", margin=12, animate="BOTH", line_animation="SLIDE_UP",
            word_animation="POP", line_easing="STYLE", word_easing="STYLE", speed="FAST", case="UPPER", bold="ON",
            italic="OFF", size=1.25, set_text_color=True, text_color=(0.2, 0.4, 0.6, 1.0), set_highlight_color=True,
            highlight_color=(0.9, 0.1, 0.3, 1.0), max_chars=24, lines="2")


class TestRemembered(_Case):

    def test_a_run_remembers_its_options_and_not_what_is_per_run(self):
        self.assertEqual(self.cm.MEMORY.recall(self.scene), {})
        self._run(self._op(), **LOOK, language="en", replace_edited=True)
        kept = self.cm.MEMORY.recall(self.scene)
        for name, value in LOOK.items():
            self.assertEqual(kept[name], list(value) if isinstance(value, tuple) else value, name)
        self.assertEqual(kept["language"], "en")
        for per_run in ("transcript_path", "replace_edited", "speaker_list", "speakers", "speaker_labels", "animation"):
            self.assertNotIn(per_run, kept)
        self.assertNotIn("font_file", kept)                      # only with a font file chosen

    def test_a_failed_run_remembers_nothing(self):
        op = self._op()
        op.style = "BOLD_POP"
        self.assertEqual(op.execute(types.SimpleNamespace(scene=self.scene)), {'CANCELLED'})      # no transcript in this build
        self.assertEqual(self.cm.MEMORY.recall(self.scene), {})

    def test_the_next_dialog_opens_with_the_last_run_and_says_so(self):
        self._run(self._op(), **LOOK)
        self.scene.sequence_editor.strips[:] = [self.clip]             # no captions on the timeline any more
        for s in list(self.lines()) + list(self.words()):
            self.scene.sequence_editor.strips.remove(s)
        fresh = self._invoke(self._op())
        self.assertEqual((fresh.style, fresh.position, fresh.margin, fresh.speed), ("BOLD_POP", "TOP", 12, "FAST"))
        self.assertEqual(tuple(fresh.text_color), (0.2, 0.4, 0.6, 1.0))
        self.assertEqual(self.ops._ORIGIN["text"], "Settings of your last run")

    def test_make_captions_opens_the_same_dialog_so_it_shows_the_same_settings(self):
        self.cm.MEMORY.remember(self.scene, {"style": "BOXED", "position": "MIDDLE"})
        opened = []
        sequencer = types.SimpleNamespace(type='SEQUENCE_EDITOR', width=900, height=500,
                                          regions=[types.SimpleNamespace(type='WINDOW')])
        # Make Captions calls bfacw.auto_captions('INVOKE_DEFAULT', transcript_path=...): the one operator with the one memory
        source = Path(self.ops.__file__).parent.joinpath("transcript_edit_ops.py").read_text(encoding="utf-8")
        self.assertIn("bpy.ops.bfacw.auto_captions('INVOKE_DEFAULT', transcript_path=", source)
        op = self._invoke(self._op(), transcript_path=True)
        self.assertEqual((op.style, op.position), ("BOXED", "MIDDLE"))
        self.assertEqual((opened, sequencer.type), ([], 'SEQUENCE_EDITOR'))

    def test_a_value_that_does_not_fit_is_dropped_on_its_own(self):
        self.cm.MEMORY.remember(self.scene, {"style": "NOPE", "position": "TOP", "margin": 99, "size": "big",
                                             "speed": "FAST", "lines": "9", "text_color": [2, 0, 0, 1],
                                             "font_choice": "FONT:Gone", "bold": "ON", "extra": 1,
                                             "max_chars": True})
        op = self._invoke(self._op())
        self.assertEqual((op.style, op.margin, op.size, op.lines, op.max_chars), ("CLEAN", 0, 1.0, "STYLE", 0))
        self.assertEqual((op.position, op.speed, op.bold), ("TOP", "FAST", "ON"))
        self.assertEqual(op.font_choice, "STYLE")
        self.assertEqual(tuple(op.text_color), (1, 1, 1, 1))

    def test_an_option_the_caller_passed_is_kept(self):
        self.cm.MEMORY.remember(self.scene, {"style": "BOXED", "position": "TOP"})
        op = self._op()
        op.style = "BOLD_POP"
        self._invoke(op, style=True)
        self.assertEqual((op.style, op.position), ("BOLD_POP", "TOP"))

    def test_an_undo_does_not_roll_the_memory_back_and_a_file_load_forgets_the_copy(self):
        self.cm.MEMORY.remember(self.scene, {"position": "TOP"})
        saved = self.scene._props[self.cm.PROP]
        self.cm.MEMORY.remember(self.scene, {"position": "MIDDLE"})
        self.scene._props[self.cm.PROP] = saved                       # Ctrl+Z took the property back
        self.assertEqual(self.cm.MEMORY.recall(self.scene), {"position": "MIDDLE"})
        self.ops._forget_session()
        self.scene._props.clear()
        self.assertEqual(self.cm.MEMORY.recall(self.scene), {})

    def test_a_scene_property_that_is_not_json_is_no_memory(self):
        for bad in ("not json", "[1, 2]", 5):
            self.scene._props[self.cm.PROP] = bad
            self.assertEqual(self.cm.MEMORY.recall(self.scene), {})

    def test_the_memory_is_a_property_of_its_own_beside_level_voices(self):
        self.assertEqual(self.cm.PROP, "bfacw_caption_settings")
        import test_level_voice_697 as T
        self.assertNotEqual(self.cm.PROP, T.LV.SETTINGS_PROP)

    def test_the_dialogs_options_are_not_kept_by_blender_so_the_scene_is_the_one_memory(self):
        source = Path(self.ops.__file__).read_text(encoding="utf-8")
        body = source.split("class BFACW_OT_auto_captions(Operator)", 1)[1].split("    @classmethod\n    def poll", 1)[0]
        seen = {block.split(":", 1)[0]: "SKIP_SAVE" in block for block in re.split(r"\n    (?=\w+: \w+Property)", body)[1:]}
        for name in self.cm.KEYS:
            self.assertTrue(seen.get(name), name)
        self.assertTrue(seen["reset_defaults"])

    def test_the_chat_tool_does_not_read_the_memory(self):
        self.cm.MEMORY.remember(self.scene, {"style": "BOXED", "position": "TOP"})
        with mock.patch.object(self.cm.MEMORY, "recall", side_effect=AssertionError("the tool read the memory")):
            reply = self.ops.tool_add_captions(["speech"], "CLEAN", None, self.transcript)
        self.assertNotEqual(reply.get("status"), "error", reply)
        self.assertTrue(all(s.get("bfacw_caption")["style"] == "CLEAN" for s in self.lines()))
        self.assertEqual(self.cm.MEMORY.recall(self.scene), {"style": "BOXED", "position": "TOP"})   # and does not write it


class TestFromTheTimeline(_Case):

    def _roundtrip(self, **look):
        self._run(self._op(), **look)
        return self.ops._timeline_settings(self.scene, [self.clip])

    def test_the_tags_of_the_captions_give_back_what_they_were_made_with(self):
        got = self._roundtrip(**LOOK)
        for name, value in LOOK.items():
            self.assertEqual(got[name], list(value) if isinstance(value, tuple) else value, name)

    def test_the_defaults_come_back_as_the_defaults(self):
        got = self._roundtrip()
        for name in ("style", "animate", "position", "margin", "case", "bold", "italic", "size", "line_easing",
                     "word_easing", "speed", "set_text_color", "set_highlight_color", "font_choice", "max_chars", "lines"):
            self.assertEqual(got[name], self.cm.DEFAULTS[name], name)
        self.assertNotIn("language", got)                      # the tag does not hold it: the last run's stands

    def test_every_style_and_animation_choice_makes_the_same_captions_again(self):
        for style in C.cap.STYLES:
            for animate, line, word in (("STYLE", None, None), ("NONE", None, None), ("LINE", "FADE", None),
                                        ("WORD", None, "RISE"), ("BOTH", "SLIDE_UP", "POP")):
                self.scene.sequence_editor.strips[:] = [self.clip]
                op = self._op()
                self._run(op, style=style, animate=animate, line_animation=line or "FADE", word_animation=word or "HIGHLIGHT")
                got = self.ops._timeline_settings(self.scene, [self.clip])
                again = self._op()
                for name, value in got.items():
                    setattr(again, name, value)
                made = self.ops.cap.resolve_animation(style, again.animate, None if again.animate == "STYLE" else again.line_animation,
                                                      None if again.animate == "STYLE" else again.word_animation)
                first = self.ops.cap.resolve_animation(style, animate, None if animate == "STYLE" else line,
                                                       None if animate == "STYLE" else word)
                self.assertEqual((made["line"], made["word"]), (first["line"], first["word"]), (style, animate))

    def test_a_tag_from_before_the_look_holds_only_the_style(self):
        tag = {"source": "x", "style": "BOXED", "role": "line", "chars": 30, "lines": 2, "frame": [1920, 1080]}
        got = self.cm.from_tag(tag, (1920, 1080))
        for name in ("animate", "position", "margin", "speed", "line_easing", "line_animation", "word_animation"):
            self.assertNotIn(name, got)
        self.assertEqual(got["style"], "BOXED")
        self.assertEqual(self.cm.from_tag({"style": "nonsense"}, (1920, 1080)), {})
        self.assertEqual(self.cm.from_tag(None, (1920, 1080)), {})

    def test_the_captions_on_the_timeline_win_over_the_last_run_and_the_rest_comes_from_the_last_run(self):
        self._run(self._op(), style="BOLD_POP", position="TOP")                 # the timeline: Top
        self.cm.MEMORY.remember(self.scene, {"style": "BOXED", "position": "MIDDLE", "language": "es"})   # a later run elsewhere
        op = self._invoke(self._op())
        self.assertEqual((op.style, op.position), ("BOLD_POP", "TOP"))
        self.assertEqual(op.language, "es")                                        # the tag holds no language
        self.assertEqual(self.ops._ORIGIN["text"], "Settings of the captions on the timeline")

    def test_an_option_the_caller_passed_wins_over_the_timeline(self):
        self._run(self._op(), style="BOLD_POP", position="TOP")
        op = self._op()
        op.position = "MIDDLE"
        self._invoke(op, position=True)
        self.assertEqual((op.position, op.style), ("MIDDLE", "BOLD_POP"))

    def test_without_captions_over_the_selection_the_last_run_is_used(self):
        self._run(self._op(), style="BOLD_POP")
        other = C._clip(self.scene, "other", "//media/other.wav", channel=2)
        self.clip.select = False
        self.cm.MEMORY.remember(self.scene, {"style": "BOXED"})
        op = self._invoke(self._op())
        self.assertEqual(op.style, "BOXED")
        self.assertEqual(self.ops._ORIGIN["text"], "Settings of your last run")
        self.assertTrue(other.select)

    def test_a_font_file_and_a_font_of_the_file_are_read_back(self):
        tag = {"source": "x", "style": "CLEAN", "role": "line", "anim": "STYLE", "wanim": "NONE",
               "choices": {"font": "C:/fonts/Pacifico.ttf"}}
        got = self.cm.from_tag(tag, (1920, 1080))
        self.assertEqual((got["font_choice"], got["font_file"]), ("FILE", "C:/fonts/Pacifico.ttf"))
        tag["choices"] = {"font": "Pacifico"}
        self.assertEqual(self.cm.from_tag(tag, (1920, 1080), ["Pacifico"])["font_choice"], "FONT:Pacifico")
        self.assertNotIn("font_choice", self.cm.from_tag(tag, (1920, 1080), []))         # a font it can't place: the last run's stands


class TestReset(_Case):

    def test_reset_puts_every_remembered_option_back_and_switches_itself_off(self):
        op = self._op()
        for name, value in LOOK.items():
            setattr(op, name, value)
        op.reset_defaults = True
        self.ops._ORIGIN["text"] = "Settings of your last run"
        self.ops._reset_defaults(op, None)
        for name, value in self.cm.DEFAULTS.items():
            self.assertEqual(list(getattr(op, name)) if name in ("text_color", "highlight_color") else getattr(op, name), value, name)
        self.assertFalse(op.reset_defaults)
        self.assertEqual(self.ops._ORIGIN["text"], "")
        op.style = "BOXED"
        self.ops._reset_defaults(op, None)                                # called with the switch off: nothing changes
        self.assertEqual(op.style, "BOXED")

    def test_the_defaults_are_the_operators_own(self):
        import ast
        source = Path(self.ops.__file__).read_text(encoding="utf-8")
        body = source.split("class BFACW_OT_auto_captions(Operator)", 1)[1].split("    @classmethod" + chr(10) + "    def poll", 1)[0]
        blocks = {b.split(":", 1)[0]: b for b in re.split(chr(10) + r"    (?=\w+: \w+Property)", body)[1:]}
        checked = 0
        for name, value in self.cm.DEFAULTS.items():
            found = re.search(r"default=(\(?[-\w\"'. ,]+\)?)[,)]", blocks[name])
            if not found or found.group(1).startswith(("cap.", "list(")):
                continue
            got = ast.literal_eval(found.group(1))
            self.assertEqual(list(got) if isinstance(got, tuple) else got, value, name)
            checked += 1
        self.assertGreaterEqual(checked, 15)
        self.assertEqual(self.cm.DEFAULTS["case"], "STYLE")
        self.assertEqual(self.cm.DEFAULTS["speed"], "NORMAL")

    def test_the_dialog_draws_where_the_settings_are_from_and_the_reset_switch(self):
        layout = C._Layout()
        op = self._op()
        self.ops._ORIGIN["text"] = ""
        with mock.patch.object(self.ops, "_dialog_state", return_value=([], "")):
            op.layout = layout
            self.ops.BFACW_OT_auto_captions.draw(op, types.SimpleNamespace(scene=self.scene))
        self.assertIn(("prop", "reset_defaults"), layout.log)


if __name__ == "__main__":
    unittest.main()
