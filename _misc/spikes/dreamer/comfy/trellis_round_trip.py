"""Dreamer spike: a dreamed picture -> a textured mesh with TRELLIS.2, using ComfyUI's own template.

Throwaway (not shipped).  Plain Python (standard library) against a running ComfyUI that has the
TRELLIS.2 files its "Pixal3D / TRELLIS.2 image to model" template asks for:

    python trellis_round_trip.py --url http://127.0.0.1:8188 --template <.../3d_pixal3d_trellis2_image_to_model.json>
                                 --image dream.png --comfy-output <ComfyUI output dir> --out <dir> [--pixal3d]

Nothing of the template is copied into this repository: the script reads it from the ComfyUI
install at run time, turns it from the editor's format into the format the HTTP API takes (using the
server's own node list to name the values), swaps in our picture, and runs it.  The template removes
the background itself, builds the shape, textures it, unwraps it and bakes colour, roughness,
metallic, normal and occlusion maps.
"""

import argparse
import glob
import json
import os
import shutil
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comfy_client import ComfyClient  # noqa: E402

def to_api(template, info):
    """Editor format -> API format.  Returns (prompt dict, list of notes about anything odd)."""
    links = {l[0]: (str(l[1]), l[2]) for l in template["links"]}
    prompt, notes = {}, []
    for node in template["nodes"]:
        kind = node["type"]
        if kind in ("MarkdownNote", "Note", "Preview3DAdvanced", "Preview3D") or node.get("mode", 0) in (2, 4):
            continue
        spec = info.get(kind)
        if spec is None:
            notes.append("unknown node type %s (id %s)" % (kind, node["id"]))
            continue
        sockets = {i["name"]: i for i in node.get("inputs", [])}
        values = list(node.get("widgets_values") or [])
        inputs, at = {}, 0
        for section in ("required", "optional"):
            for name, decl in spec["input"].get(section, {}).items():
                typ = decl[0]
                opts = decl[1] if len(decl) > 1 and isinstance(decl[1], dict) else {}
                sock = sockets.get(name)
                # a value box in the editor: either it has no socket at all, or its socket says it wraps a widget
                if sock is None or "widget" in sock:
                    if at < len(values):
                        inputs[name] = values[at]
                    elif "default" in opts:                    # the template is older than the node: take the node's default
                        inputs[name] = opts["default"]
                        notes.append("%s %s: %s not in the template, default used" % (kind, node["id"], name))
                    at += 1
                    if typ == "COMFY_DYNAMICCOMBO_V3":         # a choice that brings its own extra boxes
                        chosen = next((o for o in opts.get("options", []) if o.get("key") == inputs.get(name)), None)
                        for sec in ("required", "optional"):
                            for sub in ((chosen or {}).get("inputs", {}).get(sec, {})):
                                if at < len(values):
                                    inputs[name + "." + sub] = values[at]
                                    inputs[sub] = values[at]
                                at += 1
                    if opts.get("control_after_generate"):
                        at += 1                                # the "fixed / randomize" box next to a seed
                if sock is not None and sock.get("link") is not None:
                    src, slot = links[sock["link"]]
                    inputs[name] = [src, slot]
        prompt[str(node["id"])] = {"class_type": kind, "inputs": inputs}
    return prompt, notes


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8188")
    ap.add_argument("--template", required=True)
    ap.add_argument("--image", required=True)
    ap.add_argument("--comfy-output", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--pixal3d", action="store_true", help="use the template's other model instead of TRELLIS.2")
    ap.add_argument("--dump", action="store_true", help="only write the converted job and stop")
    ap.add_argument("--vertex-colours", action="store_true",
                    help="save the template's painted mesh (colour per vertex) and skip unwrapping and texture baking")
    ap.add_argument("--faces", type=int, default=0, help="face count to reduce the mesh to before unwrapping (template: 700000)")
    ap.add_argument("--texture", type=int, default=0, help="size of the baked textures (template: 4096)")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    template = json.load(open(args.template, encoding="utf-8"))
    info = json.load(urllib.request.urlopen(args.url + "/object_info", timeout=30))
    prompt, notes = to_api(template, info)
    for node in prompt.values():
        if node["class_type"] == "LoadImage":
            node["inputs"]["image"] = "dreamer_trellis_in.png"
        if node["class_type"] == "PrimitiveBoolean":
            node["inputs"]["value"] = not args.pixal3d          # the template's switch: true = TRELLIS.2
        if node["class_type"] == "DecimateMesh" and args.faces:
            for k, v in node["inputs"].items():
                if v == 700000:
                    node["inputs"][k] = args.faces
        if node["class_type"] == "PrimitiveInt" and args.texture and node["inputs"].get("value") == 4096:
            node["inputs"]["value"] = args.texture
        if node["class_type"] == "Save3DAdvanced":
            node["inputs"]["filename_prefix"] = "dreamer_trellis/gnome"
    if args.vertex_colours:
        save_id = next(k for k, n in prompt.items() if n["class_type"] == "Save3DAdvanced")
        painted = next(k for k, n in prompt.items() if n["class_type"] == "MeshToFile3D"
                       and prompt[n["inputs"]["mesh"][0]]["class_type"] == "PaintMesh")
        prompt[save_id]["inputs"]["model_3d"] = [painted, 0]
        keep, todo = set(), [save_id]
        while todo:                                            # only what the saved file needs
            nid = todo.pop()
            if nid in keep:
                continue
            keep.add(nid)
            todo.extend(v[0] for v in prompt[nid]["inputs"].values() if isinstance(v, list) and len(v) == 2 and str(v[0]) in prompt)
        prompt = {k: v for k, v in prompt.items() if k in keep}
    with open(os.path.join(args.out, "trellis_job_as_sent.json"), "w", encoding="utf-8") as fh:
        json.dump(prompt, fh, indent=1)
    print("notes:", notes, flush=True)
    if args.dump:
        return
    client = ComfyClient(args.url, timeout=1800.0)
    before = set(glob.glob(os.path.join(args.comfy_output, "**", "*.glb"), recursive=True))
    t0 = time.perf_counter()
    client.upload_image("dreamer_trellis_in.png", open(args.image, "rb").read())
    try:
        pid = client.submit(prompt)
    except Exception as exc:
        details = getattr(exc, "details", None)
        print("submit refused:", flush=True)
        for nid, err in (details or {}).get("node_errors", {}).items():
            kind = err.get("class_type")
            print(nid, kind, [(e["details"]) for e in err["errors"]], flush=True)
            print("   sent:", json.dumps(prompt[nid]["inputs"])[:500], flush=True)
            print("   spec:", json.dumps({sec: {k: (v[0] if not isinstance(v[0], list) else "list") for k, v in info[kind]["input"].get(sec, {}).items()} for sec in ("required", "optional")})[:900], flush=True)
        print(json.dumps((details or {}).get("error"))[:600], flush=True)
        raise SystemExit(2)
    try:
        client.wait(pid, poll=0.5, timeout=1800)
    except Exception as exc:
        print("wait ended with:", repr(exc)[:600], json.dumps(getattr(exc, "details", None))[:2500], flush=True)
    new = []
    for _ in range(20):
        new = sorted(set(glob.glob(os.path.join(args.comfy_output, "**", "*.glb"), recursive=True)) - before, key=os.path.getmtime)
        if new:
            break
        time.sleep(0.5)
    R = {"model": "pixal3d" if args.pixal3d else "trellis2", "vertex_colours_only": args.vertex_colours, "faces": args.faces or 700000, "texture": args.texture or 4096, "seconds_including_model_load": round(time.perf_counter() - t0, 1),
         "glb": None, "notes": notes}
    if new:
        dst = os.path.join(args.out, "gnome_trellis.glb")
        shutil.copy2(new[-1], dst)
        R["glb"], R["glb_bytes"] = os.path.basename(dst), os.path.getsize(dst)
    with open(os.path.join(args.out, "trellis_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)
    print(json.dumps(R), flush=True)


if __name__ == "__main__":
    main()
