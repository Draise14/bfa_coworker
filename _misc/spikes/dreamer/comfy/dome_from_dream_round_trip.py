"""Dreamer spike: expand the dream camera's own picture to a full 360, with that picture as ground truth.

Throwaway (not shipped).  The first dome was made from words alone: a forest like the dream's, not the
dream's forest.  Here the all-round picture starts from the clean plate of the dream camera:

1. The plate is laid into an empty 360 picture exactly where the dream camera looks (its heading is the
   middle of the picture, its tilt and field of view decide the patch).
2. The 360 model paints everything outside that patch (the patch is protected by a mask).
3. The plate is laid back over the result, so through the dream camera the dome is the plate, pixel for
   pixel, whatever the model did near the edge.

    python dome_from_dream_round_trip.py --url http://127.0.0.1:8199 --plate plate_0.png --out <dir>
                                         --camera 3.899,-6.593,3.0 --target 0,0,1.55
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
from dome_round_trip import build as dome_job, TRIGGER    # noqa: E402

K = 50.0 / 36.0
W, H = 2048, 1024
SCENE = ("a misty forest, tall old trees with mossy trunks standing all around at a distance, an open clearing in the middle, forest floor with "
         "fallen orange leaves and tufts of grass, pale blue-green fog between the trunks, pale sky above through the branches, soft even light, "
         "stylised cartoon illustration, hand-painted look, clean simple shapes, dark outlines")


def lay_in(plate, pitch):
    """The plate as a patch of a 360 picture.  Returns (picture, known) with ``known`` true where the plate is."""
    src = np.asarray(plate.convert("RGB"), dtype=np.float64)
    n = src.shape[0]
    psi = ((np.arange(W) + 0.5) / W - 0.5) * 2.0 * math.pi            # to the right of the heading
    el = (0.5 - (np.arange(H) + 0.5) / H) * math.pi
    PSI, EL = np.meshgrid(psi, el)
    d = np.stack([np.cos(EL) * np.cos(PSI), np.cos(EL) * np.sin(PSI), np.sin(EL)], axis=2)   # ahead, right, up
    fwd = np.array([math.cos(pitch), 0.0, -math.sin(pitch)])
    upc = np.array([math.sin(pitch), 0.0, math.cos(pitch)])
    zf = d @ fwd
    with np.errstate(divide="ignore", invalid="ignore"):
        s = 0.5 + K * d[..., 1] / zf
        t = 0.5 - K * (d @ upc) / zf
    known = (zf > 1e-6) & (s >= 0) & (s < 1) & (t >= 0) & (t < 1)
    out = np.zeros((H, W, 3))
    out[:] = src.reshape(-1, 3).mean(axis=0)
    xi, yi = np.clip((s * n).astype(int), 0, n - 1), np.clip((t * n).astype(int), 0, n - 1)
    out[known] = src[yi[known], xi[known]]
    return out, known


def job(prompt, seed, steps, differential):
    wf = dome_job(prompt, seed, steps, W, H)
    del wf["lat"]
    wf["img"] = {"class_type": "LoadImage", "inputs": {"image": "dreamer_dome_canvas.png"}}
    wf["msk_img"] = {"class_type": "LoadImage", "inputs": {"image": "dreamer_dome_mask.png"}}
    wf["msk"] = {"class_type": "ImageToMask", "inputs": {"image": ["msk_img", 0], "channel": "red"}}
    wf["enc"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["img", 0], "vae": ["vae", 0]}}
    wf["lat"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["enc", 0], "mask": ["msk", 0]}}
    if differential:
        wf["dd"] = {"class_type": "DifferentialDiffusion", "inputs": {"model": ["shift", 0]}}
        wf["ks"]["inputs"]["model"] = ["dd", 0]
    return wf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--plate", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--camera", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--seed", type=int, default=21)
    ap.add_argument("--steps", type=int, default=8)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    cam = np.array([float(x) for x in args.camera.split(",")])
    tgt = np.array([float(x) for x in args.target.split(",")])
    look = tgt - cam
    pitch = math.atan2(-look[2], math.hypot(look[0], look[1]))
    heading = math.degrees(math.atan2(look[1], look[0]))
    canvas, known = lay_in(Image.open(args.plate), pitch)
    # the model may repaint a thin rim of the patch, so the join is its own work, not a hard edge
    inner = np.asarray(Image.fromarray((known * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(25)), dtype=np.float64) > 127
    mask = Image.fromarray(((~inner) * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(6))
    buf = io.BytesIO()
    Image.fromarray(canvas.astype(np.uint8)).save(buf, format="PNG")
    Image.fromarray(canvas.astype(np.uint8)).save(os.path.join(args.out, "dome_canvas.jpg"), quality=88)
    client = ComfyClient(args.url, timeout=1200.0)
    client.upload_image("dreamer_dome_canvas.png", buf.getvalue())
    buf = io.BytesIO()
    mask.convert("RGB").save(buf, format="PNG")
    client.upload_image("dreamer_dome_mask.png", buf.getvalue())
    R = {"prompt": TRIGGER + SCENE, "seed": args.seed, "steps": args.steps, "size": [W, H], "heading_degrees": round(heading, 2),
         "tilt_down_degrees": round(math.degrees(pitch), 2), "share_of_the_360_that_is_the_dream": round(float(known.mean()), 4)}
    t0 = time.perf_counter()
    data = None
    for differential in (True, False):
        try:
            refs = client.wait(client.submit(job(SCENE, args.seed, args.steps, differential)), poll=0.5, timeout=1200)
            data = client.fetch_image(refs[0])
            R["soft_mask_blending_node_used"] = differential
            break
        except Exception as exc:
            R["error_with_blending_%s" % differential] = repr(exc)[:200] + " " + json.dumps(getattr(exc, "details", None))[:1200]
    R["seconds_including_model_load"] = round(time.perf_counter() - t0, 1)
    if data is not None:
        gen = np.asarray(Image.open(io.BytesIO(data)).convert("RGB").resize((W, H)), dtype=np.float64)
        Image.fromarray(gen.astype(np.uint8)).save(os.path.join(args.out, "dome_as_painted.jpg"), quality=88)
        R["how_far_the_model_moved_the_dream_patch"] = round(float(np.abs(gen[inner] - canvas[inner]).mean() / 255.0), 4)
        soft = np.asarray(Image.fromarray((known * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(9)).filter(ImageFilter.GaussianBlur(4)), dtype=np.float64)[..., None] / 255.0
        final = gen * (1.0 - soft) + canvas * soft
        Image.fromarray(final.astype(np.uint8)).save(os.path.join(args.out, "dome_from_dream.png"))
    with open(os.path.join(args.out, "dome_from_dream_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("DOME FROM DREAM DONE", flush=True)


if __name__ == "__main__":
    main()
