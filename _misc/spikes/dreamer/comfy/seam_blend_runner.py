"""Dreamer spike, seams dreamt again through cameras between the sides: one run on the maintainer's PC.  Throwaway (not shipped).

    python seam_blend_runner.py <spike temp folder> <pid of the image server this run may stop> <ring run's work folder (views/, cams.json)> <folder with the texture to mend> <texture file name> <work folder> <folder of the CC0 props> <hands-on .blend>
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

T, PID, RING, TEXDIR, TEXNAME, D, PROPS, BLEND = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6], sys.argv[7], sys.argv[8]
PROP = "chair"
L, S = os.path.join(T, "live"), os.path.join(T, "comfy_scripts")
EXE = r"C:\3D_Stuff\Bforartists 5.3.1\bforartists.exe"
URL = "http://127.0.0.1:8199"
V = os.path.join(D, "views")
os.makedirs(V, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}


def spec():
    sp = json.load(open(os.path.join(L, "gnome_room_block_gnome.json"), encoding="utf-8"))
    for p in sp["parts"]:
        if p["kind"] == "gltf":
            p["path"] = os.path.join(PROPS, p["asset"], p["asset"] + "_1k.gltf")
    return sp


def viewport(folder, m):
    os.makedirs(folder, exist_ok=True)
    json.dump(m, open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8"), indent=1)
    subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python", os.path.join(L, "gnome_dream_to_splats_poke.py"),
                    "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), os.path.join(folder, "manifest.json")],
                   env=dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531")))
    rp = os.path.join(folder, "dream_to_splats_results.json")
    return json.load(open(rp, encoding="utf-8")) if os.path.exists(rp) else {}


a0 = math.atan2(-0.85, 0.5)
pv = []
for n in range(4):                                                 # cameras half way between the ring's: they look straight at the seams
    a = a0 + math.radians(45 + 90 * n)
    pv.append({"name": "%s_d%d" % (PROP, n), "prefixes": [PROP.capitalize()], "from": [math.cos(a) * 0.94, math.sin(a) * 0.94, 0.35],
               "to": os.path.join(V, "prop_%s_d%d.png" % (PROP, n)), "uv_to": os.path.join(V, "uvp_%s_d%d.npy" % (PROP, n))})
first = viewport(os.path.join(D, "view_a"), {"blockout": spec(), "render_blockout_to": os.path.join(V, "room.png"), "prop_views": pv})
cams = first.get("prop_views", {})
json.dump(cams, open(os.path.join(D, "cams.json"), "w", encoding="utf-8"), indent=1)
print("VIEWS", {k: v.get("uv") for k, v in cams.items()}, [e[-300:] for e in first.get("errors", [])], flush=True)
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
if len(cams) == 4 and all(v.get("uv") for v in cams.values()):
    subprocess.run([sys.executable, "-B", os.path.join(S, "seam_blend_round_trip.py"), "--url", URL, "--ring", os.path.join(RING, "views"), "--ring-cams", os.path.join(RING, "cams.json"),
                    "--between", V, "--between-cams", os.path.join(D, "cams.json"), "--texture", os.path.join(TEXDIR, TEXNAME), "--out", D, "--prop", PROP])
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
if os.path.exists(os.path.join(D, "uv_seams_blended_filled.png")):
    ring = json.load(open(os.path.join(RING, "cams.json"), encoding="utf-8"))
    c0, pre = ring[PROP + "_s0"], [PROP.capitalize()]
    proj = [{"name": "before", "prefixes": pre, "uv_image": os.path.join(D, "uv_before.png")}, {"name": "blended", "prefixes": pre, "uv_image": os.path.join(D, "uv_seams_blended.png")},
            {"name": "filled", "prefixes": pre, "uv_image": os.path.join(D, "uv_seams_blended_filled.png")}]
    rigs = {"daylight": {"sun_towards": [0.3, -0.5, 0.8], "sun_energy": 3.0, "sun_color": [1.0, 0.97, 0.93], "sun_angle_degrees": 8.0, "ambient": 0.9, "backdrop": [0.55, 0.75, 0.95]}}

    def orbit(deg, up=1.0, r=2.9):
        c = c0["target"]
        a = a0 + math.radians(deg)
        return [c[0] + r * math.cos(a), c[1] + r * math.sin(a), c[2] + up], c

    shots = []
    for k in ("before", "blended", "filled"):
        for deg in (45, 135, 225, 315, 0, 180):
            shots.append(["ui_p_%s_a%03d_daylight" % (k, deg), ["%s#0" % k], 1] + list(orbit(deg)))
    scenes = [{"name": "1 Before: four sides on one sheet", "things": ["before#0"], "rig": "daylight"}, {"name": "2 Seams dreamt again", "things": ["blended#0"], "rig": "daylight"},
              {"name": "3 Seams dreamt again, the rest dreamt on the UV map", "things": ["filled#0"], "rig": "daylight"}]
    sp = spec()
    m = {"blockout": sp, "dream": os.path.join(V, "room.png"), "items": [], "projections": proj, "rigs": rigs, "shots": shots, "only": ["ui_p"],
         "hide_prefixes": [q["name"] for q in sp["parts"]] + ["Gnome", "Chair", "Table"], "hands_on": {"save_to": BLEND, "ambient_scale": 0.5, "scenes": scenes}}
    j = viewport(os.path.join(D, "view_b"), m)
    print("VIEW", len(j.get("screenshots", [])), [e[-300:] for e in j.get("errors", [])], os.path.exists(BLEND) and round(os.path.getsize(BLEND) / 1e6), flush=True)
print("RUNNER DONE", flush=True)
