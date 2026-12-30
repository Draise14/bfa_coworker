"""Dreamer spike: view to dream, then dream to 3D, shown in the interface.

Throwaway (not shipped).  Run in a window:

    bforartists --factory-startup --enable-event-simulate --python gnome_dream_to_splats_poke.py --
        <out_dir> - - 6 <gnome_multicam_poke.py> <manifest.json>

The manifest lists the dream and the splats made from it (``segment_and_splat_round_trip.py``):

    {"dream": "dream_0.png",
     "items": [{"name": "gnome", "ply": "...", "cut": "cut_gnome.png", "box": [x0, y0, x1, y1],
                "fit_to": ["Hat", "Head", ...], "hide": ["Hat", "Head", ...]}, ...]}

1. Builds the same blockout and dream cameras as the six-camera poke (its own ``build`` is reused).
2. Screenshot of the window: the blockout through the dream camera ("before").
3. Screenshot: the dream, shown in the same camera frame ("view to dream").
4. Imports every splat with the application's own PLY import and **registers it to the dream
   camera**: a splat arrives in the generator's own frame, with no place, size or facing.  The place
   and size come from where its cut-out sits in the dream (and the depth of the blockout it
   replaces, or a ray onto the scene when it replaces nothing).  The facing is found by turning it
   about the up axis in 5 degree steps and keeping the turn whose picture through the dream camera
   matches the cut-out best (outline overlap and colour).
5. Hides the blockout parts that were replaced, takes screenshots through the dream camera and
   from other places ("dream to 3D"), saves the .blend.
"""

import json
import math
import os
import sys
import traceback

import bpy
import numpy as np
from mathutils import Matrix, Vector

ARGS = sys.argv[sys.argv.index("--") + 1:]
OUT, MC_SCRIPT, MANIFEST = ARGS[0], ARGS[4], ARGS[5]
_text = open(MC_SCRIPT, encoding="utf-8").read()
G = {"__name__": "gnome_multicam_head"}
exec(compile(_text[:_text.index("\ndef draw(")], MC_SCRIPT, "exec"), G)      # constants, look_at, ring, build
S, SIZE, TARGET = G["S"], G["SIZE"], G["TARGET"]
R = {"errors": [], "notes": [], "items": {}, "screenshots": []}
GRID = 256


def save():
    with open(os.path.join(OUT, "dream_to_splats_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)


def pixels(path):
    """Picture as rows from the top, values as stored in the file."""
    img = bpy.data.images.load(path)
    img.colorspace_settings.name = 'Non-Color'
    w, h = img.size
    a = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(a)
    bpy.data.images.remove(img)
    return a.reshape(h, w, 4)[::-1]


def rotations():
    """Upright turns, every 5 degrees.

    A first run tried the 24 axis-to-axis turns and scored them by outline alone: the gnome came out
    upright (the files are Y-down) but in profile, and the boulder upside down.  The generator does
    not put the input view on an axis, so the turn about the up axis has to be searched finely, and
    "which way is up" is taken as known.
    """
    base = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]])    # local x -> right, z -> away, -y -> up
    out = []
    for deg in range(0, 360, 5):
        a = math.radians(deg)
        yaw = np.array([[math.cos(a), -math.sin(a), 0.0], [math.sin(a), math.cos(a), 0.0], [0.0, 0.0, 1.0]])
        out.append(yaw @ base)
    return out


def read_ply(path):
    """Fallback reader for a 3DGS .ply (binary, little endian)."""
    with open(path, "rb") as fh:
        names, n = [], 0
        while True:
            line = fh.readline().decode("ascii").strip()
            if line.startswith("element vertex"):
                n = int(line.split()[-1])
            elif line.startswith("property"):
                names.append(line.split()[-1])
            elif line == "end_header":
                break
        return np.fromfile(fh, dtype=np.dtype([(k, "<f4") for k in names]), count=n)


def import_splat(name, path):
    before = set(bpy.data.objects)
    how = "application PLY import"
    try:
        bpy.ops.wm.ply_import(filepath=path)
    except Exception:
        R["notes"].append("%s: PLY import raised %s" % (name, traceback.format_exc()[-300:]))
    new = [o for o in bpy.data.objects if o not in before]
    ob = next((o for o in new if o.type == 'POINTCLOUD'), None)
    if ob is None:
        for o in new:
            bpy.data.objects.remove(o)
        how = "own reader"
        v = read_ply(path)
        pc = bpy.data.pointclouds.new(name)
        pc.resize(len(v))
        pc.attributes["position"].data.foreach_set("vector", np.stack([v["x"], v["y"], v["z"]], 1).ravel())
        col = np.stack([v["f_dc_0"], v["f_dc_1"], v["f_dc_2"], 1.0 / (1.0 + np.exp(-v["opacity"]))], 1).astype(np.float32)
        pc.attributes.new("radiance:base", 'FLOAT_COLOR', 'POINT').data.foreach_set("color", col.ravel())
        pc.attributes.new("scale", 'FLOAT_VECTOR', 'POINT').data.foreach_set("vector", np.exp(np.stack([v["scale_0"], v["scale_1"], v["scale_2"]], 1)).ravel())
        q = np.stack([v["rot_0"], v["rot_1"], v["rot_2"], v["rot_3"]], 1)
        pc.attributes.new("rotation", 'QUATERNION', 'POINT').data.foreach_set("value", (q / np.linalg.norm(q, axis=1, keepdims=True)).ravel())
        pc.type = 'GAUSSIAN_SPLAT'
        ob = bpy.data.objects.new(name, pc)
        bpy.context.scene.collection.objects.link(ob)
    ob.name = "Dream_" + name
    ob.matrix_world = Matrix.Identity(4)
    return ob, how


def cam_numbers(cam):
    m = cam.matrix_world
    rot = np.array(m.to_3x3())
    return np.array(m.translation), rot[:, 0], rot[:, 1], -rot[:, 2], cam.data.lens / cam.data.sensor_width


def project(P, cam):
    """World points -> pixel x, pixel y (from the top), depth along the view."""
    o, right, up, fwd, k = cam
    d = P - o
    z = d @ fwd
    return (0.5 + k * (d @ right) / z) * SIZE, (0.5 - k * (d @ up) / z) * SIZE, z


def register(ob, item, dream, cam_ob, scene):
    """Place, size and turn a splat so that it sits where its cut-out sits in the dream."""
    pc = ob.data
    n = len(pc.points)
    P = np.empty(n * 3, dtype=np.float32)
    pc.attributes["position"].data.foreach_get("vector", P)
    P = P.reshape(n, 3).astype(np.float64)
    C, keep = None, np.ones(n, dtype=bool)
    try:
        c4 = np.empty(n * 4, dtype=np.float32)
        for prop in ("value", "color", "vector"):                 # the import stores it as a plain 4-float attribute
            try:
                pc.attributes["radiance:base"].data.foreach_get(prop, c4)
                break
            except Exception:
                if prop == "vector":
                    raise
        c4 = c4.reshape(n, 4)
        C = np.clip(0.5 + 0.28209 * c4[:, :3], 0.0, 1.0)
        keep = c4[:, 3] > 0.3
    except Exception:
        R["notes"].append("%s: no colour read, facing chosen by outline only" % item["name"])
    step = max(1, int(keep.sum()) // 30000)
    idx = np.nonzero(keep)[0][::step]
    P, C = P[idx], (None if C is None else C[idx])
    lo, hi = np.percentile(P, 1, axis=0), np.percentile(P, 99, axis=0)
    centre_local = (lo + hi) / 2.0
    Q = P - centre_local

    # the cut-out's mask, back in dream pixels (GRID x GRID)
    x0, y0, x1, y1 = item["box"]
    side, cx, cy = int(max(x1 - x0, y1 - y0) * 1.25), (x0 + x1) // 2, (y0 + y1) // 2
    alpha = pixels(item["cut"])[:, :, 3]
    g = (np.arange(GRID) + 0.5) * SIZE / GRID
    gx, gy = np.meshgrid(g, g)
    u = ((gx - cx) / side + 0.5) * alpha.shape[1]
    v = ((gy - cy) / side + 0.5) * alpha.shape[0]
    ok = (u >= 0) & (u < alpha.shape[1]) & (v >= 0) & (v < alpha.shape[0])
    M = np.zeros((GRID, GRID), dtype=bool)
    M[ok] = alpha[v[ok].astype(int), u[ok].astype(int)] > 0.5
    ys, xs = np.nonzero(M)
    mx0, mx1, my0, my1 = [a * SIZE / GRID for a in (xs.min(), xs.max() + 1, ys.min(), ys.max() + 1)]
    D = dream[::SIZE // GRID, ::SIZE // GRID, :3]

    cam = cam_numbers(cam_ob)
    o, right, up, fwd, k = cam
    ray = fwd + right * ((mx0 + mx1) / 2 / SIZE - 0.5) / k + up * (0.5 - (my0 + my1) / 2 / SIZE) / k
    if item.get("fit_to"):
        pts = [scene.objects[nm].matrix_world @ Vector(c) for nm in item["fit_to"] for c in scene.objects[nm].bound_box]
        mid = (np.min(np.array(pts), axis=0) + np.max(np.array(pts), axis=0)) / 2.0
        depth, depth_from = float((mid - o) @ fwd), "middle of the blockout it replaces"
    else:
        deps = bpy.context.evaluated_depsgraph_get()
        hit, loc, _n, _i, hob, _m = scene.ray_cast(deps, Vector(o), Vector(ray / np.linalg.norm(ray)))
        depth, depth_from = (float((np.array(loc) - o) @ fwd), "ray onto " + hob.name) if hit else (8.0, "nothing hit, a guess")

    # an upright frame that faces the dream camera
    back = -fwd.copy()
    back[2] = 0.0
    back /= np.linalg.norm(back)
    zup = np.array([0.0, 0.0, 1.0])
    B = np.stack([np.cross(zup, back), -back, zup], axis=1)  # columns: screen right, away from the camera, up

    best, table = None, []
    for Rk in rotations():
        W = Q @ Rk.T @ B.T
        s, centre = 1.0, o + ray * depth
        for _ in range(4):
            px, py, z = project(centre + s * W, cam)
            bx0, bx1, by0, by1 = np.percentile(px, 1), np.percentile(px, 99), np.percentile(py, 1), np.percentile(py, 99)
            s *= ((mx1 - mx0) / max(bx1 - bx0, 1e-6) * (my1 - my0) / max(by1 - by0, 1e-6)) ** 0.5
            zc = float((centre - o) @ fwd)
            centre = centre + right * (((mx0 + mx1) - (bx0 + bx1)) / 2 / SIZE / k * zc) - up * (((my0 + my1) - (by0 + by1)) / 2 / SIZE / k * zc)
        px, py, z = project(centre + s * W, cam)
        ix, iy = (px * GRID / SIZE).astype(int), (py * GRID / SIZE).astype(int)
        inside = (ix >= 0) & (ix < GRID) & (iy >= 0) & (iy < GRID) & (z > 0)
        order = np.argsort(-z[inside])                        # far first, near last: the near ones win
        ix, iy = ix[inside][order], iy[inside][order]
        cover = np.zeros((GRID, GRID), dtype=bool)
        cover[iy, ix] = True
        iou = float((cover & M).sum()) / max(float((cover | M).sum()), 1.0)
        err = 0.0
        if C is not None:
            pic = np.zeros((GRID, GRID, 3))
            pic[iy, ix] = C[inside][order]
            both = cover & M
            err = float(np.abs(pic[both] - D[both]).mean()) if both.any() else 1.0
        score = iou - err
        table.append([round(iou, 3), round(err, 3)])
        if best is None or score > best[0]:
            best = (score, Rk, s, centre, iou, err)
    score, Rk, s, centre, iou, err = best
    rot4 = Matrix((B @ Rk).tolist()).to_4x4()
    ob.matrix_world = Matrix.Translation(Vector(centre)) @ Matrix.Scale(s, 4) @ rot4 @ Matrix.Translation(Vector(-centre_local))
    scores = sorted(a - b for a, b in table)
    return {"points": n, "depth_from": depth_from, "scale": round(float(s), 4), "outline_overlap": round(iou, 3), "colour_difference": round(err, 3),
            "best_score": round(score, 3), "second_best_score": round(scores[-2], 3), "worst_score": round(scores[0], 3),
            "turn_about_up_degrees": round(math.degrees(math.atan2(Rk[1, 0], Rk[0, 0])) % 360.0, 1)}


def screenshot(name):
    win = S["win"]
    with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=4)
        bpy.ops.screen.screenshot(filepath=os.path.join(OUT, name + ".png"))
    R["screenshots"].append(name + ".png")


def through(cam):
    scene = S["win"].scene
    scene.camera = cam
    S["space"].region_3d.view_perspective = 'CAMERA'
    bpy.context.view_layer.update()
    with bpy.context.temp_override(window=S["win"], screen=S["win"].screen, area=S["area"], region=S["region"]):
        try:
            bpy.ops.view3d.view_center_camera()
        except Exception:
            pass


def tick():
    try:
        ph = S["phase"]
        scene = bpy.context.window_manager.windows[0].scene
        if ph == "wait":
            win = bpy.context.window_manager.windows[0]
            try:
                win.event_simulate(type='ESC', value='PRESS')
                win.event_simulate(type='ESC', value='RELEASE')
            except Exception:
                pass
            S["phase"] = "setup"
            return 0.8
        if ph == "setup":
            prefs = bpy.context.preferences
            prefs.use_preferences_save = False
            try:
                prefs.view.use_save_prompt = False
            except Exception:
                pass
            win = bpy.context.window_manager.windows[0]
            area = next(a for a in win.screen.areas if a.type == 'VIEW_3D')
            S.update(win=win, area=area, region=next(r for r in area.regions if r.type == 'WINDOW'), space=area.spaces.active)
            G["build"](win.scene)
            S["man"] = json.load(open(MANIFEST, encoding="utf-8"))
            S["space"].shading.type = 'MATERIAL'
            S["space"].overlay.show_overlays = True
            through(S["cams"][0])
            S["phase"] = "before"
            return 1.0
        if ph == "before":
            screenshot("ui_1_blockout")
            cam = S["cams"][0]
            img = bpy.data.images.load(S["man"]["dream"])
            cam.data.show_background_images = True
            bg = cam.data.background_images.new()
            bg.image, bg.alpha, bg.display_depth = img, 1.0, 'FRONT'
            S["bg"] = bg
            S["phase"] = "dream"
            return 1.0
        if ph == "dream":
            screenshot("ui_2_dream")
            S["cams"][0].data.show_background_images = False
            S["phase"] = "import"
            return 0.3
        if ph == "import":
            dream = pixels(S["man"]["dream"])
            cam = S["cams"][0]
            hide = []
            for item in S["man"]["items"]:
                try:
                    ob, how = import_splat(item["name"], item["ply"])
                    rec = {"import": how, "type": ob.data.type, "attributes": {a.name: a.data_type for a in ob.data.attributes}}
                    rec.update(register(ob, item, dream, cam, scene))
                    R["items"][item["name"]] = rec
                    hide += item.get("hide", [])
                    S.setdefault("made", []).append(ob)
                except Exception:
                    R["errors"].append("%s: %s" % (item["name"], traceback.format_exc()[-1500:]))
                save()
            for nm in hide:                                       # only after everything is registered: rays need the blockout
                scene.objects[nm].hide_viewport = True
            for ob in bpy.context.selected_objects:
                ob.select_set(False)
            if S.get("made"):
                S["made"][0].select_set(True)
                bpy.context.view_layer.objects.active = S["made"][0]
                S["space"].show_gizmo_object_translate = True
            bpy.context.view_layer.update()
            S["phase"] = "after"
            return 1.5
        if ph == "after":
            screenshot("ui_3_splats_dream_camera")
            S["views"] = [("ui_4_splats_turned_75", G["ring"](75.0)), ("ui_5_splats_behind", G["ring"](180.0)), ("ui_6_splats_high", G["ring"](20.0, radius=4.2, z=6.2))]
            S["phase"] = "turn"
            return 0.3
        if ph == "turn":
            if S["views"]:
                name, loc = S["views"].pop(0)
                view = scene.objects["ViewCam"]
                G["look_at"](view, loc, TARGET)
                through(view)
                S["shot"] = name
                S["phase"] = "turn_shot"
                return 1.2
            S["phase"] = "end"
            return 0.3
        if ph == "turn_shot":
            screenshot(S["shot"])
            S["phase"] = "turn"
            return 0.2
        if ph == "end":
            through(S["cams"][0])
            bpy.ops.wm.save_as_mainfile(filepath=os.path.join(OUT, "gnome_dream_to_splats.blend"))
            R["finished"] = True
            save()
            S["phase"] = "quit"
            return 0.3
        if ph == "quit":
            bpy.ops.wm.quit_blender()
            return None
    except Exception:
        R["errors"].append(traceback.format_exc()[-1800:])
        save()
        bpy.ops.wm.quit_blender()
    return None


bpy.app.timers.register(tick, first_interval=3.0)
