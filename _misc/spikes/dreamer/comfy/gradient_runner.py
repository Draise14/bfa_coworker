"""Dreamer spike: full-prop re-dream, and one style gradient on two tracks, built in 3D and lit.  Throwaway (not shipped).

    python gradient_runner.py <spike temp folder> <pid of the image server this run may stop> <the room poke's work folder> <work folder>

Source: the room poke's finished unlit cartoon dream (a finished picture, not grey boxes).
  base      : that picture taken apart again, each cut-out dreamt whole before it becomes a splat
  scene_NNN : the whole picture pushed towards watercolour at 25, 50, 75, 100 %, each taken apart and built
  thing_NNN : only the gnome pushed (his own completed cut-out, large and alone), put back, built
Every level is then shown under firelight and under daylight.
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

from PIL import Image

T, PID, SRC, D = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
L, S = os.path.join(T, "live"), os.path.join(T, "comfy_scripts")
EXE = r"C:\3D_Stuff\Bforartists 5.3.1\bforartists.exe"
URL = "http://127.0.0.1:8199"
LEVELS = (25, 50, 75, 100)
DESCRIBE = {"gnome": "a cheerful cartoon garden gnome with a tall red pointed hat, a long white beard, a green coat, two legs and two brown boots, standing",
            "armchair": "a plump patched cartoon armchair", "table": "a little round wooden cartoon table on one leg, with a mug standing on it"}
os.makedirs(D, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}
spec = json.load(open(os.path.join(L, "gnome_room_blockout.json"), encoding="utf-8"))
TURN = math.radians(spec["turn_degrees"])
at = lambda x, y, z: [round(x * math.cos(TURN) - y * math.sin(TURN), 3), round(x * math.sin(TURN) + y * math.cos(TURN), 3), z]
DARK = [0.012, 0.014, 0.02]
RIGS = {"firelight": {"sun_energy": 0.0, "ambient": 0.05, "backdrop": DARK, "point": {"at": at(0.7, 1.15, 0.45), "energy": 900.0, "color": [1.0, 0.45, 0.14], "soft": 0.05},
                      "fill": {"towards": [0.5, -0.8, 0.5], "energy": 0.25, "color": [0.45, 0.55, 1.0]}},
        "daylight": {"sun_towards": [0.8, -0.5, 0.7], "sun_energy": 4.0, "sun_color": [1.0, 0.96, 0.9], "sun_angle_degrees": 1.0, "ambient": 0.5, "backdrop": [0.55, 0.75, 0.95]}}
BLOCK = os.path.join(SRC, "blockout.png")


def stages(out, picture, things, shell):
    cmd = [sys.executable, "-B", os.path.join(S, "scene_stages_round_trip.py"), "--url", URL, "--blockout", BLOCK, "--out", out, "--comfy-output", os.path.join(T, "comfy", "output"),
           "--things", things, "--what", "a cozy room", "--unlit-from", picture, "--complete", "--describe", json.dumps(DESCRIBE)]
    if shell:
        cmd += ["--shell", "the gnome, the armchair and the little table with its mug"]
    subprocess.run(cmd)
    p = os.path.join(out, "scene_items.json")
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else []


def restyle(source, tag, on_white):
    subprocess.run([sys.executable, "-B", os.path.join(S, "restyle_round_trip.py"), "--url", URL, "--source", source, "--out", os.path.join(D, "pictures"), "--tag", tag]
                   + (["--on-white"] if on_white else []))


for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
sets = {}                                                         # level name -> items
base = stages(os.path.join(D, "base"), os.path.join(SRC, "unlit.png"), "gnome,armchair,table", True)
sets["base"] = base
print("BASE", [i["name"] for i in base], flush=True)
gnome = next((i for i in base if i["name"] == "gnome"), None)
if base:
    restyle(os.path.join(SRC, "unlit.png"), "scene", False)
    for w in LEVELS:
        sets["scene_%03d" % w] = stages(os.path.join(D, "scene_%03d" % w), os.path.join(D, "pictures", "scene_%03d.png" % w), "gnome,armchair,table", True)
        print("SCENE", w, len(sets["scene_%03d" % w]), flush=True)
if gnome:
    # the gnome alone: his completed cut-out (large, on white) pushed into the style, then put back where he stood
    whole = Image.open(gnome["cut"]).convert("RGBA")
    white = Image.new("RGB", whole.size, (255, 255, 255))
    white.paste(whole, (0, 0), whole)
    white.save(os.path.join(D, "gnome_alone.png"))
    restyle(os.path.join(D, "gnome_alone.png"), "gnome", True)
    x0, y0, x1, y1 = gnome["box"]
    side, cx, cy = int(max(x1 - x0, y1 - y0) * 1.25), (x0 + x1) // 2, (y0 + y1) // 2
    room = Image.open(os.path.join(D, "base", "unlit_shell.png")).convert("RGB").resize((1024, 1024))
    others = Image.open(os.path.join(SRC, "unlit.png")).convert("RGB").resize((1024, 1024))
    for w in LEVELS:
        g = Image.open(os.path.join(D, "pictures", "gnome_%03d.png" % w)).convert("RGB").resize((side, side), Image.LANCZOS)
        a = whole.split()[-1].resize((side, side), Image.LANCZOS)  # his own outline: the restyle keeps him where he is
        pic = others.copy()
        pic.paste(g, (cx - side // 2, cy - side // 2), a)
        pth = os.path.join(D, "pictures", "thing_%03d.png" % w)
        pic.save(pth)
        got = stages(os.path.join(D, "thing_%03d" % w), pth, "gnome", False)
        sets["thing_%03d" % w] = got
        print("THING", w, len(got), flush=True)
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)

items, shown = [], {}
shell_parts = ["Room floor", "Wall back", "Wall left", "Fireplace", "Chimney", "Mantel", "Window", "Rug"]
for key, its in sets.items():
    names = []
    for i in its:
        i = dict(i, name="%s_%s" % (i["name"], key))
        if i.get("is_shell"):
            i["fit_to"] = shell_parts
        items.append(i)
        names.append(i["name"])
    shown[key] = names
if items:
    items[0]["hide"] = [p["name"] for p in spec["parts"]]
    rest = [n for n in shown["base"] if not n.startswith("gnome_")]
    shots = [["ui_g0_things_alone_no_material", [n for n in shown["base"] if not n.startswith("room_")], 0, None, None]]
    for track in ("thing", "scene"):
        for w in (0,) + LEVELS:
            key = "base" if w == 0 else "%s_%03d" % (track, w)
            if not shown.get(key):
                continue
            names = shown[key] if (track == "scene" or w == 0) else rest + shown[key]
            shots.append(["ui_g_%s_%03d_no_material" % (track, w), names, 0, None, None])
            for rig in RIGS:
                shots.append(["ui_g_%s_%03d_%s" % (track, w, rig), names, 1, None, None])
    m = {"blockout": spec, "dream": os.path.join(SRC, "unlit.png"), "items": items, "splat_material": True, "rigs": RIGS, "shots": shots, "only": ["ui_g"]}
    folder = os.path.join(D, "view")
    os.makedirs(folder, exist_ok=True)
    json.dump(m, open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8"), indent=1)
    subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python", os.path.join(L, "gnome_dream_to_splats_poke.py"),
                    "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), os.path.join(folder, "manifest.json")],
                   env=dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531")))
print("RUNNER DONE", flush=True)
