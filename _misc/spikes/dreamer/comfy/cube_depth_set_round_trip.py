"""Dreamer spike: depth for the cube, one face at a time, and a set built from it.

Throwaway (not shipped).  The depth estimate on the whole stitched sphere failed (two soft bubbles).  The
same estimator tied single ordinary views to the floor within centimetres.  The six cube faces, cut at
90 degrees from the finished sphere, are ordinary views that cover everything exactly once.  So: depth
per face, each tied to the floor on its own, then all put into the scene as one set of points.

    front, right, left, back   see the floor in their lower half: tied to z = 0 by a straight-line fit
    down                       sees only floor: tied the same way
    up                         sees no floor: cannot be tied, left to the dome

How well the faces agree is measured where they meet: along each shared edge two faces give a distance
for the same directions.

    python cube_depth_set_round_trip.py --url http://127.0.0.1:8199 --faces <dir with cube_front.png ...> --out <dir>
        --eye 3.0 --origin 3.899,-6.593 --heading 120.6 --stage 0,0 --clear 3.0 --far-cut 30
"""

import argparse
import io
import json
import math
import os
import sys
import time

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                       # noqa: E402
from walk_out_round_trip import axes                       # noqa: E402

N, K, FAR = 400, 0.5, 45.0
FACES = [("front", 0.0, 0.0), ("right", 90.0, 0.0), ("left", -90.0, 0.0), ("back", 180.0, 0.0), ("down", 0.0, 90.0), ("up", 0.0, -90.0)]
# shared edges between level faces: (face, its column, neighbour, the neighbour's column)
EDGES = [("front", -1, "right", 0), ("right", -1, "back", 0), ("back", -1, "left", 0), ("left", -1, "front", 0)]


def job():
    wf = {"a": {"class_type": "LoadImage", "inputs": {"image": "dreamer_cube_depth_in.png"}},
          "moge": {"class_type": "LoadMoGeModel", "inputs": {"model_name": "moge_2_vitl_normal_fp16.safetensors"}},
          "g": {"class_type": "MoGeInference", "inputs": {"moge_model": ["moge", 0], "image": ["a", 0], "resolution_level": 9, "fov_x_degrees": 90.0,
                                                          "batch_size": 4, "force_projection": True, "apply_mask": True, "refine_steps": 3}}}
    for what in ("depth", "normal_opengl", "mask"):
        wf["r_" + what] = {"class_type": "MoGeRender", "inputs": {"moge_geometry": ["g", 0], "output": what}}
        wf["s_" + what] = {"class_type": "SaveImage", "inputs": {"images": ["r_" + what, 0], "filename_prefix": "dcube_" + what}}
    return wf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--faces", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--eye", type=float, default=3.0)
    ap.add_argument("--origin", default="0,0")
    ap.add_argument("--heading", type=float, default=0.0)
    ap.add_argument("--stage", default="0,0")
    ap.add_argument("--clear", type=float, default=3.0)
    ap.add_argument("--far-cut", type=float, default=30.0)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=600.0)
    ox, oy = [float(x) for x in args.origin.split(",")]
    sx, sy = [float(x) for x in args.stage.split(",")]
    h = math.radians(args.heading)
    # the cube's own frame (x ahead, y to the right, z up) into the scene: to the right is clockwise seen from above
    M = np.array([[math.cos(h), math.sin(h), 0.0], [math.sin(h), -math.cos(h), 0.0], [0.0, 0.0, 1.0]])
    eye = np.array([ox, oy, args.eye])
    g = (np.arange(N) + 0.5) / N
    S, T = np.meshgrid(g, g)
    R = {"faces": {}, "face_width_degrees": 90.0}
    allP, allC, allS, dist, strip = [], [], [], {}, []
    for name, yaw, pitch_deg in FACES:
        t0 = time.perf_counter()
        path = os.path.join(args.faces, "cube_%s.png" % name)
        client.upload_image("dreamer_cube_depth_in.png", open(path, "rb").read())
        refs = client.wait(client.submit(job()), poll=0.25, timeout=600)
        got = {}
        for ref in refs:
            for tag in ("dcube_depth", "dcube_normal_opengl", "dcube_mask"):
                if ref.get("filename", "").startswith(tag + "_"):
                    got[tag] = Image.open(io.BytesIO(client.fetch_image(ref)))
        rgb = np.asarray(Image.open(path).convert("RGB").resize((N, N), Image.LANCZOS), dtype=np.float64) / 255.0
        v = np.asarray(got["dcube_depth"].convert("L").resize((N, N), Image.BILINEAR), dtype=np.float64) / 255.0
        valid = np.asarray(got["dcube_mask"].convert("L").resize((N, N)), dtype=np.float64) > 127
        nrm = np.asarray(got["dcube_normal_opengl"].convert("RGB").resize((N, N)), dtype=np.float64) / 127.5 - 1.0
        strip.append(np.concatenate([rgb * 255.0, np.repeat(v[..., None] * 255.0, 3, axis=2)], axis=0))
        f, r, u = [M @ a for a in axes(yaw, math.radians(pitch_deg))]
        ray = f[None, None, :] + r[None, None, :] * ((S - 0.5) / K)[..., None] + u[None, None, :] * ((0.5 - T) / K)[..., None]
        n_world_z = nrm[..., 0] * r[2] + nrm[..., 1] * u[2] - nrm[..., 2] * f[2]
        with np.errstate(divide="ignore", invalid="ignore"):
            t_floor = np.where(ray[..., 2] < -1e-4, -eye[2] / ray[..., 2], np.inf)
        ground = valid & (n_world_z > 0.85) & (t_floor < 30.0)
        info = {"seconds": None, "ground_pixels": int(ground.sum()), "sky_pixels": int((~valid).sum())}
        if int(ground.sum()) < 500:
            info.update({"tied_to_the_floor": False, "why": "no floor in this view", "points_kept": 0})
            info["seconds"] = round(time.perf_counter() - t0, 1)
            R["faces"][name] = info
            continue
        fits = {}
        for model, y in (("depth", t_floor[ground]), ("one_over_depth", 1.0 / t_floor[ground])):
            A = np.stack([v[ground], np.ones(int(ground.sum()))], axis=1)
            coef, *_ = np.linalg.lstsq(A, y, rcond=None)
            r2 = 1.0 - float(((y - A @ coef) ** 2).sum() / max(float(((y - y.mean()) ** 2).sum()), 1e-12))
            fits[model] = (coef, r2)
        model = max(fits, key=lambda k: fits[k][1])
        (a, b), r2 = fits[model]
        z = a * v + b
        if model == "one_over_depth":
            z = 1.0 / np.maximum(z, 1.0 / FAR)
        z = np.clip(z, 0.5, FAR)
        z[~valid] = FAR
        gy, gx = np.gradient(z)
        edge = ((np.hypot(gx, gy) / z) > 0.06) & valid
        P = eye[None, None, :] + ray * z[..., None]
        d = z * np.linalg.norm(ray, axis=2)                       # metres from the viewpoint
        dist[name] = np.where(valid, d, np.inf)
        np.save(os.path.join(args.out, "cube_distance_%s.npy" % name), dist[name].astype(np.float32))
        keep = ~edge & valid & (P[..., 2] > -0.6)
        before = int(keep.sum())
        on_stage = (np.hypot(P[..., 0] - sx, P[..., 1] - sy) < args.clear) & (P[..., 2] > 0.25)
        cleared = int((keep & on_stage).sum())
        keep &= ~on_stage
        far = int((keep & (d >= args.far_cut)).sum())
        keep &= d < args.far_cut
        allP.append(P[keep])
        allC.append(rgb[keep])
        allS.append((z[keep] / (K * N)) * 1.4)
        info.update({"tied_to_the_floor": True, "depth_picture_is": model, "fit_on_ground_r2": round(r2, 3),
                     "floor_lands_off_by_m_median": round(float(np.median(np.abs(P[..., 2][ground]))), 3),
                     "points_before_rules": before, "points_cleared_from_the_stage": cleared, "points_left_to_the_dome": far, "points_kept": int(keep.sum()),
                     "distance_m_median": round(float(np.median(d[valid])), 2), "seconds": round(time.perf_counter() - t0, 1)})
        R["faces"][name] = info
        with open(os.path.join(args.out, "cube_depth_set_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)

    R["where_faces_meet"] = {}
    for a, ca, b, cb in EDGES:
        if a in dist and b in dist:
            da, db = dist[a][:, ca], dist[b][:, cb]
            ok = np.isfinite(da) & np.isfinite(db) & (da < FAR * 0.95) & (db < FAR * 0.95)
            if ok.sum() > 20:
                R["where_faces_meet"]["%s_and_%s" % (a, b)] = {"distances_differ_by_share_median": round(float(np.median(np.abs(da[ok] - db[ok]) / np.minimum(da[ok], db[ok]))), 3),
                                                               "compared_pixels": int(ok.sum())}
    Image.fromarray(np.concatenate(strip, axis=1).astype(np.uint8)).save(os.path.join(args.out, "cube_depth_faces.jpg"), quality=86)
    P, C, Sz = np.concatenate(allP), np.concatenate(allC), np.concatenate(allS)
    names = ["x", "y", "z", "nx", "ny", "nz", "f_dc_0", "f_dc_1", "f_dc_2", "opacity", "scale_0", "scale_1", "scale_2", "rot_0", "rot_1", "rot_2", "rot_3"]
    rec = np.zeros(len(P), dtype=np.dtype([(k, "<f4") for k in names]))
    rec["x"], rec["y"], rec["z"] = P[:, 0], P[:, 1], P[:, 2]
    for j, k in enumerate(("f_dc_0", "f_dc_1", "f_dc_2")):
        rec[k] = (C[:, j] - 0.5) / 0.28209
    rec["opacity"] = 4.0
    for k in ("scale_0", "scale_1", "scale_2"):
        rec[k] = np.log(np.maximum(Sz, 1e-4))
    rec["rot_0"] = 1.0
    with open(os.path.join(args.out, "cube_depth_set.ply"), "wb") as fh:
        fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(P)).encode("ascii"))
        fh.write("".join("property float %s\n" % k for k in names).encode("ascii"))
        fh.write(b"end_header\n")
        fh.write(rec.tobytes())
    R["points"] = int(len(P))
    with open(os.path.join(args.out, "cube_depth_set_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("CUBE DEPTH DONE", flush=True)


if __name__ == "__main__":
    main()
