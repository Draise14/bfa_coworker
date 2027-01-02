"""Dreamer spike: the same blockout dreamed in several styles, for the dream-to-splat pokes.

Throwaway (not shipped).  Every dream-to-3D poke so far used one cartoon dream.  This makes the same
grey-box gnome into a dream per style (klein, same seed, same prompt but for the style line), so that
``segment_and_splat_round_trip.py`` can be run on each.

    python style_round_trip.py --url http://127.0.0.1:8199 --blockout blockout_0.png --out <dir>
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                       # noqa: E402
from object_mask_round_trip import build as klein         # noqa: E402
from round_trip_real import timed_job, png_size           # noqa: E402

STYLES = {
    "photo": "a photograph of a real, old garden statue outdoors, natural overcast daylight, shallow depth of field, fine stone grain",
    "clay": "a stop-motion clay model, plasticine with visible fingerprints and tool marks, miniature set, soft studio light",
    "watercolour": "a watercolour and ink illustration on rough paper, loose washes, visible pencil lines",
    "lowpoly": "a low-poly video game model with flat shaded facets and a simple colour palette",
}
PARTS = [
    ("red", "his tall pointed hat, carved stone almost hidden under thick green moss"),
    ("orange", "his round carved stone head, weathered grey stone with lichen"),
    ("pink", "his big round stone nose, smooth worn grey stone"),
    ("yellow", "his long carved stone beard with tufts of moss"),
    ("blue", "his stout carved stone body, grey stone with patches of moss"),
    ("purple", "his chunky carved stone boots"),
    ("teal", "a low boulder he sits on, covered in moss with tiny mushrooms"),
]


def prompt(style):
    parts = ["Redraw this picture as %s." % style,
             "It is a garden gnome statue carved from weathered grey stone, sitting on a boulder in a forest, overgrown with moss."]
    parts += ["The %s object is %s." % p for p in PARTS]
    parts.append("The grey ground is forest floor with short grass and fallen leaves.")
    parts.append("Do not keep the flat key colours. Keep every object's position, size and shape exactly.")
    return " ".join(parts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--blockout", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    src = open(args.blockout, "rb").read()
    w, h = png_size(src)
    client = ComfyClient(args.url, timeout=600.0)
    R = {}
    for name, style in STYLES.items():
        t0 = time.perf_counter()
        data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, 7, ["dreamer_style_in.png"], w, h, prompt(style)), {"dreamer_style_in.png": src})
        with open(os.path.join(args.out, "dream_%s.png" % name), "wb") as fh:
            fh.write(data)
        R[name] = {"style": style, "seconds": round(time.perf_counter() - t0, 1)}
    with open(os.path.join(args.out, "style_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)


if __name__ == "__main__":
    main()
