"""Dreamer spike: turn the screenshots of ``live_viewport_spike.py`` into a small GIF.  Needs Pillow.

    python make_clip.py <frames_dir> <out.gif> [width] [frames_per_second]
"""

import glob
import os
import sys

from PIL import Image

frames_dir, out = sys.argv[1], sys.argv[2]
width = int(sys.argv[3]) if len(sys.argv) > 3 else 640
fps = float(sys.argv[4]) if len(sys.argv) > 4 else 10.0
frames = []
for path in sorted(glob.glob(os.path.join(frames_dir, "dream_*.png"))):
    im = Image.open(path).convert("RGB")
    im = im.resize((width, int(im.height * width / im.width)), Image.LANCZOS)
    frames.append(im.quantize(colors=128, method=Image.MEDIANCUT, dither=Image.NONE))
frames[0].save(out, save_all=True, append_images=frames[1:], duration=int(1000 / fps), loop=0, optimize=True)
for name in ("dream_000.png", "dream_015.png", "source_000.png", "source_015.png"):
    path = os.path.join(frames_dir, name)
    if os.path.exists(path):
        im = Image.open(path).convert("RGB")
        im.resize((960, int(im.height * 960 / im.width)), Image.LANCZOS).save(os.path.join(os.path.dirname(out), name.replace(".png", ".jpg")), quality=85)
print("frames", len(frames), "bytes", os.path.getsize(out))
