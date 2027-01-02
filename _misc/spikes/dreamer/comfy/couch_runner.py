"""Dreamer spike: one run of the couch-and-lamp poke on the maintainer's PC.  Throwaway (not shipped).

    python couch_runner.py <spike temp folder> <pid of the image server this run may stop> <work folder> <hands-on .blend>

Blockout pictures from three sides (viewport), the dreams and splats (image server), the image
server stopped (only the process given, and its children), the splats placed, spliced and
photographed (viewport), the hands-on file saved and left open.
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

T, PID, D, BLEND = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
L, S = os.path.join(T, "live"), os.path.join(T, "comfy_scripts")
EXE = r"C:\3D_Stuff\Bforartists 5.3.1\bforartists.exe"
URL = "http://127.0.0.1:8199"
os.makedirs(D, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}
spike_env = dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531"))


def viewport(folder, manifest):
    os.makedirs(folder, exist_ok=True)
    mp = os.path.join(folder, "manifest.json")
    json.dump(manifest, open(mp, "w", encoding="utf-8"), indent=1)
    subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python",
                    os.path.join(L, "gnome_dream_to_splats_poke.py"), "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), mp], env=spike_env)


spec = json.load(open(os.path.join(L, "couch_and_lamp_blockout.json"), encoding="utf-8"))
cam, tgt = (3.899, -6.593, 3.0), [0.0, 0.0, 1.55]
views = []
for name, deg in (("back_right", 120.0), ("left_side", -120.0)):
    a = math.radians(deg)
    views.append({"name": name, "lens": 50.0, "target": tgt, "blockout": os.path.join(D, "blockout_%s.png" % name),
                  "location": [round(cam[0] * math.cos(a) - cam[1] * math.sin(a), 3), round(cam[0] * math.sin(a) + cam[1] * math.cos(a), 3), cam[2]]})
viewport(os.path.join(D, "view_a"), {"blockout": spec, "render_blockout_to": os.path.join(D, "blockout.png"),
                                       "render_blockout_views": [dict(v, to=v["blockout"]) for v in views], "items": []})
print("BLOCKOUT", os.path.exists(os.path.join(D, "blockout.png")), [os.path.exists(v["blockout"]) for v in views], flush=True)

for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
json.dump(views, open(os.path.join(D, "views.json"), "w", encoding="utf-8"))
man = os.path.join(D, "manifest_b.json")
if os.path.exists(os.path.join(D, "blockout.png")):
    subprocess.run([sys.executable, "-B", os.path.join(S, "scene_stages_round_trip.py"), "--url", URL, "--blockout", os.path.join(D, "blockout.png"), "--out", D,
                    "--comfy-output", os.path.join(T, "comfy", "output"), "--views", os.path.join(D, "views.json"),
                    "--blockout-spec", os.path.join(L, "couch_and_lamp_blockout.json"), "--manifest-out", man, "--hands-on-file", BLEND])
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)

if os.path.exists(man):
    m = json.load(open(man, encoding="utf-8"))
    if m["items"]:
        m["items"][0]["hide"] = [p["name"] for p in spec["parts"]]   # the blockout leaves the view once everything is placed
        viewport(os.path.join(D, "view_b"), m)
if os.path.exists(BLEND) and time.time() - os.path.getmtime(BLEND) < 1800:
    p = subprocess.Popen([EXE, BLEND], env=clean, creationflags=0x00000200 | 0x00000008)
    print("LEFT OPEN", p.pid, flush=True)
print("RUNNER DONE", flush=True)
