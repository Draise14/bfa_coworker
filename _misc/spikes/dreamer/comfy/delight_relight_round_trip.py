"""Dreamer spike: take the painted light off a thing, find out what that light was, make a splat that can be lit again.

Throwaway (not shipped).  A dream has its light and shadows painted in, and a splat made from it carries
them wherever it goes.  Three steps, one cut-out in:

1. **Delight**: the image model repaints the cut-out with flat, even colour only (what the surface is,
   not how it was lit).
2. **What the light was**: with the flat colour known, the light is what is left:  shading = dream / flat.
   Over the thing's pixels, shading = ambient + normal . light, a straight-line fit (normals from the
   geometry estimator).  That gives one lamp: where it stands, how strong against the ambient, and its
   colour (the dream's colour over the flat colour, on the lit side and on the shaded side).
   The first try at this (``sun_from_dream.py``) had no flat colour and explained 6 % of the brightness.
3. **Splat** of the delit picture: a thing with no light of its own, to be lit by the scene's lamps.
4. **A second way to delight, by division.**  The repaint flattens more than the light: it also simplifies the
   painting (the face, the cracks, the brushwork).  So the repaint is used only to *measure* the light: the
   shading (dream / flat) is smoothed, and the dream itself is divided by it.  Broad light and shadow go, the
   dream's own detail stays.  That picture gets its own splat.
5. **A third way: take off only the lamp.**  The fitted lamp (ambient + lamp on the estimated normals) is exactly
   the part of the light a scene lamp can put back.  The dream is divided by that alone.  Everything a lamp
   cannot give (brushwork, cracks, the dark in folds) stays in the colour; and nothing depends on the repaint's
   colours pixel by pixel, which is what muddied the division.  ``--lamp-strength`` below 1 takes off less.

    python delight_relight_round_trip.py --url http://127.0.0.1:8199 --cut cut_gnome.png --what "a garden gnome" --box 354,121,659,700
        --camera 3.899,-6.593,3.0 --target 0,0,1.55 --out <dir> --comfy-output <dir>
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
from object_mask_round_trip import build as klein                # noqa: E402
from props_per_view_round_trip import alpha_of                   # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from triposplat_round_trip import build as splat_job             # noqa: E402

N = 1024
DELIGHT = ("Repaint this exact picture of %s with all lighting removed. Every surface gets its own flat, even colour and nothing else: no shadows, "
           "no shading, no dark sides, no highlights, no shine, no rim light, no darkening in folds or under edges, as if lit evenly from every side "
           "at once. Keep every shape, every outline, every patch of colour and every detail exactly where it is and exactly the same size. "
           "Same hand-painted style with dark outlines. Plain pure white background.")


def normals_of(client, png, fov):
    client.upload_image("dreamer_delight_normals_in.png", png)
    wf = {"a": {"class_type": "LoadImage", "inputs": {"image": "dreamer_delight_normals_in.png"}},
          "moge": {"class_type": "LoadMoGeModel", "inputs": {"model_name": "moge_2_vitl_normal_fp16.safetensors"}},
          "g": {"class_type": "MoGeInference", "inputs": {"moge_model": ["moge", 0], "image": ["a", 0], "resolution_level": 9, "fov_x_degrees": fov,
                                                          "batch_size": 4, "force_projection": True, "apply_mask": True, "refine_steps": 3}},
          "r": {"class_type": "MoGeRender", "inputs": {"moge_geometry": ["g", 0], "output": "normal_opengl"}},
          "s": {"class_type": "SaveImage", "inputs": {"images": ["r", 0], "filename_prefix": "ddelight_normal"}}}
    refs = client.wait(client.submit(wf), poll=0.25, timeout=600)
    ref = [r for r in refs if r.get("filename", "").startswith("ddelight_normal_")][-1]
    return Image.open(io.BytesIO(client.fetch_image(ref))).convert("RGB")


def soft(a, r=9):
    """A soft blur of a plain array (three box blurs, each 2r+1 wide: close to a Gaussian of about r pixels)."""
    a = np.asarray(a, dtype=np.float64)
    for _ in range(3):
        for ax in (0, 1):
            pad = [(0, 0), (0, 0)]
            pad[ax] = (r + 1, r)
            c = np.cumsum(np.pad(a, pad, mode="edge"), axis=ax)
            n = a.shape[ax]
            hi = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=ax)
            lo = np.take(c, np.arange(0, n), axis=ax)
            a = (hi - lo) / (2 * r + 1)
    return a


def spread_within_colours(rgb, mask):
    """How much brightness varies among pixels of the same colour: what lighting adds to a flat-coloured thing."""
    lum = (rgb ** 2.2) @ np.array([0.2126, 0.7152, 0.0722])
    mx, mn = rgb.max(axis=2), rgb.min(axis=2)
    sat = (mx - mn) / np.maximum(mx, 1e-6)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    d = np.maximum(mx - mn, 1e-6)
    hue = np.where(mx == r, ((g - b) / d) % 6.0, np.where(mx == g, (b - r) / d + 2.0, (r - g) / d + 4.0)) / 6.0
    bins = np.minimum((hue * 12).astype(int), 11) * 3 + np.minimum((sat * 3).astype(int), 2)
    tot, cnt = 0.0, 0
    for k in np.unique(bins[mask]):
        sel = mask & (bins == k)
        if sel.sum() < 300:
            continue
        tot += float(np.std(np.log(np.maximum(lum[sel], 1e-3)))) * int(sel.sum())
        cnt += int(sel.sum())
    return tot / max(cnt, 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--cut", required=True)
    ap.add_argument("--what", default="a figure")
    ap.add_argument("--box", required=True, help="the thing's box in the dream, x0,y0,x1,y1 (as the cut-out step gave it)")
    ap.add_argument("--camera", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--lens", type=float, default=50.0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--lamp-strength", type=float, default=1.0)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    R = {}
    cut = Image.open(args.cut).convert("RGBA").resize((N, N), Image.LANCZOS)
    white = Image.new("RGB", (N, N), (255, 255, 255))
    white.paste(cut, (0, 0), cut)
    buf = io.BytesIO()
    white.save(buf, format="PNG")

    t0 = time.perf_counter()
    data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed, ["dreamer_delight_in.png"], N, N, DELIGHT % args.what), {"dreamer_delight_in.png": buf.getvalue()})
    flat = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
    alpha = alpha_of(client, data).resize((N, N))
    R["delight_seconds"] = round(time.perf_counter() - t0, 1)
    delit = flat.copy()
    delit.putalpha(alpha)
    delit_path = os.path.join(args.out, "delit.png")
    delit.save(delit_path)

    x0, y0, x1, y1 = [int(v) for v in args.box.split(",")]
    side = max(x1 - x0, y1 - y0) * 1.25                           # the cut-out is this many of the dream's 1024 pixels wide
    fov = math.degrees(2.0 * math.atan(math.tan(math.atan(18.0 / args.lens)) * side / 1024.0))
    nimg = normals_of(client, buf.getvalue(), fov)

    S = 512
    I = np.asarray(white.resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float64) / 255.0
    A = np.asarray(flat.resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float64) / 255.0
    m0 = np.asarray(cut.split()[-1].resize((S, S)).filter(ImageFilter.MinFilter(9)), dtype=np.uint8) > 127
    m1 = np.asarray(alpha.resize((S, S)).filter(ImageFilter.MinFilter(9)), dtype=np.uint8) > 127
    mask = m0 & m1
    R["outline_kept_by_the_delight"] = round(float((m0 & m1).sum()) / max(float((m0 | m1).sum()), 1.0), 3)
    R["brightness_spread_within_colours_before"] = round(spread_within_colours(I, mask), 3)
    R["brightness_spread_within_colours_after"] = round(spread_within_colours(A, mask), 3)
    nrm = np.asarray(nimg.resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(2)), dtype=np.float64) / 127.5 - 1.0
    nrm /= np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-6)      # x right, y up, z towards the camera
    Il, Al = I ** 2.2, A ** 2.2
    w = np.array([0.2126, 0.7152, 0.0722])
    li, la = Il @ w, Al @ w
    ok = mask & (la > 0.03) & (li > 0.004)                         # outlines and near-black give no usable ratio
    shading = np.zeros((S, S))
    shading[ok] = li[ok] / la[ok]
    y = np.clip(shading[ok] / max(float(np.median(shading[ok])), 1e-4), 0.0, 3.0)
    M = np.concatenate([np.ones((y.size, 1)), nrm[ok]], axis=1)
    coef, *_ = np.linalg.lstsq(M, y, rcond=None)
    ambient, v = float(coef[0]), coef[1:]
    fit = M @ coef
    r2 = 1.0 - float(((y - fit) ** 2).sum() / max(float(((y - y.mean()) ** 2).sum()), 1e-9))
    light_cam = v / max(float(np.linalg.norm(v)), 1e-9)
    cam = np.array([float(x) for x in args.camera.split(",")])
    tgt = np.array([float(x) for x in args.target.split(",")])
    fwd = (tgt - cam) / np.linalg.norm(tgt - cam)
    right = np.cross(fwd, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    light_world = light_cam[0] * right + light_cam[1] * up + light_cam[2] * (-fwd)
    ratio = np.zeros((S, S, 3))
    ratio[ok] = Il[ok] / np.maximum(Al[ok], 0.02)
    order = np.argsort(fit)
    px = np.argwhere(ok)
    lo, hi = px[order[: len(order) // 4]], px[order[-(len(order) // 4):]]
    shade_col, lit_col = np.median(ratio[lo[:, 0], lo[:, 1]], axis=0), np.median(ratio[hi[:, 0], hi[:, 1]], axis=0)
    direct = np.maximum(lit_col - shade_col, 1e-3)
    R["light"] = {"pixels_used": int(ok.sum()), "ambient": round(ambient, 3), "direct_strength": round(float(np.linalg.norm(v)), 3),
                  "share_of_shading_explained_by_one_lamp": round(r2, 3),
                  "towards_light_in_scene_axes": [round(float(x), 3) for x in light_world],
                  "height_above_horizon_degrees": round(math.degrees(math.asin(max(-1.0, min(1.0, float(light_world[2]))))), 1),
                  "seen_from_the_camera": ("from the right" if light_cam[0] > 0.15 else "from the left" if light_cam[0] < -0.15 else "from straight on") +
                                          (", from above" if light_cam[1] > 0.15 else ", from below" if light_cam[1] < -0.15 else "") +
                                          (", front-lit" if light_cam[2] > 0.3 else ", back-lit" if light_cam[2] < -0.3 else ", from the side"),
                  "colour_of_the_lamp": [round(float(x), 3) for x in direct / direct.max()],
                  "colour_of_the_shade": [round(float(x), 3) for x in shade_col / max(float(shade_col.max()), 1e-3)],
                  "lit_side_over_shaded_side": round(float(lit_col @ w) / max(float(shade_col @ w), 1e-3), 2)}
    show = np.zeros((S, S))
    show[ok] = np.clip(shading[ok] / max(float(np.median(shading[ok])), 1e-4), 0.0, 2.0) / 2.0
    fitted = np.zeros((S, S))
    fitted[mask] = np.clip(ambient + nrm[mask] @ v, 0.0, 2.0) / 2.0
    panels = [white.resize((S, S)), flat.resize((S, S)), Image.fromarray((show * 255).astype(np.uint8)).convert("RGB"),
              Image.fromarray(((nrm * 0.5 + 0.5) * 255).astype(np.uint8)), Image.fromarray((fitted * 255).astype(np.uint8)).convert("RGB")]
    sheet = Image.new("RGB", (S * 5 + 16, S), (255, 255, 255))
    for i, im in enumerate(panels):
        sheet.paste(im, (i * (S + 4), 0))
    sheet.save(os.path.join(args.out, "delight_sheet.jpg"), quality=88)
    with open(os.path.join(args.out, "delight_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)

    # the second way: divide the dream by its own smoothed shading (full size)
    If = np.asarray(white, dtype=np.float64) / 255.0
    Af = np.asarray(flat.filter(ImageFilter.GaussianBlur(2)), dtype=np.float64) / 255.0
    mf = np.asarray(cut.split()[-1], dtype=np.uint8) > 127
    lif, laf = (If ** 2.2) @ w, (Af ** 2.2) @ w
    okf = mf & (laf > 0.03) & (lif > 0.004)
    sh = np.where(okf, lif / np.maximum(laf, 1e-3), 0.0)
    num, den = soft(sh), soft(okf.astype(np.float64))
    smooth = np.where(den > 0.05, num / np.maximum(den, 1e-3), 1.0)
    smooth = smooth / max(float(np.median(smooth[okf])), 1e-3)
    divided = np.clip((If ** 2.2) / np.clip(smooth, 0.25, 4.0)[..., None], 0.0, 1.0) ** (1.0 / 2.2)
    divided[~mf] = 1.0
    div = Image.fromarray((divided * 255).astype(np.uint8))
    div.putalpha(cut.split()[-1])
    div.save(os.path.join(args.out, "divided.png"))
    D = np.asarray(div.convert("RGB").resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float64) / 255.0
    R["brightness_spread_within_colours_after_division"] = round(spread_within_colours(D, m0), 3)
    R["fine_detail_kept"] = {}
    for tag, pic in (("dream", white), ("repainted_flat", flat), ("divided", div.convert("RGB"))):   # fine detail: how much the picture differs from a blurred copy of itself
        g = np.asarray(pic.convert("L"), dtype=np.float64)
        gb = np.asarray(pic.convert("L").filter(ImageFilter.GaussianBlur(3)), dtype=np.float64)
        R["fine_detail_kept"][tag] = round(float(np.abs(g - gb)[mf].mean()), 2)
    three = Image.new("RGB", (S * 3 + 8, S), (255, 255, 255))
    for i, im in enumerate((white, flat, div.convert("RGB"))):
        three.paste(im.resize((S, S), Image.LANCZOS), (i * (S + 4), 0))
    three.save(os.path.join(args.out, "delight_three_ways.jpg"), quality=90)

    # the third way: divide by the fitted lamp only.  Refit as ambient + strength * (how far the surface faces the lamp), neither below zero
    facing = np.maximum(nrm[ok] @ light_cam, 0.0)
    M2 = np.stack([np.ones(y.size), facing], axis=1)
    (amb2, dir2), *_ = np.linalg.lstsq(M2, y, rcond=None)
    amb2 = float(max(amb2, 0.05))
    dir2 = float(max(dir2, 0.0))
    fit2 = amb2 + dir2 * facing
    R["light"]["as_ambient_plus_lamp"] = {"ambient": round(amb2, 3), "lamp": round(dir2, 3),
                                           "share_of_shading_explained": round(1.0 - float(((y - fit2) ** 2).sum() / max(float(((y - y.mean()) ** 2).sum()), 1e-9)), 3)}
    nf = np.asarray(nimg.resize((N, N), Image.LANCZOS).filter(ImageFilter.GaussianBlur(3)), dtype=np.float64) / 127.5 - 1.0
    nf /= np.maximum(np.linalg.norm(nf, axis=2, keepdims=True), 1e-6)
    lamp = amb2 + dir2 * np.maximum(nf @ light_cam, 0.0)
    lamp = lamp / max(float(np.median(lamp[mf])), 1e-3)
    taken = np.clip((If ** 2.2) / (np.clip(lamp, 0.3, 3.0) ** args.lamp_strength)[..., None], 0.0, 1.0) ** (1.0 / 2.2)
    taken[~mf] = 1.0
    lr = Image.fromarray((taken * 255).astype(np.uint8))
    lr.putalpha(cut.split()[-1])
    lr.save(os.path.join(args.out, "lamp_removed.png"))
    Lr = np.asarray(lr.convert("RGB").resize((S, S), Image.LANCZOS).filter(ImageFilter.GaussianBlur(1.5)), dtype=np.float64) / 255.0
    R["brightness_spread_within_colours_after_lamp_removed"] = round(spread_within_colours(Lr, m0), 3)
    four = Image.new("RGB", (S * 4 + 12, S), (255, 255, 255))
    for i, im in enumerate((white, div.convert("RGB"), lr.convert("RGB"), Image.fromarray((np.clip(lamp / 2.0, 0, 1) * mf * 255).astype(np.uint8)).convert("RGB"))):
        four.paste(im.resize((S, S), Image.LANCZOS), (i * (S + 4), 0))
    four.save(os.path.join(args.out, "delight_ways.jpg"), quality=90)

    for tag, pic in (("divided", div), ("lamp_removed", lr)):
        buf = io.BytesIO()
        pic.save(buf, format="PNG")
        client.upload_image("dreamer_splat_in.png", buf.getvalue())
        pat = os.path.join(args.comfy_output, "**", "*.ply")
        before = set(glob.glob(pat, recursive=True))
        t0 = time.perf_counter()
        client.wait(client.submit(splat_job("scene", args.gaussians, tag, 4)), poll=0.25, timeout=900)
        R["splat_seconds_" + tag] = round(time.perf_counter() - t0, 1)
        new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
        if new:
            shutil.copy2(new[-1], os.path.join(args.out, "splat_%s.ply" % tag))
    with open(os.path.join(args.out, "delight_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)
    print("DELIGHT DONE", flush=True)
    return
    buf = io.BytesIO()
    delit.save(buf, format="PNG")
    client.upload_image("dreamer_splat_in.png", buf.getvalue())
    pat = os.path.join(args.comfy_output, "**", "*.ply")
    before = set(glob.glob(pat, recursive=True))
    t0 = time.perf_counter()
    client.wait(client.submit(splat_job("scene", args.gaussians, "delit", 4)), poll=0.25, timeout=900)
    R["splat_seconds"] = round(time.perf_counter() - t0, 1)
    new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
    if new:
        shutil.copy2(new[-1], os.path.join(args.out, "splat_delit.ply"))
    with open(os.path.join(args.out, "delight_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)
    print("DELIGHT DONE", flush=True)


if __name__ == "__main__":
    main()
