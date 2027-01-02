"""Dreamer spike: the Qwen turn for sides that agree, then Tatami material maps on the texture, on the ring views of an earlier run: one run on the maintainer's PC.  Throwaway (not shipped).

    python qwen_turn_tatami_runner.py <spike temp folder> <pid of the image server this run may stop> <an earlier run's work folder with views/ and cams.json> <work folder> <folder of the CC0 props> <hands-on .blend> [prop] [look]
"""
import json
import math
import os
import subprocess
import sys
import time
import urllib.request

T, PID, SRC, D, PROPS, BLEND = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
PROP = sys.argv[7] if len(sys.argv) > 7 else "chair"
LOOK = sys.argv[8] if len(sys.argv) > 8 else "clay"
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
subprocess.run([sys.executable, "-B", os.path.join(S, "qwen_turn_round_trip.py"), "--url", URL, "--views", os.path.join(SRC, "views"), "--cams", os.path.join(SRC, "cams.json"),
                "--out", D, "--prop", PROP, "--look", LOOK])
TEX = next((os.path.join(D, n) for n in ("uv_qwen.png", "uv_led.png") if os.path.exists(os.path.join(D, n))), sys.argv[9])       # the texture Tatami reads: this run's, or a given one
TD = os.path.join(D, "tatami")
subprocess.run([sys.executable, "-B", os.path.join(S, "tatami_round_trip.py"), "--url", URL, "--texture", TEX, "--out", TD])
CUTS = sys.argv[10] if len(sys.argv) > 10 else ""                   # dream pictures of props: does the base colour map work as a delight on them?
if CUTS:
    import glob
    for f in sorted(glob.glob(os.path.join(CUTS, "cut_*_d000.png"))):
        subprocess.run([sys.executable, "-B", os.path.join(S, "tatami_round_trip.py"), "--url", URL, "--texture", f, "--out", os.path.join(D, "tatami_delight"), "--maps", "basecolor",
                        "--tag", "_" + os.path.basename(f)[4:-9]])
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
if os.path.exists(TEX):
    cams = json.load(open(os.path.join(SRC, "cams.json"), encoding="utf-8"))
    c0, pre = cams[PROP + "_s0"], [PROP.capitalize()]
    tm = lambda k: os.path.join(TD, "tatami_%s.png" % k)
    have = {k: os.path.exists(tm(k)) for k in ("basecolor", "roughness", "normal", "height", "ao")}
    proj = [{"name": "plain", "prefixes": pre}]
    if os.path.exists(os.path.join(D, "uv_alone.png")):
        proj.append({"name": "alone", "prefixes": pre, "uv_image": os.path.join(D, "uv_alone.png")})
    if os.path.exists(os.path.join(D, "uv_led.png")) and TEX != os.path.join(D, "uv_led.png"):
        proj.append({"name": "klein_led", "prefixes": pre, "uv_image": os.path.join(D, "uv_led.png")})
    proj.append({"name": "led", "prefixes": pre, "uv_image": TEX})
    if have["basecolor"]:
        proj.append({"name": "base", "prefixes": pre, "uv_image": tm("basecolor")})
        maps = {k: tm(k) for k in ("roughness", "normal", "ao") if have[k]}
        proj.append({"name": "maps", "prefixes": pre, "uv_image": tm("basecolor"), "pbr": maps})
        if have["height"]:
            proj.append({"name": "relief", "prefixes": pre, "uv_image": tm("basecolor"), "pbr": dict(maps, height=tm("height"), height_strength=0.02)})
    rigs = {"daylight": {"sun_towards": [0.3, -0.5, 0.8], "sun_energy": 3.0, "sun_color": [1.0, 0.97, 0.93], "sun_angle_degrees": 8.0, "ambient": 0.9, "backdrop": [0.55, 0.75, 0.95]},
            "rakelamp": {"sun_towards": [0.9, 0.1, 0.3], "sun_energy": 5.0, "sun_color": [1.0, 0.95, 0.88], "sun_angle_degrees": 1.0, "ambient": 0.25, "backdrop": [0.2, 0.22, 0.26]}}

    def orbit(deg, up=1.0, r=2.9):
        c = c0["target"]
        a = math.atan2(-0.85, 0.5) + math.radians(deg)
        return [c[0] + r * math.cos(a), c[1] + r * math.sin(a), c[2] + up], c

    shots, names = [], [p["name"] for p in proj]
    for k in ("alone", "klein_led", "led"):
        if k in names:
            for deg in (0, 60, 120, 180, 240, 300):
                shots.append(["ui_p_%s_a%03d_daylight" % (k, deg), ["%s#0" % k], 1] + list(orbit(deg)))
    for k in ("led", "base", "maps", "relief"):
        if k in names:
            for deg in (0, 130):
                shots.append(["ui_p_mat_%s_a%03d_rakelamp" % (k, deg), ["%s#0" % k], 1] + list(orbit(deg, 0.8, 2.3)))
    label = {"plain": "The existing prop", "alone": "Each side dreamt on its own", "klein_led": "Sides led by the turned pictures (klein)", "led": "Sides remade by the other model", "base": "Tatami base colour",
             "maps": "Tatami base colour, roughness, normal, ambient occlusion", "relief": "The same, with relief from the height map"}
    scenes = [{"name": "%d %s" % (i + 1, label[k]), "things": ["%s#0" % k], "rig": "rakelamp" if k in ("base", "maps", "relief") else "daylight"} for i, k in enumerate(names)]
    sp = json.load(open(os.path.join(L, "gnome_room_block_gnome.json"), encoding="utf-8"))
    for p in sp["parts"]:
        if p["kind"] == "gltf":
            p["path"] = os.path.join(PROPS, p["asset"], p["asset"] + "_1k.gltf")
    m = {"blockout": sp, "dream": os.path.join(SRC, "views", "room.png"), "items": [], "projections": proj, "rigs": rigs, "shots": shots, "only": ["ui_p"],
         "hide_prefixes": [q["name"] for q in sp["parts"]] + ["Gnome", "Chair", "Table"], "hands_on": {"save_to": BLEND, "ambient_scale": 0.5, "scenes": scenes}}
    folder = os.path.join(D, "view_b")
    os.makedirs(folder, exist_ok=True)
    json.dump(m, open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8"), indent=1)
    subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python", os.path.join(L, "gnome_dream_to_splats_poke.py"),
                    "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), os.path.join(folder, "manifest.json")],
                   env=dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531")))
    rp = os.path.join(folder, "dream_to_splats_results.json")
    j = json.load(open(rp, encoding="utf-8")) if os.path.exists(rp) else {}
    print("VIEW", len(j.get("screenshots", [])), [e[-300:] for e in j.get("errors", [])], os.path.exists(BLEND) and round(os.path.getsize(BLEND) / 1e6), flush=True)
print("RUNNER DONE", flush=True)
