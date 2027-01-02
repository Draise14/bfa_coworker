"""Dreamer spike, test 2a with the views painted together: four sides of a prop on one sheet, dreamt in one go.  Throwaway (not shipped).

The idea behind multi-view texture tools, tried with the model this spike already uses (klein 4B) and no trained add-on: the four ring
captures go on one 2 x 2 sheet and are dreamt once, so the model sees every side while it paints each.  Compared with each side dreamt on
its own.  Each sheet cell can then be sharpened on its own from the sheet's answer.  The pictures are written to the UV map through the
same-texel stencil (the side that faces a texel best paints it); the rest is dreamt on the UV map.

    python grid_views_round_trip.py --url ... --views <dir> --cams cams.json --out <dir> [--prop chair] [--look clay] [--weight 75]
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
CELL = [(0, 0), (1, 0), (0, 1), (1, 1)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--views", required=True)
    ap.add_argument("--cams", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prop", default="chair")
    ap.add_argument("--look", default="clay")
    ap.add_argument("--weight", type=int, default=75)
    ap.add_argument("--texels", type=float, default=3.0)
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
    hold = lambda m: Image.fromarray(np.where(m, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB")

    def dream(prompt, refs, start, mask, step):
        ups = {"dreamer_gv_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        ups["dreamer_gv_start.png"], ups["dreamer_gv_mask.png"] = png(start), png(mask)
        t = time.perf_counter()
        data, _t = timed_job(client, job(prompt, args.seed, names, start="dreamer_gv_start.png", start_step=step, mask="dreamer_gv_mask.png"), ups)
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N)), time.perf_counter() - t

    SRC, INS, CAM = [], [], []
    for n in range(4):
        c = cams["%s_s%d" % (prop, n)]
        m = np.array(c["matrix"], dtype=np.float64)
        Q = np.load(os.path.join(args.views, "uvp_%s_s%d.npy" % (prop, n))).astype(np.float64)
        rgba = Image.open(os.path.join(args.views, "prop_%s_s%d.png" % (prop, n))).convert("RGBA").resize((N, N), Image.LANCZOS)
        src = Image.new("RGB", (N, N), (255, 255, 255))
        src.paste(rgba, (0, 0), rgba.split()[-1])
        SRC.append(src)
        INS.append((np.asarray(rgba.split()[-1]) > 127) & (Q[..., 3] > 0.5))
        CAM.append((np.linalg.inv(m), m[:3, 3], float(c["lens"]) / 36.0, Q))

    one = ("The picture shows %s, an existing 3D model, in soft even light. Remake its surface as %s, as if this very object had been made that way, in the same soft even "
           "light with no cast shadows. Keep its shape, its outline, its size and its place exactly. Plain white background." % (what, style))
    # each side on its own
    t0 = time.perf_counter()
    alone = [dream(one, [SRC[n]], SRC[n], hold(INS[n]), STEP[args.weight])[0] for n in range(4)]
    R["seconds"]["four_sides_each_on_its_own"] = round(time.perf_counter() - t0, 1)
    # the four sides on one sheet, dreamt together
    h = N // 2
    sheet, smask = Image.new("RGB", (N, N), (255, 255, 255)), Image.new("L", (N, N), 0)
    for n, (cx, cy) in enumerate(CELL):
        sheet.paste(SRC[n].resize((h, h), Image.LANCZOS), (cx * h, cy * h))
        smask.paste(Image.fromarray((INS[n] * 255).astype(np.uint8)).resize((h, h), Image.BILINEAR), (cx * h, cy * h))
    smask = np.asarray(smask) > 127
    got, t = dream("The picture is a sheet with four views of one and the same object, %s, an existing 3D model in soft even light: each view shows it from another side, a "
                   "quarter turn apart. Remake its surface as %s, as if this very object had been made that way. It is one object: what is painted on a part of it in one "
                   "view must be the same on that part in every view that shows it, so the patches, colours and marks agree from all four sides. Soft even light, no cast "
                   "shadows. Keep every view's shape, outline, size and place exactly. Plain white background." % (what, style), [sheet], sheet, hold(smask), STEP[args.weight])
    R["seconds"]["sheet_of_four"] = round(t, 1)
    got.save(os.path.join(args.out, "sheet.jpg"), quality=92)
    cells = [got.crop((cx * h, cy * h, cx * h + h, cy * h + h)).resize((N, N), Image.LANCZOS) for cx, cy in CELL]
    # each cell sharpened on its own, from the sheet's answer
    t0 = time.perf_counter()
    sharp = [dream("The picture shows %s made as %s, a little blurred. Paint the very same picture sharply and in full detail: the same patches, the same colours and the "
                   "same marks in the same places, nothing moved and nothing new. Soft even light, no cast shadows. Plain white background." % (what, style),
                   [cells[n]], cells[n], hold(INS[n]), 4)[0] for n in range(4)]
    R["seconds"]["four_cells_sharpened"] = round(time.perf_counter() - t0, 1)

    UP, UN = np.load(os.path.join(args.views, "uv_pos_%s.npy" % prop)).astype(np.float64), np.load(os.path.join(args.views, "uv_nrm_%s.npy" % prop)).astype(np.float64)
    U = UP.shape[0]
    nl = np.linalg.norm(UN[..., :3], axis=2)
    valid = nl > 0.5
    X, Nn = UP[..., :3].reshape(-1, 3), (UN[..., :3] / np.maximum(nl, 1e-9)[..., None]).reshape(-1, 3)
    gu, gv = np.meshgrid((np.arange(U) + 0.5) / U, 1.0 - (np.arange(U) + 0.5) / U)
    geo = []
    for n, (Mi, eye, f, Q) in enumerate(CAM):
        cc = X @ Mi[:3, :3].T + Mi[:3, 3]
        z = -cc[:, 2]
        col = np.floor((0.5 + f * cc[:, 0] / np.maximum(z, 1e-6)) * N).astype(int)
        row = np.floor((0.5 - f * cc[:, 1] / np.maximum(z, 1e-6)) * N).astype(int)
        ok = (z > 1e-6) & (col >= 0) & (col < N) & (row >= 0) & (row < N)
        col, row = np.clip(col, 0, N - 1), np.clip(row, 0, N - 1)
        same = np.hypot(Q[row, col, 0] - gu.reshape(-1), Q[row, col, 1] - gv.reshape(-1)) * U < args.texels
        to = eye - X
        facing = np.sum(Nn * to / np.maximum(np.linalg.norm(to, axis=1, keepdims=True), 1e-9), axis=1)
        shows = (ok & INS[n][row, col] & same & valid.reshape(-1)).reshape(U, U)
        geo.append((row.reshape(U, U), col.reshape(U, U), shows, np.where(shows, facing.reshape(U, U), 0.0)))

    def to_texture(pictures):
        """Each texel from the side that shows it and faces it best; and how far the two best sides disagree where two see it squarely."""
        F = np.stack([g[3] for g in geo])
        C = np.stack([to_lin(p)[g[0], g[1]] for p, g in zip(pictures, geo)])
        order = np.argsort(-F, axis=0)
        b0, b1 = order[0], order[1]
        ii, jj = np.mgrid[0:U, 0:U]
        f0, f1 = F[b0, ii, jj], F[b1, ii, jj]
        tex, done = C[b0, ii, jj], f0 > 0.1
        both = (f0 > 0.3) & (f1 > 0.3)
        gap = float(np.abs(C[b0, ii, jj] - C[b1, ii, jj])[both].mean()) if both.any() else None
        return np.where(done[..., None], tex, 0.0), done, gap, float(both.sum()) / max(float(valid.sum()), 1.0)

    bleed = lambda t: np.where(valid[..., None], t, masked_soft(t, valid, 6))
    R["sides_disagree_where_two_see_a_texel"] = {}
    out = {}
    for name, pics in (("alone", alone), ("sheet", cells), ("sheet_sharpened", sharp)):
        tex, done, gap, share = to_texture(pics)
        out[name] = (tex, done)
        R["sides_disagree_where_two_see_a_texel"][name] = round(gap, 4) if gap is not None else None
        R["texels_seen_squarely_by_two_sides"] = round(share, 3)
        to_img(bleed(np.where((valid & ~done)[..., None], 0.18, tex))).save(os.path.join(args.out, "uv_%s.png" % name))
    tex, done = out["sheet_sharpened"]
    hidden = valid & ~done
    R["uv"] = {"written_by_the_four_sides": round(float(done.sum()) / max(float(valid.sum()), 1.0), 3), "reached_by_none": round(float(hidden.sum()) / max(float(valid.sum()), 1.0), 3)}
    spread = masked_soft(tex, done, 14)
    start_uv = to_img(np.where(valid[..., None], np.where(hidden[..., None], spread, tex), 0.0))
    mask_uv = Image.fromarray(np.where(hidden, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(7)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB")
    filled, t = dream("The first picture is the flattened texture sheet of %s made as %s: the pieces of its surface laid out flat on black. Some places on the pieces are "
                      "smeared and unfinished. Finish those places with the same material, so that the patches, colours and marks carry on from what is around them. "
                      "The second picture shows the finished object. Keep everything else, and the black between the pieces, exactly." % (what, style),
                      [start_uv, sharp[0]], start_uv.resize((N, N), Image.LANCZOS), mask_uv.resize((N, N), Image.LANCZOS), 0)
    R["seconds"]["uv_fill"] = round(t, 1)
    to_img(bleed(np.where(hidden[..., None], to_lin(filled.resize((U, U), Image.LANCZOS)), tex))).save(os.path.join(args.out, "uv_sheet_sharpened_filled.png"))
    rows = Image.new("RGB", (388 * 4 - 4, 388 * 4 - 4), (255, 255, 255))
    for r, pics in enumerate((SRC, alone, cells, sharp)):
        for n in range(4):
            rows.paste(pics[n].resize((384, 384), Image.LANCZOS), (n * 388, r * 388))
    rows.save(os.path.join(args.out, "sides.jpg"), quality=90)
    json.dump(R, open(os.path.join(args.out, "grid_views_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("GRID VIEWS DONE", flush=True)


if __name__ == "__main__":
    main()
