"""Dreamer spike: dream weight (whole scene and per object) and styles (in and out of step).  Throwaway (not shipped).

The weight dial tried here: the dream does not start from nothing but from the source picture, with only
the last part of the noise schedule run.  Weight 1.0 = all steps (a free dream over the source's layout),
weight 0.25 = the last quarter of the steps (the source, lightly touched).  Per object: the same, with the
noise held to a mask, so only that thing is dreamt and the rest stays as it was.

    python style_weight_round_trip.py --url http://127.0.0.1:8199 --source blockout.png --mask mask_gnome.png --out <dir> --what "<the room>" --thing "<the gnome>"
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
from object_mask_round_trip import build as klein                # noqa: E402
from round_trip_real import timed_job                             # noqa: E402

N = 1024
STEPS = 8
STYLES = {
    "claymation": "stop-motion claymation: everything modelled by hand in soft plasticine, thumb prints and tool marks, rounded chunky shapes, a real miniature set photographed",
    "cartoon": "a stylised 3D cartoon: soft rounded shapes, clean strong colours, smooth surfaces",
    "watercolor": "a watercolour painting on rough paper: loose transparent washes, soft bleeding edges, visible paper grain, pencil lines showing through",
}


def job(prompt, seed, refs, start=None, start_step=0, mask=None):
    """klein, optionally started from a picture part-way down the noise schedule, optionally held to a mask."""
    wf = klein("flux-2-klein-4b-fp8.safetensors", STEPS, seed, refs, N, N, prompt)
    if start:
        wf["s0"] = {"class_type": "LoadImage", "inputs": {"image": start}}
        wf["s1"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["s0", 0], "vae": ["3", 0]}}
        latent = ["s1", 0]
        if mask:
            wf["m0"] = {"class_type": "LoadImage", "inputs": {"image": mask}}
            wf["m1"] = {"class_type": "ImageToMask", "inputs": {"image": ["m0", 0], "channel": "red"}}
            wf["m2"] = {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["s1", 0], "mask": ["m1", 0]}}
            latent = ["m2", 0]
        wf["s2"] = {"class_type": "SplitSigmas", "inputs": {"sigmas": ["12", 0], "step": int(start_step)}}
        wf["15"]["inputs"]["latent_image"] = latent
        wf["15"]["inputs"]["sigmas"] = ["s2", 1]
    return wf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--source", required=True, help="the source picture: the blockout through the dream camera")
    ap.add_argument("--mask", required=True, help="white where the one thing is")
    ap.add_argument("--out", required=True)
    ap.add_argument("--what", required=True)
    ap.add_argument("--thing", required=True)
    ap.add_argument("--seed", type=int, default=11)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
    src = Image.open(args.source).convert("RGB").resize((N, N), Image.LANCZOS)
    m_img = Image.open(args.mask).convert("L").resize((N, N)).filter(ImageFilter.MaxFilter(21)).filter(ImageFilter.GaussianBlur(4))
    m = np.asarray(m_img, dtype=np.float32) / 255.0 > 0.5
    inv = Image.fromarray(255 - np.asarray(m_img))
    R = {"steps": STEPS, "errors": [], "weight": {}, "styles": {}}
    A = lambda im: np.asarray(im, dtype=np.float32) / 255.0

    def run(tag, prompt, seed, refs, start=None, start_step=0, mask=None):
        t0 = time.perf_counter()
        ups = {"dreamer_sw_ref_%d.png" % i: png(r) for i, r in enumerate(refs)}
        if start is not None:
            ups["dreamer_sw_start.png"] = png(start)
        if mask is not None:
            ups["dreamer_sw_mask.png"] = png(mask.convert("RGB"))
        try:
            data, _t = timed_job(client, job(prompt, seed, list(ups)[:len(refs)], "dreamer_sw_start.png" if start is not None else None, start_step,
                                             "dreamer_sw_mask.png" if mask is not None else None), ups)
        except Exception as ex:
            R["errors"].append("%s: %s" % (tag, str(ex)[-400:]))
            return None
        im = Image.open(io.BytesIO(data)).convert("RGB").resize((N, N))
        im.save(os.path.join(args.out, tag + ".jpg"), quality=90)
        return im, round(time.perf_counter() - t0, 1)

    style = STYLES["cartoon"]
    paint = "The picture is a plain grey model. Paint it as %s, in the look of %s. Soft even light. Every thing stays exactly where it is and exactly that size."
    # 1. weight, whole scene: the source, touched more and more
    levels = [(0.25, 6), (0.5, 4), (0.625, 3), (0.75, 2), (1.0, 0)]
    for scope, mask in (("scene", None), ("thing_only", m_img), ("set_only", inv)):
        for w, step in levels:
            tag = "weight_%s_%03d" % (scope, int(w * 100))
            what = args.thing if scope == "thing_only" else args.what
            got = run(tag, paint % (what, style), args.seed, [src], start=src, start_step=step, mask=mask)
            if got:
                d = np.abs(A(got[0]) - A(src)).mean(axis=2)
                R["weight"][tag] = {"weight": w, "steps_run": STEPS - step, "changed_inside_the_thing": round(float(d[m].mean()), 3),
                                    "changed_outside_it": round(float(d[~m].mean()), 3), "seconds": got[1]}
    # 2. styles, in step: the whole picture in one look
    whole = {}
    for k, words in STYLES.items():
        got = run("style_%s" % k, paint % (args.what, words), args.seed, [src])
        if got:
            whole[k] = got[0]
            R["styles"]["style_%s" % k] = {"seconds": got[1]}
    # 3. styles, out of step: the thing in one look inside a set in another (the thing re-dreamt inside its mask, at full weight)
    for thing_style, set_style in (("claymation", "watercolor"), ("cartoon", "claymation"), ("watercolor", "cartoon")):
        if set_style not in whole:
            continue
        tag = "mix_%s_thing_in_%s_set" % (thing_style, set_style)
        got = run(tag, "Paint the grey model in the first picture as %s, in the look of %s. It stays exactly where it is and exactly that size." % (args.thing, STYLES[thing_style]),
                  args.seed + 1, [src], start=whole[set_style], start_step=1, mask=m_img)
        if got:
            d = np.abs(A(got[0]) - A(whole[set_style])).mean(axis=2)
            R["styles"][tag] = {"changed_inside_the_thing": round(float(d[m].mean()), 3), "changed_outside_it": round(float(d[~m].mean()), 3), "seconds": got[1]}
    # 4. style by weight: the cartoon picture pushed towards watercolour, a little to all the way
    if "cartoon" in whole:
        for w, step in levels:
            tag = "restyle_cartoon_to_watercolor_%03d" % int(w * 100)
            got = run(tag, "Repaint this picture as %s. Every thing stays exactly where it is." % STYLES["watercolor"], args.seed + 2, [whole["cartoon"]],
                      start=whole["cartoon"], start_step=step)
            if got:
                R["styles"][tag] = {"weight": w, "changed_from_the_cartoon": round(float(np.abs(A(got[0]) - A(whole["cartoon"])).mean()), 3), "seconds": got[1]}
    with open(os.path.join(args.out, "style_weight_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)
    print("STYLE WEIGHT DONE", flush=True)


if __name__ == "__main__":
    main()
