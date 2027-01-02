"""Dreamer spike: bind per-object prompts with Blender's object-ID picture instead of the objects' colours.

Throwaway (not shipped).  Plain Python against a running ComfyUI with FLUX.2 klein 4B:

    python object_mask_round_trip.py --url http://127.0.0.1:8188 --frames <dir from object_prompt_poke.py ... grey> --out <dir>

The frames come from the ``grey`` run of the poke: all objects share one grey material.  Three ways
to tell klein which object gets which prompt are compared on the same frames:

* ``names``  no key at all: "the monkey head is made of fur" (the model has to recognise shapes)
* ``key``    the object-ID picture goes in as a second reference: "image 2 is a colour key, red marks ..."
* ``key_only_ids`` the ID picture as the only reference (no shading at all)
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient  # noqa: E402
from round_trip_real import timed_job  # noqa: E402

STYLES = {"photo": "a studio product photograph, soft light, shallow depth of field",
          "watercolor": "a light watercolor painting on textured paper, soft washes and bleeding edges"}
SHAPES = {"Monkey": "monkey head", "Ball": "ball", "Block": "cube"}
TAGS = ["A_00", "A_04", "A_07", "B_04", "B_07"]


def build(unet, steps, seed, refs, width, height, prompt):
    """klein with one or more reference pictures chained into the conditioning."""
    wf = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_3_4b.safetensors", "type": "flux2", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae.safetensors"}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["2", 0]}},
        "7": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["6", 0]}},
        "11": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "12": {"class_type": "Flux2Scheduler", "inputs": {"steps": steps, "width": width, "height": height}},
        "13": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "14": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
    }
    pos, neg = ["6", 0], ["7", 0]
    for k, name in enumerate(refs):
        wf["l%d" % k] = {"class_type": "LoadImage", "inputs": {"image": name}}
        wf["e%d" % k] = {"class_type": "VAEEncode", "inputs": {"pixels": ["l%d" % k, 0], "vae": ["3", 0]}}
        wf["p%d" % k] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": pos, "latent": ["e%d" % k, 0]}}
        wf["n%d" % k] = {"class_type": "ReferenceLatent", "inputs": {"conditioning": neg, "latent": ["e%d" % k, 0]}}
        pos, neg = ["p%d" % k, 0], ["n%d" % k, 0]
    wf["10"] = {"class_type": "CFGGuider", "inputs": {"model": ["1", 0], "positive": pos, "negative": neg, "cfg": 1.0}}
    wf["15"] = {"class_type": "SamplerCustomAdvanced", "inputs": {
        "noise": ["14", 0], "guider": ["10", 0], "sampler": ["11", 0], "sigmas": ["12", 0], "latent_image": ["13", 0]}}
    wf["16"] = {"class_type": "VAEDecode", "inputs": {"samples": ["15", 0], "vae": ["3", 0]}}
    wf["17"] = {"class_type": "SaveImage", "inputs": {"images": ["16", 0], "filename_prefix": "dreamer"}}
    return wf


def prompts(style, objects):
    tail = " The ground stays a plain grey floor. Keep every object's position, size and shape exactly."
    names = "Redraw this picture as %s. " % style + " ".join(
        "The %s is made of %s." % (SHAPES[o["name"]], o["prompt"]) for o in objects) + tail
    key = ("Image 1 is a 3D scene. Image 2 is a flat colour key of the same view: " + ", ".join(
        "%s marks the %s" % (o["colour"], SHAPES[o["name"]]) for o in objects) +
        ". Redraw image 1 as %s. " % style + " ".join(
        "The object marked %s is made of %s." % (o["colour"], o["prompt"]) for o in objects) +
        " Do not show the flat key colours." + tail)
    key_only = ("This is a flat colour key of a 3D scene: " + ", ".join(
        "%s marks a %s" % (o["colour"], SHAPES[o["name"]]) for o in objects) + ", light grey is the floor. "
        "Draw the scene as %s. " % style + " ".join(
        "The %s object is made of %s." % (o["colour"], o["prompt"]) for o in objects) +
        " Do not keep the flat colours or the dark outlines." + tail)
    return {"names": names, "key": key, "key_only_ids": key_only}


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
    client = ComfyClient(args.url, timeout=300.0)
    out = {"model": args.model, "steps": args.steps, "size": [w, h], "seed": 7, "grey_materials": meta.get("grey_materials"), "prompts": {}, "ms": {}}
    for style_name, style in STYLES.items():
        ps = prompts(style, meta["objects"])
        for method, prompt in ps.items():
            out["prompts"]["%s_%s" % (style_name, method)] = prompt
            times = []
            for tag in TAGS:
                colour = open(os.path.join(args.frames, tag + "_colour.png"), "rb").read()
                ids = open(os.path.join(args.frames, tag + "_ids.png"), "rb").read()
                uploads = {"names": {"dreamer_a.png": colour}, "key": {"dreamer_a.png": colour, "dreamer_b.png": ids},
                           "key_only_ids": {"dreamer_b.png": ids}}[method]
                wf = build(args.model, args.steps, 7, sorted(uploads), w, h, prompt)
                t0 = time.perf_counter()
                data, _t = timed_job(client, wf, uploads)
                times.append((time.perf_counter() - t0) * 1000.0)
                with open(os.path.join(args.out, "%s_%s_%s.png" % (style_name, method, tag)), "wb") as fh:
                    fh.write(data)
            times.sort()
            out["ms"]["%s_%s" % (style_name, method)] = round(times[len(times) // 2], 1)
            with open(os.path.join(args.out, "mask_results.json"), "w", encoding="utf-8") as fh:
                json.dump(out, fh, indent=1)
    print(json.dumps(out["ms"], indent=1))


if __name__ == "__main__":
    main()
