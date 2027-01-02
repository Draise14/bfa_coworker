"""Dreamer spike: a clean plate.  The same dream, without the thing that stands in front.

Throwaway (not shipped).  A splat keeps whatever gap a cut-out has: the boulder under the gnome came
out with a dark hole where he sat.  Here klein is asked to draw the dream again with the gnome taken
away, so that the boulder can be cut out whole and splatted on its own.

    python clean_plate_round_trip.py --url http://127.0.0.1:8199 --dream dream_0.png --out <dir>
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

PROMPT = ("Remove the %s from this picture. Keep everything else exactly the same: the same %s in the same place "
          "and at the same size, the same trees, ground, leaves, light and painting style. "
          "Where the %s was, show what is behind and under it: %s.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--dream", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--remove", default="gnome statue")
    ap.add_argument("--keep", default="mossy boulder with its small mushrooms")
    ap.add_argument("--behind", default="the rounded top of the boulder covered in thick moss, and the misty forest behind")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--steps", type=int, default=4)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    src = open(args.dream, "rb").read()
    w, h = png_size(src)
    prompt = PROMPT % (args.remove, args.keep, args.remove, args.behind)
    client = ComfyClient(args.url, timeout=600.0)
    t0 = time.perf_counter()
    data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", args.steps, args.seed, ["dreamer_plate_in.png"], w, h, prompt),
                         {"dreamer_plate_in.png": src})
    R = {"prompt": prompt, "size": [w, h], "steps": args.steps, "seed": args.seed,
         "seconds_including_model_load": round(time.perf_counter() - t0, 1)}
    with open(os.path.join(args.out, "clean_plate.png"), "wb") as fh:
        fh.write(data)
    with open(os.path.join(args.out, "clean_plate_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)


if __name__ == "__main__":
    main()
