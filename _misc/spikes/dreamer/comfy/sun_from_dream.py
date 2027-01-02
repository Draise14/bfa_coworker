"""Dreamer spike: guess one sun from a dream.

Throwaway (not shipped).  Plain Python (numpy, Pillow), no model run: it reuses the normal map of the
dream that the geometry estimator already made (``dreamed_map_round_trip.py``).

A dream has its light painted in.  Where the surface faces the light it is brighter.  So, over the
subject's pixels:  brightness = ambient + normal . light.  That is a straight-line fit with four
unknowns.  Colour gets in the way (moss is darker than a beard whichever way it faces), so each
pixel's brightness is first divided by the usual brightness of pixels of its own colour.

    python sun_from_dream.py --dream dream_0.png --normals dmap_normal_opengl_a.png --mask dmap_subject.png
                             --camera 3.9,-6.6,3.0 --target 0,0,1.55 --out <dir>

Writes the direction towards the light in the scene's own axes, and a picture: the dream, its shading
as fitted, and what is left over.
"""

import argparse
import json
import math
import os

import numpy as np
from PIL import Image, ImageFilter


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dream", required=True)
    ap.add_argument("--normals", required=True)
    ap.add_argument("--mask", required=True)
    ap.add_argument("--camera", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    size = (512, 512)
    rgb = np.asarray(Image.open(args.dream).convert("RGB").resize(size, Image.LANCZOS), dtype=np.float64) / 255.0
    nrm = np.asarray(Image.open(args.normals).convert("RGB").resize(size, Image.LANCZOS).filter(ImageFilter.GaussianBlur(2)), dtype=np.float64) / 127.5 - 1.0
    nrm /= np.maximum(np.linalg.norm(nrm, axis=2, keepdims=True), 1e-6)      # x right, y up, z towards the camera
    mask = np.asarray(Image.open(args.mask).convert("L").resize(size), dtype=np.float64) > 127
    lin = rgb ** 2.2
    lum = lin @ np.array([0.2126, 0.7152, 0.0722])

    # "its own colour": coarse bins of hue and saturation
    mx, mn = rgb.max(axis=2), rgb.min(axis=2)
    sat = (mx - mn) / np.maximum(mx, 1e-6)
    r, g, b = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    d = np.maximum(mx - mn, 1e-6)
    hue = np.where(mx == r, ((g - b) / d) % 6.0, np.where(mx == g, (b - r) / d + 2.0, (r - g) / d + 4.0)) / 6.0
    bins = (np.minimum((hue * 12).astype(int), 11) * 3 + np.minimum((sat * 3).astype(int), 2))
    rel = np.zeros_like(lum)
    used = np.zeros_like(mask)
    for k in np.unique(bins[mask]):
        sel = mask & (bins == k)
        if sel.sum() < 200:
            continue
        rel[sel] = lum[sel] / max(float(np.median(lum[sel])), 1e-4)
        used |= sel
    y = np.clip(rel[used], 0.0, 3.0)
    A = np.concatenate([np.ones((y.size, 1)), nrm[used]], axis=1)
    coef, *_ = np.linalg.lstsq(A, y, rcond=None)
    ambient, v = float(coef[0]), coef[1:]
    fit = A @ coef
    r2 = 1.0 - float(((y - fit) ** 2).sum() / ((y - y.mean()) ** 2).sum())
    light_cam = v / max(float(np.linalg.norm(v)), 1e-9)

    cam = np.array([float(x) for x in args.camera.split(",")])
    tgt = np.array([float(x) for x in args.target.split(",")])
    fwd = (tgt - cam) / np.linalg.norm(tgt - cam)
    right = np.cross(fwd, [0.0, 0.0, 1.0])
    right /= np.linalg.norm(right)
    up = np.cross(right, fwd)
    light_world = light_cam[0] * right + light_cam[1] * up + light_cam[2] * (-fwd)
    R = {"pixels_used": int(used.sum()), "ambient": round(ambient, 3), "direct_strength": round(float(np.linalg.norm(v)), 3),
         "share_of_brightness_changes_explained": round(r2, 3),
         "towards_light_in_camera_axes_right_up_towards_camera": [round(float(x), 3) for x in light_cam],
         "towards_light_in_scene_axes": [round(float(x), 3) for x in light_world],
         "height_above_horizon_degrees": round(math.degrees(math.asin(max(-1.0, min(1.0, float(light_world[2]))))), 1),
         "seen_from_the_camera": ("from the right" if light_cam[0] > 0.15 else "from the left" if light_cam[0] < -0.15 else "from straight on") +
                                 (", from above" if light_cam[1] > 0.15 else ", from below" if light_cam[1] < -0.15 else "") +
                                 (", front-lit" if light_cam[2] > 0.3 else ", back-lit" if light_cam[2] < -0.3 else ", from the side")}
    shade = np.zeros_like(lum)
    shade[mask] = np.clip(ambient + nrm[mask] @ v, 0.0, 2.0) / 2.0
    left = np.zeros_like(lum)
    left[used] = np.clip(0.5 + (y - fit) * 0.5, 0.0, 1.0)
    panels = [Image.fromarray((rgb * 255).astype(np.uint8)), Image.fromarray(((nrm * 0.5 + 0.5) * 255).astype(np.uint8)),
              Image.fromarray((shade * 255).astype(np.uint8)).convert("RGB"), Image.fromarray((left * 255).astype(np.uint8)).convert("RGB")]
    sheet = Image.new("RGB", (size[0] * 4 + 12, size[1]), (255, 255, 255))
    for i, im in enumerate(panels):
        sheet.paste(im, (i * (size[0] + 4), 0))
    sheet.save(os.path.join(args.out, "sun_from_dream_sheet.jpg"), quality=86)
    with open(os.path.join(args.out, "sun_from_dream_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)


if __name__ == "__main__":
    main()
