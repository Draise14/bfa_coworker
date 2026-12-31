"""Dreamer spike: blocks of world on a grid from ground zero, touching, with the soil cut away.

Throwaway (not shipped).  The first two blocks were islands at loose places.  Here the stage is tile (0, 0)
and every other tile is a whole step (10 m) from it, so edges meet by construction.

Per tile: plan -> grey-box layout -> dreamed as a miniature -> splat (as before).  New:

* **Placed here, in plain numbers**, not in the viewport script: the block's own slab gives turn, size and
  ground level; the layout picture only picks which of four ways round.  The splat file is rewritten in the
  scene's own coordinates (positions, sizes and rotations of the Gaussians all turned and scaled).
* **Trimmed**: everything below the ground is dropped (the soil edge), and low things outside the square.
* **Seeing neighbours** (``--see-neighbours``): the tiles already built are drawn into the new tile's layout
  picture from its camera, as painted points, so the image model continues them.  The layout camera always
  stands on the +x +y side, and tiles are built from the other corner outward, so finished tiles lie behind
  the new one and never hide it.

    python tile_grid_round_trip.py --url http://127.0.0.1:8199 --style dream_0.png --out <dir> --comfy-output <dir> [--see-neighbours]
"""

import argparse
import glob
import io
import json
import math
import os
import shutil
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

N, K, SIDE, GRID = 1024, 50.0 / 36.0, 10.0, 256
BASE = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]])       # the generator's files are Y-down
ALONE = ("The first picture is a plain grey model of a square piece of forest ground, 10 metres wide, seen from above at an angle, on white. "
         "The second picture shows the style. Paint the grey model as a finished miniature piece of that same forest, in the same hand-painted "
         "cartoon style with dark outlines and the same soft colours: every tall grey post with grey blobs on top becomes a tall mossy tree with a "
         "leafy crown, every low grey lump becomes a mossy rock, every small grey cone becomes a fern, every lying grey beam becomes a fallen "
         "mossy log, and the flat top becomes forest floor: grey-green moss and earth with tufts of grass and fallen orange leaves. Keep every "
         "thing exactly where it is and the same size, keep the square shape with its straight edges, same camera. Clear and crisp, no mist. "
         "Pure white background, nothing outside the square. No people, no animals, no statues, no gnome.")
JOINED = ("The first picture shows a miniature forest being built in square pieces, seen from above at an angle, on white. The painted pieces are "
          "finished. The plain grey piece in front of them is not painted yet. The second picture shows the style. Paint only the grey piece, as "
          "the next part of the same miniature forest: every tall grey post with grey blobs on top becomes a tall mossy tree with a leafy crown, "
          "every low grey lump a mossy rock, every small grey cone a fern, every lying grey beam a fallen mossy log, and its flat top becomes the "
          "same forest floor as the finished pieces, in the same colours, running on from them without a step or a seam. Keep every thing "
          "exactly where it is and the same size, keep the finished pieces exactly as they are, same camera. Clear and crisp, no mist. Pure "
          "white background. No people, no animals, no statues, no gnome.")
# what stands on each tile, in metres from its middle: kind, x, y, radius, height
PLANS = {
    (0, 0): [("tree", -3.8, 3.6, 0.45, 9.0), ("tree", 3.9, 3.9, 0.4, 8.5), ("fern", -3.5, -3.0, 0.5, 0.7), ("fern", 3.6, -1.5, 0.5, 0.7), ("fern", -1.0, 4.1, 0.45, 0.6),
             ("fern", 2.5, -4.2, 0.45, 0.6), ("rock", -4.0, 0.5, 0.6, 0.5), ("rock", 4.2, 1.5, 0.5, 0.4)],
    (1, 0): [("tree", 3.0, 3.0, 0.5, 9.0), ("tree", -3.4, 3.4, 0.4, 8.0), ("log", 0.0, -1.5, 0.4, 5.5), ("rock", 3.2, -3.0, 0.8, 0.7), ("fern", -3.0, -2.6, 0.55, 0.8),
             ("fern", -1.2, 1.4, 0.45, 0.6), ("fern", 1.8, 0.8, 0.5, 0.7)],
    (0, 1): [("tree", -3.2, 2.6, 0.45, 9.0), ("tree", 2.8, 3.4, 0.4, 8.5), ("tree", 3.6, -2.2, 0.5, 9.0), ("tree", -1.0, -3.6, 0.35, 7.5), ("rock", -3.4, -1.6, 0.7, 0.6),
             ("rock", 0.6, 1.0, 0.5, 0.4), ("fern", 1.6, -3.2, 0.5, 0.7), ("fern", -2.0, 0.8, 0.5, 0.7), ("fern", 3.9, 1.0, 0.45, 0.6)],
    (1, 1): [("tree", -2.6, -2.8, 0.5, 9.0), ("tree", 2.4, 2.0, 0.45, 8.5), ("tree", -3.6, 3.4, 0.4, 8.0), ("rock", 2.8, -3.2, 0.9, 0.8), ("rock", -0.4, 0.6, 0.5, 0.4),
             ("fern", 0.8, -1.4, 0.5, 0.7), ("fern", 3.8, -0.4, 0.5, 0.7), ("fern", -1.2, 3.6, 0.45, 0.6)],
}
ORDER = [(0, 0), (1, 0), (0, 1), (1, 1)]


def camera_for(centre):
    c = np.array([centre[0], centre[1], 0.0])
    h = np.array([1.0, 1.0, 0.0]) / math.sqrt(2.0)
    loc, target = c + h * 24.0 + np.array([0.0, 0.0, 17.0]), c + np.array([0.0, 0.0, 2.5])
    fwd = (target - loc) / np.linalg.norm(target - loc)
    right = np.cross(fwd, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    return loc, target, fwd, right, np.cross(right, fwd)


def project(P, cam):
    d = P - cam[0]
    z = d @ cam[2]
    return (0.5 + K * (d @ cam[3]) / z) * N, (0.5 - K * (d @ cam[4]) / z) * N, z


def draw_layout(img, things, centre, cam):
    """A tile's plan as a grey-box model, drawn over whatever is in the picture already."""
    dr = ImageDraw.Draw(img)
    cx, cy = centre

    def px(p):
        x, y, z = project(np.asarray(p, dtype=float)[None, :], cam)
        return (float(x[0]), float(y[0])), float(z[0])

    h = SIDE / 2.0
    corners = [(cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h)]
    sides = []
    for i in range(4):
        a, b = corners[i], corners[(i + 1) % 4]
        quad = [px((a[0], a[1], 0.0)), px((b[0], b[1], 0.0)), px((b[0], b[1], -0.3)), px((a[0], a[1], -0.3))]
        sides.append((-sum(q[1] for q in quad), [q[0] for q in quad]))
    for _z, quad in sorted(sides):
        dr.polygon(quad, fill=(120, 120, 120))
    dr.polygon([px((x, y, 0.0))[0] for x, y in corners], fill=(176, 176, 176), outline=(90, 90, 90))
    for kind, x, y, r, hgt in sorted(things, key=lambda t: -px((cx + t[1], cy + t[2], 0.0))[1]):
        base, z = px((cx + x, cy + y, 0.0))
        s = K * N / z
        if kind == "tree":
            top, _z = px((cx + x, cy + y, hgt))
            dr.polygon([(base[0] - r * s * 1.3, base[1]), (base[0] + r * s * 1.3, base[1]), (top[0] + r * s * 0.6, top[1]), (top[0] - r * s * 0.6, top[1])], fill=(105, 105, 105), outline=(60, 60, 60))
            for ox, oy, rr in ((0.0, -0.6, 1.5), (-1.3, 0.1, 1.3), (1.3, 0.0, 1.35), (0.2, 0.7, 1.2)):     # a crown of several blobs, not one ball
                cr = rr * s
                dr.ellipse([top[0] + ox * s - cr, top[1] + oy * s - cr * 0.8, top[0] + ox * s + cr, top[1] + oy * s + cr * 0.8], fill=(140, 140, 140), outline=(70, 70, 70))
        elif kind == "rock":
            dr.pieslice([base[0] - r * s, base[1] - hgt * s, base[0] + r * s, base[1] + hgt * s * 0.5], 180, 360, fill=(95, 95, 95), outline=(60, 60, 60))
            dr.ellipse([base[0] - r * s, base[1] - r * s * 0.3, base[0] + r * s, base[1] + r * s * 0.3], fill=(95, 95, 95))
        elif kind == "fern":
            top, _z = px((cx + x, cy + y, hgt))
            dr.polygon([(base[0] - r * s, base[1]), (base[0] + r * s, base[1]), (top[0], top[1])], fill=(150, 150, 150), outline=(60, 60, 60))
        elif kind == "log":
            a, _z = px((cx + x - hgt / 2.0, cy + y, r))
            b, _z = px((cx + x + hgt / 2.0, cy + y, r))
            dr.line([a, b], fill=(100, 100, 100), width=max(int(2 * r * s), 3))
            dr.ellipse([b[0] - r * s, b[1] - r * s, b[0] + r * s, b[1] + r * s], fill=(125, 125, 125), outline=(60, 60, 60))
    return img


def paint_points(img, P, C, cam):
    """Built tiles as painted points, far ones first."""
    a = np.asarray(img, dtype=np.uint8).copy()
    x, y, z = project(P, cam)
    order = np.argsort(-z)
    xi, yi, col = x[order].astype(int), y[order].astype(int), (np.clip(C[order], 0.0, 1.0) * 255).astype(np.uint8)
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            u, v = xi + dx, yi + dy
            ok = (u >= 0) & (u < N) & (v >= 0) & (v < N) & (z[order] > 0)
            a[v[ok], u[ok]] = col[ok]
    return Image.fromarray(a)


def read_ply(path):
    with open(path, "rb") as fh:
        names, n = [], 0
        while True:
            line = fh.readline().decode("ascii").strip()
            if line.startswith("element vertex"):
                n = int(line.split()[-1])
            elif line.startswith("property"):
                names.append(line.split()[-1])
            elif line == "end_header":
                break
        return np.fromfile(fh, dtype=np.dtype([(k, "<f4") for k in names]), count=n)


def write_ply(path, v):
    with open(path, "wb") as fh:
        fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(v)).encode("ascii"))
        fh.write("".join("property float %s\n" % k for k in v.dtype.names).encode("ascii"))
        fh.write(b"end_header\n")
        fh.write(v.tobytes())


def quat_of(m):
    """Rotation matrix -> quaternion (w, x, y, z)."""
    w = math.sqrt(max(0.0, 1.0 + m[0, 0] + m[1, 1] + m[2, 2])) / 2.0
    x = math.sqrt(max(0.0, 1.0 + m[0, 0] - m[1, 1] - m[2, 2])) / 2.0
    y = math.sqrt(max(0.0, 1.0 - m[0, 0] + m[1, 1] - m[2, 2])) / 2.0
    z = math.sqrt(max(0.0, 1.0 - m[0, 0] - m[1, 1] + m[2, 2])) / 2.0
    return np.array([w, math.copysign(x, m[2, 1] - m[1, 2]), math.copysign(y, m[0, 2] - m[2, 0]), math.copysign(z, m[1, 0] - m[0, 1])])


def place(v, centre, cam, mask, dream, trim=True):
    """Put a block's splat on its square.  Returns the rewritten points, what was measured, and (positions, colours) of what is kept."""
    P = np.stack([v["x"], v["y"], v["z"]], axis=1).astype(np.float64)
    seen = 1.0 / (1.0 + np.exp(-v["opacity"].astype(np.float64))) > 0.3
    C = np.clip(0.5 + 0.28209 * np.stack([v["f_dc_0"], v["f_dc_1"], v["f_dc_2"]], axis=1).astype(np.float64), 0.0, 1.0)
    med = np.median(P[seen], axis=0)
    X = (P - med) @ BASE.T                                        # upright, z up
    Xs = X[seen]
    z_low, z_high = np.percentile(Xs[:, 2], 3), np.percentile(Xs[:, 2], 99.5)
    low = Xs[Xs[:, 2] < z_low + 0.08 * (z_high - z_low)]
    best = None
    for deg in range(0, 90):
        a = math.radians(deg)
        c, sn = math.cos(a), math.sin(a)
        u, w_ = low[:, 0] * c + low[:, 1] * sn, -low[:, 0] * sn + low[:, 1] * c
        w, h = np.percentile(u, 99) - np.percentile(u, 1), np.percentile(w_, 99) - np.percentile(w_, 1)
        if best is None or w * h < best[0]:
            best = (w * h, deg, w, h, (np.percentile(u, 99) + np.percentile(u, 1)) / 2.0, (np.percentile(w_, 99) + np.percentile(w_, 1)) / 2.0)
    _area, deg, w, h, cu, cv = best
    a = math.radians(deg)
    mid = np.array([cu * math.cos(a) - cv * math.sin(a), cu * math.sin(a) + cv * math.cos(a), float(np.percentile(low[:, 2], 75))])
    s = SIDE * 0.98 / ((w + h) / 2.0)                              # the sides were measured between the 1st and 99th percentile: 98 % of the square
    target = np.array([centre[0], centre[1], 0.0])
    M = np.asarray(Image.fromarray((mask * 255).astype(np.uint8)).resize((GRID, GRID)), dtype=np.uint8) > 127
    D = np.asarray(dream.resize((GRID, GRID)), dtype=np.float64) / 255.0
    step = max(1, int(seen.sum()) // 40000)
    Xq, Cq = Xs[::step], C[seen][::step]
    tried, pick = [], None
    for quarter in range(4):
        b = math.radians(90.0 * quarter - deg)
        Rz = np.array([[math.cos(b), -math.sin(b), 0.0], [math.sin(b), math.cos(b), 0.0], [0.0, 0.0, 1.0]])
        W = (Xq - mid) @ Rz.T * s + target
        x, y, z = project(W, cam)
        ix, iy = (x * GRID / N).astype(int), (y * GRID / N).astype(int)
        ok = (ix >= 0) & (ix < GRID) & (iy >= 0) & (iy < GRID) & (z > 0)
        order = np.argsort(-z[ok])
        ix, iy = ix[ok][order], iy[ok][order]
        cover = np.zeros((GRID, GRID), dtype=bool)
        cover[iy, ix] = True
        pic = np.zeros((GRID, GRID, 3))
        pic[iy, ix] = Cq[ok][order]
        both = cover & M
        iou = float(both.sum()) / max(float((cover | M).sum()), 1.0)
        err = float(np.abs(pic[both] - D[both]).mean()) if both.any() else 1.0
        tried.append([round(iou, 3), round(err, 3)])
        if pick is None or iou - err > pick[0]:
            pick = (iou - err, Rz, quarter)
    _score, Rz, quarter = pick
    W = (X - mid) @ Rz.T * s + target
    half = SIDE / 2.0
    out_of_square = (np.abs(W[:, 0] - centre[0]) > half + 0.15) | (np.abs(W[:, 1] - centre[1]) > half + 0.15)
    keep = (W[:, 2] > -0.03) & ~(out_of_square & (W[:, 2] < 1.0))
    if not trim:                                                 # the first trim cut holes into uneven ground: keep every point
        keep = np.ones(len(W), dtype=bool)
    q = quat_of(Rz @ BASE)
    r = np.stack([v["rot_0"], v["rot_1"], v["rot_2"], v["rot_3"]], axis=1).astype(np.float64)
    r /= np.maximum(np.linalg.norm(r, axis=1, keepdims=True), 1e-9)
    w0, x0, y0, z0 = q
    turned = np.stack([w0 * r[:, 0] - x0 * r[:, 1] - y0 * r[:, 2] - z0 * r[:, 3],
                       w0 * r[:, 1] + x0 * r[:, 0] + y0 * r[:, 3] - z0 * r[:, 2],
                       w0 * r[:, 2] - x0 * r[:, 3] + y0 * r[:, 0] + z0 * r[:, 1],
                       w0 * r[:, 3] + x0 * r[:, 2] - y0 * r[:, 1] + z0 * r[:, 0]], axis=1)
    o = v.copy()
    o["x"], o["y"], o["z"] = W[:, 0], W[:, 1], W[:, 2]
    for i in range(3):
        o["scale_%d" % i] = v["scale_%d" % i] + math.log(s)
    for i in range(4):
        o["rot_%d" % i] = turned[:, i]
    info = {"slab_turn_degrees": deg, "slab_is_square_within": round(float(abs(w - h) / max(w, h)), 3), "scale": round(float(s), 3), "way_round_chosen": quarter,
            "the_four_ways_round_outline_overlap_and_colour_difference": tried, "height_metres": round(float((z_high - mid[2]) * s), 2),
            "points": int(len(v)), "points_dropped_below_ground": int((W[:, 2] <= -0.03).sum()), "points_dropped_outside_the_square": int((out_of_square & (W[:, 2] < 1.0) & (W[:, 2] > -0.03)).sum()),
            "ground_colour": [round(float(x), 3) for x in C[seen & keep & (W[:, 2] < 0.15)].mean(axis=0)]}
    vis = seen & keep
    return o[keep], info, (W[vis], C[vis])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--style", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--see-neighbours", action="store_true")
    ap.add_argument("--gaussians", type=int, default=262144)
    ap.add_argument("--layout-only", action="store_true")
    ap.add_argument("--no-trim", action="store_true", help="keep every point of each block (soil edge included)")
    ap.add_argument("--place-only", action="store_true", help="no dreaming: stand the splats already in --out on their squares again")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    if args.place_only:
        R, items = {"block_side_metres": SIDE, "trimmed": not args.no_trim, "tiles": {}}, []
        for gx, gy in ORDER:
            name = "tile_%d_%d" % (gx, gy)
            raw = os.path.join(args.out, "raw_%s.ply" % name)
            if not os.path.exists(raw):
                continue
            centre = [gx * SIDE, gy * SIDE]
            cut = Image.open(os.path.join(args.out, "cut_%s.png" % name))
            placed, info, _pts = place(read_ply(raw), centre, camera_for(centre), np.asarray(cut.split()[-1]) > 127, cut.convert("RGB"), trim=not args.no_trim)
            ply = os.path.join(args.out, "placed_%s%s.ply" % ("whole_" if args.no_trim else "", name))
            write_ply(ply, placed)
            P = np.stack([placed["x"], placed["y"], placed["z"]], axis=1)
            g = P[P[:, 2] < 0.3]
            cover = np.histogram2d(g[:, 0] - centre[0], g[:, 1] - centre[1], bins=20, range=[[-5, 5], [-5, 5]])[0] > 3
            info["ground_covers_share_of_the_square"] = round(float(cover.mean()), 2)
            info["lowest_point_metres"] = round(float(np.percentile(P[:, 2], 1)), 2)
            R["tiles"][name] = info
            items.append({"name": "block_%d_%d" % (gx, gy), "kind": "placed", "ply": ply})
        tag = "whole" if args.no_trim else "trimmed"
        json.dump(items, open(os.path.join(args.out, "tile_items_%s.json" % tag), "w", encoding="utf-8"), indent=1)
        json.dump(R, open(os.path.join(args.out, "tile_grid_results_%s.json" % tag), "w", encoding="utf-8"), indent=1)
        print(json.dumps(R)[:2500], flush=True)
        print("PLACED AGAIN", flush=True)
        return
    R, items, rows, built = {"block_side_metres": SIDE, "tiles_see_their_neighbours": args.see_neighbours, "tiles": {}}, [], [], []
    if not args.layout_only:
        from comfy_client import ComfyClient
        from object_mask_round_trip import build as klein
        from props_per_view_round_trip import alpha_of
        from round_trip_real import timed_job
        from triposplat_round_trip import build as splat_job
        client = ComfyClient(args.url, timeout=900.0)
        style = io.BytesIO()
        Image.open(args.style).convert("RGB").resize((N, N), Image.LANCZOS).save(style, format="PNG")
    for n, (gx, gy) in enumerate(ORDER):
        name = "tile_%d_%d" % (gx, gy)
        centre = [gx * SIDE, gy * SIDE]
        cam = camera_for(centre)
        alone = draw_layout(Image.new("RGB", (N, N), (255, 255, 255)), PLANS[(gx, gy)], centre, cam)
        tile_mask = np.abs(np.asarray(alone, dtype=float) - 255.0).max(axis=2) > 8.0
        canvas = alone
        if args.see_neighbours and built:
            canvas = Image.new("RGB", (N, N), (255, 255, 255))
            canvas = paint_points(canvas, np.concatenate([b[0] for b in built]), np.concatenate([b[1] for b in built]), cam)
            canvas = draw_layout(canvas, PLANS[(gx, gy)], centre, cam)
        canvas.save(os.path.join(args.out, "layout_%s.png" % name))
        rec = {"centre": centre, "things_in_the_plan": len(PLANS[(gx, gy)]), "neighbours_shown": len(built) if args.see_neighbours else 0}
        R["tiles"][name] = rec
        if args.layout_only:
            continue
        try:
            buf = io.BytesIO()
            canvas.save(buf, format="PNG")
            t0 = time.perf_counter()
            prompt = JOINED if (args.see_neighbours and built) else ALONE
            data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, 31 + n, ["dreamer_tile_layout.png", "dreamer_tile_style.png"], N, N, prompt),
                                 {"dreamer_tile_layout.png": buf.getvalue(), "dreamer_tile_style.png": style.getvalue()})
            dream = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
            dream.save(os.path.join(args.out, "dream_%s.png" % name))
            rec["dream_seconds"] = round(time.perf_counter() - t0, 1)
            alpha = np.asarray(alpha_of(client, data).resize((N, N))) > 127
            if args.see_neighbours and built:                     # only the new tile goes on: the layout's outline, a little wider for crowns
                wide = np.asarray(Image.fromarray((tile_mask * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(25))) > 127
                old = np.abs(np.asarray(canvas, dtype=float) - np.asarray(dream, dtype=float)).max(axis=2) < 40.0
                rec["finished_part_kept_by_the_dream_share"] = round(float(old[~wide & (np.abs(np.asarray(canvas, dtype=float) - 255.0).max(axis=2) > 8.0)].mean()), 3)
                alpha = alpha & wide
            rec["dream_and_layout_outlines_overlap"] = round(float((alpha & tile_mask).sum()) / max(float((alpha | tile_mask).sum()), 1.0), 3)
            feed = dream.copy()
            feed.putalpha(Image.fromarray((alpha * 255).astype(np.uint8)))
            feed.save(os.path.join(args.out, "cut_%s.png" % name))
            buf = io.BytesIO()
            feed.save(buf, format="PNG")
            client.upload_image("dreamer_splat_in.png", buf.getvalue())
            pat = os.path.join(args.comfy_output, "**", "*.ply")
            before = set(glob.glob(pat, recursive=True))
            t0 = time.perf_counter()
            refs = client.wait(client.submit(splat_job("scene", args.gaussians, name, 4)), poll=0.25, timeout=900)
            rec["splat_seconds"] = round(time.perf_counter() - t0, 1)
            new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
            raw = os.path.join(args.out, "raw_%s.ply" % name)
            shutil.copy2(new[-1], raw)
            placed, info, pts = place(read_ply(raw), centre, cam, alpha, dream)
            ply = os.path.join(args.out, "placed_%s.ply" % name)
            write_ply(ply, placed)
            rec.update(info)
            built.append(pts)
            items.append({"name": "block_%d_%d" % (gx, gy), "kind": "placed", "ply": ply})
            frames = [Image.open(io.BytesIO(client.fetch_image(r))).convert("RGB") for r in refs if "input" not in r.get("filename", "")]
            row = [canvas.resize((320, 320)), dream.resize((320, 320)), feed.convert("RGB").resize((320, 320))] + [f.resize((320, 320), Image.LANCZOS) for f in frames[:2]]
            strip = Image.new("RGB", (324 * 5 - 4, 320), (255, 255, 255))
            for i, im in enumerate(row):
                strip.paste(im, (i * 324, 0))
            rows.append(strip)
        except Exception as exc:
            rec["error"] = repr(exc)[:400] + " " + json.dumps(getattr(exc, "details", None))[:600]
        with open(os.path.join(args.out, "tile_grid_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)
    if rows:
        sheet = Image.new("RGB", (rows[0].size[0], 324 * len(rows) - 4), (255, 255, 255))
        for i, im in enumerate(rows):
            sheet.paste(im, (0, i * 324))
        sheet.save(os.path.join(args.out, "tile_grid_layout_dream_cut_splat.jpg"), quality=86)
    if built:                                                     # how well the ground of neighbours agrees: mean ground colour per tile
        cols = [t["ground_colour"] for t in R["tiles"].values() if "ground_colour" in t]
        R["ground_colour_differs_between_tiles_by_at_most"] = round(float(np.ptp(np.array(cols), axis=0).max()), 3)
    with open(os.path.join(args.out, "tile_items.json"), "w", encoding="utf-8") as fh:
        json.dump(items, fh, indent=1)
    with open(os.path.join(args.out, "tile_grid_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("GRID DONE", flush=True)


if __name__ == "__main__":
    main()
