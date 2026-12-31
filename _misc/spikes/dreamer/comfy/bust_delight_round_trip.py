"""Dreamer spike: a second subject from scratch.  Blockout -> dream in gouache -> delight -> splats.

Throwaway (not shipped).  Everything about delighting so far was learned on one gnome.  This runs the
same steps on a new thing with one material and strong painted light: a marble bust in gouache.

1. **Dream**: the image model paints the grey blockout (rendered through the dream camera) as a marble
   bust in gouache with visible brush strokes and a strong light from one side.
2. **Cut out** the bust.
3. **Delight**, the way the gnome pointed to: one picture built from two.
   - *Broad colour* from a flat repaint ("even colour only"), smoothed.
   - *Fine drawing* from the dream: each pixel's brightness against its own surroundings (brush strokes,
     veins, small creases).  Broad light and shadow are larger than "surroundings" and drop out.
   - delit = broad colour x fine drawing.
4. **The light that was painted**, read as before (dream / flat on the estimated normals).
5. **Splats** of three pictures: as dreamed, flat repaint, delit.

    python bust_delight_round_trip.py --url http://127.0.0.1:8199 --blockout blockout.png --out <dir> --comfy-output <dir>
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
from delight_relight_round_trip import normals_of, soft, spread_within_colours   # noqa: E402
from object_mask_round_trip import build as klein                # noqa: E402
from props_per_view_round_trip import alpha_of                   # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from segment_and_splat_round_trip import cut_out                 # noqa: E402
from triposplat_round_trip import build as splat_job             # noqa: E402

N = 1024
DREAM = ("The picture is a plain grey model of a bust on a round plinth. Paint it as a classical white marble bust of a bearded old man, head and "
         "shoulders on a round marble plinth, painted in gouache with bold, visible brush strokes and soft grey veins in the marble. It is lit by a "
         "strong warm light from the upper left, with deep cool shadows on its right side and under the chin. Keep the shape, the size, the turn of "
         "the head and the framing of the grey model exactly. Plain flat pale grey background, nothing else in the picture.")
FLAT = ("Repaint this exact picture of a painted marble bust with all lighting removed. Every surface gets its own flat, even colour and nothing "
        "else: no shadows, no shading, no dark sides, no highlights, no darkening under the chin or in folds, as if lit evenly from every side at "
        "once. Keep every shape, every outline and every detail exactly where it is and exactly the same size. Plain pure white background.")
W = np.array([0.2126, 0.7152, 0.0722])


def masked_soft(a, m, r):
    """A soft blur that only looks at pixels inside ``m``."""
    den = soft(m.astype(np.float64), r)
    if a.ndim == 2:
        return np.where(den > 0.03, soft(a * m, r) / np.maximum(den, 1e-3), 0.0)
    return np.stack([np.where(den > 0.03, soft(a[..., i] * m, r) / np.maximum(den, 1e-3), 0.0) for i in range(a.shape[2])], axis=2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--blockout", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--camera", default="3.899,-6.593,3.0")
    ap.add_argument("--target", default="0,0,1.55")
    ap.add_argument("--lens", type=float, default=50.0)
    ap.add_argument("--surroundings", type=int, default=14, help="pixels: light broader than this is taken off, drawing finer than this is kept")
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    R = {}

    block = Image.open(args.blockout).convert("RGB").resize((N, N), Image.LANCZOS)
    buf = io.BytesIO()
    block.save(buf, format="PNG")
    t0 = time.perf_counter()
    data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed, ["dreamer_bust_blockout.png"], N, N, DREAM), {"dreamer_bust_blockout.png": buf.getvalue()})
    dream = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
    dream_path = os.path.join(args.out, "dream.png")
    dream.save(dream_path)
    R["dream_seconds"] = round(time.perf_counter() - t0, 1)
    subject = np.asarray(alpha_of(client, data).resize((N, N))) > 127
    R["subject_fills_share_of_the_dream"] = round(float(subject.mean()), 3)
    bm = np.abs(np.asarray(block, dtype=float) - np.asarray(block, dtype=float)[4, 4]).max(axis=2) > 18.0     # the blockout against its own background
    R["dream_and_blockout_outlines_overlap"] = round(float((subject & bm).sum()) / max(float((subject | bm).sum()), 1.0), 3)
    cut, box = cut_out(dream, subject)
    cut = cut.resize((N, N), Image.LANCZOS)
    cut.save(os.path.join(args.out, "cut_as_dreamed.png"))
    R["box"] = [int(v) for v in box]
    white = Image.new("RGB", (N, N), (255, 255, 255))
    white.paste(cut, (0, 0), cut)
    buf = io.BytesIO()
    white.save(buf, format="PNG")

    t0 = time.perf_counter()
    data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed + 1, ["dreamer_delight_in.png"], N, N, FLAT), {"dreamer_delight_in.png": buf.getvalue()})
    flat = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
    flat_alpha = alpha_of(client, data).resize((N, N))
    R["flat_repaint_seconds"] = round(time.perf_counter() - t0, 1)
    flat_cut = flat.copy()
    flat_cut.putalpha(flat_alpha)
    flat_cut.save(os.path.join(args.out, "cut_flat.png"))

    m = np.asarray(cut.split()[-1], dtype=np.uint8) > 127
    m2 = m & (np.asarray(flat_alpha, dtype=np.uint8) > 127)
    R["outline_kept_by_the_flat_repaint"] = round(float(m2.sum()) / max(float((m | (np.asarray(flat_alpha, dtype=np.uint8) > 127)).sum()), 1.0), 3)
    I = (np.asarray(white, dtype=np.float64) / 255.0) ** 2.2
    A = (np.asarray(flat, dtype=np.float64) / 255.0) ** 2.2
    r = args.surroundings
    broad = masked_soft(A, m2, r)                                 # what colour the thing is, broadly
    broad = np.where((soft(m2.astype(np.float64), r) > 0.03)[..., None], broad, masked_soft(A, m2, r * 4))
    li = I @ W
    fine = np.where(m, li / np.maximum(masked_soft(li, m, r), 1e-3), 1.0)      # the drawing: each pixel against its own surroundings
    delit = np.clip(broad * np.clip(fine, 0.35, 2.2)[..., None], 0.0, 1.0) ** (1.0 / 2.2)
    delit[~m] = 1.0
    delit_img = Image.fromarray((delit * 255).astype(np.uint8))
    delit_img.putalpha(cut.split()[-1])
    delit_img.save(os.path.join(args.out, "cut_delit.png"))

    S = 512
    small = lambda im: np.asarray(im.convert("RGB").resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float64) / 255.0
    ms = np.asarray(cut.split()[-1].resize((S, S)).filter(ImageFilter.MinFilter(9)), dtype=np.uint8) > 127
    Is, As, Ds = small(white), small(flat), small(delit_img)
    R["brightness_spread"] = {"as_dreamed": round(spread_within_colours(Is, ms), 3), "flat_repaint": round(spread_within_colours(As, ms), 3),
                              "delit": round(spread_within_colours(Ds, ms), 3)}
    halves = {}
    xs = np.nonzero(ms.any(axis=0))[0]
    mid = (xs.min() + xs.max()) // 2
    for tag, pic in (("as_dreamed", Is), ("flat_repaint", As), ("delit", Ds)):      # the painted light came from the left: left half against right half
        l = (pic ** 2.2) @ W
        halves[tag] = round(float(l[:, :mid][ms[:, :mid]].mean() / max(float(l[:, mid:][ms[:, mid:]].mean()), 1e-3)), 2)
    R["left_half_over_right_half_brightness"] = halves
    fd = {}
    for tag, pic in (("as_dreamed", white), ("flat_repaint", flat), ("delit", delit_img.convert("RGB"))):
        g = np.asarray(pic.convert("L"), dtype=np.float64)
        fd[tag] = round(float(np.abs(g - np.asarray(pic.convert("L").filter(ImageFilter.GaussianBlur(3)), dtype=np.float64))[m].mean()), 2)
    R["fine_drawing"] = fd

    # the light that was painted
    x0, y0, x1, y1 = box
    fov = math.degrees(2.0 * math.atan(math.tan(math.atan(18.0 / args.lens)) * max(x1 - x0, y1 - y0) * 1.25 / 1024.0))
    nimg = normals_of(client, buf.getvalue(), fov)
    nrm = np.asarray(nimg.resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(2)), dtype=np.float64) / 127.5 - 1.0
    nrm /= np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-6)
    li_s, la_s = (Is ** 2.2) @ W, (As ** 2.2) @ W
    ok = ms & (la_s > 0.03) & (li_s > 0.004)
    shading = np.zeros((S, S))
    shading[ok] = li_s[ok] / la_s[ok]
    y = np.clip(shading[ok] / max(float(np.median(shading[ok])), 1e-4), 0.0, 3.0)
    M = np.concatenate([np.ones((y.size, 1)), nrm[ok]], axis=1)
    coef, *_ = np.linalg.lstsq(M, y, rcond=None)
    v = coef[1:]
    fit = M @ coef
    light_cam = v / max(float(np.linalg.norm(v)), 1e-9)
    cam = np.array([float(x) for x in args.camera.split(",")])
    tgt = np.array([float(x) for x in args.target.split(",")])
    fwd = (tgt - cam) / np.linalg.norm(tgt - cam)
    right = np.cross(fwd, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    lw = light_cam[0] * right + light_cam[1] * up + light_cam[2] * (-fwd)
    R["light"] = {"share_of_shading_explained_by_one_lamp": round(1.0 - float(((y - fit) ** 2).sum() / max(float(((y - y.mean()) ** 2).sum()), 1e-9)), 3),
                  "towards_light_in_scene_axes": [round(float(x), 3) for x in lw],
                  "seen_from_the_camera": ("from the right" if light_cam[0] > 0.15 else "from the left" if light_cam[0] < -0.15 else "from straight on") +
                                          (", from above" if light_cam[1] > 0.15 else ", from below" if light_cam[1] < -0.15 else ""),
                  "asked_for": "from the upper left"}
    show = np.zeros((S, S))
    show[ok] = np.clip(y / 2.0, 0.0, 1.0)
    panels = [block, dream, white, flat, delit_img.convert("RGB"), Image.fromarray((show * 255).astype(np.uint8)).convert("RGB")]
    sheet = Image.new("RGB", (S * 3 + 8, S * 2 + 4), (255, 255, 255))
    for i, im in enumerate(panels):
        sheet.paste(im.resize((S, S), Image.LANCZOS), ((i % 3) * (S + 4), (i // 3) * (S + 4)))
    sheet.save(os.path.join(args.out, "bust_sheet.jpg"), quality=90)
    with open(os.path.join(args.out, "bust_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)

    items = []
    for tag, pic in (("as_dreamed", cut), ("flat", flat_cut), ("delit", delit_img)):
        buf = io.BytesIO()
        pic.save(buf, format="PNG")
        client.upload_image("dreamer_splat_in.png", buf.getvalue())
        pat = os.path.join(args.comfy_output, "**", "*.ply")
        before = set(glob.glob(pat, recursive=True))
        t0 = time.perf_counter()
        client.wait(client.submit(splat_job("scene", args.gaussians, "bust_" + tag, 4)), poll=0.25, timeout=900)
        R["splat_seconds_" + tag] = round(time.perf_counter() - t0, 1)
        new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
        if new:
            ply = os.path.join(args.out, "splat_%s.ply" % tag)
            shutil.copy2(new[-1], ply)
            items.append({"name": "bust_" + tag, "ply": ply, "cut": os.path.join(args.out, "cut_%s.png" % tag), "box": [int(x) for x in box], "picture": dream_path, "rest_on": "floor"})
    with open(os.path.join(args.out, "bust_items.json"), "w", encoding="utf-8") as fh:
        json.dump(items, fh, indent=1)
    with open(os.path.join(args.out, "bust_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)
    print("BUST DONE", flush=True)


if __name__ == "__main__":
    main()
