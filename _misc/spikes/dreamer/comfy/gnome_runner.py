"""Dreamer spike: one run of the miniature gnome poke on the maintainer's PC.  Throwaway (not shipped).

    python plant_runner.py <spike temp folder> <pid of the image server this run may stop> <work folder> <hands-on .blend>

The blockout's picture (viewport); the front dream and its splat (image server); the splat placed
and photographed from two sides behind (viewport); those photographs repainted and made into
splats (image server, then stopped: only the process given, and its children); everything placed,
spliced and photographed, the hands-on file saved (viewport) and left open.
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
WHAT = ("a hand-painted tabletop miniature: a tiny garden gnome with a tall red pointed hat, a long white beard, a blue coat and brown boots, "
        "standing on a rough grey rock covered in thick green moss; fine brush detail, matte paint, richly detailed")
PARTS = ["Stone", "Body", "Head", "Nose", "Beard", "Hat", "Boots"]
DARK = [0.012, 0.014, 0.02]
RIGS = {"moonlight": {"sun_towards": [-0.5, 0.6, 0.6], "sun_energy": 2.5, "sun_color": [0.55, 0.7, 1.0], "sun_angle_degrees": 1.0, "ambient": 0.08,
                      "backdrop": [0.01, 0.015, 0.04], "fill": {"towards": [0.5, -0.8, 0.3], "energy": 0.25, "color": [0.5, 0.6, 1.0]}},
        "campfire": {"sun_energy": 0.0, "ambient": 0.04, "backdrop": DARK, "point": {"at": [1.2, -2.2, 0.35], "energy": 2500.0, "color": [1.0, 0.45, 0.12], "soft": 0.08}},
        "spotlight": {"sun_energy": 0.0, "ambient": 0.03, "backdrop": DARK, "point": {"at": [0.3, -0.8, 6.0], "energy": 6000.0, "color": [1.0, 1.0, 1.0], "soft": 0.03}}}
os.makedirs(D, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}
spike_env = dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531"))


def viewport(folder, manifest):
    os.makedirs(folder, exist_ok=True)
    mp = os.path.join(folder, "manifest.json")
    json.dump(manifest, open(mp, "w", encoding="utf-8"), indent=1)
    subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python",
                    os.path.join(L, "gnome_dream_to_splats_poke.py"), "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), mp], env=spike_env)


def stages(phase, man):
    subprocess.run([sys.executable, "-B", os.path.join(S, "scene_stages_round_trip.py"), "--url", URL, "--blockout", os.path.join(D, "blockout.png"), "--out", D,
                    "--comfy-output", os.path.join(T, "comfy", "output"), "--views", os.path.join(D, "views.json"), "--things", "gnome", "--whole", "--what", WHAT,
                    "--manifest-out", man, "--hands-on-file", BLEND, "--phase", phase])


def hidden(man):
    m = json.load(open(man, encoding="utf-8"))
    if m["items"]:
        m["items"][0]["hide"] = PARTS                               # the blockout leaves the view once everything is placed
    return m


cam, tgt = (3.899, -6.593, 3.0), [0.0, 0.0, 1.55]
views = []
for name, deg in (("back_right", 120.0), ("back_left", -120.0)):
    a = math.radians(deg)
    views.append({"name": name, "lens": 50.0, "target": tgt, "blockout": os.path.join(D, "blockout_%s.png" % name), "capture": os.path.join(D, "capture_%s.png" % name),
                  "location": [round(cam[0] * math.cos(a) - cam[1] * math.sin(a), 3), round(cam[0] * math.sin(a) + cam[1] * math.cos(a), 3), cam[2]]})
json.dump(views, open(os.path.join(D, "views.json"), "w", encoding="utf-8"))
viewport(os.path.join(D, "view_a"), {"render_blockout_to": os.path.join(D, "blockout.png"),
                                       "render_blockout_views": [dict(v, to=v["blockout"]) for v in views], "items": []})
print("BLOCKOUT", os.path.exists(os.path.join(D, "blockout.png")), flush=True)
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
m1, m2 = os.path.join(D, "manifest_front.json"), os.path.join(D, "manifest_final.json")
if os.path.exists(os.path.join(D, "blockout.png")):
    stages("front", m1)
if os.path.exists(m1):
    viewport(os.path.join(D, "view_b"), hidden(m1))
    print("CAPTURED", [os.path.exists(v["capture"]) for v in views], flush=True)
    if all(os.path.exists(v["capture"]) for v in views):
        stages("repaint", m2)
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
if all(os.path.exists(os.path.join(D, "unlit_%s.png" % v["name"])) for v in views):
    m = hidden(m1)
    del m["capture_views"]
    new = "gnome_recoloured"
    m["recolour"] = [{"item": "gnome", "name": new, "out": os.path.join(D, "splat_gnome_recoloured.ply"), "drop_background": True,
                      "views": [dict(v, picture=os.path.join(D, "unlit_%s.png" % v["name"])) for v in views]}]
    behind, side = [-cam[0], -cam[1], cam[2]], [cam[1], -cam[0], cam[2]]
    m["rigs"] = RIGS
    m["shots"] = [["ui_c1_front_only_from_behind_no_material", ["gnome"], 0, behind, tgt], ["ui_c2_unlit_no_material", [new], 0, None, None],
                  ["ui_c3_unlit_from_behind_no_material", [new], 0, behind, tgt], ["ui_c4_unlit_from_the_side_no_material", [new], 0, side, tgt]]
    for k in RIGS:
        m["shots"] += [["ui_c5_%s" % k, [new], 1, None, None], ["ui_c6_%s_from_the_side" % k, [new], 1, side, tgt]]
    m["hands_on"] = {"save_to": BLEND, "ambient_scale": 0.5, "scenes": [
        {"name": "1 Unlit splat - no lights", "things": [new], "rig": "spotlight", "material": False, "blockout": True},
        {"name": "2 Moonlight", "things": [new], "rig": "moonlight", "blockout": True},
        {"name": "3 Campfire", "things": [new], "rig": "campfire", "blockout": True},
        {"name": "4 Spotlight", "things": [new], "rig": "spotlight", "blockout": True}]}
    viewport(os.path.join(D, "view_c"), m)
if os.path.exists(BLEND) and time.time() - os.path.getmtime(BLEND) < 1800:
    p = subprocess.Popen([EXE, BLEND], env=clean, creationflags=0x00000200 | 0x00000008)
    print("LEFT OPEN", p.pid, flush=True)
print("RUNNER DONE", flush=True)
