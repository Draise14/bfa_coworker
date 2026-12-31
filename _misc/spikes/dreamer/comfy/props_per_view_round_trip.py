"""Dreamer spike: the things in the surroundings, found view by view, dreamed one at a time, made into splats.

Throwaway (not shipped).  The surroundings are one all-round picture on the world.  Depth estimates could
not read it.  This goes the other way: no depth estimate at all.

1. **Look around**: eight level views, 90 degrees wide, 45 degrees apart, cut from the all-round picture.
   Every thing is whole in at least one of them.
2. **Find**: the segmenter is asked for each word in every view.  A thing is taken from a view only if its
   outline does not touch that view's border (cut-off things are left to a neighbouring view; things too
   tall for any view, like trees, stay on the dome).
3. **Where**: the floor is known (z = 0) and so is the eye.  The lowest point of the thing's outline is
   where it stands; the ray through it meets the floor at a known distance.  Things on the stage's safe
   zone or beyond the far band are left out.
4. **Same thing twice**: a thing seen in two views is kept once, from the view where it is most central.
5. **Dream per thing** (``--redream``): the cut-out is small and pale.  The image model redraws that one
   thing alone on white, larger and crisp; its background is then removed.
6. **Splat**: each goes through the splat generator on its own.

Writes the views with what was found, the cut-outs, the per-thing dreams, the splats, and a list of items
for the viewport script (each with the view it was found in, so it can be fitted through that view).

    python props_per_view_round_trip.py --url http://127.0.0.1:8199 --panorama cube_out_360.png --out <dir> --comfy-output <dir>
        --eye 3.0 --origin 3.899,-6.593 --heading 120.6 --stage 0,0 --clear 3.0 --far 22 --things "fallen log,fern,rock,tree stump,bush,tree"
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
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                              # noqa: E402
from object_mask_round_trip import build as klein                # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from segment_and_splat_round_trip import detect, tidy, cut_out, fill_holes, COLOURS   # noqa: E402
from triposplat_round_trip import build as splat_job             # noqa: E402
from walk_out_round_trip import axes, look_up_all_round          # noqa: E402

N, K = 1024, 0.5
REDREAM = ("Redraw this one thing, %s, alone on a plain pure white background: the whole thing, larger, filling most of the picture, crisp and clear "
           "with no mist over it, lit softly from above. Keep its shape, its colours and the same hand-painted style with dark outlines. "
           "Nothing else in the picture: no ground, no shadow, no other plants.")


def detect_each(client, things, threshold):
    """One job per word: a word that finds nothing makes its job fail (an empty batch cannot be saved), and must not take the others with it."""
    out, nothing = [], []
    for word in things:
        try:
            out += detect(client, [word], threshold)
        except Exception:
            nothing.append(word)
    return out, nothing


def alpha_of(client, png):
    """What is not background in a picture (the background-removal model)."""
    client.upload_image("dreamer_prop_alpha_in.png", png)
    wf = {"a": {"class_type": "LoadImage", "inputs": {"image": "dreamer_prop_alpha_in.png"}},
          "bgm": {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": "birefnet.safetensors"}},
          "m": {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["bgm", 0], "image": ["a", 0]}},
          "mi": {"class_type": "MaskToImage", "inputs": {"mask": ["m", 0]}},
          "s": {"class_type": "SaveImage", "inputs": {"images": ["mi", 0], "filename_prefix": "dprop_alpha"}}}
    refs = client.wait(client.submit(wf), poll=0.2, timeout=600)
    ref = [r for r in refs if r.get("filename", "").startswith("dprop_alpha_")][-1]
    return Image.open(io.BytesIO(client.fetch_image(ref))).convert("L")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--panorama", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--eye", type=float, default=3.0)
    ap.add_argument("--origin", default="0,0")
    ap.add_argument("--heading", type=float, default=0.0)
    ap.add_argument("--stage", default="0,0")
    ap.add_argument("--clear", type=float, default=3.0)
    ap.add_argument("--far", type=float, default=22.0)
    ap.add_argument("--things", default="fallen log,fern,rock,tree stump,bush,tree")
    ap.add_argument("--threshold", type=float, default=0.5)
    ap.add_argument("--most", type=int, default=6, help="at most this many things are made into splats, the largest first")
    ap.add_argument("--redream", action="store_true")
    ap.add_argument("--gaussians", type=int, default=131072)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    ox, oy = [float(x) for x in args.origin.split(",")]
    sx, sy = [float(x) for x in args.stage.split(",")]
    h = math.radians(args.heading)
    M = np.array([[math.cos(h), math.sin(h), 0.0], [math.sin(h), -math.cos(h), 0.0], [0.0, 0.0, 1.0]])   # the picture's own frame into the scene
    eye = np.array([ox, oy, args.eye])
    pano = np.asarray(Image.open(args.panorama).convert("RGB"), dtype=np.float64)
    things = [t.strip() for t in args.things.split(",") if t.strip()]
    g = (np.arange(N) + 0.5) / N
    S, T = np.meshgrid(g, g)
    R = {"views": {}, "left_out": {}, "things": {}, "eye": [round(float(x), 3) for x in eye]}
    found, sheets = [], []
    t_all = time.perf_counter()
    for yaw in (0.0, 45.0, 90.0, 135.0, 180.0, -135.0, -90.0, -45.0):
        f, r, u = axes(yaw, 0.0)
        d = f[None, None, :] + r[None, None, :] * ((S - 0.5) / K)[..., None] + u[None, None, :] * ((0.5 - T) / K)[..., None]
        view = Image.fromarray(look_up_all_round(d, pano).astype(np.uint8))
        tag = "view_%+04d" % yaw
        path = os.path.join(args.out, tag + ".png")
        view.save(path)
        client.upload_image("dreamer_seg_in.png", open(path, "rb").read())
        t0 = time.perf_counter()
        raw, nothing = detect_each(client, things, args.threshold)
        kept = tidy(raw, 0.0008)
        fw, rw, uw = M @ f, M @ r, M @ u
        over = np.asarray(view, dtype=np.float32).copy()
        notes = []
        for word, m in kept:
            ys, xs = np.nonzero(m)
            x0, x1, y0, y1 = int(xs.min()), int(xs.max()) + 1, int(ys.min()), int(ys.max()) + 1
            why = None
            if x0 <= 3 or y0 <= 3 or x1 >= N - 3 or y1 >= N - 3:
                why = "cut off by the edge of this view"
            cxp, cyp = (x0 + x1) / 2.0 / N, (y0 + y1) / 2.0 / N
            foot = fw + rw * ((cxp - 0.5) / K) + uw * ((0.5 - y1 / N) / K)
            mid = f + r * ((cxp - 0.5) / K) + u * ((0.5 - cyp) / K)
            mid = mid / np.linalg.norm(mid)
            stands = None
            if why is None:
                if foot[2] > -1e-3:
                    why = "its lowest point is not below the horizon"
                else:
                    stands = eye + foot * (-eye[2] / foot[2])
                    dist = float(np.hypot(stands[0] - ox, stands[1] - oy))
                    if dist > args.far:
                        why = "beyond the far band (%.0f m away)" % dist
                    elif float(np.hypot(stands[0] - sx, stands[1] - sy)) < args.clear:
                        why = "on the stage's safe zone"
            c = np.array(COLOURS[things.index(word) % len(COLOURS)] if why is None else (150, 150, 150), dtype=np.float32)
            over[m] = over[m] * 0.55 + c * 0.45
            notes.append((word, [x0, y0, x1, y1], why))
            if why is None:
                found.append({"word": word, "mask": m, "box": [x0, y0, x1, y1], "yaw": yaw, "view": path, "dir": mid, "central": float(mid @ f),
                              "stands": stands, "size": float(m.mean()), "target": [float(x) for x in (eye + fw)]})
            else:
                R["left_out"][why.split(" (")[0]] = R["left_out"].get(why.split(" (")[0], 0) + 1
        pic = Image.fromarray(over.astype(np.uint8))
        dr = ImageDraw.Draw(pic)
        for word, box, why in notes:
            dr.rectangle(box, outline=(150, 150, 150) if why else (255, 255, 255), width=2)
            dr.text((box[0] + 4, box[1] + 3), word if why is None else word + " (left out)", fill=(255, 255, 255))
        sheets.append(pic.resize((512, 512)))
        R["views"][tag] = {"words_that_found_nothing": nothing, "found": len(kept), "taken": sum(1 for n in notes if n[2] is None), "seconds": round(time.perf_counter() - t0, 1)}
    sheet = Image.new("RGB", (516 * 4 - 4, 516 * 2 - 4), (255, 255, 255))
    for i, im in enumerate(sheets):
        sheet.paste(im, ((i % 4) * 516, (i // 4) * 516))
    sheet.save(os.path.join(args.out, "props_found.jpg"), quality=86)

    # the same thing seen in two views: keep the one nearest the middle of its view
    found.sort(key=lambda a: -a["central"])
    single = []
    for a in found:
        if any(b["word"] == a["word"] and float(a["dir"] @ b["dir"]) > math.cos(math.radians(7.0)) for b in single):
            R["left_out"]["seen again in a neighbouring view"] = R["left_out"].get("seen again in a neighbouring view", 0) + 1
            continue
        single.append(a)
    single.sort(key=lambda a: -a["size"])
    R["things_found_once_each"] = len(single)
    R["looking_and_finding_seconds"] = round(time.perf_counter() - t_all, 1)
    items, tiles = [], []
    for n, a in enumerate(single[:args.most]):
        name = "%s_%d" % (a["word"].replace(" ", "_"), n + 1)
        rec = {"word": a["word"], "found_in_view": "%+04d" % a["yaw"], "box": a["box"], "stands_at": [round(float(x), 2) for x in a["stands"]],
               "metres_from_the_eye": round(float(np.hypot(a["stands"][0] - ox, a["stands"][1] - oy)), 2), "pixels_wide": a["box"][2] - a["box"][0]}
        try:
            mask = fill_holes(a["mask"])
            square, box = cut_out(Image.open(a["view"]).convert("RGB"), mask)
            cut_path = os.path.join(args.out, "cut_%s.png" % name)
            square.save(cut_path)
            feed = square
            if args.redream:
                white = Image.new("RGB", square.size, (255, 255, 255))
                white.paste(square, (0, 0), square)
                buf = io.BytesIO()
                white.save(buf, format="PNG")
                t0 = time.perf_counter()
                data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, 21 + n, ["dreamer_prop_in.png"], 1024, 1024, REDREAM % ("a " + a["word"])), {"dreamer_prop_in.png": buf.getvalue()})
                alpha = alpha_of(client, data).resize((1024, 1024))
                feed = Image.open(io.BytesIO(data)).convert("RGB").resize((1024, 1024))
                feed.putalpha(alpha)
                feed.save(os.path.join(args.out, "dream_%s.png" % name))
                rec["dream_seconds"] = round(time.perf_counter() - t0, 1)
                rec["dream_fills_share_of_picture"] = round(float((np.asarray(alpha) > 127).mean()), 3)
            buf = io.BytesIO()
            feed.save(buf, format="PNG")
            client.upload_image("dreamer_splat_in.png", buf.getvalue())
            pat = os.path.join(args.comfy_output, "**", "*.ply")
            before = set(glob.glob(pat, recursive=True))
            t0 = time.perf_counter()
            refs = client.wait(client.submit(splat_job("scene", args.gaussians, "prop_" + name, 4)), poll=0.25, timeout=900)
            rec["splat_seconds"] = round(time.perf_counter() - t0, 1)
            frames = [Image.open(io.BytesIO(client.fetch_image(r))).convert("RGB") for r in refs if "input" not in r.get("filename", "")]
            row = [square.convert("RGB").resize((256, 256)), feed.convert("RGB").resize((256, 256))] + [fr.resize((256, 256), Image.LANCZOS) for fr in frames[:4]]
            strip = Image.new("RGB", (260 * 6 - 4, 256), (255, 255, 255))
            for i, im in enumerate(row):
                strip.paste(im, (i * 260, 0))
            tiles.append(strip)
            new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
            if new:
                ply = os.path.join(args.out, "splat_%s.ply" % name)
                shutil.copy2(new[-1], ply)
                items.append({"name": name, "ply": ply, "cut": cut_path, "box": box, "picture": a["view"], "foot_on_floor": True, "rest_on": "floor",
                              "camera": {"location": [float(x) for x in eye], "target": a["target"], "lens": 18.0}})
        except Exception as exc:
            rec["error"] = repr(exc)[:300] + " " + json.dumps(getattr(exc, "details", None))[:800]
        R["things"][name] = rec
        with open(os.path.join(args.out, "props_per_view_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)
    if tiles:
        sheet = Image.new("RGB", (tiles[0].size[0], 260 * len(tiles) - 4), (255, 255, 255))
        for i, im in enumerate(tiles):
            sheet.paste(im, (0, i * 260))
        sheet.save(os.path.join(args.out, "props_cut_dream_splat.jpg"), quality=86)
    R["whole_run_seconds"] = round(time.perf_counter() - t_all, 1)
    with open(os.path.join(args.out, "props_items.json"), "w", encoding="utf-8") as fh:
        json.dump(items, fh, indent=1)
    with open(os.path.join(args.out, "props_per_view_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("PROPS DONE", flush=True)


if __name__ == "__main__":
    main()
