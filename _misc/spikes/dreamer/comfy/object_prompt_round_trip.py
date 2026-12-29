"""Dreamer spike: dream the frames of ``object_prompt_poke.py`` with per-object prompts and view styles.

Throwaway (not shipped).  Plain Python against a running ComfyUI with FLUX.2 klein 4B:

    python object_prompt_round_trip.py --url http://127.0.0.1:8188 --frames <dir from the poke> --out <dir>

The prompt is put together the way Dreamer would: the view's style first, then one sentence per
object from the prompt stored on that object.  Objects are pointed at by their flat viewport
colour ("the red object ..."), since klein takes the capture as a reference picture and has no
masks.  Same seed for every frame.  Writes one picture per style and frame, plus ``object_results.json``.
"""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient  # noqa: E402
from round_trip_real import build_klein, timed_job  # noqa: E402
import round_trip_real  # noqa: E402

STYLES = {
    "photo": "A studio product photograph, soft light, shallow depth of field.",
    "pencil": "A loose graphite pencil sketch on cream paper, visible hatching.",
    "oil": "A thick impasto oil painting, visible brush strokes, rich colour.",
    "watercolor": "A light watercolor painting on textured paper, soft washes and bleeding edges.",
}


def make_prompt(style_text, objects, with_objects=True):
    parts = ["Redraw this picture as: " + style_text]
    if with_objects:
        for ob in objects:
            parts.append("The %s object is made of %s." % (ob["colour"], ob["prompt"]))
        parts.append("Do not keep the flat red, blue and green colours.")
    parts.append("The grey ground stays a plain floor. Keep every object's position, size and shape exactly.")
    return " ".join(parts)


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
    out = {"model": args.model, "steps": args.steps, "size": [w, h], "seed": 7, "prompts": {}, "ms": {}}
    tags = ["%s_%02d" % (m, i) for m in "AB" for i in range(meta["frames"])]
    jobs = [(name, text, True) for name, text in STYLES.items()] + [("photo_no_object_prompts", STYLES["photo"], False)]
    for name, text, with_objects in jobs:
        round_trip_real.KLEIN_PROMPT = make_prompt(text, meta["objects"], with_objects)
        out["prompts"][name] = round_trip_real.KLEIN_PROMPT
        times = []
        for tag in (tags if with_objects else tags[:1]):
            src = open(os.path.join(args.frames, tag + "_colour.png"), "rb").read()
            wf = build_klein(args.model, args.steps, 7, "dreamer_source.png", w, h)
            t0 = time.perf_counter()
            data, _t = timed_job(client, wf, {"dreamer_source.png": src})
            times.append((time.perf_counter() - t0) * 1000.0)
            with open(os.path.join(args.out, "%s_%s.png" % (name, tag)), "wb") as fh:
                fh.write(data)
        times.sort()
        out["ms"][name] = {"first": round(times[-1], 1) if len(times) == 1 else None, "median": round(times[len(times) // 2], 1), "jobs": len(times)}
        with open(os.path.join(args.out, "object_results.json"), "w", encoding="utf-8") as fh:
            json.dump(out, fh, indent=1)
    print(json.dumps(out["ms"], indent=1))


if __name__ == "__main__":
    main()
