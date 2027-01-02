"""Dreamer spike, test 2a: the seams between sides kept as a mask and dreamt again, through cameras that look at them.  Throwaway (not shipped).

The maintainer's idea.  When several sides write one texture, a seam runs wherever the writing side changes.  Here that line is kept as a mask on
the UV map.  Cameras standing between the first ones look straight at the seams: each captures the prop with the texture so far, the seam
(seen through that camera) is dreamt again with everything else held, and only the seam's texels are written back through the stencil.
What no camera reached is then dreamt on the UV map, as before.

    python seam_blend_round_trip.py --url ... --ring <views dir> --ring-cams cams.json --between <views dir> --between-cams cams.json --texture uv.png --out <dir>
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--ring", required=True)
    ap.add_argument("--ring-cams", required=True)
    ap.add_argument("--between", required=True)
    ap.add_argument("--between-cams", required=True)
    ap.add_argument("--texture", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prop", default="chair")
    ap.add_argument("--look", default="clay")
    ap.add_argument("--width", type=int, default=9, help="half the seam's width on the UV map, in texels")
    ap.add_argument("--start-step", type=int, default=2, help="of 8: how late the seam's dream starts (later keeps more of what is there)")
    ap.add_argument("--texels", type=float, default=3.0)
    ap.add_argument("--seed", type=int, default=41)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    to_img = lambda lin: Image.fromarray((np.clip(lin, 0.0, 1.0) ** (1.0 / 2.2) * 255).astype(np.uint8))
    to_lin = lambda im: (np.asarray(im.convert("RGB"), dtype=np.float64) / 255.0) ** 2.2
    what, style, prop = PROPS[args.prop], LOOKS[args.look], args.prop
    R = {"seconds": {}}
    hold = lambda m: Image.fromarray(np.where(m, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(2.0)).convert("RGB")

    def dream(prompt, refs, start, mask, step):
        ups = {"dreamer_sm_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        ups["dreamer_sm_start.png"], ups["dreamer_sm_mask.png"] = png(start), png(mask)
        data, _t = timed_job(client, job(prompt, args.seed, names, start="dreamer_sm_start.png", start_step=step, mask="dreamer_sm_mask.png"), ups)
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))

    UP, UN = np.load(os.path.join(args.ring, "uv_pos_%s.npy" % prop)).astype(np.float64), np.load(os.path.join(args.ring, "uv_nrm_%s.npy" % prop)).astype(np.float64)
    U = UP.shape[0]
    nl = np.linalg.norm(UN[..., :3], axis=2)
    valid = nl > 0.5
    X, Nn = UP[..., :3].reshape(-1, 3), (UN[..., :3] / np.maximum(nl, 1e-9)[..., None]).reshape(-1, 3)
    gu, gv = np.meshgrid((np.arange(U) + 0.5) / U, 1.0 - (np.arange(U) + 0.5) / U)

    def seen(folder, cams, name):
        """For one camera: which pixel each texel falls on, whether that pixel shows the texel, how squarely; and which texel each pixel shows."""
        c = cams[name]
        m = np.array(c["matrix"], dtype=np.float64)
        Mi, eye, f = np.linalg.inv(m), m[:3, 3], float(c["lens"]) / 36.0
        Q = np.load(os.path.join(folder, "uvp_%s.npy" % name)).astype(np.float64)
        cc = X @ Mi[:3, :3].T + Mi[:3, 3]
        z = -cc[:, 2]
        col = np.floor((0.5 + f * cc[:, 0] / np.maximum(z, 1e-6)) * N).astype(int)
        row = np.floor((0.5 - f * cc[:, 1] / np.maximum(z, 1e-6)) * N).astype(int)
        ok = (z > 1e-6) & (col >= 0) & (col < N) & (row >= 0) & (row < N)
        col, row = np.clip(col, 0, N - 1), np.clip(row, 0, N - 1)
        same = np.hypot(Q[row, col, 0] - gu.reshape(-1), Q[row, col, 1] - gv.reshape(-1)) * U < args.texels
        to = eye - X
        facing = np.sum(Nn * to / np.maximum(np.linalg.norm(to, axis=1, keepdims=True), 1e-9), axis=1)
        shows = (ok & (Q[row, col, 3] > 0.5) & same & valid.reshape(-1)).reshape(U, U)
        return row.reshape(U, U), col.reshape(U, U), shows, np.where(shows, facing.reshape(U, U), 0.0), Q

    ring_cams = json.load(open(args.ring_cams, encoding="utf-8"))
    F = np.stack([seen(args.ring, ring_cams, "%s_s%d" % (prop, n))[3] for n in range(4)])
    writer = np.argmax(F, axis=0)                                  # which side wrote each texel
    done = F.max(axis=0) > 0.1
    writer = np.where(done, writer, -1)
    # the seam: written texels beside a texel that another side wrote
    edge = np.zeros((U, U), dtype=bool)
    for dy, dx in ((0, 1), (1, 0)):
        a, b = writer[: U - dy, : U - dx], writer[dy:, dx:]
        d = (a != b) & (a >= 0) & (b >= 0)
        edge[: U - dy, : U - dx] |= d
        edge[dy:, dx:] |= d
    seam = np.asarray(Image.fromarray((edge * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(2 * args.width + 1))) > 127
    seam &= done
    TEX = to_lin(Image.open(args.texture).convert("RGB").resize((U, U), Image.LANCZOS))
    before = TEX.copy()
    Image.fromarray(np.where(seam, 255, 0).astype(np.uint8)).save(os.path.join(args.out, "uv_seam_mask.png"))
    R["seam_share_of_the_texture"] = round(float(seam.sum()) / max(float(valid.sum()), 1.0), 3)

    def step_across(tex):
        """How hard the colour jumps from one side's texels to the next side's, right at the line."""
        v = []
        for dy, dx in ((0, 1), (1, 0)):
            a, b = writer[: U - dy, : U - dx], writer[dy:, dx:]
            d = (a != b) & (a >= 0) & (b >= 0)
            v.append(np.abs(tex[: U - dy, : U - dx] - tex[dy:, dx:])[d].mean(axis=1))
        return float(np.concatenate(v).mean())

    def step_inside(tex):
        """The same measure away from the seams: what a neighbouring pair of texels differs by anyway."""
        a, b = writer[:, : U - 1], writer[:, 1:]
        d = (a == b) & (a >= 0) & ~seam[:, : U - 1]
        return float(np.abs(tex[:, : U - 1] - tex[:, 1:])[d].mean())

    R["colour_step_across_the_seam_line"] = {"before": round(step_across(TEX), 4)}
    R["colour_step_between_neighbours_elsewhere"] = round(step_inside(TEX), 4)
    between = json.load(open(args.between_cams, encoding="utf-8"))
    left, sheets = seam.copy(), []
    t0 = time.perf_counter()
    for name in sorted(between):
        row, col, shows, facing, Q = seen(args.between, between, name)
        inside = Q[..., 3] > 0.5
        tc = np.clip((Q[..., 0] * U).astype(int), 0, U - 1)
        tr = np.clip(((1.0 - Q[..., 1]) * U).astype(int), 0, U - 1)
        spread = masked_soft(TEX, done, 10)
        cap = to_img(np.where(inside[..., None], np.where(done[tr, tc][..., None], TEX[tr, tc], spread[tr, tc]), 1.0))
        seam_px = inside & left[tr, tc]
        if seam_px.sum() < 200:
            continue
        pic = dream("The picture shows %s made as %s. In some places two differently made parts of its surface meet in a hard line or a smear. Remake those places so that "
                    "the surface runs on naturally across them: the patches, colours and marks on either side join into one. Soft even light, no cast shadows. Keep "
                    "everything else, its shape and its outline exactly. Plain white background." % (what, style), [cap], cap, hold(seam_px), args.start_step)
        write = left & shows & (facing > 0.25)
        TEX[write] = to_lin(pic)[row[write], col[write]]
        left &= ~write
        sheets.append((cap, Image.fromarray(np.where(seam_px, 255, 0).astype(np.uint8)).convert("RGB"), pic))
    R["seconds"]["seams"] = round(time.perf_counter() - t0, 1)
    R["seam_texels_redreamt"] = round(1.0 - float(left.sum()) / max(float(seam.sum()), 1.0), 3)
    R["colour_step_across_the_seam_line"]["after"] = round(step_across(TEX), 4)
    bleed = lambda t: np.where(valid[..., None], t, masked_soft(t, valid, 6))
    hidden = valid & ~done
    to_img(bleed(np.where(hidden[..., None], 0.18, before))).save(os.path.join(args.out, "uv_before.png"))
    to_img(bleed(np.where(hidden[..., None], 0.18, TEX))).save(os.path.join(args.out, "uv_seams_blended.png"))
    spread = masked_soft(TEX, done, 14)
    start_uv = to_img(np.where(valid[..., None], np.where(hidden[..., None], spread, TEX), 0.0))
    mask_uv = Image.fromarray(np.where(hidden, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB")
    filled = dream("The first picture is the flattened texture sheet of %s made as %s: the pieces of its surface laid out flat on black. Some places on the pieces are "
                   "smeared and unfinished. Finish those places with the same material, so that the patches, colours and marks carry on from what is around them. "
                   "Keep everything else, and the black between the pieces, exactly." % (what, style), [start_uv], start_uv.resize((N, N), Image.LANCZOS),
                   mask_uv.resize((N, N), Image.LANCZOS), 0)
    to_img(bleed(np.where(hidden[..., None], to_lin(filled.resize((U, U), Image.LANCZOS)), TEX))).save(os.path.join(args.out, "uv_seams_blended_filled.png"))
    if sheets:
        sh = Image.new("RGB", (388 * len(sheets) - 4, 388 * 3 - 4), (255, 255, 255))
        for n, triple in enumerate(sheets):
            for k, im in enumerate(triple):
                sh.paste(im.resize((384, 384), Image.LANCZOS), (n * 388, k * 388))
        sh.save(os.path.join(args.out, "seam_views.jpg"), quality=90)
    json.dump(R, open(os.path.join(args.out, "seam_blend_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("SEAM BLEND DONE", flush=True)


if __name__ == "__main__":
    main()
