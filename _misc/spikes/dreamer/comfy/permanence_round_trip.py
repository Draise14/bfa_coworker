"""Dreamer spike: how much of a still survives a small change, and does showing the model its last render help?

Throwaway (not shipped).  Plain Python (needs numpy and Pillow) against a running ComfyUI with FLUX.2 klein 4B:

    python permanence_round_trip.py --url http://127.0.0.1:8188 --frames <dir from object_prompt_poke.py> --out <dir>

Uses the coloured frames of the object poke.  For three small changes (one object's prompt, the
monkey moved, the camera turned 7 degrees) it renders the changed picture two ways:

* ``fresh``  from the new capture alone, same seed as before
* ``carry``  from the new capture plus the previous render as a second reference, with the
             instruction to keep that look

and scores, per object region (from Blender's object-ID pictures), how far the result is from the
previous render (mean difference, 0 to 255).  Regions that were not meant to change should score low.
A run with only the seed changed shows how much the seed alone moves things.
"""

import argparse
import json
import os
import sys
import time

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient  # noqa: E402
from round_trip_real import timed_job  # noqa: E402
from object_mask_round_trip import build  # noqa: E402

STYLE = "a studio product photograph, soft light, shallow depth of field"
KEYS = {"monkey": (229, 57, 53), "ball": (51, 102, 229), "block": (46, 196, 79), "floor": (179, 179, 179), "background": (0, 0, 0)}


def scene_prompt(objects, changed=None):
    parts = ["Redraw this picture as %s." % STYLE]
    for o in objects:
        mat = changed[1] if changed and changed[0] == o["name"] else o["prompt"]
        parts.append("The %s object is made of %s." % (o["colour"], mat))
    parts.append("Do not keep the flat red, blue and green colours. The grey ground stays a plain floor. "
                 "Keep every object's position, size and shape exactly.")
    return " ".join(parts)


def carry_prompt(objects, what_changed, changed=None):
    return ("Image 1 is a 3D scene. Image 2 is the finished render of the same scene from a moment ago. " + what_changed +
            " Render image 1 again with exactly the look, materials, lighting and background of image 2. " +
            " ".join("The %s object in image 1 is made of %s." % (o["colour"], changed[1] if changed and changed[0] == o["name"] else o["prompt"])
                     for o in objects) +
            " Do not keep the flat red, blue and green colours. Follow image 1 for every object's position, size and shape.")


def regions(ids_path):
    a = np.asarray(Image.open(ids_path).convert("RGB"), dtype=np.int32)
    names = list(KEYS)
    d = np.stack([np.abs(a - np.array(KEYS[n])).sum(axis=-1) for n in names], axis=-1)
    return np.array(names)[d.argmin(axis=-1)]


def score(img_a, img_b, reg_a, reg_b):
    a = np.asarray(Image.open(img_a).convert("RGB"), dtype=np.float32)
    b = np.asarray(Image.open(img_b).convert("RGB"), dtype=np.float32)
    diff = np.abs(a - b).mean(axis=-1)
    out = {}
    for n in KEYS:
        m = (reg_a == n) & (reg_b == n)            # pixels that show this thing in both pictures
        out[n] = round(float(diff[m].mean()), 1) if m.sum() > 200 else None
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--frames", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--steps", type=int, default=4)
    ap.add_argument("--model", default="flux-2-klein-4b-fp8.safetensors")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    meta = json.load(open(os.path.join(args.frames, "scene.json"), encoding="utf-8"))
    w, h = meta["size"]
    objs = meta["objects"]
    client = ComfyClient(args.url, timeout=300.0)
    R = {"model": args.model, "steps": args.steps, "size": [w, h], "scores": {}, "ms": {}, "prompts": {}}

    def render(name, tag, prompt, seed=7, previous=None):
        uploads = {"dreamer_a.png": open(os.path.join(args.frames, tag + "_colour.png"), "rb").read()}
        if previous:
            uploads["dreamer_b.png"] = open(previous, "rb").read()
        wf = build(args.model, args.steps, seed, sorted(uploads), w, h, prompt)
        t0 = time.perf_counter()
        data, _t = timed_job(client, wf, uploads)
        R["ms"][name] = round((time.perf_counter() - t0) * 1000.0, 1)
        R["prompts"][name] = prompt
        path = os.path.join(args.out, name + ".png")
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def ids(tag):
        return regions(os.path.join(args.frames, tag + "_ids.png"))

    def save():
        with open(os.path.join(args.out, "permanence_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)

    base = render("base", "A_00", scene_prompt(objs))
    render("base", "A_00", scene_prompt(objs))                                   # again, timing without model load
    seed = render("seed_only", "A_00", scene_prompt(objs), seed=8)
    R["scores"]["seed_only"] = score(base, seed, ids("A_00"), ids("A_00"))

    gold = ("Ball", "brushed gold metal")
    p1 = render("prompt_fresh", "A_00", scene_prompt(objs, gold))
    p2 = render("prompt_carry", "A_00", carry_prompt(objs, "Only one thing changes: the blue object is now brushed gold metal.", gold), previous=base)
    R["scores"]["prompt_fresh"] = score(base, p1, ids("A_00"), ids("A_00"))
    R["scores"]["prompt_carry"] = score(base, p2, ids("A_00"), ids("A_00"))

    m1 = render("move_fresh", "A_02", scene_prompt(objs))
    m2 = render("move_carry", "A_02", carry_prompt(objs, "Since then only the red object has moved and turned."), previous=base)
    R["scores"]["move_fresh"] = score(base, m1, ids("A_00"), ids("A_02"))
    R["scores"]["move_carry"] = score(base, m2, ids("A_00"), ids("A_02"))

    cbase = render("camera_base", "B_00", scene_prompt(objs))
    c1 = render("camera_fresh", "B_01", scene_prompt(objs))
    c2 = render("camera_carry", "B_01", carry_prompt(objs, "Since then only the camera has moved a little to the side."), previous=cbase)
    R["scores"]["camera_fresh"] = score(cbase, c1, ids("B_00"), ids("B_01"))
    R["scores"]["camera_carry"] = score(cbase, c2, ids("B_00"), ids("B_01"))
    R["note"] = ("scores: mean difference to the previous render per region, over pixels showing the same thing in both; "
                 "for the camera turn the pixels are not aligned, so those scores only compare fresh with carry")
    save()

    cells = [["base", "seed_only", "prompt_fresh", "prompt_carry"], ["base", "move_fresh", "move_carry", None], ["camera_base", "camera_fresh", "camera_carry", None]]
    cw = 480
    ch = int(h * cw / w)
    sheet = Image.new("RGB", (cw * 4, ch * 3), "white")
    from PIL import ImageDraw
    d = ImageDraw.Draw(sheet)
    for r, row in enumerate(cells):
        for c, name in enumerate(row):
            if name:
                sheet.paste(Image.open(os.path.join(args.out, name + ".png")).convert("RGB").resize((cw, ch), Image.LANCZOS), (c * cw, r * ch))
                d.rectangle((c * cw, r * ch, c * cw + 8 + 7 * len(name), r * ch + 14), fill=(0, 0, 0))
                d.text((c * cw + 4, r * ch + 2), name, fill=(255, 255, 255))
    sheet.save(os.path.join(args.out, "permanence_sheet.jpg"), quality=86)
    print(json.dumps(R["scores"], indent=1))


if __name__ == "__main__":
    main()
