"""Dreamer spike, view to dream while the camera moves: how fast is a redream, and can a dream follow the camera?  Throwaway (not shipped).

The camera orbits the scene in stops.  For each stop the viewport script gives the plain view and where each of its pixels is in the scene.
Here, per stop:
  low      a quick dream: 512 px, 4 steps (timed);
  full     a full dream: 1024 px, 8 steps (timed), each stop on its own;
  carried  the last stop's finished dream pushed into this camera with the scene's own positions (no dreaming: what can be shown at once);
  settled  a full dream started from that carried picture, so one stop's dream grows out of the last one's.
How much two neighbouring stops differ, once one is pushed into the other's camera, says how much the picture flickers.

    python orbit_redream_round_trip.py --url ... --views <dir> --cams cams.json --out <dir> [--stops 9]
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
from object_mask_round_trip import build as klein                # noqa: E402
from round_trip_real import timed_job                             # noqa: E402

N = 1024
LOOK = ("a watercolour storybook illustration: soft washes that bloom into each other, fine ink outlines, warm light, the grain of the paper showing")
WORDS = ("The picture shows a cosy little room as a rough 3D scene: a small gnome with a pointed hat, an armchair, a round table, a rug, a fireplace and a window. "
         "Paint this very view as %s. Every thing stays where it is and as large as it is, seen from this same camera." % LOOK)


def job(prompt, seed, refs, size, steps, start=None, start_step=0, stop_after=None):
    """``stop_after``: stop that many steps in and give the dream's own guess of the finished picture at that point (what a live preview shows)."""
    wf = klein("flux-2-klein-4b-fp8.safetensors", steps, seed, refs, size, size, prompt)
    if start:
        wf["s0"] = {"class_type": "LoadImage", "inputs": {"image": start}}
        wf["s1"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["s0", 0], "vae": ["3", 0]}}
        wf["s2"] = {"class_type": "SplitSigmas", "inputs": {"sigmas": ["12", 0], "step": int(start_step)}}
        wf["15"]["inputs"]["latent_image"] = ["s1", 0]
        wf["15"]["inputs"]["sigmas"] = ["s2", 1]
    if stop_after is not None:
        wf["s3"] = {"class_type": "SplitSigmas", "inputs": {"sigmas": wf["15"]["inputs"]["sigmas"], "step": int(stop_after)}}
        wf["15"]["inputs"]["sigmas"] = ["s3", 0]
        wf["16"]["inputs"]["samples"] = ["15", 1]
    return wf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--views", required=True)
    ap.add_argument("--cams", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--stops", type=int, default=9)
    ap.add_argument("--tolerance", type=float, default=0.08)
    ap.add_argument("--seed", type=int, default=41)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    cams = json.load(open(args.cams, encoding="utf-8"))
    R = {"stops": args.stops, "seconds": {"low_512_4_steps": [], "full_1024_8_steps": [], "settled_1024_from_step_3": [], "carry": []}}

    def dream(refs, size, steps, start=None, start_step=0):
        ups = {"dreamer_ob_ref_%d.png" % i: png(r.resize((size, size), Image.LANCZOS)) for i, r in enumerate(refs)}
        names = list(ups)
        if start is not None:
            ups["dreamer_ob_start.png"] = png(start.resize((size, size), Image.LANCZOS))
        t = time.perf_counter()
        data, _t = timed_job(client, job(WORDS, args.seed, names, size, steps, "dreamer_ob_start.png" if start is not None else None, start_step), ups)
        return Image.open(io.BytesIO(data)).convert("RGB"), time.perf_counter() - t

    SRC, POS, MI, F = [], [], [], []
    for k in range(args.stops):
        c = cams["o%02d" % k]
        m = np.array(c["matrix"], dtype=np.float64)
        MI.append(np.linalg.inv(m))
        F.append(float(c["lens"]) / 36.0)
        POS.append(np.load(os.path.join(args.views, "pos_o%02d.npy" % k)).astype(np.float64))
        SRC.append(Image.open(os.path.join(args.views, "view_o%02d.png" % k)).convert("RGB").resize((N, N), Image.LANCZOS))

    def push(picture, j, k):
        """Picture of stop j as stop k's camera would see it; and where stop k sees something stop j did not."""
        X = POS[k][..., :3].reshape(-1, 3)
        c = X @ MI[j][:3, :3].T + MI[j][:3, 3]
        z = -c[:, 2]
        col = np.floor((0.5 + F[j] * c[:, 0] / np.maximum(z, 1e-6)) * N).astype(int)
        row = np.floor((0.5 - F[j] * c[:, 1] / np.maximum(z, 1e-6)) * N).astype(int)
        ok = (z > 1e-6) & (col >= 0) & (col < N) & (row >= 0) & (row < N) & (POS[k][..., 3].reshape(-1) > 0.5)
        col, row = np.clip(col, 0, N - 1), np.clip(row, 0, N - 1)
        ok &= np.linalg.norm(POS[j][row, col, :3] - X, axis=1) < args.tolerance
        out = np.asarray(picture)[row, col].reshape(N, N, 3)
        return out, ok.reshape(N, N)

    dream([SRC[0]], 512, 4)                                       # the first job loads the models: not timed
    dream([SRC[0]], N, 8, SRC[0], 1)
    full, settled, flick = [], [], {"full": [], "settled": []}
    for k in range(args.stops):
        low, t_low = dream([SRC[k]], 512, 4, SRC[k], 1)           # weight 75 %: the plain view, pulled towards the look
        low.save(os.path.join(args.out, "low_o%02d.png" % k))
        fu, t_full = dream([SRC[k]], N, 8, SRC[k], 1)
        fu = fu.resize((N, N))
        fu.save(os.path.join(args.out, "full_o%02d.png" % k))
        full.append(fu)
        R["seconds"]["low_512_4_steps"].append(round(t_low, 2))
        R["seconds"]["full_1024_8_steps"].append(round(t_full, 2))
        if k == 0:
            settled.append(fu)
            fu.save(os.path.join(args.out, "settled_o00.png"))
            continue
        t = time.perf_counter()
        car, ok = push(settled[k - 1], k - 1, k)
        R["seconds"]["carry"].append(round(time.perf_counter() - t, 3))
        rgba = Image.fromarray(np.dstack([car, np.where(ok, 255, 0).astype(np.uint8)]), "RGBA")
        rgba.save(os.path.join(args.out, "carried_o%02d.png" % k))                    # see-through where the last stop saw nothing
        start = Image.fromarray(np.where(ok[..., None], car, np.asarray(SRC[k])))
        se, t_set = dream([SRC[k]], N, 8, start, 3)                # started late: what was carried mostly stays, the holes take the look from around them
        se = se.resize((N, N))
        se.save(os.path.join(args.out, "settled_o%02d.png" % k))
        settled.append(se)
        R["seconds"]["settled_1024_from_step_3"].append(round(t_set, 2))
        R.setdefault("newly_seen_share", []).append(round(1.0 - float(ok.mean()), 3))
        for name, seq in (("full", full), ("settled", settled)):   # how much the picture changes between two stops, apart from the camera's own move
            prev, okp = push(seq[k - 1], k - 1, k)
            d = np.abs(prev.astype(np.float64) - np.asarray(seq[k], dtype=np.float64))[okp].mean() / 255.0
            flick[name].append(round(float(d), 4))
        json.dump(R, open(os.path.join(args.out, "orbit_results.json"), "w"), indent=1)
    R["change_between_stops"] = {k: {"each": v, "mean": round(float(np.mean(v)), 4)} for k, v in flick.items()}
    R["mean_seconds"] = {k: round(float(np.mean(v)), 2) for k, v in R["seconds"].items() if v}
    json.dump(R, open(os.path.join(args.out, "orbit_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("ORBIT DONE", flush=True)


if __name__ == "__main__":
    main()
