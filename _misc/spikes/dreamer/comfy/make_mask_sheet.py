"""Dreamer spike: contact sheet for ``object_mask_round_trip.py``.  Needs Pillow.

    python make_mask_sheet.py <frames_dir> <results_dir> <out.jpg>
"""

import os
import sys

from PIL import Image, ImageDraw

frames, results, out = sys.argv[1:4]
tags = ["A_00", "A_04", "A_07", "B_04", "B_07"]
rows = [("grey viewport", frames, "%s_colour.png"), ("object IDs", frames, "%s_ids.png")]
for style in ("photo", "watercolor"):
    for method in ("names", "key", "key_only_ids"):
        rows.append(("%s, %s" % (style, method), results, style + "_" + method + "_%s.png"))
w = 384
first = Image.open(os.path.join(frames, "A_00_colour.png"))
h = int(first.height * w / first.width)
sheet = Image.new("RGB", (w * len(tags), h * len(rows)), "white")
d = ImageDraw.Draw(sheet)
for r, (label, folder, pattern) in enumerate(rows):
    for c, tag in enumerate(tags):
        im = Image.open(os.path.join(folder, pattern % tag)).convert("RGB").resize((w, h), Image.LANCZOS)
        sheet.paste(im, (c * w, r * h))
    d.rectangle((0, r * h, 8 + 7 * len(label), r * h + 14), fill=(0, 0, 0))
    d.text((4, r * h + 2), label, fill=(255, 255, 255))
sheet.save(out, quality=85)
print("ok", sheet.size)
