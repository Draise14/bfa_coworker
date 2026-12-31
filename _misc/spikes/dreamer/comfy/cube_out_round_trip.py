"""Dreamer spike: cubic outpainting.  The dream camera's picture grown into a whole sphere, six faces of a cube.

Throwaway (not shipped).  The walk turned 40 degrees at a time and never closed its ring.  A cube has
six fixed views that cover everything, and the order can be chosen so that every face sees its
neighbours while it is painted:

    front  (from the dream camera's plate, widened first)
    right, left   (each sees the front face in its margin)
    back          (sees right and left in both margins: the ring closes while it is painted)
    up, down      (each sees all four sides around its edge)

Every face is a 120 degree view, so a 90 degree face has a 15 degree margin of its neighbours on each
side.  All views are from one point and differ only by turning, so a neighbour's content is laid in
exactly.  klein paints only what is empty; what was laid in is laid back afterwards.

    python cube_out_round_trip.py --url http://127.0.0.1:8199 --plate plate_0.png --out <dir> [--pitch-down 10.72]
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
from walk_out_round_trip import N, K_SRC, K_WIDE, rays, look_up, lay_in   # noqa: E402

K_FACE = 0.5 / math.tan(math.radians(60.0))                # 120 degrees
BASE = ("The flat grey area of this picture is missing. Paint it in so that the picture is complete: continue the same misty cartoon forest "
        "outward from what is already painted, with the same pale fog, the same soft light and the same hand-painted style with dark outlines. "
        "%s Keep everything that is already painted exactly as it is. No grey may remain. No people, no animals, no statues.")
FACES = [   # name, yaw, pitch down (degrees), k, what the new part is
    # the front is widened once only, and to 90 degrees, not 120: a first run widened twice and drew the framing trees three times over
    ("front", 0.0, 0.0, 0.5, "This is a wide view: more tall mossy trees to both sides, their crowns and pale sky above, the forest floor with fallen leaves below."),
    ("right", 90.0, 0.0, K_FACE, "This is a very wide view to the side: more tall mossy trees at different distances, a patch of tall ferns, the forest floor with fallen leaves below, crowns and pale sky above."),
    ("left", -90.0, 0.0, K_FACE, "This is a very wide view to the side: more tall mossy trees at different distances, a fallen mossy log, the forest floor with fallen leaves below, crowns and pale sky above."),
    ("back", 180.0, 0.0, K_FACE, "This is a very wide view: the forest in the middle joins the two painted sides into one continuous forest, with a few large stones, the forest floor below, crowns and pale sky above."),
    ("up", 0.0, -90.0, K_FACE, "This is the view straight up: the tree trunks at the edges lean in towards the middle, their branches and leafy crowns meet overhead, with pale misty sky showing between them."),
    ("down", 0.0, 90.0, K_FACE, "This is the view straight down at the ground: forest floor with fallen leaves, moss and tufts of grass, joining the ground painted at the edges."),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--plate", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pitch-down", type=float, default=10.72)
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    p0 = math.radians(args.pitch_down)
    client = ComfyClient(args.url, timeout=600.0)
    src = {"yaw": 0.0, "pitch": p0, "k": K_SRC, "rgb": np.asarray(Image.open(args.plate).convert("RGB").resize((N, N), Image.LANCZOS), dtype=np.float64)}
    views, R = [src], {"face_width_degrees": 120.0, "faces": {}}
    for index, (name, yaw, pitch_deg, k, what) in enumerate(FACES):
        t0 = time.perf_counter()
        pitch = p0 if pitch_deg is None else math.radians(pitch_deg)
        d = rays(yaw, pitch, k)
        canvas, known, _count = lay_in(d, views)
        inner = np.asarray(Image.fromarray((known * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(17)), dtype=np.float64) > 127
        buf = io.BytesIO()
        Image.fromarray(canvas.astype(np.uint8)).save(buf, format="PNG")
        data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed + 17 * index, ["dreamer_cube_in.png"], N, N, BASE % what), {"dreamer_cube_in.png": buf.getvalue()})
        gen = np.asarray(Image.open(io.BytesIO(data)).convert("RGB").resize((N, N)), dtype=np.float64)
        soft = np.asarray(Image.fromarray((known * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(9)).filter(ImageFilter.GaussianBlur(5)), dtype=np.float64)[..., None] / 255.0
        final = gen * (1.0 - soft) + canvas * soft
        Image.fromarray(canvas.astype(np.uint8)).save(os.path.join(args.out, "canvas_%s.jpg" % name), quality=88)
        Image.fromarray(gen.astype(np.uint8)).save(os.path.join(args.out, "painted_%s.jpg" % name), quality=88)
        Image.fromarray(final.astype(np.uint8)).save(os.path.join(args.out, "face_%s.png" % name))
        R["faces"][name] = {"already_known_share": round(float(known.mean()), 3), "seconds": round(time.perf_counter() - t0, 1),
                            "how_far_klein_moved_what_was_known": round(float(np.abs(gen[inner] - canvas[inner]).mean() / 255.0), 4) if inner.any() else None,
                            "grey_left_in_the_new_part": round(float((np.abs(gen - 128.0).max(axis=2) < 10.0)[~known].mean()), 3) if (~known).any() else 0.0}
        views.append({"yaw": yaw, "pitch": pitch, "k": k, "rgb": final})
        R["faces"][name].update({"yaw": yaw, "pitch_down_degrees": round(math.degrees(pitch), 2), "k": round(k, 5)})
        with open(os.path.join(args.out, "cube_out_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)

    W, H = 2048, 1024
    psi = ((np.arange(W) + 0.5) / W - 0.5) * 2.0 * math.pi
    el = (0.5 - (np.arange(H) + 0.5) / H) * math.pi
    PSI, EL = np.meshgrid(psi, el)
    d = np.stack([np.cos(EL) * np.cos(PSI), np.cos(EL) * np.sin(PSI), np.sin(EL)], axis=2)
    pano, have, _count = lay_in(d, views[1:])                     # the six faces
    col, inside, _c = look_up(d, src)                              # the plate itself, last: ground truth
    pano[inside] = col[inside]
    R["all_round_picture"] = {"size": [W, H], "covered_share": round(float(have.mean()), 3)}
    Image.fromarray(pano.astype(np.uint8)).save(os.path.join(args.out, "cube_out_360.png"))
    by = {f[0]: views[i + 1]["rgb"] for i, f in enumerate(FACES)}
    t = 384
    cross = np.full((t * 3 + 8, t * 4 + 12, 3), 255.0)
    for name, cx, cy in (("up", 1, 0), ("left", 0, 1), ("front", 1, 1), ("right", 2, 1), ("back", 3, 1), ("down", 1, 2)):
        tile = np.asarray(Image.fromarray(by[name].astype(np.uint8)).resize((t, t), Image.LANCZOS), dtype=np.float64)
        cross[cy * (t + 4):cy * (t + 4) + t, cx * (t + 4):cx * (t + 4) + t] = tile
    Image.fromarray(cross.astype(np.uint8)).save(os.path.join(args.out, "cube_out_faces.jpg"), quality=86)
    with open(os.path.join(args.out, "cube_out_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("CUBE DONE", flush=True)


if __name__ == "__main__":
    main()
