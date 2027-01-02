"""Dreamer spike, test 2c: one run on the maintainer's PC.  Throwaway (not shipped).

    python stylised_runner.py <spike temp folder> <pid of the image server this run may stop> <folder with view_no_shadows.png and masks/> <work folder> <folder of the CC0 props>
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

T, PID, SRC, D, PROPS = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5]
REF = sys.argv[6] if len(sys.argv) > 6 else ""
FIRST = sys.argv[7] if len(sys.argv) > 7 and sys.argv[7] != "-" else ""
LOOKS = sys.argv[8] if len(sys.argv) > 8 else ""
VERSIONS = sys.argv[9] if len(sys.argv) > 9 else ""
L, S = os.path.join(T, "live"), os.path.join(T, "comfy_scripts")
EXE = r"C:\3D_Stuff\Bforartists 5.3.1\bforartists.exe"
URL = "http://127.0.0.1:8199"
os.makedirs(D, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
subprocess.run([sys.executable, "-B", os.path.join(S, "stylised_props_round_trip.py"), "--url", URL, "--view", os.path.join(SRC, "view_no_shadows.png"),
                "--masks", os.path.join(SRC, "masks"), "--out", D, "--comfy-output", os.path.join(T, "comfy", "output")] + (["--reference", REF] if REF and REF != "-" else []) + (["--looks", LOOKS] if LOOKS else []) + (["--versions", VERSIONS] if VERSIONS else []))
if FIRST:
    subprocess.run([sys.executable, "-B", os.path.join(S, "stylised_props_round_trip.py"), "--out", D, "--stats-of", FIRST])
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
ip = os.path.join(D, "stylised_items.json")
if os.path.exists(ip):
    items = json.load(open(ip, encoding="utf-8"))
    spec = json.load(open(os.path.join(L, "gnome_room_block_gnome.json"), encoding="utf-8"))
    for p in spec["parts"]:
        if p["kind"] == "gltf":
            p["path"] = os.path.join(PROPS, p["asset"], p["asset"] + "_1k.gltf")
    rigs = {"daylight": {"sun_towards": [0.8, -0.5, 0.7], "sun_energy": 4.0, "sun_color": [1.0, 0.96, 0.9], "sun_angle_degrees": 1.0, "ambient": 0.5, "backdrop": [0.55, 0.75, 0.95]},
            "sidelamp": {"sun_energy": 0.0, "ambient": 0.06, "backdrop": [0.012, 0.014, 0.02], "point": {"at": [-2.2, -2.6, 1.2], "energy": 1600.0, "color": [1.0, 0.8, 0.55], "soft": 0.04}}}
    cam, tgt = [2.9, -4.9, 2.5], [0.1, -0.1, 0.8]
    shots = []
    for look in sorted({i["look"] for i in items}):
        for v in sorted({i["version"] for i in items if i["look"] == look}):
            names = [i["name"] for i in items if i["look"] == look and i["version"] == v]
            shots.append(["ui_p_%s_%s_no_material" % (look, v), names, 0, cam, tgt])
            if look not in ("inkwash", "fauve"):
                shots.append(["ui_p_%s_%s_daylight" % (look, v), names, 1, cam, tgt])
            shots.append(["ui_p_%s_%s_sidelamp" % (look, v), names, 1, cam, tgt])
    m = {"blockout": spec, "dream": os.path.join(SRC, "view_no_shadows.png"), "items": items, "splat_material": True, "rigs": rigs, "shots": shots, "only": ["ui_p"],
         "hide_prefixes": ["Gnome", "Chair", "Table"]}
    folder = os.path.join(D, "view")
    os.makedirs(folder, exist_ok=True)
    json.dump(m, open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8"), indent=1)
    subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python", os.path.join(L, "gnome_dream_to_splats_poke.py"),
                    "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), os.path.join(folder, "manifest.json")],
                   env=dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531")))
print("RUNNER DONE", flush=True)
