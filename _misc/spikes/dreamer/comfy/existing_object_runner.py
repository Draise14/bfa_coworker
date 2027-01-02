"""Dreamer spike, tests 2a and 2b: one run on the maintainer's PC.  Throwaway (not shipped).

    python existing_object_runner.py <spike temp folder> <pid of the image server this run may stop> <work folder> <folder of the CC0 props> <reference picture or -> <hands-on .blend>
"""
import json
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
first = viewport(os.path.join(D, "view_a"), {"blockout": spec(), "render_blockout_to": os.path.join(V, "room.png"),
                                             "prop_views": [{"name": "chair", "prefixes": ["Chair"], "to": os.path.join(V, "prop_chair.png")},
                                                            {"name": "table", "prefixes": ["Table"], "to": os.path.join(V, "prop_table.png")}]})
cams = first.get("prop_views", {})
print("PROP VIEWS", json.dumps(cams), first.get("errors"), flush=True)
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
if len(cams) == 2:
    subprocess.run([sys.executable, "-B", os.path.join(S, "existing_object_round_trip.py"), "--url", URL, "--views", V, "--out", D,
                    "--comfy-output", os.path.join(T, "comfy", "output")] + (["--reference", REF] if REF != "-" else []))
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
ip = os.path.join(D, "existing_items.json")
if os.path.exists(ip):
    made = json.load(open(ip, encoding="utf-8"))
    items, textures = made["items"], made["textures"]
    for i in items:
        i["camera"] = {k: cams[i["prop"]][k] for k in ("location", "target", "lens")}
    proj = [{"name": "a_%s_w000" % p, "prefixes": [p.capitalize()], "camera": cams[p]} for p in cams]
    proj += [{"name": t["name"], "prefixes": [t["prop"].capitalize()], "image": t["image"], "camera": cams[t["prop"]]} for t in textures]
    keys = lambda name, prop: ["%s#%d" % (name, n) for n in range(len(cams[prop]["meshes"]))]
    rigs = {"daylight": {"sun_towards": [0.8, -0.5, 0.7], "sun_energy": 4.0, "sun_color": [1.0, 0.96, 0.9], "sun_angle_degrees": 1.0, "ambient": 0.5, "backdrop": [0.55, 0.75, 0.95]},
            "sidelamp": {"sun_energy": 0.0, "ambient": 0.06, "backdrop": [0.012, 0.014, 0.02], "point": {"at": [-2.2, -2.6, 1.2], "energy": 1600.0, "color": [1.0, 0.8, 0.55], "soft": 0.04}}}
    cam_a, cam_b, tgt = [2.9, -4.9, 2.5], [-2.0, -3.6, 2.0], [0.4, -0.5, 0.6]
    looks = sorted({t["look"] for t in textures})
    tex_names = lambda look, w: sum([keys("a_%s_%s_w%03d" % (p, look, w) if w else "a_%s_w000" % p, p) for p in cams], [])
    spl_names = lambda look, w: [i["name"] for i in items if i["weight"] == w and (i["look"] == look or not w)]
    shots = [["ui_p_a_w000_daylight_front", tex_names("", 0), 1, cam_a, tgt], ["ui_p_a_w000_daylight_side", tex_names("", 0), 1, cam_b, tgt],
             ["ui_p_b_w000_no_material", spl_names("", 0), 0, cam_a, tgt], ["ui_p_b_w000_sidelamp", spl_names("", 0), 1, cam_a, tgt]]
    scenes = [{"name": "01 The existing props", "things": tex_names("", 0), "rig": "daylight"},
              {"name": "02 The existing props as splats - side lamp", "things": spl_names("", 0), "rig": "sidelamp"}]
    for look in looks:
        for w in (25, 50, 75, 100):
            shots += [["ui_p_a_%s_w%03d_daylight_front" % (look, w), tex_names(look, w), 1, cam_a, tgt], ["ui_p_a_%s_w%03d_daylight_side" % (look, w), tex_names(look, w), 1, cam_b, tgt],
                      ["ui_p_b_%s_w%03d_no_material" % (look, w), spl_names(look, w), 0, cam_a, tgt], ["ui_p_b_%s_w%03d_sidelamp" % (look, w), spl_names(look, w), 1, cam_a, tgt]]
            scenes += [{"name": "%02d 2a %s on the mesh, weight %d" % (len(scenes) + 1, look, w), "things": tex_names(look, w), "rig": "daylight"},
                       {"name": "%02d 2b %s splat, weight %d - side lamp" % (len(scenes) + 2, look, w), "things": spl_names(look, w), "rig": "sidelamp"}]
    m = {"blockout": spec(), "dream": os.path.join(V, "room.png"), "items": items, "projections": proj, "splat_material": True, "rigs": rigs, "shots": shots, "only": ["ui_p"],
         "hide_prefixes": ["Gnome", "Chair", "Table"], "hands_on": {"save_to": BLEND, "ambient_scale": 0.5, "scenes": scenes}}
    j = viewport(os.path.join(D, "view_b"), m)
    print("VIEW", len(j.get("screenshots", [])), j.get("projections"), [e[-300:] for e in j.get("errors", [])], os.path.exists(BLEND) and round(os.path.getsize(BLEND) / 1e6), flush=True)
print("RUNNER DONE", flush=True)
