"""Dreamer spike: the far band of a set, as one all-round picture for a world dome.

Throwaway (not shipped).  FLUX.2 klein drew a wide picture when asked for a panorama.  This uses a
model pairing made for it: Qwen-Image with a 360 LoRA (and a step-saving LoRA), after ComfyUI's own
template ``template_qwen_Image_2512_360_lora`` (same shape, the older base model that is already on
the machine).  Text only: the forest is described, it is not taken from the dream's pixels.

    python dome_round_trip.py --url http://127.0.0.1:8199 --out <dir> [--prompt "..."]
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient                       # noqa: E402

TRIGGER = "equirectangular 360 image, "
FOREST = ("the middle of a misty forest clearing, tall old trees with mossy trunks standing all around, forest floor with fallen orange leaves "
          "and tufts of grass, pale blue-green fog between the trunks, pale sky above through the branches, soft even light, "
          "stylised cartoon illustration, hand-painted look, clean simple shapes, dark outlines")


def build(prompt, seed, steps, width, height):
    return {
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": "qwen_image_fp8_e4m3fn.safetensors", "weight_dtype": "default"}},
        "fast": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["unet", 0], "lora_name": "Qwen-Image-Lightning-8steps-V2.0-bf16.safetensors", "strength_model": 1.0}},
        "pano": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["fast", 0], "lora_name": "qwen-360-diffusion-int8-bf16-v1.safetensors", "strength_model": 1.0}},
        "shift": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["pano", 0], "shift": 3.1}},
        "clip": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen_2.5_vl_7b_fp8_scaled.safetensors", "type": "qwen_image", "device": "default"}},
        "vae": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_vae.safetensors"}},
        "pos": {"class_type": "CLIPTextEncode", "inputs": {"text": TRIGGER + prompt, "clip": ["clip", 0]}},
        "neg": {"class_type": "CLIPTextEncode", "inputs": {"text": "people, animals, text, watermark, blurry, seam", "clip": ["clip", 0]}},
        "lat": {"class_type": "EmptySD3LatentImage", "inputs": {"width": width, "height": height, "batch_size": 1}},
        "ks": {"class_type": "KSampler", "inputs": {"model": ["shift", 0], "positive": ["pos", 0], "negative": ["neg", 0], "latent_image": ["lat", 0],
                                                    "seed": seed, "steps": steps, "cfg": 1.0, "sampler_name": "euler", "scheduler": "simple", "denoise": 1.0}},
        "dec": {"class_type": "VAEDecode", "inputs": {"samples": ["ks", 0], "vae": ["vae", 0]}},
        "save": {"class_type": "SaveImage", "inputs": {"images": ["dec", 0], "filename_prefix": "dreamer_dome"}},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--out", required=True)
    ap.add_argument("--prompt", default=FOREST)
    ap.add_argument("--seed", type=int, default=21)
    ap.add_argument("--steps", type=int, default=8)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=1200.0)
    R = {"prompt": TRIGGER + args.prompt, "seed": args.seed, "steps": args.steps, "size": [2048, 1024]}
    t0 = time.perf_counter()
    try:
        refs = client.wait(client.submit(build(args.prompt, args.seed, args.steps, 2048, 1024)), poll=0.5, timeout=1200)
        data = client.fetch_image(refs[0])
        with open(os.path.join(args.out, "dome.png"), "wb") as fh:
            fh.write(data)
    except Exception as exc:
        R["error"] = repr(exc)[:300] + " " + json.dumps(getattr(exc, "details", None))[:2500]
    R["seconds_including_model_load"] = round(time.perf_counter() - t0, 1)
    with open(os.path.join(args.out, "dome_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:3000], flush=True)
    print("DOME DONE", flush=True)


if __name__ == "__main__":
    main()
