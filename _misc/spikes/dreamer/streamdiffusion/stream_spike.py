"""Dreamer spike: how fast is StreamDiffusion on the same capture?  (speed poke, second backend)

Throwaway measuring script (not shipped).  Runs in its own Python environment with
StreamDiffusion installed, not in Blender and not in ComfyUI:

    python stream_spike.py --model <sd-turbo folder> --taesd <taesd folder> --source color.png --out <dir>

It runs image-to-image on one picture many times, as a live view would, and writes
``stream_results.json`` plus one result picture per setting.  Times are for the model call
only (picture in memory -> picture in memory), without Blender or any transport.
"""

import argparse
import json
import os
import statistics
import time

import torch
from diffusers import AutoencoderTiny, StableDiffusionPipeline
from PIL import Image

from streamdiffusion import StreamDiffusion
from streamdiffusion.image_utils import postprocess_image

PROMPT = "a red wooden toy block and a shiny blue glass marble on a grey concrete floor, studio photo, soft light"

# name, t_index_list (which noise levels are used: more and lower numbers = more change, slower)
SETTINGS = [
    ("1step_t35", [35]),
    ("1step_t25", [25]),
    ("2step_t22_32", [22, 32]),
    ("1step_t15_strong", [15]),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--taesd", required=True)
    ap.add_argument("--source", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--frames", type=int, default=100)
    ap.add_argument("--width", type=int, default=512)
    ap.add_argument("--height", type=int, default=336)
    ap.add_argument("--xformers", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "stream_results.json")
    out = {"torch": torch.__version__, "gpu": torch.cuda.get_device_name(0), "size": [args.width, args.height],
           "cpu_count": os.cpu_count(), "frames": args.frames, "xformers": args.xformers, "prompt": PROMPT, "settings": {}}

    def save():
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=1)

    t0 = time.perf_counter()
    pipe = StableDiffusionPipeline.from_pretrained(args.model, torch_dtype=torch.float16, variant="fp16").to("cuda")
    if args.xformers:
        pipe.enable_xformers_memory_efficient_attention()
    tiny_vae = AutoencoderTiny.from_pretrained(args.taesd).to(device="cuda", dtype=torch.float16)
    out["load_s"] = round(time.perf_counter() - t0, 1)
    source = Image.open(args.source).convert("RGB").resize((args.width, args.height))

    for name, t_index in SETTINGS:
        rec = {"t_index_list": t_index}
        out["settings"][name] = rec
        try:
            stream = StreamDiffusion(pipe, t_index_list=t_index, torch_dtype=torch.float16, width=args.width, height=args.height,
                                     cfg_type="none")
            stream.vae = tiny_vae
            stream.prepare(prompt=PROMPT, num_inference_steps=50, guidance_scale=0.0)
            for _ in range(max(4, len(t_index) * 2)):        # fill the pipeline's buffer
                stream(source)
            # Three stages, timed apart: picture -> GPU tensor, the model, GPU tensor -> picture.
            pre, model, post = [], [], []
            for _ in range(args.frames):
                t0 = time.perf_counter()
                x_in = stream.image_processor.preprocess(source, args.height, args.width).to(device=stream.device, dtype=stream.dtype)
                torch.cuda.synchronize()
                t1 = time.perf_counter()
                x = stream(x_in)
                torch.cuda.synchronize()
                t2 = time.perf_counter()
                image = postprocess_image(x, output_type="pil")[0]
                t3 = time.perf_counter()
                pre.append((t1 - t0) * 1000.0)
                model.append((t2 - t1) * 1000.0)
                post.append((t3 - t2) * 1000.0)
            image.save(os.path.join(args.out, name + ".png"))
            times = sorted(a + b + c for a, b, c in zip(pre, model, post))
            rec.update({"ms_median": round(statistics.median(times), 2), "ms_p90": round(times[int(len(times) * 0.9)], 2),
                        "ms_max": round(times[-1], 2), "pictures_per_second": round(1000.0 / statistics.median(times), 1),
                        "ms_median_picture_to_gpu": round(statistics.median(pre), 2), "ms_median_model": round(statistics.median(model), 2),
                        "ms_median_gpu_to_picture": round(statistics.median(post), 2),
                        "model_only_per_second": round(1000.0 / statistics.median(model), 1),
                        "vram_peak_mb": int(torch.cuda.max_memory_allocated() / 2**20)})
        except Exception as ex:  # a spike: record and move on
            rec["error"] = "%s: %s" % (type(ex).__name__, str(ex)[:500])
        save()
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
