"""Dreamer spike: the surroundings as a set, second build.

Throwaway (not shipped).  Changes against ``set_from_views_round_trip.py``:

1. **Clean plates.**  Every dream is first redrawn without the gnome and boulder (klein), so no view
   has a hole where they stood.
2. **A second layer.**  Each plate is redrawn once more without its nearest tree trunks.  Its points
   are kept only where they lie well behind the first layer: forest behind the trees.
   The shapes of the first layer are read from the dream itself and only coloured from the plate.
3. **The dream camera keeps its whole frame.**  View 0 is used complete, so through the dream camera
   the set is that plate.  The other views only add what view 0 cannot see: what lies outside its
   frame, or behind its surfaces.
4. **A ground disc** in the dreams' ground colour under everything (45 cm under: nearer, its large
   points rose through the painted ground and hid it).

    python set_v2_round_trip.py --url http://127.0.0.1:8199 --dreams <dir with dream_0..5.png> --out <dir>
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
from set_from_views_round_trip import camera, job, K, N, FAR   # noqa: E402

NO_SUBJECT = ("Remove the gnome statue and the boulder he sits on, with its mushrooms, from this picture. Keep everything else exactly the same: "
              "the same trees in the same places, the same ground, leaves, light and painting style. Where they were, show the empty forest floor "
              "with fallen leaves and short grass, and the misty forest behind.")
NO_NEAR_TREES = ("Remove the big tree trunks that stand closest to the viewer from this picture. Keep everything else exactly the same: the same ground, "
                 "light and painting style. Where they were, show what is behind them: more of the misty forest with smaller trees further away, and the forest floor.")
BEHIND = 1.0                                               # metres: "well behind"


def layer(client, png, i, views, colours=None):
    """Depth for one picture of view i, tied to the scene by the floor.  Returns points and what is known about them.

    ``colours``: a clean plate of the same view.  Then the shapes come from ``png`` (the dream itself,
    which the estimator reads better than an empty clearing: the first try on the empty plate of view 0
    took the ground for a wall), the colours from the plate, and where the gnome and boulder stood
    the depth is filled in with the floor, or with what stands behind in that row of the picture.
    """
    client.upload_image("dreamer_set_in.png", png)
    fov = math.degrees(2.0 * math.atan(0.5 / K))
    refs = client.wait(client.submit(job(fov)), poll=0.25, timeout=600)
    got = {}
    for ref in refs:
        for tag in ("dset_depth", "dset_normal_opengl", "dset_mask", "dset_subject"):
            if ref.get("filename", "").startswith(tag + "_"):
                got[tag] = Image.open(io.BytesIO(client.fetch_image(ref)))
    rgb = np.asarray(Image.open(io.BytesIO(colours or png)).convert("RGB").resize((N, N), Image.LANCZOS), dtype=np.float64) / 255.0
    subject = np.zeros((N, N), dtype=bool)
    if colours is not None:
        subject = np.asarray(got["dset_subject"].convert("L").resize((N, N)).filter(ImageFilter.MaxFilter(13)), dtype=np.float64) > 100
    v = np.asarray(got["dset_depth"].convert("L").resize((N, N), Image.BILINEAR), dtype=np.float64) / 255.0
    valid = np.asarray(got["dset_mask"].convert("L").resize((N, N)), dtype=np.float64) > 127
    nrm = np.asarray(got["dset_normal_opengl"].convert("RGB").resize((N, N)), dtype=np.float64) / 127.5 - 1.0
    pos, right, up, fwd = camera(i, views)
    g = (np.arange(N) + 0.5) / N
    U, V = np.meshgrid(g, g)
    ray = fwd[None, None, :] + right[None, None, :] * ((U - 0.5) / K)[..., None] + up[None, None, :] * ((0.5 - V) / K)[..., None]
    n_world_z = nrm[..., 0] * right[2] + nrm[..., 1] * up[2] - nrm[..., 2] * fwd[2]
    with np.errstate(divide="ignore", invalid="ignore"):
        t_floor = np.where(ray[..., 2] < -1e-4, -pos[2] / ray[..., 2], np.inf)
    ground, ground_by = valid & ~subject & (n_world_z > 0.85) & (t_floor < 30.0), "surface facing up"
    if ground.sum() < 3000:                                        # the estimator did not see a floor: take the bottom of the picture for one
        ground, ground_by = valid & ~subject & (V > 0.78) & (t_floor < 30.0), "bottom rows of the picture"
    best = None
    for name, y in (("depth", t_floor[ground]), ("one_over_depth", 1.0 / t_floor[ground])):
        A = np.stack([v[ground], np.ones(int(ground.sum()))], axis=1)
        coef, *_ = np.linalg.lstsq(A, y, rcond=None)
        r2 = 1.0 - float(((y - A @ coef) ** 2).sum() / max(float(((y - y.mean()) ** 2).sum()), 1e-12))
        if best is None or r2 > best[2]:
            best = (name, coef, r2)
    name, (a, b), r2 = best
    z = a * v + b
    if name == "one_over_depth":
        z = 1.0 / np.maximum(z, 1.0 / FAR)
    z = np.clip(z, 0.5, FAR)
    z[~valid] = FAR
    if subject.any():
        behind = np.where(subject | ~valid, np.nan, z)
        with np.errstate(all="ignore"):
            row = np.nanmedian(behind, axis=1)
        row = np.where(np.isfinite(row), row, FAR)
        z = np.where(subject, np.minimum(t_floor, row[:, None]), z)
    gy, gx = np.gradient(z)
    edge = ((np.hypot(gx, gy) / z) > 0.06) & valid & ~subject
    P = pos[None, None, :] + ray * z[..., None]
    ground_colour = np.median(rgb[ground], axis=0) if ground.any() else np.array([0.45, 0.5, 0.4])
    return {"P": P, "z": z, "rgb": rgb, "edge": edge, "ground": ground, "ground_colour": ground_colour,
            "info": {"depth_picture_is": name, "fit_on_ground_r2": round(r2, 3), "ground_found_by": ground_by, "ground_pixels": int(ground.sum()),
                     "floor_lands_off_by_m_median": round(float(np.median(np.abs(P[..., 2][ground]))), 3) if ground.any() else None}}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--dreams", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--views", type=int, default=6)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=600.0)
    R = {"views": {}}
    layers = []
    for i in range(args.views):
        t0 = time.perf_counter()
        src = open(os.path.join(args.dreams, "dream_%d.png" % i), "rb").read()
        p1, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, 11, ["dreamer_set_k.png"], 1024, 1024, NO_SUBJECT), {"dreamer_set_k.png": src})
        p2, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, 11, ["dreamer_set_k.png"], 1024, 1024, NO_NEAR_TREES), {"dreamer_set_k.png": p1})
        for tag, data in (("plate", p1), ("behind", p2)):
            with open(os.path.join(args.out, "%s_%d.png" % (tag, i)), "wb") as fh:
                fh.write(data)
        t1 = time.perf_counter()
        a, b = layer(client, src, i, args.views, colours=p1), layer(client, p2, i, args.views)
        layers.append((a, b))
        R["views"][str(i)] = {"plates_seconds": round(t1 - t0, 1), "depth_seconds": round(time.perf_counter() - t1, 1), "front": a["info"], "behind": b["info"]}
        with open(os.path.join(args.out, "set_v2_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)

    pos0, right0, up0, fwd0 = camera(0, args.views)
    z0 = layers[0][0]["z"]
    allP, allC, allS = [], [], []

    def add(P, rgb, z, keep, count_key, i):
        allP.append(P[keep])
        allC.append(rgb[keep])
        allS.append((z[keep] / (K * N)) * 1.4)
        R["views"][str(i)][count_key] = int(keep.sum())

    for i, (a, b) in enumerate(layers):
        behind = (b["z"] > a["z"] + BEHIND) & ~b["edge"]
        if b["info"]["fit_on_ground_r2"] < 0.9 or b["info"]["ground_pixels"] < 3000:      # a layer that cannot be tied to the floor is left out
            behind &= False
            R["views"][str(i)]["behind_left_out"] = True
        front = ~a["edge"]
        if a["info"]["ground_pixels"] < 3000:                      # no floor to tie this view to: its points would land anywhere
            front &= False
            R["views"][str(i)]["front_left_out"] = True
        for lay, base, key in ((a, front, "points_front"), (b, behind, "points_behind")):
            P = lay["P"]
            keep = base & (P[..., 2] > -0.6)
            if i > 0:                                             # only what the dream camera cannot see
                d = P - pos0
                zc = d @ fwd0
                with np.errstate(divide="ignore", invalid="ignore"):
                    u = 0.5 + K * (d @ right0) / zc
                    w = 0.5 - K * (d @ up0) / zc
                inside = (zc > 0.1) & (u >= 0) & (u < 1) & (w >= 0) & (w < 1)
                ui, wi = np.clip((u * N).astype(int), 0, N - 1), np.clip((w * N).astype(int), 0, N - 1)
                hidden = inside & (zc > z0[wi, ui] + BEHIND)
                r = np.hypot(P[..., 0], P[..., 1])
                pos = camera(i, args.views)[0]
                far_dir = -pos[:2] / np.linalg.norm(pos[:2])
                cosang = (P[..., 0] * far_dir[0] + P[..., 1] * far_dir[1]) / np.maximum(r, 1e-6)
                outside = ~inside & (r > 2.5) & (cosang > math.cos(math.radians(40.0)))
                keep &= hidden | outside
            add(P, lay["rgb"], lay["z"], keep, key, i)

    # a ground disc under everything, in the dreams' ground colour
    col = np.median(np.array([a["ground_colour"] for a, _b in layers]), axis=0)
    step = 0.45
    gx, gy = np.meshgrid(np.arange(-FAR, FAR, step), np.arange(-FAR, FAR, step))
    disc = np.hypot(gx, gy) < FAR
    D = np.stack([gx[disc], gy[disc], np.full(int(disc.sum()), -0.45)], axis=1)
    rng = np.random.default_rng(3)
    allP.append(D)
    allC.append(np.clip(col[None, :] + rng.normal(0.0, 0.025, (len(D), 1)), 0.0, 1.0))
    allS.append(np.full(len(D), step * 0.75))
    R["ground_disc_points"], R["ground_colour"] = int(len(D)), [round(float(x), 3) for x in col]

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
    with open(os.path.join(args.out, "forest_set_v2.ply"), "wb") as fh:
        fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % n).encode("ascii"))
        fh.write("".join("property float %s\n" % k for k in names).encode("ascii"))
        fh.write(b"end_header\n")
        fh.write(rec.tobytes())
    R["points"] = n
    with open(os.path.join(args.out, "set_v2_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("SET V2 DONE", flush=True)


if __name__ == "__main__":
    main()
