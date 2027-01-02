"""Dreamer spike, test 2a: sides that agree, with a model that turns a picture to a named camera angle.  Throwaway (not shipped).

The fault so far: each side of a prop is dreamt without knowing what the other sides painted.  Here the front dream is turned to the other sides by
Qwen Image Edit 2511 with its multiple-angles LoRA (both already on the maintainer's PC; only a camera phrase is sent, no node of anyone's is used).
A turned picture shows the remade chair from roughly the right side, but not on the mesh's exact outline.  So it is used as the guide: the side is
dreamt as before (klein, held in the mesh's outline) with the turned picture as its second picture.  That second picture now shows the right side,
so copying it is what is wanted.  Which turned picture belongs to which side is settled by outline overlap.

    python qwen_turn_round_trip.py --url ... --views <dir> --cams cams.json --out <dir>
"""

import argparse
import io
import json
import os
import sys
import time
import urllib.request

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bust_delight_round_trip import masked_soft                  # noqa: E402
from comfy_client import ComfyClient                              # noqa: E402
from round_trip_real import timed_job                             # noqa: E402
from style_weight_round_trip import N, job                       # noqa: E402
from stylised_props_round_trip import LOOKS                      # noqa: E402

PROPS = {"chair": "a plump old armchair"}
STEP = {25: 3, 50: 2, 75: 1, 100: 0}
TURNS = {"right": "<sks> right side view elevated shot medium shot", "left": "<sks> left side view elevated shot medium shot",
         "back": "<sks> back view elevated shot medium shot", "back_right": "<sks> back-right quarter view elevated shot medium shot",
         "back_left": "<sks> back-left quarter view elevated shot medium shot", "front_right": "<sks> front-right quarter view elevated shot medium shot",
         "front_left": "<sks> front-left quarter view elevated shot medium shot"}


def turn_job(phrase, seed, nodes, pictures=("dreamer_qt_in.png",), angles=True):
    """Qwen Image Edit 2511, four steps.  ``angles``: with the multiple-angles LoRA (the phrase names a camera); without it, a plain edit from one or two pictures."""
    wf = {"u": {"class_type": "UNETLoader", "inputs": {"unet_name": "Qwen-Image-Edit-2511-FP8_e4m3fn.safetensors", "weight_dtype": "default"}},
          "c": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_2.5_vl_7b_fp8_scaled.safetensors", "type": "qwen_image", "device": "default"}},
          "v": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}},
          "l1": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["u", 0], "lora_name": "qwen-image-edit-2511-multiple-angles-lora.safetensors",
                                                               "strength_model": 1.0 if angles else 0.0}},
          "l2": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["l1", 0], "lora_name": "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors", "strength_model": 1.0}},
          "m": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["l2", 0], "shift": 3.0}},
          "n": {"class_type": "CFGNorm", "inputs": {"model": ["m", 0], "strength": 1.0}}}
    ins = {"clip": ["c", 0], "vae": ["v", 0]}
    for k, name in enumerate(pictures):
        wf["i%d" % k] = {"class_type": "LoadImage", "inputs": {"image": name}}
        ins["image%d" % (k + 1)] = ["i%d" % k, 0]
    wf["p"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": dict(ins, prompt=phrase)}
    wf["q"] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": dict(ins, prompt="")}
    wf["e"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["i0", 0], "vae": ["v", 0]}}
    pos, neg = ["p", 0], ["q", 0]
    if "FluxKontextMultiReferenceLatentMethod" in nodes:           # how this model family is told to read its reference pictures
        wf["pm"] = {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": pos, "reference_latents_method": "index_timestep_zero"}}
        wf["qm"] = {"class_type": "FluxKontextMultiReferenceLatentMethod", "inputs": {"conditioning": neg, "reference_latents_method": "index_timestep_zero"}}
        pos, neg = ["pm", 0], ["qm", 0]
    wf["k"] = {"class_type": "KSampler", "inputs": {"model": ["n", 0], "positive": pos, "negative": neg, "latent_image": ["e", 0], "seed": seed, "steps": 4, "cfg": 1.0,
                                                    "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}}
    wf["d"] = {"class_type": "VAEDecode", "inputs": {"samples": ["k", 0], "vae": ["v", 0]}}
    wf["o"] = {"class_type": "SaveImage", "inputs": {"images": ["d", 0], "filename_prefix": "dreamer_qwen_turn"}}
    return wf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--views", required=True)
    ap.add_argument("--cams", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prop", default="chair")
    ap.add_argument("--look", default="clay")
    ap.add_argument("--weight", type=int, default=75)
    ap.add_argument("--texels", type=float, default=3.0)
    ap.add_argument("--seed", type=int, default=41)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=1800.0)
    nodes = json.loads(urllib.request.urlopen(args.url + "/object_info", timeout=60).read())
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    to_img = lambda lin: Image.fromarray((np.clip(lin, 0.0, 1.0) ** (1.0 / 2.2) * 255).astype(np.uint8))
    to_lin = lambda im: (np.asarray(im.convert("RGB"), dtype=np.float64) / 255.0) ** 2.2
    cams = json.load(open(args.cams, encoding="utf-8"))
    what, style, prop = PROPS[args.prop], LOOKS[args.look], args.prop
    R = {"prop": prop, "look": args.look, "weight": args.weight, "seconds": {}}
    hold = lambda m: Image.fromarray(np.where(m, 255, 0).astype(np.uint8)).filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.GaussianBlur(1.5)).convert("RGB")

    def dream(prompt, refs, start, mask, step):
        ups = {"dreamer_qt_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        names = list(ups)
        ups["dreamer_qt_start.png"], ups["dreamer_qt_mask.png"] = png(start), png(mask)
        data, _t = timed_job(client, job(prompt, args.seed, names, start="dreamer_qt_start.png", start_step=step, mask="dreamer_qt_mask.png"), ups)
        return Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))

    SRC, INS, CAM = [], [], []
    for n in range(4):
        c = cams["%s_s%d" % (prop, n)]
        m = np.array(c["matrix"], dtype=np.float64)
        Q = np.load(os.path.join(args.views, "uvp_%s_s%d.npy" % (prop, n))).astype(np.float64)
        rgba = Image.open(os.path.join(args.views, "prop_%s_s%d.png" % (prop, n))).convert("RGBA").resize((N, N), Image.LANCZOS)
        src = Image.new("RGB", (N, N), (255, 255, 255))
        src.paste(rgba, (0, 0), rgba.split()[-1])
        SRC.append(src)
        INS.append((np.asarray(rgba.split()[-1]) > 127) & (Q[..., 3] > 0.5))
        CAM.append((np.linalg.inv(m), m[:3, 3], float(c["lens"]) / 36.0, Q))

    one = ("The picture shows %s, an existing 3D model, in soft even light. Remake its surface as %s, as if this very object had been made that way, in the same soft even "
           "light with no cast shadows. Keep its shape, its outline, its size and its place exactly. Plain white background." % (what, style))
    t0 = time.perf_counter()
    alone = [dream(one, [SRC[n]], SRC[n], hold(INS[n]), STEP[args.weight]) for n in range(4)]
    R["seconds"]["four_sides_each_on_its_own"] = round(time.perf_counter() - t0, 1)
    front = alone[0]
    # the front dream turned to other sides
    turned, R["seconds"]["turns"] = {}, {}
    for name, phrase in TURNS.items():
        t = time.perf_counter()
        kept = os.path.join(args.out, "turned_%s.jpg" % name)
        if os.path.exists(kept):                                   # made by an earlier run from the same front dream (same seed)
            turned[name] = Image.open(kept).convert("RGB").resize((N, N), Image.LANCZOS)
            continue
        data, _t = timed_job(client, turn_job(phrase, args.seed, nodes), {"dreamer_qt_in.png": png(front)})
        turned[name] = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N), Image.LANCZOS)
        turned[name].save(os.path.join(args.out, "turned_%s.jpg" % name), quality=92)
        R["seconds"]["turns"][name] = round(time.perf_counter() - t, 1)
    # which turned picture shows which side: the one whose outline lies best on the mesh's outline from that side (after centring and sizing it to the mesh's box)
    def fitted(pic, n):
        a = np.asarray(pic).astype(int)
        fg = (255 - a.min(axis=2)) > 28
        if fg.sum() < 500:
            return pic, 0.0
        ys, xs = np.nonzero(fg)
        my, mx = np.nonzero(INS[n])
        bx = (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1)
        tw, th = mx.max() + 1 - mx.min(), my.max() + 1 - my.min()
        crop = pic.crop(bx).resize((int(tw), int(th)), Image.LANCZOS)
        out = Image.new("RGB", (N, N), (255, 255, 255))
        out.paste(crop, (int(mx.min()), int(my.min())))
        f2 = (255 - np.asarray(out).astype(int).min(axis=2)) > 28
        return out, float((f2 & INS[n]).sum()) / max(float((f2 | INS[n]).sum()), 1.0)

    def shape(mask, S=96):
        """An outline brought to one common size and centre (same scale both ways), so that outlines from different pictures can be laid on each other."""
        ys, xs = np.nonzero(mask)
        k = S * 0.42 / max(np.sqrt(float(mask.sum())), 1.0)
        g = np.zeros((S, S), dtype=bool)
        yy, xx = ((ys - ys.mean()) * k + S / 2).astype(int), ((xs - xs.mean()) * k + S / 2).astype(int)
        ok = (yy >= 0) & (yy < S) & (xx >= 0) & (xx < S)
        g[yy[ok], xx[ok]] = True
        return g

    solid = lambda pic: (255 - np.asarray(pic).astype(int).min(axis=2)) > 28
    guide, R["turn_for_side"] = {}, {}
    free = dict(turned)
    for n in (1, 3, 2):
        want = shape(INS[n])
        score = {k: float((shape(solid(v)) & want).sum()) / max(float((shape(solid(v)) | want).sum()), 1.0) for k, v in free.items()}
        best = max(score, key=score.get)
        guide[n] = fitted(free.pop(best), n)[0]
        R["turn_for_side"]["s%d" % n] = {"turn": best, "outline_overlap": round(score[best], 3), "runner_up": sorted(score.items(), key=lambda kv: -kv[1])[1][0] if len(score) > 1 else None}
    t0 = time.perf_counter()
    led = [front] + [None] * 3
    for n in (1, 2, 3):
        led[n] = dream("The first picture shows %s, an existing 3D model in soft even light. The second picture shows the same object from this same side after it was "
                       "remade as %s. Remake the surface of the object in the first picture exactly as the second picture shows it: the same patches, the same colours "
                       "and the same marks in the same places on it. Soft even light, no cast shadows. Keep the first picture's shape, outline, size and place exactly. "
                       "Plain white background." % (what, style), [SRC[n], guide[n]], SRC[n], hold(INS[n]), STEP[args.weight])
    R["seconds"]["three_sides_led_by_turned_pictures"] = round(time.perf_counter() - t0, 1)

    # a second way, with no angle names at all: Qwen remakes each side's plain capture as the object in the front dream
    t0 = time.perf_counter()
    qled = [front] + [None] * 3
    for n in (1, 2, 3):
        data, _t = timed_job(client, turn_job("The first picture shows %s as a plain grey 3D model. The second picture shows the very same object, remade as %s, seen from another "
                                              "side. Remake the object in the first picture so that it is that same remade object seen from the first picture's side: the same "
                                              "materials, the same patches and colours, carried round to this side. Keep the first picture's camera, shape, outline and size "
                                              "exactly. Soft even light, plain white background." % (what, style), args.seed, nodes,
                                              pictures=("dreamer_qt_a.png", "dreamer_qt_b.png"), angles=False), {"dreamer_qt_a.png": png(SRC[n]), "dreamer_qt_b.png": png(front)})
        q = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N), Image.LANCZOS)
        q.save(os.path.join(args.out, "qwen_side_%d.jpg" % n), quality=92)
        R.setdefault("qwen_side_outline_overlap", {})["s%d" % n] = round(float((solid(q) & INS[n]).sum()) / max(float((solid(q) | INS[n]).sum()), 1.0), 3)
        qled[n] = q
    R["seconds"]["three_sides_remade_by_qwen"] = round(time.perf_counter() - t0, 1)

    UP, UN = np.load(os.path.join(args.views, "uv_pos_%s.npy" % prop)).astype(np.float64), np.load(os.path.join(args.views, "uv_nrm_%s.npy" % prop)).astype(np.float64)
    U = UP.shape[0]
    nl = np.linalg.norm(UN[..., :3], axis=2)
    valid = nl > 0.5
    X, Nn = UP[..., :3].reshape(-1, 3), (UN[..., :3] / np.maximum(nl, 1e-9)[..., None]).reshape(-1, 3)
    gu, gv = np.meshgrid((np.arange(U) + 0.5) / U, 1.0 - (np.arange(U) + 0.5) / U)
    geo = []
    for n, (Mi, eye, f, Q) in enumerate(CAM):
        cc = X @ Mi[:3, :3].T + Mi[:3, 3]
        z = -cc[:, 2]
        col = np.floor((0.5 + f * cc[:, 0] / np.maximum(z, 1e-6)) * N).astype(int)
        row = np.floor((0.5 - f * cc[:, 1] / np.maximum(z, 1e-6)) * N).astype(int)
        ok = (z > 1e-6) & (col >= 0) & (col < N) & (row >= 0) & (row < N)
        col, row = np.clip(col, 0, N - 1), np.clip(row, 0, N - 1)
        same = np.hypot(Q[row, col, 0] - gu.reshape(-1), Q[row, col, 1] - gv.reshape(-1)) * U < args.texels
        to = eye - X
        facing = np.sum(Nn * to / np.maximum(np.linalg.norm(to, axis=1, keepdims=True), 1e-9), axis=1)
        shows = (ok & INS[n][row, col] & same & valid.reshape(-1)).reshape(U, U)
        geo.append((row.reshape(U, U), col.reshape(U, U), np.where(shows, facing.reshape(U, U), 0.0)))

    def to_texture(pictures):
        F = np.stack([g[2] for g in geo])
        C = np.stack([to_lin(p)[g[0], g[1]] for p, g in zip(pictures, geo)])
        order = np.argsort(-F, axis=0)
        ii, jj = np.mgrid[0:U, 0:U]
        f0, f1 = F[order[0], ii, jj], F[order[1], ii, jj]
        both = (f0 > 0.3) & (f1 > 0.3)
        gap = float(np.abs(C[order[0], ii, jj] - C[order[1], ii, jj])[both].mean())
        done = f0 > 0.1
        return np.where(done[..., None], C[order[0], ii, jj], 0.0), done, gap

    bleed = lambda t: np.where(valid[..., None], t, masked_soft(t, valid, 6))
    R["sides_disagree_where_two_see_a_texel"] = {}
    for name, pics in (("alone", alone), ("led", led), ("qwen", qled)):
        tex, done, gap = to_texture(pics)
        R["sides_disagree_where_two_see_a_texel"][name] = round(gap, 4)
        to_img(bleed(np.where((valid & ~done)[..., None], 0.18, tex))).save(os.path.join(args.out, "uv_%s.png" % name))
    rows = Image.new("RGB", (388 * 4 - 4, 388 * 5 - 4), (255, 255, 255))
    blank = Image.new("RGB", (N, N), (255, 255, 255))
    for r, pics in enumerate((SRC, alone, [front] + [guide[n] for n in (1, 2, 3)], led, qled)):
        for n in range(4):
            rows.paste((pics[n] or blank).resize((384, 384), Image.LANCZOS), (n * 388, r * 388))
    rows.save(os.path.join(args.out, "sides.jpg"), quality=90)
    json.dump(R, open(os.path.join(args.out, "qwen_turn_results.json"), "w"), indent=1)
    print(json.dumps(R), flush=True)
    print("QWEN TURN DONE", flush=True)


if __name__ == "__main__":
    main()
