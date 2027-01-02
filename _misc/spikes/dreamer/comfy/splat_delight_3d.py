"""Dreamer spike: take the painted light off a splat in 3D, after it is made.

Throwaway (not shipped).  Plain Python (numpy), no model run.

Delighting the picture before the splat is made cannot reach the back: the picture has no back.  The
splat generator invents one, and paints it dark, as a shadow side.  So this works on the splat itself.

Idea: points of one colour family (one hue) should be about equally bright all over the thing; where a
whole region of them is darker or brighter, that is light, not paint.  For every point: how bright it
is against the usual lit brightness of its own hue.  That ratio, averaged over the point's
neighbourhood in space, is the shading there.  Each point's colour is divided by it.  What varies
finely (outlines, cracks, brushwork) is smaller than a neighbourhood and stays.

    python splat_delight_3d.py --ply splat.ply --out delit.ply [--strength 1.0] [--cell 0.05]
"""

import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tile_grid_round_trip import read_ply, write_ply             # noqa: E402

W = np.array([0.2126, 0.7152, 0.0722])


def families(rgb):
    """A colour family per point: twelve hues, and one more for greys."""
    mx, mn = rgb.max(axis=1), rgb.min(axis=1)
    sat = (mx - mn) / np.maximum(mx, 1e-6)
    r, g, b = rgb[:, 0], rgb[:, 1], rgb[:, 2]
    d = np.maximum(mx - mn, 1e-6)
    hue = np.where(mx == r, ((g - b) / d) % 6.0, np.where(mx == g, (b - r) / d + 2.0, (r - g) / d + 4.0)) / 6.0
    return np.where(sat > 0.18, np.minimum((hue * 12).astype(int), 11), 12)


def box3(a):
    """Average each cell with its neighbours (3 x 3 x 3)."""
    out = np.zeros_like(a)
    p = np.pad(a, 1, mode="edge")
    for dx in range(3):
        for dy in range(3):
            for dz in range(3):
                out += p[dx:dx + a.shape[0], dy:dy + a.shape[1], dz:dz + a.shape[2]]
    return out / 27.0


def delight(v, strength=1.0, cell=0.05, deepest=0.2):
    P = np.stack([v["x"], v["y"], v["z"]], axis=1).astype(np.float64)
    seen = 1.0 / (1.0 + np.exp(-v["opacity"].astype(np.float64))) > 0.3
    C = np.clip(0.5 + 0.28209 * np.stack([v["f_dc_0"], v["f_dc_1"], v["f_dc_2"]], axis=1).astype(np.float64), 0.0, 1.0)
    lin = C ** 2.2
    lum = lin @ W
    fam = families(C)
    ratio, use = np.ones(len(v)), np.zeros(len(v), dtype=bool)
    lit_level = {}
    for k in np.unique(fam[seen]):
        sel = seen & (fam == k)
        if sel.sum() < 400:
            continue
        lit_level[int(k)] = float(np.percentile(lum[sel], 70))    # the usual brightness of this colour where it is lit
        ratio[sel] = lum[sel] / max(lit_level[int(k)], 1e-3)
        use |= sel
    lo, hi = P[seen].min(axis=0), P[seen].max(axis=0)
    size = float((hi - lo).max()) * cell
    idx = np.clip(((P - lo) / size).astype(int), 0, None)
    shape = tuple(int(x) for x in idx[seen].max(axis=0) + 1)
    idx = np.minimum(idx, np.array(shape) - 1)
    num, den = np.zeros(shape), np.zeros(shape)
    np.add.at(num, tuple(idx[use].T), np.log(np.clip(ratio[use], min(0.05, deepest), 4.0)))
    np.add.at(den, tuple(idx[use].T), 1.0)
    for _ in range(2):
        num, den = box3(num), box3(den)
    field = np.where(den > 1e-6, num / np.maximum(den, 1e-6), 0.0)
    shade = np.exp(field[tuple(idx.T)])                           # the light at each point, against "lit"
    new = np.clip(lin / (np.clip(shade, deepest, 2.5) ** strength)[:, None], 0.0, 1.0) ** (1.0 / 2.2)
    o = v.copy()
    for i, k in enumerate(("f_dc_0", "f_dc_1", "f_dc_2")):
        o[k] = ((new[:, i] - 0.5) / 0.28209).astype(np.float32)

    def spread(col):
        l = np.log(np.maximum((col ** 2.2) @ W, 1e-3))
        tot = cnt = 0
        for k in lit_level:
            sel = seen & (fam == k)
            tot += float(np.std(l[sel])) * int(sel.sum())
            cnt += int(sel.sum())
        return tot / max(cnt, 1)

    dark = use & (shade < 0.6)
    info = {"points": int(len(v)), "points_with_a_colour_family": int(use.sum()), "neighbourhood_size_share_of_the_thing": cell,
            "strength": strength, "share_of_points_in_painted_shade": round(float(dark.sum()) / max(int(use.sum()), 1), 3),
            "brightness_spread_within_colours_before": round(spread(C), 3), "brightness_spread_within_colours_after": round(spread(new), 3),
            "points_in_shade_brightness_before": round(float(lum[dark].mean()) if dark.any() else 0.0, 3),
            "points_in_shade_brightness_after": round(float(((new[dark] ** 2.2) @ W).mean()) if dark.any() else 0.0, 3)}
    return o, info


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ply", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--strength", type=float, default=1.0)
    ap.add_argument("--cell", type=float, default=0.05)
    ap.add_argument("--deepest", type=float, default=0.2, help="the darkest painted shade that is still lifted all the way (0.2 = five times brighter at most)")
    args = ap.parse_args()
    o, info = delight(read_ply(args.ply), args.strength, args.cell, args.deepest)
    write_ply(args.out, o)
    with open(os.path.splitext(args.out)[0] + "_results.json", "w", encoding="utf-8") as fh:
        json.dump(info, fh, indent=1)
    print(json.dumps(info), flush=True)


if __name__ == "__main__":
    main()
