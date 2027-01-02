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
from bust_delight_round_trip import FLAT as FLAT_REPAINT, masked_soft   # noqa: E402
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
    ap.add_argument("--unlit-passes", type=int, default=3, help="how many times the unlit dream is edited again to remove what shadow is left")
    ap.add_argument("--fine", type=int, default=8, help="pixels: shading broader than this is taken off at the end, drawing finer than this stays")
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
    steps, unlit = [("first", first)], first
    for i in range(args.unlit_passes):                            # the same edit again and again: each takes off a little more
        unlit = dream("unlit_pass_%d" % (i + 1), [unlit], UNSHADOW, args.seed + 5 + i)
        steps.append(("edit_%d" % (i + 1), unlit))
    unlit.save(os.path.join(args.out, "unlit.png"))
    creative = dream("dream_creative", [unlit], FREE, args.seed + 2)
    scene = dream("dream_from_scene", [unlit], SCENE, args.seed + 3)

    subject = np.asarray(alpha_of(client, png(unlit)).resize((N, N))) > 127
    s0 = np.asarray(alpha_of(client, png(first)).resize((N, N))) > 127
    R["unlit"]["outline_kept_through_all_edits"] = round(float((s0 & subject).sum()) / max(float((s0 | subject).sum()), 1.0), 3)
    both = s0 & subject
    xs = np.nonzero(both.any(axis=0))[0]
    mid = (xs.min() + xs.max()) // 2

    def measure(im, m):
        l = lum(im)
        med = float(np.median(l[m]))
        fine = np.log(np.clip(np.where(m, l / np.maximum(masked_soft(l, m, 6), 1e-3), 1.0), 0.3, 3.0))
        return {"left_half_over_right_half_brightness": round(float(l[:, :mid][m[:, :mid]].mean() / max(float(l[:, mid:][m[:, mid:]].mean()), 1e-3)), 2),
                "share_darker_than_half_its_usual_brightness": round(float((l[m] < 0.5 * med).mean()), 3),
                "share_darker_than_three_quarters": round(float((l[m] < 0.75 * med).mean()), 3)}, fine

    fine0 = None
    for tag, im in steps:
        rec, fine = measure(im, both)
        if fine0 is None:
            fine0 = fine
        rec["fine_drawing_kept_from_the_first"] = round(float(np.corrcoef(fine0[both], fine[both])[0, 1]), 3)
        R["unlit"][tag] = rec

    cut, box = cut_out(unlit, subject)
    cut = cut.resize((N, N), Image.LANCZOS)
    cut_path = os.path.join(args.out, "cut_unlit.png")
    cut.save(cut_path)
    white = Image.new("RGB", (N, N), (255, 255, 255))
    white.paste(cut, (0, 0), cut)
    # last step, plain numbers: broad colour from a flat repaint, fine drawing from the edited dream.  Takes off the shading
    # the edits could not (under the beard, on the shoulder) and keeps what is smaller than --fine pixels (veins, curls, creases)
    t0 = time.perf_counter()
    flat_data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed + 9, ["dreamer_stage_flat.png"], N, N, FLAT_REPAINT), {"dreamer_stage_flat.png": png(white)})
    R["seconds"]["flat_repaint"] = round(time.perf_counter() - t0, 1)
    flat_rgb = Image.open(io.BytesIO(flat_data)).convert("RGB").resize((N, N))
    m = np.asarray(cut.split()[-1], dtype=np.uint8) > 127
    m2 = m & (np.asarray(alpha_of(client, flat_data).resize((N, N)), dtype=np.uint8) > 127)
    I = (np.asarray(white, dtype=np.float64) / 255.0) ** 2.2
    A = (np.asarray(flat_rgb, dtype=np.float64) / 255.0) ** 2.2
    broad = masked_soft(A, m2, 14)
    broad = np.where((masked_soft(m2.astype(np.float64), m2, 14) > 0.5)[..., None] & m2[..., None], broad, masked_soft(A, m2, 56))
    li = I @ W
    fine = np.where(m, li / np.maximum(masked_soft(li, m, args.fine), 1e-3), 1.0)
    final = np.clip(broad * np.clip(fine, 0.4, 2.0)[..., None], 0.0, 1.0) ** (1.0 / 2.2)
    final[~m] = 1.0
    final_img = Image.fromarray((final * 255).astype(np.uint8))
    final_img.save(os.path.join(args.out, "unlit_final.png"))
    lf = (final ** 2.2) @ W
    med = float(np.median(lf[m]))
    ys, xs2 = np.nonzero(m)
    mid2 = (xs2.min() + xs2.max()) // 2
    lw_ = lum(white)
    R["unlit"]["final_on_the_cut_out"] = {
        "left_half_over_right_half_brightness": round(float(lf[:, :mid2][m[:, :mid2]].mean() / max(float(lf[:, mid2:][m[:, mid2:]].mean()), 1e-3)), 2),
        "share_darker_than_half_its_usual_brightness": round(float((lf[m] < 0.5 * med).mean()), 3),
        "share_darker_than_three_quarters": round(float((lf[m] < 0.75 * med).mean()), 3),
        "before_this_step_share_darker_than_three_quarters": round(float((lw_[m] < 0.75 * float(np.median(lw_[m]))).mean()), 3)}
    final_cut = final_img.copy()
    final_cut.putalpha(cut.split()[-1])
    cut_path = os.path.join(args.out, "cut_unlit_final.png")
    final_cut.save(cut_path)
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

    client.upload_image("dreamer_splat_in.png", png(final_cut))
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
