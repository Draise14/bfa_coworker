"""Dreamer spike: dream weight from a half-finished scene (grey boxes and finished, textured props), three looks.  Throwaway (not shipped).

Two tracks per look, at 0, 25, 50, 75, 100 %:
  scene : the whole view
  thing : one tagged thing only (its mask comes from the 3D scene, not from a segmenter).  It is dreamt large:
          the patch around it is cut from the view and blown up, dreamt inside the mask, and put back through the mask.
25, 50, 75 % hold the view: they start from it and run 5, 6, 7 of 8 steps.
100 % is a directed dream with room to move: it starts from nothing, sees the view only blurred, and is told it may
reshape outlines and add things that belong.

    python half_scene_weight_round_trip.py --url ... --source view.png --mask thing_mask.png --out <dir> --what "<scene>" --thing "<thing>"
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
from comfy_client import ComfyClient                              # noqa: E402
from reference_transfer_round_trip import LOOKS                  # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from style_weight_round_trip import N, job                       # noqa: E402

HOLD = {25: 3, 50: 2, 75: 1}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--source", required=True)
    ap.add_argument("--mask", required=True, help="RGBA render: alpha is where the tagged thing shows")
    ap.add_argument("--out", required=True)
    ap.add_argument("--what", required=True)
    ap.add_argument("--thing", required=True)
    ap.add_argument("--seed", type=int, default=31)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    src = Image.open(args.source).convert("RGB").resize((N, N), Image.LANCZOS)
    seen = Image.open(args.mask).convert("RGBA").split()[-1].resize((N, N), Image.LANCZOS)
    m = np.asarray(seen) > 127
    ys, xs = np.nonzero(m)
    x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
    side = int(min(N, max(x1 - x0, y1 - y0) * 2.0))
    cx, cy = min(max((x0 + x1) // 2, side // 2), N - side // 2), min(max((y0 + y1) // 2, side // 2), N - side // 2)
    box = (cx - side // 2, cy - side // 2, cx - side // 2 + side, cy - side // 2 + side)
    patch = src.crop(box).resize((N, N), Image.LANCZOS)
    patch_mask = seen.crop(box).resize((N, N), Image.LANCZOS)
    src.save(os.path.join(args.out, "source.jpg"), quality=90)
    seen.save(os.path.join(args.out, "mask.png"))
    R = {"errors": [], "patch_side_px": side, "share_of_the_view_tagged": round(float(m.mean()), 4)}
    A = lambda im: np.asarray(im, dtype=np.float32) / 255.0

    def run(tag, prompt, seed, refs, start=None, start_step=0, mask=None):
        ups = {"dreamer_hs_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        if start is not None:
            ups["dreamer_hs_start.png"] = png(start)
        if mask is not None:
            ups["dreamer_hs_mask.png"] = png(mask.convert("RGB"))
        try:
            data, _t = timed_job(client, job(prompt, seed, names, "dreamer_hs_start.png" if start is not None else None, start_step,
                                             "dreamer_hs_mask.png" if mask is not None else None), ups)
        except Exception as ex:
            R["errors"].append("%s: %s" % (tag, str(ex)[-400:]))
            return None
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))

    hold = "Every thing stays exactly where it is and exactly the same size; nothing is added and nothing is taken away."
    free = ("Keep the idea of the picture and roughly where things stand, but this is a free, finished painting of it: outlines may change, shapes may be "
            "redrawn with character, and small things that belong in such a place may be added.")
    for key, look in LOOKS.items():
        t0 = time.perf_counter()
        for w in (25, 50, 75, 100):
            # whole view
            if w < 100:
                im = run("", "Repaint this picture of a 3D scene as %s, painted as %s. Soft even light. %s" % (args.what, look["style"], hold),
                         args.seed, [src], start=src, start_step=HOLD[w])
            else:
                im = run("", "The picture is a rough, blurred view of a 3D scene. Paint %s, as %s. Soft even light. %s" % (args.what, look["style"], free),
                         args.seed, [src.filter(ImageFilter.GaussianBlur(8))])
            if im is not None:
                im.save(os.path.join(args.out, "scene_%s_%03d.jpg" % (key, w)), quality=90)
                d = np.abs(A(im) - A(src)).mean(axis=2)
                R["scene_%s_%03d" % (key, w)] = {"changed_inside_the_thing": round(float(d[m].mean()), 3), "changed_outside_it": round(float(d[~m].mean()), 3)}
            # the tagged thing only, dreamt large in its patch
            grow = 9 if w < 100 else 41                            # at full weight the outline may move a little past the mask
            pm = patch_mask.filter(ImageFilter.MaxFilter(grow)).filter(ImageFilter.GaussianBlur(3))
            if w < 100:
                g = run("", "Repaint %s in this picture, painted as %s. It stays exactly where it is and exactly the same size." % (args.thing, look["style"]),
                        args.seed + 1, [patch], start=patch, start_step=HOLD[w], mask=pm)
            else:
                g = run("", "Paint %s where the rough one stands in this picture, as %s. Its outline may change and it may be redrawn with character." % (args.thing, look["style"]),
                        args.seed + 1, [patch.filter(ImageFilter.GaussianBlur(5))], start=patch, start_step=0, mask=pm)
            if g is not None:
                layer = Image.new("RGB", (N, N))
                layer.paste(g.resize((side, side), Image.LANCZOS), box[:2])
                show = Image.new("L", (N, N), 0)
                show.paste(pm.resize((side, side), Image.LANCZOS), box[:2])
                out = src.copy()
                out.paste(layer, (0, 0), show)
                out.save(os.path.join(args.out, "thing_%s_%03d.jpg" % (key, w)), quality=90)
                g.save(os.path.join(args.out, "patch_%s_%03d.jpg" % (key, w)), quality=90)
                d = np.abs(A(out) - A(src)).mean(axis=2)
                R["thing_%s_%03d" % (key, w)] = {"changed_inside_the_thing": round(float(d[m].mean()), 3), "changed_outside_it": round(float(d[~m].mean()), 3)}
        R["seconds_" + key] = round(time.perf_counter() - t0, 1)
    patch.save(os.path.join(args.out, "patch_source.jpg"), quality=90)
    json.dump(R, open(os.path.join(args.out, "half_scene_weight_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("HALF SCENE DONE", flush=True)


if __name__ == "__main__":
    main()
