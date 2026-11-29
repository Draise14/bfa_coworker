# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tests for #694 Translate Captions in batches (stand-in model, stand-in ``bpy``, no Blender).

1. ``translate_batches``: 3,316 captions go out in batches that each fit the context; the context lines; a request that
   cannot fit is refused before anything is sent; every line is matched to its caption by number (out of order, one
   missing, one extra, a batch that fails twice); Stop; an engine that stops answering; the report line.
2. ``translate_ops`` on a stand-in ``bpy``: the job on a worker thread, what is written (one undo step, only the text),
   Stop, the External Agent, a second start, the artist's own edit.
3. The chat route that remains (a text field): the answer is found by its question, not by a place in the history, so a
   history the chat made shorter does not lose it, and a missing question ends in seconds with a line.

Run with::

    python -m unittest discover -s tests -p "test_translate_batches_694.py" -v
"""

__all__ = ()

import importlib
import json
import re
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

_ADDON = Path(__file__).resolve().parents[1] / "addon" / "bfa_coworker"
_PKG = "bfacw_translate_pkg"


def _import(name: str):
    if _PKG not in sys.modules:
        pkg = types.ModuleType(_PKG)
        pkg.__path__ = [str(_ADDON)]
        sys.modules[_PKG] = pkg
    return importlib.import_module(_PKG + "." + name)


TB = _import("translate_batches")
AJ = _import("ask_json")


def _reply(obj) -> dict:
    return {"choices": [{"message": {"content": obj if isinstance(obj, str) else json.dumps(obj)}}]}


def captions(count: int, words: int = 8):
    return ["Caption number {:d} says {:s}".format(i + 1, " ".join("word%d" % w for w in range(words))) for i in range(count)]


def numbered(messages):
    """The ``{number: text}`` of the 'Captions to translate' block of a request."""
    text = messages[-1]["content"]
    block = text.split("Captions to translate:")[1].split("For context, do not translate (these come just after)")[0]
    return {int(m.group(1)): m.group(2) for m in re.finditer(r"^\[(\d+)\] (.*)$", block, re.M)}


def first_words(text, count=None):
    return " ".join(text.split()[:count or TB.SRC_WORDS])


class Model:
    """A scripted model: translates every line it is shown as "T:" + text and copies the first words of the line next to
    its number, unless told to misbehave.  *behave(call, nums, out)* changes ``out`` (``{"12": "translation"}``; a value may
    be a ``(src, translation)`` pair to copy other words) or returns a text; the answer goes out as the list of rows
    ``["n", "src", "t"]`` the request asks for (one row for each key of ``out``, in its order)."""

    def __init__(self, behave=None):
        self.requests = []
        self.behave = behave or (lambda call, nums, out: out)

    def __call__(self, url, messages, tools, key, model, **kw):
        self.requests.append({"messages": messages, "kw": kw})
        nums = numbered([messages[0]])
        out = {str(n): "T:" + t for n, t in nums.items()}
        got = self.behave(len(self.requests), nums, out)
        if isinstance(got, str):
            return _reply(got)
        items = []
        for k, v in got.items():
            src, t = v if isinstance(v, tuple) else (first_words(nums.get(int(k), "x")), v)
            items.append([str(k), src, t])
        return _reply({"rows": items})


def asker(model):
    return AJ.make_asker(("stub://engine/v1/chat/completions", "", ""), model)


# -- 1. the plan ---------------------------------------------------------------------------------------

class TestPlan(unittest.TestCase):

    def test_3316_captions_go_out_in_batches_that_each_fit(self):
        texts = captions(3316)
        for ctx in (32768, 16384, 8192, 4096):
            with self.subTest(ctx=ctx):
                plan = TB.plan(texts, ctx)
                covered = [i for b in plan for i in range(b["first"], b["last"] + 1)]
                self.assertEqual(covered, list(range(3316)), "every caption is in exactly one batch, in order")
                self.assertTrue(all(b["last"] - b["first"] + 1 <= TB.MAX_LINES for b in plan))
                for b in plan:
                    self.assertLessEqual(b["request"] + b["answer"], int(ctx * TB.FIT))
                    self.assertLessEqual(b["request"] + b["max_tokens"], ctx, "the answer's room fits too")
        self.assertEqual(len(TB.plan(texts, 32768)), 67)        # 3,316 / 50 rounded up

    def test_the_context_comes_from_the_engine_and_defaults_to_32k(self):
        self.assertEqual(TB.plan(captions(100), None), TB.plan(captions(100), 32768))
        small = TB.plan(captions(500, words=40), 4096)
        big = TB.plan(captions(500, words=40), 65536)
        self.assertGreater(len(small), len(big))

    def test_context_lines_are_the_neighbours_and_never_inside_the_batch(self):
        plan = TB.plan(captions(120), 32768)
        self.assertEqual(plan[0]["before"], [])
        self.assertEqual(plan[-1]["after"], [])
        for prev, b in zip(plan, plan[1:]):
            self.assertEqual(b["before"], list(range(b["first"] - TB.CONTEXT_LINES, b["first"])))
            self.assertEqual(prev["after"], list(range(prev["last"] + 1, prev["last"] + 1 + TB.CONTEXT_LINES)))

    def test_the_request_marks_context_lines_and_numbers_the_captions_from_one(self):
        texts = captions(120)
        b = TB.plan(texts, 32768)[1]
        text = TB.messages_for(texts, b, "Spanish", "English")[0]["content"]
        self.assertIn("from English into Spanish", text)
        self.assertIn("For context, do not translate (these come just before)", text)
        self.assertIn("For context, do not translate (these come just after)", text)
        self.assertEqual(sorted(numbered([{"content": text}])), list(range(b["first"] + 1, b["last"] + 2)))
        self.assertNotIn("[{:d}]".format(b["before"][0] + 1), text)        # a context line has no number to answer to

    def test_a_request_that_cannot_fit_is_refused_before_any_is_sent(self):
        with self.assertRaises(TB.TooSmall) as cm:
            TB.plan(captions(10), 1500)
        self.assertIn("1K", str(cm.exception))
        self.assertIn("at least 4K", str(cm.exception))
        self.assertIn("Context Window", str(cm.exception))
        # one caption of a million characters fits no window: the advice is about the caption, not the window
        with self.assertRaises(TB.TooSmall) as cm:
            TB.plan(["x" * 1000000], 32768)
        self.assertIn("too long", str(cm.exception))
        self.assertNotIn("Context Window", str(cm.exception))
        # a long one that a bigger window holds says which
        with self.assertRaises(TB.TooSmall) as cm:
            TB.plan(["word " * 9000], 16384)
        self.assertIn("at least 64K", str(cm.exception))
        model = Model()
        with self.assertRaises(TB.TooSmall):
            TB.run(captions(10), asker(model), language="Spanish", context=1500)
        self.assertEqual(model.requests, [])

    def test_a_tiny_window_drops_the_context_lines_before_it_gives_up(self):
        budget = int(8192 * TB.FIT)
        for w in range(300, 1200, 2):         # a caption that fits alone, and not with its neighbours' context
            texts = ["word " * w] * 3
            with_ctx, without = sum(TB._cost(texts, [1], [0], [2])), sum(TB._cost(texts, [1], [], []))
            if with_ctx > budget >= without:
                break
        self.assertLessEqual(without, budget)
        plan = TB.plan(texts, 8192)
        self.assertEqual([b["before"] + b["after"] for b in plan], [[]] * len(plan))
        self.assertEqual(len(plan), 3)


# -- 1b. the run ---------------------------------------------------------------------------------------

class TestRun(unittest.TestCase):

    def test_every_request_sent_fits_and_every_caption_is_translated(self):
        texts = captions(3316)
        model = Model()
        res = TB.run(texts, asker(model), language="Spanish", context=32768)
        self.assertEqual(len(res["translations"]), 3316)
        self.assertEqual(res["kept"], [])
        self.assertEqual((res["batches"], res["done"], res["retries"], res["requests"]), (67, 67, 0, 67))
        self.assertEqual(res["translations"][1999], "T:" + texts[1999])
        for r in model.requests:
            sent = sum(TB.estimate_tokens(m["content"]) for m in r["messages"])
            self.assertLess(sent + r["kw"]["max_tokens"], 32768, "the real request and the answer's room fit")
            self.assertLessEqual(r["kw"]["max_tokens"], 32768)
        self.assertEqual(TB.summary_text(res, "Spanish"), "Translated 3,316 of 3,316 captions to Spanish in 67 batches.")

    def test_lines_come_back_out_of_order_and_are_matched_by_number(self):
        texts = captions(6)

        def shuffled(_call, _nums, out):
            return dict(reversed(list(out.items())))
        res = TB.run(texts, asker(Model(shuffled)), language="French")
        self.assertEqual(res["translations"], {i: "T:" + t for i, t in enumerate(texts)})
        self.assertEqual(res["retries"], 0)

    def test_a_missing_line_and_an_extra_line_fail_the_check_and_the_batch_is_asked_once_more(self):
        texts = captions(5)

        def bad_first(call, _nums, out):
            if call == 1:
                out.pop("3")                        # one missing ...
                out["99"] = "stray"                 # ... and one extra
            return out
        model = Model(bad_first)
        res = TB.run(texts, asker(model), language="French")
        self.assertEqual(len(model.requests), 2)
        self.assertEqual((res["retries"], res["requests"]), (1, 2))
        self.assertEqual(res["kept"], [])
        self.assertEqual(res["translations"][2], "T:" + texts[2])
        self.assertNotIn(98, res["translations"])
        self.assertIn("wrong text under number 3", model.requests[1]["messages"][-1]["content"])      # only that line again

    def test_a_batch_that_fails_twice_keeps_what_is_missing_and_counts_it(self):
        texts = captions(5)

        def always_short(_call, _nums, out):
            out.pop("2")
            return out
        res = TB.run(texts, asker(Model(always_short)), language="French")
        self.assertEqual(res["kept"], [1])
        self.assertEqual(sorted(res["translations"]), [0, 2, 3, 4])
        self.assertEqual(res["failed"], [], "a batch that gave lines is not a failed batch")
        self.assertEqual((res["requests"], res["retries"]), (6, 5), "the batch, then the line asked again twice, each with its own retry")
        self.assertEqual(TB.summary_text(res, "French"),
                         "Translated 4 of 5 captions to French in 1 batch; 1 keeps its text because the answer did "
                         "not match its line (listed in the console).")

    def test_a_batch_that_gives_nothing_usable_keeps_all_its_lines_and_the_job_goes_on(self):
        texts = captions(120)
        model = Model(lambda call, nums, out: "I cannot help with that" if call <= 6 else out)
        res = TB.run(texts, asker(model), language="French")
        self.assertEqual(res["kept"], list(range(50)))
        self.assertEqual(res["failed"], list(range(50)))
        self.assertEqual(sorted(res["translations"]), list(range(50, 120)))
        self.assertEqual((res["done"], res["batches"]), (3, 3))

    def test_a_value_with_the_number_in_front_is_cleaned_and_an_empty_one_counts_as_missing(self):
        texts = captions(3, words=1)
        res = TB.run(texts, asker(Model(lambda c, n, out: {**out, "1": "[1] Hola"} if c == 1 else out)), language="Spanish")
        self.assertEqual(res["translations"][0], "Hola")
        empty = TB.run(texts, asker(Model(lambda c, n, out: {**out, "2": ""})), language="Spanish")
        self.assertEqual(empty["kept"], [1])

    def test_a_line_far_longer_than_its_original_fails_the_check_and_control_characters_go(self):
        texts = captions(3, words=1)
        limit = TB.line_limit(texts[0])
        self.assertEqual(limit, 3 * len(texts[0]) + 12)

        def long_first(call, _nums, out):
            if call == 1:
                out["2"] = "x" * (TB.line_limit(texts[1]) + 1)
            if "3" in out:
                out["3"] = "Hola\x00cortado"
            return out
        model = Model(long_first)
        res = TB.run(texts, asker(model), language="Spanish")
        self.assertEqual(len(model.requests), 2, "the long line failed the check: that line is asked again")
        self.assertIn("wrong text under number 2", model.requests[1]["messages"][-1]["content"])
        self.assertEqual(res["translations"][1], "T:" + texts[1])
        self.assertEqual(res["translations"][2], "Holacortado")

    def test_an_answer_cut_off_at_the_length_limit_gives_its_complete_pairs(self):
        texts = captions(5, words=1)
        cut = ('[["1", "Caption number 1", "Uno uno"], '
               '["2", "Caption number 2", "Dos \\"x\\""], '
               '["3", "Caption number 3", "Tres tres"], ["4", "Caption nu')
        model = Model(lambda c, n, out: cut)
        res = TB.run(texts, asker(model), language="Spanish")
        self.assertEqual(res["translations"], {0: "Uno uno", 1: 'Dos "x"', 2: "Tres tres"})
        self.assertEqual(sorted(res["kept"]), [3, 4])
        self.assertEqual(res["failed"], [])
        self.assertEqual(TB.salvage("garbage", [1, 2]), {})

    def test_only_the_number_prefix_we_sent_is_removed(self):
        texts = ["[1] was a bracket in the caption itself", "plain", "third"]
        res = TB.run(texts, asker(Model(lambda c, n, out: {"1": "[1] Uno con corchete", "2": "[2] Dos", "3": "[9] Tres"})),
                     language="Spanish")
        self.assertEqual(res["translations"], {0: "[1] Uno con corchete", 1: "Dos", 2: "[9] Tres"})

    def test_a_batch_the_server_does_not_answer_is_asked_again_in_halves(self):
        texts = captions(40)
        model = Model()
        calls = []

        def transport(*a, **k):
            calls.append(1)
            return None if len(calls) <= 2 else model(*a, **k)    # too big for the server (asked with and without the schema)
        res = TB.run(texts, asker(transport), language="Spanish")
        self.assertEqual(len(res["translations"]), 40)
        self.assertEqual((res["error"], res["halved"]), ("", 1))
        self.assertEqual(len(model.requests), 2)
        halves = [sorted(numbered([r["messages"][0]])) for r in model.requests]
        self.assertEqual((halves[0][0], halves[0][-1], halves[1][0], halves[1][-1]), (1, 20, 21, 40))

    def test_a_batch_that_fails_in_halves_too_ends_the_job_with_the_true_reason(self):
        texts = captions(120)
        res = TB.run(texts, asker(lambda *a, **k: None), language="Spanish")
        self.assertEqual(res["translations"], {})
        self.assertIn("batch 1 of 3", res["error"])
        self.assertIn("two halves of 25 captions", res["error"])
        self.assertIn("too big", res["error"])

    def test_stop_ends_after_the_request_that_is_out_and_keeps_what_is_done(self):
        texts = captions(200)
        stop = threading.Event()
        seen = []
        model = Model()

        def ask(*a, **k):
            out = model(*a, **k)
            if len(model.requests) == 2:
                stop.set()
            return out
        res = TB.run(texts, asker(ask), language="Spanish", should_stop=stop.is_set,
                     progress=lambda b, n, d, t: seen.append((b, n, d, t)))
        self.assertTrue(res["stopped"])
        self.assertEqual((res["done"], res["batches"], len(res["translations"])), (2, 4, 100))
        self.assertEqual(seen, [(1, 4, 0, 200), (2, 4, 50, 200)])
        self.assertEqual(TB.summary_text(res, "Spanish"),
                         "Stopped after 2 of 4 batches: translated 100 of 200 captions to Spanish; the other 100 keep their text.")

    def test_an_engine_that_stops_answering_ends_the_job_with_what_is_done(self):
        texts = captions(120)
        calls = []

        def transport(*a, **k):
            calls.append(1)
            return Model()(*a, **k) if len(calls) == 1 else None
        res = TB.run(texts, asker(transport), language="Spanish")
        self.assertEqual(len(res["translations"]), 50)
        self.assertIn("didn't answer", res["error"])
        self.assertIn("Ended early", TB.summary_text(res, "Spanish"))

    def test_the_numbers_are_the_places_in_the_whole_list(self):
        texts = captions(120)
        model = Model()
        TB.run(texts, asker(model), language="Spanish")
        third = numbered([model.requests[2]["messages"][0]])
        self.assertEqual((min(third), max(third)), (101, 120))


# -- 1c. what the checks catch (#724) -------------------------------------------------------------------

EN = ["Open the Shader editor and", "add the Principled node", "then connect Roughness to 0.5", "so that Alex can see",
      "the 3D viewport updating", "while Blender recompiles", "the shader for EEVEE", "and save as v2 file",
      "Thanks, Maria,", "for watching"]
ES = ["Abre el editor Shader y", "a\u00f1ade el nodo Principled", "luego conecta Roughness a 0.5", "para que Alex vea",
      "el viewport 3D actualiz\u00e1ndose", "mientras Blender recompila", "el shader para EEVEE",
      "y guarda como archivo v2", "Gracias, Maria,", "por mirar"]


def spanish(_call, nums, out):
    """The model of these ten lines: a real translation of each (the number picks it)."""
    return {str(n): ES[n - 1] for n in nums}


class TestChecks(unittest.TestCase):

    def test_the_anchor_is_the_first_words_of_the_caption_without_case_spacing_or_punctuation(self):
        self.assertTrue(TB.src_ok("Very cool.", "very  COOL"))
        self.assertTrue(TB.src_ok("I think we should go to the store now.", "I think we should"))
        self.assertTrue(TB.src_ok("I think we should go to the store now.", "I think we should go to"), "more words are no harm")
        self.assertFalse(TB.src_ok("in", "here,"), "the words of the next caption")
        self.assertTrue(TB.src_ok("I think we should go", "I think"), "two words are enough")
        self.assertFalse(TB.src_ok("I think we should go", "I"), "one word is not an anchor for a long caption")
        self.assertTrue(TB.src_ok("a big, sorry, where's my logo?", "a big, sorry,"), "a model that stops at a comma")
        self.assertFalse(TB.src_ok("Very cool.", None))
        self.assertTrue(TB.src_ok("...", ""), "a caption with no words has nothing to copy")

    def test_the_length_cap_fits_short_captions_and_a_lower_bound_exists(self):
        old = lambda n: max(3 * n, n + 80)                      # the rule of #713
        self.assertEqual(old(len("Very cool.")), 90)
        self.assertEqual(TB.line_limit("Very cool."), 42)
        self.assertEqual(TB.line_limit("in"), TB.LENGTH_FLOOR)
        sentence = "Bueno, estos activos no se muestran en el visor 3D"
        self.assertLessEqual(len(sentence), old(10), "the old cap let a whole sentence stand under two words")
        self.assertEqual(TB.check_line("Very cool.", "Very cool.", sentence), "long")
        self.assertEqual(TB.check_line("Very cool.", "Very cool.", "Muy bueno."), "")
        original = "x" * 60
        self.assertEqual(TB.check_line(original, original, "Ahora"), "short", "5 characters for 60 are suspect")
        self.assertEqual(TB.check_line(original, original, "x" * TB.line_floor(original)), "")
        self.assertEqual(TB.check_line("Oh,", "Oh,", "Oh,"), "", "a short caption has no lower bound")
        long_one = "I never figured out how to use the"
        self.assertEqual(TB.check_line(long_one, long_one, "使い方を"), "", "four characters of Japanese are a fair piece of it")
        self.assertEqual(TB.check_line(long_one, long_one, "Uso"), "short", "three letters of Spanish are not")
        self.assertEqual(TB.check_line("Oh,", "Oh,", "  "), "empty")
        self.assertEqual(TB.check_line("Oh, the", "fire.", "Oh, el"), "src")

    def test_a_run_of_lines_that_fit_their_neighbour_better_is_marked(self):
        right = {i + 1: ES[i] for i in range(10)}
        self.assertEqual(TB.shifted(EN, right), set())
        ahead = {i + 1: ES[i + 1] for i in range(9)}              # every line carries the next one's translation
        self.assertTrue(set(range(1, 9)) <= TB.shifted(EN, ahead), "the run is marked")
        behind = {i + 1: ES[i - 1] for i in range(1, 10)}
        self.assertTrue(set(range(5, 11)) <= TB.shifted(EN, behind))
        one_off = dict(right)
        one_off[5] = ES[5]                                          # one line wrong: not a run
        self.assertEqual(TB.shifted(EN, one_off), set())

    def test_a_sentence_merged_under_one_number_and_its_neighbours_left_short_are_doubted(self):
        texts = ["this is the part of the long sentence number %d that goes on" % i for i in range(12)]
        right = {i + 1: "esta es la parte de la frase larga número %d que sigue" % i for i in range(12)}
        self.assertEqual(TB.scattered(texts, right), set())
        merged = dict(right)
        merged[5] = right[5] + " " + right[6] + " " + right[7]       # one number carries three lines ...
        merged[6], merged[7] = "Vale.", "Y."                         # ... and the next two are left short
        found = TB.scattered(texts, merged)
        self.assertTrue({5, 6, 7} <= found, found)
        self.assertTrue({5, 6, 7} <= TB.doubted(texts, merged))
        self.assertEqual(TB.scattered(texts[:5], {i: merged[i] for i in range(1, 6)}), set(), "too few lines to know the usual length")

    def test_a_translation_that_is_nearly_the_translation_of_a_caption_that_is_not_like_it_is_doubted(self):
        texts = ["but you don't see their feet.", "so I can add it in the wrong place", "and then we leave", "what a day"]
        got = {1: "así que puedo añadirlo en el lugar equivocado", 2: "puedo añadirlo en el lugar equivocado.",
               3: "y luego nos vamos de aquí", 4: "qué día"}
        self.assertEqual(TB.similar(texts, got), {1, 2})
        again = ["Back to reality.", "back to reality!"]
        self.assertEqual(TB.similar(again, {1: "de vuelta a la realidad", 2: "De vuelta a la realidad"}), set(), "a speaker repeats")

    def test_the_schema_does_not_grow_with_the_batch(self):
        small, big = TB.schema_for(range(1, 6)), TB.schema_for(range(1, 51))
        self.assertLess(len(json.dumps(big)) - len(json.dumps(small)), 12, "50 lines or 5: the same schema but for the numbers")
        rows = big["properties"]["rows"]
        self.assertEqual((rows["minItems"], rows["maxItems"]), (50, 50))
        self.assertEqual(AJ.validate({"rows": [["1", "a", "b"]]}, TB.schema_for([1])), [])
        self.assertTrue(AJ.validate({"rows": [["1", "a"]]}, TB.schema_for([1])), "a row has three parts")
        self.assertTrue(AJ.validate({"rows": [["1", "a", "b"], ["2", "a", "b"]]}, TB.schema_for([1])), "one row for each number")

    def test_the_schema_root_is_an_object_that_strict_structured_output_accepts(self):
        schema = TB.schema_for(range(1, 8))
        self.assertEqual(schema["type"], "object")
        self.assertEqual((schema["required"], schema["additionalProperties"]), (["rows"], False))
        self.assertTrue(AJ.strict_ok(schema))
        body = AJ._schema_field(schema, "translation")["response_format"]["json_schema"]
        self.assertTrue(body["strict"], "an object root is sent with strict: true")

    def test_a_bare_list_of_rows_is_still_read(self):
        texts = captions(3, words=3)
        bare = json.dumps([[str(n), first_words(texts[n - 1]), "Traduccion de la linea " + str(n)] for n in (1, 2, 3)])
        self.assertEqual(TB.salvage(bare, [1, 2, 3], texts), {n: "Traduccion de la linea %d" % n for n in (1, 2, 3)})
        self.assertEqual(TB.salvage('{"rows": ' + bare + "}", [1, 2, 3], texts), {n: "Traduccion de la linea %d" % n for n in (1, 2, 3)})
        res = TB.run(texts, asker(lambda *a, **k: _reply(bare)), language="Spanish")        # the schema asks for an object
        self.assertEqual(res["translations"], {n - 1: "Traduccion de la linea %d" % n for n in (1, 2, 3)})
        self.assertEqual(res["kept"], [])

    def test_the_request_asks_for_pieces_under_their_number_and_shows_an_example(self):
        texts = captions(120)
        b = TB.plan(texts, 32768)[1]
        text = TB.messages_for(texts, b, "Spanish")[0]["content"]
        for part in ("PIECE of a sentence", "at its own time", "under that line's number", "Example:", "[7] I think we should",
                     "none merged with another", "none empty", "in another piece", "first 3 words", "For context, do not translate"):
            self.assertIn(part, text)
        again = TB.messages_for(texts, b, "Spanish", failed=[51, 53])[0]["content"]
        self.assertIn("wrong text under numbers 51, 53", again)

    def test_the_anchor_works_for_scripts_written_without_spaces(self):
        ja = "今日はいい天気ですね、明日も晴れるかな"
        self.assertTrue(TB.src_ok(ja, "今日は いい 天気"))
        self.assertTrue(TB.src_ok(ja, "今日は"))
        self.assertTrue(TB.src_ok(ja, "今日はいい天気ですね、"), "punctuation is ignored")
        self.assertFalse(TB.src_ok(ja, "明日も晴れる"), "the words of a part further on")
        self.assertFalse(TB.src_ok(ja, "今"), "one character is not an anchor")
        self.assertFalse(TB.src_ok(ja, "請点击右"), "a copy from another caption")
        zh = "请点击右上角的设置按钮"
        self.assertTrue(TB.src_ok(zh, "请 点击 右上角"))
        self.assertFalse(TB.src_ok(zh, "我们 今天 来看"))
        th = "วันนี้อากาศดีมากเลยนะครับ"
        self.assertTrue(TB.src_ok(th, "วันนี้ อากาศ ดีมาก"))
        self.assertFalse(TB.src_ok(th, "พรุ่งนี้ ฝนจะตก"))
        self.assertTrue(TB.src_ok("はい", "はい"), "a caption shorter than the minimum: all of it")
        self.assertFalse(TB.src_ok("はい", "いいえ"))
        self.assertTrue(TB.src_ok("今日は OK", "今日は"), "a mixed caption with mostly unspaced text")

    def test_the_length_cap_scales_with_the_density_of_the_original(self):
        zh, en = "请点击右上角的设置按钮", "Please click the settings button in the top right corner"
        self.assertEqual(TB.check_line(zh, zh[:3], en), "", "Chinese into English runs 3 to 5 times")
        self.assertEqual(TB.check_line(en, "Please click the", zh), "", "English into Chinese is short, not refused")
        self.assertEqual(TB.check_line(zh, zh[:3], en * 3), "long", "a merged sentence is still refused")
        self.assertEqual(TB.check_line("Very cool.", "Very cool.", en), "long", "the cap of a Latin caption is unchanged")
        self.assertGreater(TB.line_limit(zh), len(en))
        self.assertEqual(TB.line_limit("Hi."), TB.LENGTH_FLOOR)

    def test_the_anchor_is_compared_after_normalising_both_sides(self):
        self.assertTrue(TB.src_ok("Ｈｅｌｌｏ ｗｏｒｌｄ again", "Hello world"), "full-width forms (NFKC)")
        self.assertTrue(TB.src_ok("Caf\u00e9 au lait please", "Cafe au lait"), "accents")
        self.assertTrue(TB.src_ok("Cafe\u0301 au lait please", "Caf\u00e9 au lait"), "a combining accent against a composed one")
        self.assertTrue(TB.src_ok("\u0643\u064e\u062a\u064e\u0628\u064e \u0627\u0644\u0648\u0644\u062f \u0627\u0644\u062f\u0631\u0633",
                                  "\u0643\u062a\u0628 \u0627\u0644\u0648\u0644\u062f \u0627\u0644\u062f\u0631\u0633"), "Arabic vowel marks")
        self.assertTrue(TB.src_ok("We sold 1,000 copies today", "We sold 1000"), "a digit group separator")
        self.assertTrue(TB.src_ok("We sold 1000 copies today", "We sold 1,000"))
        self.assertTrue(TB.src_ok("We sold \u0661\u0660\u0660\u0660 copies", "We sold 1000"), "Arabic-Indic digits")
        self.assertTrue(TB.src_ok("I can't go there now", "[12] I can\u2019t go"), "a copied [12] prefix and a curly apostrophe")
        self.assertTrue(TB.src_ok("I cant go there now", "I can't go"))
        self.assertFalse(TB.src_ok("[12] Is the start of it", "Is the start"), "the caption's own [12] is not removed from it")
        self.assertFalse(TB.src_ok("We sold 1,000 copies today", "We sold 2000"))
        self.assertTrue(TB.src_ok("\u4eca\u65e5\u306f\u3044\u3044\u5929\u6c17", "[7] \u4eca\u65e5\u306f"), "the prefix on an unspaced caption")

    def test_two_captions_that_differ_only_by_an_apostrophe_are_not_a_repeated_translation(self):
        same = "No es posible hacerlo ahora mismo"
        self.assertEqual(TB.repeated(["I don't know why", "I dont know why"], {1: same, 2: same}), set())
        self.assertEqual(TB.repeated(["I don't know why", "I don\u2019t know why"], {1: same, 2: same}), set())
        self.assertEqual(TB.repeated(["I don't know why", "Open the file"], {1: same, 2: same}), {1, 2})

    def test_a_retry_keeps_the_context_the_plan_gave_the_batch(self):
        for w in range(300, 1200, 2):         # the plan drops the context of these captions to fit
            texts = ["word%d " % 0 + "word " * w] * 3
            if sum(TB._cost(texts, [1], [0], [2])) > int(8192 * TB.FIT) >= sum(TB._cost(texts, [1], [], [])):
                break
        batches = TB.plan(texts, 8192)
        self.assertEqual([b["lines"] for b in batches], [0, 0, 0])

        def lost(call, nums, out):
            if call == 2 and "2" in out:
                out["2"] = ("other words here", "T:" + texts[1])
            return out
        model = Model(lost)
        res = TB.run(texts, asker(model), language="Spanish", context=8192)
        self.assertEqual(res["kept"], [])
        self.assertGreater(len(model.requests), 3, "the failed line was asked again")
        for r in model.requests:
            self.assertNotIn("For context", r["messages"][0]["content"], "no request has context lines")
        # and with context: the retry has it

        def lost_once(call, _nums, out):
            if call == 1:
                out["3"] = ("other words here", out["3"])
            return out
        model = Model(lost_once)
        TB.run(captions(6), asker(model), language="Spanish")
        self.assertIn("For context, do not translate (these come just", model.requests[1]["messages"][0]["content"])

    def test_the_example_copies_as_many_words_as_the_rule_says(self):
        b = TB.plan(captions(5), 32768)[0]
        text = TB.messages_for(captions(5), b, "Spanish")[0]["content"]
        self.assertEqual(TB.SRC_WORDS, 3)
        self.assertIn('["7", "I think we", <only', text)
        self.assertIn("first 3 words", text)
        self.assertIn("one JSON object", text)

    def test_stop_is_looked_at_before_every_request_the_retries_included(self):
        texts = captions(30, words=3)
        stop = threading.Event()

        def lose_every_third(call, nums, out):
            for n in nums:
                if n % 3 == 0:
                    out[str(n)] = ("wrong words here", out[str(n)])
            return out
        model = Model(lose_every_third)

        def ask(*a, **k):
            stop.set()                                  # Stop is pressed while the first request is out
            return model(*a, **k)
        res = TB.run(texts, asker(ask), language="Spanish", should_stop=stop.is_set)
        self.assertEqual(len(model.requests), 1, "no retry is sent after Stop")
        self.assertTrue(res["stopped"])
        self.assertEqual((res["done"], res["retries"]), (1, 0))
        self.assertEqual(sorted(res["translations"]), [i for i in range(30) if (i + 1) % 3])
        self.assertEqual(res["kept"], [], "lines that were not asked again are not 'did not match'")
        self.assertEqual(TB.summary_text(res, "Spanish"),
                         "Stopped after 1 of 1 batches: translated 20 of 30 captions to Spanish; the other 10 keep their text.")

    def test_stop_between_two_retry_requests_sends_no_more(self):
        texts = captions(60, words=3)
        stop = threading.Event()

        def lose(call, nums, out):
            for n in nums:
                if n % 10 == 0:
                    out[str(n)] = ("wrong words here", out[str(n)])      # clusters of failures 10 lines apart
            return out
        model = Model(lose)

        def ask(*a, **k):
            if len(model.requests) == 1:                # the first retry request is out: Stop
                stop.set()
            return model(*a, **k)
        res = TB.run(texts, asker(ask), language="Spanish", should_stop=stop.is_set)
        self.assertEqual(len(model.requests), 2, "the batch and the one retry that was out")
        self.assertTrue(res["stopped"])
        n = len(res["translations"])
        self.assertEqual(TB.summary_text(res, "Spanish"),
                         "Stopped after {:d} of {:d} batches: translated {:d} of 60 captions to Spanish; the other {:d} keep their text.".format(
                             res["done"], res["batches"], n, 60 - n))

    def test_a_translation_slid_under_the_wrong_number_is_found_and_asked_again(self):
        """The model copies each line's own words in ``src`` but slides the translations by one over a run."""
        def slid(call, nums, out):
            if call == 1:
                return {str(n): ES[n] if n < 9 else ES[n - 1] for n in nums}      # lines 1 to 8 carry the next one's text
            return {str(n): ES[n - 1] for n in nums}
        model = Model(slid)
        res = TB.run(EN, asker(model), language="Spanish")
        self.assertEqual(res["translations"], {i: ES[i] for i in range(10)})
        self.assertEqual(res["kept"], [])
        self.assertGreater(res["shifted"], 0)
        self.assertEqual(len(model.requests), 2, "the first answer, then the lines that were marked")
        again = model.requests[1]["messages"][-1]["content"]
        self.assertIn("Translate these lines again, each on its own", again)
        self.assertNotIn("wrong text", again, "only a guess doubted them: their earlier answer may have been right")

    def test_a_long_sentence_under_a_short_caption_and_a_merged_sentence_are_not_written(self):
        texts = ["Very cool.", "Well, these assets are not showing in the 3D viewport", "because I didn't tag them yet.", "So I need"]
        spoken = ["Muy bueno.", "Bueno, estos activos no se muestran en el visor 3D", "porque aún no los etiqueté.", "Así que necesito"]
        merged = spoken[1] + " " + spoken[2]

        def wrong(call, nums, out):
            if call == 1:
                return {"1": spoken[1],                               # a whole sentence under two words
                        "2": merged, "3": merged,                    # a sentence merged over two numbers and put under both
                        "4": spoken[3]}
            return {str(n): spoken[n - 1] for n in nums}
        model = Model(wrong)
        res = TB.run(texts, asker(model), language="Spanish")
        self.assertEqual(res["translations"], {i: spoken[i] for i in range(4)})
        self.assertEqual(res["kept"], [])
        self.assertEqual(sorted(numbered([model.requests[1]["messages"][0]])), [1, 2, 3, 4], "the failed lines and the one next to them, one range")
        self.assertEqual(TB.summary_text(res, "Spanish"), "Translated 4 of 4 captions to Spanish in 1 batch.")
        self.assertEqual(TB.check_line(texts[0], texts[0], spoken[1]), "long")
        self.assertEqual(TB.repeated(texts, {2: merged, 3: merged}), {2, 3})
        self.assertEqual(TB.repeated(["Back to reality.", "back to reality"], {1: "De vuelta a la realidad", 2: "De vuelta a la realidad."}), set(),
                         "a speaker who says it twice gets the same translation twice")

    def test_a_line_only_the_guesses_doubt_is_asked_again_but_not_kept_for_a_guess(self):
        texts = captions(5, words=1)
        model = Model()
        with mock.patch.object(TB, "shifted", lambda _texts, got: set(got)):          # the run guess doubts every line
            res = TB.run(texts, asker(model), language="Spanish")
        self.assertEqual(len(model.requests), 1 + TB.RETRY_ROUNDS, "asked, asked again with the guess, asked again without it")
        self.assertEqual(res["kept"], [])
        self.assertEqual(res["translations"], {i: "T:" + t for i, t in enumerate(texts)})
        self.assertEqual(TB.summary_text(res, "Spanish"), "Translated 5 of 5 captions to Spanish in 1 batch.")

    def test_a_wrong_anchor_fails_the_line_and_a_line_that_keeps_failing_keeps_its_text(self):
        texts = captions(8, words=1)

        def lost(call, nums, out):
            if "3" in out:
                out["3"] = (first_words(texts[3]), "T:" + texts[3])      # the words and the translation of the next caption
            return out
        model = Model(lost)
        res = TB.run(texts, asker(model), language="Spanish")
        self.assertEqual(res["kept"], [2])
        self.assertNotIn(2, res["translations"], "a translation that failed a check is never written")
        self.assertNotIn("T:" + texts[3], [res["translations"].get(2)])
        self.assertEqual(len(res["translations"]), 7)
        self.assertEqual(len(model.requests), 1 + TB.RETRY_ROUNDS, "the batch, then the one line, twice")
        for r in model.requests[1:]:
            self.assertEqual(sorted(numbered([r["messages"][0]])), [3], "only the failed line is asked again")
            self.assertIn("For context, do not translate (these come just before)", r["messages"][0]["content"])
            self.assertIn("wrong text under number 3", r["messages"][0]["content"])
        self.assertNotIn("Translate these lines again", r["messages"][0]["content"])
        self.assertEqual(res["retries"], TB.RETRY_ROUNDS)
        self.assertEqual(TB.summary_text(res, "Spanish"),
                         "Translated 7 of 8 captions to Spanish in 1 batch; 1 keeps its text because the answer did "
                         "not match its line (listed in the console).")

    def test_the_done_line_says_all_of_all_only_when_it_is_true(self):
        res = {"translations": {i: "t" for i in range(1985)}, "kept": list(range(1985, 2010)), "total": 2010, "done": 41,
               "batches": 41, "stopped": False, "error": ""}
        self.assertEqual(TB.summary_text(res, "Spanish"),
                         "Translated 1,985 of 2,010 captions to Spanish in 41 batches; 25 keep their text because the "
                         "answer did not match their line (listed in the console).")
        res.update(translations={i: "t" for i in range(2010)}, kept=[])
        self.assertEqual(TB.summary_text(res, "Spanish"), "Translated 2,010 of 2,010 captions to Spanish in 41 batches.")
        self.assertNotIn("keep", TB.summary_text(res, "Spanish"))

    def test_a_job_with_an_unmatched_line_lists_its_number_and_text_in_the_console(self):
        texts = captions(10, words=1)
        ops, _bpy, _scene, strips, _undo, patch = _load_ops(texts)
        model = Model(lambda c, n, out: {**out, "4": ("wrong words here", "T:x")})
        with mock.patch("builtins.print") as pr, mock.patch.dict(sys.modules, patch):
            status = ops.begin(_path(10), "Spanish", asker=asker(model))
            ops.JOB["thread"].join(10)
            with mock.patch.object(ops, "_redraw"):
                _level, line = ops.finish()
        self.assertEqual(status, ("started", ""))
        self.assertEqual(line, "Translated 9 of 10 captions to Spanish in 1 batch; 1 keeps its text because the answer did "
                               "not match its line (listed in the console).")
        self.assertEqual(strips["cap3"].text, texts[3])
        printed = "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)
        self.assertIn("4: cap3 -- 'Caption number 4 says word0'", printed)


# -- 2. the ops --------------------------------------------------------------------------------------

class _Strip:
    def __init__(self, name, text):
        self.name, self.text = name, text


class _Strips(dict):
    def get(self, key, default=None):
        return dict.get(self, key, default)


def _load_ops(texts, written=None):
    """translate_ops on a stand-in bpy with caption strips ``cap0 ...`` holding *texts*."""
    bpy = types.ModuleType("bpy")
    props = types.ModuleType("bpy.props")
    btypes = types.ModuleType("bpy.types")
    btypes.Operator = type("Base", (), {})
    bpy.props, bpy.types, bpy.app = props, btypes, mock.MagicMock()
    bpy.app.timers.is_registered = lambda fn: False
    bpy.app.handlers = types.SimpleNamespace(undo_post=[], redo_post=[], load_pre=[], persistent=lambda f: f)
    strips = _Strips({"cap%d" % i: _Strip("cap%d" % i, t) for i, t in enumerate(texts)})
    scene = types.SimpleNamespace(name="Scene", sequence_editor=types.SimpleNamespace(strips_all=strips))
    bpy.data = types.SimpleNamespace(scenes={"Scene": scene})
    undo = mock.MagicMock()
    bpy.ops = types.SimpleNamespace(ed=types.SimpleNamespace(undo_push=undo),
                                    bfacw=types.SimpleNamespace(translate_watch=mock.MagicMock(return_value={'CANCELLED'})))
    bpy.context = types.SimpleNamespace(window_manager=types.SimpleNamespace(windows=[]))
    caps = types.ModuleType(_PKG + ".captions")
    caps.TRANSLATE_PREFIX = "captions:"
    cops = types.ModuleType(_PKG + ".captions_ops")
    cops._all = lambda ed: ed.strips_all

    maps = []
    cops.maps = maps
    cops.word_map = lambda scene: maps.append(1) or {"map": len(maps)}

    def set_caption_text(_scene, strip, text, names=None):
        cops.names_seen = names
        strip.text = text
        if written is not None:
            written.append(strip.name)
    cops.set_caption_text = set_caption_text
    sro = types.ModuleType(_PKG + ".scene_reader_ops")
    sro.context_tokens = lambda: 32768
    patch = {"bpy": bpy, "bpy.props": props, "bpy.types": btypes, _PKG + ".captions": caps,
             _PKG + ".captions_ops": cops, _PKG + ".scene_reader_ops": sro}
    with mock.patch.dict(sys.modules, patch):
        sys.modules.pop(_PKG + ".translate_ops", None)
        ops = _import("translate_ops")
    return ops, bpy, scene, strips, undo, patch


def _path(count):
    return "captions:" + json.dumps({"scene": "Scene", "strips": ["cap%d" % i for i in range(count)]})


class TestOps(unittest.TestCase):

    def run_job(self, ops, patch, count, model, **kw):
        with mock.patch.dict(sys.modules, patch):
            status = ops.begin(_path(count), "Spanish", asker=asker(model), **kw)
            if status[0] == "started":
                ops.JOB["thread"].join(10)
                with mock.patch.object(ops, "_redraw"):
                    return status, ops.finish()
        return status, None

    def tearDown(self):
        sys.modules.pop(_PKG + ".translate_ops", None)

    def test_many_captions_are_translated_in_batches_and_written_in_one_undo_step(self):
        texts = captions(130)
        written = []
        ops, _bpy, _scene, strips, undo, patch = _load_ops(texts, written)
        model = Model()
        status, done = self.run_job(ops, patch, 130, model)
        self.assertEqual(status, ("started", ""))
        self.assertEqual(len(model.requests), 3)
        self.assertEqual(done[1], "Translated 130 of 130 captions to Spanish in 3 batches.")
        self.assertEqual(strips["cap129"].text, "T:" + texts[129])
        self.assertEqual(len(written), 130)
        self.assertEqual(undo.call_count, 1, "one undo step for the whole translation")
        self.assertEqual(undo.call_args.kwargs, {"message": "Translate Captions"})
        self.assertEqual(ops.PROGRESS.line(), "")

    def test_the_status_line_counts_batches_and_captions(self):
        texts = captions(130)
        ops, _bpy, _scene, _strips, _undo, patch = _load_ops(texts)
        lines = []
        at_ask, go = threading.Event(), threading.Event()
        model = Model()

        def held(*a, **k):                      # the worker waits inside each request until the test has read the line
            lines.append(ops.PROGRESS.line())
            at_ask.set()
            go.wait(5)
            go.clear() if len(lines) < 3 else None
            return model(*a, **k)
        with mock.patch.dict(sys.modules, patch):
            ops.begin(_path(130), "Spanish", asker=asker(held))
            for _ in range(3):
                self.assertTrue(at_ask.wait(5))
                at_ask.clear()
                go.set()
            ops.JOB["thread"].join(10)
        self.assertEqual(lines[0], "Translate Captions: batch 1 of 3, 0 of 130 captions, 0 s. Stop: right-click a caption.")
        self.assertTrue(lines[1].startswith("Translate Captions: batch 2 of 3, 50 of 130 captions, "), lines[1])
        self.assertTrue(lines[2].startswith("Translate Captions: batch 3 of 3, 100 of 130 captions, "), lines[2])
        self.assertTrue(lines[2].endswith(" s. Stop: right-click a caption."))
        with mock.patch.object(ops, "_redraw"), mock.patch.dict(sys.modules, patch):
            ops.finish()

    def test_a_missing_line_keeps_its_text_and_is_listed_in_the_console(self):
        texts = captions(10)
        ops, _bpy, _scene, strips, _undo, patch = _load_ops(texts)
        model = Model(lambda c, n, out: {k: v for k, v in out.items() if k != "4"})
        with mock.patch("builtins.print") as pr:
            _status, done = self.run_job(ops, patch, 10, model)
        self.assertEqual(done[1], "Translated 9 of 10 captions to Spanish in 1 batch; 1 keeps its text because the answer did "
                         "not match its line (listed in the console).")
        self.assertEqual(strips["cap3"].text, texts[3])
        self.assertEqual(strips["cap4"].text, "T:" + texts[4])
        printed = "\n".join(str(c.args[0]) for c in pr.call_args_list if c.args)
        self.assertIn("4: cap3", printed)

    def test_stop_writes_what_is_finished_in_one_undo_step(self):
        texts = captions(200)
        ops, _bpy, _scene, strips, undo, patch = _load_ops(texts)
        model = Model()

        def ask(*a, **k):
            out = model(*a, **k)
            if len(model.requests) == 2:
                ops.stop()
            return out
        _status, done = self.run_job(ops, patch, 200, ask)
        self.assertIn("Stopped after 2 of 4 batches: translated 100 of 200 captions to Spanish", done[1])
        self.assertEqual(strips["cap99"].text, "T:" + texts[99])
        self.assertEqual(strips["cap100"].text, texts[100])
        self.assertEqual(undo.call_count, 1)

    def test_nothing_is_written_while_it_runs(self):
        texts = captions(130)
        ops, _bpy, _scene, strips, undo, patch = _load_ops(texts)
        seen = []
        model = Model()

        def ask(*a, **k):
            seen.append(sum(1 for i, s in enumerate(strips.values()) if s.text != texts[i]))
            return model(*a, **k)
        self.run_job(ops, patch, 130, ask)
        self.assertEqual(seen, [0, 0, 0])
        self.assertEqual(undo.call_count, 1)

    def ticks(self, ops, patch, limit=500):
        n = 0
        with mock.patch.dict(sys.modules, patch), mock.patch.object(ops, "_redraw"):
            while ops._job_tick() is not None and n < limit:
                n += 1
        return n

    def test_the_timer_writes_in_chunks_with_one_word_map_and_one_undo_at_the_end(self):
        texts = captions(130)
        ops, _bpy, _scene, strips, undo, patch = _load_ops(texts)
        ops.WRITE_CHUNK_S = -1.0                 # every chunk is one caption: the most pauses there can be
        lines = []
        model = Model()
        with mock.patch.dict(sys.modules, patch):
            ops.begin(_path(130), "Spanish", asker=asker(model))
            ops.JOB["thread"].join(10)
            ops.start_watching()
            with mock.patch.object(ops, "_redraw"):
                while True:
                    nxt = ops._job_tick()
                    lines.append((ops.PROGRESS.line(), undo.call_count, sum(1 for i, s in enumerate(strips.values()) if s.text != texts[i])))
                    if nxt is None:
                        break
        writing = [x for x in lines if "writing" in x[0]]
        self.assertGreater(len(writing), 100)
        self.assertIn("writing 1 of 130", writing[0][0])
        self.assertIn("writing 65 of 130", writing[64][0])
        self.assertEqual([x[2] for x in writing[:3]], [1, 2, 3])
        self.assertTrue(all(x[1] == 0 for x in lines[:-1]), "no undo step until the last chunk is written")
        self.assertEqual(undo.call_count, 1)
        self.assertEqual(strips["cap129"].text, "T:" + texts[129])
        self.assertEqual(len(patch[_PKG + ".captions_ops"].maps), 1, "one pass over the strips for the whole write")
        self.assertIn("Translated 130 of 130", ops.JOB["message"])
        self.assertEqual(ops.PROGRESS.line(), "")

    def start_write(self, ops, patch, count, model):
        """The job asked and about to write: the first tick has prepared the write."""
        with mock.patch.dict(sys.modules, patch):
            ops.begin(_path(count), "Spanish", asker=asker(model))
            ops.JOB["thread"].join(10)
            ops.start_watching()
            with mock.patch.object(ops, "_redraw"):
                ops._job_tick()

    def test_the_writing_phase_does_not_offer_stop_and_the_next_job_does_again(self):
        texts = captions(130)
        ops, _bpy, _scene, _strips, _undo, patch = _load_ops(texts)
        ops.WRITE_CHUNK_S = -1.0
        self.start_write(ops, patch, 130, Model())
        with mock.patch.dict(sys.modules, patch), mock.patch.object(ops, "_redraw"):
            ops._job_tick()
            line = ops.PROGRESS.line()
            while ops._job_tick() is not None:
                pass
        self.assertIn("writing", line)
        self.assertNotIn("Stop", line, "Stop does nothing while the result is written")
        gate = threading.Event()
        model = Model()
        with mock.patch.dict(sys.modules, patch):
            ops.begin(_path(130), "Spanish", asker=asker(lambda *a, **k: (gate.wait(5), model(*a, **k))[1]))
            self.assertIn("Stop: right-click a caption.", ops.PROGRESS.line())
            gate.set()
            ops.JOB["thread"].join(10)
            with mock.patch.object(ops, "_redraw"):
                ops.finish()

    def test_the_fallback_font_clause_says_no_word_highlight_for_a_word_by_word_style(self):
        for words, expect in ((True, True), (False, False)):
            with self.subTest(words=words):
                texts = captions(4, words=1)
                ops, _bpy, _scene, strips, _undo, patch = _load_ops(texts)
                cops = patch[_PKG + ".captions_ops"]
                for s in strips.values():
                    s.tag = {"words": words}
                cops.cap = types.SimpleNamespace(tag_words=lambda tag: ("highlight" if tag["words"] else "none", ""))
                cops.tag_of = lambda strip: strip.tag
                cops.fallback_clause = lambda count, no_words=False: "FB {:d} {!r}.".format(count, no_words)
                cops.set_caption_text = lambda _scene, strip, text, names=None: setattr(strip, "text", text) or True
                _status, done = self.run_job(ops, patch, 4, Model())
                self.assertEqual(done[1], "Translated 4 of 4 captions to Spanish in 1 batch. FB 4 {!r}.".format(expect))

    def test_an_undo_in_the_middle_of_the_write_makes_it_start_again_and_one_undo_step_at_the_end(self):
        for which in ("undo_post", "redo_post"):
            with self.subTest(handler=which):
                texts = captions(130)
                ops, bpy, _scene, strips, undo, patch = _load_ops(texts)
                ops.WRITE_CHUNK_S = -1.0
                self.start_write(ops, patch, 130, Model())
                self.assertEqual(ops.JOB["phase"], "writing")
                self.assertIn(ops._on_undo_redo, bpy.app.handlers.undo_post)
                self.assertIn(ops._on_undo_redo, bpy.app.handlers.redo_post)
                lines = []
                with mock.patch.dict(sys.modules, patch), mock.patch.object(ops, "_redraw"):
                    for _ in range(64):
                        ops._job_tick()
                    self.assertEqual(sum(1 for i, st in enumerate(strips.values()) if st.text != texts[i]), 65)
                    for i, st in enumerate(strips.values()):            # the undo: the scene goes back to before the write
                        st.text = texts[i]
                    for fn in getattr(bpy.app.handlers, which):
                        fn(None)
                    while True:
                        nxt = ops._job_tick()
                        lines.append(ops.PROGRESS.line())
                        if nxt is None:
                            break
                self.assertTrue(any("an undo came in, writing again: 0 of 130" in x for x in lines), lines[:3])
                self.assertTrue(all(st.text == "T:" + texts[i] for i, st in enumerate(strips.values())))
                self.assertEqual(undo.call_count, 1, "one undo step, after a complete pass")
                self.assertIn("Translated 130 of 130", ops.JOB["message"])
                self.assertEqual((bpy.app.handlers.undo_post, bpy.app.handlers.redo_post), ([], []))

    def test_after_an_undo_a_caption_with_some_other_text_is_left_and_counted(self):
        texts = captions(10)
        ops, bpy, _scene, strips, undo, patch = _load_ops(texts)
        ops.WRITE_CHUNK_S = -1.0
        self.start_write(ops, patch, 10, Model())
        with mock.patch.dict(sys.modules, patch), mock.patch.object(ops, "_redraw"):
            for _ in range(5):
                ops._job_tick()
            for i, st in enumerate(strips.values()):
                st.text = texts[i]
            strips["cap3"].text = "the undo brought back another text"
            bpy.app.handlers.undo_post[0](None)
            while ops._job_tick() is not None:
                pass
        self.assertEqual(strips["cap3"].text, "the undo brought back another text")
        self.assertIn("Translated 9 of 10", ops.JOB["message"])
        self.assertIn("1 were changed, renamed or removed meanwhile", ops.JOB["message"])
        self.assertEqual(undo.call_count, 1)

    def test_a_file_load_during_the_write_drops_the_handlers_and_writes_nothing_more(self):
        texts = captions(130)
        ops, bpy, _scene, strips, undo, patch = _load_ops(texts)
        ops.WRITE_CHUNK_S = -1.0
        self.start_write(ops, patch, 130, Model())
        with mock.patch.dict(sys.modules, patch), mock.patch.object(ops, "_redraw"):
            for _ in range(9):
                ops._job_tick()
            ops.reset()                                      # what the load handler does
            self.assertEqual((bpy.app.handlers.undo_post, bpy.app.handlers.redo_post), ([], []))
            self.assertIsNone(ops._job_tick())
        self.assertEqual(sum(1 for i, st in enumerate(strips.values()) if st.text != texts[i]), 10)
        self.assertEqual(undo.call_count, 0)

    def test_the_stop_entry_stops_the_job_and_what_is_finished_is_written(self):
        ops, _bpy, _scene, strips, undo, patch = _load_ops(captions(200))
        model = Model()
        with mock.patch.dict(sys.modules, patch):
            self.assertFalse(ops.BFACW_OT_translate_stop.poll(None))
            gate = threading.Event()

            def held(*a, **k):
                out = model(*a, **k)
                if len(model.requests) == 2:
                    gate.wait(5)
                return out
            ops.begin(_path(200), "Spanish", asker=asker(held))
            time.sleep(0.2)
            self.assertTrue(ops.BFACW_OT_translate_stop.poll(None))
            self.assertEqual(ops.BFACW_OT_translate_stop.execute(None, None), {'FINISHED'})
            self.assertIn("stopping after this request", ops.PROGRESS.line())
            gate.set()
            ops.JOB["thread"].join(10)
        self.ticks(ops, patch)
        self.assertIn("Stopped after 2 of 4 batches", ops.JOB["message"])
        self.assertEqual(undo.call_count, 1)
        self.assertEqual(strips["cap99"].text, "T:" + strips["cap99"].text[2:])
        self.assertEqual(strips["cap100"].text, captions(200)[100])

    def test_a_deleted_or_renamed_strip_is_left_alone_and_counted(self):
        texts = captions(10)
        ops, _bpy, _scene, strips, _undo, patch = _load_ops(texts)
        model = Model()

        def ask(*a, **k):
            del strips["cap1"]                                   # removed
            strips["cap2"].name = "renamed"                       # renamed: the name we hold is gone
            strips["renamed"] = strips.pop("cap2")
            return model(*a, **k)
        _status, done = self.run_job(ops, patch, 10, ask)
        self.assertIn("Translated 8 of 10", done[1])
        self.assertIn("2 were changed, renamed or removed meanwhile", done[1])
        self.assertEqual(strips["renamed"].text, texts[2])

    def test_the_engines_context_is_asked_for(self):
        ops, _bpy, _scene, _strips, _undo, patch = _load_ops(captions(10))
        asked = []
        sro = patch[_PKG + ".scene_reader_ops"]
        sro.context_tokens = lambda: asked.append(1) or 16384
        model = Model()
        self.run_job(ops, patch, 10, model)
        self.assertEqual(asked, [1])

    def test_a_caption_the_artist_changed_meanwhile_is_left_as_they_made_it(self):
        texts = captions(10)
        ops, _bpy, _scene, strips, _undo, patch = _load_ops(texts)
        model = Model()

        def ask(*a, **k):
            strips["cap2"].text = "my own words"
            return model(*a, **k)
        _status, done = self.run_job(ops, patch, 10, ask)
        self.assertEqual(strips["cap2"].text, "my own words")
        self.assertIn("Translated 9 of 10", done[1])
        self.assertIn("1 were changed, renamed or removed meanwhile", done[1])

    def test_a_second_start_is_refused_and_a_load_forgets_the_job(self):
        ops, _bpy, _scene, _strips, _undo, patch = _load_ops(captions(130))
        gate = threading.Event()
        model = Model()
        with mock.patch.dict(sys.modules, patch):
            ops.begin(_path(130), "Spanish", asker=asker(lambda *a, **k: (gate.wait(5), model(*a, **k))[1]))
            self.assertEqual(ops.begin(_path(130), "Spanish", asker=asker(model))[0], "busy")
            ops.reset()
            gate.set()
            self.assertFalse(ops.JOB["running"])
            self.assertEqual(ops.PROGRESS.line(), "")

    def test_a_context_too_small_is_refused_with_a_true_message_and_nothing_starts(self):
        ops, _bpy, _scene, _strips, _undo, patch = _load_ops(captions(10))
        model = Model()
        with mock.patch.dict(sys.modules, patch):
            status, why = ops.begin(_path(10), "Spanish", asker=asker(model), context=1500)
        self.assertEqual(status, "error")
        self.assertIn("1K", why)
        self.assertIn("at least 4K", why)
        self.assertFalse(ops.JOB["running"])
        self.assertEqual(model.requests, [])

    def test_the_engine_is_asked_for_its_real_context(self):
        ops, _bpy, _scene, _strips, _undo, patch = _load_ops(captions(500, words=40))
        model = Model()
        with mock.patch.dict(sys.modules, patch):
            ops.begin(_path(500), "Spanish", asker=asker(model), context=8192)
            ops.JOB["thread"].join(10)
        self.assertGreater(len(model.requests), 10)
        for r in model.requests:
            self.assertLess(sum(TB.estimate_tokens(m["content"]) for m in r["messages"]) + r["kw"]["max_tokens"], 8192)
        with mock.patch.object(ops, "_redraw"), mock.patch.dict(sys.modules, patch):
            ops.finish()

    def test_an_external_agent_gets_the_chat_for_a_small_job_and_the_switch_message_for_a_big_one(self):
        ops, _bpy, _scene, _strips, _undo, patch = _load_ops(captions(120))

        def external(purpose="This tool", vision=False):
            raise AJ.Unavailable("{:s} asks the model directly; an External Agent or Harness runs its own. Switch "
                                 "Coworker to Local LLM or Remote API to use it.".format(purpose), "external")
        with mock.patch.dict(sys.modules, patch), mock.patch.object(AJ, "resolve_asker", external):
            self.assertEqual(ops.begin(_path(TB.MAX_LINES), "Spanish"), ("chat", ""))
            status, why = ops.begin(_path(TB.MAX_LINES + 1), "Spanish")
        self.assertEqual(status, "error")
        self.assertIn("With an External Agent, Translate Captions goes through the chat, 50 captions at a time", why)
        self.assertIn("select 50 or fewer, or switch Coworker to Local LLM or Remote API to translate all 51", why)
        self.assertFalse(ops.JOB["running"])

    def test_no_engine_says_so_and_nothing_starts(self):
        ops, _bpy, _scene, _strips, _undo, patch = _load_ops(captions(10))

        def none(purpose="This tool", vision=False):
            raise AJ.Unavailable("{:s} needs a running model: start Coworker with a local model first.".format(purpose))
        with mock.patch.dict(sys.modules, patch), mock.patch.object(AJ, "resolve_asker", none):
            status, why = ops.begin(_path(10), "Spanish")
        self.assertEqual((status, why[:34]), ("error", "Translate Captions needs a running"))

    def test_style_timing_position_and_colour_are_not_touched(self):
        """Only the text goes through ``set_caption_text``; nothing else on a strip is set by the job."""
        texts = captions(5)
        ops, _bpy, _scene, strips, _undo, patch = _load_ops(texts)
        for s in strips.values():
            s.frame_final_start, s.transform, s.color = 10, (1, 2), (1, 0, 0, 1)
        self.run_job(ops, patch, 5, Model())
        for s in strips.values():
            self.assertEqual((s.frame_final_start, s.transform, s.color), (10, (1, 2), (1, 0, 0, 1)))
        src = (_ADDON / "translate_ops.py").read_text(encoding="utf-8")
        self.assertNotIn("transform", src)
        self.assertNotIn("frame_final", src)

    def test_a_worker_that_dies_ends_the_job_with_a_line(self):
        ops, _bpy, _scene, strips, undo, patch = _load_ops(captions(5))

        def boom(*_a, **_k):
            raise RuntimeError("engine fell over")
        _status, done = self.run_job(ops, patch, 5, boom)
        self.assertIn("failed", done[1])
        self.assertIn("engine fell over", done[1])
        self.assertEqual(undo.call_count, 0)


# -- 3. the chat route that remains --------------------------------------------------------------------

class TestChatRoute(unittest.TestCase):
    """``find_reply`` and the watcher of ``ui_context_menus`` (loaded the way test_context_menus does)."""

    @classmethod
    def setUpClass(cls):
        import test_context_menus as tcm    # pylint: disable=import-outside-toplevel
        cls.tcm = tcm

    def setUp(self):
        self._saved = {k: v for k, v in sys.modules.items() if k == "bpy" or k.startswith(("bpy.", "_fakecw"))}
        for k in list(self._saved):
            del sys.modules[k]

    def tearDown(self):
        for k in [k for k in sys.modules if k == "bpy" or k.startswith(("bpy.", "_fakecw"))]:
            del sys.modules[k]
        sys.modules.update(self._saved)

    def menus(self):
        return self.tcm._load_menus("ASK", {})

    def test_find_reply_goes_by_the_question_not_by_a_place_in_the_history(self):
        m, _c, _p, _mods = self.menus()
        q = "Translate the text into French:\n\nHello"
        old = {"role": "user", "content": q}
        history = [{"role": "user", "content": "x"}, old, {"role": "assistant", "content": "old answer"}]
        # the same question asked again; the history is shorter after the chat compacted it
        known = [old]
        history[:] = [{"role": "user", "content": q}, {"role": "assistant", "content": "Bonjour"}]
        self.assertEqual(m.find_reply(history, q, known), (True, "Bonjour"))
        self.assertEqual(m.find_reply(history[:1], q, known), (True, ""))
        self.assertEqual(m.find_reply([{"role": "assistant", "content": "x"}], q, known), (False, ""))
        # an older identical question and its answer are not the answer to the new one
        self.assertEqual(m.find_reply([old, {"role": "assistant", "content": "old answer"}], q, known), (False, ""))

    def test_the_answer_is_taken_after_the_history_was_made_shorter(self):
        """#694: 'nothing was written and the wand waited 600 s': a place counted before the chat compacted its history
        pointed past the answer."""
        def run(m, c, types_):
            hist = [{"role": "user", "content": "u%d" % i} for i in range(40)]
            state = types_.SimpleNamespace(is_thinking=True, conversation_history=hist, error="")
            m._thread_state = lambda editor="", create=False: state
            m.agent_controller_history = lambda _e="": hist
            written = []
            m.apply_translation = lambda path, span, text: written.append(text)
            me = types_.SimpleNamespace(path="a.text", current="Hello", what="the text", shown=True, span="",
                                        report=lambda *a: None)
            m.BFACW_OT_translate.execute(me, c)
            question = m._PENDING["question"]
            hist.append({"role": "user", "content": question})
            hist[:] = hist[-3:]                                # the chat compacts: 40 messages become 3
            hist.append({"role": "assistant", "content": "Bonjour"})
            state.is_thinking = False
            self.assertIsNone(m._apply_when_answered())
            self.assertEqual(written, ["Bonjour"])
            self.assertEqual(m._PENDING, {})
            self.assertEqual(m._PROGRESS.line(), "")
        import types
        menus, ctx, _p, _m = self.menus()
        run(menus, ctx, types)

    def test_the_reply_search_stops_at_the_next_user_message(self):
        m, _c, _p, _mods = self.menus()
        q = "Translate the text into French:\n\nHello"
        history = [{"role": "user", "content": q}, {"role": "user", "content": "another question"},
                   {"role": "assistant", "content": "answer to another"}]
        self.assertEqual(m.find_reply(history, q, []), (True, ""))

    def test_a_turn_that_ended_with_no_answer_and_no_error_waits_the_15_s_grace(self):
        def run(m, c, types_):
            hist = []
            state = types_.SimpleNamespace(is_thinking=False, conversation_history=hist, error="")
            m._thread_state = lambda editor="", create=False: state
            m.agent_controller_history = lambda _e="": hist
            lines = []
            m._PROGRESS.sink = types_.SimpleNamespace(show=lambda t, owner=None: None, clear=lambda owner=None: None,
                                                      show_for=lambda x, s=0, owner=None: lines.append(x))
            me = types_.SimpleNamespace(path="a.text", current="Hello", what="the text", shown=True, span="",
                                        report=lambda *a: None)
            m.BFACW_OT_translate.execute(me, c)
            hist.append({"role": "user", "content": m._PENDING["question"]})
            m._apply_when_answered()
            m._PENDING["idle"] = time.time() - 8
            self.assertEqual(m._apply_when_answered(), 0.5, "8 s is inside the grace of a turn that ended quietly")
            m._PENDING["idle"] = time.time() - m.IDLE_GRACE_S - 1
            self.assertIsNone(m._apply_when_answered())
            self.assertIn("the chat turn ended without an answer", lines[-1])
        import types
        menus, ctx, _p, _m = self.menus()
        run(menus, ctx, types)

    def test_execute_dispatch_for_many_captions_started_busy_error_chat(self):
        import types
        menus, ctx, _p, _m = self.menus()
        reports = []
        started = []
        outcome = {"v": ("started", "")}
        fake = types.SimpleNamespace(begin=lambda *a, **k: started.append(a) or outcome["v"], reset=lambda: None,
                                     start_watching=lambda: started.append("watch"), JOB={"names": ["a", "b", "c"]})
        sys.modules["_fakecw.translate_ops"] = fake
        caps = sys.modules["_fakecw.captions"]
        path = caps.TRANSLATE_PREFIX + json.dumps({"scene": "S", "strips": ["a", "b", "c"]})
        me = types.SimpleNamespace(path=path, current="x", what="y", shown=True, span="",
                                   report=lambda lvl, text: reports.append((lvl, text)))
        menus.agent_controller_history = lambda _e="": []
        self.assertEqual(menus.BFACW_OT_translate.execute(me, ctx), {'FINISHED'})
        self.assertIn("watch", started)
        self.assertIn("Translating 3 captions into", reports[-1][1])
        self.assertIn("right-click a caption to stop", reports[-1][1])
        outcome["v"] = ("busy", "Translate Captions is already running (right-click a caption to stop it)")
        self.assertEqual(menus.BFACW_OT_translate.execute(me, ctx), {'CANCELLED'})
        self.assertEqual(reports[-1], ({'WARNING'}, outcome["v"][1]))
        outcome["v"] = ("error", "too small")
        self.assertEqual(menus.BFACW_OT_translate.execute(me, ctx), {'CANCELLED'})
        self.assertEqual(reports[-1], ({'ERROR'}, "too small"))
        self.assertFalse(menus._PENDING)
        outcome["v"] = ("chat", "")                          # an External Agent, a small job: the chat route
        self.assertEqual(menus.BFACW_OT_translate.execute(me, ctx), {'FINISHED'})
        self.assertTrue(menus._PENDING)
        menus._forget_pending()

    def test_a_question_that_is_not_in_the_history_ends_in_seconds_with_a_line(self):
        def run(m, c, types_):
            state = types_.SimpleNamespace(is_thinking=False, conversation_history=[], error="")
            m._thread_state = lambda editor="", create=False: state
            m.agent_controller_history = lambda _e="": []
            lines = []
            m._PROGRESS.sink = types_.SimpleNamespace(show=lambda t, owner=None: None, clear=lambda owner=None: None,
                                                      show_for=lambda x, s=0, owner=None: lines.append(x))
            me = types_.SimpleNamespace(path="a.text", current="Hello", what="the text", shown=True, span="",
                                        report=lambda *a: None)
            m.BFACW_OT_translate.execute(me, c)
            m._apply_when_answered()
            self.assertTrue(m._PENDING)
            m._PENDING["idle"] = time.time() - 5
            self.assertIsNone(m._apply_when_answered())
            self.assertEqual(m._PENDING, {})
            self.assertIn("the question is no longer in the chat history", lines[-1])
        import types
        menus, ctx, _p, _m = self.menus()
        run(menus, ctx, types)

    def test_a_turn_that_ended_with_an_error_says_it_after_a_short_grace(self):
        def run(m, c, types_):
            hist = []
            state = types_.SimpleNamespace(is_thinking=False, conversation_history=hist, error="This request is too big")
            m._thread_state = lambda editor="", create=False: state
            m.agent_controller_history = lambda _e="": hist
            lines = []
            m._PROGRESS.sink = types_.SimpleNamespace(show=lambda t, owner=None: None, clear=lambda owner=None: None,
                                                      show_for=lambda x, s=0, owner=None: lines.append(x))
            me = types_.SimpleNamespace(path="a.text", current="Hello", what="the text", shown=True, span="",
                                        report=lambda *a: None)
            m.BFACW_OT_translate.execute(me, c)
            hist.append({"role": "user", "content": m._PENDING["question"]})
            m._apply_when_answered()
            m._PENDING["idle"] = time.time() - 5
            self.assertIsNone(m._apply_when_answered())
            self.assertIn("the chat turn ended without an answer: This request is too big", lines[-1])
        import types
        menus, ctx, _p, _m = self.menus()
        run(menus, ctx, types)


if __name__ == "__main__":
    unittest.main()
