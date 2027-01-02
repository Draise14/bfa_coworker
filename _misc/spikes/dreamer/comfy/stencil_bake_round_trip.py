"""Dreamer spike, test 2a with the texture as the carrier: capture an angle, dream on it, write it to the texture, next angle.  Throwaway (not shipped).

The maintainer's procedure.  Six cameras stand round the prop, tilted 45 degrees (three above, three below).  For each in turn:
  capture  the prop as the texture so far shows it from that camera (finished texels in their dreamt colour, the rest plain);
  dream    only what is still plain, the finished part held;
  write    the dream into the UV texture through a stencil: a texel is written once, by the first camera whose picture shows that very
           texel (the camera's UV pass at the texel's pixel names it) and that it faces squarely enough.
Texels that no camera reached are then dreamt on the UV map itself, with the stencil's remainder as the mask.

    python stencil_bake_round_trip.py --url ... --views <dir> --cams cams.json --out <dir> [--prop chair] [--look clay] [--weight 75]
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
from bust_delight_round_trip import masked_soft                  # noqa: E402
from comfy_client import ComfyClient                              # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from style_weight_round_trip import N, job                       # noqa: E402
from stylised_props_round_trip import LOOKS                      # noqa: E402

PROPS = {"chair": "a plump old armchair", "table": "a small round wooden table on a turned leg with three feet"}
STEP = {25: 3, 50: 2, 75: 1, 100: 0}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--views", required=True)
    ap.add_argument("--cams", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prop", default="chair")
    ap.add_argument("--look", default="clay")
    ap.add_argument("--weight", type=int, default=75)
    ap.add_argument("--sides", type=int, default=6)
    ap.add_argument("--square", type=float, default=0.3, help="how squarely a camera must face a texel to be the one that writes it")
    ap.add_argument("--texels", type=float, default=3.0, help="how near the camera's pixel must be to the texel, in texels, to count as showing it")
    ap.add_argument("--no-reference", action="store_true", help="later angles get no second picture: only the capture with the texture so far, and words")
    ap.add_argument("--seed", type=int, default=41)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    to_img = lambda lin: Image.fromarray((np.clip(lin, 0.0, 1.0) ** (1.0 / 2.2) * 255).astype(np.uint8))
    to_lin = lambda im: (np.asarray(im.convert("RGB"), dtype=np.float64) / 255.0) ** 2.2
    cams = json.load(open(args.cams, encoding="utf-8"))
    what, style, prop = PROPS[args.prop], LOOKS[args.look], args.prop
    R = {"prop": prop, "look": args.look, "weight": args.weight, "seconds": {}, "cameras": []}
    t0 = time.perf_counter()

    def dream(prompt, refs, start, mask, step):
        ups = {"dreamer_sb_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        ups["dreamer_sb_start.png"], ups["dreamer_sb_mask.png"] = png(start), png(mask)
        data, _t = timed_job(client, job(prompt, args.seed, names, start="dreamer_sb_start.png", start_step=step, mask="dreamer_sb_mask.png"), ups)
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))

    UP, UN = np.load(os.path.join(args.views, "uv_pos_%s.npy" % prop)).astype(np.float64), np.load(os.path.join(args.views, "uv_nrm_%s.npy" % prop)).astype(np.float64)
    U = UP.shape[0]
    nl = np.linalg.norm(UN[..., :3], axis=2)
    valid = nl > 0.5
    X, Nn = UP[..., :3].reshape(-1, 3), (UN[..., :3] / np.maximum(nl, 1e-9)[..., None]).reshape(-1, 3)
    gu, gv = np.meshgrid((np.arange(U) + 0.5) / U, 1.0 - (np.arange(U) + 0.5) / U)      # each texel's own place on the UV map (top row first)
    TEX, DONE = np.zeros((U, U, 3)), np.zeros((U, U), dtype=bool)
    hold = lambda m: Image.fromarray(np.where(m, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB")
    first, rows3, cam_data = None, [], []
    for n in range(args.sides):
        c = cams["%s_s%d" % (prop, n)]
        m = np.array(c["matrix"], dtype=np.float64)
        Mi, eye, f = np.linalg.inv(m), m[:3, 3], float(c["lens"]) / 36.0
        Q = np.load(os.path.join(args.views, "uvp_%s_s%d.npy" % (prop, n))).astype(np.float64)       # for each pixel: which texel it shows
        rgba = Image.open(os.path.join(args.views, "prop_%s_s%d.png" % (prop, n))).convert("RGBA").resize((N, N), Image.LANCZOS)
        inside = (np.asarray(rgba.split()[-1]) > 127) & (Q[..., 3] > 0.5)
        src = Image.new("RGB", (N, N), (255, 255, 255))
        src.paste(rgba, (0, 0), rgba.split()[-1])
        # capture: the prop as the texture so far shows it from here
        tc = np.clip((Q[..., 0] * U).astype(int), 0, U - 1)
        tr = np.clip(((1.0 - Q[..., 1]) * U).astype(int), 0, U - 1)
        fin = inside & DONE[tr, tc]
        fin = np.asarray(Image.fromarray((fin * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(5))) > 127        # the edge of the finished part is dreamt again, not frozen
        start = to_img(np.where(fin[..., None], TEX[tr, tc], to_lin(src)))
        # dream: only what is still plain
        if first is None:
            pic = dream("The picture shows %s, an existing 3D model, in soft even light. Remake its surface as %s, as if this very object had been made that way, in the "
                        "same soft even light with no cast shadows. Keep its shape, its outline, its size and its place exactly. Plain white background." % (what, style),
                        [src], src, hold(inside), STEP[args.weight])
            first = pic
        elif args.no_reference:                                  # the maintainer's finding: a second picture from another side is copied, not turned
            pic = dream("The picture shows %s, an existing 3D model, seen from this side. Part of its surface has already been remade as %s; the rest is still the plain "
                        "original. Remake the plain parts in the same way, as this side of the object really looks from here: new patches, colours and marks of the same "
                        "kind, carrying on from the finished parts across their edges, in the same soft even light with no cast shadows. Keep its shape, its outline, its "
                        "size and its place exactly. Plain white background." % (what, style), [start], start, hold(inside & ~fin), STEP[args.weight])
        else:
            pic = dream("The first picture shows %s, an existing 3D model, seen from another side. Part of its surface has already been remade as %s; the rest is still the "
                        "plain original. The second picture shows the same remade object from another side. Remake the plain parts so that the whole object is made the "
                        "same way: the patches, colours and marks carry on from the finished parts across their edges, in the same soft even light with no cast shadows. "
                        "Keep its shape, its outline, its size and its place exactly. Plain white background." % (what, style),
                        [start, first], start, hold(inside & ~fin), STEP[args.weight])
        P = to_lin(pic)
        # write: through the stencil, each texel once
        cc = X @ Mi[:3, :3].T + Mi[:3, 3]
        z = -cc[:, 2]
        col = np.floor((0.5 + f * cc[:, 0] / np.maximum(z, 1e-6)) * N).astype(int)
        row = np.floor((0.5 - f * cc[:, 1] / np.maximum(z, 1e-6)) * N).astype(int)
        ok = (z > 1e-6) & (col >= 0) & (col < N) & (row >= 0) & (row < N)
        col, row = np.clip(col, 0, N - 1), np.clip(row, 0, N - 1)
        same = np.hypot(Q[row, col, 0] - gu.reshape(-1), Q[row, col, 1] - gv.reshape(-1)) * U < args.texels
        to = eye - X
        facing = np.sum(Nn * to / np.maximum(np.linalg.norm(to, axis=1, keepdims=True), 1e-9), axis=1)
        shows = (ok & inside[row, col] & same & valid.reshape(-1)).reshape(U, U)
        facing = facing.reshape(U, U)
        cam_data.append((P, row.reshape(U, U), col.reshape(U, U), shows, facing))
        write = shows & (facing > args.square) & ~DONE
        TEX[write] = P[row.reshape(U, U)[write], col.reshape(U, U)[write]]
        DONE |= write
        R["cameras"].append({"camera": n, "already_finished_in_its_picture": round(float(fin.sum()) / max(float(inside.sum()), 1.0), 3),
                             "texels_written": int(write.sum()), "texture_finished_after": round(float(DONE.sum()) / max(float(valid.sum()), 1.0), 3)})
        rows3.append((src, start, pic))
    # texels every camera saw only at a slant: take them from the camera that faced them best
    best, pick = np.full((U, U), 0.1), np.full((U, U), -1)
    for n, (_P, _r, _c, shows, facing) in enumerate(cam_data):
        better = shows & ~DONE & (facing > best)
        best[better], pick[better] = facing[better], n
    for n, (P, row, col, _s, _f) in enumerate(cam_data):
        w = pick == n
        TEX[w] = P[row[w], col[w]]
        DONE |= w
    R["texture_finished_with_slanted_texels"] = round(float(DONE.sum()) / max(float(valid.sum()), 1.0), 3)
    sheet = Image.new("RGB", (388 * args.sides - 4, 388 * 3 - 4), (255, 255, 255))
    for n, triple in enumerate(rows3):
        for k, im in enumerate(triple):
            sheet.paste(im.resize((384, 384), Image.LANCZOS), (n * 388, k * 388))
    sheet.save(os.path.join(args.out, "angles.jpg"), quality=90)
    R["seconds"]["angles"] = round(time.perf_counter() - t0, 1)

    # what no camera reached, dreamt on the UV map with the stencil's remainder as the mask
    t1 = time.perf_counter()
    hidden = valid & ~DONE
    R["uv"] = {"texels_of_the_thing": int(valid.sum()), "reached_by_no_camera": round(float(hidden.sum()) / max(float(valid.sum()), 1.0), 3)}
    bleed = lambda t: np.where(valid[..., None], t, masked_soft(t, valid, 6))
    Image.fromarray(np.where(hidden, 255, 0).astype(np.uint8)).save(os.path.join(args.out, "uv_not_reached.png"))
    to_img(bleed(np.where(hidden[..., None], 0.18, TEX))).save(os.path.join(args.out, "uv_seen_only.png"))
    spread = masked_soft(TEX, DONE, 14)
    start_uv = to_img(np.where(valid[..., None], np.where(hidden[..., None], spread, TEX), 0.0))
    mask_uv = Image.fromarray(np.where(hidden, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB")
    filled = dream("The first picture is the flattened texture sheet of %s made as %s: the pieces of its surface laid out flat on black. Some places on the pieces are "
                   "smeared and unfinished. Finish those places with the same material, so that the patches, colours and marks carry on from what is around them. "
                   "The second picture shows the finished object. Keep everything else, and the black between the pieces, exactly." % (what, style),
                   [start_uv, first], start_uv.resize((N, N), Image.LANCZOS), mask_uv.resize((N, N), Image.LANCZOS), 0)
    to_img(bleed(np.where(hidden[..., None], to_lin(filled.resize((U, U), Image.LANCZOS)), TEX))).save(os.path.join(args.out, "uv_filled.png"))
    strip = Image.new("RGB", (512 * 3 + 8, 512), (0, 0, 0))
    for i, nm in enumerate(("uv_seen_only.png", "uv_not_reached.png", "uv_filled.png")):
        strip.paste(Image.open(os.path.join(args.out, nm)).convert("RGB").resize((512, 512), Image.LANCZOS), (i * 516, 0))
    strip.save(os.path.join(args.out, "uv_steps.jpg"), quality=90)
    R["seconds"]["uv"] = round(time.perf_counter() - t1, 1)
    json.dump(R, open(os.path.join(args.out, "stencil_bake_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("STENCIL BAKE DONE", flush=True)


if __name__ == "__main__":
    main()
