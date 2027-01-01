"""Dreamer spike: one run of the tagged-scene weight test on the maintainer's PC.  Throwaway (not shipped).

    python half_scene_runner.py <spike temp folder> <pid of the image server this run may stop> <work folder> <folder for the CC0 props>

Three props from Poly Haven (CC0) are fetched once into the given folder; the scene (grey boxes and those props) is
rendered through the dream camera, with a mask of the gnome from the scene itself; then the dreams.
"""
import json
import os
import subprocess
import sys
import time
import urllib.request

T, PID, D, PROPS = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
SCENE = sys.argv[5] if len(sys.argv) > 5 else "gnome_room_half_finished.json"
L, S = os.path.join(T, "live"), os.path.join(T, "comfy_scripts")
EXE = r"C:\3D_Stuff\Bforartists 5.3.1\bforartists.exe"
URL = "http://127.0.0.1:8199"
THING = "a cheerful garden gnome with a tall red pointed hat, a long white beard, a green coat and brown boots"
WHAT = ("the inside of a cute, cozy hobbit-hole room shown as an open corner diorama: warm plastered walls, a wooden plank floor with a round woven rug, "
        "a stone fireplace with a wooden mantel, a small window, an armchair, a little round wooden table, and standing on the rug " + THING)
TAGS = ("In the grey model: the two tall flat planes are the walls and are only walls; the box against the right-hand wall with a ledge on top is the "
        "fireplace, and it is the only fireplace; the small flat square on the wall is the window; the flat disc on the floor is the rug; dark patches "
        "on walls and floor are only shadows, not things.")
os.makedirs(D, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}


def get(url, path):
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "bfa-dreamer-spike"})
    with urllib.request.urlopen(req, timeout=120) as r, open(path, "wb") as fh:
        fh.write(r.read())


def prop(asset):
    """One Poly Haven model as glTF at 1k, with the files it names.  Returns the .gltf path."""
    req = urllib.request.Request("https://api.polyhaven.com/files/" + asset, headers={"User-Agent": "bfa-dreamer-spike"})
    one = json.loads(urllib.request.urlopen(req, timeout=60).read())["gltf"]["1k"]["gltf"]
    folder = os.path.join(PROPS, asset)
    main = os.path.join(folder, os.path.basename(one["url"]))
    get(one["url"], main)
    for rel, inc in one.get("include", {}).items():
        get(inc["url"], os.path.join(folder, *rel.split("/")))
    return main


spec = json.load(open(os.path.join(L, SCENE), encoding="utf-8"))
for p in spec["parts"]:
    if p["kind"] == "gltf":
        p["path"] = prop(p["asset"])
print("PROPS", [os.path.basename(p["path"]) for p in spec["parts"] if p["kind"] == "gltf"], flush=True)
folder = os.path.join(D, "view_a")
os.makedirs(folder, exist_ok=True)
M = os.path.join(D, "masks")
os.makedirs(M, exist_ok=True)
TAGGED = {"walls": ["Wall"], "floor": ["Room floor"], "rug": ["Rug"], "fireplace": ["Fireplace", "Chimney", "Mantel"], "window": ["Window"], "chair": ["Chair"],
          "table": ["Table"], "gnome": ["Gnome"]}
json.dump({"blockout": spec, "render_blockout_to": os.path.join(D, "view.png"), "blockout_no_shadows": os.path.join(D, "view_no_shadows.png"),
           "render_masks": [{"prefixes": v, "to": os.path.join(M, "mask_%s.png" % k)} for k, v in TAGGED.items()], "items": []},
          open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8"), indent=1)
subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python", os.path.join(L, "gnome_dream_to_splats_poke.py"),
                "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), os.path.join(folder, "manifest.json")],
               env=dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531")))
print("VIEW", os.path.exists(os.path.join(D, "view_no_shadows.png")), len(os.listdir(M)), flush=True)
rj = os.path.join(folder, "dream_to_splats_results.json")
depths = {}
if os.path.exists(rj):
    got = json.load(open(rj, encoding="utf-8"))
    depths = {k.replace("mask_", "").replace(".png", ""): v for k, v in got.get("mask_depths", {}).items()}
    print("NO SHADOW RENDER", got.get("no_shadow_render"), flush=True)
json.dump(depths, open(os.path.join(D, "depths.json"), "w"))
print("DEPTHS", depths, flush=True)
try:
    from PIL import Image, ImageChops, ImageStat
    a_, b_ = Image.open(os.path.join(D, "view.png")).convert("L"), Image.open(os.path.join(D, "view_no_shadows.png")).convert("L")
    print("THE TWO RENDERS DIFFER BY", round(ImageStat.Stat(ImageChops.difference(a_, b_)).mean[0] / 255.0, 4), flush=True)
except Exception as ex:
    print("compare failed", ex, flush=True)
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
if os.path.exists(os.path.join(D, "view_no_shadows.png")):
    subprocess.run([sys.executable, "-B", os.path.join(S, "tagged_scene_round_trip.py"), "--url", URL, "--source", os.path.join(D, "view_no_shadows.png"),
                    "--masks", M, "--out", os.path.join(D, "dreams"), "--depths", os.path.join(D, "depths.json"), "--tag-weight"])
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("RUNNER DONE", flush=True)
