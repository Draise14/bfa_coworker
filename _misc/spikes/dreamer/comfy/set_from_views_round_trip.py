"""Dreamer spike: the surroundings as one set, built from the dream cameras' own backgrounds.

Throwaway (not shipped).  The six-camera poke left six dreams of the same scene, one per side.  Each
shows the forest behind the gnome.  Here each dream gets a depth estimate (MoGe), the gnome and
boulder are masked out (BiRefNet), and what is left is put into the scene at its depth, as points with
the dream's colours, written as one Gaussian-splat file in the scene's own coordinates.

Nothing is generated: every point is a pixel of a dream, standing where that dream's camera saw it.
So from a dream camera the set is the dream's background by construction.

The depth picture is only relative (0..1).  It is tied to the scene with the floor: the blockout's
floor is the plane z = 0, the dream keeps the ground there, so for every ground pixel the true
distance is known.  A straight-line fit on those pixels gives the scale for the whole picture.

To keep six views from piling up on each other, each view only supplies the slice of the surroundings
on the far side of the centre from its camera; the ground close to the centre comes from view 0 alone.

    python set_from_views_round_trip.py --url http://127.0.0.1:8199 --dreams <dir with dream_0..5.png> --out <dir>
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

RING_R, RING_Z, TARGET = 7.66, 3.0, np.array([0.0, 0.0, 1.55])
K = 50.0 / 36.0                                            # the dream cameras: 50 mm lens, 36 mm sensor, square picture
N = 512
FAR = 45.0


def camera(i, views):
    a = math.radians(360.0 * i / views - 59.4)
    pos = np.array([math.cos(a) * RING_R, math.sin(a) * RING_R, RING_Z])
    fwd = (TARGET - pos) / np.linalg.norm(TARGET - pos)
    right = np.cross(fwd, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    return pos, right, np.cross(right, fwd), fwd


def job(fov):
    wf = {"a": {"class_type": "LoadImage", "inputs": {"image": "dreamer_set_in.png"}},
          "bgm": {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": "birefnet.safetensors"}},
          "m": {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["bgm", 0], "image": ["a", 0]}},
          "mi": {"class_type": "MaskToImage", "inputs": {"mask": ["m", 0]}},
          "s_subject": {"class_type": "SaveImage", "inputs": {"images": ["mi", 0], "filename_prefix": "dset_subject"}},
          "moge": {"class_type": "LoadMoGeModel", "inputs": {"model_name": "moge_2_vitl_normal_fp16.safetensors"}},
          "g": {"class_type": "MoGeInference", "inputs": {"moge_model": ["moge", 0], "image": ["a", 0], "resolution_level": 9, "fov_x_degrees": fov,
                                                          "batch_size": 4, "force_projection": True, "apply_mask": True, "refine_steps": 3}}}
    for what in ("depth", "normal_opengl", "mask"):
        wf["r_" + what] = {"class_type": "MoGeRender", "inputs": {"moge_geometry": ["g", 0], "output": what}}
        wf["s_" + what] = {"class_type": "SaveImage", "inputs": {"images": ["r_" + what, 0], "filename_prefix": "dset_" + what}}
    return wf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--dreams", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--views", type=int, default=6)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=600.0)
    fov = math.degrees(2.0 * math.atan(0.5 / K))
    R = {"views": {}, "fov_degrees": round(fov, 2)}
    g = (np.arange(N) + 0.5) / N
    U, V = np.meshgrid(g, g)
    allP, allC, allS = [], [], []
    for i in range(args.views):
        t0 = time.perf_counter()
        path = os.path.join(args.dreams, "dream_%d.png" % i)
        client.upload_image("dreamer_set_in.png", open(path, "rb").read())
        refs = client.wait(client.submit(job(fov)), poll=0.25, timeout=600)
        got = {}
        for ref in refs:
            for tag in ("dset_subject", "dset_depth", "dset_normal_opengl", "dset_mask"):
                if ref.get("filename", "").startswith(tag + "_"):
                    got[tag] = Image.open(io.BytesIO(client.fetch_image(ref)))
        rgb = np.asarray(Image.open(path).convert("RGB").resize((N, N), Image.LANCZOS), dtype=np.float64) / 255.0
        v = np.asarray(got["dset_depth"].convert("L").resize((N, N), Image.BILINEAR), dtype=np.float64) / 255.0
        valid = np.asarray(got["dset_mask"].convert("L").resize((N, N)), dtype=np.float64) > 127
        subject = np.asarray(got["dset_subject"].convert("L").resize((N, N)).filter(ImageFilter.MaxFilter(13)), dtype=np.float64) > 100
        nrm = np.asarray(got["dset_normal_opengl"].convert("RGB").resize((N, N)), dtype=np.float64) / 127.5 - 1.0
        pos, right, up, fwd = camera(i, args.views)
        ray = fwd[None, None, :] + right[None, None, :] * ((U - 0.5) / K)[..., None] + up[None, None, :] * ((0.5 - V) / K)[..., None]
        n_world_z = nrm[..., 0] * right[2] + nrm[..., 1] * up[2] - nrm[..., 2] * fwd[2]
        with np.errstate(divide="ignore", invalid="ignore"):
            t_floor = np.where(ray[..., 2] < -1e-4, -pos[2] / ray[..., 2], np.inf)     # depth at which this pixel's ray meets z = 0
        ground = valid & ~subject & (n_world_z > 0.85) & (t_floor < 30.0)
        fits = {}
        for name, y in (("depth", t_floor[ground]), ("one_over_depth", 1.0 / t_floor[ground])):
            A = np.stack([v[ground], np.ones(int(ground.sum()))], axis=1)
            coef, *_ = np.linalg.lstsq(A, y, rcond=None)
            r2 = 1.0 - float(((y - A @ coef) ** 2).sum() / max(float(((y - y.mean()) ** 2).sum()), 1e-12))
            fits[name] = (coef, r2)
        model = max(fits, key=lambda k: fits[k][1])
        (a, b), r2 = fits[model]
        z = a * v + b
        if model == "one_over_depth":
            z = 1.0 / np.maximum(z, 1.0 / FAR)
        z = np.clip(z, 0.5, FAR)
        z[~valid] = FAR                                           # sky: a far shell
        gy, gx = np.gradient(z)
        edge = (np.hypot(gx, gy) / z) > 0.06                      # a jump in depth: no surface there
        P = pos[None, None, :] + ray * z[..., None]
        floor_miss = float(np.median(np.abs(P[..., 2][ground]))) if ground.any() else None
        r = np.hypot(P[..., 0], P[..., 1])
        far_dir = -pos[:2] / np.linalg.norm(pos[:2])
        with np.errstate(invalid="ignore"):
            cosang = (P[..., 0] * far_dir[0] + P[..., 1] * far_dir[1]) / np.maximum(r, 1e-6)
        half = math.pi / args.views
        slice_ = (r > 2.5) & (cosang > math.cos(half))
        if i == 0:
            slice_ |= r <= 2.5
        keep = slice_ & ~subject & ~(edge & valid) & (P[..., 2] > -0.6)
        allP.append(P[keep])
        allC.append(rgb[keep])
        allS.append((z[keep] / (K * N)) * 1.4)                    # a pixel's footprint at that depth, a little larger so neighbours touch
        R["views"][str(i)] = {"seconds": round(time.perf_counter() - t0, 1), "depth_picture_is": model, "fit_on_ground_r2": round(r2, 3),
                              "ground_pixels": int(ground.sum()), "floor_lands_off_by_m_median": None if floor_miss is None else round(floor_miss, 3),
                              "points_kept": int(keep.sum()), "sky_pixels": int((~valid).sum())}
        with open(os.path.join(args.out, "set_from_views_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)
    P, C, S = np.concatenate(allP), np.concatenate(allC), np.concatenate(allS)
    n = len(P)
    names = ["x", "y", "z", "nx", "ny", "nz", "f_dc_0", "f_dc_1", "f_dc_2", "opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
    rec = np.zeros(n, dtype=np.dtype([(k, "<f4") for k in names]))
    rec["x"], rec["y"], rec["z"] = P[:, 0], P[:, 1], P[:, 2]
    for j, k in enumerate(("f_dc_0", "f_dc_1", "f_dc_2")):
        rec[k] = (C[:, j] - 0.5) / 0.28209
    rec["opacity"] = 4.0
    for k in ("scale_0", "scale_1", "scale_2"):
        rec[k] = np.log(np.maximum(S, 1e-4))
    rec["rot_0"] = 1.0
    with open(os.path.join(args.out, "forest_set.ply"), "wb") as fh:
        fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % n).encode("ascii"))
        fh.write("".join("property float %s\n" % k for k in names).encode("ascii"))
        fh.write(b"end_header\n")
        fh.write(rec.tobytes())
    R["points"] = n
    R["furthest_from_centre_m"] = round(float(np.hypot(P[:, 0], P[:, 1]).max()), 1)
    with open(os.path.join(args.out, "set_from_views_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)


if __name__ == "__main__":
    main()
