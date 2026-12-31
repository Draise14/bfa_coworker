"""Dreamer spike: the surroundings from one panorama dream.

Throwaway (not shipped).  klein is asked for a full 360 degree panorama of the forest (the dream without
gnome and boulder as its reference), the estimator's panorama mode gives a depth for it, and every
pixel is put on its ray from the middle of the clearing at that depth.  One picture, one viewpoint,
no seams between cameras.

The depth is tied to the scene by the floor again: the viewpoint is taken to be 1.6 m above z = 0, so
for a pixel looking down at an angle the distance to the ground is known.

    python panorama_set_round_trip.py --url http://127.0.0.1:8199 --plate clean_plate.png --out <dir>
"""

import argparse
import io
import json
import math
import os
import sys
import time
import urllib.request

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                       # noqa: E402
from object_mask_round_trip import build as klein         # noqa: E402
from round_trip_real import timed_job                      # noqa: E402

PROMPT = ("A full 360 degree equirectangular panorama of this same forest clearing, seen from the middle of the clearing at eye height. "
          "The same painting style, the same kind of trees, mist, ground with fallen leaves and light as in the reference picture. "
          "The horizon is a straight level line across the middle of the picture. The left and right edges join seamlessly. No gnome, no boulder, no people.")
EYE, FAR, W, H = 1.6, 45.0, 1024, 512


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--plate", default="")
    ap.add_argument("--panorama", default="", help="an all-round picture that already exists (2:1); then nothing is dreamed here")
    ap.add_argument("--out", required=True)
    ap.add_argument("--eye", type=float, default=EYE, help="height of the viewpoint above the floor")
    ap.add_argument("--origin", default="0,0", help="where the viewpoint stands in the scene (x,y)")
    ap.add_argument("--heading", type=float, default=0.0, help="compass direction (degrees, from +x towards +y) that the middle of the picture looks in")
    ap.add_argument("--stage", default="", help="x,y of the stage: with --clear, nothing of the set may stand there")
    ap.add_argument("--clear", type=float, default=0.0, help="radius of the safe zone around the stage, metres")
    ap.add_argument("--far-cut", type=float, default=0.0, help="leave out everything further than this: the dome shows there instead")
    args = ap.parse_args()
    eye = args.eye
    ox, oy = [float(x) for x in args.origin.split(",")]
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=600.0)
    R = {"prompt": PROMPT}
    t0 = time.perf_counter()
    if args.panorama:
        pano = open(args.panorama, "rb").read()
        R = {"panorama_from": os.path.basename(args.panorama)}
    else:
        pano, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, 5, ["dreamer_pano_ref.png"], 2048, 1024, PROMPT),
                             {"dreamer_pano_ref.png": open(args.plate, "rb").read()})
        with open(os.path.join(args.out, "panorama.png"), "wb") as fh:
            fh.write(pano)
        R["dream_seconds"] = round(time.perf_counter() - t0, 1)

    spec = json.loads(urllib.request.urlopen(args.url + "/object_info/MoGePanoramaInference", timeout=20).read())["MoGePanoramaInference"]["input"]
    inputs, used = {}, {}
    for group in ("required", "optional"):
        for name, s in (spec.get(group) or {}).items():
            kind, opts = s[0], (s[1] if len(s) > 1 else {})
            if kind == "MOGE_MODEL":
                inputs[name] = ["moge", 0]
            elif kind == "IMAGE":
                inputs[name] = ["a", 0]
            elif group == "required" or "default" in opts:
                val = opts.get("default", kind[0] if isinstance(kind, list) else (opts.get("options") or [None])[0])
                inputs[name] = val
                used[name] = val
    R["panorama_estimator_settings"] = used
    wf = {"a": {"class_type": "LoadImage", "inputs": {"image": "dreamer_pano_in.png"}},
          "moge": {"class_type": "LoadMoGeModel", "inputs": {"model_name": "moge_2_vitl_normal_fp16.safetensors"}},
          "g": {"class_type": "MoGePanoramaInference", "inputs": inputs}}
    for what in ("depth", "mask"):
        wf["r_" + what] = {"class_type": "MoGeRender", "inputs": {"moge_geometry": ["g", 0], "output": what}}
        wf["s_" + what] = {"class_type": "SaveImage", "inputs": {"images": ["r_" + what, 0], "filename_prefix": "dpano_" + what}}
    client.upload_image("dreamer_pano_in.png", pano)
    t0 = time.perf_counter()
    try:
        refs = client.wait(client.submit(wf), poll=0.25, timeout=900)
    except Exception as exc:
        R["error"] = repr(exc)[:300] + " " + json.dumps(getattr(exc, "details", None))[:2000]
        with open(os.path.join(args.out, "panorama_set_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)
        print(json.dumps(R)[:3000], flush=True)
        print("PANO DONE", flush=True)
        return
    R["depth_seconds"] = round(time.perf_counter() - t0, 1)
    got = {}
    for ref in refs:
        for tag in ("dpano_depth", "dpano_mask"):
            if ref.get("filename", "").startswith(tag + "_"):
                got[tag] = Image.open(io.BytesIO(client.fetch_image(ref)))
    got["dpano_depth"].save(os.path.join(args.out, "panorama_depth.png"))
    rgb = np.asarray(Image.open(io.BytesIO(pano)).convert("RGB").resize((W, H), Image.LANCZOS), dtype=np.float64) / 255.0
    v = np.asarray(got["dpano_depth"].convert("L").resize((W, H), Image.BILINEAR), dtype=np.float64) / 255.0
    valid = np.asarray(got["dpano_mask"].convert("L").resize((W, H)), dtype=np.float64) > 127
    az = math.radians(args.heading) - ((np.arange(W) + 0.5) / W - 0.5) * 2.0 * math.pi   # to the right in the picture is clockwise seen from above
    el = (0.5 - (np.arange(H) + 0.5) / H) * math.pi
    AZ, EL = np.meshgrid(az, el)
    ray = np.stack([np.cos(EL) * np.cos(AZ), np.cos(EL) * np.sin(AZ), np.sin(EL)], axis=2)
    with np.errstate(divide="ignore", invalid="ignore"):
        t_floor = np.where(EL < -0.05, eye / np.sin(-EL), np.inf)
    ground = valid & (EL < math.radians(-12.0)) & (t_floor < 25.0)
    best = None
    for name, y in (("distance", t_floor[ground]), ("one_over_distance", 1.0 / t_floor[ground])):
        A = np.stack([v[ground], np.ones(int(ground.sum()))], axis=1)
        coef, *_ = np.linalg.lstsq(A, y, rcond=None)
        r2 = 1.0 - float(((y - A @ coef) ** 2).sum() / max(float(((y - y.mean()) ** 2).sum()), 1e-12))
        if best is None or r2 > best[2]:
            best = (name, coef, r2)
    name, (a, b), r2 = best
    d = a * v + b
    if name == "one_over_distance":
        d = 1.0 / np.maximum(d, 1.0 / FAR)
    d = np.clip(d, 0.5, FAR)
    d[~valid] = FAR
    gy, gx = np.gradient(d)
    edge = ((np.hypot(gx, gy) / d) > 0.08) & valid
    np.save(os.path.join(args.out, "panorama_distance.npy"), np.where(valid, d, np.inf).astype(np.float32))   # metres from the viewpoint, per pixel
    P = np.array([ox, oy, eye])[None, None, :] + ray * d[..., None]
    keep = ~edge & (P[..., 2] > -0.8)
    R["points_before_rules"] = int(keep.sum())
    if args.clear > 0.0 and args.stage:                           # the safe zone: only ground may lie on the stage
        sx, sy = [float(x) for x in args.stage.split(",")]
        on_stage = (np.hypot(P[..., 0] - sx, P[..., 1] - sy) < args.clear) & (P[..., 2] > 0.25)
        R["points_cleared_from_the_stage"] = int((keep & on_stage).sum())
        keep &= ~on_stage
    if args.far_cut > 0.0:                                        # beyond this the dome is the set
        R["points_left_to_the_dome"] = int((keep & (d >= args.far_cut)).sum())
        keep &= d < args.far_cut
    R.update({"depth_picture_is": name, "fit_on_ground_r2": round(r2, 3), "ground_pixels": int(ground.sum()),
              "floor_lands_off_by_m_median": round(float(np.median(np.abs(P[..., 2][ground]))), 3) if ground.any() else None,
              "points": int(keep.sum()), "sky_pixels": int((~valid).sum())})
    Pk, Ck = P[keep], rgb[keep]
    Sk = d[keep] * (2.0 * math.pi / W) * 0.75
    names = ["x", "y", "z", "nx", "ny", "nz", "f_dc_0", "f_dc_1", "f_dc_2", "opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
    rec = np.zeros(len(Pk), dtype=np.dtype([(k, "<f4") for k in names]))
    rec["x"], rec["y"], rec["z"] = Pk[:, 0], Pk[:, 1], Pk[:, 2]
    for j, k in enumerate(("f_dc_0", "f_dc_1", "f_dc_2")):
        rec[k] = (Ck[:, j] - 0.5) / 0.28209
    rec["opacity"] = 4.0
    for k in ("scale_0", "scale_1", "scale_2"):
        rec[k] = np.log(np.maximum(Sk, 1e-4))
    rec["rot_0"] = 1.0
    with open(os.path.join(args.out, "panorama_set.ply"), "wb") as fh:
        fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(Pk)).encode("ascii"))
        fh.write("".join("property float %s\n" % k for k in names).encode("ascii"))
        fh.write(b"end_header\n")
        fh.write(rec.tobytes())
    with open(os.path.join(args.out, "panorama_set_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("PANO DONE", flush=True)


if __name__ == "__main__":
    main()
