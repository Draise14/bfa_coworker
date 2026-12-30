"""Dreamer spike: a dreamed sequence, with Blender's depth, object IDs and matrices used to hold it steady.

Throwaway (not shipped).  Plain Python (numpy, Pillow) against a running ComfyUI with FLUX.2 klein 4B:

    python motion_round_trip.py --url http://127.0.0.1:8188 --frames <dir from object_prompt_poke.py ... motion> --out <dir>
                                [--variants fresh,carry,anchor,keys] [--key-every 4] [--live-port 8780]

Two moves of 24 frames each (A: the monkey slides and turns, B: the camera orbits).  Every frame
has a colour capture, an object-ID picture, a depth buffer and matrices.  From depth and matrices
any pixel of one frame can be traced to where the same surface point was in another frame, also on
the moving monkey (its own matrix is known).  That is what "carry" means below.

Ways to make the sequence, all with one seed and the same per-object prompts:

* ``fresh``   every frame dreamed on its own
* ``carry``   the previous dreamed frame goes in as a second reference, as it is
* ``anchor``  the previous dreamed frame is first carried into this view (traced, with grey where
              nothing is known), then goes in as the second reference
* ``first``   like ``anchor``, but always the first dreamed frame carried straight into this view
              (one hop, so mistakes cannot pile up; less of the view is covered as the move goes on)
* ``keys``    only every Nth frame is dreamed (taken from ``fresh``); the frames between are the
              two neighbouring key frames carried into place and cross-faded.  No model runs for them
* ``live``    (needs ``--live-port``) the StreamDiffusion worker with depth and edge guidance

Score: for each frame, carry the frame before it into this view and take the mean difference over
the pixels that could be traced.  0 would be a picture painted on the surfaces.  Per object too.
"""

import argparse
import json
import os
import socket
import struct
import sys
import time

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

STYLE = "a studio product photograph, soft light, shallow depth of field"
KEYS = {"monkey": (229, 57, 53), "ball": (51, 102, 229), "block": (46, 196, 79), "floor": (179, 179, 179), "background": (0, 0, 0)}
NAMES = list(KEYS)
HALF_RANGE = True          # set by pick_convention()


def load_rgb(path, size=None):
    im = Image.open(path).convert("RGB")
    if size and im.size != size:
        im = im.resize(size, Image.LANCZOS)
    return np.asarray(im, dtype=np.uint8)[::-1].copy()          # rows bottom first, like the depth buffer


def save_rgb(arr_bottom_up, path):
    Image.fromarray(arr_bottom_up[::-1]).save(path, quality=90)


def regions(ids_bottom_up):
    d = np.stack([np.abs(ids_bottom_up.astype(np.int32) - np.array(KEYS[n])).sum(axis=-1) for n in NAMES], axis=-1)
    return d.argmin(axis=-1)                                     # index into NAMES


class Frame:
    def __init__(self, folder, tag, meta):
        self.tag = tag
        self.colour = load_rgb(os.path.join(folder, tag + "_colour.png"))
        self.region = regions(load_rgb(os.path.join(folder, tag + "_ids.png")))
        self.depth = np.load(os.path.join(folder, tag + "_depth.npy"))
        self.vp = np.array(meta["vp"], dtype=np.float64)
        self.monkey = np.array(meta["monkey"], dtype=np.float64)
        self._world = None

    def world(self):
        if self._world is None:
            h, w = self.depth.shape
            gx, gy = np.meshgrid((np.arange(w) + 0.5) / w * 2.0 - 1.0, (np.arange(h) + 0.5) / h * 2.0 - 1.0)
            z = self.depth.astype(np.float64)
            if HALF_RANGE:
                z = z * 2.0 - 1.0
            p = np.stack([gx, gy, z, np.ones_like(gx)], axis=-1) @ np.linalg.inv(self.vp).T
            self._world = p / p[..., 3:4]
        return self._world


def trace(src, dst):
    """For every pixel of ``dst``: where was that surface point in ``src``?  Returns (iy, ix, valid)."""
    h, w = dst.depth.shape
    p = dst.world().copy()
    is_monkey = dst.region == NAMES.index("monkey")
    if is_monkey.any() and not np.allclose(src.monkey, dst.monkey):
        back = src.monkey @ np.linalg.inv(dst.monkey)            # the monkey is rigid: undo its move
        p[is_monkey] = p[is_monkey] @ back.T
    old = p @ src.vp.T
    wv = old[..., 3]
    ok = (wv > 1e-6) & (dst.depth < 0.99999)
    wv = np.where(ok, wv, 1.0)
    ix = np.rint((old[..., 0] / wv + 1.0) * 0.5 * w - 0.5).astype(np.int64)
    iy = np.rint((old[..., 1] / wv + 1.0) * 0.5 * h - 0.5).astype(np.int64)
    ok &= (ix >= 0) & (ix < w) & (iy >= 0) & (iy < h)
    ix, iy = np.clip(ix, 0, w - 1), np.clip(iy, 0, h - 1)
    ok &= src.depth[iy, ix] < 0.99999
    ok &= src.region[iy, ix] == dst.region                       # same object there
    ok &= np.linalg.norm(src.world()[iy, ix, :3] - p[..., :3], axis=-1) < 0.06   # and it was not hidden
    return iy, ix, ok


def carry(img_src, src, dst):
    iy, ix, ok = trace(src, dst)
    return img_src[iy, ix], ok


def pick_convention(frames):
    """Depth buffer as the matrix's z, or squeezed into 0..1?  Keep the one that traces the captures."""
    global HALF_RANGE
    out = {}
    for flag in (True, False):
        HALF_RANGE = flag
        for f in frames[:2]:
            f._world = None
        warped, ok = carry(frames[0].colour, frames[0], frames[1])
        err = float(np.abs(warped.astype(np.float32) - frames[1].colour.astype(np.float32))[ok].mean()) if ok.any() else None
        out["half_range" if flag else "as_is"] = {"share_traced": round(float(ok.mean()), 3), "error": None if err is None else round(err, 2)}
    HALF_RANGE = out["half_range"]["share_traced"] >= out["as_is"]["share_traced"]
    for f in frames:
        f._world = None
    out["picked"] = "half_range" if HALF_RANGE else "as_is"
    return out


def unsteadiness(images, frames):
    """Mean difference between each frame and the frame before it carried into its view."""
    total, per, share = [], {n: [] for n in NAMES if n != "background"}, []
    for k in range(1, len(frames)):
        warped, ok = carry(images[k - 1], frames[k - 1], frames[k])
        diff = np.abs(images[k].astype(np.float32) - warped.astype(np.float32)).mean(axis=-1)
        share.append(float(ok.mean()))
        if ok.any():
            total.append(float(diff[ok].mean()))
        for n in per:
            m = ok & (frames[k].region == NAMES.index(n))
            if m.sum() > 200:
                per[n].append(float(diff[m].mean()))
    return {"all": round(float(np.mean(total)), 2), "worst_step": round(float(np.max(total)), 2),
            "share_traced": round(float(np.mean(share)), 3),
            **{n: (round(float(np.mean(v)), 2) if v else None) for n, v in per.items()}}


def fresh_prompt(objects):
    return ("Redraw this picture as %s. " % STYLE +
            " ".join("The %s object is made of %s." % (o["colour"], o["prompt"]) for o in objects) +
            " Do not keep the flat red, blue and green colours. The grey ground stays a plain floor."
            " Keep every object's position, size and shape exactly.")


def second_prompt(objects, about_image_2):
    return ("Image 1 is a 3D scene. " + about_image_2 +
            " Render image 1 as %s, with exactly the look, materials, lighting and background of image 2. " % STYLE +
            " ".join("The %s object in image 1 is made of %s." % (o["colour"], o["prompt"]) for o in objects) +
            " Do not keep the flat red, blue and green colours. Follow image 1 for every object's position, size and shape.")


def depth_picture(depth):
    near = float(depth.min())
    disp = np.clip((1.0 - depth) / max(1e-9, 1.0 - near), 0.0, 1.0)
    disp[depth >= 0.99999] = 0.0
    g = (disp * 255.0).astype(np.uint8)
    return np.stack([g, g, g], axis=-1)


def live_run(port, frames, w, h):
    """Feed the frames to the StreamDiffusion worker (colour + depth picture), at the worker's own size."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=120)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    lw, lh = 512, int(round(512 * h / w / 16.0)) * 16
    outs, ms = [], []
    seq = [frames[0]] * 6 + list(frames)                         # a few warm-up steps on the first frame
    for n, f in enumerate(seq):
        col = np.asarray(Image.fromarray(f.colour[::-1]).resize((lw, lh), Image.LANCZOS))
        dep = np.asarray(Image.fromarray(depth_picture(f.depth)[::-1]).resize((lw, lh), Image.BILINEAR))
        data = col.tobytes() + dep.tobytes()
        t0 = time.perf_counter()
        sock.sendall(struct.pack("<III", lw, lh, len(data)) + data)
        head = b""
        while len(head) < 12:
            head += sock.recv(12 - len(head))
        size = struct.unpack("<III", head)[2]
        buf = bytearray()
        while len(buf) < size:
            buf.extend(sock.recv(size - len(buf)))
        if n >= 6:
            ms.append((time.perf_counter() - t0) * 1000.0)
            out = Image.frombytes("RGB", (lw, lh), bytes(buf)).resize((w, h), Image.LANCZOS)
            outs.append(np.asarray(out)[::-1].copy())
    sock.close()
    return outs, round(float(np.median(ms)), 1), [lw, lh]


def sheet_and_clip(out_dir, move, rows, frames_n, w, h):
    """Contact strip (every 4th frame) and a side-by-side GIF."""
    pw = 300
    ph = int(round(pw * h / w))
    picks = list(range(0, frames_n, 4)) + [frames_n - 2, frames_n - 1]   # the last-but-one is not a key frame
    strip = Image.new("RGB", (pw * len(picks), (ph + 2) * len(rows)), (255, 255, 255))
    for r, (label, images) in enumerate(rows):
        for c, k in enumerate(picks):
            im = Image.fromarray(images[k][::-1]).resize((pw, ph), Image.LANCZOS)
            strip.paste(im, (c * pw, r * (ph + 2)))
        ImageDraw.Draw(strip).text((6, r * (ph + 2) + 4), label, fill=(255, 255, 0))
    strip.save(os.path.join(out_dir, "motion_%s_strip.jpg" % move), quality=82)
    cols = 3
    grid_rows = (len(rows) + cols - 1) // cols
    clip = []
    for k in range(frames_n):
        page = Image.new("RGB", (pw * cols, ph * grid_rows), (0, 0, 0))
        for n, (label, images) in enumerate(rows):
            im = Image.fromarray(images[k][::-1]).resize((pw, ph), Image.LANCZOS)
            page.paste(im, ((n % cols) * pw, (n // cols) * ph))
            ImageDraw.Draw(page).text(((n % cols) * pw + 6, (n // cols) * ph + 4), label, fill=(255, 255, 0))
        clip.append(page.quantize(colors=128, dither=Image.NONE))
    clip[0].save(os.path.join(out_dir, "motion_%s.gif" % move), save_all=True, append_images=clip[1:], duration=125, loop=0, optimize=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--frames", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--steps", type=int, default=4)
    ap.add_argument("--model", default="flux-2-klein-4b-fp8.safetensors")
    ap.add_argument("--variants", default="fresh,carry,anchor,keys", help="comma separated; 'none' to only add --live-port")
    ap.add_argument("--key-every", type=int, default=4)
    ap.add_argument("--live-port", type=int, default=0)
    ap.add_argument("--moves", default="A,B")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    meta = json.load(open(os.path.join(args.frames, "scene.json"), encoding="utf-8"))
    w, h = meta["size"]
    objs = meta["objects"]
    variants = [v for v in args.variants.split(",") if v]
    R = {"model": args.model, "steps": args.steps, "size": [w, h], "seed": 7, "key_every": args.key_every,
         "prompts": {"fresh": fresh_prompt(objs)}, "moves": {}}
    old = os.path.join(args.out, "motion_results.json")
    if os.path.exists(old):                 # a later run (for example only ``live``) adds to the earlier results
        R = json.load(open(old, encoding="utf-8"))
    client = None
    if any(v in variants for v in ("fresh", "carry", "anchor", "first", "keys")):
        from comfy_client import ComfyClient
        from round_trip_real import timed_job
        from object_mask_round_trip import build
        client = ComfyClient(args.url, timeout=300.0)

    def png_bytes(arr_bottom_up):
        import io
        b = io.BytesIO()
        Image.fromarray(arr_bottom_up[::-1]).save(b, format="PNG")
        return b.getvalue()

    def dream(frame, prompt, second=None):
        uploads = {"dreamer_a.png": png_bytes(frame.colour)}
        if second is not None:
            uploads["dreamer_b.png"] = png_bytes(second)
        wf = build(args.model, args.steps, 7, sorted(uploads), w, h, prompt)
        t0 = time.perf_counter()
        data, _t = timed_job(client, wf, uploads)
        ms = (time.perf_counter() - t0) * 1000.0
        import io
        return np.asarray(Image.open(io.BytesIO(data)).convert("RGB").resize((w, h), Image.LANCZOS))[::-1].copy(), ms

    def save():
        with open(os.path.join(args.out, "motion_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)

    for move in args.moves.split(","):
        tags = ["%s_%02d" % (move, i) for i in range(meta["frames"])]
        frames = [Frame(args.frames, t, meta["per_frame"][t]) for t in tags]
        M = R["moves"].setdefault(move, {"scores": {}, "ms_median": {}})
        if "depth_convention" not in R:
            cam = [Frame(args.frames, "B_%02d" % i, meta["per_frame"]["B_%02d" % i]) for i in range(2)]
            R["depth_convention"] = pick_convention(cam)
            for f in frames:
                f._world = None
        M["scores"]["capture"] = unsteadiness([f.colour for f in frames], frames)
        rows = [("capture", [f.colour for f in frames])]
        results = {}

        def keep(name, images, ms=None):
            results[name] = images
            rows.append((name, images))
            M["scores"][name] = unsteadiness(images, frames)
            if ms:
                M["ms_median"][name] = round(float(np.median(ms)), 1)
            for k in (0, len(images) // 2, len(images) - 1):
                save_rgb(images[k], os.path.join(args.out, "%s_%s_%02d.jpg" % (move, name, k)))
            np.save(os.path.join(args.out, "%s_%s.npy" % (move, name)), np.stack(images))
            save()
            print(move, name, M["scores"][name], flush=True)

        for name in ("fresh", "carry", "anchor", "first", "keys"):          # made by an earlier run: show them, do not redo them
            stack = os.path.join(args.out, "%s_%s.npy" % (move, name))
            if name not in variants and os.path.exists(stack):
                results[name] = list(np.load(stack))
                rows.append((name, results[name]))
        if "fresh" in variants or ("keys" in variants and "fresh" not in results):
            imgs, ms = [], []
            for f in frames:
                im, t = dream(f, fresh_prompt(objs))
                imgs.append(im)
                ms.append(t)
            keep("fresh", imgs, ms[1:])
        if "carry" in variants:
            prompt = second_prompt(objs, "Image 2 is the finished render of the same scene a moment earlier; things have moved a little since.")
            R["prompts"]["carry"] = prompt
            imgs, ms = [results["fresh"][0] if "fresh" in results else dream(frames[0], fresh_prompt(objs))[0]], []
            for k in range(1, len(frames)):
                im, t = dream(frames[k], prompt, imgs[-1])
                imgs.append(im)
                ms.append(t)
            keep("carry", imgs, ms)
        if "anchor" in variants:
            prompt = second_prompt(objs, "Image 2 is the finished render of this exact view; flat mid-grey patches in it are places not painted yet.")
            R["prompts"]["anchor"] = prompt
            imgs, ms, holes = [results["fresh"][0] if "fresh" in results else dream(frames[0], fresh_prompt(objs))[0]], [], []
            for k in range(1, len(frames)):
                warped, ok = carry(imgs[-1], frames[k - 1], frames[k])
                second = np.where(ok[..., None], warped, 128).astype(np.uint8)
                sky = frames[k].region == NAMES.index("background")   # nothing to trace there: keep what was there
                second[sky] = imgs[-1][sky]
                holes.append(1.0 - float(ok.mean()))
                if k == len(frames) // 2:
                    save_rgb(second, os.path.join(args.out, "%s_anchor_second_reference_%02d.jpg" % (move, k)))
                im, t = dream(frames[k], prompt, second)
                imgs.append(im)
                ms.append(t)
            keep("anchor", imgs, ms)
            M["anchor_share_not_traced"] = round(float(np.mean(holes)), 3)
        if "first" in variants:
            prompt = second_prompt(objs, "Image 2 is the finished render of this exact view; flat mid-grey patches in it are places not painted yet.")
            imgs, ms, holes = [results["fresh"][0] if "fresh" in results else dream(frames[0], fresh_prompt(objs))[0]], [], []
            for k in range(1, len(frames)):
                warped, ok = carry(imgs[0], frames[0], frames[k])          # always from frame 0: one hop, nothing piles up
                second = np.where(ok[..., None], warped, 128).astype(np.uint8)
                sky = frames[k].region == NAMES.index("background")
                second[sky] = imgs[0][sky]
                holes.append(1.0 - float(ok.mean()))
                if k == len(frames) - 1:
                    save_rgb(second, os.path.join(args.out, "%s_first_second_reference_%02d.jpg" % (move, k)))
                im, t = dream(frames[k], prompt, second)
                imgs.append(im)
                ms.append(t)
            keep("first", imgs, ms)
            M["first_share_not_traced_last_frame"] = round(holes[-1], 3)
        if "keys" in variants:
            n, src = args.key_every, results["fresh"]
            key_ids = sorted(set(list(range(0, len(frames), n)) + [len(frames) - 1]))
            imgs, holes, t_all = [], [], []
            for k in range(len(frames)):
                if k in key_ids:
                    imgs.append(src[k])
                    continue
                a = max(i for i in key_ids if i < k)
                b = min(i for i in key_ids if i > k)
                t0 = time.perf_counter()
                wa, oka = carry(src[a], frames[a], frames[k])
                wb, okb = carry(src[b], frames[b], frames[k])
                t_all.append((time.perf_counter() - t0) * 1000.0)
                wgt = (k - a) / float(b - a)
                both = (wa.astype(np.float32) * (1.0 - wgt) + wb.astype(np.float32) * wgt)
                near = src[a] if wgt < 0.5 else src[b]              # nothing traced: the nearer key frame as it is
                out = np.where((oka & okb)[..., None], both, np.where(oka[..., None], wa, np.where(okb[..., None], wb, near)))
                holes.append(1.0 - float((oka | okb).mean()))
                imgs.append(out.astype(np.uint8))
            keep("keys", imgs)
            M["keys_dreamed_frames"] = len(key_ids)
            M["keys_share_not_traced"] = round(float(np.mean(holes)), 3)
            M["keys_carry_ms_cpu"] = round(float(np.median(t_all)), 1)
        if args.live_port:
            imgs, ms, size = live_run(args.live_port, frames, w, h)
            keep("live", imgs)
            M["ms_median"]["live"] = ms
            M["live_size"] = size
        sheet_and_clip(args.out, move, rows, len(frames), w, h)
        save()
    print(json.dumps({m: v["scores"] for m, v in R["moves"].items()}, indent=1))


if __name__ == "__main__":
    main()
