"""Dreamer spike: a dreamed, tagged element -> a new mesh (image to 3D in ComfyUI).

Throwaway (not shipped).  Plain Python (numpy, Pillow) against a running ComfyUI that has the
Hunyuan3D 2.1 shape checkpoint (used here only because its recipe is short and the file was on the
machine; its licence is restricted, see the research notes):

    python image_to_mesh_round_trip.py --url http://127.0.0.1:8188 --dream gnome_dream.png --mask gnome_blockout_no_floor.png
                                       --comfy-output <ComfyUI output dir> --out <dir>

The mask comes from Blender (the blockout drawn without the floor), grown by a margin because the
dream paints a little outside the blockout.  Outside the mask the picture is made white.  Shape only,
no texture.  The result is a .glb copied to ``--out``.
"""

import argparse
import glob
import io
import json
import os
import shutil
import sys
import time

import numpy as np
from PIL import Image, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--dream", required=True)
    ap.add_argument("--mask", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--grow", type=int, default=30)
    ap.add_argument("--steps", type=int, default=30)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    dream = Image.open(args.dream).convert("RGB")
    blockout = np.asarray(Image.open(args.mask).convert("RGB").resize(dream.size), dtype=np.int32)
    inside = (blockout.max(axis=-1) - blockout.min(axis=-1)) > 40          # the key colours are saturated, the empty world is grey
    mask = Image.fromarray((inside * 255).astype(np.uint8)).filter(ImageFilter.MaxFilter(args.grow * 2 + 1)).filter(ImageFilter.GaussianBlur(3))
    cut = Image.composite(dream, Image.new("RGB", dream.size, (255, 255, 255)), mask)
    box = mask.point(lambda v: 255 if v > 8 else 0).getbbox()
    side = int(max(box[2] - box[0], box[3] - box[1]) * 1.15)
    cx, cy = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
    square = Image.new("RGB", (side, side), (255, 255, 255))
    square.paste(cut, (side // 2 - cx, side // 2 - cy))
    square = square.resize((1024, 1024), Image.LANCZOS)
    square.save(os.path.join(args.out, "gnome_element_for_3d.jpg"), quality=90)
    buf = io.BytesIO()
    square.save(buf, format="PNG")

    wf = {
        "1": {"class_type": "ImageOnlyCheckpointLoader", "inputs": {"ckpt_name": "hunyuan_3d_v2.1.safetensors"}},
        "2": {"class_type": "LoadImage", "inputs": {"image": "dreamer_element.png"}},
        "3": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": ["1", 0], "shift": 1.0}},
        "13": {"class_type": "CLIPVisionEncode", "inputs": {"clip_vision": ["1", 1], "image": ["2", 0], "crop": "center"}},
        "6": {"class_type": "Hunyuan3Dv2Conditioning", "inputs": {"clip_vision_output": ["13", 0]}},
        "4": {"class_type": "EmptyLatentHunyuan3Dv2", "inputs": {"resolution": 4096, "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {"model": ["3", 0], "positive": ["6", 0], "negative": ["6", 1], "latent_image": ["4", 0],
                                                   "seed": 7, "steps": args.steps, "cfg": 5.0, "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0}},
        "8": {"class_type": "VAEDecodeHunyuan3D", "inputs": {"samples": ["7", 0], "vae": ["1", 2], "num_chunks": 8000, "octree_resolution": 256}},
        "9": {"class_type": "VoxelToMesh", "inputs": {"voxel": ["8", 0], "algorithm": "surface net", "threshold": 0.6}},
        "10": {"class_type": "SaveGLB", "inputs": {"mesh": ["9", 0], "filename_prefix": "dreamer_gnome/mesh"}},
    }
    client = ComfyClient(args.url, timeout=900.0)
    before = set(glob.glob(os.path.join(args.comfy_output, "**", "*.glb"), recursive=True))
    t0 = time.perf_counter()
    client.upload_image("dreamer_element.png", buf.getvalue())
    pid = client.submit(wf)
    try:
        client.wait(pid, poll=0.25, timeout=900)
    except Exception as exc:                                   # the client expects pictures; a mesh job may end without any
        print("wait ended with:", repr(exc)[:300], flush=True)
    new = []
    for _ in range(40):
        new = sorted(set(glob.glob(os.path.join(args.comfy_output, "**", "*.glb"), recursive=True)) - before, key=os.path.getmtime)
        if new:
            break
        time.sleep(0.5)
    seconds = time.perf_counter() - t0
    R = {"seconds_including_model_load": round(seconds, 1), "steps": args.steps, "glb": None, "mask_grown_px": args.grow}
    if new:
        dst = os.path.join(args.out, "gnome_from_dream.glb")
        shutil.copy2(new[-1], dst)
        R["glb"] = os.path.basename(dst)
        R["glb_bytes"] = os.path.getsize(dst)
    with open(os.path.join(args.out, "image_to_mesh_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)


if __name__ == "__main__":
    main()
