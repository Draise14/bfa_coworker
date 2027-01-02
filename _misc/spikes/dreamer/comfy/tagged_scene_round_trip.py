"""Dreamer spike: tags that act inside their own masks, from a source with no cast shadows.  Throwaway (not shipped).

Three tracks per look, at 25, 50, 75, 100 %:
  whole  : the whole view in one dream, as before, but from the shadowless source (does that alone stop things being invented?)
  tagged : one dream per tag, each held to that tag's mask from the 3D scene, each with that tag's own words, one after the other
  thing  : the gnome alone.  75 % now starts from nothing inside his region with the sharp view as guide; 100 % sees the view blurred

    python tagged_scene_round_trip.py --url ... --source view_no_shadows.png --masks <dir with mask_<tag>.png> --out <dir>
"""

import argparse
import io
import json
import os
import sys
import time

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                              # noqa: E402
from reference_transfer_round_trip import LOOKS                  # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from segment_and_splat_round_trip import detect, fill_holes   # noqa: E402
from style_weight_round_trip import N, job                       # noqa: E402

HOLD = {25: 3, 50: 2, 75: 1, 100: 0}
TAGS = [("walls", "warm plastered cottage walls with a few curved wooden beams; only walls, nothing stands against them and nothing is built into them"),
        ("floor", "a wooden plank floor"),
        ("rug", "a round woven rug lying flat on the floor"),
        ("fireplace", "a stone fireplace with a wooden mantel and a stone chimney breast above it"),
        ("window", "a small cottage window set into the wall"),
        ("chair", "a plump, cozy armchair"),
        ("table", "a little round wooden table"),
        ("gnome", "a cheerful garden gnome with a tall red pointed hat, a long white beard, a green coat and brown boots")]
WHAT = ("the inside of a cute, cozy hobbit-hole room shown as an open corner diorama: warm plastered walls, a wooden plank floor with a round woven rug, "
        "a stone fireplace with a wooden mantel, a small window, an armchair, a little round wooden table, and standing on the rug " + TAGS[-1][1])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--source", required=True)
    ap.add_argument("--masks", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=31)
    ap.add_argument("--only-thing", action="store_true", help="only the gnome-alone track")
    ap.add_argument("--depths", default="", help="JSON: how far each tag stands from the camera; a tag may grow over what stands behind it, never over what stands in front")
    ap.add_argument("--no-gnome-track", action="store_true")
    ap.add_argument("--gnome-fix", action="store_true", help="the gnome's dream weight and seeds again, put back by depth: over what stands behind him, under what stands in front")
    ap.add_argument("--others", action="store_true", help="seed per object, reference weight, and the world tag (backdrop, world light)")
    ap.add_argument("--refs", default="", help="folder with world_<look>.jpg and sheet_<look>.jpg")
    ap.add_argument("--dials", action="store_true", help="three dials as ladders: dream weight up to the full dream, tag bias, scene-light influence")
    ap.add_argument("--looks", default="", help="comma-separated looks to run (default: all)")
    ap.add_argument("--scene-light-words", default="", help="the scene's own lamps, said in words (written from the lamps' data)")
    ap.add_argument("--lit-view", default="", help="the view as a grey model lit by the scene's own lamps: a second guide for the light pass")
    ap.add_argument("--tag-weight", action="store_true", help="the tag-weight round: scene dream weight fixed, the tags' own weight laddered")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    src = Image.open(args.source).convert("RGB").resize((N, N), Image.LANCZOS)
    src.save(os.path.join(args.out, "source.jpg"), quality=90)
    masks = {}
    for tag, _w in TAGS:
        f = os.path.join(args.masks, "mask_%s.png" % tag)
        if os.path.exists(f):
            masks[tag] = Image.open(f).convert("RGBA").split()[-1].resize((N, N), Image.LANCZOS)
    R = {"errors": [], "tags_with_a_mask": {t: round(float((np.asarray(m) > 127).mean()), 3) for t, m in masks.items()}}
    A = lambda im: np.asarray(im, dtype=np.float32) / 255.0
    tagged_any = np.zeros((N, N), dtype=bool)
    for m in masks.values():
        tagged_any |= np.asarray(m) > 127

    def run(prompt, seed, refs, start=None, start_step=0, mask=None):
        ups = {"dreamer_tg_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        if start is not None:
            ups["dreamer_tg_start.png"] = png(start)
        if mask is not None:
            ups["dreamer_tg_mask.png"] = png(mask.convert("RGB"))
        try:
            data, _t = timed_job(client, job(prompt, seed, names, "dreamer_tg_start.png" if start is not None else None, start_step,
                                             "dreamer_tg_mask.png" if mask is not None else None), ups)
        except Exception as ex:
            R["errors"].append(str(ex)[-300:])
            return None
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))

    PROPS = ("fireplace", "window", "chair", "table", "gnome")
    depth = json.load(open(args.depths, encoding="utf-8")) if args.depths else {}

    def region(tag, grow, blur):
        """Where a tag may be painted: its own mask grown, over props standing behind it, never over props standing in front of it.

        (The maintainer saw the gnome's feet painted into the table in front of him; and then that he should still be allowed over the chair behind him.)
        Without depths, every other prop is kept clear.
        """
        g = np.asarray(masks[tag].filter(ImageFilter.MaxFilter(grow)), dtype=np.float32)
        if tag in PROPS:
            for other in PROPS:
                if other == tag or other not in masks:
                    continue
                if depth and tag in depth and other in depth and depth[other] > depth[tag]:
                    continue                                     # the other stands behind: may be painted over
                g = np.minimum(g, 255.0 - np.asarray(masks[other], dtype=np.float32))
        return Image.fromarray(g.astype(np.uint8)).filter(ImageFilter.GaussianBlur(blur))

    hold = "Every thing stays exactly where it is and exactly the same size; nothing is added and nothing is taken away."
    free = ("Keep the idea of the picture and roughly where things stand, but this is a free, finished painting of it: outlines may change, shapes may be "
            "redrawn with character, and small things that belong in such a place may be added.")
    GROW = {25: 5, 50: 9, 75: 21, 100: 41}
    # What a tag's own weight means, on top of the scene's dream weight:
    #   25  the tag names its part; the part keeps its outline
    #   50  the outline may soften
    #   75  the part is stylised: its outline may change, it may lean and bulge as the look wants
    #   100 the part is redrawn with character from nothing inside a wide region
    T_GROW = {25: 5, 50: 15, 75: 35, 100: 71}
    T_SAY = {25: "It stays exactly where it is and exactly the same size, with exactly its outline.",
             50: "It stays where it is and the same size; its outline may soften.",
             75: "It stays where it stands, but it is stylised: its outline may change, and it may lean, bulge or stick out as this look wants.",
             100: "It stays where it stands, but it is redrawn freely with character, as this look wants: its outline and proportions may change."}

    def tag_pass(cur, tag, words, look, scene_w, tag_w, seed):
        """One tag dreamt inside its region.  The tag dream weight, evened out (the first ladder looked the same from 25 to 75 %):
        25 starts from the picture as it is; from 50 the part starts from nothing with the picture as guide; 75 and 100 see the guide blurred."""
        pm = region(tag, T_GROW[tag_w], 2)
        guide = cur if tag_w < 75 else cur.filter(ImageFilter.GaussianBlur(3 if tag_w == 75 else 8))
        return run("In this picture of a 3D scene, paint the marked part as %s, painted as %s. Soft even light. %s Nothing else is added." % (words, look["style"], T_SAY[tag_w]),
                   seed, [guide], start=cur, start_step=HOLD[scene_w] if tag_w == 25 else 0, mask=pm)

    LIGHTS = {"even": "soft daylight from the open side of the room: one light on everything, with the gentle shadows each thing casts on the floor and on the things beside it",
              "dream": "night: a fire burns in the fireplace and throws warm orange light and long soft shadows across the whole room and everything in it; the "
                       "corners fall into cool blue dusk"}

    def light_pass(cur, look, which):
        """The dream-light pass: the parts were painted one by one, each in its own light.  One edit of the whole picture puts one light on
        everything, each thing in its place.  (An edit from the picture as guide, not a start from it: that is how the lit dream kept its drawing.)"""
        got = run("Repaint this picture with new lighting and change nothing else. The light is %s. Everything is lit by that one light, as one painting, as %s. "
                  "Keep every shape, outline, colour patch and detail exactly where it is and exactly the same size; nothing is added and nothing is taken away."
                  % (LIGHTS[which], look["style"]), args.seed + 50, [cur])
        return got if got is not None else cur

    def unify(cur, look):
        return light_pass(cur, look, "even")

    lit_view = Image.open(args.lit_view).convert("RGB").resize((N, N), Image.LANCZOS) if args.lit_view else None
    if args.scene_light_words:
        LIGHTS["scene_words"] = args.scene_light_words

    def light_from_picture(cur, look):
        """Light from the scene, shown not told: the same view as a grey model under the scene's lamps is the second picture."""
        got = run("The first picture is a painting of a room. The second picture shows the same room as a plain grey model, lit by its lamps. Repaint the first "
                  "picture with the lighting of the second and change nothing else: light comes from the same places, with the same colours, and shadows fall "
                  "the same way. It stays the painting it is, as %s. Keep every shape, outline, colour patch and detail of the first picture exactly where it "
                  "is and exactly the same size; nothing is added and nothing is taken away." % look["style"], args.seed + 51, [cur, lit_view])
        return got if got is not None else cur

    looks = {k: v for k, v in LOOKS.items() if not args.looks or k in args.looks.split(",")}
    if args.dials:
        SCENE_W = 75
        STEP = {25: 3, 50: 2, 75: 1, 100: 0}
        MORNING = "a bright, sunny morning: warm sunlight fills the room"
        for key, look in looks.items():
            t0 = time.perf_counter()
            what = WHAT + ", on " + MORNING                      # the scene's dream direction carries a light of its own
            # 1. dream weight, up to the full dream
            for w in (25, 50, 75):
                im = run("Repaint this picture of a 3D scene as %s, painted as %s. %s" % (what, look["style"], hold), args.seed, [src], start=src, start_step=HOLD[w])
                if im is not None:
                    im.save(os.path.join(args.out, "dw_%s_%03d.jpg" % (key, w)), quality=90)
            im = run("The picture is a rough, blurred view of a 3D scene. Paint %s, as %s. %s" % (what, look["style"], free), args.seed, [src.filter(ImageFilter.GaussianBlur(8))])
            if im is not None:
                im.save(os.path.join(args.out, "dw_%s_095.jpg" % key), quality=90)
            im = run("Paint %s, as %s. A free, finished painting with a composition of its own." % (what, look["style"]), args.seed, [])   # no picture at all: direction only
            if im is not None:
                im.save(os.path.join(args.out, "dw_%s_100.jpg" % key), quality=90)
            # 2. tag bias: the dream's own picture, pulled towards the tags more and more
            own = run("Repaint this picture of a 3D scene as %s, painted as %s. %s" % (what, look["style"], hold), args.seed, [src], start=src, start_step=HOLD[SCENE_W])
            if own is None:
                continue
            own.save(os.path.join(args.out, "bias_%s_000.jpg" % key), quality=90)
            full = None
            for b in (25, 50, 75, 100):
                cur = own
                for n_t, (tag, words) in enumerate(TAGS):
                    if tag not in masks:
                        continue
                    got = run("In this picture of a 3D scene, paint the marked part as %s, painted as %s. It stays exactly where the grey model has it and exactly that "
                              "size. Nothing else is added." % (words, look["style"]), args.seed + n_t, [src], start=cur, start_step=STEP[b], mask=region(tag, 9, 2))
                    cur = got if got is not None else cur
                cur.save(os.path.join(args.out, "bias_%s_%03d.jpg" % (key, b)), quality=90)
                d = np.abs(A(cur) - A(own)).mean(axis=2)
                R["bias_%s_%03d" % (key, b)] = {"changed_from_the_dreams_own_picture_inside_the_tags": round(float(d[tagged_any].mean()), 3),
                                                  "changed_outside_every_tag": round(float(d[~tagged_any].mean()), 3)}
                full = cur
            # 3. scene-light influence: from the direction's own light to the scene's lamps
            if full is not None and args.scene_light_words:
                LIGHTS["direction"] = MORNING
                p0 = light_pass(full, look, "direction")
                p0.save(os.path.join(args.out, "light_%s_000.jpg" % key), quality=90)
                for sl in (25, 50, 75, 100):
                    got = run("Repaint this picture with new lighting and change nothing else. The light is %s. Everything is lit by that light, as one painting, as %s. "
                              "Keep every shape, outline, colour patch and detail exactly where it is and exactly the same size; nothing is added and nothing is taken "
                              "away." % (args.scene_light_words, look["style"]), args.seed + 50, [full], start=p0, start_step=STEP[sl])
                    if got is not None:
                        got.save(os.path.join(args.out, "light_%s_%03d.jpg" % (key, sl)), quality=90)
                        R["light_%s_%03d" % (key, sl)] = {"changed_from_the_directions_light": round(float(np.abs(A(got) - A(p0)).mean()), 3)}
            R["seconds_" + key] = round(time.perf_counter() - t0, 1)
            json.dump(R, open(os.path.join(args.out, "dials_results.json"), "w"), indent=1)
        print(json.dumps(R), flush=True)
        print("DIALS DONE", flush=True)
        return

    if args.others or args.gnome_fix:
        STEP = {25: 3, 50: 2, 75: 1, 100: 0}
        SET = [t for t in ("walls", "floor", "rug", "fireplace", "window") if t in masks]
        set_mask = np.zeros((N, N), dtype=np.float32)
        for t in SET:
            set_mask = np.maximum(set_mask, np.asarray(masks[t], dtype=np.float32))
        set_img = Image.fromarray(set_mask.astype(np.uint8)).filter(ImageFilter.GaussianBlur(2))
        sky_img = Image.fromarray((255 - np.where(tagged_any, 255, 0)).astype(np.uint8)).filter(ImageFilter.GaussianBlur(2))   # what no tag covers: the world behind the set
        all_img = Image.fromarray(np.where(tagged_any, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(2))
        gm = np.asarray(masks["gnome"]) > 127

        def build(look, scene_seed, gnome_seed, upto_gnome=False):
            """The tagged picture: every tag in its mask.  Each tag's seed comes from the scene's seed; the gnome may have his own."""
            cur = src
            for n_t, (tag, words) in enumerate(TAGS):
                if tag not in masks:
                    continue
                if tag == "gnome" and upto_gnome:
                    return cur
                seed = gnome_seed if tag == "gnome" else scene_seed + n_t
                got = run("In this picture of a 3D scene, paint the marked part as %s, painted as %s. Soft even light. It stays exactly where the grey model has it and "
                          "exactly that size. Nothing else is added." % (words, look["style"]), seed, [src], start=cur, start_step=0, mask=region(tag, 9, 2))
                cur = got if got is not None else cur
            return cur

        def gnome_on(cur, look, seed):
            got = run("In this picture of a 3D scene, paint the marked part as %s, painted as %s. Soft even light. It stays exactly where the grey model has it and "
                      "exactly that size. Nothing else is added." % (TAGS[-1][1], look["style"]), seed, [src], start=cur, start_step=0, mask=region("gnome", 9, 2))
            return got if got is not None else cur

        def put_back_by_depth(before, g, grow):
            """The dreamt gnome put back by depth.  Dreaming him in a grown region repaints whatever else lies in it (the chair behind him), and
            pasting the whole region back let the chair come out in front of him, or changed.  So: his outline is read from the dream; only that
            outline (and where he stood) is taken from the dream, laid over what stands behind him; what stands in front of him was never
            dreamt and stays on top."""
            rec = {}
            try:
                client.upload_image("dreamer_seg_in.png", png(g))
                got = [mm for _w, mm in detect(client, ["gnome"], 0.5)]
            except Exception:
                got = []
            old = np.asarray(masks["gnome"]) > 127
            allowed = np.asarray(region("gnome", grow, 0)) > 127
            if got:
                new = fill_holes(max(got, key=lambda mm: int(mm.sum())))
                new = np.asarray(Image.fromarray((new * 255).astype(np.uint8)).resize((N, N))) > 127
                rec["new_outline_overlap_with_his_mask"] = round(float((new & old).sum()) / max(float((new | old).sum()), 1.0), 3)
                rec["new_outline_size_over_his_mask"] = round(float(new.sum()) / max(float(old.sum()), 1.0), 2)
                take = (new & allowed) | old
            else:
                rec["outline_not_found"] = True
                take = allowed
            d = np.abs(A(g) - A(before)).mean(axis=2)
            rec["dreamt_region_px"] = int(allowed.sum())
            rec["left_as_it_was_behind_him_px"] = int((allowed & ~take).sum())
            rec["change_the_dream_made_there_and_was_not_taken"] = round(float(d[allowed & ~take].mean()) if (allowed & ~take).any() else 0.0, 3)
            show = Image.fromarray((take * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(3)).filter(ImageFilter.GaussianBlur(1.5))
            out = before.copy()
            out.paste(g, (0, 0), show)
            return out, rec

        if args.gnome_fix:
            for key, look in looks.items():
                S0, G0 = args.seed, args.seed + 7
                before = build(look, S0, G0, upto_gnome=True)
                before.save(os.path.join(args.out, "objw_%s_000.jpg" % key), quality=92)
                for w in (25, 50, 75, 100):
                    g = tag_pass(before, "gnome", TAGS[-1][1], look, 75, w, G0)
                    if g is None:
                        continue
                    g.save(os.path.join(args.out, "objw_raw_%s_%03d.jpg" % (key, w)), quality=92)
                    out, rec = put_back_by_depth(before, g, T_GROW[w])
                    out.save(os.path.join(args.out, "objw_%s_%03d.jpg" % (key, w)), quality=92)
                    R["objw_%s_%03d" % (key, w)] = rec
                for n_s in (1, 2, 3, 4):
                    g = tag_pass(before, "gnome", TAGS[-1][1], look, 75, 100, G0 + 100 * n_s)
                    if g is None:
                        continue
                    out, rec = put_back_by_depth(before, g, T_GROW[100])
                    out.save(os.path.join(args.out, "seedfix_%s_%d.jpg" % (key, n_s)), quality=92)
                    R["seedfix_%s_%d" % (key, n_s)] = rec
                json.dump(R, open(os.path.join(args.out, "gnome_fix_results.json"), "w"), indent=1)
            print(json.dumps(R), flush=True)
            print("GNOME FIX DONE", flush=True)
            return

        for key, look in looks.items():
            t0 = time.perf_counter()
            S0, G0 = args.seed, args.seed + 7
            # 1. seeds.  The gnome's own seed changes, the scene's stays: only he should change.
            before = build(look, S0, G0, upto_gnome=True)
            base = gnome_on(before, look, G0)
            base.save(os.path.join(args.out, "seed_%s_base.jpg" % key), quality=90)
            for n_s in (1, 2, 3, 4):
                g = gnome_on(before, look, G0 + 100 * n_s)
                g.save(os.path.join(args.out, "seed_gnome_%s_%d.jpg" % (key, n_s)), quality=90)
                d = np.abs(A(g) - A(base)).mean(axis=2)
                R["seed_gnome_%s_%d" % (key, n_s)] = {"changed_inside_the_gnome": round(float(d[gm].mean()), 3), "changed_outside_him": round(float(d[~gm].mean()), 3)}
            #    The scene's seed changes, the gnome keeps his own: everything but he should change.
            for n_s in (1, 2, 3, 4):
                g = build(look, S0 + 100 * n_s, G0)
                g.save(os.path.join(args.out, "seed_scene_%s_%d.jpg" % (key, n_s)), quality=90)
                d = np.abs(A(g) - A(base)).mean(axis=2)
                R["seed_scene_%s_%d" % (key, n_s)] = {"changed_inside_the_gnome": round(float(d[gm].mean()), 3), "changed_outside_him": round(float(d[~gm].mean()), 3)}
            # 2. reference weight.  A world reference on the set; a character sheet on the gnome.
            for kind, mask_img, words in (("world", set_img, "Repaint the marked parts of the first picture (walls, floor, fireplace, window, rug) in the colours and the way of painting of the "
                                            "second picture. Every part stays exactly where it is and exactly the same size."),
                                           ("sheet", region("gnome", 9, 2), "Repaint the gnome marked in the first picture as the character of the second picture: the same clothes, the same "
                                            "colours, the same way of painting. He keeps his place and his size.")):
                f = os.path.join(args.refs, "%s_%s.jpg" % (kind, key))
                if not (args.refs and os.path.exists(f)):
                    continue
                ref = Image.open(f).convert("RGB").resize((N, N), Image.LANCZOS)
                ref.save(os.path.join(args.out, "ref_%s_%s_picture.jpg" % (kind, key)), quality=90)
                for w in (25, 50, 75, 100):
                    got = run(words, args.seed + 60, [base if w < 100 or kind == "world" else src, ref], start=base, start_step=STEP[w], mask=mask_img)
                    if got is not None:
                        got.save(os.path.join(args.out, "ref_%s_%s_%03d.jpg" % (kind, key, w)), quality=90)
            # 3. the world tag: what stands behind the set, and the light it gives, each with its own influence
            world = "a clear night sky full of stars over dark rolling hills, with a large pale moon"
            for w in (25, 50, 75, 100):
                got = run("In this picture, paint the marked part, the world behind and around the little room, as %s, painted as %s. Nothing of the room changes." % (world, look["style"]),
                          args.seed + 70, [base], start=base, start_step=STEP[w], mask=sky_img)
                if got is not None:
                    got.save(os.path.join(args.out, "world_backdrop_%s_%03d.jpg" % (key, w)), quality=90)
                    if w == 100:
                        with_sky = got
            lit0 = None
            for w in (25, 50, 75, 100):
                got = run("Repaint the marked part of this picture, the little room and everything in it, with new lighting and change nothing else. It is lit by the world "
                          "around it: cool, pale moonlight from the night sky, from above, and deep blue shade. As %s. Keep every shape, outline, colour patch and detail "
                          "exactly where it is and exactly the same size." % look["style"], args.seed + 71, [base], start=base, start_step=STEP[w], mask=all_img)
                if got is not None:
                    got.save(os.path.join(args.out, "world_light_%s_%03d.jpg" % (key, w)), quality=90)
                    lit0 = got
            if lit0 is not None:
                got = run("In this picture, paint the marked part, the world behind and around the little room, as %s, painted as %s. Nothing of the room changes." % (world, look["style"]),
                          args.seed + 70, [lit0], start=lit0, start_step=0, mask=sky_img)
                if got is not None:
                    got.save(os.path.join(args.out, "world_both_%s.jpg" % key), quality=90)
            R["seconds_" + key] = round(time.perf_counter() - t0, 1)
            json.dump(R, open(os.path.join(args.out, "others_results.json"), "w"), indent=1)
        print(json.dumps(R), flush=True)
        print("OTHERS DONE", flush=True)
        return

    if args.tag_weight:
        SCENE_W = 75
        for key, look in LOOKS.items():
            t0 = time.perf_counter()
            im = None if args.scene_light_words else run("Repaint this picture of a 3D scene as %s, painted as %s. Soft even light. %s" % (WHAT, look["style"], hold),
                                                         args.seed, [src], start=src, start_step=HOLD[SCENE_W])
            if im is not None:
                im.save(os.path.join(args.out, "tw_scene_%s_000.jpg" % key), quality=90)
            before_gnome = None
            for tw in (25, 50, 75, 100):
                cur = src
                for n_t, (tag, words) in enumerate(TAGS):
                    if tag not in masks:
                        continue
                    if tag == "gnome" and tw == 25:
                        before_gnome = cur
                    got = tag_pass(cur, tag, words, look, SCENE_W, tw, args.seed + n_t)
                    cur = got if got is not None else cur
                cur.save(os.path.join(args.out, "tw_scene_raw_%s_%03d.jpg" % (key, tw)), quality=90)
                uni = cur if args.scene_light_words else unify(cur, look)
                if not args.scene_light_words:
                    uni.save(os.path.join(args.out, "tw_scene_%s_%03d.jpg" % (key, tw)), quality=90)
                if args.scene_light_words:
                    light_pass(cur, look, "scene_words").save(os.path.join(args.out, "tw_scene_lamps_words_%s_%03d.jpg" % (key, tw)), quality=90)
                    if lit_view is not None:
                        light_from_picture(cur, look).save(os.path.join(args.out, "tw_scene_lamps_picture_%s_%03d.jpg" % (key, tw)), quality=90)
                else:
                    lit = light_pass(cur, look, "dream")
                    lit.save(os.path.join(args.out, "tw_scene_lit_%s_%03d.jpg" % (key, tw)), quality=90)
                d, du = np.abs(A(cur) - A(src)).mean(axis=2), np.abs(A(uni) - A(cur)).mean(axis=2)
                R["tw_scene_%s_%03d" % (key, tw)] = {"changed_inside_the_tags": round(float(d[tagged_any].mean()), 3), "changed_outside_every_tag": round(float(d[~tagged_any].mean()), 3),
                                                       "the_unifying_dream_changed": round(float(du.mean()), 3)}
            # per object: only the gnome's tag weight goes up; every other tag stays at 25
            if before_gnome is not None and "gnome" in masks and not args.no_gnome_track:
                gm = np.asarray(masks["gnome"]) > 127
                for tw in (25, 50, 75, 100):
                    got = tag_pass(before_gnome, "gnome", TAGS[-1][1], look, SCENE_W, tw, args.seed + 7)
                    if got is None:
                        continue
                    uni = unify(got, look)
                    uni.save(os.path.join(args.out, "tw_gnome_%s_%03d.jpg" % (key, tw)), quality=90)
                    d = np.abs(A(got) - A(before_gnome)).mean(axis=2)
                    R["tw_gnome_%s_%03d" % (key, tw)] = {"changed_inside_the_gnome": round(float(d[gm].mean()), 3), "changed_outside_him": round(float(d[~gm].mean()), 3)}
            R["seconds_" + key] = round(time.perf_counter() - t0, 1)
            json.dump(R, open(os.path.join(args.out, "tag_weight_results.json"), "w"), indent=1)
        print(json.dumps(R), flush=True)
        print("TAG WEIGHT DONE", flush=True)
        return

    for key, look in LOOKS.items():
        t0 = time.perf_counter()
        for w in (25, 50, 75, 100):
            # whole: one dream of the whole view
            if args.only_thing:
                im = None
            elif w < 100:
                im = run("Repaint this picture of a 3D scene as %s, painted as %s. Soft even light. %s" % (WHAT, look["style"], hold), args.seed, [src], start=src, start_step=HOLD[w])
            else:
                im = run("The picture is a rough, blurred view of a 3D scene. Paint %s, as %s. Soft even light. %s" % (WHAT, look["style"], free), args.seed,
                         [src.filter(ImageFilter.GaussianBlur(8))])
            if im is not None:
                im.save(os.path.join(args.out, "whole_%s_%03d.jpg" % (key, w)), quality=90)
            # tagged: one dream per tag, inside its own mask, with its own words
            cur = src
            for n_t, (tag, words) in enumerate([] if args.only_thing else TAGS):
                if tag not in masks:
                    continue
                pm = region(tag, GROW[w], 2)
                say = ("It stays exactly where it is and exactly the same size." if w < 75 else
                       "It stays where it is; its outline may change a little, as this look wants." if w < 100 else
                       "It stays where it stands; its outline may change and it may be redrawn with character, as this look wants.")
                got = run("In this picture of a 3D scene, paint the marked part as %s, painted as %s. Soft even light. %s Nothing else is added." % (words, look["style"], say),
                          args.seed + n_t, [cur], start=cur, start_step=HOLD[w], mask=pm)
                if got is not None:
                    cur = got
            if not args.only_thing:
                cur.save(os.path.join(args.out, "tagged_%s_%03d.jpg" % (key, w)), quality=90)
                d = np.abs(A(cur) - A(src)).mean(axis=2)
                R["tagged_%s_%03d" % (key, w)] = {"changed_inside_the_tags": round(float(d[tagged_any].mean()), 3), "changed_outside_every_tag": round(float(d[~tagged_any].mean()), 3)}
            if im is not None:
                d = np.abs(A(im) - A(src)).mean(axis=2)
                R["whole_%s_%03d" % (key, w)] = {"changed_inside_the_tags": round(float(d[tagged_any].mean()), 3), "changed_outside_every_tag": round(float(d[~tagged_any].mean()), 3)}
            # thing: the gnome alone; from 75 % he starts from nothing inside his region
            if "gnome" in masks:
                grow = {25: 9, 50: 31, 75: 61, 100: 81}[w]
                pm = region("gnome", grow, 3)
                say = {25: "He stays exactly where he is and exactly the same size.", 50: "He stays where he is and the same size; his outline may soften.",
                       75: "He stays where he stands, but he is redrawn with character: his outline may change, parts may lean, bulge or stick out as this look wants.",
                       100: "His outline may change freely and he may be redrawn with character, as this look wants."}[w]
                ref = src if w < 100 else src.filter(ImageFilter.GaussianBlur(5))
                g = run("Paint %s in this picture, painted as %s. %s" % (TAGS[-1][1], look["style"], say), args.seed + 1, [ref], start=src,
                        start_step=HOLD[w] if w < 75 else 0, mask=pm)
                if g is not None:
                    g.save(os.path.join(args.out, "%s_%s_%03d.jpg" % ("thing_kept_clear" if args.only_thing else "thing", key, w)), quality=90)
                    gm = np.asarray(masks["gnome"]) > 127
                    d = np.abs(A(g) - A(src)).mean(axis=2)
                    R["thing_%s_%03d" % (key, w)] = {"changed_inside_the_thing": round(float(d[gm].mean()), 3), "changed_outside_it": round(float(d[~gm].mean()), 3)}
        R["seconds_" + key] = round(time.perf_counter() - t0, 1)
        json.dump(R, open(os.path.join(args.out, "tagged_scene_results%s.json" % ("_thing" if args.only_thing else "")), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("TAGGED DONE", flush=True)


if __name__ == "__main__":
    main()
