"""Dreamer spike: a dreamed picture -> a Gaussian splat with TripoSplat (ComfyUI core nodes).

Throwaway (not shipped).  Plain Python (standard library) against a running ComfyUI that has the
TripoSplat files (model, decoder, DINOv3 ViT-H vision encoder, FLUX.2 VAE, background remover):

    python triposplat_round_trip.py --url http://127.0.0.1:8188 --image dream.png --name gnome --mode object
                                    --comfy-output <ComfyUI output dir> --out <dir> [--gaussians 262144]

``--mode object`` removes the background first, so only the subject becomes a splat.
``--mode scene`` keeps the whole picture, to see what the model does with surroundings.

Saves the splat as a .ply and a few renders of it from around (made by ComfyUI's own splat renderer).
The job is written here by hand from the node list the server reports; the node order follows the
steps ComfyUI's tutorial names (preprocess, condition, sample, decode).
"""

import argparse
import glob
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient  # noqa: E402


def build(mode, gaussians, name, frames):
    wf = {
        "img": {"class_type": "LoadImage", "inputs": {"image": "dreamer_splat_in.png"}},
        "cv": {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": "dino_v3_vit_h.safetensors"}},
        "vae_f": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae.safetensors"}},
        "vae_d": {"class_type": "VAELoader", "inputs": {"vae_name": "triposplat_vae_decoder_fp16.safetensors"}},
        "unet": {"class_type": "UNETLoader", "inputs": {"unet_name": "triposplat_fp16.safetensors", "weight_dtype": "default"}},
    }
    if mode == "object":
        wf["bgm"] = {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": "birefnet.safetensors"}}
        wf["mask"] = {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["bgm", 0], "image": ["img", 0]}}
    else:                                                      # a picture without alpha: its inverted mask keeps everything
        wf["mask"] = {"class_type": "InvertMask", "inputs": {"mask": ["img", 1]}}
    wf.update({
        "pre": {"class_type": "TripoSplatPreprocessImage", "inputs": {"image": ["img", 0], "mask": ["mask", 0], "erode_radius": 1, "size": 1024}},
        "cond": {"class_type": "TripoSplatConditioning", "inputs": {"clip_vision": ["cv", 0], "vae": ["vae_f", 0], "image": ["pre", 0]}},
        "ks": {"class_type": "KSampler", "inputs": {"model": ["unet", 0], "positive": ["cond", 0], "negative": ["cond", 1], "latent_image": ["cond", 2],
                                                    "seed": 46, "steps": 20, "cfg": 3.0, "sampler_name": "dpmpp_2m", "scheduler": "simple", "denoise": 1.0}},
        "dec": {"class_type": "VAEDecodeTripoSplat", "inputs": {"samples": ["ks", 0], "vae": ["vae_d", 0], "num_gaussians": gaussians, "seed": 7}},
        "file": {"class_type": "SplatToFile3D", "inputs": {"splat": ["dec", 0], "format": "ply"}},
        "save": {"class_type": "SaveGLB", "inputs": {"mesh": ["file", 0], "filename_prefix": "dreamer_splat/" + name}},
        "rend": {"class_type": "RenderSplat", "inputs": {"splat": ["dec", 0], "width": 768, "height": 768, "frames": frames, "splat_scale": 1.0, "sharpen": 2.0,
                                                         "headlight_shading": 0.0, "opacity_threshold": 0.0, "render_style": "color", "background": "#848484"}},
        "show": {"class_type": "SaveImage", "inputs": {"images": ["rend", 0], "filename_prefix": "dreamer_splat_" + name}},
        "seen": {"class_type": "SaveImage", "inputs": {"images": ["pre", 0], "filename_prefix": "dreamer_splat_input_" + name}},
    })
    return wf


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--image", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--mode", choices=("object", "scene"), default="object")
    ap.add_argument("--gaussians", type=int, default=262144)
    ap.add_argument("--frames", type=int, default=8)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    client = ComfyClient(args.url, timeout=900.0)
    pat = os.path.join(args.comfy_output, "**", "*.ply")
    before = set(glob.glob(pat, recursive=True))
    t0 = time.perf_counter()
    client.upload_image("dreamer_splat_in.png", open(args.image, "rb").read())
    R = {"name": args.name, "mode": args.mode, "gaussians": args.gaussians, "ply": None, "renders": []}
    try:
        pid = client.submit(build(args.mode, args.gaussians, args.name, args.frames))
        refs = client.wait(pid, poll=0.25, timeout=900)
    except Exception as exc:
        details = getattr(exc, "details", None)
        R["error"] = (repr(exc)[:300] + " " + json.dumps(details)[:2500]) if details else repr(exc)[:600]
        refs = []
    R["seconds_including_model_load"] = round(time.perf_counter() - t0, 1)
    for n, ref in enumerate(refs):
        tag = "input" if "input" in ref.get("filename", "") else "render"
        dst = os.path.join(args.out, "%s_%s_%02d.png" % (args.name, tag, n))
        with open(dst, "wb") as fh:
            fh.write(client.fetch_image(ref))
        R["renders"].append(os.path.basename(dst))
    new = sorted(set(glob.glob(pat, recursive=True)) - before, key=os.path.getmtime)
    if new:
        dst = os.path.join(args.out, args.name + "_splat.ply")
        shutil.copy2(new[-1], dst)
        R["ply"], R["ply_bytes"] = os.path.basename(dst), os.path.getsize(dst)
    with open(os.path.join(args.out, args.name + "_splat_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R)[:1500], flush=True)


if __name__ == "__main__":
    main()
