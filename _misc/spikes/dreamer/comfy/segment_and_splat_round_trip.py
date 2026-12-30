"""Dreamer spike: split a dream into named things, then make a Gaussian splat of each one.

Throwaway (not shipped).  Plain Python (numpy, Pillow) against a running ComfyUI that has SAM 3.1 and
the TripoSplat files:

    python segment_and_splat_round_trip.py --url http://127.0.0.1:8188 --dream dream_0.png --out <dir>
                                           --comfy-output <ComfyUI output dir> [--things gnome,mushroom,rock,tree] [--splat gnome,mushroom,rock]

1. **Detect**: for every word in ``--things`` the segmenter returns one mask per thing it finds.
   Masks that are nearly the same are merged, tiny ones dropped.  This is the "queue": a list of
   things in the picture with a name, an outline and a size.
2. **Cut out**: each queued thing is cut from the dream with its mask (transparent outside), on a
   square with some margin.
3. **Splat**: each cut-out named in ``--splat`` goes through TripoSplat on its own; things with the
   same word (several mushrooms) go in together as one cut-out.

Writes a picture of the queue, the cut-outs, the splats (.ply) and renders of each from around.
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
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient  # noqa: E402
from triposplat_round_trip import build as splat_job  # noqa: E402

COLOURS = [(255, 90, 60), (60, 160, 255), (255, 210, 0), (120, 230, 90), (230, 90, 230), (0, 220, 210), (255, 150, 0), (160, 120, 255)]


def detect(client, things, threshold):
    wf = {"ck": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "sam3.1_multiplex_fp16.safetensors"}},
          "img": {"class_type": "LoadImage", "inputs": {"image": "dreamer_seg_in.png"}}}
    for n, word in enumerate(things):
        wf["t%d" % n] = {"class_type": "CLIPTextEncode", "inputs": {"text": word, "clip": ["ck", 1]}}
        wf["d%d" % n] = {"class_type": "SAM3_Detect", "inputs": {"model": ["ck", 0], "image": ["img", 0], "threshold": threshold, "refine_iterations": 2,
                                                                  "individual_masks": True, "conditioning": ["t%d" % n, 0]}}
        wf["m%d" % n] = {"class_type": "MaskToImage", "inputs": {"mask": ["d%d" % n, 0]}}
        wf["s%d" % n] = {"class_type": "SaveImage", "inputs": {"images": ["m%d" % n, 0], "filename_prefix": "dseg%02d" % n}}
    refs = client.wait(client.submit(wf), poll=0.2, timeout=600)
    out = []
    for ref in refs:
        for n, word in enumerate(things):
            if ref["filename"].startswith("dseg%02d_" % n):
                m = np.asarray(Image.open(io.BytesIO(client.fetch_image(ref))).convert("L")) > 127
                if m.any():
                    out.append((word, m))
    return out


def tidy(found, min_share):
    """Drop tiny masks and masks that repeat a larger one of the same word."""
    kept = []
    for word, m in sorted(found, key=lambda f: -int(f[1].sum())):
        if m.mean() < min_share:
            continue
        if any(w == word and (m & k).sum() > 0.8 * m.sum() for w, k in kept):
            continue
        kept.append((word, m))
    return kept


def fill_holes(mask):
    """Close the gaps inside a mask: what the outside cannot reach belongs to the thing."""
    h, w = mask.shape
    pad = Image.new("L", (w + 2, h + 2), 0)
    pad.paste(Image.fromarray((mask * 255).astype(np.uint8)), (1, 1))
    ImageDraw.floodfill(pad, (0, 0), 128)
    return np.asarray(pad)[1:-1, 1:-1] != 128


def cut_out(dream, mask, margin=1.25, size=1024):
    """The thing on a transparent square, centred."""
    soft = Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2))
    ys, xs = np.nonzero(mask)
    x0, x1, y0, y1 = xs.min(), xs.max() + 1, ys.min(), ys.max() + 1
    side = int(max(x1 - x0, y1 - y0) * margin)
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    rgba = dream.convert("RGBA")
    rgba.putalpha(soft)
    square = Image.new("RGBA", (side, side), (255, 255, 255, 0))
    square.paste(rgba, (side // 2 - cx, side // 2 - cy))
    return square.resize((size, size), Image.LANCZOS), [int(x0), int(y0), int(x1), int(y1)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--dream", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--things", default="gnome,mushroom,rock,tree")
    ap.add_argument("--splat", default="gnome,mushroom,rock")
    ap.add_argument("--threshold", type=float, default=0.5)
    ap.add_argument("--gaussians", type=int, default=131072)
    ap.add_argument("--fill-holes", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    dream = Image.open(args.dream).convert("RGB")
    client.upload_image("dreamer_seg_in.png", open(args.dream, "rb").read())
    things = [t.strip() for t in args.things.split(",") if t.strip()]
    t0 = time.perf_counter()
    found = detect(client, things, args.threshold)
    R = {"detect_seconds_including_model_load": round(time.perf_counter() - t0, 1), "threshold": args.threshold,
         "found_before_tidying": len(found), "queue": [], "splats": {}}
    kept = tidy(found, 0.0004)

    # the queue picture: outlines and numbers on the dream
    over = np.asarray(dream, dtype=np.float32).copy()
    for n, (word, m) in enumerate(kept):
        c = np.array(COLOURS[things.index(word) % len(COLOURS)], dtype=np.float32)
        over[m] = over[m] * 0.55 + c * 0.45
    pic = Image.fromarray(over.astype(np.uint8))
    draw = ImageDraw.Draw(pic)
    for n, (word, m) in enumerate(kept):
        ys, xs = np.nonzero(m)
        box = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
        draw.rectangle(box, outline=COLOURS[things.index(word) % len(COLOURS)], width=2)
        draw.text((box[0] + 4, box[1] + 3), "%d %s" % (n + 1, word), fill=(255, 255, 255))
        R["queue"].append({"n": n + 1, "thing": word, "share_of_picture": round(float(m.mean()), 4), "box": box})
    pic.save(os.path.join(args.out, "queue.jpg"), quality=90)

    for word in [w.strip() for w in args.splat.split(",") if w.strip()]:
        masks = [m for w, m in kept if w in [x.strip() for x in word.split("+")]]   # "a+b": the two cut out together
        if not masks:
            R["splats"][word] = {"error": "nothing of that name in the queue"}
            continue
        union = np.logical_or.reduce(masks)
        slug = word.replace("+", "_and_").replace(" ", "_")
        if args.fill_holes:
            filled = fill_holes(union)
            holes = float((filled & ~union).mean())
            union = filled
        square, box = cut_out(dream, union)
        square.save(os.path.join(args.out, "cut_%s.png" % slug))
        buf = io.BytesIO()
        square.save(buf, format="PNG")
        client.upload_image("dreamer_splat_in.png", buf.getvalue())
        pat = os.path.join(args.comfy_output, "**", "*.ply")
        before = set(glob.glob(pat, recursive=True))
        t0 = time.perf_counter()
        rec = {"pieces": len(masks), "box_in_dream": box, "gaussians": args.gaussians}
        if args.fill_holes:
            rec["holes_filled_share_of_picture"] = round(holes, 4)
        try:
            refs = client.wait(client.submit(splat_job("scene", args.gaussians, "seg_" + slug, 8)), poll=0.25, timeout=900)   # "scene" = use the picture's own alpha
            rec["seconds"] = round(time.perf_counter() - t0, 1)
            frames = [Image.open(io.BytesIO(client.fetch_image(r))).convert("RGB") for r in refs if "input" not in r.get("filename", "")]
            tiles = [square.convert("RGB").resize((320, 320))] + [f.resize((320, 320), Image.LANCZOS) for f in frames]
            sheet = Image.new("RGB", (324 * len(tiles) - 4, 320), (255, 255, 255))
            for i, im in enumerate(tiles):
                sheet.paste(im, (i * 324, 0))
            sheet.save(os.path.join(args.out, "splat_%s_sheet.jpg" % slug), quality=86)
            new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
            if new:
                shutil.copy2(new[-1], os.path.join(args.out, "splat_%s.ply" % slug))
                rec["ply_bytes"] = os.path.getsize(new[-1])
        except Exception as exc:
            rec["error"] = repr(exc)[:300] + " " + json.dumps(getattr(exc, "details", None))[:1200]
        R["splats"][word] = rec
        with open(os.path.join(args.out, "segment_and_splat_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)
    with open(os.path.join(args.out, "segment_and_splat_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)


if __name__ == "__main__":
    main()
