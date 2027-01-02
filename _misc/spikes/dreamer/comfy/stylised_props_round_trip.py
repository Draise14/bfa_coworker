"""Dreamer spike, test 2c: super-stylised props, in 3D, with and without delighting.  Throwaway (not shipped).

How far does a strong look go into 3D, and what does delighting do to it?  Per look and per prop:
  the prop as it shows in the view, cut out  ->  dreamt alone and whole in the look, free to redraw its outline
  ->  three versions of that picture: as painted (delight 0), half delit (50), delit (100)
  ->  one splat of each.
The props are placed where they stood and shown without lamps and under lamps by the viewport script.

    python stylised_props_round_trip.py --url ... --view view.png --masks <dir> --out <dir> --comfy-output <dir>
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
from segment_and_splat_round_trip import cut_out                 # noqa: E402
from style_weight_round_trip import N, job                       # noqa: E402
from triposplat_round_trip import build as splat_job             # noqa: E402

LOOKS = {
    "inkwash": "a watercolour and ink-wash painting with very heavy bleeding: wet-in-wet washes that run and bloom far past the drawing, ink lines that feather "
               "into the wet paper, pigment pooling dark at the edges, drips, and large areas left as bare paper",
    "fauve": "a Fauvist oil painting in thick impasto: a loaded brush and a palette knife scraped across the form, raw unmixed colour straight from the tube "
             "(vermilion, viridian, cobalt blue, lemon yellow), rough expressive strokes that show their ridges, and heavy dark contour strokes",
}
PROPS = {"gnome": "a garden gnome with a tall pointed hat, a long beard, a coat and boots", "chair": "a plump old armchair", "table": "a small round wooden table on one leg"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--view", required=True)
    ap.add_argument("--masks", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--fine", type=int, default=24)
    ap.add_argument("--seed", type=int, default=41)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    view = Image.open(args.view).convert("RGB").resize((N, N), Image.LANCZOS)
    R, items = {"seconds": {}}, []

    def dream(prompt, seed, refs):
        ups = {"dreamer_sp_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        data, _t = timed_job(client, job(prompt, seed, list(ups)), ups)
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))

    def splat(name, cut):
        client.upload_image("dreamer_splat_in.png", png(cut))
        pat = os.path.join(args.comfy_output, "**", "*.ply")
        before = set(glob.glob(pat, recursive=True))
        client.wait(client.submit(splat_job("scene", args.gaussians, "stylised_" + name, 4)), poll=0.25, timeout=900)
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

    for look, style in LOOKS.items():
        t0 = time.perf_counter()
        strips = []
        for prop, what in PROPS.items():
            mask = np.asarray(Image.open(os.path.join(args.masks, "mask_%s.png" % prop)).convert("RGBA").split()[-1].resize((N, N))) > 127
            cut, box = cut_out(view, mask)
            source = Image.new("RGB", (N, N), (255, 255, 255))
            source.paste(cut, (0, 0), cut)
            painted = dream("The picture shows %s as a plain 3D model, perhaps with parts missing where other things stood in front of it. Paint it whole, as %s. "
                            "It is super-stylised: its outline may be redrawn boldly and its shapes exaggerated, as this way of painting wants. It stands alone, "
                            "roughly where it is and about the same size, on a plain white background with nothing else in the picture." % (what, style),
                            args.seed, [source])
            alpha = alpha_of(client, png(painted)).resize((N, N))
            m = np.asarray(alpha) > 127
            # delit: the flat repaint gives the broad colour, the painting keeps its fine drawing
            flat = dream(DELIGHT % what, args.seed + 9, [painted])
            m2 = m & (np.asarray(alpha_of(client, png(flat)).resize((N, N))) > 127)
            I = (np.asarray(painted, dtype=np.float64) / 255.0) ** 2.2
            A = (np.asarray(flat, dtype=np.float64) / 255.0) ** 2.2
            broad = np.where(m2[..., None], masked_soft(A, m2, 10), masked_soft(A, m2, 40))
            li = I @ LUMA
            fine = np.where(m, li / np.maximum(masked_soft(li, m, args.fine), 1e-3), 1.0)
            delit = np.clip(broad * np.clip(fine, 0.4, 2.0)[..., None], 0.0, 1.0)
            versions = {0: I, 50: 0.5 * I + 0.5 * delit, 100: delit}
            # how much of the look's own variation is left: spread of brightness and of colour inside the thing, against the painting
            spread = lambda lin: (float(np.std((lin @ LUMA)[m])), float(np.std((lin - (lin @ LUMA)[..., None])[m])))
            s0 = spread(I)
            rec = {"outline_overlap_with_the_source": round(float((m & (np.asarray(cut.split()[-1]) > 127)).sum()) / max(float((m | (np.asarray(cut.split()[-1]) > 127)).sum()), 1.0), 3)}
            row = [source, painted]
            x0, y0, x1, y1 = box
            side, cx, cy = int(max(x1 - x0, y1 - y0) * 1.25), (x0 + x1) // 2, (y0 + y1) // 2
            for d, lin in versions.items():
                img = Image.fromarray((np.clip(lin, 0.0, 1.0) ** (1.0 / 2.2) * 255).astype(np.uint8))
                white = Image.new("RGB", (N, N), (255, 255, 255))
                white.paste(img, (0, 0), alpha)
                row.append(white)
                rgba = img.convert("RGBA")
                rgba.putalpha(alpha)
                name = "%s_%s_d%03d" % (prop, look, d)
                cut_path = os.path.join(args.out, "cut_%s.png" % name)
                rgba.save(cut_path)
                pic = view.copy()                                 # the view with this version where the prop stood: what the placing is scored against
                pic.paste(img.resize((side, side), Image.LANCZOS), (cx - side // 2, cy - side // 2), alpha.resize((side, side), Image.LANCZOS))
                pic_path = os.path.join(args.out, "picture_%s.png" % name)
                pic.save(pic_path)
                sd = spread(lin)
                rec["d%03d" % d] = {"brightness_variation_kept": round(sd[0] / max(s0[0], 1e-6), 2), "colour_variation_kept": round(sd[1] / max(s0[1], 1e-6), 2)}
                ply = splat(name, rgba)
                if ply:
                    items.append({"name": name, "ply": ply, "cut": cut_path, "box": [int(v) for v in box], "picture": pic_path, "foot_on_floor": True, "rest_on": "floor",
                                  "look": look, "prop": prop, "delight": d})
            R["%s_%s" % (prop, look)] = rec
            strip = Image.new("RGB", (384 * 5 + 16, 384), (255, 255, 255))
            for i, im in enumerate(row):
                strip.paste(im.resize((384, 384), Image.LANCZOS), (i * 388, 0))
            strips.append(strip)
        sheet = Image.new("RGB", (strips[0].size[0], 388 * len(strips) - 4), (255, 255, 255))
        for i, im in enumerate(strips):
            sheet.paste(im, (0, i * 388))
        sheet.save(os.path.join(args.out, "steps_%s.jpg" % look), quality=90)
        R["seconds"][look] = round(time.perf_counter() - t0, 1)
        json.dump(items, open(os.path.join(args.out, "stylised_items.json"), "w", encoding="utf-8"), indent=1)
        json.dump(R, open(os.path.join(args.out, "stylised_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("STYLISED DONE", flush=True)


if __name__ == "__main__":
    main()
