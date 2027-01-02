"""Dreamer spike, test 2a continued: sides that carry on from each other, hidden spots dreamt on the UV map, and a reshaping.  Throwaway (not shipped).

One prop, one look.  The viewport script gives, for four sides: the prop's picture and where each pixel is in the scene; and for the
prop's own UV map: where each texel is and which way it faces.  With those, a picture can be carried from one camera to another here,
knowing what each camera really sees:
  1. the front is dreamt; each next side starts from what the finished sides already show of it, and only the rest is dreamt;
  2. all sides are written into the UV map (the side that faces a texel most squarely paints it); texels no camera saw are dreamt
     directly on the UV map, the rest held;
  3. the front dream's depth (MoGe) against the prop's true depth gives a map of distances to reshape the mesh by.

    python continued_sides_round_trip.py --url ... --views <dir> --cams cams.json --out <dir> [--prop chair] [--look clay] [--weight 75]
"""

import argparse
import io
import json
import os
import sys
import time
import urllib.request

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bust_delight_round_trip import masked_soft                  # noqa: E402
from comfy_client import ComfyClient                              # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from style_weight_round_trip import N, job                       # noqa: E402
from stylised_props_round_trip import LOOKS                      # noqa: E402

PROPS = {"chair": "a plump old armchair", "table": "a small round wooden table on a turned leg with three feet"}
STEP = {25: 3, 50: 2, 75: 1, 100: 0}
ORDER = [1, 3, 2]                                                 # after the front: the two quarter turns, then the back, which then has a neighbour on each hand


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--views", required=True)
    ap.add_argument("--cams", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prop", default="chair")
    ap.add_argument("--look", default="clay")
    ap.add_argument("--weight", type=int, default=75)
    ap.add_argument("--tolerance", type=float, default=0.03, help="metres: a point is seen by a camera if that camera's picture shows a point this near it")
    ap.add_argument("--seed", type=int, default=41)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    to_img = lambda lin: Image.fromarray((np.clip(lin, 0.0, 1.0) ** (1.0 / 2.2) * 255).astype(np.uint8))
    to_lin = lambda im: (np.asarray(im.convert("RGB"), dtype=np.float64) / 255.0) ** 2.2
    cams = json.load(open(args.cams, encoding="utf-8"))
    what, style, prop = PROPS[args.prop], LOOKS[args.look], args.prop
    R = {"prop": prop, "look": args.look, "weight": args.weight, "seconds": {}}
    t0 = time.perf_counter()

    def dream(prompt, refs, start, mask, step):
        ups = {"dreamer_cs_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        ups["dreamer_cs_start.png"], ups["dreamer_cs_mask.png"] = png(start), png(mask)
        data, _t = timed_job(client, job(prompt, args.seed, names, start="dreamer_cs_start.png", start_step=step, mask="dreamer_cs_mask.png"), ups)
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))

    M, EYE, F, POS, SRC, INSIDE = [], [], [], [], [], []
    for n in range(4):
        c = cams["%s_s%d" % (prop, n)]
        m = np.array(c["matrix"], dtype=np.float64)
        M.append(np.linalg.inv(m))
        EYE.append(m[:3, 3])
        F.append(float(c["lens"]) / 36.0)
        P = np.load(os.path.join(args.views, "pos_%s_s%d.npy" % (prop, n))).astype(np.float64)
        if P.shape[0] != N:
            P = P[:: P.shape[0] // N, :: P.shape[1] // N]
        POS.append(P)
        rgba = Image.open(os.path.join(args.views, "prop_%s_s%d.png" % (prop, n))).convert("RGBA").resize((N, N), Image.LANCZOS)
        white = Image.new("RGB", (N, N), (255, 255, 255))
        white.paste(rgba, (0, 0), rgba.split()[-1])
        SRC.append(white)
        INSIDE.append((np.asarray(rgba.split()[-1]) > 127) & (P[..., 3] > 0.5))

    def seen_from(X, Nn, j, picture):
        """Colour and weight of scene points X (with facing Nn) as camera j's picture shows them; weight 0 where camera j does not see the point."""
        c = X @ M[j][:3, :3].T + M[j][:3, 3]
        z = -c[:, 2]
        ok = z > 1e-6
        col = np.floor((0.5 + F[j] * c[:, 0] / np.maximum(z, 1e-6)) * N).astype(int)
        row = np.floor((0.5 - F[j] * c[:, 1] / np.maximum(z, 1e-6)) * N).astype(int)
        ok &= (col >= 0) & (col < N) & (row >= 0) & (row < N)
        col, row = np.clip(col, 0, N - 1), np.clip(row, 0, N - 1)
        ok &= POS[j][row, col, 3] > 0.5
        ok &= np.linalg.norm(POS[j][row, col, :3] - X, axis=1) < args.tolerance
        to = EYE[j] - X
        facing = np.clip(np.sum(Nn * to / np.maximum(np.linalg.norm(to, axis=1, keepdims=True), 1e-9), axis=1), 0.0, 1.0)
        return picture[row, col], np.where(ok, facing, 0.0)

    def facing_of(P, eye, inside):
        """Which way each pixel's surface faces, from how its scene position changes across the picture."""
        gy, gx = np.gradient(P[..., :3], axis=0), np.gradient(P[..., :3], axis=1)
        n = np.cross(gx, gy)
        n /= np.maximum(np.linalg.norm(n, axis=2, keepdims=True), 1e-12)
        flip = np.sum(n * (eye - P[..., :3]), axis=2) < 0
        n[flip] *= -1.0
        return np.where(inside[..., None], n, 0.0)

    hold = lambda m: Image.fromarray(np.where(m, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB")
    # 1. the front, then each next side carried on from the finished ones
    TEX = {0: dream("The picture shows %s, an existing 3D model. Remake its surface as %s, as if this very object had been made that way. Keep its shape, its outline, "
                    "its size and its place exactly. Plain white background." % (what, style), [SRC[0]], SRC[0], hold(INSIDE[0]), STEP[args.weight])}
    carried_share, starts = {}, {}
    for i in ORDER:
        X, Nn = POS[i][..., :3].reshape(-1, 3), facing_of(POS[i], EYE[i], INSIDE[i]).reshape(-1, 3)
        acc, wsum, best = np.zeros((N * N, 3)), np.zeros(N * N), np.zeros(N * N)
        for j in TEX:
            c, w = seen_from(X, Nn, j, to_lin(TEX[j]))
            acc += c * (w ** 2)[:, None]
            wsum += w ** 2
            best = np.maximum(best, w)
        well = (best.reshape(N, N) > 0.35) & INSIDE[i]
        well = np.asarray(Image.fromarray((well * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(5))) > 127     # seams are redreamt, not held
        carried = np.where(well[..., None], (acc / np.maximum(wsum, 1e-9)[:, None]).reshape(N, N, 3), to_lin(SRC[i]))
        start = to_img(carried)
        starts[i] = start
        carried_share[i] = round(float(well.sum()) / max(float(INSIDE[i].sum()), 1.0), 3)
        TEX[i] = dream("The first picture shows %s, an existing 3D model, seen from another side. Part of its surface has already been remade as %s; the rest is still "
                       "the plain original. The second picture shows the same remade object from its front. Remake the plain parts so that the whole object is made "
                       "the same way: the patches, colours and marks carry on from the finished parts across their edges. Keep its shape, its outline, its size and its "
                       "place exactly. Plain white background." % (what, style), [start, TEX[0]], start, hold(INSIDE[i] & ~well), STEP[args.weight])
    for n in range(4):
        TEX[n].save(os.path.join(args.out, "side_%d.png" % n))
    sheet = Image.new("RGB", (388 * 4 - 4, 388 * 3 - 4), (255, 255, 255))
    for n in range(4):
        sheet.paste(SRC[n].resize((384, 384), Image.LANCZOS), (n * 388, 0))
        sheet.paste((starts.get(n) or SRC[n]).resize((384, 384), Image.LANCZOS), (n * 388, 388))
        sheet.paste(TEX[n].resize((384, 384), Image.LANCZOS), (n * 388, 776))
    sheet.save(os.path.join(args.out, "sides.jpg"), quality=90)
    R["carried_from_finished_sides"] = carried_share
    R["seconds"]["sides"] = round(time.perf_counter() - t0, 1)

    # 2. onto the UV map, and the texels no camera saw dreamt there
    t1 = time.perf_counter()
    UP, UN = np.load(os.path.join(args.views, "uv_pos_%s.npy" % prop)).astype(np.float64), np.load(os.path.join(args.views, "uv_nrm_%s.npy" % prop)).astype(np.float64)
    U = UP.shape[0]
    nl = np.linalg.norm(UN[..., :3], axis=2)
    valid = nl > 0.5
    X, Nn = UP[..., :3].reshape(-1, 3), (UN[..., :3] / np.maximum(nl, 1e-9)[..., None]).reshape(-1, 3)
    acc, wsum, best = np.zeros((U * U, 3)), np.zeros(U * U), np.zeros(U * U)
    for j in range(4):
        c, w = seen_from(X, Nn, j, to_lin(TEX[j]))
        acc += c * (w ** 4)[:, None]
        wsum += w ** 4
        best = np.maximum(best, w)
    covered = (best.reshape(U, U) > 0.15) & valid
    tex = np.where(covered[..., None], (acc / np.maximum(wsum, 1e-12)[:, None]).reshape(U, U, 3), 0.0)
    hidden = valid & ~covered
    R["uv"] = {"texels_of_the_thing": int(valid.sum()), "seen_by_a_camera": round(float(covered.sum()) / max(float(valid.sum()), 1.0), 3),
               "seen_by_none": round(float(hidden.sum()) / max(float(valid.sum()), 1.0), 3)}
    spread = masked_soft(tex, covered, 14)                        # nearby seen colour, to start the unseen texels from
    bleed = lambda t: np.where(valid[..., None], t, masked_soft(t, valid, 6))      # colour carried a little past each island's edge, against dark seams
    before = np.where(hidden[..., None], 0.18, tex)
    to_img(bleed(before)).save(os.path.join(args.out, "uv_seen_only.png"))
    start_uv = to_img(np.where(valid[..., None], np.where(hidden[..., None], spread, tex), 0.0))
    mask_uv = Image.fromarray(np.where(hidden, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB")
    filled = dream("The first picture is the flattened texture sheet of %s made as %s: the pieces of its surface laid out flat on black. Some places on the pieces are "
                   "smeared and unfinished. Finish those places with the same material, so that the patches, colours and marks carry on from what is around them. "
                   "The second picture shows the finished object. Keep everything else, and the black between the pieces, exactly." % (what, style),
                   [start_uv, TEX[0]], start_uv.resize((N, N), Image.LANCZOS), mask_uv.resize((N, N), Image.LANCZOS), 0)
    fl = to_lin(filled.resize((U, U), Image.LANCZOS))
    after = np.where(hidden[..., None], fl, tex)
    to_img(bleed(after)).save(os.path.join(args.out, "uv_filled.png"))
    to_img(bleed(np.where(hidden[..., None], spread, tex))).save(os.path.join(args.out, "uv_spread_only.png"))
    strip = Image.new("RGB", (512 * 3 + 8, 512), (0, 0, 0))
    for i, nm in enumerate(("uv_seen_only.png", "uv_spread_only.png", "uv_filled.png")):
        strip.paste(Image.open(os.path.join(args.out, nm)).resize((512, 512), Image.LANCZOS), (i * 516, 0))
    strip.save(os.path.join(args.out, "uv_steps.jpg"), quality=90)
    R["seconds"]["uv"] = round(time.perf_counter() - t1, 1)

    # 3. a map of distances to reshape the mesh by: the front dream's depth against the true depth
    t2 = time.perf_counter()
    try:
        fov = float(np.degrees(2.0 * np.arctan(0.5 / F[0])))

        def depth_of(im):
            wf = {"a": {"class_type": "LoadImage", "inputs": {"image": "dreamer_cs_depth_in.png"}},
                  "moge": {"class_type": "LoadMoGeModel", "inputs": {"model_name": "moge_2_vitl_normal_fp16.safetensors"}},
                  "g": {"class_type": "MoGeInference", "inputs": {"moge_model": ["moge", 0], "image": ["a", 0], "resolution_level": 9, "fov_x_degrees": fov,
                                                                  "batch_size": 4, "force_projection": True, "apply_mask": True, "refine_steps": 3}},
                  "r": {"class_type": "MoGeRender", "inputs": {"moge_geometry": ["g", 0], "output": "depth"}},
                  "s": {"class_type": "SaveImage", "inputs": {"images": ["r", 0], "filename_prefix": "dcs_depth"}}}
            data, _t = timed_job(client, wf, {"dreamer_cs_depth_in.png": png(im)})
            return np.asarray(Image.open(io.BytesIO(data)).convert("L").resize((N, N), Image.BILINEAR), dtype=np.float64) / 255.0

        c = POS[0][..., :3] @ M[0][:3, :3].T + M[0][:3, 3]
        true = -c[..., 2]
        m = np.asarray(Image.fromarray((INSIDE[0] * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(7))) > 127

        def fitted(d):
            A = np.stack([d[m], np.ones(int(m.sum()))], 1)
            k, _res, _rk, _sv = np.linalg.lstsq(A, true[m], rcond=None)
            return d * k[0] + k[1]

        d_src, d_new = fitted(depth_of(SRC[0])), fitted(depth_of(TEX[0]))
        noise = (d_src - true)[m]
        delta = np.where(m, d_new - d_src, 0.0)                    # the same estimator on both pictures: what it gets wrong about the prop mostly cancels
        delta = np.clip(masked_soft(delta, m, 3), -0.08, 0.08) * m
        np.save(os.path.join(args.out, "reshape_delta.npy"), delta.astype(np.float32))
        pic = np.clip(0.5 + delta / 0.16, 0.0, 1.0)
        Image.fromarray((np.where(m, pic, 1.0) * 255).astype(np.uint8)).save(os.path.join(args.out, "reshape_delta.png"))
        R["reshape"] = {"estimator_against_true_depth_rms_m": round(float(np.sqrt((noise ** 2).mean())), 4),
                        "dream_against_source_rms_m": round(float(np.sqrt((delta[m] ** 2).mean())), 4), "largest_m": round(float(np.abs(delta).max()), 4)}
    except Exception as e:                                        # the reshaping is an extra: the textures stand without it
        R["reshape"] = {"failed": repr(e)[:300]}
    R["seconds"]["reshape"] = round(time.perf_counter() - t2, 1)
    try:                                                          # is a material estimator (texture to height, normal, roughness) installed here?
        info = json.loads(urllib.request.urlopen(args.url + "/object_info", timeout=30).read())
        R["material_nodes_installed"] = sorted(k for k in info if any(w in k.lower() for w in ("tatami", "material", "pbr")))[:20]
    except Exception:
        pass
    json.dump(R, open(os.path.join(args.out, "continued_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("CONTINUED DONE", flush=True)


if __name__ == "__main__":
    main()
