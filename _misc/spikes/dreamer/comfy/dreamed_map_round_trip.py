"""Dreamer spike: what was "dreamed on" (paint over existing geometry) and what was "dreamed" (new)?

Throwaway (not shipped).  Plain Python (numpy, Pillow) against a running ComfyUI that has a background
remover (BiRefNet) and a geometry estimator (MoGe):

    python dreamed_map_round_trip.py --url http://127.0.0.1:8188 --blockout blockout_0.png --dream dream_0.png --out <dir>

Inputs are one blockout capture in flat key colours and the dream made from it, same camera.

* Where the artist's objects are comes from the blockout itself: each part has its own key colour.
  (In an add-on this is the object-ID picture.)
* Where the dream's subject is comes from the background remover run on the dream.
* Whether the surface changed inside an object comes from the geometry estimator run on **both**
  pictures: the same estimator, the same camera, so its two normal maps can be compared directly.

Every pixel then falls in one of five kinds:

  dreamed on          the dream's subject over one of the artist's objects, surface about the same
  dreamed on, raised  same, but the surface direction changed a lot (arms on a plain body, a brim)
  dreamed, new        the dream's subject where the artist had no object (it grew, or it is new)
  lost                one of the artist's objects where the dream shows no subject
  surroundings        everything else

and the "new" areas are split into separate patches, each with its size and the object it touches.
"""

import argparse
import io
import json
import os
import sys
import time
from collections import deque

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient  # noqa: E402

# name, lowest hue, highest hue (degrees), least saturation.  Red wraps round zero.
# Lit surfaces wash out, so the limits are low wherever no other surface shares the hue; only the blue
# body has to stay clear of the pale blue backdrop.
PARTS = [("Hat", 345, 12, 0.40), ("Head", 12, 40, 0.30), ("Beard", 40, 75, 0.35), ("Stone", 160, 200, 0.45),
         ("Body", 215, 252, 0.62), ("Boots", 255, 300, 0.35), ("Nose", 300, 345, 0.18)]
TINT = {"on": (60, 130, 255), "raised": (255, 215, 0), "new": (255, 120, 20), "lost": (235, 40, 200)}


def hsv(rgb):
    a = rgb.astype(np.float32) / 255.0
    mx, mn = a.max(-1), a.min(-1)
    d = mx - mn
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    h = np.zeros_like(mx)
    m = d > 1e-6
    rm, gm, bm = m & (mx == r), m & (mx == g) & (mx != r), m & (mx == b) & (mx != r) & (mx != g)
    h[rm] = ((g - b)[rm] / d[rm]) % 6.0
    h[gm] = (b - r)[gm] / d[gm] + 2.0
    h[bm] = (r - g)[bm] / d[bm] + 4.0
    return h * 60.0, np.where(mx > 1e-6, d / np.maximum(mx, 1e-6), 0.0), mx


def part_map(blockout):
    h, s, v = hsv(blockout)
    out = np.zeros(h.shape, dtype=np.int32)                    # 0 = no object
    for n, (_name, lo, hi, sat) in enumerate(PARTS, start=1):
        hue = ((h >= lo) | (h < hi)) if lo > hi else ((h >= lo) & (h < hi))
        out[hue & (s >= sat) & (v > 0.15)] = n
    return out


def patches(mask, parts, step=4):
    """Connected patches of ``mask`` on a coarser grid.  Returns a list of dicts and a label picture."""
    small = mask[::step, ::step]
    lab = np.zeros(small.shape, dtype=np.int32)
    found, n = [], 0
    hh, ww = small.shape
    for y0, x0 in zip(*np.nonzero(small)):
        if lab[y0, x0]:
            continue
        n += 1
        lab[y0, x0] = n
        todo, cells = deque([(y0, x0)]), []
        while todo:
            y, x = todo.popleft()
            cells.append((y, x))
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                yy, xx = y + dy, x + dx
                if 0 <= yy < hh and 0 <= xx < ww and small[yy, xx] and not lab[yy, xx]:
                    lab[yy, xx] = n
                    todo.append((yy, xx))
        ys, xs = np.array([c[0] for c in cells]), np.array([c[1] for c in cells])
        box = [int(xs.min() * step), int(ys.min() * step), int((xs.max() + 1) * step), int((ys.max() + 1) * step)]
        y1, y2, x1, x2 = max(0, box[1] - 3 * step), box[3] + 3 * step, max(0, box[0] - 3 * step), box[2] + 3 * step
        near = parts[y1:y2, x1:x2]
        near = near[near > 0]
        touches = PARTS[int(np.bincount(near).argmax()) - 1][0] if near.size else None
        found.append({"id": n, "pixels": int(len(cells) * step * step), "box": box, "touches": touches})
    return found, lab


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--blockout", required=True)
    ap.add_argument("--dream", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fov", type=float, default=39.6, help="horizontal field of view of the camera, degrees (50 mm on a 36 mm sensor)")
    ap.add_argument("--raised-angle", type=float, default=38.0)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=600.0)
    client.upload_image("dreamer_map_dream.png", open(args.dream, "rb").read())
    client.upload_image("dreamer_map_blockout.png", open(args.blockout, "rb").read())
    wf = {"a": {"class_type": "LoadImage", "inputs": {"image": "dreamer_map_dream.png"}},
          "b": {"class_type": "LoadImage", "inputs": {"image": "dreamer_map_blockout.png"}},
          "bgm": {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": "birefnet.safetensors"}},
          "m": {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["bgm", 0], "image": ["a", 0]}},
          "mi": {"class_type": "MaskToImage", "inputs": {"mask": ["m", 0]}},
          "s_mask": {"class_type": "SaveImage", "inputs": {"images": ["mi", 0], "filename_prefix": "dmap_subject"}},
          "moge": {"class_type": "LoadMoGeModel", "inputs": {"model_name": "moge_2_vitl_normal_fp16.safetensors"}}}
    for key in ("a", "b"):
        wf["g" + key] = {"class_type": "MoGeInference", "inputs": {"moge_model": ["moge", 0], "image": [key, 0], "resolution_level": 9, "fov_x_degrees": args.fov,
                                                                    "batch_size": 1, "force_projection": True, "apply_mask": False, "refine_steps": 3}}
        for what in ("depth", "normal_opengl"):
            wf["r%s_%s" % (key, what)] = {"class_type": "MoGeRender", "inputs": {"moge_geometry": ["g" + key, 0], "output": what}}
            wf["s%s_%s" % (key, what)] = {"class_type": "SaveImage", "inputs": {"images": ["r%s_%s" % (key, what), 0], "filename_prefix": "dmap_%s_%s" % (what, key)}}
    t0 = time.perf_counter()
    refs = client.wait(client.submit(wf), poll=0.2, timeout=600)
    seconds = time.perf_counter() - t0
    got = {}
    for ref in refs:
        for tag in ("dmap_subject", "dmap_depth_a", "dmap_depth_b", "dmap_normal_opengl_a", "dmap_normal_opengl_b"):
            if ref["filename"].startswith(tag + "_"):
                got[tag] = Image.open(io.BytesIO(client.fetch_image(ref))).convert("RGB")
    dream = Image.open(args.dream).convert("RGB")
    size = dream.size
    blockout = Image.open(args.blockout).convert("RGB").resize(size)
    parts = part_map(np.asarray(blockout))
    obj = parts > 0
    subject = np.asarray(got["dmap_subject"].resize(size).convert("L")) > 127
    na = np.asarray(got["dmap_normal_opengl_a"].resize(size).filter(ImageFilter.GaussianBlur(4)), dtype=np.float32) / 127.5 - 1.0
    nb = np.asarray(got["dmap_normal_opengl_b"].resize(size).filter(ImageFilter.GaussianBlur(4)), dtype=np.float32) / 127.5 - 1.0
    na /= np.maximum(1e-6, np.linalg.norm(na, axis=-1, keepdims=True))
    nb /= np.maximum(1e-6, np.linalg.norm(nb, axis=-1, keepdims=True))
    angle = np.degrees(np.arccos(np.clip((na * nb).sum(-1), -1.0, 1.0)))
    on = subject & obj
    raised = on & (angle > args.raised_angle)
    raised = np.asarray(Image.fromarray((raised * 255).astype(np.uint8)).filter(ImageFilter.MedianFilter(9))) > 127   # drop speckle
    raised &= on
    new = subject & ~obj
    lost = obj & ~subject
    kinds = {"on": on & ~raised, "raised": raised, "new": new, "lost": lost}

    total = float(parts.size)
    R = {"seconds_in_comfyui": round(seconds, 1), "size": list(size), "raised_angle_degrees": args.raised_angle,
         "share_of_picture": {k: round(float(v.sum()) / total, 4) for k, v in kinds.items()},
         "subject_share": round(float(subject.mean()), 4), "objects_share": round(float(obj.mean()), 4), "per_object": {}}
    for n, (name, *_r) in enumerate(PARTS, start=1):
        m = parts == n
        if m.sum() < 50:
            continue
        R["per_object"][name] = {"pixels": int(m.sum()), "kept_by_dream": round(float((m & subject).sum()) / m.sum(), 3),
                                 "surface_changed": round(float((m & raised).sum()) / m.sum(), 3),
                                 "mean_normal_change_degrees": round(float(angle[m & subject].mean()) if (m & subject).any() else 0.0, 1)}
    every, _lab = patches(new, parts)
    found = sorted([f for f in every if f["pixels"] >= 300], key=lambda f: -f["pixels"])
    R["new_patches"] = found[:12]
    R["new_patches_dropped_as_too_small"] = len(every) - len(found)

    def overlay(base, alpha=0.55):
        arr = np.asarray(base, dtype=np.float32).copy()
        grey = arr.mean(-1, keepdims=True) * 0.55 + 40.0
        out = np.where((subject | obj)[..., None], arr, grey)
        for k, m in kinds.items():
            out[m] = out[m] * (1.0 - alpha) + np.array(TINT[k], dtype=np.float32) * alpha
        return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8))

    tw = 512
    panels = [blockout, dream, overlay(dream), got["dmap_normal_opengl_b"].resize(size), got["dmap_normal_opengl_a"].resize(size)]
    boxed = panels[2].copy()
    draw = ImageDraw.Draw(boxed)
    for f in found[:8]:
        draw.rectangle(f["box"], outline=(255, 255, 255), width=3)
        draw.text((f["box"][0] + 5, f["box"][1] + 4), str(f["id"]), fill=(255, 255, 255))
    panels[2] = boxed
    sheet = Image.new("RGB", (tw * len(panels) + 4 * (len(panels) - 1), tw), (255, 255, 255))
    for i, im in enumerate(panels):
        sheet.paste(im.resize((tw, tw), Image.LANCZOS), (i * (tw + 4), 0))
    sheet.save(os.path.join(args.out, "dreamed_map_sheet.jpg"), quality=88)
    boxed.save(os.path.join(args.out, "dreamed_map.jpg"), quality=90)
    with open(os.path.join(args.out, "dreamed_map_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)


if __name__ == "__main__":
    main()
