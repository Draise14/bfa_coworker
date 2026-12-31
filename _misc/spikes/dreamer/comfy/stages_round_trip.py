"""Dreamer spike: the stages, one subject, made to be shown side by side.

Throwaway (not shipped).  The maintainer could not tell which picture was which stage.  This makes each
stage once and names it:

    unlit dream        the blockout dreamed under even light, then one more edit that removes what shadow is left
    the dream          the same picture with light, as an edit of the unlit one: once with a creative light,
                       once with the scene's own sun put into words
    the unlit splat    made from the unlit dream
    the lamps          read from each pair (lit / unlit); the lamp is taken to stand in front of the thing

    python stages_round_trip.py --url http://127.0.0.1:8199 --blockout blockout.png --out <dir> --comfy-output <dir>
"""

import argparse
import glob
import io
import json
import math
import os
import shutil
import sys
import time

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                              # noqa: E402
from delight_relight_round_trip import normals_of                # noqa: E402
from flat_then_lit_round_trip import FLAT, FREE, W, lum, read_light   # noqa: E402
from object_mask_round_trip import build as klein                # noqa: E402
from props_per_view_round_trip import alpha_of                   # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from segment_and_splat_round_trip import cut_out                 # noqa: E402
from triposplat_round_trip import build as splat_job             # noqa: E402

N = 1024
UNSHADOW = ("Repaint this picture with every remaining shadow removed and change nothing else. No shadow under the beard on the neck and chest, no "
            "shadow under the chin, no shadow on or under the shoulders, no darker side, no shadow on the ground. The marble is evenly bright "
            "everywhere, as in a shadowless white studio lit from all sides. Keep every shape, outline, vein and detail exactly where it is and "
            "exactly the same size. Same pale grey background.")
SCENE = ("Repaint this picture with new lighting and change nothing else. A clear white sun shines from the upper left, in front of the bust; its "
         "right side is in shade; under the beard and the chin there are shadows; a shadow falls to the right on the ground. Keep every shape, "
         "outline, vein and detail exactly where it is and exactly the same size. Same background.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--blockout", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--camera", default="3.899,-6.593,3.0")
    ap.add_argument("--target", default="0,0,1.55")
    ap.add_argument("--lens", type=float, default=50.0)
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    R = {"seconds": {}, "pairs": {}, "unlit": {}}
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    block = Image.open(args.blockout).convert("RGB").resize((N, N), Image.LANCZOS)

    def dream(tag, refs, prompt, seed):
        t0 = time.perf_counter()
        names = ["dreamer_stage_%d.png" % i for i in range(len(refs))]
        data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, seed, names, N, N, prompt), {n: png(r) for n, r in zip(names, refs)})
        im = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
        im.save(os.path.join(args.out, tag + ".png"))
        R["seconds"][tag] = round(time.perf_counter() - t0, 1)
        return im

    first = dream("unlit_first", [block], FLAT, args.seed)
    unlit = dream("unlit", [first], UNSHADOW, args.seed + 5)
    creative = dream("dream_creative", [unlit], FREE, args.seed + 2)
    scene = dream("dream_from_scene", [unlit], SCENE, args.seed + 3)

    subject = np.asarray(alpha_of(client, png(unlit)).resize((N, N))) > 127
    s0 = np.asarray(alpha_of(client, png(first)).resize((N, N))) > 127
    xs = np.nonzero(subject.any(axis=0))[0]
    mid = (xs.min() + xs.max()) // 2
    for tag, im, m in (("first", first, s0 & subject), ("after_removing_what_shadow_was_left", unlit, s0 & subject)):
        l = lum(im)
        med = float(np.median(l[m]))
        R["unlit"][tag] = {"left_half_over_right_half_brightness": round(float(l[:, :mid][m[:, :mid]].mean() / max(float(l[:, mid:][m[:, mid:]].mean()), 1e-3)), 2),
                           "share_of_the_thing_darker_than_half_its_usual_brightness": round(float((l[m] < 0.5 * med).mean()), 3)}
    R["unlit"]["outline_kept_by_the_second_edit"] = round(float((s0 & subject).sum()) / max(float((s0 | subject).sum()), 1.0), 3)

    cut, box = cut_out(unlit, subject)
    cut = cut.resize((N, N), Image.LANCZOS)
    cut_path = os.path.join(args.out, "cut_unlit.png")
    cut.save(cut_path)
    white = Image.new("RGB", (N, N), (255, 255, 255))
    white.paste(cut, (0, 0), cut)
    x0, y0, x1, y1 = box
    fov = math.degrees(2.0 * math.atan(math.tan(math.atan(18.0 / args.lens)) * max(x1 - x0, y1 - y0) * 1.25 / 1024.0))
    S = 512
    sq = int(max(x1 - x0, y1 - y0) * 1.25)
    ncrop = normals_of(client, png(white), fov).resize((sq, sq), Image.LANCZOS)
    nfull = Image.new("RGB", (N, N), (128, 128, 255))
    nfull.paste(ncrop, ((x0 + x1) // 2 - sq // 2, (y0 + y1) // 2 - sq // 2))
    nrm = np.asarray(nfull.resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(2)), dtype=np.float64) / 127.5 - 1.0
    nrm /= np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-6)
    ms = np.asarray(Image.fromarray((subject * 255).astype(np.uint8)).resize((S, S)).filter(ImageFilter.MinFilter(9)), dtype=np.uint8) > 127
    cam = np.array([float(x) for x in args.camera.split(",")])
    tgt = np.array([float(x) for x in args.target.split(",")])
    fwd = (tgt - cam) / np.linalg.norm(tgt - cam)
    right = np.cross(fwd, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    axes = (right, np.cross(right, fwd), fwd)
    for tag, lit in (("creative", creative), ("from_scene", scene)):
        la = np.asarray(alpha_of(client, png(lit)).resize((N, N))) > 127
        light, _pic = read_light(lit, unlit, ms, nrm, axes, in_front=True)
        bg = np.asarray(lit, dtype=np.float64)[~(la | subject)] / 255.0
        light["background_colour_of_the_dream"] = [round(float(x), 3) for x in np.median(bg, axis=0)]
        R["pairs"][tag] = {"outline_kept": round(float((subject & la).sum()) / max(float((subject | la).sum()), 1.0), 3), "lamp": light}
    with open(os.path.join(args.out, "stages_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)

    client.upload_image("dreamer_splat_in.png", png(cut))
    pat = os.path.join(args.comfy_output, "**", "*.ply")
    before = set(glob.glob(pat, recursive=True))
    t0 = time.perf_counter()
    client.wait(client.submit(splat_job("scene", args.gaussians, "bust_unlit", 4)), poll=0.25, timeout=900)
    R["seconds"]["splat"] = round(time.perf_counter() - t0, 1)
    new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
    items = []
    if new:
        ply = os.path.join(args.out, "splat_unlit.ply")
        shutil.copy2(new[-1], ply)
        items.append({"name": "bust", "ply": ply, "cut": cut_path, "box": [int(v) for v in box], "picture": os.path.join(args.out, "unlit.png"), "rest_on": "floor"})
    json.dump(items, open(os.path.join(args.out, "stage_items.json"), "w", encoding="utf-8"), indent=1)
    with open(os.path.join(args.out, "stages_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)
    print("STAGES DONE", flush=True)


if __name__ == "__main__":
    main()
