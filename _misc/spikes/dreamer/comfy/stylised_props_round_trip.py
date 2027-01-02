"""Dreamer spike, test 2c: super-stylised props, in 3D, with and without delighting.  Throwaway (not shipped).

How far does a strong look go into 3D, and what does delighting do to it?  Per look and per prop:
  the prop as it shows in the view, cut out  ->  dreamt alone and whole in the look, free to redraw its outline
  ->  three versions of that picture: as painted (delight 0), half delit (50), delit (100)
  ->  one splat of each.
The props are placed where they stood and shown without lamps and under lamps by the viewport script.

The refined delighting takes only the broad brightness from the flat repaint, as a gain on the painting, so every speckle and every hue of the
painting stays.  A look can come from a reference picture (--reference): only its way of painting is asked for.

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
LOOKS["splash"] = ("an expressive mixed-media painting: thick acrylic strokes laid with a knife in saturated red, orange, yellow, turquoise and black, "
                   "paint flung and splashed so that it bursts outward, thin black drips running down, flat patches of raw colour")
LOOKS["clay"] = ("a claymation puppet made of plasticine: hand-modelled clay with thumb prints and tool marks, chunky rounded shapes and matte saturated "
                 "colours, photographed on a stop-motion set")
# which versions of each look are built: d = as painted, o = the first delighting, r = the refined delighting, sp = as painted with its spatter kept
PLAN = {"clay": ["d000", "o100", "r050", "r100"], "splash": ["d000", "o100", "r050", "r100", "sp000"], "inkwash": ["r100"], "fauve": ["r100"]}
PROPS = {"gnome": "a garden gnome with a tall pointed hat, a long beard, a coat and boots", "chair": "a plump old armchair", "table": "a small round wooden table on one leg"}


def ply_stats(path):
    """Opacity and size of a splat's Gaussians, read from its file."""
    with open(path, "rb") as f:
        names, kinds, n = [], [], 0
        while True:
            line = f.readline().decode("ascii", "ignore").strip()
            if line.startswith("element vertex"):
                n = int(line.split()[-1])
            elif line.startswith("property"):
                _p, k, nm = line.split()
                names.append(nm)
                kinds.append({"float": "<f4", "double": "<f8", "uchar": "u1", "int": "<i4", "uint": "<u4", "short": "<i2", "ushort": "<u2", "char": "i1"}[k])
            elif line == "end_header":
                break
        a = np.fromfile(f, dtype=np.dtype(list(zip(names, kinds))), count=n)
    out = {"gaussians": int(n)}
    if "opacity" in names:
        o = 1.0 / (1.0 + np.exp(-a["opacity"].astype(np.float64)))
        out.update(faint_share=round(float((o < 0.3).mean()), 3), solid_share=round(float((o > 0.9).mean()), 3))
    if "scale_0" in names:
        sc = np.exp(np.stack([a["scale_%d" % i].astype(np.float64) for i in range(3)], 1))
        out.update(median_size=round(float(np.median(sc.max(1))), 5), flatness=round(float(np.median(sc.min(1) / np.maximum(sc.max(1), 1e-9))), 3))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--view", default="")
    ap.add_argument("--masks", default="")
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", default="")
    ap.add_argument("--reference", default="", help="a picture whose way of painting the 'splash' look takes")
    ap.add_argument("--looks", default="splash,inkwash,fauve")
    ap.add_argument("--stats-of", default="", help="only read the splats in this folder and write their numbers")
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--versions", default="", help="build these versions for every look, instead of the plan (e.g. d000,r100,j050,j100)")
    ap.add_argument("--small", type=int, default=8, help="the joined delighting takes the repaint's brightness at this radius")
    ap.add_argument("--broad", type=int, default=48)
    ap.add_argument("--fine", type=int, default=24)
    ap.add_argument("--seed", type=int, default=41)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    if args.stats_of:
        st = {os.path.basename(f)[6:-4]: ply_stats(f) for f in sorted(glob.glob(os.path.join(args.stats_of, "splat_*.ply")))}
        json.dump(st, open(os.path.join(args.out, "splat_stats_first_run.json"), "w"), indent=1)
        print("STATS DONE", flush=True)
        return
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    view = Image.open(args.view).convert("RGB").resize((N, N), Image.LANCZOS)
    reference = Image.open(args.reference).convert("RGB").resize((N, N), Image.LANCZOS) if args.reference else None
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

    for look in [k for k in args.looks.split(",") if k in LOOKS]:
        style = LOOKS[look]
        t0 = time.perf_counter()
        strips = []
        for prop, what in PROPS.items():
            mask = np.asarray(Image.open(os.path.join(args.masks, "mask_%s.png" % prop)).convert("RGBA").split()[-1].resize((N, N))) > 127
            cut, box = cut_out(view, mask)
            source = Image.new("RGB", (N, N), (255, 255, 255))
            source.paste(cut, (0, 0), cut)
            if look == "splash" and reference is not None:
                painted = dream("The first picture shows %s as a plain 3D model, perhaps with parts missing where other things stood in front of it. Paint it whole in the "
                                "way the second picture is painted: %s. Take only the way of painting from the second picture, never what it shows: no face and no "
                                "person. It is super-stylised: its outline may be redrawn boldly, and flung paint and drips may burst out past it. It stands alone, "
                                "roughly where it is and about the same size, on a plain white background." % (what, style), args.seed, [source, reference])
            else:                                                 # the first run's words, unchanged, so the same painting comes back
                painted = dream("The picture shows %s as a plain 3D model, perhaps with parts missing where other things stood in front of it. Paint it whole, as %s. "
                                "It is super-stylised: its outline may be redrawn boldly and its shapes exaggerated, as this way of painting wants. It stands alone, "
                                "roughly where it is and about the same size, on a plain white background with nothing else in the picture." % (what, style),
                                args.seed, [source])
            alpha = alpha_of(client, png(painted)).resize((N, N))
            m = np.asarray(alpha) > 127
            flat = dream(DELIGHT % what, args.seed + 9, [painted])
            m2 = m & (np.asarray(alpha_of(client, png(flat)).resize((N, N))) > 127)
            I = (np.asarray(painted, dtype=np.float64) / 255.0) ** 2.2
            A = (np.asarray(flat, dtype=np.float64) / 255.0) ** 2.2
            li = I @ LUMA
            # the first delighting: broad colour from the flat repaint, fine brightness from the painting (loses speckles of another hue)
            broad = np.where(m2[..., None], masked_soft(A, m2, 10), masked_soft(A, m2, 40))
            fine = np.where(m, li / np.maximum(masked_soft(li, m, args.fine), 1e-3), 1.0)
            first = np.clip(broad * np.clip(fine, 0.4, 2.0)[..., None], 0.0, 1.0)
            # the refined delighting: only a broad brightness gain, read from the flat repaint, on the painting itself
            gain = np.clip(masked_soft(A @ LUMA, m2, args.broad) / np.maximum(masked_soft(li, m, args.broad), 1e-3), 0.5, 2.0)
            gain = np.where(m, gain, 1.0)[..., None]
            refined = np.clip(I * gain, 0.0, 1.0)
            # the joined delighting: the repaint's brightness at a small radius (shading and contact shadows go), on the painting's own hue and fine detail.
            # Where the repaint changed a colour and not only its light, its brightness is not to be trusted: there the broad gain is used.
            sI, sA = masked_soft(I, m, args.small), masked_soft(A, m2, args.small)
            lI, lA = np.maximum(sI @ LUMA, 1e-3), np.maximum(sA @ LUMA, 1e-3)
            hue_gap = np.abs(sI / lI[..., None] - sA / lA[..., None]).mean(axis=2)
            trust = np.clip(1.0 - hue_gap / 0.45, 0.0, 1.0)
            g_small = np.clip(lA / lI, 0.4, 2.5)
            g_join = np.where(m, trust * g_small + (1.0 - trust) * gain[..., 0], 1.0)[..., None]
            joined = np.clip(I * g_join, 0.0, 1.0)
            # the spatter: everything that is not the white ground belongs to the thing
            far = 255 - np.asarray(painted).min(axis=2).astype(np.int32)
            spatter = Image.fromarray(np.maximum(np.asarray(alpha), np.where(far > 36, 255, 0)).astype(np.uint8)).filter(ImageFilter.GaussianBlur(0.8))
            versions = {"d000": (I, alpha), "o100": (first, alpha), "r050": (0.5 * I + 0.5 * refined, alpha), "r100": (refined, alpha),
                        "j050": (0.5 * I + 0.5 * joined, alpha), "j100": (joined, alpha), "sp000": (I, spatter)}
            hp = lambda lin: lin - np.stack([masked_soft(lin[..., c], m, 6) for c in range(3)], -1)      # what is finer than about 6 px: the speckles
            sp0 = float(np.std(hp(I)[m]))
            sh0 = float(np.std(masked_soft(li, m, args.broad)[m]))
            rec = {}
            row = [source, painted]
            x0, y0, x1, y1 = box
            side, cx, cy = int(max(x1 - x0, y1 - y0) * 1.25), (x0 + x1) // 2, (y0 + y1) // 2
            want = args.versions.split(",") if args.versions else PLAN.get(look, [])
            rec["repaint_trusted_share"] = round(float(trust[m].mean()), 3)
            for tag in ["d000", "o100", "r050", "r100", "j050", "j100", "sp000"]:
                lin, al = versions[tag]
                img = Image.fromarray((np.clip(lin, 0.0, 1.0) ** (1.0 / 2.2) * 255).astype(np.uint8))
                if tag != "d000":
                    white = Image.new("RGB", (N, N), (255, 255, 255))
                    white.paste(img, (0, 0), al)
                    row.append(white)
                rec[tag] = {"fine_shading_left": round(float(np.std((masked_soft(lin @ LUMA, m, args.small) / np.maximum(masked_soft(lin @ LUMA, m, args.broad), 1e-3))[m]))
                                                       / max(float(np.std((masked_soft(li, m, args.small) / np.maximum(masked_soft(li, m, args.broad), 1e-3))[m])), 1e-6), 2),
                            "speckle_kept": round(float(np.std(hp(lin)[m])) / max(sp0, 1e-6), 2),
                            "broad_shading_left": round(float(np.std(masked_soft(lin @ LUMA, m, args.broad)[m])) / max(sh0, 1e-6), 2),
                            "colour_moved": round(float(np.abs(lin - I)[m].mean()), 3)}
                if tag not in want:
                    continue
                rgba = img.convert("RGBA")
                rgba.putalpha(al)
                name = "%s_%s_%s" % (prop, look, tag)
                cut_path = os.path.join(args.out, "cut_%s.png" % name)
                rgba.save(cut_path)
                pic = view.copy()
                pic.paste(img.resize((side, side), Image.LANCZOS), (cx - side // 2, cy - side // 2), al.resize((side, side), Image.LANCZOS))
                pic_path = os.path.join(args.out, "picture_%s.png" % name)
                pic.save(pic_path)
                ply = splat(name, rgba)
                if ply:
                    rec[tag]["splat"] = ply_stats(ply)
                    items.append({"name": name, "ply": ply, "cut": cut_path, "box": [int(v) for v in box], "picture": pic_path, "foot_on_floor": True, "rest_on": "floor",
                                  "look": look, "prop": prop, "version": tag})
            R["%s_%s" % (prop, look)] = rec
            strip = Image.new("RGB", (388 * len(row) - 4, 384), (255, 255, 255))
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
