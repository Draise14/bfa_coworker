"""Dreamer spike: one run of the cozy gnome room on the maintainer's PC.  Throwaway (not shipped).

    python room_runner.py <spike temp folder> <pid of the image server this run may stop> <work folder> <hands-on .blend>

Blockout picture (viewport); the unlit dream, the lit dream, the things found by word and made into
splats, the emptied room made into one splat (image server); styles and dream weights, pictures only
(image server, then stopped: only the process given and its children); everything placed, lit three
ways and photographed, the hands-on file saved (viewport) and left open.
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
THING = "a cheerful cartoon garden gnome with a tall red pointed hat, a long white beard, a green coat and brown boots"
WHAT = ("the inside of a cute, cozy hobbit-hole room shown as an open corner diorama: warm plastered walls with curved wooden beams, a wooden plank "
        "floor with a round woven rug, a stone fireplace with a wooden mantel, a small round window, a plump patched armchair, a little round wooden "
        "table with a mug on it, and standing on the rug " + THING)
SPEC = os.path.join(L, "gnome_room_blockout.json")
os.makedirs(D, exist_ok=True)
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}
spike_env = dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531"))
spec = json.load(open(SPEC, encoding="utf-8"))
TURN = math.radians(spec["turn_degrees"])
at = lambda x, y, z: [round(x * math.cos(TURN) - y * math.sin(TURN), 3), round(x * math.sin(TURN) + y * math.cos(TURN), 3), z]
DARK = [0.012, 0.014, 0.02]
RIGS = {"firelight": {"sun_energy": 0.0, "ambient": 0.05, "backdrop": DARK, "point": {"at": at(0.7, 1.15, 0.45), "energy": 900.0, "color": [1.0, 0.45, 0.14], "soft": 0.05},
                      "fill": {"towards": [0.5, -0.8, 0.5], "energy": 0.25, "color": [0.45, 0.55, 1.0]}},
        "daylight": {"sun_towards": [0.8, -0.5, 0.7], "sun_energy": 4.0, "sun_color": [1.0, 0.96, 0.9], "sun_angle_degrees": 1.0, "ambient": 0.5, "backdrop": [0.55, 0.75, 0.95]},
        "lantern": {"sun_energy": 0.0, "ambient": 0.04, "backdrop": DARK, "point": {"at": at(0.9, -0.7, 1.7), "energy": 700.0, "color": [1.0, 0.8, 0.55], "soft": 0.03}}}


def viewport(folder, manifest):
    os.makedirs(folder, exist_ok=True)
    mp = os.path.join(folder, "manifest.json")
    json.dump(manifest, open(mp, "w", encoding="utf-8"), indent=1)
    subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python",
                    os.path.join(L, "gnome_dream_to_splats_poke.py"), "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), mp], env=spike_env)


viewport(os.path.join(D, "view_a"), {"blockout": spec, "render_blockout_to": os.path.join(D, "blockout.png"), "items": []})
print("BLOCKOUT", os.path.exists(os.path.join(D, "blockout.png")), flush=True)
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
man = os.path.join(D, "manifest_stages.json")
if os.path.exists(os.path.join(D, "blockout.png")):
    subprocess.run([sys.executable, "-B", os.path.join(S, "scene_stages_round_trip.py"), "--url", URL, "--blockout", os.path.join(D, "blockout.png"), "--out", D,
                    "--comfy-output", os.path.join(T, "comfy", "output"), "--things", "gnome,armchair,table", "--what", WHAT, "--blockout-spec", SPEC,
                    "--shell", "the gnome, the armchair and the little table with its mug",
                    "--light-words", "It is night: a fire burns in the fireplace and throws warm orange light and long soft shadows across the room; "
                                     "cool blue moonlight comes in at the small window.",
                    "--manifest-out", man])
    print("STAGES", os.path.exists(man), flush=True)
    if os.path.exists(os.path.join(D, "mask_gnome.png")):
        subprocess.run([sys.executable, "-B", os.path.join(S, "style_weight_round_trip.py"), "--url", URL, "--source", os.path.join(D, "blockout.png"),
                        "--mask", os.path.join(D, "mask_gnome.png"), "--out", os.path.join(D, "styles"), "--what", WHAT, "--thing", THING])
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
if os.path.exists(man):
    m = json.load(open(man, encoding="utf-8"))
    names = [i["name"] for i in m["items"]]
    shell_parts = ["Room floor", "Wall back", "Wall left", "Fireplace", "Chimney", "Mantel", "Window", "Rug"]
    for i in m["items"]:
        if i.get("is_shell"):
            i["fit_to"] = shell_parts                             # the set sits where its blockout sits
    if m["items"]:
        m["items"][0]["hide"] = [p["name"] for p in spec["parts"]]
    cam, tgt = [3.899, -6.593, 3.0], [0.0, 0.0, 1.55]
    high, low = [2.6, -4.4, 6.2], [5.9, -4.6, 2.2]
    m["rigs"], m["splice"] = RIGS, []
    m["shots"] = [["ui_c1_unlit_no_material", names, 0, None, None], ["ui_c2_unlit_from_above_no_material", names, 0, high, tgt],
                  ["ui_c3_unlit_set_only_no_material", [n for n in names if n == "room"], 0, None, None],
                  ["ui_c4_unlit_things_only_no_material", [n for n in names if n != "room"], 0, None, None]]
    for k in RIGS:
        m["shots"] += [["ui_c5_%s" % k, names, 1, None, None], ["ui_c6_%s_from_the_right" % k, names, 1, low, tgt]]
    m["hands_on"] = {"save_to": BLEND, "ambient_scale": 0.5, "scenes": [
        {"name": "1 Unlit splats - no lights", "things": names, "rig": "daylight", "material": False, "blockout": True},
        {"name": "2 Firelight", "things": names, "rig": "firelight", "blockout": True, "behind": os.path.join(D, "dream_creative.png")},
        {"name": "3 Daylight", "things": names, "rig": "daylight", "blockout": True},
        {"name": "4 Lantern", "things": names, "rig": "lantern", "blockout": True}]}
    viewport(os.path.join(D, "view_b"), m)
if os.path.exists(BLEND) and time.time() - os.path.getmtime(BLEND) < 1800:
    p = subprocess.Popen([EXE, BLEND], env=clean, creationflags=0x00000200 | 0x00000008)
    print("LEFT OPEN", p.pid, flush=True)
print("RUNNER DONE", flush=True)
