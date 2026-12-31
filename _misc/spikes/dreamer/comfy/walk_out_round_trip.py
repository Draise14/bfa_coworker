"""Dreamer spike: walk the frustum out.  Expand the dream camera's picture to all sides, one overlapping view at a time.

Throwaway (not shipped).  Asking a 360 model to grow a world out of a small patch did not work: it
painted its own forest around the patch.  Here every new view is dreamed from what is already there:

1. **Widen.**  The dream camera's clean plate (about 40 degrees wide) is laid into the middle of a wider
   view (75 degrees) from the same place, and klein paints the rest.
2. **Turn.**  The camera turns 40 degrees at a time, right and left in turn (0, +40, -40, +80, ...).  A
   camera that only turns sees the same world from the same point, so whatever earlier views already
   show can be laid into the new view exactly, with no depth needed.  klein paints only what is still
   empty.  What was laid in is laid back afterwards, so a view never repaints its neighbours.
3. **Close.**  The last two views (+160 and -160) come from opposite ways round and overlap behind the
   camera.  How well they agree there is the honest test: nothing forces them to.
4. **Stitch.**  All views go into one all-round picture (a band: these cameras do not look straight up
   or down), with the plate itself laid in last as ground truth.

    python walk_out_round_trip.py --url http://127.0.0.1:8199 --plate plate_0.png --out <dir> [--pitch-down 10.72]
"""

import argparse
import io
import json
import math
import os
import sys
import time

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                       # noqa: E402
from object_mask_round_trip import build as klein         # noqa: E402
from round_trip_real import timed_job                      # noqa: E402

N = 1024
K_SRC = 50.0 / 36.0                                        # the dream camera
K_WIDE = 0.5 / math.tan(math.radians(37.5))                # the walk's views: 75 degrees
STEP = 40.0
ORDER = [0.0, 40.0, -40.0, 80.0, -80.0, 120.0, -120.0, 160.0, -160.0]
PROMPT = ("The flat grey area of this picture is missing. Paint it in so that the picture is complete: continue the same misty cartoon forest "
          "outward from what is already painted, with tall mossy trees, the same ground with fallen leaves and tufts of grass, the same pale fog, "
          "the same soft light and the same hand-painted style with dark outlines. Keep everything that is already painted exactly as it is. "
          "No grey may remain. No people, no animals, no statues.")


def axes(yaw_deg, pitch):
    """Camera axes (ahead, right, up) in the walk's own frame: x ahead at yaw 0, y to the right, z up."""
    a = math.radians(yaw_deg)
    h, r, z = np.array([math.cos(a), math.sin(a), 0.0]), np.array([-math.sin(a), math.cos(a), 0.0]), np.array([0.0, 0.0, 1.0])
    return math.cos(pitch) * h - math.sin(pitch) * z, r, math.sin(pitch) * h + math.cos(pitch) * z


def rays(yaw_deg, pitch, k):
    f, r, u = axes(yaw_deg, pitch)
    g = (np.arange(N) + 0.5) / N
    S, T = np.meshgrid(g, g)
    return f[None, None, :] + r[None, None, :] * ((S - 0.5) / k)[..., None] + u[None, None, :] * ((0.5 - T) / k)[..., None]


def look_up(d, view):
    """Where directions ``d`` fall in an existing view.  Returns (colours, inside, how central)."""
    f, r, u = axes(view["yaw"], view["pitch"])
    zf = d @ f
    with np.errstate(divide="ignore", invalid="ignore"):
        s = 0.5 + view["k"] * (d @ r) / zf
        t = 0.5 - view["k"] * (d @ u) / zf
    inside = (zf > 1e-6) & (s >= 0) & (s < 1) & (t >= 0) & (t < 1)
    n = view["rgb"].shape[0]
    xi, yi = np.clip((s * n).astype(int), 0, n - 1), np.clip((t * n).astype(int), 0, n - 1)
    central = np.where(inside, zf / np.maximum(np.linalg.norm(d, axis=-1), 1e-9), -1.0)
    return view["rgb"][yi, xi], inside, central


def lay_in(d, views):
    """Everything the existing views show along directions ``d``; the most central view wins."""
    out = np.full(d.shape[:2] + (3,), 128.0)
    best = np.full(d.shape[:2], -1.0)
    for v in views:
        col, inside, central = look_up(d, v)
        take = inside & (central > best)
        out[take] = col[take]
        best[take] = central[take]
    return out, best > 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--plate", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pitch-down", type=float, default=10.72)
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    pitch = math.radians(args.pitch_down)
    client = ComfyClient(args.url, timeout=600.0)
    src = {"yaw": 0.0, "pitch": pitch, "k": K_SRC, "rgb": np.asarray(Image.open(args.plate).convert("RGB").resize((N, N), Image.LANCZOS), dtype=np.float64)}
    views = []
    R = {"step_degrees": STEP, "view_width_degrees": 75.0, "views": {}, "prompt": PROMPT}
    for yaw in ORDER:
        t0 = time.perf_counter()
        d = rays(yaw, pitch, K_WIDE)
        near = [v for v in views if abs(v["yaw"] - yaw) < 100.0]     # only the way it came: the two ways round must not see each other
        canvas, known = lay_in(d, ([src] if not views else []) + near)
        inner = np.asarray(Image.fromarray((known * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(17)), dtype=np.float64) > 127
        buf = io.BytesIO()
        Image.fromarray(canvas.astype(np.uint8)).save(buf, format="PNG")
        data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed, ["dreamer_walk_in.png"], N, N, PROMPT), {"dreamer_walk_in.png": buf.getvalue()})
        gen = np.asarray(Image.open(io.BytesIO(data)).convert("RGB").resize((N, N)), dtype=np.float64)
        soft = np.asarray(Image.fromarray((known * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(9)).filter(ImageFilter.GaussianBlur(5)), dtype=np.float64)[..., None] / 255.0
        final = gen * (1.0 - soft) + canvas * soft
        tag = ("%+04d" % int(yaw)).replace("+", "p").replace("-", "m")
        Image.fromarray(canvas.astype(np.uint8)).save(os.path.join(args.out, "canvas_%s.jpg" % tag), quality=88)
        Image.fromarray(gen.astype(np.uint8)).save(os.path.join(args.out, "painted_%s.jpg" % tag), quality=88)
        Image.fromarray(final.astype(np.uint8)).save(os.path.join(args.out, "view_%s.png" % tag))
        grey_left = float((np.abs(gen - 128.0).max(axis=2) < 10.0)[~known].mean()) if (~known).any() else 0.0
        R["views"][tag] = {"yaw": yaw, "already_known_share": round(float(known.mean()), 3), "seconds": round(time.perf_counter() - t0, 1),
                           "how_far_klein_moved_what_was_known": round(float(np.abs(gen[inner] - canvas[inner]).mean() / 255.0), 4) if inner.any() else None,
                           "grey_left_in_the_new_part": round(grey_left, 3)}
        views.append({"yaw": yaw, "pitch": pitch, "k": K_WIDE, "rgb": final, "painted": gen})
        with open(os.path.join(args.out, "walk_out_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)

    # closing the ring: +160 and -160 never saw each other
    a, b = views[-2], views[-1]
    d = rays(a["yaw"], pitch, K_WIDE)
    col, inside, _c = look_up(d, b)
    R["closing_the_ring"] = {"overlap_share_of_a_view": round(float(inside.mean()), 3),
                             "difference_where_the_two_ways_round_meet": round(float(np.abs(a["rgb"][inside] - col[inside]).mean() / 255.0), 4)}
    # for scale: the same measure between two neighbours that were built one from the other
    d = rays(views[1]["yaw"], pitch, K_WIDE)
    col, inside, _c = look_up(d, views[0])
    R["closing_the_ring"]["same_measure_between_view_0_and_plus_40"] = round(float(np.abs(views[1]["rgb"][inside] - col[inside]).mean() / 255.0), 4)
    seam = np.concatenate([a["rgb"][:, N // 2:], np.zeros((N, 6, 3)) + 255.0, b["rgb"][:, :N // 2]], axis=1)
    Image.fromarray(seam.astype(np.uint8)).save(os.path.join(args.out, "closing_pair.jpg"), quality=88)

    # one all-round picture
    W, H = 2048, 1024
    psi = ((np.arange(W) + 0.5) / W - 0.5) * 2.0 * math.pi
    el = (0.5 - (np.arange(H) + 0.5) / H) * math.pi
    PSI, EL = np.meshgrid(psi, el)
    d = np.stack([np.cos(EL) * np.cos(PSI), np.cos(EL) * np.sin(PSI), np.sin(EL)], axis=2)
    pano, have = lay_in(d, views)
    top = np.median(np.concatenate([v["rgb"][:24].reshape(-1, 3) for v in views]), axis=0)
    bottom = np.median(np.concatenate([v["rgb"][-24:].reshape(-1, 3) for v in views]), axis=0)
    rows = np.nonzero(have.any(axis=1))[0]
    pano[:rows.min()][:] = top
    pano[rows.max() + 1:][:] = bottom
    pano[~have & (np.arange(H)[:, None] < H // 2)] = top
    pano[~have & (np.arange(H)[:, None] >= H // 2)] = bottom
    col, inside, _c = look_up(d, src)                              # the plate itself, last: ground truth
    pano[inside] = col[inside]
    R["all_round_picture"] = {"size": [W, H], "covered_share": round(float(have.mean()), 3),
                              "covered_from_degrees_below_to_above_horizon": [round(float(-math.degrees(el[rows.max()])), 1), round(float(math.degrees(el[rows.min()])), 1)]}
    Image.fromarray(pano.astype(np.uint8)).save(os.path.join(args.out, "walk_out_360.png"))
    strip = np.concatenate([views[i]["rgb"][::4, ::4] for i in (8, 6, 4, 2, 0, 1, 3, 5, 7)], axis=1)        # left to right as you turn
    Image.fromarray(strip.astype(np.uint8)).save(os.path.join(args.out, "walk_out_views_strip.jpg"), quality=86)
    with open(os.path.join(args.out, "walk_out_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3500], flush=True)
    print("WALK DONE", flush=True)


if __name__ == "__main__":
    main()
