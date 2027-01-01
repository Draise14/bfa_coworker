"""Dreamer spike: one picture pushed into a style at several weights.  Throwaway (not shipped).

The weight is evened out: the first poke showed nothing at a quarter of the steps and most of the
change in the last quarter, so the artist's 25, 50, 75, 100 % here run 5, 6, 7 and 8 of the 8 steps.

    python restyle_round_trip.py --url ... --source picture.png --out <dir> --tag gnome --style watercolor [--on-white]
"""

import argparse
import io
import json
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                              # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from style_weight_round_trip import N, STYLES, job               # noqa: E402

RUN = {25: 3, 50: 2, 75: 1, 100: 0}                               # artist's weight -> step of 8 to start from


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--source", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--tag", required=True)
    ap.add_argument("--style", default="watercolor")
    ap.add_argument("--on-white", action="store_true", help="the source is one thing on white: it stays one thing on white")
    ap.add_argument("--seed", type=int, default=13)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    src = Image.open(args.source).convert("RGB").resize((N, N), Image.LANCZOS)
    b = io.BytesIO()
    src.save(b, format="PNG")
    prompt = ("Repaint this picture as %s. Every thing stays exactly where it is and exactly the same size, with the same colours. Soft even light from "
              "every side, no cast shadows. %s" % (STYLES[args.style], "Plain white background, nothing else in the picture." if args.on_white else "Same plain background."))
    R = {}
    src.save(os.path.join(args.out, "%s_000.png" % args.tag))
    for w, step in RUN.items():
        data, _t = timed_job(client, job(prompt, args.seed, ["dreamer_rs_ref.png"], "dreamer_rs_start.png", step), {"dreamer_rs_ref.png": b.getvalue(), "dreamer_rs_start.png": b.getvalue()})
        im = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
        im.save(os.path.join(args.out, "%s_%03d.png" % (args.tag, w)))
        R[w] = {"steps_run_of_8": 8 - step, "changed_from_the_source": round(float(np.abs(np.asarray(im, dtype=np.float32) - np.asarray(src, dtype=np.float32)).mean() / 255.0), 3)}
    json.dump(R, open(os.path.join(args.out, "%s_restyle.json" % args.tag), "w"), indent=1)
    print("RESTYLE", args.tag, json.dumps(R), flush=True)


if __name__ == "__main__":
    main()
