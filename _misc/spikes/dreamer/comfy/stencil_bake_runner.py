"""Dreamer spike, test 2a with the texture as the carrier and six tilted cameras: one run on the maintainer's PC.  Throwaway (not shipped).

    python stencil_bake_runner.py <spike temp folder> <pid of the image server this run may stop> <work folder> <folder of the CC0 props> <hands-on .blend> [prop] [look]
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

T, PID, D, PROPS, BLEND = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5]
PROP = sys.argv[6] if len(sys.argv) > 6 else "chair"
LOOK = sys.argv[7] if len(sys.argv) > 7 else "clay"
L, S = os.path.join(T, "live"), os.path.join(T, "comfy_scripts")
EXE = r"C:\3D_Stuff\Bforartists 5.3.1\bforartists.exe"
URL = "http://127.0.0.1:8199"
os.makedirs(D, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}
SET = sys.argv[8] if len(sys.argv) > 8 else "tilted"
REFERENCE = (sys.argv[9] if len(sys.argv) > 9 else "reference") == "reference"
T45 = math.sqrt(0.5)
AZ0 = math.atan2(-0.85, 0.5)                                       # the side the room's dream camera looks from
if SET == "ring":                                                  # a level ring for the faces people look at, then one from above and one from below
    FROM = [(0.5, -0.85, 0.35), (0.85, 0.5, 0.35), (-0.85, -0.5, 0.35), (-0.5, 0.85, 0.35), (0.15, -0.25, 1.0), (0.15, -0.25, -1.0)]
    HEAD = [None, None, None, None, None, 6.0]                     # only the view from below needs its own lamp
else:                                                              # three from above, three from below, all tilted 45 degrees
    FROM = [(T45 * math.cos(AZ0 + math.radians(d)), T45 * math.sin(AZ0 + math.radians(d)), up * T45)
            for d, up in ((0, 1), (120, 1), (240, 1), (60, -1), (180, -1), (300, -1))]
    HEAD = [3.0] * 6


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
pv = [{"name": "%s_s%d" % (PROP, n), "prefixes": [PROP.capitalize()], "from": list(FROM[n]), "to": os.path.join(V, "prop_%s_s%d.png" % (PROP, n)),
       "position_to": os.path.join(V, "pos_%s_s%d.npy" % (PROP, n)),
       "uv_to": os.path.join(V, "uvp_%s_s%d.npy" % (PROP, n)), "headlight": HEAD[n]} for n in range(len(FROM))]
pv[0].update(uv_position_to=os.path.join(V, "uv_pos_%s.npy" % PROP), uv_normal_to=os.path.join(V, "uv_nrm_%s.npy" % PROP))
first = viewport(os.path.join(D, "view_a"), {"blockout": spec(), "render_blockout_to": os.path.join(V, "room.png"), "prop_views": pv})
cams = first.get("prop_views", {})
json.dump(cams, open(os.path.join(D, "cams.json"), "w", encoding="utf-8"), indent=1)
print("PROP VIEWS", {k: {q: v.get(q) for q in ("position", "uv", "uv_position_to", "uv_normal_to")} for k, v in cams.items()}, [e[-400:] for e in first.get("errors", [])], flush=True)
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
chk = subprocess.run([EXE, "-b", "--factory-startup", "--python", os.path.join(L, "occlusion_check_poke.py"), "--", os.path.join(L, "gnome_room_block_gnome.json"), PROP.capitalize(),
                      PROPS, os.path.join(D, "cams.json"), V, PROP, os.path.join(D, "occlusion_check.json")], env=dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531")),
                     capture_output=True, text=True)
print("STENCIL CHECKED", os.path.exists(os.path.join(D, "occlusion_check.json")), chk.stdout[-200:] if not os.path.exists(os.path.join(D, "occlusion_check.json")) else "", flush=True)
ready = len(cams) == len(FROM) and all(v.get("uv") for v in cams.values()) and cams[PROP + "_s0"].get("uv_position_to") and cams[PROP + "_s0"].get("uv_normal_to")
if ready:
    subprocess.run([sys.executable, "-B", os.path.join(S, "stencil_bake_round_trip.py"), "--url", URL, "--views", V, "--cams", os.path.join(D, "cams.json"), "--out", D,
                    "--prop", PROP, "--look", LOOK] + ([] if REFERENCE else ["--no-reference"]))
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
if os.path.exists(os.path.join(D, "uv_filled.png")):
    c0 = cams[PROP + "_s0"]
    pre = [PROP.capitalize()]
    proj = [{"name": "plain", "prefixes": pre}, {"name": "seen_only", "prefixes": pre, "uv_image": os.path.join(D, "uv_seen_only.png")},
            {"name": "filled", "prefixes": pre, "uv_image": os.path.join(D, "uv_filled.png")}]
    rigs = {"daylight": {"sun_towards": [0.3, -0.5, 0.8], "sun_energy": 3.0, "sun_color": [1.0, 0.97, 0.93], "sun_angle_degrees": 8.0, "ambient": 0.9, "backdrop": [0.55, 0.75, 0.95]},
            "rakelamp": {"sun_towards": [0.9, 0.1, 0.25], "sun_energy": 5.0, "sun_color": [1.0, 0.95, 0.88], "sun_angle_degrees": 1.0, "ambient": 0.25, "backdrop": [0.2, 0.22, 0.26]}}

    def orbit(deg, up=1.0, r=2.9):
        c = c0["target"]
        a = math.atan2(FROM[0][1], FROM[0][0]) + math.radians(deg)
        return [c[0] + r * math.cos(a), c[1] + r * math.sin(a), c[2] + up], c

    key = lambda nm: ["%s#0" % nm]
    shots = []
    for deg in (0, 60, 120, 180, 240, 300):
        shots.append(["ui_p_filled_a%03d_daylight" % deg, key("filled"), 1] + list(orbit(deg)))
        shots.append(["ui_p_seen_only_a%03d_daylight" % deg, key("seen_only"), 1] + list(orbit(deg)))
    for nm in ("seen_only", "filled"):
        shots.append(["ui_p_%s_top_daylight" % nm, key(nm), 1] + list(orbit(20, 3.0, 1.2)))
        shots.append(["ui_p_%s_low_daylight" % nm, key(nm), 1] + list(orbit(200, -0.35, 2.6)))
    scenes = [{"name": "1 The existing prop", "things": key("plain"), "rig": "daylight"},
              {"name": "2 What the six cameras wrote to the texture", "things": key("seen_only"), "rig": "daylight"},
              {"name": "3 The rest dreamt on the UV map", "things": key("filled"), "rig": "daylight"}]
    sp = spec()
    m = {"blockout": sp, "dream": os.path.join(V, "room.png"), "items": [], "projections": proj, "rigs": rigs, "shots": shots, "only": ["ui_p"],
         "hide_prefixes": [q["name"] for q in sp["parts"]] + ["Gnome", "Chair", "Table"], "hands_on": {"save_to": BLEND, "ambient_scale": 0.5, "scenes": scenes}}
    j = viewport(os.path.join(D, "view_b"), m)
    print("VIEW", len(j.get("screenshots", [])), j.get("projections"), [e[-400:] for e in j.get("errors", [])], os.path.exists(BLEND) and round(os.path.getsize(BLEND) / 1e6), flush=True)
print("RUNNER DONE", flush=True)
