"""Dreamer spike, view to dream while the camera moves: one run on the maintainer's PC.  Throwaway (not shipped).

    python orbit_redream_runner.py <spike temp folder> <pid of the image server this run may stop> <work folder> <folder of the CC0 props> [stops] [degrees a stop]
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

T, PID, D, PROPS = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
STOPS = int(sys.argv[5]) if len(sys.argv) > 5 else 9
STEP = float(sys.argv[6]) if len(sys.argv) > 6 else 6.0
L, S = os.path.join(T, "live"), os.path.join(T, "comfy_scripts")
EXE = r"C:\3D_Stuff\Bforartists 5.3.1\bforartists.exe"
URL = "http://127.0.0.1:8199"
V = os.path.join(D, "views")
os.makedirs(V, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}
sp = json.load(open(os.path.join(L, "gnome_room_block_gnome.json"), encoding="utf-8"))
for p in sp["parts"]:
    if p["kind"] == "gltf":
        p["path"] = os.path.join(PROPS, p["asset"], p["asset"] + "_1k.gltf")
cam0, tgt = (3.899, -6.593, 3.0), (0.0, 0.0, 1.55)                # the room's dream camera; the orbit swings to both sides of it
r0, a0 = math.hypot(cam0[0], cam0[1]), math.atan2(cam0[1], cam0[0])
views = []
for k in range(STOPS):
    a = a0 + math.radians((k - (STOPS - 1) / 2.0) * STEP)
    views.append({"name": "o%02d" % k, "location": [r0 * math.cos(a), r0 * math.sin(a), cam0[2]], "target": list(tgt), "lens": 50.0, "no_shadows": True,
                  "to": os.path.join(V, "view_o%02d.png" % k), "position_to": os.path.join(V, "pos_o%02d.npy" % k)})
folder = os.path.join(D, "view_a")
os.makedirs(folder, exist_ok=True)
json.dump({"blockout": sp, "render_blockout_to": os.path.join(V, "room.png"), "render_blockout_views": views}, open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8"), indent=1)
subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python", os.path.join(L, "gnome_dream_to_splats_poke.py"),
                "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), os.path.join(folder, "manifest.json")],
               env=dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531")))
rp = os.path.join(folder, "dream_to_splats_results.json")
first = json.load(open(rp, encoding="utf-8")) if os.path.exists(rp) else {}
cams = first.get("blockout_view_cameras", {})
json.dump(cams, open(os.path.join(D, "cams.json"), "w", encoding="utf-8"), indent=1)
print("VIEWS", len(cams), [e[-300:] for e in first.get("errors", [])], flush=True)
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
if len(cams) == STOPS and all(c.get("position") for c in cams.values()):
    subprocess.run([sys.executable, "-B", os.path.join(S, "orbit_redream_round_trip.py"), "--url", URL, "--views", V, "--cams", os.path.join(D, "cams.json"), "--out", D, "--stops", str(STOPS)])
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
print("RUNNER DONE", flush=True)
