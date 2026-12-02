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

import json
import re
import shutil
import sys
import tempfile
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

    def row(self, **_kw):
        return self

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
        return {idname: kw for row in seen for idname, kw in row.calls}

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

    def test_make_captions_calls_the_auto_captions_dialog_with_the_transcript_and_nothing_else(self):
        op, strips = self._captions_op()
        self.assertEqual(op.invoke(self.ctx, None), {'FINISHED'})
        (kind, args, kwargs, area), = self.log
        self.assertEqual((kind, args, kwargs, area), ("captions", ('INVOKE_DEFAULT',), {"transcript_path": "t.json"},
                                                       self.sequencer))      # the look is the dialog's memory, not passed
        self.assertTrue(strips[0].select and not strips[1].select)
        self.assertEqual(op.bl_idname, "bfacw.transcript_make_captions")

    def test_the_header_is_redrawn_when_playback_starts_or_stops_in_every_text_editor(self):
        areas = [types.SimpleNamespace(redraws=0, as_pointer=(lambda n=n: n)) for n in (1, 2)]
        for a in areas:
            a.tag_redraw = (lambda a=a: setattr(a, "redraws", a.redraws + 1))
        self.ops._PLAY_SEEN.clear()
        window = types.SimpleNamespace(screen=self.screen)
        for _ in range(2):                                                   # the first look and the same state again
            for a in areas:
                self.ops._follow_play_state(window, a)
        self.assertEqual([a.redraws for a in areas], [1, 1])
        self.screen.is_animation_playing = True                             # started in the Sequencer
        self.assertEqual([self.ops._follow_play_state(window, a) for a in areas], [True, True])
        self.assertEqual([self.ops._follow_play_state(window, a) for a in areas], [False, False])
        self.screen.is_animation_playing = False
        self.assertEqual([self.ops._follow_play_state(window, a) for a in areas], [True, True])
        self.assertEqual([a.redraws for a in areas], [3, 3])

    def test_the_tick_looks_at_every_area_of_a_text_not_only_the_first(self):
        seen = []
        self.ops._transcript_areas = lambda: [(self.window, "a1", self.text), (self.window, "a2", self.text)]
        self.ops._follow_play_state = lambda window, area: seen.append(area)
        try:
            self.ops._tick_inner()
        except Exception:                                                    # the rest of the tick needs a real Blender
            pass
        self.assertEqual(seen[:2], ["a1", "a2"])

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
        for per_run in ("transcript_path", "replace_edited", "speakers", "speaker_labels", "animation"):
            self.assertTrue(seen.get(per_run), per_run)       # Blender's last-used memory must not carry them over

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
        return self.ops._timeline_settings(self.scene, [self.clip])[0]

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
                got = self.ops._timeline_settings(self.scene, [self.clip])[0]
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


class TestCarryOver(_Case):
    """#749 review: what is per run is not carried to the next dialog, and a transcript of another clip is refused."""

    def test_the_transcript_and_replace_edited_are_not_in_the_memory_and_not_set_by_it(self):
        self._run(self._op(), replace_edited=True)
        self.assertNotIn("transcript_path", self.cm.MEMORY.recall(self.scene))
        fresh = self._invoke(self._op())
        self.assertEqual((fresh.transcript_path, fresh.replace_edited), ("", False))

    def _tx(self, key, path="B.mp4"):
        return types.SimpleNamespace(media_key=lambda media: (key, 1), SCHEMA="x")

    def _doc(self, key):
        data = json.loads(C._SAMPLE.read_text(encoding="utf-8"))
        data["media"] = {"path": "D:/clips/A.mp4", "key": key}
        out = Path(tempfile.mkdtemp(dir=str(Path(C._SAMPLE).parent.parent / "data"))) / "t.json"
        out.write_text(json.dumps(data), encoding="utf-8")
        self.addCleanup(lambda: shutil.rmtree(out.parent, ignore_errors=True))
        return str(out)

    def test_a_transcript_of_another_clip_is_refused_naming_both_files(self):
        with mock.patch.object(self.ops, "_transcripts", return_value=self._tx("bbbb")):
            with self.assertRaises(self.ops.CaptionsError) as ctx:
                self.ops.load_words("D:/clips/B.mp4", None, self._doc("aaaa"))
        self.assertIn("A.mp4", str(ctx.exception))
        self.assertIn("B.mp4", str(ctx.exception))
        with mock.patch.object(self.ops, "_transcripts", return_value=self._tx("bbbb")):
            self.ops.add_captions(self.scene, [self.clip], "CLEAN", None, self._doc("bbbb"))     # its own: fine
        self.assertTrue(self.lines())

    def test_a_transcript_with_no_media_key_is_taken(self):
        data = json.loads(C._SAMPLE.read_text(encoding="utf-8"))
        data.pop("media")
        path = Path(self._doc("x")).with_name("hand.json")
        path.write_text(json.dumps(data), encoding="utf-8")
        with mock.patch.object(self.ops, "_transcripts", return_value=self._tx("bbbb")):
            words, _lang = self.ops.load_words("D:/clips/B.mp4", None, str(path))
        self.assertTrue(words)

    def test_the_refusal_reaches_the_artist_as_a_report_and_makes_no_captions(self):
        op = self._op()
        op.transcript_path = self._doc("aaaa")
        with mock.patch.object(self.ops, "_transcripts", return_value=self._tx("bbbb")), self._measured():
            op.execute(types.SimpleNamespace(scene=self.scene))
        self.assertEqual(self.lines(), [])

    def test_the_run_stores_the_memory_on_the_scene_it_captioned(self):
        job = {"scene": "Scene", "uid": None, "sources": ["speech"], "errors": [], "undo": False,
               "params": {"style": "BOXED", "position": "TOP", "remember": {"style": "BOXED", "position": "TOP"}}}
        other = _PScene()
        other.name = "Elsewhere"                                             # what the Sequencer shows when it finishes
        self.ops.bpy.context.scene = other
        with self._measured():
            job["params"]["transcript_path"] = ""
            with mock.patch.object(self.ops, "add_captions", return_value={"lines_created": 1, "channel": 3}):
                self.ops._caption_job(job, [])
        self.assertEqual(self.cm.MEMORY.recall(self.scene), {"style": "BOXED", "position": "TOP"})
        self.assertEqual(self.cm.MEMORY.recall(other), {})


class TestSelection(_Case):
    """#749 review: only the captions over the picked strips speak, and captions made differently are not guessed."""

    def _caption(self, strips, style, **kw):
        self.ops.add_captions(self.scene, strips, style, None, self.transcript, **kw)

    def test_two_runs_with_different_styles_over_parts_of_one_file_each_part_selected(self):
        late = C._clip(self.scene, "late", "//media/talk.wav", channel=2, left=1501, right=3001)
        self.clip.right_handle = 1500
        with self._measured():
            self._caption([self.clip], "BOXED", position="TOP")
            self._caption([late], "BOLD_POP", position="MIDDLE")
        first = self.ops._timeline_settings(self.scene, [self.clip])
        second = self.ops._timeline_settings(self.scene, [late])
        self.assertEqual((first[0]["style"], first[0]["position"], first[1]), ("BOXED", "TOP", False))
        self.assertEqual((second[0]["style"], second[0]["position"], second[1]), ("BOLD_POP", "MIDDLE", False))
        self.assertEqual(self.ops._timeline_settings(self.scene, [self.clip, late]), ({}, True))

    def test_two_clips_of_different_files_made_differently_differ_and_alike_agree(self):
        other = C._clip(self.scene, "other", "//media/other.wav", channel=2)
        with self._measured():
            self._caption([self.clip], "BOXED")
            self._caption([other], "CLEAN")
        self.assertEqual(self.ops._timeline_settings(self.scene, [self.clip, other]), ({}, True))
        self.assertEqual(self.ops._timeline_settings(self.scene, [other])[0]["style"], "CLEAN")
        with self._measured():
            self._caption([other], "BOXED")
        got, differ = self.ops._timeline_settings(self.scene, [self.clip, other])
        self.assertEqual((got["style"], differ), ("BOXED", False))

    def test_the_dialog_says_so_and_opens_with_the_last_run_when_they_differ(self):
        other = C._clip(self.scene, "other", "//media/other.wav", channel=2)
        with self._measured():
            self._caption([self.clip], "BOXED")
            self._caption([other], "CLEAN")
        self.cm.MEMORY.remember(self.scene, {"style": "BOLD_POP", "position": "TOP"})
        op = self._invoke(self._op())
        self.assertEqual((op.style, op.position), ("BOLD_POP", "TOP"))
        self.assertEqual(self.ops._ORIGIN["text"], "The captions on the timeline differ: settings of your last run")

    def test_speakers_with_their_own_style_differ_even_when_the_other_speaker_speaks_first(self):
        a = self.clip
        b = C._clip(self.scene, "b", "//media/b.wav", channel=2)
        data = json.loads(C._SAMPLE.read_text(encoding="utf-8"))
        words_b = json.loads(json.dumps(data))
        for w in words_b["words"]:                                                  # b speaks first: shifted earlier
            w["start"] = max(0.0, w["start"] - 1.0)
            w["end"] = max(0.01, w["end"] - 1.0)
        docs = {"talk.wav": data, "b.wav": words_b}
        tx = types.ModuleType(C._PKG + ".transcripts")
        tx.SCHEMA = "bfa_coworker.transcript/1"
        tx.load_for_media = lambda path, model=None, language=None, **k: docs[path.replace("\\", "/").rsplit("/", 1)[-1]]
        tx.words = lambda t: t["words"]
        sys.modules[C._PKG + ".transcripts"] = tx
        with self._measured():
            self.ops.add_captions(self.scene, [a, b], "CLEAN", None, "", speakers=True,
                                  speaker_settings=[{"strip": "b", "name": "B", "style": "BOXED"}])
        styles = {(s.get("bfacw_caption") or {}).get("style") for s in self.lines()}
        self.assertEqual(styles, {"CLEAN", "BOXED"})
        self.assertEqual(self.ops._timeline_settings(self.scene, [a, b]), ({}, True))
        got, differ = self.ops._timeline_settings(self.scene, [a])
        self.assertEqual((got["style"], differ), ("CLEAN", False))

    def test_captions_over_another_part_of_the_file_do_not_count(self):
        late = C._clip(self.scene, "late", "//media/talk.wav", channel=2, left=1501, right=3001)
        self.clip.right_handle = 1500
        with self._measured():
            self._caption([late], "BOXED")
        self.assertEqual(self.ops._timeline_settings(self.scene, [self.clip]), ({}, False))
        self.assertEqual(self._invoke_origin([self.clip]), "")

    def _invoke_origin(self, picked):
        op = self._op()
        self.ops._recall_into(op, self.scene, picked)
        return self.ops._ORIGIN["text"]


class TestUnreadAndMixed(_Case):
    """#749 review: no mixed state under the timeline label."""

    def test_an_older_tag_names_what_came_from_the_last_run(self):
        tag = {"source": "x", "style": "BOXED", "role": "line", "anim": "STYLE", "chars": 30, "lines": 2}      # no wanim
        got = self.cm.from_tag(tag, (1920, 1080))
        self.assertNotIn("animate", got)
        self.assertNotIn("lines", got)                      # "As the Style" is never turned into an explicit 1 or 2
        self.assertIn("animation", self.cm.unread(got))
        self.cm.MEMORY.remember(self.scene, {"animate": "NONE"})
        op = self._op()
        text = self.cm.recall_into(op, self.scene, got, lambda n: False)
        self.assertTrue(text.startswith("Settings of the captions on the timeline ("), text)
        self.assertIn("animation", text)
        self.assertIn("from your last run", text)
        self.assertEqual((op.style, op.animate), ("BOXED", "NONE"))

    def test_a_font_the_dialog_cannot_place_is_named(self):
        tag = {"source": "x", "style": "CLEAN", "role": "line", "anim": "STYLE", "wanim": "NONE",
               "choices": {"font": "Gone"}}
        got = self.cm.from_tag(tag, (1920, 1080), [])
        self.assertIn("font", self.cm.unread(got))

    def test_a_tag_that_would_not_make_the_same_captions_again_is_named(self):
        tag = {"source": "x", "style": "CLEAN", "role": "line", "anim": "FADE", "wanim": "HIGHLIGHT", "chars": 30,
               "lines": 2}
        got = self.cm.from_tag(tag, (1920, 1080))
        if "animate" in got:                                                   # or it is read and then it is right
            self.assertEqual(self.ops.cap.resolve_animation("CLEAN", got["animate"], got.get("line_animation"),
                                                            got.get("word_animation"))["word"], "HIGHLIGHT")
        else:
            self.assertIn("animation", self.cm.unread(got))

    def test_a_whole_tag_names_nothing(self):
        self._run(self._op(), style="BOXED", position="TOP")
        got, _differ = self.ops._timeline_settings(self.scene, [self.clip])
        self.assertEqual(self.cm.unread(got), [])
        self.cm.MEMORY.remember(self.scene, {})
        text = self.cm.recall_into(self._op(), self.scene, got, lambda n: False)
        self.assertEqual(text, "Settings of the captions on the timeline")

    def test_as_the_style_is_never_made_explicit_for_any_style_and_animation(self):
        for style in C.cap.STYLES:
            for animate, line, word in (("STYLE", "FADE", "HIGHLIGHT"), ("NONE", "FADE", "HIGHLIGHT"),
                                        ("LINE", "SLIDE_UP", "HIGHLIGHT"), ("WORD", "FADE", "RISE"),
                                        ("BOTH", "FADE", "POP")):
                self.scene.sequence_editor.strips[:] = [self.clip]
                self._run(self._op(), style=style, animate=animate, line_animation=line, word_animation=word)
                got, _ = self.ops._timeline_settings(self.scene, [self.clip])
                self.assertEqual(got.get("lines"), "STYLE", (style, animate))
                self.assertEqual(got.get("max_chars"), 0, (style, animate))


class TestMakeShortStyle(unittest.TestCase):

    def _function(self):
        src = Path(C.__file__).resolve().parent.parent / "addon" / "bfa_coworker" / "highlight_short.py"
        body = src.read_text(encoding="utf-8")
        self.assertNotIn("operator_properties_last", body)                 # no second, per-session memory of the style
        code = body[body.index("def _last_caption_style"):body.index("def _captions(")]
        code = re.sub(r"^\s+from \. import \w+" + chr(10), "", code, flags=re.M)
        ops = C._ops()
        scope = {"Any": object, "captions": ops.cap, "captions_memory": ops.cm}
        exec(code, scope)                                                  # the function alone: highlight_short needs Blender
        return scope["_last_caption_style"], ops.cm.MEMORY

    def test_the_style_of_make_short_is_the_shared_memorys_else_clean(self):
        style, memory = self._function()
        scene = _PScene()
        memory.forget_session()
        self.addCleanup(memory.forget_session)
        self.assertEqual(style(scene), "CLEAN")
        memory.remember(scene, {"style": "BOXED"})
        self.assertEqual(style(scene), "BOXED")
        self.assertEqual(style(None, scene), "BOXED")                      # the first scene without one is skipped
        memory.remember(scene, {"style": "NOPE"})
        self.assertEqual(style(scene), "CLEAN")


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
