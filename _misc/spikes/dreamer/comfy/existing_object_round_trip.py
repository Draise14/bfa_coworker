"""Dreamer spike, tests 2a and 2b: a dream on an existing 3D object, by weight.  Throwaway (not shipped).

From one picture of an existing, finished prop alone (colour with a see-through surround, rendered by the viewport script's ``prop_views``):
  2a  the dream is held inside the prop's outline and is later thrown back onto the prop's own mesh as a texture;
  2b  the dream is free to redraw the outline, is delit (the broad brightness gain) and becomes a splat.
Weight 25, 50, 75, 100 = the dream starts from the prop's picture at step 3, 2, 1, 0 of 8.

    python existing_object_round_trip.py --url ... --views <dir with prop_<name>.png> --out <dir> --comfy-output <dir> [--reference picture]
"""

import argparse
import glob
import io
import json
import os
import shutil
import sys
import time

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bust_delight_round_trip import masked_soft                  # noqa: E402
from comfy_client import ComfyClient                              # noqa: E402
from delight_relight_round_trip import DELIGHT                   # noqa: E402
from flat_then_lit_round_trip import W as LUMA                   # noqa: E402
from props_per_view_round_trip import alpha_of                   # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from style_weight_round_trip import N, job                       # noqa: E402
from stylised_props_round_trip import LOOKS, ply_stats           # noqa: E402
from triposplat_round_trip import build as splat_job             # noqa: E402

PROPS = {"chair": "a plump old armchair", "table": "a small round wooden table on a turned leg with three feet"}
STEP = {25: 3, 50: 2, 75: 1, 100: 0}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--views", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--reference", default="")
    ap.add_argument("--looks", default="clay,splash")
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--broad", type=int, default=48)
    ap.add_argument("--seed", type=int, default=41)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    reference = Image.open(args.reference).convert("RGB").resize((N, N), Image.LANCZOS) if args.reference else None
    R, items, textures = {"seconds": {}}, [], []

    def dream(prompt, seed, refs, start=None, step=0, mask=None):
        ups = {"dreamer_eo_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        if start is not None:
            ups["dreamer_eo_start.png"] = png(start)
        if mask is not None:
            ups["dreamer_eo_mask.png"] = png(mask)
        data, _t = timed_job(client, job(prompt, seed, names, start="dreamer_eo_start.png" if start is not None else None, start_step=step,
                                         mask="dreamer_eo_mask.png" if mask is not None else None), ups)
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))

    def splat(name, cut):
        client.upload_image("dreamer_splat_in.png", png(cut))
        pat = os.path.join(args.comfy_output, "**", "*.ply")
        before = set(glob.glob(pat, recursive=True))
        client.wait(client.submit(splat_job("scene", args.gaussians, "existing_" + name, 4)), poll=0.25, timeout=900)
        new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
        if not new:
            return None
        ply = os.path.join(args.out, "splat_%s.ply" % name)
        shutil.copy2(new[-1], ply)
        for f in new:
            try:
                os.remove(f)
            except OSError:
                pass
        return ply

    def square(img, box, fill):
        """The part of a full picture that a thing's cut-out frame covers: a square 1.25 times its box, at 1024."""
        x0, y0, x1, y1 = box
        side, cx, cy = int(max(x1 - x0, y1 - y0) * 1.25), (x0 + x1) // 2, (y0 + y1) // 2
        sq = Image.new(img.mode, (side, side), fill)
        sq.paste(img, (side // 2 - cx, side // 2 - cy))
        return sq.resize((N, N), Image.LANCZOS)

    def to_item(name, prop, rgb, alpha, box, extra):
        rgba = square(rgb, box, (255, 255, 255)).convert("RGBA")
        rgba.putalpha(square(alpha, box, 0))
        cut_path = os.path.join(args.out, "cut_%s.png" % name)
        rgba.save(cut_path)
        pic = Image.new("RGB", (N, N), (255, 255, 255))
        pic.paste(rgb, (0, 0), alpha)
        pic_path = os.path.join(args.out, "picture_%s.png" % name)
        pic.save(pic_path)
        ply = splat(name, rgba)
        if ply:
            items.append(dict({"name": name, "ply": ply, "cut": cut_path, "box": [int(v) for v in box], "picture": pic_path, "foot_on_floor": True, "rest_on": "floor",
                               "prop": prop, "splat": ply_stats(ply)}, **extra))

    for prop, what in PROPS.items():
        rgba = Image.open(os.path.join(args.views, "prop_%s.png" % prop)).convert("RGBA").resize((N, N), Image.LANCZOS)
        a0 = rgba.split()[-1]
        m0 = np.asarray(a0) > 127
        ys, xs = np.nonzero(m0)
        box = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]
        source = Image.new("RGB", (N, N), (255, 255, 255))
        source.paste(rgba, (0, 0), a0)
        source.save(os.path.join(args.out, "source_%s.png" % prop))
        hold = Image.fromarray(np.where(m0, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB")
        S0 = (np.asarray(source, dtype=np.float64) / 255.0) ** 2.2
        to_item("b_%s_w000" % prop, prop, source, a0, box, {"look": "", "weight": 0})          # the existing thing itself, as a splat
        for look in [k for k in args.looks.split(",") if k in LOOKS]:
            t0 = time.perf_counter()
            two = look == "splash" and reference is not None
            refs = [source, reference] if two else [source]
            way = ("in the way the second picture is painted: %s. Take only the way of painting from the second picture, never what it shows: no face and no person"
                   % LOOKS[look]) if two else "as %s" % LOOKS[look]
            rows = {"a": [source], "b": [source]}
            rec = {}
            for w, st in STEP.items():
                # 2a: the surface only, inside the outline
                tex = dream("The %spicture shows %s, an existing 3D model. Remake its surface %s, as if this very object had been made that way. Keep its shape, its "
                            "outline, its size and its place exactly. Plain white background." % ("first " if two else "", what, way),
                            args.seed, refs, start=source, step=st, mask=hold)
                tp = os.path.join(args.out, "texture_%s_%s_w%03d.png" % (prop, look, w))
                tex.save(tp)
                textures.append({"name": "a_%s_%s_w%03d" % (prop, look, w), "prop": prop, "look": look, "weight": w, "image": tp})
                rows["a"].append(tex)
                T = (np.asarray(tex, dtype=np.float64) / 255.0) ** 2.2
                # 2b: the whole thing, free to redraw its outline
                free = dream("The %spicture shows %s, an existing 3D model. Make it again %s. Its outline may be redrawn as this way of making wants. It stands alone, "
                             "in the same place and about the same size, on a plain white background." % ("first " if two else "", what, way),
                             args.seed, refs, start=source, step=st)
                rows["b"].append(free)
                alpha = alpha_of(client, png(free)).resize((N, N))
                m = np.asarray(alpha) > 127
                flat = dream(DELIGHT % what, args.seed + 9, [free])
                m2 = m & (np.asarray(alpha_of(client, png(flat)).resize((N, N))) > 127)
                I = (np.asarray(free, dtype=np.float64) / 255.0) ** 2.2
                A = (np.asarray(flat, dtype=np.float64) / 255.0) ** 2.2
                gain = np.clip(masked_soft(A @ LUMA, m2, args.broad) / np.maximum(masked_soft(I @ LUMA, m, args.broad), 1e-3), 0.5, 2.0)
                delit = np.clip(I * np.where(m, gain, 1.0)[..., None], 0.0, 1.0)
                img = Image.fromarray((delit ** (1.0 / 2.2) * 255).astype(np.uint8))
                to_item("b_%s_%s_w%03d" % (prop, look, w), prop, img, alpha, box, {"look": look, "weight": w})
                rec["w%03d" % w] = {"texture_changed_inside": round(float(np.abs(T - S0)[m0].mean()), 3),
                                    "texture_changed_outside": round(float(np.abs(T - S0)[~m0].mean()), 4),
                                    "free_changed_inside": round(float(np.abs(I - S0)[m0].mean()), 3),
                                    "free_outline_overlap_with_the_source": round(float((m & m0).sum()) / max(float((m | m0).sum()), 1.0), 3)}
                json.dump({"items": items, "textures": textures}, open(os.path.join(args.out, "existing_items.json"), "w", encoding="utf-8"), indent=1)
            R["%s_%s" % (prop, look)] = rec
            for k, row in rows.items():
                strip = Image.new("RGB", (384 * 5 + 16, 384), (255, 255, 255))
                for i, im in enumerate(row):
                    strip.paste(im.resize((384, 384), Image.LANCZOS), (i * 388, 0))
                strip.save(os.path.join(args.out, "steps_%s_%s_%s.jpg" % (k, prop, look)), quality=90)
            R["seconds"]["%s_%s" % (prop, look)] = round(time.perf_counter() - t0, 1)
            json.dump(R, open(os.path.join(args.out, "existing_results.json"), "w"), indent=1)
    json.dump({"items": items, "textures": textures}, open(os.path.join(args.out, "existing_items.json"), "w", encoding="utf-8"), indent=1)
    print(json.dumps(R), flush=True)
    print("EXISTING DONE", flush=True)


if __name__ == "__main__":
    main()
