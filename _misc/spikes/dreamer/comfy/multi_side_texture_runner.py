"""Dreamer spike, test 2a from all sides: one run on the maintainer's PC.  Throwaway (not shipped).

    python multi_side_texture_runner.py <spike temp folder> <pid of the image server this run may stop> <work folder> <folder of the CC0 props> <reference picture or -> <hands-on .blend>
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

T, PID, D, PROPS, REF, BLEND = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
L, S = os.path.join(T, "live"), os.path.join(T, "comfy_scripts")
EXE = r"C:\3D_Stuff\Bforartists 5.3.1\bforartists.exe"
URL = "http://127.0.0.1:8199"
os.makedirs(D, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}
FROM = [(0.5, -0.85, 0.35), (0.85, 0.5, 0.35), (-0.5, 0.85, 0.35), (-0.85, -0.5, 0.35)]      # the dream's side, then a quarter turn each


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


V = os.path.join(D, "views")
os.makedirs(V, exist_ok=True)
pv = [{"name": "%s_s%d" % (p, n), "prefixes": [p.capitalize()], "from": list(FROM[n]), "to": os.path.join(V, "prop_%s_s%d.png" % (p, n))} for p in ("chair", "table") for n in range(4)]
first = viewport(os.path.join(D, "view_a"), {"blockout": spec(), "render_blockout_to": os.path.join(V, "room.png"), "prop_views": pv})
cams = first.get("prop_views", {})
print("PROP VIEWS", len(cams), first.get("errors"), flush=True)
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
if len(cams) == 8:
    subprocess.run([sys.executable, "-B", os.path.join(S, "multi_side_texture_round_trip.py"), "--url", URL, "--views", V, "--out", D] + (["--reference", REF] if REF != "-" else []))
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
tp = os.path.join(D, "multi_side_textures.json")
if os.path.exists(tp):
    tex = json.load(open(tp, encoding="utf-8"))
    props, looks = ("chair", "table"), sorted({t["look"] for t in tex})
    n_mesh = {p: len(cams[p + "_s0"]["meshes"]) for p in props}
    keys = lambda name, p: ["%s#%d" % (name, n) for n in range(n_mesh[p])]
    proj = [{"name": "plain_%s" % p, "prefixes": [p.capitalize()]} for p in props]
    for p in props:
        for k in looks:
            mine = sorted([t for t in tex if t["prop"] == p and t["look"] == k], key=lambda t: t["side"])
            proj.append({"name": "front_%s_%s" % (p, k), "prefixes": [p.capitalize()], "image": mine[0]["image"], "camera": cams[p + "_s0"]})
            proj.append({"name": "all_%s_%s" % (p, k), "prefixes": [p.capitalize()], "bake_to": os.path.join(D, "baked_%s_%s_%%d.png" % (p, k)),
                         "sides": [{"image": t["image"], "camera": cams["%s_s%d" % (p, t["side"])]} for t in mine]})
    rigs = {"daylight": {"sun_towards": [0.3, -0.5, 0.8], "sun_energy": 3.0, "sun_color": [1.0, 0.97, 0.93], "sun_angle_degrees": 8.0, "ambient": 0.9, "backdrop": [0.55, 0.75, 0.95]}}
    rad = {"chair": 2.9, "table": 2.5}

    def orbit(p, deg):
        c = cams[p + "_s0"]["target"]
        a = math.atan2(FROM[0][1], FROM[0][0]) + math.radians(deg)
        return [c[0] + rad[p] * math.cos(a), c[1] + rad[p] * math.sin(a), c[2] + 1.0], c

    shots, scenes = [], []
    for p in props:
        for deg in (0, 120, 240):
            shots.append(["ui_p_plain_%s_a%03d_daylight" % (p, deg), keys("plain_%s" % p, p), 1] + list(orbit(p, deg)))
        for k in looks:
            for deg in (0, 60, 120, 180, 240, 300):
                shots.append(["ui_p_all_%s_%s_a%03d_daylight" % (p, k, deg), keys("all_%s_%s" % (p, k), p), 1] + list(orbit(p, deg)))
            for deg in (120, 180, 240):
                shots.append(["ui_p_front_%s_%s_a%03d_daylight" % (p, k, deg), keys("front_%s_%s" % (p, k), p), 1] + list(orbit(p, deg)))
                shots.append(["ui_p_baked_%s_%s_a%03d_daylight" % (p, k, deg), keys("all_%s_%s_baked" % (p, k), p), 1] + list(orbit(p, deg)))
    for k in looks:
        scenes += [{"name": "%02d %s thrown from four sides" % (len(scenes) + 1, k), "things": sum([keys("all_%s_%s" % (p, k), p) for p in props], []), "rig": "daylight"},
                   {"name": "%02d %s baked into one texture" % (len(scenes) + 2, k), "things": sum([keys("all_%s_%s_baked" % (p, k), p) for p in props], []), "rig": "daylight"},
                   {"name": "%02d %s thrown from the front only" % (len(scenes) + 3, k), "things": sum([keys("front_%s_%s" % (p, k), p) for p in props], []), "rig": "daylight"}]
    scenes.append({"name": "%02d The existing props" % (len(scenes) + 1), "things": sum([keys("plain_%s" % p, p) for p in props], []), "rig": "daylight"})
    sp = spec()
    m = {"blockout": sp, "dream": os.path.join(V, "room.png"), "items": [], "projections": proj, "rigs": rigs, "shots": shots, "only": ["ui_p"],
         "hide_prefixes": [q["name"] for q in sp["parts"]] + ["Gnome", "Chair", "Table"], "hands_on": {"save_to": BLEND, "ambient_scale": 0.5, "scenes": scenes}}
    j = viewport(os.path.join(D, "view_b"), m)
    print("VIEW", len(j.get("screenshots", [])), j.get("baked"), [e[-400:] for e in j.get("errors", [])], os.path.exists(BLEND) and round(os.path.getsize(BLEND) / 1e6), flush=True)
print("RUNNER DONE", flush=True)
