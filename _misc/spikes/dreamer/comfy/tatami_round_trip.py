"""Dreamer spike: a finished texture turned into material maps with Comfy Tatami (base colour, normal, height, roughness, ambient occlusion).  Throwaway (not shipped).

Tatami is five LoRAs for Qwen-Image-Edit-2509, each with a conditioning file and a VAE of its own (Apache 2.0 per Comfy).  One step a map.  The way the
nodes are joined and their settings follow Comfy's published "Image to Material" template; no file of theirs is kept here.  The seamless-tiling nodes of
that template are left out: a UV sheet does not repeat.  The base model here is the fp8 file already on the maintainer's PC, not the int8 file the
template names.

    python tatami_round_trip.py --url ... --texture uv.png --out <dir> [--unet Qwen-Image-Edit-2509_fp8_e4m3fn.safetensors]
"""

import argparse
import io
import json
import os
import sys
import time

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                              # noqa: E402
from round_trip_real import timed_job                             # noqa: E402

MAPS = {"basecolor": ("albedo", "albedo", "albedo"), "roughness": ("albedo", "albedo", None), "normal": ("normals", "normals", "normals"),
        "height": ("depth", "depth_log_stage2", "depth"), "ao": ("depth", "depth_log_stage2", None)}      # map: conditioning, VAE, what the post step is told


def job(unet, name):
    cond, vae, post = MAPS[name]
    wf = {"u": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
          "m": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["u", 0], "shift": 1.73, "sampling": "img_to_img_velocity"}},
          "l": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["m", 0], "lora_name": "comfy_tatami_%s.safetensors" % name, "strength_model": 1.0}},
          "c": {"class_type": "ConditioningLoader", "inputs": {"conditioning_name": "marigold_v2_%s_conditioning.safetensors" % cond}},
          "v": {"class_type": "VAELoader", "inputs": {"vae_name": "marigold_v2_%s_vae.safetensors" % vae}},
          "i": {"class_type": "LoadImage", "inputs": {"image": "dreamer_tatami_in.png"}},
          "e": {"class_type": "VAEEncode", "inputs": {"pixels": ["i", 0], "vae": ["v", 0]}},
          "g": {"class_type": "BasicGuider", "inputs": {"model": ["l", 0], "conditioning": ["c", 0]}},
          "n": {"class_type": "DisableNoise", "inputs": {}},
          "k": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
          "s": {"class_type": "ManualSigmas", "inputs": {"sigmas": "0.5, 0"}},
          "x": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["n", 0], "guider": ["g", 0], "sampler": ["k", 0], "sigmas": ["s", 0], "latent_image": ["e", 0]}},
          "d": {"class_type": "VAEDecode", "inputs": {"samples": ["x", 0], "vae": ["v", 0]}}}
    last = ["d", 0]
    if post:
        wf["p"] = {"class_type": "MarigoldV2PostProcess", "inputs": {"image": ["d", 0], "prediction": post}}
        last = ["p", 0]
    wf["o"] = {"class_type": "SaveImage", "inputs": {"images": last, "filename_prefix": "dreamer_tatami_" + name}}
    return wf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--texture", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--unet", default="Qwen-Image-Edit-2509_fp8_e4m3fn.safetensors")
    ap.add_argument("--size", type=int, default=1024)
    ap.add_argument("--maps", default="", help="only these maps, comma separated")
    ap.add_argument("--tag", default="", help="a word added to the output names, to keep several inputs apart")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=1800.0)
    src = Image.open(args.texture).convert("RGB").resize((args.size, args.size), Image.LANCZOS)
    b = io.BytesIO()
    src.save(b, format="PNG")
    R = {"unet": args.unet, "seconds": {}, "maps": {}}
    tiles = [src]
    for name in (args.maps.split(",") if args.maps else MAPS):
        t = time.perf_counter()
        try:
            data, _t = timed_job(client, job(args.unet, name), {"dreamer_tatami_in.png": b.getvalue()})
            im = Image.open(io.BytesIO(data))
            im = im.convert("RGB") if name in ("basecolor", "normal") else im.convert("L")
            im.save(os.path.join(args.out, "tatami_%s%s.png" % (name, args.tag)))
            a = np.asarray(im, dtype=np.float64) / 255.0
            R["maps"][name] = {"mean": round(float(a.mean()), 3), "spread": round(float(a.std()), 3)}
            tiles.append(im.convert("RGB"))
        except Exception as e:
            R["maps"][name] = {"failed": repr(e)[:400]}
        R["seconds"][name] = round(time.perf_counter() - t, 1)
        json.dump(R, open(os.path.join(args.out, "tatami_results%s.json" % args.tag), "w"), indent=1)
    sheet = Image.new("RGB", (516 * len(tiles) - 4, 512), (0, 0, 0))
    for i, im in enumerate(tiles):
        sheet.paste(im.resize((512, 512), Image.LANCZOS), (i * 516, 0))
    sheet.save(os.path.join(args.out, "tatami_maps%s.jpg" % args.tag), quality=90)
    print(json.dumps(R), flush=True)
    print("TATAMI DONE", flush=True)


if __name__ == "__main__":
    main()
