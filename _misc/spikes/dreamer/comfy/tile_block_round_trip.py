"""Dreamer spike: a block of world built as 3D, not as a view.

Throwaway (not shipped).  Everything so far started from the camera: a picture, then a guess at its depth.
This starts from the ground plan.  A block is a 10 metre square of ground at a known place, with a small
plan of what stands on it.  Three steps:

1. **Layout**: the plan is drawn as a grey-box model (slab, posts for trees, lumps for rocks, cones for
   ferns, a beam for a log) seen from above at an angle, by a camera whose place is known.
2. **Dream**: the image model paints that model as a finished miniature in the style of the dream
   (two pictures in: the layout for where things are, the dream for how they look), on white.
3. **Splat**: the miniature goes through the splat generator as one object.

The block is not placed by estimating anything: it was drawn for a place, with a known camera, so the
viewport script fits the splat back through that camera at that place.

    python tile_block_round_trip.py --url http://127.0.0.1:8199 --style dream_0.png --out <dir> --comfy-output <dir> [--toward 0,0]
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
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                              # noqa: E402
from object_mask_round_trip import build as klein                # noqa: E402
from props_per_view_round_trip import alpha_of                   # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from segment_and_splat_round_trip import cut_out                 # noqa: E402
from triposplat_round_trip import build as splat_job             # noqa: E402

N, K, SIDE = 1024, 50.0 / 36.0, 10.0
PROMPT = ("The first picture is a plain grey model of a square piece of forest ground, 10 metres wide, seen from above at an angle, on white. "
          "The second picture shows the style. Paint the grey model as a finished miniature piece of that same forest, in the same hand-painted "
          "cartoon style with dark outlines and the same soft colours: every tall grey post with a ball on top becomes a tall mossy tree with a "
          "leafy crown, every low grey lump becomes a mossy rock, every small grey cone becomes a fern, every lying grey beam becomes a fallen "
          "mossy log, and the flat top becomes forest floor with moss, tufts of grass and fallen leaves. Keep every thing exactly where it is and "
          "the same size, keep the square shape with its straight edges and a thin edge of soil, same camera. Clear and crisp, no mist. "
          "Pure white background, nothing outside the square. No people, no animals, no statues, no gnome.")
# plans: what stands on the block, in metres from its middle (x, y), then size
PLANS = {
    "behind": {"centre": [-5.0, 8.5], "things": [("tree", -3.2, 2.6, 0.45, 9.0), ("tree", 2.8, 3.4, 0.4, 8.5), ("tree", 3.6, -2.2, 0.5, 9.0), ("tree", -1.0, -3.6, 0.35, 7.5),
                                                  ("rock", -3.4, -1.6, 0.7, 0.6), ("rock", 0.6, 1.0, 0.5, 0.4), ("fern", 1.6, -3.2, 0.5, 0.7), ("fern", -2.0, 0.8, 0.5, 0.7),
                                                  ("fern", 3.9, 1.0, 0.45, 0.6)]},
    "right": {"centre": [8.6, 5.1], "things": [("tree", 3.0, 3.0, 0.5, 9.0), ("tree", -3.4, 3.4, 0.4, 8.0), ("log", 0.0, -1.5, 0.4, 5.5), ("rock", 3.2, -3.0, 0.8, 0.7),
                                               ("fern", -3.0, -2.6, 0.55, 0.8), ("fern", -1.2, 1.4, 0.45, 0.6), ("fern", 1.8, 0.8, 0.5, 0.7)]},
}


def camera_for(centre, toward):
    c = np.array([centre[0], centre[1], 0.0])
    h = np.array([toward[0] - centre[0], toward[1] - centre[1], 0.0])
    h /= np.linalg.norm(h)
    loc, target = c + h * 24.0 + np.array([0.0, 0.0, 17.0]), c + np.array([0.0, 0.0, 2.5])
    fwd = (target - loc) / np.linalg.norm(target - loc)
    right = np.cross(fwd, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    return loc, target, fwd, right, np.cross(right, fwd)


def layout(plan, cam):
    """The plan as a grey-box picture: far things first, near things over them."""
    loc, _t, fwd, right, up = cam
    cx, cy = plan["centre"]

    def px(p):
        d = np.asarray(p, dtype=float) - loc
        z = d @ fwd
        return ((0.5 + K * (d @ right) / z) * N, (0.5 - K * (d @ up) / z) * N), z

    img = Image.new("RGB", (N, N), (255, 255, 255))
    dr = ImageDraw.Draw(img)
    h = SIDE / 2.0
    corners = [(cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h)]
    sides = []
    for i in range(4):
        a, b = corners[i], corners[(i + 1) % 4]
        quad = [px((a[0], a[1], 0.0)), px((b[0], b[1], 0.0)), px((b[0], b[1], -0.35)), px((a[0], a[1], -0.35))]
        sides.append((-sum(q[1] for q in quad), [q[0] for q in quad]))
    for _z, quad in sorted(sides):                                # the far sides first; the top then covers them
        dr.polygon(quad, fill=(120, 120, 120))
    dr.polygon([px((x, y, 0.0))[0] for x, y in corners], fill=(176, 176, 176), outline=(90, 90, 90))
    order = sorted(plan["things"], key=lambda t: -px((cx + t[1], cy + t[2], 0.0))[1])
    for kind, x, y, r, hgt in order:
        base, z = px((cx + x, cy + y, 0.0))
        s = K * N / z                                             # pixels per metre there
        if kind == "tree":
            top, _z = px((cx + x, cy + y, hgt))
            dr.polygon([(base[0] - r * s, base[1]), (base[0] + r * s, base[1]), (top[0] + r * s * 0.7, top[1]), (top[0] - r * s * 0.7, top[1])], fill=(105, 105, 105), outline=(60, 60, 60))
            cr = 2.2 * s
            dr.ellipse([top[0] - cr, top[1] - cr * 0.9, top[0] + cr, top[1] + cr * 0.7], fill=(140, 140, 140), outline=(60, 60, 60))
        elif kind == "rock":
            dr.pieslice([base[0] - r * s, base[1] - hgt * s, base[0] + r * s, base[1] + hgt * s * 0.5], 180, 360, fill=(95, 95, 95), outline=(60, 60, 60))
            dr.ellipse([base[0] - r * s, base[1] - r * s * 0.3, base[0] + r * s, base[1] + r * s * 0.3], fill=(95, 95, 95))
        elif kind == "fern":
            top, _z = px((cx + x, cy + y, hgt))
            dr.polygon([(base[0] - r * s, base[1]), (base[0] + r * s, base[1]), (top[0], top[1])], fill=(150, 150, 150), outline=(60, 60, 60))
        elif kind == "log":
            a, _z = px((cx + x - hgt / 2.0, cy + y, r))
            b, _z = px((cx + x + hgt / 2.0, cy + y, r))
            dr.line([a, b], fill=(100, 100, 100), width=max(int(2 * r * s), 3))
            dr.ellipse([b[0] - r * s, b[1] - r * s, b[0] + r * s, b[1] + r * s], fill=(125, 125, 125), outline=(60, 60, 60))
    return img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--style", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--toward", default="0,0", help="the layout camera stands on this side of each block (the stage)")
    ap.add_argument("--blocks", default="behind,right")
    ap.add_argument("--gaussians", type=int, default=262144)
    ap.add_argument("--layout-only", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    toward = [float(x) for x in args.toward.split(",")]
    client = None if args.layout_only else ComfyClient(args.url, timeout=900.0)
    R, items, rows = {"block_side_metres": SIDE, "blocks": {}}, [], []
    for n, name in enumerate([b.strip() for b in args.blocks.split(",") if b.strip()]):
        plan = PLANS[name]
        cam = camera_for(plan["centre"], toward)
        lay = layout(plan, cam)
        lay.save(os.path.join(args.out, "layout_%s.png" % name))
        rec = {"centre": plan["centre"], "things_in_the_plan": len(plan["things"]), "layout_camera": [round(float(x), 2) for x in cam[0]]}
        R["blocks"][name] = rec
        if args.layout_only:
            continue
        try:
            buf = io.BytesIO()
            lay.save(buf, format="PNG")
            style = io.BytesIO()
            Image.open(args.style).convert("RGB").resize((N, N), Image.LANCZOS).save(style, format="PNG")
            t0 = time.perf_counter()
            data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, 31 + n, ["dreamer_tile_layout.png", "dreamer_tile_style.png"], N, N, PROMPT),
                                 {"dreamer_tile_layout.png": buf.getvalue(), "dreamer_tile_style.png": style.getvalue()})
            dream = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
            dream_path = os.path.join(args.out, "dream_%s.png" % name)
            dream.save(dream_path)
            rec["dream_seconds"] = round(time.perf_counter() - t0, 1)
            alpha = alpha_of(client, data).resize((N, N))
            mask = np.asarray(alpha) > 127
            rec["block_fills_share_of_picture"] = round(float(mask.mean()), 3)
            lay_mask = np.abs(np.asarray(lay, dtype=float) - 255.0).max(axis=2) > 8.0
            rec["dream_and_layout_outlines_overlap"] = round(float((mask & lay_mask).sum()) / max(float((mask | lay_mask).sum()), 1.0), 3)
            square, box = cut_out(dream, mask)
            cut_path = os.path.join(args.out, "cut_%s.png" % name)
            square.save(cut_path)
            feed = dream.copy()
            feed.putalpha(alpha)
            buf = io.BytesIO()
            feed.save(buf, format="PNG")
            pat = os.path.join(args.comfy_output, "**", "*.ply")
            refs = None
            for count in (args.gaussians, 131072):
                client.upload_image("dreamer_splat_in.png", buf.getvalue())
                before = set(glob.glob(pat, recursive=True))
                t0 = time.perf_counter()
                try:
                    refs = client.wait(client.submit(splat_job("scene", count, "tile_" + name, 6)), poll=0.25, timeout=900)
                    rec["gaussians"], rec["splat_seconds"] = count, round(time.perf_counter() - t0, 1)
                    break
                except Exception as exc:
                    rec["could_not_make_%d" % count] = repr(exc)[:200]
            if refs is None:
                continue
            frames = [Image.open(io.BytesIO(client.fetch_image(r))).convert("RGB") for r in refs if "input" not in r.get("filename", "")]
            row = [lay.resize((320, 320)), dream.resize((320, 320))] + [f.resize((320, 320), Image.LANCZOS) for f in frames[:4]]
            strip = Image.new("RGB", (324 * 6 - 4, 320), (255, 255, 255))
            for i, im in enumerate(row):
                strip.paste(im, (i * 324, 0))
            rows.append(strip)
            new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
            if new:
                ply = os.path.join(args.out, "splat_%s.ply" % name)
                shutil.copy2(new[-1], ply)
                rec["ply_bytes"] = os.path.getsize(ply)
                items.append({"name": "block_" + name, "ply": ply, "cut": cut_path, "box": box, "picture": dream_path, "rest_on": "floor",
                              "centre_at": [plan["centre"][0], plan["centre"][1], 2.5],
                              "camera": {"location": [float(x) for x in cam[0]], "target": [float(x) for x in cam[1]], "lens": 50.0}})
        except Exception as exc:
            rec["error"] = repr(exc)[:300] + " " + json.dumps(getattr(exc, "details", None))[:800]
        with open(os.path.join(args.out, "tile_block_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)
    if rows:
        sheet = Image.new("RGB", (rows[0].size[0], 324 * len(rows) - 4), (255, 255, 255))
        for i, im in enumerate(rows):
            sheet.paste(im, (0, i * 324))
        sheet.save(os.path.join(args.out, "tile_blocks_layout_dream_splat.jpg"), quality=86)
    with open(os.path.join(args.out, "tile_items.json"), "w", encoding="utf-8") as fh:
        json.dump(items, fh, indent=1)
    with open(os.path.join(args.out, "tile_block_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("TILES DONE", flush=True)


if __name__ == "__main__":
    main()
