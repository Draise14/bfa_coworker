"""Dreamer spike: side-by-side GIF from the ``.npy`` result stacks of ``stability_poke.py``.  Needs Pillow and numpy.

    python make_compare_clip.py <dir> <out.gif> <left_run> <right_run> [frames_per_second]
"""

import os
import sys

import numpy as np
from PIL import Image, ImageDraw

folder, out, left, right = sys.argv[1:5]
fps = float(sys.argv[5]) if len(sys.argv) > 5 else 10.0
a = np.load(os.path.join(folder, left + ".npy"))
b = np.load(os.path.join(folder, right + ".npy"))
frames = []
for x, y in zip(a, b):
    im = Image.fromarray(np.concatenate([x, np.full((x.shape[0], 6, 3), 255, np.uint8), y], axis=1))
    d = ImageDraw.Draw(im)
    d.text((8, 6), left, fill=(255, 255, 255))
    d.text((x.shape[1] + 14, 6), right, fill=(255, 255, 255))
    frames.append(im.quantize(colors=160, dither=Image.NONE))
frames[0].save(out, save_all=True, append_images=frames[1:], duration=int(1000 / fps), loop=0, optimize=True)
strip = np.concatenate([np.concatenate(list(s[20:25]), axis=1) for s in (a, b)], axis=0)
Image.fromarray(strip).save(os.path.splitext(out)[0] + "_strip.jpg", quality=85)
print("frames", len(frames), "bytes", os.path.getsize(out))
