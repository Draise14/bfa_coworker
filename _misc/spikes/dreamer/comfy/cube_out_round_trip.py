"""Dreamer spike: cubic outpainting.  The dream camera's picture grown into a whole sphere, six faces of a cube.

Throwaway (not shipped).  The walk turned 40 degrees at a time and never closed its ring.  A cube has
six fixed views that cover everything, and the order can be chosen so that every face sees its
neighbours while it is painted:

    front  (from the dream camera's plate, widened first)
    right, left   (each sees the front face in its margin)
    back          (sees right and left in both margins: the ring closes while it is painted)
    up, down      (each sees all four sides around its edge)

Every face is a 120 degree view, so a 90 degree face has a 15 degree margin of its neighbours on each
side.  All views are from one point and differ only by turning, so a neighbour's content is laid in
exactly.  klein paints only what is empty; what was laid in is laid back afterwards.

The plate laid back into the front face showed as a window.  Two ways to hide its edge, each on its own:

    --fade 0.2   the plate fades into klein's painting over the outer fifth of its own width on each side
                 (costs ground truth: only the middle of the dream stays exact through the dream camera)
    --blend      after the plate is laid back whole, klein is asked to repaint the whole face as one picture with
                 no pasted-in look (an instruction, not a grey hole); the plate is then laid back once more
    --blend-joins  after all six faces, eight more views that look across the joins between faces (four level, at the
                 corners; four looking up) are repainted by the same kind of instruction, one after the other, each
                 seeing the ones before it; each counts fully in its middle and fades out towards its own edge
    --heal 70    after the plate is laid back whole, a band this many pixels wide just outside it is painted
                 a second time, with the plate inside and the surroundings outside both known

    python cube_out_round_trip.py --url http://127.0.0.1:8199 --plate plate_0.png --out <dir> [--pitch-down 10.72]
"""

import argparse
import io
import json
import math
import os
import sys
import time

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                       # noqa: E402
from object_mask_round_trip import build as klein         # noqa: E402
from round_trip_real import timed_job                      # noqa: E402
from walk_out_round_trip import N, K_SRC, K_WIDE, rays, look_up, lay_in   # noqa: E402

K_FACE = 0.5 / math.tan(math.radians(60.0))                # 120 degrees
BASE = ("The flat grey area of this picture is missing. Paint it in so that the picture is complete: continue the same misty cartoon forest "
        "outward from what is already painted, with the same pale fog, the same soft light and the same hand-painted style with dark outlines. "
        "%s Keep everything that is already painted exactly as it is. No grey may remain. No people, no animals, no statues.")
HEAL = ("The flat grey band in this picture is missing; it is the join between the middle of the picture and its surroundings. Paint it in so that "
        "both become one picture: carry every trunk, branch, patch of ground and bank of fog across the band without a break, in the same pale fog, "
        "soft light and hand-painted style with dark outlines. Keep everything that is already painted exactly as it is. No grey may remain. "
        "No frame, no border, no people, no animals, no statues.")
BLEND = ("The middle of this picture was pasted in and it shows: there is a visible rectangular edge around it, and the trees in the middle are cut "
         "off at that edge. Repaint the picture so that it is one continuous painting with no rectangle and no edge anywhere: let the two mossy trees "
         "in the middle grow on upward past the old edge into full trunks, branches and leafy crowns, and let the ground, grass and fog run on smoothly "
         "into the surroundings. Keep the middle of the picture, its two trees, its path and its fallen leaves exactly where they are and exactly as they "
         "are. Same pale fog, soft light and hand-painted style with dark outlines. No frame, no border, no people, no animals, no statues.")
JOIN = ("This picture was put together from several separately painted pieces, and it shows: there are visible seams, pale washed-out patches and "
        "soft ghost edges where the pieces meet. %s Repaint it as one continuous painting with no seams: carry every trunk, branch, crown, patch "
        "of ground and bank of fog smoothly across, and give the pale patches the same detail and colour as the rest. Keep every tree, trunk, log, "
        "plant and stone exactly where it is and exactly the same size. Same pale fog, soft light and hand-painted style with dark outlines. "
        "No frame, no border, no people, no animals, no statues.")
JOINS = [(a, 0.0, "This is a very wide view.") for a in (45.0, -45.0, 135.0, -135.0)] + [(a, -50.0, "This is a very wide view looking upward into the trees.") for a in (0.0, 90.0, -90.0, 180.0)]
FACES = [   # name, yaw, pitch down (degrees), k, what the new part is
    # the front is widened once only, and to 90 degrees, not 120: a first run widened twice and drew the framing trees three times over
    ("front", 0.0, 0.0, 0.5, "This is a wide view: more tall mossy trees to both sides, their crowns and pale sky above, the forest floor with fallen leaves below."),
    ("right", 90.0, 0.0, K_FACE, "This is a very wide view to the side: more tall mossy trees at different distances, a patch of tall ferns, the forest floor with fallen leaves below, crowns and pale sky above."),
    ("left", -90.0, 0.0, K_FACE, "This is a very wide view to the side: more tall mossy trees at different distances, a fallen mossy log, the forest floor with fallen leaves below, crowns and pale sky above."),
    ("back", 180.0, 0.0, K_FACE, "This is a very wide view: the forest in the middle joins the two painted sides into one continuous forest, with a few large stones, the forest floor below, crowns and pale sky above."),
    ("up", 0.0, -90.0, K_FACE, "This is the view straight up: the tree trunks at the edges lean in towards the middle, their branches and leafy crowns meet overhead, with pale misty sky showing between them."),
    ("down", 0.0, 90.0, K_FACE, "This is the view straight down at the ground: forest floor with fallen leaves, moss and tufts of grass, joining the ground painted at the edges."),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--plate", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pitch-down", type=float, default=10.72)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--fade", type=float, default=0.0, help="share of the plate's width, on each side, over which it fades into the painting")
    ap.add_argument("--blend", action="store_true", help="klein repaints the whole front face as one picture after the plate is laid back")
    ap.add_argument("--blend-joins", action="store_true", help="repaint eight views across the joins between faces, by instruction")
    ap.add_argument("--heal", type=int, default=0, help="width in pixels of a band outside the plate that is painted a second time")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    p0 = math.radians(args.pitch_down)
    client = ComfyClient(args.url, timeout=600.0)
    src = {"yaw": 0.0, "pitch": p0, "k": K_SRC, "rgb": np.asarray(Image.open(args.plate).convert("RGB").resize((N, N), Image.LANCZOS), dtype=np.float64)}
    # how much the plate counts at each of its own pixels: 1 in the middle, down to 0 at its edge when it fades
    g = (np.arange(N) + 0.5) / N
    edge = np.minimum.outer(np.minimum(g, 1.0 - g), np.minimum(g, 1.0 - g))
    ramp = np.clip(edge / args.fade, 0.0, 1.0) if args.fade > 0 else np.ones((N, N))
    ramp = ramp * ramp * (3.0 - 2.0 * ramp)
    weight_view = {"yaw": 0.0, "pitch": p0, "k": K_SRC, "rgb": ramp[..., None]}
    views, R = [src], {"face_width_degrees": 120.0, "plate_fades_over_share_of_its_width": args.fade, "healed_band_pixels": args.heal, "blended_by_instruction": args.blend, "joins_blended": args.blend_joins, "faces": {}}
    for index, (name, yaw, pitch_deg, k, what) in enumerate(FACES):
        t0 = time.perf_counter()
        pitch = p0 if pitch_deg is None else math.radians(pitch_deg)
        d = rays(yaw, pitch, k)
        canvas, known, _count = lay_in(d, views)
        inner = np.asarray(Image.fromarray((known * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(17)), dtype=np.float64) > 127
        buf = io.BytesIO()
        Image.fromarray(canvas.astype(np.uint8)).save(buf, format="PNG")
        data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed + 17 * index, ["dreamer_cube_in.png"], N, N, BASE % what), {"dreamer_cube_in.png": buf.getvalue()})
        gen = np.asarray(Image.open(io.BytesIO(data)).convert("RGB").resize((N, N)), dtype=np.float64)
        soft = np.asarray(Image.fromarray((known * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(9)).filter(ImageFilter.GaussianBlur(5)), dtype=np.float64)[..., None] / 255.0
        final = gen * (1.0 - soft) + canvas * soft
        if index == 0:
            w, inside_plate, _c = look_up(d, weight_view)
            w = np.where(inside_plate, w[..., 0], 0.0)[..., None]
            if args.fade > 0:
                final = gen * (1.0 - w) + canvas * w
            R["faces"][name] = {}
            if args.blend:
                pasted = gen * (1.0 - soft) + canvas * soft
                buf = io.BytesIO()
                Image.fromarray(pasted.astype(np.uint8)).save(buf, format="PNG")
                data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed + 202, ["dreamer_cube_blend.png"], N, N, BLEND), {"dreamer_cube_blend.png": buf.getvalue()})
                gen3 = np.asarray(Image.open(io.BytesIO(data)).convert("RGB").resize((N, N)), dtype=np.float64)
                Image.fromarray(gen3.astype(np.uint8)).save(os.path.join(args.out, "painted_blend.jpg"), quality=88)
                R["faces"][name]["how_far_klein_moved_the_plate_while_blending"] = round(float(np.abs(gen3[inner] - canvas[inner]).mean() / 255.0), 4)
                R["faces"][name]["how_far_klein_moved_the_surroundings_while_blending"] = round(float(np.abs(gen3[~known] - gen[~known]).mean() / 255.0), 4)
                final = gen3 * (1.0 - w) + canvas * w if args.fade > 0 else gen3 * (1.0 - soft) + canvas * soft
            if args.heal > 0:
                near = np.asarray(Image.fromarray((known * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(args.heal / 2.0)), dtype=np.float64) / 255.0
                band = (~known) & (near > 0.04)
                holed = final.copy()
                holed[band] = 128.0
                buf = io.BytesIO()
                Image.fromarray(holed.astype(np.uint8)).save(buf, format="PNG")
                data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed + 101, ["dreamer_cube_heal.png"], N, N, HEAL), {"dreamer_cube_heal.png": buf.getvalue()})
                gen2 = np.asarray(Image.open(io.BytesIO(data)).convert("RGB").resize((N, N)), dtype=np.float64)
                wb = np.asarray(Image.fromarray((band * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(4)), dtype=np.float64)[..., None] / 255.0
                # the band's weight reaches a little into the plate, so the thin rim of the first painting left by the feather is replaced too
                wb = np.clip(wb * 1.6, 0.0, 1.0)
                Image.fromarray(holed.astype(np.uint8)).save(os.path.join(args.out, "canvas_heal.jpg"), quality=88)
                Image.fromarray(gen2.astype(np.uint8)).save(os.path.join(args.out, "painted_heal.jpg"), quality=88)
                R["faces"][name]["healed_band_share_of_face"] = round(float(band.mean()), 3)
                R["faces"][name]["how_far_klein_moved_the_plate_while_healing"] = round(float(np.abs(gen2[inner] - canvas[inner]).mean() / 255.0), 4)
                final = final * (1.0 - wb) + gen2 * wb
                keep = w if args.fade > 0 else soft
                final = final * (1.0 - keep) + canvas * keep
            # how visible the plate's edge is: how strongly the picture changes right on the edge, against the face as a whole (1 = no more than anywhere)
            grey = final.mean(axis=2)
            gy, gx = np.gradient(grey)
            mag = np.hypot(gx, gy)
            km = Image.fromarray((known * 255).astype(np.uint8))
            ring = (np.asarray(km.filter(ImageFilter.MaxFilter(5))) > 127) & ~(np.asarray(km.filter(ImageFilter.MinFilter(5))) > 127)
            R["faces"][name]["edge_of_the_plate_stands_out_by"] = round(float(mag[ring].mean() / mag.mean()), 2)
            R["faces"][name]["share_of_the_dream_kept_exact"] = round(float((ramp > 0.99).mean()), 3)
            R["faces"][name]["dream_camera_differs_from_the_dream_by"] = round(float(np.abs(final[known] - canvas[known]).mean() / 255.0), 4)
        Image.fromarray(canvas.astype(np.uint8)).save(os.path.join(args.out, "canvas_%s.jpg" % name), quality=88)
        Image.fromarray(gen.astype(np.uint8)).save(os.path.join(args.out, "painted_%s.jpg" % name), quality=88)
        Image.fromarray(final.astype(np.uint8)).save(os.path.join(args.out, "face_%s.png" % name))
        R["faces"].setdefault(name, {}).update({"already_known_share": round(float(known.mean()), 3), "seconds": round(time.perf_counter() - t0, 1),
                            "how_far_klein_moved_what_was_known": round(float(np.abs(gen[inner] - canvas[inner]).mean() / 255.0), 4) if inner.any() else None,
                            "grey_left_in_the_new_part": round(float((np.abs(gen - 128.0).max(axis=2) < 10.0)[~known].mean()), 3) if (~known).any() else 0.0})
        views.append({"yaw": yaw, "pitch": pitch, "k": k, "rgb": final})
        R["faces"][name].update({"yaw": yaw, "pitch_down_degrees": round(math.degrees(pitch), 2), "k": round(k, 5)})
        with open(os.path.join(args.out, "cube_out_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)

    layers = []                                                    # blended views across the joins, in the order they were made

    def compose(d):
        """The sphere as it stands along directions ``d``: six faces, then each blended view, then the plate (ground truth)."""
        out, have, _n = lay_in(d, views[1:])
        for lay in layers:
            col, inside, _c = look_up(d, lay)
            wl, _i, _c2 = look_up(d, {"yaw": lay["yaw"], "pitch": lay["pitch"], "k": lay["k"], "rgb": lay["w"]})
            wl = np.where(inside, wl[..., 0], 0.0)[..., None]
            out = out * (1.0 - wl) + col * wl
        col, inside, _c = look_up(d, src)
        pw, _i, _c = look_up(d, weight_view)
        pw = np.where(inside, pw[..., 0], 0.0)[..., None]
        return out * (1.0 - pw) + col * pw, have

    if args.blend_joins:
        window = np.clip(edge / 0.3, 0.0, 1.0)
        window = (window * window * (3.0 - 2.0 * window))[..., None]
        R["joins"] = {}
        for j, (yaw, pitch_deg, what) in enumerate(JOINS):
            t0 = time.perf_counter()
            d = rays(yaw, math.radians(pitch_deg), K_FACE)
            before, _h = compose(d)
            buf = io.BytesIO()
            Image.fromarray(before.astype(np.uint8)).save(buf, format="PNG")
            data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, args.seed + 300 + j, ["dreamer_cube_join.png"], N, N, JOIN % what), {"dreamer_cube_join.png": buf.getvalue()})
            gen = np.asarray(Image.open(io.BytesIO(data)).convert("RGB").resize((N, N)), dtype=np.float64)
            tag = "join_%+04d_%+03d" % (yaw, -pitch_deg)
            Image.fromarray(np.concatenate([before, gen], axis=1).astype(np.uint8)).save(os.path.join(args.out, tag + ".jpg"), quality=86)
            layers.append({"yaw": yaw, "pitch": math.radians(pitch_deg), "k": K_FACE, "rgb": gen, "w": window})
            R["joins"][tag] = {"how_far_klein_moved_the_picture": round(float(np.abs(gen - before).mean() / 255.0), 4), "seconds": round(time.perf_counter() - t0, 1)}

    W, H = 2048, 1024
    psi = ((np.arange(W) + 0.5) / W - 0.5) * 2.0 * math.pi
    el = (0.5 - (np.arange(H) + 0.5) / H) * math.pi
    PSI, EL = np.meshgrid(psi, el)
    d = np.stack([np.cos(EL) * np.cos(PSI), np.cos(EL) * np.sin(PSI), np.sin(EL)], axis=2)
    pano, have = compose(d)
    # the six faces again at 90 degrees each, cut from the finished sphere: ordinary views that cover everything once, for depth
    for name, yaw, pitch_deg in (("front", 0.0, 0.0), ("right", 90.0, 0.0), ("left", -90.0, 0.0), ("back", 180.0, 0.0), ("up", 0.0, -90.0), ("down", 0.0, 90.0)):
        tile, _h = compose(rays(yaw, math.radians(pitch_deg), 0.5))
        Image.fromarray(tile.astype(np.uint8)).save(os.path.join(args.out, "cube_%s.png" % name))
    R["all_round_picture"] = {"size": [W, H], "covered_share": round(float(have.mean()), 3)}
    Image.fromarray(pano.astype(np.uint8)).save(os.path.join(args.out, "cube_out_360.png"))
    by = {f[0]: views[i + 1]["rgb"] for i, f in enumerate(FACES)}
    t = 384
    cross = np.full((t * 3 + 8, t * 4 + 12, 3), 255.0)
    for name, cx, cy in (("up", 1, 0), ("left", 0, 1), ("front", 1, 1), ("right", 2, 1), ("back", 3, 1), ("down", 1, 2)):
        tile = np.asarray(Image.fromarray(by[name].astype(np.uint8)).resize((t, t), Image.LANCZOS), dtype=np.float64)
        cross[cy * (t + 4):cy * (t + 4) + t, cx * (t + 4):cx * (t + 4) + t] = tile
    Image.fromarray(cross.astype(np.uint8)).save(os.path.join(args.out, "cube_out_faces.jpg"), quality=86)
    with open(os.path.join(args.out, "cube_out_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("CUBE DONE", flush=True)


if __name__ == "__main__":
    main()
