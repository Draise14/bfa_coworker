"""Dreamer spike, pokes 1 and 7: a real round trip through a running ComfyUI, timed.

Throwaway measuring script (not shipped).  Plain Python, standard library only:

    python round_trip_real.py --url http://127.0.0.1:8188 --source color.png --depth depth.png --out <dir>

``color.png`` and ``depth.png`` are the passes written by ``viewport_engine_spike.py``
(depth: near is white).  For every recipe below it runs one warm-up job (model load) and
then ``--runs`` timed jobs, and writes ``round_trip_results.json`` plus one result picture
per recipe.  Recipes whose model files the server does not list are skipped and named.
"""

import argparse
import json
import os
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient, ComfyError  # noqa: E402

PROMPT = "a red wooden toy block and a shiny blue glass marble on a grey concrete floor, studio photo, soft light"
NEGATIVE = "blurry, text, watermark"
DEPTH_CN = "controlnet-depth-sdxl-1.0.fp16.safetensors"

# name, checkpoint, steps, cfg, sampler, scheduler, denoise, use depth guidance
RECIPES = [
    ("turbo_2step", "sd_xl_turbo_1.0_fp16.safetensors", 2, 1.0, "euler_ancestral", "normal", 0.5, False),
    ("turbo_2step_depth", "sd_xl_turbo_1.0_fp16.safetensors", 2, 1.0, "euler_ancestral", "normal", 0.5, True),
    ("turbo_4step_depth_strong", "sd_xl_turbo_1.0_fp16.safetensors", 4, 1.0, "euler_ancestral", "normal", 0.75, True),
    ("lightning_2step_depth", "sd_xl_lightning_2step.safetensors", 2, 1.0, "euler", "sgm_uniform", 0.6, True),
]


def build(ckpt, steps, cfg, sampler, scheduler, denoise, depth, seed, source_name, depth_name):
    wf = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "2": {"class_type": "CLIPTextEncode", "inputs": {"text": PROMPT, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode", "inputs": {"text": NEGATIVE, "clip": ["1", 1]}},
        "4": {"class_type": "LoadImage", "inputs": {"image": source_name}},
        "6": {"class_type": "VAEEncode", "inputs": {"pixels": ["4", 0], "vae": ["1", 2]}},
        "9": {"class_type": "KSampler", "inputs": {
            "model": ["1", 0], "positive": ["2", 0], "negative": ["3", 0], "latent_image": ["6", 0],
            "seed": seed, "steps": steps, "cfg": cfg, "sampler_name": sampler, "scheduler": scheduler, "denoise": denoise}},
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["1", 2]}},
        "11": {"class_type": "SaveImage", "inputs": {"images": ["10", 0], "filename_prefix": "dreamer"}},
    }
    if depth:
        wf["5"] = {"class_type": "LoadImage", "inputs": {"image": depth_name}}
        wf["7"] = {"class_type": "ControlNetLoader", "inputs": {"control_net_name": DEPTH_CN}}
        wf["8"] = {"class_type": "ControlNetApplyAdvanced", "inputs": {
            "positive": ["2", 0], "negative": ["3", 0], "control_net": ["7", 0], "image": ["5", 0], "vae": ["1", 2],
            "strength": 0.8, "start_percent": 0.0, "end_percent": 1.0}}
        wf["9"]["inputs"]["positive"] = ["8", 0]
        wf["9"]["inputs"]["negative"] = ["8", 1]
    return wf


def timed_job(client, wf, uploads):
    """One job.  Returns (picture bytes, stage times in ms)."""
    t = {}
    t0 = time.perf_counter()
    for name, data in uploads.items():
        client.upload_image(name, data)
    t1 = time.perf_counter()
    pid = client.submit(wf)
    t2 = time.perf_counter()
    refs = client.wait(pid, poll=0.01, timeout=300)
    t3 = time.perf_counter()
    if not refs:
        raise ComfyError("job %s finished without a picture (fully cached?)" % pid)
    data = client.fetch_image(refs[0])
    t4 = time.perf_counter()
    t.update(upload=(t1 - t0) * 1000, submit=(t2 - t1) * 1000, wait=(t3 - t2) * 1000, fetch=(t4 - t3) * 1000, total=(t4 - t0) * 1000)
    return data, t


def med(rows, key):
    return round(statistics.median(r[key] for r in rows), 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--source", required=True)
    ap.add_argument("--depth", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--runs", type=int, default=8)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    path = os.path.join(args.out, "round_trip_results.json")
    client = ComfyClient(args.url, timeout=120.0)
    source, depth = open(args.source, "rb").read(), open(args.depth, "rb").read()
    info = json.loads(client._request("/object_info/CheckpointLoaderSimple"))
    ckpts = info["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"][0]
    cns = json.loads(client._request("/object_info/ControlNetLoader"))["ControlNetLoader"]["input"]["required"]["control_net_name"][0]
    stats = client.system_stats()
    out = {"url": args.url, "comfyui": stats.get("system", {}).get("comfyui_version"),
           "device": [{k: d.get(k) for k in ("name", "vram_total", "vram_free")} for d in stats.get("devices", [])],
           "source_bytes": len(source), "depth_bytes": len(depth), "prompt": PROMPT, "runs": args.runs, "recipes": {}, "skipped": {}}

    def save():
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=1)

    for name, ckpt, steps, cfg, sampler, scheduler, denoise, use_depth in RECIPES:
        if ckpt not in ckpts or (use_depth and DEPTH_CN not in cns):
            out["skipped"][name] = "model file not listed by the server"
            continue
        uploads = {"dreamer_source.png": source}
        if use_depth:
            uploads["dreamer_depth.png"] = depth
        rec = {"checkpoint": ckpt, "steps": steps, "cfg": cfg, "sampler": sampler, "scheduler": scheduler, "denoise": denoise, "depth": use_depth}
        out["recipes"][name] = rec
        try:
            wf = build(ckpt, steps, cfg, sampler, scheduler, denoise, use_depth, 1, "dreamer_source.png", "dreamer_depth.png")
            _data, warm = timed_job(client, wf, uploads)
            rec["warmup_ms"] = round(warm["total"], 1)
            rows, same_seed = [], []
            for i in range(args.runs):
                wf["9"]["inputs"]["seed"] = 100 + i          # new seed every job, as while orbiting
                data, t = timed_job(client, wf, uploads)
                rows.append(t)
            with open(os.path.join(args.out, name + ".png"), "wb") as fh:
                fh.write(data)
            wf["9"]["inputs"]["seed"] = 7
            first, _t = timed_job(client, wf, uploads)       # same seed, same inputs, twice
            second, t = timed_job(client, wf, uploads)
            same_seed.append(t)
            rec.update({
                "ms_median": {k: med(rows, k) for k in ("upload", "submit", "wait", "fetch", "total")},
                "ms_total_min": round(min(r["total"] for r in rows), 1), "ms_total_max": round(max(r["total"] for r in rows), 1),
                "pictures_per_second": round(1000.0 / med(rows, "total"), 1),
                "result_bytes": len(data),
                "same_seed_identical": first == second,
                "same_seed_repeat_ms": round(t["total"], 1),
            })
        except ComfyError as ex:
            rec["error"] = str(ex)[:600]
        save()
    out["device_after"] = [{k: d.get(k) for k in ("vram_total", "vram_free")} for d in client.system_stats().get("devices", [])]
    save()
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
