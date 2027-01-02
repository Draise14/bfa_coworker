"""Dreamer spike: the same stages on a scene of several things (a cartoon couch and a floor lamp).

Throwaway (not shipped).  As ``stages_round_trip.py``, with what is new for more than one thing:

* the things are found in the unlit dream by word (the segmenter), one outline each;
* each thing gets its own last unlit step (broad colour x fine drawing) and its own splat;
* the unlit dream is edited once, not three times: the bust showed every edit bleaches a little more.

    python scene_stages_round_trip.py --url http://127.0.0.1:8199 --blockout blockout.png --out <dir> --comfy-output <dir>
        --things "couch,floor lamp"
"""

import argparse
import glob
import io
import json
import os
import shutil
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bust_delight_round_trip import masked_soft                  # noqa: E402
from comfy_client import ComfyClient                              # noqa: E402
from delight_relight_round_trip import DELIGHT, normals_of       # noqa: E402
from flat_then_lit_round_trip import W, lum, read_light          # noqa: E402
from object_mask_round_trip import build as klein                # noqa: E402
from props_per_view_round_trip import alpha_of                   # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from segment_and_splat_round_trip import cut_out, detect, fill_holes   # noqa: E402
from triposplat_round_trip import build as splat_job             # noqa: E402

N = 1024
COUCH = ("a cartoon living-room corner: a plump teal couch with two orange cushions and short wooden legs, and beside it a tall floor lamp with a "
         "yellow shade on a thin dark stand; a stylised 3D cartoon look with soft rounded shapes and clean, strong colours")
SOFT = ("The light is soft and even, as under a bright overcast sky: it comes from every side at once. No cast shadows, no dark side, no bright "
        "side, no highlights; only the gentle soft shading that lives in creases and under overhangs.")
UNLIT = ("The picture is a plain grey model. Paint it as %s. " + SOFT + " Every thing stays exactly where the grey model has it and exactly that "
         "size. Plain flat pale grey background and floor, nothing else in the picture.")
# A first try gave the model the side's grey model AND the painted front ("paint the first as the things in the second").
# It ignored the grey model and painted the front again, twice.  So a side is dreamt from its own grey model and words alone.
OTHER_SIDE = UNLIT + " The things are seen from behind and to one side, exactly as the grey model shows them."
# The next try: the side's picture is a photograph of the front's own splat from that side, so every side starts from one shape.
REPAINT = ("The picture is a rough 3D capture of %s, seen from behind. On this side its colours are dark, smeared and partly missing. Repaint it "
           "clean and finished, as the same thing seen from this side: keep every shape, outline and part exactly where it is and exactly the "
           "same size; give every part its proper colour and material. " + SOFT + " Plain flat pale grey background and floor, nothing else in "
           "the picture.")
COMPLETE = ("This is %s, cut out of a larger picture. Parts of it are missing or cut away where other things stood in front of it. Paint it whole and "
            "complete, as it looks standing alone: restore every missing part. What is there stays exactly as it is, in the same place and at the "
            "same size, with the same colours, the same style and the same soft even light. Plain white background, nothing else in the picture.")
CREATIVE = ("Repaint this picture with new lighting and change nothing else. It is evening: a low, warm sun shines in from the left through a "
            "window; the right sides are in cool blue shade; long shadows fall to the right on the floor. Keep every shape, outline, colour patch "
            "and detail exactly where it is and exactly the same size. Same background.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--blockout", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--things", default="couch,floor lamp")
    ap.add_argument("--camera", default="3.899,-6.593,3.0")
    ap.add_argument("--target", default="0,0,1.55")
    ap.add_argument("--lens", type=float, default=50.0)
    ap.add_argument("--fine", type=int, default=24, help="shading broader than this many pixels is taken off; smaller shading (creases, under overhangs) stays")
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--views", default="", help="JSON file: other sides of the same blockout, [{name, blockout, location, target, lens}]")
    ap.add_argument("--blockout-spec", default="", help="JSON file: the blockout's parts, to write the viewport manifest")
    ap.add_argument("--manifest-out", default="")
    ap.add_argument("--hands-on-file", default="")
    ap.add_argument("--shell", default="", help="also make the set itself as one splat: these words say what to take out of the picture first")
    ap.add_argument("--shell-gaussians", type=int, default=262144)
    ap.add_argument("--light-words", default="", help="the lit dream's light, in words (default: evening sun through a window)")
    ap.add_argument("--complete", action="store_true", help="dream each cut-out once more, alone, so what stood hidden behind other things is restored")
    ap.add_argument("--describe", default="", help='JSON: what each word is, for that dream, e.g. {"table": "a little round wooden table with a mug on it"}')
    ap.add_argument("--unlit-from", default="", help="use this picture as the unlit dream (no new dream, no lit dream, no light read)")
    ap.add_argument("--whole", action="store_true", help="one thing: whatever stands out from the background, not found by word")
    ap.add_argument("--what", default=COUCH, help="what the grey model is to be painted as")
    ap.add_argument("--phase", default="all", choices=["all", "front", "sides", "repaint"],
                    help="front: the front dream and its splats, and a manifest that photographs them from the other sides; "
                         "sides: those photographs repainted and made into splats, and the final manifest")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    R = {"seconds": {}, "things": {}, "unlit": {}}
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    load = lambda path: Image.open(path).convert("RGB").resize((N, N), Image.LANCZOS)
    block = load(args.blockout)
    words = [w.strip() for w in args.things.split(",") if w.strip()]
    describe = json.loads(args.describe) if args.describe else {}
    cam = [float(x) for x in args.camera.split(",")]
    tgt = [float(x) for x in args.target.split(",")]

    def dream(tag, refs, prompt, seed):
        t0 = time.perf_counter()
        names = ["dreamer_scene_%d.png" % i for i in range(len(refs))]
        data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, seed, names, N, N, prompt), {n: png(r) for n, r in zip(names, refs)})
        im = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
        im.save(os.path.join(args.out, tag + ".png"))
        R["seconds"][tag] = round(time.perf_counter() - t0, 1)
        return im

    def things_of(view, unlit, block_img, whole_as=None, gaussians=None):
        """The things of one side: found by word, each given its last unlit step and its own splat."""
        bmask = np.asarray(alpha_of(client, png(block_img)).resize((N, N))) > 127
        subject = np.asarray(alpha_of(client, png(unlit)).resize((N, N))) > 127
        l = lum(unlit)
        rec = {"dream_and_blockout_outlines_overlap": round(float((subject & bmask).sum()) / max(float((subject | bmask).sum()), 1.0), 3),
               "dream_size_over_blockout_size": round(float(subject.sum()) / max(float(bmask.sum()), 1.0), 2),
               "share_darker_than_three_quarters_of_its_usual_brightness": round(float((l[subject] < 0.75 * float(np.median(l[subject]))).mean()), 3), "things": {}}
        client.upload_image("dreamer_seg_in.png", png(unlit))
        masks = {}
        for word in ([] if (args.whole or whole_as) else words):
            try:
                got = [m for _w, m in detect(client, [word], 0.5)]
            except Exception:
                got = []
            if got:
                masks[word] = fill_holes(max(got, key=lambda m: int(m.sum())))
            elif len(words) == 1:                               # one thing only: whatever stands out from the background is it
                masks[word] = fill_holes(subject)
        over = np.asarray(unlit, dtype=np.float32).copy()
        for i, (word, m) in enumerate(masks.items()):
            over[m] = over[m] * 0.55 + np.array([(230, 60, 60), (60, 120, 230), (60, 190, 90)][i % 3], dtype=np.float32) * 0.45
        Image.fromarray(over.astype(np.uint8)).save(os.path.join(args.out, "found_%s.jpg" % view), quality=88)
        if whole_as:
            masks[whole_as] = fill_holes(subject)
        elif args.whole:
            masks[words[0]] = fill_holes(subject)
        rec["words_that_found_nothing"] = [w for w in words if w not in masks]
        items, strips = [], []
        for word, mask in masks.items():
            name = word.replace(" ", "_") + ("" if view in ("front", "shell") else "_" + view)
            Image.fromarray((mask * 255).astype(np.uint8)).save(os.path.join(args.out, "mask_%s.png" % name))
            t = {"share_of_the_picture": round(float(mask.mean()), 3)}
            cut, box = cut_out(unlit, mask)
            cut = cut.resize((N, N), Image.LANCZOS)
            white = Image.new("RGB", (N, N), (255, 255, 255))
            white.paste(cut, (0, 0), cut)
            before_pic = white
            if args.complete and not whole_as:                   # what other things hid is not in the cut-out: dream it whole, alone and large
                whole_pic = dream("complete_" + name, [white], COMPLETE % describe.get(word, "a " + word), args.seed + 6)
                ca = alpha_of(client, png(whole_pic)).resize((N, N))
                grew = float((np.asarray(ca) > 127).sum()) / max(float((np.asarray(cut.split()[-1]) > 127).sum()), 1.0)
                t["completed_size_over_cut_out_size"] = round(grew, 2)
                cut = whole_pic.convert("RGBA")
                cut.putalpha(ca)
                white = Image.new("RGB", (N, N), (255, 255, 255))
                white.paste(cut, (0, 0), cut)
            t0 = time.perf_counter()
            flat_data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed + 9, ["dreamer_scene_flat.png"], N, N, DELIGHT % ("a " + word)), {"dreamer_scene_flat.png": png(white)})
            flat_rgb = Image.open(io.BytesIO(flat_data)).convert("RGB").resize((N, N))
            m = np.asarray(cut.split()[-1], dtype=np.uint8) > 127
            m2 = m & (np.asarray(alpha_of(client, flat_data).resize((N, N)), dtype=np.uint8) > 127)
            I = (np.asarray(white, dtype=np.float64) / 255.0) ** 2.2
            A = (np.asarray(flat_rgb, dtype=np.float64) / 255.0) ** 2.2
            broad = np.where(m2[..., None], masked_soft(A, m2, 10), masked_soft(A, m2, 40))
            li = I @ W
            fine = np.where(m, li / np.maximum(masked_soft(li, m, args.fine), 1e-3), 1.0)
            final = np.clip(broad * np.clip(fine, 0.4, 2.0)[..., None], 0.0, 1.0) ** (1.0 / 2.2)
            final[~m] = 1.0
            final_img = Image.fromarray((final * 255).astype(np.uint8))
            lf, lw_ = (final ** 2.2) @ W, lum(white)
            t["share_darker_than_three_quarters_before_the_last_step"] = round(float((lw_[m] < 0.75 * float(np.median(lw_[m]))).mean()), 3)
            t["share_darker_than_three_quarters_after"] = round(float((lf[m] < 0.75 * float(np.median(lf[m]))).mean()), 3)
            final_cut = final_img.copy()
            final_cut.putalpha(cut.split()[-1])
            cut_path = os.path.join(args.out, "cut_%s.png" % name)
            final_cut.save(cut_path)
            client.upload_image("dreamer_splat_in.png", png(final_cut))
            pat = os.path.join(args.comfy_output, "**", "*.ply")
            before = set(glob.glob(pat, recursive=True))
            client.wait(client.submit(splat_job("scene", gaussians or args.gaussians, "scene_" + name, 4)), poll=0.25, timeout=900)
            t["seconds_flat_repaint_and_splat"] = round(time.perf_counter() - t0, 1)
            new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
            if new:
                ply = os.path.join(args.out, "splat_%s.ply" % name)
                shutil.copy2(new[-1], ply)
                items.append({"name": name, "word": word, "ply": ply, "cut": cut_path, "box": [int(v) for v in box],
                              "picture": os.path.join(args.out, ("unlit" if view == "front" else "unlit_" + view) + ".png"), "foot_on_floor": True, "rest_on": "floor"})
                for f in new:                                     # the server's own copy is not needed again
                    try:
                        os.remove(f)
                    except OSError:
                        pass
            rec["things"][name] = t
            strip = Image.new("RGB", (384 * 3 + 8, 384), (255, 255, 255))
            for i, im in enumerate((before_pic, white, final_img) if args.complete else (white, flat_rgb, final_img)):
                strip.paste(im.resize((384, 384), Image.LANCZOS), (i * 388, 0))
            strips.append(strip)
        if strips:
            sheet = Image.new("RGB", (strips[0].size[0], 388 * len(strips) - 4), (255, 255, 255))
            for i, im in enumerate(strips):
                sheet.paste(im, (0, i * 388))
            sheet.save(os.path.join(args.out, "unlit_steps_%s.jpg" % view), quality=90)
        return items, rec, subject

    views = json.load(open(args.views, encoding="utf-8")) if args.views else []
    state_path = os.path.join(args.out, "front_state.json")
    if args.phase in ("sides", "repaint"):                       # the front was made by an earlier run
        st = json.load(open(state_path, encoding="utf-8"))
        R, items, light = st["R"], st["items"], st["light"]
        unlit = load(os.path.join(args.out, "unlit.png"))
    else:
        # the unlit dream (soft light from every side asked for from the start; no "remove shadows" edit afterwards,
        # the bust showed each such edit bleaches the colours), then the lit dream as an edit of it
        if args.unlit_from:
            unlit = load(args.unlit_from)
            unlit.save(os.path.join(args.out, "unlit.png"))
        else:
            unlit = dream("unlit", [block], UNLIT % args.what, args.seed)
        lit_words = CREATIVE if not args.light_words else (
            "Repaint this picture with new lighting and change nothing else. " + args.light_words + " Keep every shape, outline, colour patch and detail "
            "exactly where it is and exactly the same size. Same background.")
        creative = None if args.unlit_from else dream("dream_creative", [unlit], lit_words, args.seed + 2)
        items, R["unlit"]["front"], subject = things_of("front", unlit, block)
        if args.shell:                                           # the set itself: the same picture with the things taken out, as one splat
            empty = dream("unlit_shell", [unlit], "Remove %s from this picture and change nothing else. Where they stood, continue the floor, the rug and "
                          "the walls behind them. Everything else stays exactly where it is, the same size, the same colours, the same soft even light. "
                          "Same plain background." % args.shell, args.seed + 4)
            more, R["unlit"]["shell"], _s = things_of("shell", empty, block, whole_as="room", gaussians=args.shell_gaussians)
            for it in more:
                it.pop("foot_on_floor", None)
                it["is_shell"] = True
            items = more + items                                 # the set first, the things after
    groups = {it["word"]: [{"item": it["name"], "camera": cam}] for it in items if "camera" not in it}
    for n_v, vw in enumerate(views if args.phase != "front" else []):
        vb = load(vw["blockout"])
        if vw.get("capture"):                                     # a photograph of the front's splats from this side, repainted
            vu = dream("unlit_" + vw["name"], [load(vw["capture"])], REPAINT % args.what, args.seed)
        else:
            vu = dream("unlit_" + vw["name"], [vb], OTHER_SIDE % args.what, args.seed)
        if args.phase == "repaint":                              # only the repainted pictures are wanted (colour for the one splat)
            continue
        more, R["unlit"][vw["name"]], _s = things_of(vw["name"], vu, load(vw["capture"]) if vw.get("capture") else vb)
        for it in more:
            it["camera"] = {"location": vw["location"], "target": vw["target"], "lens": vw.get("lens", 50.0)}
            if it["word"] in groups:
                it["match_to"] = groups[it["word"]][0]["item"]     # same place and height as the front's splat of this thing
                groups[it["word"]].append({"item": it["name"], "camera": vw["location"]})
        items += more

    light = None
    if args.phase not in ("sides", "repaint") and not args.unlit_from:
        # the light, read from the pair
        S = 512
        nrm = np.asarray(normals_of(client, png(unlit), 39.6).resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(2)), dtype=np.float64) / 127.5 - 1.0
        nrm /= np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-6)
        ms = np.asarray(Image.fromarray((subject * 255).astype(np.uint8)).resize((S, S)).filter(ImageFilter.MinFilter(9)), dtype=np.uint8) > 127
        c3, t3 = np.array(cam), np.array(tgt)
        fwd = (t3 - c3) / np.linalg.norm(t3 - c3)
        right = np.cross(fwd, [0.0, 0.0, 1.0])
        right /= np.linalg.norm(right)
        light, _pic = read_light(creative, unlit, ms, nrm, (right, np.cross(right, fwd), fwd), in_front=True)
        la = np.asarray(alpha_of(client, png(creative)).resize((N, N))) > 127
        light["background_colour_of_the_dream"] = [round(float(x), 3) for x in np.median(np.asarray(creative, dtype=np.float64)[~(la | subject)] / 255.0, axis=0)]
        R["creative_dream"] = {"outline_kept": round(float((subject & la).sum()) / max(float((subject | la).sum()), 1.0), 3), "lamp": light}
        json.dump({"R": R, "items": items, "light": light}, open(state_path, "w", encoding="utf-8"))

    json.dump(items, open(os.path.join(args.out, "scene_items.json"), "w", encoding="utf-8"), indent=1)
    if args.manifest_out and args.phase != "repaint":
        front = [it["name"] for it in items if "camera" not in it]
        splice = [{"name": w.replace(" ", "_") + "_spliced", "members": g, "out": os.path.join(args.out, "splat_%s_spliced.ply" % w.replace(" ", "_"))}
                  for w, g in groups.items() if len(g) > 1]
        joined = [g["name"] for g in splice] or front
        behind = [-cam[0], -cam[1], cam[2]]
        side = [cam[1], -cam[0], cam[2]]
        shots = [["ui_c1_front_only_no_material", front, 0, None, None], ["ui_c2_front_only_from_behind_no_material", front, 0, behind, tgt],
                 ["ui_c3_spliced_no_material", joined, 0, None, None], ["ui_c4_spliced_from_behind_no_material", joined, 0, behind, tgt],
                 ["ui_c5_spliced_from_the_side_no_material", joined, 0, side, tgt],
                 ["ui_c6_one_sun", joined, 1, None, None], ["ui_c7_one_sun_from_behind", joined, 1, behind, tgt], ["ui_c8_one_sun_front_only", front, 1, None, None]]
        if args.phase == "front":                                # only: place the front's splats and photograph them from the other sides
            splice, joined, shots = [], front, []
        man = {"dream": os.path.join(args.out, "unlit.png"), "items": items, "splice": splice, "splat_material": True, "shots": shots, "only": ["ui_c"],
               "rigs": {"one_sun": {"sun_towards": light["towards_light_in_scene_axes"], "sun_energy": 5.0, "sun_color": light["colour_of_the_lamp"],
                                    "sun_angle_degrees": 2.0, "ambient": 0.6, "backdrop": light["background_colour_of_the_dream"]}}}
        if args.blockout_spec:
            man["blockout"] = json.load(open(args.blockout_spec, encoding="utf-8"))
        if args.phase == "front":
            man["capture_views"] = [{"name": v["name"], "location": v["location"], "target": v["target"], "lens": v.get("lens", 50.0), "to": v["capture"], "things": front} for v in views]
        if args.hands_on_file and args.phase != "front":
            man["hands_on"] = {"save_to": args.hands_on_file, "ambient_scale": 0.5, "scenes": [
                {"name": "1 Front dream only - one sun", "things": front, "rig": "one_sun", "blockout": True, "behind": os.path.join(args.out, "dream_creative.png")},
                {"name": "2 Spliced from three sides - one sun", "things": joined, "rig": "one_sun", "blockout": True, "behind": os.path.join(args.out, "dream_creative.png")}]}
        json.dump(man, open(args.manifest_out, "w", encoding="utf-8"), indent=1)
    with open(os.path.join(args.out, "scene_stages_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)
    print("SCENE DONE", flush=True)


if __name__ == "__main__":
    main()
