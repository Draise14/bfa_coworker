"""Dreamer spike, test 2c: the hands-on files, built from splats already made.  Throwaway (not shipped).

    python stylised_hands_on_runner.py <spike temp folder> <folder with view_no_shadows.png> <first run's work folder> <second run's work folder> <folder of the CC0 props> <hands-on folder>
"""
import json
import os
import subprocess
import sys

T, SRC, W1, W2, PROPS, OUT = sys.argv[1:7]
L = os.path.join(T, "live")
EXE = r"C:\3D_Stuff\Bforartists 5.3.1\bforartists.exe"
clean = {k: v for k, v in os.environ.items() if not k.upper().startswith(("BLENDER_", "OCIO", "PYTHON", "BFA"))}
os.makedirs(OUT, exist_ok=True)
items = []
for w in (W1, W2):
    for i in json.load(open(os.path.join(w, "stylised_items.json"), encoding="utf-8")):
        i["version"] = i.get("version") or ("d%03d" % i["delight"] if i["delight"] in (0, 50) else "o100")
        if i["name"] not in [k["name"] for k in items]:
            items.append(i)
rigs = {"daylight": {"sun_towards": [0.8, -0.5, 0.7], "sun_energy": 4.0, "sun_color": [1.0, 0.96, 0.9], "sun_angle_degrees": 1.0, "ambient": 0.5, "backdrop": [0.55, 0.75, 0.95]},
        "sidelamp": {"sun_energy": 0.0, "ambient": 0.06, "backdrop": [0.012, 0.014, 0.02], "point": {"at": [-2.2, -2.6, 1.2], "energy": 1600.0, "color": [1.0, 0.8, 0.55], "soft": 0.04}}}
cam, tgt = [2.9, -4.9, 2.5], [0.1, -0.1, 0.8]
LABEL = {"d000": "as painted", "d050": "first delight 50", "o100": "first delight 100", "r050": "refined delight 50", "r100": "refined delight 100", "sp000": "as painted, spatter kept"}
FILES = {"dreamer_test_2c_claymation.blend": [("clay", "Claymation", ["r050", "r100", "o100"])],
         "dreamer_test_2c_ink_wash_and_fauve.blend": [("inkwash", "Ink wash", ["d000", "o100", "r100"]), ("fauve", "Fauve", ["d000", "o100", "r100"])],
         "dreamer_test_2c_splash_from_reference.blend": [("splash", "Splash", ["d000", "r050", "r100", "o100", "sp000"])]}
for blend, looks in FILES.items():
    use = [i for i in items if any(i["look"] == k and i["version"] in ["d000"] + v for k, _n, v in looks)]
    if not use:
        continue
    names = lambda k, v: [i["name"] for i in use if i["look"] == k and i["version"] == v]
    scenes, n = [], 1
    for k, title, versions in looks:
        scenes.append({"name": "%d %s as painted - no lights" % (n, title), "things": names(k, "d000"), "rig": "daylight", "material": False, "blockout": True})
        n += 1
        scenes.append({"name": "%d %s as painted - daylight" % (n, title), "things": names(k, "d000"), "rig": "daylight", "blockout": True})
        n += 1
        for v in versions:
            if names(k, v):
                scenes.append({"name": "%d %s %s - side lamp" % (n, title, LABEL[v]), "things": names(k, v), "rig": "sidelamp", "blockout": True})
                n += 1
    spec = json.load(open(os.path.join(L, "gnome_room_block_gnome.json"), encoding="utf-8"))
    for p in spec["parts"]:
        if p["kind"] == "gltf":
            p["path"] = os.path.join(PROPS, p["asset"], p["asset"] + "_1k.gltf")
    m = {"blockout": spec, "dream": os.path.join(SRC, "view_no_shadows.png"), "items": use, "splat_material": True, "rigs": rigs, "only": ["ui_p"],
         "shots": [["ui_p_check", [use[0]["name"]], 1, cam, tgt]], "hide_prefixes": ["Gnome", "Chair", "Table"],
         "hands_on": {"save_to": os.path.join(OUT, blend), "ambient_scale": 0.5, "scenes": scenes}}
    folder = os.path.join(W2, "hands_on_" + blend[:-6])
    os.makedirs(folder, exist_ok=True)
    json.dump(m, open(os.path.join(folder, "manifest.json"), "w", encoding="utf-8"), indent=1)
    subprocess.run([EXE, "--factory-startup", "--enable-event-simulate", "--window-geometry", "80", "80", "1280", "800", "--python", os.path.join(L, "gnome_dream_to_splats_poke.py"),
                    "--", folder, "-", "-", "6", os.path.join(L, "gnome_multicam_poke.py"), os.path.join(folder, "manifest.json")],
                   env=dict(clean, BLENDER_USER_RESOURCES=os.path.join(T, "profile_531")))
    rp = os.path.join(folder, "dream_to_splats_results.json")
    j = json.load(open(rp, encoding="utf-8")) if os.path.exists(rp) else {}
    p = os.path.join(OUT, blend)
    print("FILE", blend, os.path.exists(p) and round(os.path.getsize(p) / 1e6), j.get("hands_on_scenes"), [e[-200:] for e in j.get("errors", [])], flush=True)
print("HANDS ON DONE", flush=True)
