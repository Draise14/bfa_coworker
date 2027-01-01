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
WHAT = ("a cartoon living-room corner: a plump teal couch with two orange cushions and short wooden legs, and beside it a tall floor lamp with a "
        "yellow shade on a thin dark stand; a stylised 3D cartoon look with soft rounded shapes and clean, strong colours")
UNLIT = ("The picture is a plain grey model of a couch and a floor lamp. Paint it as " + WHAT + ". The light is soft and even, as under a bright "
         "overcast sky: it comes from every side at once. No cast shadows, no dark side, no bright side, no highlights; only the gentle soft "
         "shading that lives in creases and under overhangs. Every thing stays exactly where the grey model has it and exactly that size. Plain "
         "flat pale grey background and floor, nothing else in the picture.")
UNSHADOW = ("Repaint this picture with every remaining shadow removed and change nothing else. No shadow under or behind the couch, none under the "
            "cushions or beside the arms, none under the lamp shade, no darker side, no shadow on the ground. Every colour stays exactly as strong "
            "as it is: do not make anything paler or whiter. Keep every shape, outline and detail exactly where it is and exactly the same size. "
            "Same pale grey background.")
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
    ap.add_argument("--fine", type=int, default=8)
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    R = {"seconds": {}, "things": {}, "unlit": {}}
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    block = Image.open(args.blockout).convert("RGB").resize((N, N), Image.LANCZOS)

    def dream(tag, refs, prompt, seed):
        t0 = time.perf_counter()
        names = ["dreamer_scene_%d.png" % i for i in range(len(refs))]
        data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, seed, names, N, N, prompt), {n: png(r) for n, r in zip(names, refs)})
        im = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
        im.save(os.path.join(args.out, tag + ".png"))
        R["seconds"][tag] = round(time.perf_counter() - t0, 1)
        return im

    first = dream("unlit_first", [block], UNLIT, args.seed)
    unlit = dream("unlit", [first], UNSHADOW, args.seed + 5)
    creative = dream("dream_creative", [unlit], CREATIVE, args.seed + 2)

    bmask = np.asarray(alpha_of(client, png(block)).resize((N, N))) > 127
    subject = np.asarray(alpha_of(client, png(unlit)).resize((N, N))) > 127
    R["unlit_dream_and_blockout_outlines_overlap"] = round(float((subject & bmask).sum()) / max(float((subject | bmask).sum()), 1.0), 3)
    R["unlit_dream_size_over_blockout_size"] = round(float(subject.sum()) / max(float(bmask.sum()), 1.0), 2)
    for tag, im in (("first", first), ("after_one_edit", unlit)):
        l = lum(im)
        med = float(np.median(l[subject]))
        R["unlit"][tag] = {"share_darker_than_three_quarters_of_its_usual_brightness": round(float((l[subject] < 0.75 * med).mean()), 3)}

    # the things, by word, in the unlit dream
    client.upload_image("dreamer_seg_in.png", png(unlit))
    words = [w.strip() for w in args.things.split(",") if w.strip()]
    masks = {}
    for word in words:
        try:
            got = [m for _w, m in detect(client, [word], 0.5)]
        except Exception:
            got = []
        if got:
            masks[word] = fill_holes(max(got, key=lambda m: int(m.sum())))
    over = np.asarray(unlit, dtype=np.float32).copy()
    for i, (word, m) in enumerate(masks.items()):
        over[m] = over[m] * 0.55 + np.array([(230, 60, 60), (60, 120, 230), (60, 190, 90)][i % 3], dtype=np.float32) * 0.45
    found = Image.fromarray(over.astype(np.uint8))
    found.save(os.path.join(args.out, "things_found.jpg"), quality=88)
    R["words_that_found_nothing"] = [w for w in words if w not in masks]

    # the light, read from the pair over everything that was found
    S = 512
    nrm = np.asarray(normals_of(client, png(unlit), 39.6).resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(2)), dtype=np.float64) / 127.5 - 1.0
    nrm /= np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-6)
    ms = np.asarray(Image.fromarray((subject * 255).astype(np.uint8)).resize((S, S)).filter(ImageFilter.MinFilter(9)), dtype=np.uint8) > 127
    cam = np.array([float(x) for x in args.camera.split(",")])
    tgt = np.array([float(x) for x in args.target.split(",")])
    fwd = (tgt - cam) / np.linalg.norm(tgt - cam)
    right = np.cross(fwd, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    light, _pic = read_light(creative, unlit, ms, nrm, (right, np.cross(right, fwd), fwd), in_front=True)
    la = np.asarray(alpha_of(client, png(creative)).resize((N, N))) > 127
    light["background_colour_of_the_dream"] = [round(float(x), 3) for x in np.median(np.asarray(creative, dtype=np.float64)[~(la | subject)] / 255.0, axis=0)]
    R["creative_dream"] = {"outline_kept": round(float((subject & la).sum()) / max(float((subject | la).sum()), 1.0), 3), "lamp": light}

    items, strips = [], []
    for word, mask in masks.items():
        name = word.replace(" ", "_")
        rec = {"share_of_the_picture": round(float(mask.mean()), 3)}
        cut, box = cut_out(unlit, mask)
        cut = cut.resize((N, N), Image.LANCZOS)
        white = Image.new("RGB", (N, N), (255, 255, 255))
        white.paste(cut, (0, 0), cut)
        t0 = time.perf_counter()
        flat_data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed + 9, ["dreamer_scene_flat.png"], N, N, DELIGHT % ("a cartoon " + word)), {"dreamer_scene_flat.png": png(white)})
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
        rec["share_darker_than_three_quarters_before_the_last_step"] = round(float((lw_[m] < 0.75 * float(np.median(lw_[m]))).mean()), 3)
        rec["share_darker_than_three_quarters_after"] = round(float((lf[m] < 0.75 * float(np.median(lf[m]))).mean()), 3)
        final_cut = final_img.copy()
        final_cut.putalpha(cut.split()[-1])
        cut_path = os.path.join(args.out, "cut_%s.png" % name)
        final_cut.save(cut_path)
        client.upload_image("dreamer_splat_in.png", png(final_cut))
        pat = os.path.join(args.comfy_output, "**", "*.ply")
        before = set(glob.glob(pat, recursive=True))
        client.wait(client.submit(splat_job("scene", args.gaussians, "scene_" + name, 4)), poll=0.25, timeout=900)
        rec["seconds_flat_repaint_and_splat"] = round(time.perf_counter() - t0, 1)
        new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
        if new:
            ply = os.path.join(args.out, "splat_%s.ply" % name)
            shutil.copy2(new[-1], ply)
            items.append({"name": name, "ply": ply, "cut": cut_path, "box": [int(v) for v in box], "picture": os.path.join(args.out, "unlit.png"), "rest_on": "floor"})
            for f in new:                                         # the server's own copy is not needed again
                try:
                    os.remove(f)
                except OSError:
                    pass
        R["things"][name] = rec
        strip = Image.new("RGB", (384 * 3 + 8, 384), (255, 255, 255))
        for i, im in enumerate((white, flat_rgb, final_img)):
            strip.paste(im.resize((384, 384), Image.LANCZOS), (i * 388, 0))
        strips.append(strip)
    if strips:
        sheet = Image.new("RGB", (strips[0].size[0], 388 * len(strips) - 4), (255, 255, 255))
        for i, im in enumerate(strips):
            sheet.paste(im, (0, i * 388))
        sheet.save(os.path.join(args.out, "things_unlit_steps.jpg"), quality=90)
    json.dump(items, open(os.path.join(args.out, "scene_items.json"), "w", encoding="utf-8"), indent=1)
    with open(os.path.join(args.out, "scene_stages_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)
    print("SCENE DONE", flush=True)


if __name__ == "__main__":
    main()
