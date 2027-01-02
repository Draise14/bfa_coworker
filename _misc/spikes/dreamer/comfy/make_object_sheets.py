"""Dreamer spike: contact sheet and clip from ``object_prompt_round_trip.py`` results.  Needs Pillow.

    python make_object_sheets.py <frames_dir> <results_dir> <out_dir>
"""

import os
import sys

from PIL import Image, ImageDraw

frames, results, out = sys.argv[1:4]
os.makedirs(out, exist_ok=True)
styles = ["photo", "pencil", "oil", "watercolor"]
picks = ["A_00", "A_04", "A_07", "B_04", "B_07"]
tags = ["%s_%02d" % (m, i) for m in "AB" for i in range(8)]


def load(path, width):
    im = Image.open(path).convert("RGB")
    return im.resize((width, int(im.height * width / im.width)), Image.LANCZOS)


w = 384
cell = load(os.path.join(frames, "A_00_colour.png"), w)
h = cell.height
sheet = Image.new("RGB", (w * len(picks), h * (len(styles) + 1)), "white")
for c, tag in enumerate(picks):
    sheet.paste(load(os.path.join(frames, tag + "_colour.png"), w), (c * w, 0))
    for r, st in enumerate(styles):
        sheet.paste(load(os.path.join(results, "%s_%s.png" % (st, tag)), w), (c * w, (r + 1) * h))
d = ImageDraw.Draw(sheet)
for r, name in enumerate(["viewport"] + styles):
    d.text((6, r * h + 4), name, fill=(255, 255, 255))
sheet.save(os.path.join(out, "object_prompts_sheet.jpg"), quality=85)

pair = Image.new("RGB", (w * 2, h))
pair.paste(load(os.path.join(results, "photo_A_00.png"), w), (0, 0))
pair.paste(load(os.path.join(results, "photo_no_object_prompts_A_00.png"), w), (w, 0))
pair.save(os.path.join(out, "with_and_without_object_prompts.jpg"), quality=85)

g = 320
gh = int(h * g / w)
clip = []
for tag in tags:
    fr = Image.new("RGB", (g * 2, gh * 2))
    for k, st in enumerate(styles):
        fr.paste(load(os.path.join(results, "%s_%s.png" % (st, tag)), g), ((k % 2) * g, (k // 2) * gh))
    clip.append(fr.quantize(colors=200, dither=Image.NONE))
clip[0].save(os.path.join(out, "object_prompts_four_styles.gif"), save_all=True, append_images=clip[1:], duration=250, loop=0, optimize=True)
print("done", os.path.getsize(os.path.join(out, "object_prompts_four_styles.gif")))
