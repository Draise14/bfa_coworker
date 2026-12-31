"""Dreamer spike: dream the all-round blockout.  3D to dream, in 360.

Throwaway (not shipped).  The picture that goes to klein is the blockout seen through a panoramic camera
(``gnome_panorama_blockout.py``).  The prompt is the usual one (each key colour named), plus one line
saying that the picture is an all-round panorama and has to stay one.

    python pano_dream_round_trip.py --url http://127.0.0.1:8199 --dir <dir with pano_*_with_props.png and pano_*_stage_empty.png> --engine eevee
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                       # noqa: E402
from object_mask_round_trip import build as klein         # noqa: E402
from round_trip_real import timed_job                      # noqa: E402
from style_round_trip import PARTS                         # noqa: E402

STYLE = "a stylised cartoon 3D illustration, hand-painted look, chunky shapes, soft green forest light"
PANO = ("This picture is a full 360 degree equirectangular panorama seen from one point: keep that projection exactly, with the horizon level "
        "across the middle, straight down at the bottom edge and straight up at the top edge, and the left and right edges joining.")


def prompt(with_props):
    parts = ["Redraw this picture as %s." % STYLE, PANO]
    if with_props:
        parts.append("It is a garden gnome statue carved from weathered grey stone, sitting on a boulder in a forest, overgrown with moss.")
        parts += ["The %s object is %s." % p for p in PARTS]
    else:
        parts.append("It is an empty clearing in a misty forest.")
    parts.append("The grey ground is forest floor with short grass and fallen leaves. The pale blue surroundings are a misty forest of tall old trees "
                 "with mossy trunks standing all around the clearing at a distance, with pale sky above.")
    parts.append("Do not keep the flat key colours. Keep every object's position, size and shape exactly.")
    return " ".join(parts)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--dir", required=True)
    ap.add_argument("--engine", default="eevee")
    args = ap.parse_args()
    client = ComfyClient(args.url, timeout=600.0)
    R = {}
    for tag, with_props in (("with_props", True), ("stage_empty", False)):
        src = os.path.join(args.dir, "pano_%s_%s.png" % (args.engine, tag))
        if not os.path.exists(src):
            R[tag] = {"error": "no render"}
            continue
        t0 = time.perf_counter()
        text = prompt(with_props)
        data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, 7, ["dreamer_pano_blockout.png"], 2048, 1024, text), {"dreamer_pano_blockout.png": open(src, "rb").read()})
        with open(os.path.join(args.dir, "pano_dream_%s.png" % tag), "wb") as fh:
            fh.write(data)
        R[tag] = {"seconds": round(time.perf_counter() - t0, 1), "prompt": text}
    with open(os.path.join(args.dir, "pano_dream_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:2500], flush=True)
    print("PANO DREAM DONE", flush=True)


if __name__ == "__main__":
    main()
