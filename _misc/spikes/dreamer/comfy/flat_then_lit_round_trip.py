"""Dreamer spike: two dreams of one picture.  Flat first (for the 3D), lit second (the finished look).

Throwaway (not shipped).  From the maintainer: a splat should carry no key light, yet the artist wants a
finished, lit picture.  So the dream is made twice:

1. **Flat dream**: soft, even light, no key.  The splat is made from this one.
2. **Lit dream**: the same picture with light.  Made three ways, to see which keeps the drawing:
   - *from the scene*: an edit of the flat dream, told to light it the way the grey blockout render is lit
     (that render was lit by the scene's own sun, so the true lamp is known and the reading can be checked);
   - *free*: an edit of the flat dream with a light the prompt invents (low warm evening sun);
   - *same seed*: not an edit: the blockout dreamed again with the same seed and the lit wording.
3. **The lamps, from each pair**: lit / flat is the light and nothing else.  Fitted on the estimated normals
   as before: where the lamp stands, its colour, the colour of the shade, how deep the shade is.

    python flat_then_lit_round_trip.py --url http://127.0.0.1:8199 --blockout blockout.png --out <dir> --comfy-output <dir>
        --scene-sun -5,-5,7.5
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
from bust_delight_round_trip import masked_soft                  # noqa: E402
from comfy_client import ComfyClient                              # noqa: E402
from delight_relight_round_trip import normals_of                # noqa: E402
from object_mask_round_trip import build as klein                # noqa: E402
from props_per_view_round_trip import alpha_of                   # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from segment_and_splat_round_trip import cut_out                 # noqa: E402
from triposplat_round_trip import build as splat_job             # noqa: E402

N = 1024
W = np.array([0.2126, 0.7152, 0.0722])
WHAT = ("a classical white marble bust of a bearded old man, head and shoulders on a round marble plinth, painted in gouache with bold, visible "
        "brush strokes and soft grey veins in the marble")
KEEP = ("The bust stays exactly where the grey model is and exactly its size: do not make it larger, do not move it, do not add steps to the plinth. "
        "Plain flat pale grey background, nothing else in the picture.")
FLAT = ("The picture is a plain grey model of a bust on a round plinth. Paint it as " + WHAT + ". The light is soft and even, as under a bright "
        "overcast sky: it comes from every side at once. No cast shadows, no dark side, no bright side, no highlights; only the gentle soft shading "
        "that lives in creases and under overhangs. " + KEEP)
SAME_SEED = ("The picture is a plain grey model of a bust on a round plinth. Paint it as " + WHAT + ". It is lit by a strong sun from the left, "
             "with a dark shadow side on the right and a cast shadow on the ground. " + KEEP)
FROM_SCENE = ("Repaint the first picture with new lighting and change nothing else. Light it exactly the way the grey model in the second picture "
              "is lit: the light comes from the same side, the same side is in shade, and it casts the same shadow on the ground. Keep every shape, "
              "outline, vein, brush stroke and detail of the first picture exactly where it is and exactly the same size. Same pale grey background.")
FREE = ("Repaint this picture with new lighting and change nothing else. A low, warm, golden evening sun shines from the right; the left side is in "
        "cool blue shade; a long shadow falls to the left on the ground. Keep every shape, outline, vein, brush stroke and detail exactly where it "
        "is and exactly the same size. Same background.")


def lum(img):
    return ((np.asarray(img.convert("RGB"), dtype=np.float64) / 255.0) ** 2.2) @ W


def read_light(lit, flat, mask, nrm, axes, in_front=False):
    """One lamp from a pair: lit over flat, on the normals."""
    S = nrm.shape[0]
    sm = lambda im: im.convert("RGB").resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(1.5))
    L, F = (np.asarray(sm(lit), dtype=np.float64) / 255.0) ** 2.2, (np.asarray(sm(flat), dtype=np.float64) / 255.0) ** 2.2
    li, lf = L @ W, F @ W
    ok = mask & (lf > 0.03) & (li > 0.004)
    y = li[ok] / lf[ok]
    y = np.clip(y / max(float(np.median(y)), 1e-4), 0.0, 3.0)
    M = np.concatenate([np.ones((y.size, 1)), nrm[ok]], axis=1)
    coef, *_ = np.linalg.lstsq(M, y, rcond=None)
    v = coef[1:]
    fit = M @ coef
    lc = v / max(float(np.linalg.norm(v)), 1e-9)
    if in_front:                                                  # a picture says left/right and up/down well, towards/away badly: take the lamp to stand in front
        lc = np.array([lc[0], lc[1], max(float(lc[2]), 0.6 * float(np.hypot(lc[0], lc[1])))])
        lc /= np.linalg.norm(lc)
    right, up, fwd = axes
    lw = lc[0] * right + lc[1] * up + lc[2] * (-fwd)
    ratio = L[ok] / np.maximum(F[ok], 0.02)
    order = np.argsort(fit)
    q = max(len(order) // 4, 1)
    shade, lit_c = np.median(ratio[order[:q]], axis=0), np.median(ratio[order[-q:]], axis=0)
    direct = np.maximum(lit_c - shade, 1e-3)
    pic = np.zeros((S, S))
    pic[ok] = np.clip(y / 2.0, 0.0, 1.0)
    return {"share_of_light_explained_by_one_lamp": round(1.0 - float(((y - fit) ** 2).sum() / max(float(((y - y.mean()) ** 2).sum()), 1e-9)), 3),
            "towards_light_in_scene_axes": [round(float(x), 3) for x in lw],
            "height_above_horizon_degrees": round(math.degrees(math.asin(max(-1.0, min(1.0, float(lw[2]))))), 1),
            "seen_from_the_camera": ("from the right" if lc[0] > 0.15 else "from the left" if lc[0] < -0.15 else "from straight on") +
                                    (", from above" if lc[1] > 0.15 else ", from below" if lc[1] < -0.15 else "") +
                                    (", front-lit" if lc[2] > 0.3 else ", back-lit" if lc[2] < -0.3 else ", from the side"),
            "colour_of_the_lamp": [round(float(x), 3) for x in direct / direct.max()],
            "colour_of_the_shade": [round(float(x), 3) for x in shade / max(float(shade.max()), 1e-3)],
            "shade_over_lit_side": round(float(shade @ W) / max(float(lit_c @ W), 1e-3), 2)}, pic


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--blockout", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--camera", default="3.899,-6.593,3.0")
    ap.add_argument("--target", default="0,0,1.55")
    ap.add_argument("--lens", type=float, default=50.0)
    ap.add_argument("--scene-sun", default="-5,-5,7.5", help="towards the scene's own sun: the lamp the blockout render was lit by")
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    R = {"seconds": {}, "pairs": {}}
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    block = Image.open(args.blockout).convert("RGB").resize((N, N), Image.LANCZOS)

    def dream(tag, refs, prompt, seed):
        t0 = time.perf_counter()
        names = ["dreamer_pair_%d.png" % i for i in range(len(refs))]
        data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, seed, names, N, N, prompt), {n: png(r) for n, r in zip(names, refs)})
        im = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
        im.save(os.path.join(args.out, tag + ".png"))
        R["seconds"][tag] = round(time.perf_counter() - t0, 1)
        return im, data

    flat, flat_png = dream("flat", [block], FLAT, args.seed)
    lits = {"from_scene": dream("lit_from_scene", [flat, block], FROM_SCENE, args.seed + 1)[0],
            "free": dream("lit_free", [flat], FREE, args.seed + 2)[0],
            "same_seed": dream("lit_same_seed", [block], SAME_SEED, args.seed)[0]}

    subject = np.asarray(alpha_of(client, flat_png).resize((N, N))) > 127
    bmask = np.asarray(alpha_of(client, png(block)).resize((N, N))) > 127
    R["flat_dream_and_blockout_outlines_overlap"] = round(float((subject & bmask).sum()) / max(float((subject | bmask).sum()), 1.0), 3)
    R["flat_dream_size_over_blockout_size"] = round(float(subject.sum()) / max(float(bmask.sum()), 1.0), 2)
    xs = np.nonzero(subject.any(axis=0))[0]
    mid = (xs.min() + xs.max()) // 2
    lf = lum(flat)
    R["flat_dream_left_half_over_right_half_brightness"] = round(float(lf[:, :mid][subject[:, :mid]].mean() / max(float(lf[:, mid:][subject[:, mid:]].mean()), 1e-3)), 2)
    cut, box = cut_out(flat, subject)
    cut = cut.resize((N, N), Image.LANCZOS)
    cut_path = os.path.join(args.out, "cut_flat.png")
    cut.save(cut_path)
    white = Image.new("RGB", (N, N), (255, 255, 255))
    white.paste(cut, (0, 0), cut)
    x0, y0, x1, y1 = box
    fov = math.degrees(2.0 * math.atan(math.tan(math.atan(18.0 / args.lens)) * max(x1 - x0, y1 - y0) * 1.25 / 1024.0))

    # normals of the flat dream, in the dream's own frame (the cut-out is a crop of it; put them back where they came from)
    S = 512
    sq = int(max(x1 - x0, y1 - y0) * 1.25)
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    ncrop = normals_of(client, png(white), fov).resize((sq, sq), Image.LANCZOS)
    nfull = Image.new("RGB", (N, N), (128, 128, 255))
    nfull.paste(ncrop, (cx - sq // 2, cy - sq // 2))
    nrm = np.asarray(nfull.resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(2)), dtype=np.float64) / 127.5 - 1.0
    nrm /= np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-6)
    ms = np.asarray(Image.fromarray((subject * 255).astype(np.uint8)).resize((S, S)).filter(ImageFilter.MinFilter(9)), dtype=np.uint8) > 127
    cam = np.array([float(x) for x in args.camera.split(",")])
    tgt = np.array([float(x) for x in args.target.split(",")])
    fwd = (tgt - cam) / np.linalg.norm(tgt - cam)
    right = np.cross(fwd, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    axes = (right, np.cross(right, fwd), fwd)
    true = np.array([float(x) for x in args.scene_sun.split(",")])
    true /= np.linalg.norm(true)
    fine_flat = np.where(subject, lf / np.maximum(masked_soft(lf, subject, 10), 1e-3), 1.0)
    shades = []
    for tag, lit in lits.items():
        la = np.asarray(alpha_of(client, png(lit)).resize((N, N))) > 127
        ll = lum(lit)
        fine = np.where(subject, ll / np.maximum(masked_soft(ll, subject, 10), 1e-3), 1.0)
        a, b = np.log(np.clip(fine_flat[subject], 0.3, 3.0)), np.log(np.clip(fine[subject], 0.3, 3.0))
        rec = {"outline_kept": round(float((subject & la).sum()) / max(float((subject | la).sum()), 1.0), 3),
               "fine_drawing_kept": round(float(np.corrcoef(a, b)[0, 1]), 3)}
        light, pic = read_light(lit, flat, ms, nrm, axes)
        rec["lamp"] = light
        if tag == "from_scene":
            got = np.array(light["towards_light_in_scene_axes"])
            rec["lamp"]["degrees_off_the_scenes_own_sun"] = round(math.degrees(math.acos(max(-1.0, min(1.0, float(got @ true))))), 1)
        R["pairs"][tag] = rec
        shades.append(Image.fromarray((pic * 255).astype(np.uint8)).convert("RGB"))
    top = [block, flat, lits["from_scene"], lits["free"], lits["same_seed"]]
    bottom = [Image.new("RGB", (S, S), (255, 255, 255)), Image.fromarray(((nrm * 0.5 + 0.5) * 255).astype(np.uint8))] + shades
    sheet = Image.new("RGB", (S * 5 + 16, S * 2 + 4), (255, 255, 255))
    for i, im in enumerate(top + bottom):
        sheet.paste(im.resize((S, S), Image.LANCZOS), ((i % 5) * (S + 4), (i // 5) * (S + 4)))
    sheet.save(os.path.join(args.out, "flat_then_lit_sheet.jpg"), quality=90)
    with open(os.path.join(args.out, "flat_then_lit_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)

    client.upload_image("dreamer_splat_in.png", png(cut))
    pat = os.path.join(args.comfy_output, "**", "*.ply")
    before = set(glob.glob(pat, recursive=True))
    t0 = time.perf_counter()
    client.wait(client.submit(splat_job("scene", args.gaussians, "bust_flat_dream", 4)), poll=0.25, timeout=900)
    R["seconds"]["splat"] = round(time.perf_counter() - t0, 1)
    new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
    items = []
    if new:
        ply = os.path.join(args.out, "splat_flat.ply")
        shutil.copy2(new[-1], ply)
        items.append({"name": "bust", "ply": ply, "cut": cut_path, "box": [int(v) for v in box], "picture": os.path.join(args.out, "flat.png"), "rest_on": "floor"})
    json.dump(items, open(os.path.join(args.out, "pair_items.json"), "w", encoding="utf-8"), indent=1)
    with open(os.path.join(args.out, "flat_then_lit_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)
    print("PAIR DONE", flush=True)


if __name__ == "__main__":
    main()
