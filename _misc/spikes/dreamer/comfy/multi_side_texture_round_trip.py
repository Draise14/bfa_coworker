"""Dreamer spike, test 2a from all sides: a dream as the texture of an existing object, one picture a side.  Throwaway (not shipped).

The front is dreamt first, held inside the object's outline.  Every other side is dreamt the same way with the front dream as
a second picture, asked to be the same object seen from that side.  The viewport script throws each picture onto the mesh from its
own camera, lets the side that faces a surface most squarely paint it, and bakes the result into one texture.

    python multi_side_texture_round_trip.py --url ... --views <dir with prop_<name>_s<n>.png> --out <dir> [--reference picture] [--weight 75]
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
from round_trip_real import timed_job                             # noqa: E402
from style_weight_round_trip import N, job                       # noqa: E402
from stylised_props_round_trip import LOOKS                      # noqa: E402

PROPS = {"chair": "a plump old armchair", "table": "a small round wooden table on a turned leg with three feet"}
STEP = {25: 3, 50: 2, 75: 1, 100: 0}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--views", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--reference", default="")
    ap.add_argument("--looks", default="clay,splash")
    ap.add_argument("--sides", type=int, default=4)
    ap.add_argument("--weight", type=int, default=75)
    ap.add_argument("--seed", type=int, default=41)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    reference = Image.open(args.reference).convert("RGB").resize((N, N), Image.LANCZOS) if args.reference else None
    R, textures = {"seconds": {}, "weight": args.weight}, []

    def dream(prompt, seed, refs, start, mask):
        ups = {"dreamer_ms_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        ups["dreamer_ms_start.png"], ups["dreamer_ms_mask.png"] = png(start), png(mask)
        data, _t = timed_job(client, job(prompt, seed, names, start="dreamer_ms_start.png", start_step=STEP[args.weight], mask="dreamer_ms_mask.png"), ups)
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))

    for prop, what in PROPS.items():
        src, hold, inside = [], [], []
        for n in range(args.sides):
            rgba = Image.open(os.path.join(args.views, "prop_%s_s%d.png" % (prop, n))).convert("RGBA").resize((N, N), Image.LANCZOS)
            m0 = np.asarray(rgba.split()[-1]) > 127
            white = Image.new("RGB", (N, N), (255, 255, 255))
            white.paste(rgba, (0, 0), rgba.split()[-1])
            src.append(white)
            inside.append(m0)
            hold.append(Image.fromarray(np.where(m0, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB"))
        for look in [k for k in args.looks.split(",") if k in LOOKS]:
            t0 = time.perf_counter()
            two = look == "splash" and reference is not None
            way = ("in the way the second picture is painted: %s. Take only the way of painting from the second picture, never what it shows: no face and no person"
                   % LOOKS[look]) if two else "as %s" % LOOKS[look]
            front = dream("The %spicture shows %s, an existing 3D model. Remake its surface %s, as if this very object had been made that way. Keep its shape, its "
                          "outline, its size and its place exactly. Plain white background." % ("first " if two else "", what, way),
                          args.seed, [src[0], reference] if two else [src[0]], src[0], hold[0])
            row = [front]
            for n in range(1, args.sides):
                row.append(dream("The first picture shows %s, an existing 3D model, seen from another side. The second picture shows the same object from its front "
                                 "after its surface was remade as %s. Remake the surface in the first picture in exactly that way, so that it is the same remade "
                                 "object seen from this side: the same materials, the same colours, the same patterns carried round it. Keep its shape, its outline, "
                                 "its size and its place exactly. Plain white background." % (what, LOOKS[look]), args.seed, [src[n], front], src[n], hold[n]))
            mean = []
            for n, im in enumerate(row):
                tp = os.path.join(args.out, "texture_%s_%s_s%d.png" % (prop, look, n))
                im.save(tp)
                textures.append({"prop": prop, "look": look, "side": n, "image": tp})
                mean.append(((np.asarray(im, dtype=np.float64) / 255.0) ** 2.2)[inside[n]].mean(axis=0))
            # how far each side's overall colour sits from the front's: a rough sign of whether the sides agree
            R["%s_%s" % (prop, look)] = {"side_colour_distance_from_front": [round(float(np.abs(c - mean[0]).mean()), 3) for c in mean]}
            sheet = Image.new("RGB", (384 * args.sides + 4 * (args.sides - 1), 384 * 2 + 4), (255, 255, 255))
            for n in range(args.sides):
                sheet.paste(src[n].resize((384, 384), Image.LANCZOS), (n * 388, 0))
                sheet.paste(row[n].resize((384, 384), Image.LANCZOS), (n * 388, 388))
            sheet.save(os.path.join(args.out, "sides_%s_%s.jpg" % (prop, look)), quality=90)
            R["seconds"]["%s_%s" % (prop, look)] = round(time.perf_counter() - t0, 1)
            json.dump(textures, open(os.path.join(args.out, "multi_side_textures.json"), "w", encoding="utf-8"), indent=1)
            json.dump(R, open(os.path.join(args.out, "multi_side_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("MULTI SIDE DONE", flush=True)


if __name__ == "__main__":
    main()
