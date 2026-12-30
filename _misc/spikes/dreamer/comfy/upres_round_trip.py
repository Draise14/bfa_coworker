"""Dreamer spike: make the still larger without dreaming it again (what you saw is what you get).

Throwaway (not shipped).  Plain Python (numpy, Pillow) against a running ComfyUI:

    python upres_round_trip.py --url http://127.0.0.1:8188 --stack <dir>/A_fresh.npy --frame 0 --out <dir> [--scale 2.5]

Takes one dreamed viewport picture (from ``motion_round_trip.py``) as the only source and enlarges it
three ways:

* ``resize``    plain Lanczos resize, the reference for "nothing changed"
* ``upscaler``  an image upscaling model (4x-UltraSharp), then resized to the target.  Adds no content
* ``klein``     FLUX.2 klein at the target size with the small picture as its only reference and a
                prompt that asks for the same picture, sharper

Score: shrink each result back to the source size and take the mean difference to the source
(0 = the same picture).  A new dream of the scene would score far higher than a faithful enlargement.
"""

import argparse
import io
import json
import os
import sys
import time

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient  # noqa: E402
from round_trip_real import timed_job  # noqa: E402
from object_mask_round_trip import build  # noqa: E402

PROMPT = ("Reproduce image 1 exactly as it is, at higher resolution. Same objects, same positions, same colours, same light, "
          "same framing. Only add fine surface detail and sharpness. Do not add, remove or move anything.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--stack", required=True)
    ap.add_argument("--frame", type=int, default=0)
    ap.add_argument("--other-frame", type=int, default=4, help="a different dream of nearly the same view, to show what 'a new dream' scores")
    ap.add_argument("--out", required=True)
    ap.add_argument("--scale", type=float, default=2.5)
    ap.add_argument("--model", default="flux-2-klein-4b-fp8.safetensors")
    ap.add_argument("--upscaler", default="4x-UltraSharp.pth")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    stack = np.load(args.stack)
    src = Image.fromarray(stack[args.frame][::-1])                 # stacks are stored rows bottom first
    w, h = src.size
    tw, th = int(round(w * args.scale)), int(round(h * args.scale))
    gw, gh = (tw + 15) // 16 * 16, (th + 15) // 16 * 16            # klein wants multiples of 16
    client = ComfyClient(args.url, timeout=600.0)
    buf = io.BytesIO()
    src.save(buf, format="PNG")
    uploads = {"dreamer_a.png": buf.getvalue()}
    R = {"source_size": [w, h], "target_size": [tw, th], "ms": {}, "difference_to_source": {}, "prompt": PROMPT}

    def score(im):
        small = np.asarray(im.resize((w, h), Image.LANCZOS), dtype=np.float32)
        return round(float(np.abs(small - np.asarray(src, dtype=np.float32)).mean()), 2)

    def keep(name, im, ms=None):
        im.save(os.path.join(args.out, "upres_%s.jpg" % name), quality=90)
        R["difference_to_source"][name] = score(im)
        if ms is not None:
            R["ms"][name] = round(ms, 1)
        with open(os.path.join(args.out, "upres_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)
        print(name, R["difference_to_source"][name], R["ms"].get(name), flush=True)
        return im

    results = {"resize": keep("resize", src.resize((tw, th), Image.LANCZOS))}
    R["difference_to_source"]["a_different_dream_of_a_near_view"] = round(float(np.abs(
        stack[args.other_frame].astype(np.float32) - stack[args.frame].astype(np.float32)).mean()), 2)

    wf = {"1": {"class_type": "LoadImage", "inputs": {"image": "dreamer_a.png"}},
          "2": {"class_type": "UpscaleModelLoader", "inputs": {"model_name": args.upscaler}},
          "3": {"class_type": "ImageUpscaleWithModel", "inputs": {"upscale_model": ["2", 0], "image": ["1", 0]}},
          "4": {"class_type": "ImageScale", "inputs": {"image": ["3", 0], "upscale_method": "lanczos", "width": tw, "height": th, "crop": "disabled"}},
          "5": {"class_type": "SaveImage", "inputs": {"images": ["4", 0], "filename_prefix": "dreamer_up"}}}
    for attempt in range(2):                                        # second time is without the model load
        t0 = time.perf_counter()
        data, _t = timed_job(client, dict(wf, **{"5": {"class_type": "SaveImage", "inputs": {"images": ["4", 0], "filename_prefix": "dreamer_up%d" % attempt}}}), uploads)
        ms = (time.perf_counter() - t0) * 1000.0
    results["upscaler"] = keep("upscaler", Image.open(io.BytesIO(data)).convert("RGB"), ms)

    for steps in (4,):
        for attempt in range(2):
            t0 = time.perf_counter()
            data, _t = timed_job(client, build(args.model, steps, 7 + attempt * 0, ["dreamer_a.png"], gw, gh, PROMPT), uploads)
            ms = (time.perf_counter() - t0) * 1000.0
        im = Image.open(io.BytesIO(data)).convert("RGB")
        oy, ox = (im.size[1] - th) // 2, (im.size[0] - tw) // 2
        results["klein"] = keep("klein", im.crop((ox, oy, ox + tw, oy + th)), ms)

    # one crop at full size, side by side, to judge detail
    cw, ch = 640, 420
    cx, cy = int(tw * 0.08), int(th * 0.42)
    sheet = Image.new("RGB", (cw * 3 + 8, ch), (255, 255, 255))
    for n, name in enumerate(("resize", "upscaler", "klein")):
        sheet.paste(results[name].crop((cx, cy, cx + cw, cy + ch)), (n * (cw + 4), 0))
    sheet.save(os.path.join(args.out, "upres_crops_resize_upscaler_klein.jpg"), quality=88)


if __name__ == "__main__":
    main()
