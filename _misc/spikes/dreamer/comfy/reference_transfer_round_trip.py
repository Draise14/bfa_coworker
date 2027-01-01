"""Dreamer spike: a reference picture carried onto tagged parts of the view.  Throwaway (not shipped).

A character sheet onto the gnome, a world reference onto the room, in three looks.  The references are
dreamt here (nothing taken from elsewhere), each with clothes and colours the source does not have, so
it shows whether the reference arrived.  Pictures only.

    python reference_transfer_round_trip.py --url ... --scene unlit.png --mask mask_gnome.png --gnome gnome_alone.png --cut cut_gnome.png --box x0,y0,x1,y1 --out <dir>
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
from round_trip_real import timed_job                             # noqa: E402
from style_weight_round_trip import N, STYLES, job               # noqa: E402

LOOKS = {
    "claymation": {"style": STYLES["claymation"], "clothes": "a blue pointed hat, a mustard-yellow coat and a red scarf",
                   "world": "teal painted walls and dark chocolate-brown wood, lit by soft daylight"},
    "watercolor": {"style": STYLES["watercolor"], "clothes": "a purple pointed hat, an orange coat and green mittens",
                   "world": "pale lavender walls and honey-coloured wood, in cool morning light"},
    "gouache": {"style": "a gouache and oil painting: thick opaque paint, visible brush strokes and palette-knife marks, rich matte colour",
                "clothes": "a dark green pointed hat, a crimson coat with gold buttons and black boots",
                "world": "deep red walls and black-brown beams, at night by warm firelight with strong shadows"},
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--scene", required=True)
    ap.add_argument("--mask", required=True)
    ap.add_argument("--gnome", required=True)
    ap.add_argument("--cut", required=True)
    ap.add_argument("--box", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=21)
    ap.add_argument("--recomposite", action="store_true", help="no new dreams: put the pictures already in --out together again")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = None if args.recomposite else ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    load = lambda p: Image.open(p).convert("RGB").resize((N, N), Image.LANCZOS)
    scene, gnome = load(args.scene), load(args.gnome)
    m_img = Image.open(args.mask).convert("L").resize((N, N)).filter(ImageFilter.MaxFilter(21)).filter(ImageFilter.GaussianBlur(4))
    inv = Image.fromarray(255 - np.asarray(m_img))
    alpha = Image.open(args.cut).convert("RGBA").split()[-1]
    x0, y0, x1, y1 = [int(v) for v in args.box.split(",")]
    side, cx, cy = int(max(x1 - x0, y1 - y0) * 1.25), (x0 + x1) // 2, (y0 + y1) // 2
    R = {"errors": [], "seconds": {}}
    A = lambda im: np.asarray(im, dtype=np.float32) / 255.0
    m = np.asarray(m_img) > 127

    def run(tag, prompt, seed, refs, start=None, start_step=0, mask=None):
        if args.recomposite:
            f = os.path.join(args.out, tag + ".jpg")
            return load(f) if os.path.exists(f) else None
        t0 = time.perf_counter()
        ups = {"dreamer_rt_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        if start is not None:
            ups["dreamer_rt_start.png"] = png(start)
        if mask is not None:
            ups["dreamer_rt_mask.png"] = png(mask.convert("RGB"))
        try:
            data, _t = timed_job(client, job(prompt, seed, names, "dreamer_rt_start.png" if start is not None else None, start_step,
                                             "dreamer_rt_mask.png" if mask is not None else None), ups)
        except Exception as ex:
            R["errors"].append("%s: %s" % (tag, str(ex)[-400:]))
            return None
        im = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
        im.save(os.path.join(args.out, tag + ".jpg"), quality=90)
        R["seconds"][tag] = round(time.perf_counter() - t0, 1)
        return im

    # In a picture the mask decides: the gnome shows only where he showed in the source (the table still stands in front of his leg).
    # His cut-out dreamt whole is for building him in 3D, not for the picture.  (The first board put the whole gnome back, over the table.)
    seen = Image.open(args.mask).convert("L").resize((N, N)).filter(ImageFilter.GaussianBlur(1.5))

    def put_back(room, g):
        layer = Image.new("RGB", (N, N))
        layer.paste(g.resize((side, side), Image.LANCZOS), (cx - side // 2, cy - side // 2))
        whole = Image.new("L", (N, N), 0)
        whole.paste(alpha.resize((side, side), Image.LANCZOS), (cx - side // 2, cy - side // 2))
        show = Image.fromarray(np.minimum(np.asarray(whole), np.asarray(seen)))
        pic = room.copy()
        pic.paste(layer, (0, 0), show)
        return pic

    gnomes, rooms = {}, {}
    for key, look in LOOKS.items():
        sheet = run("sheet_" + key, "A character reference sheet on a plain white background: one cheerful garden gnome with a long white beard, wearing %s, "
                    "shown three times side by side: from the front, from the side and from behind. Painted as %s." % (look["clothes"], look["style"]), args.seed, [])
        world = run("world_" + key, "A style reference picture: a cozy cottage room with %s. Painted as %s." % (look["world"], look["style"]), args.seed + 1, [])
        if sheet is not None:
            g = run("gnome_" + key, "The first picture is a gnome. The second picture is a character sheet. Repaint the gnome of the first picture as the character of "
                    "the second picture: the same clothes, the same colours, the same way of painting. He keeps his pose, his place and his size. Plain white "
                    "background, nothing else in the picture.", args.seed + 2, [gnome, sheet], start=gnome, start_step=1)
            if g is not None:
                gnomes[key] = g
        if world is not None:
            r = run("room_" + key, "The first picture is a room. The second picture is a style reference. Repaint the room of the first picture in the way of painting, "
                    "the colours and the light of the second picture. Every wall, every piece of furniture and every thing stays exactly where it is and exactly "
                    "the same size.", args.seed + 3, [scene, world], start=scene, start_step=1, mask=inv)
            if r is not None:
                rooms[key] = r
                d = np.abs(A(r) - A(scene)).mean(axis=2)
                R["room_" + key] = {"changed_in_the_room": round(float(d[~m].mean()), 3), "changed_inside_the_gnome": round(float(d[m].mean()), 3)}
        if key in gnomes:
            put_back(scene, gnomes[key]).save(os.path.join(args.out, "only_gnome_%s.jpg" % key), quality=90)
        if key in gnomes and key in rooms:
            put_back(rooms[key], gnomes[key]).save(os.path.join(args.out, "both_%s.jpg" % key), quality=90)
    for g_key, r_key in (("claymation", "watercolor"), ("watercolor", "gouache"), ("gouache", "claymation")):
        if g_key in gnomes and r_key in rooms:
            put_back(rooms[r_key], gnomes[g_key]).save(os.path.join(args.out, "mix_%s_gnome_in_%s_room.jpg" % (g_key, r_key)), quality=90)
    if not args.recomposite:
        json.dump(R, open(os.path.join(args.out, "reference_transfer_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("REFERENCE DONE", flush=True)


if __name__ == "__main__":
    main()
