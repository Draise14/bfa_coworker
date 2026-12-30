"""Dreamer spike: per-object prompts and a view style, held while an object moves and while the camera moves.

Throwaway (not shipped).  This half runs in a window and only makes the inputs:

    bforartists --factory-startup --enable-event-simulate --python object_prompt_poke.py -- <out_dir> [grey] [motion]

With ``grey`` every object gets the same grey clay material, so nothing in the colour capture
tells them apart and only the object-ID picture can.  With ``motion`` the two moves are shot in
24 finer steps and every frame also gets its depth buffer (``.npy``), its view-projection matrix
and the monkey's world matrix, so a later script can carry a picture from one frame to the next.

Three plainly coloured objects on a floor, each carrying its own prompt in a custom property
(``dreamer_prompt``), plus a style prompt on the scene.  It captures the view as EEVEE draws it for
two short moves (A: the monkey head slides and turns, B: the camera orbits) and, for each frame, a
flat object-ID picture for later masking.  ``comfy/object_prompt_round_trip.py`` then dreams them.
"""

import json
import math
import os
import sys

import bmesh
import bpy
import gpu
import numpy as np
from mathutils import Euler

_ARGS = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = _ARGS[0] if _ARGS else os.path.join(os.path.expanduser("~"), "dreamer_objects")
GREY = "grey" in _ARGS[1:]
MOTION = "motion" in _ARGS[1:]
os.makedirs(OUT, exist_ok=True)
W, FRAMES = 768, (24 if MOTION else 8)
PER_FRAME = {}
S = {"phase": "wait", "ofs": None}

OBJECTS = [   # name, colour word used to point at it, viewport colour, prompt the artist put on the object
    ("Monkey", "red", (0.8, 0.04, 0.04, 1), "fluffy pink fur, soft plush toy"),
    ("Ball", "blue", (0.03, 0.12, 0.8, 1), "polished chrome metal, mirror reflections"),
    ("Block", "green", (0.03, 0.55, 0.08, 1), "glossy translucent plastic"),
]


def build(scene):
    for ob in list(scene.objects):
        if ob.type == 'MESH':
            bpy.data.objects.remove(ob)

    def add(name, make, loc, rgba, prompt=None, scale=1.0):
        bm = bmesh.new()
        make(bm)
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        bm.free()
        me.polygons.foreach_set("use_smooth", [name != "Block"] * len(me.polygons))
        ob = bpy.data.objects.new(name, me)
        ob.location, ob.scale = loc, (scale,) * 3
        m = bpy.data.materials.new(name)
        m.use_nodes = True
        bsdf = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
        bsdf.inputs["Base Color"].default_value = (0.5, 0.5, 0.5, 1) if GREY else rgba
        bsdf.inputs["Roughness"].default_value = 0.6
        me.materials.append(m)
        ob.color = rgba                       # the object-ID picture uses this, whatever the material is
        if prompt:
            ob["dreamer_prompt"] = prompt
        scene.collection.objects.link(ob)
        return ob

    add("Floor", lambda bm: bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=9.0), (0, 0, 0), (0.45, 0.45, 0.45, 1))
    add("Monkey", lambda bm: (bmesh.ops.create_monkey(bm), bmesh.ops.subdivide_edges(bm, edges=bm.edges, cuts=1, use_grid_fill=True, smooth=1.0)),
        (-2.2, 0.0, 1.0), OBJECTS[0][2], OBJECTS[0][3], 1.1)
    add("Ball", lambda bm: bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=1.0), (0.6, 1.6, 1.0), OBJECTS[1][2], OBJECTS[1][3])
    add("Block", lambda bm: bmesh.ops.create_cube(bm, size=1.7), (2.6, -0.8, 0.85), OBJECTS[2][2], OBJECTS[2][3])
    scene["dreamer_style"] = "studio product photograph, soft light"
    scene.view_settings.view_transform = 'Standard'


def set_view(angle_deg):
    rv3d = S["space"].region_3d
    rv3d.view_perspective = 'PERSP'
    rv3d.view_location = (0.3, 0.2, 0.9)
    rv3d.view_distance = 11.5
    rv3d.view_rotation = Euler((math.radians(66), 0.0, math.radians(angle_deg))).to_quaternion()
    rv3d.update()


def grab(shading_setup):
    space, win = S["space"], S["win"]
    sh = space.shading
    old = (sh.type, sh.light, sh.color_type, sh.background_type, tuple(sh.background_color), space.overlay.show_overlays)
    try:
        shading_setup(sh)
        space.overlay.show_overlays = False
        ofs = S["ofs"]
        with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
            rv3d = space.region_3d
            with ofs.bind():
                gpu.state.active_framebuffer_get().clear(color=(0.0, 0.0, 0.0, 1.0), depth=1.0)
            ofs.draw_view3d(win.scene, win.view_layer, space, S["region"], rv3d.view_matrix, rv3d.window_matrix, do_color_management=True)
            with ofs.bind():
                buf = gpu.state.active_framebuffer_get().read_color(0, 0, S["w"], S["h"], 4, 0, 'UBYTE')
    finally:
        sh.type = old[0]
        sh.light, sh.color_type, sh.background_type, sh.background_color = old[1], old[2], old[3], old[4]
        space.overlay.show_overlays = old[5]
    return np.frombuffer(buf, dtype=np.uint8).reshape(S["h"], S["w"], 4).copy()


def grab_depth():
    """Depth buffer (rows bottom first) and view-projection matrix.  Drawn with overlays on: with
    them off the depth read back empty in earlier pokes (cause unknown)."""
    space, win = S["space"], S["win"]
    old = (space.shading.type, space.overlay.show_overlays)
    try:
        space.shading.type = 'MATERIAL'
        space.overlay.show_overlays = True
        ofs = S["ofs"]
        with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
            rv3d = space.region_3d
            vp = np.array(rv3d.window_matrix, dtype=np.float64) @ np.array(rv3d.view_matrix, dtype=np.float64)
            with ofs.bind():
                gpu.state.active_framebuffer_get().clear(color=(0.0, 0.0, 0.0, 1.0), depth=1.0)
            ofs.draw_view3d(win.scene, win.view_layer, space, S["region"], rv3d.view_matrix, rv3d.window_matrix, do_color_management=True)
            with ofs.bind():
                dep = gpu.state.active_framebuffer_get().read_depth(0, 0, S["w"], S["h"])
                depth = np.frombuffer(dep, dtype=np.float32).reshape(S["h"], S["w"]).copy()
    finally:
        space.shading.type, space.overlay.show_overlays = old
    return depth, vp


def as_material(sh):
    sh.type = 'MATERIAL'


def as_ids(sh):
    sh.type = 'SOLID'
    sh.light, sh.color_type, sh.background_type = 'FLAT', 'OBJECT', 'VIEWPORT'
    sh.background_color = (0.0, 0.0, 0.0)


def save_png(rgba_bottom_up, path):
    img = bpy.data.images.new("dreamer_tmp", S["w"], S["h"], alpha=True)
    img.pixels.foreach_set((rgba_bottom_up.astype(np.float32) / 255.0).ravel())
    img.filepath_raw, img.file_format = path, 'PNG'
    img.save()
    bpy.data.images.remove(img)


def shoot(tag):
    save_png(grab(as_material), os.path.join(OUT, "%s_colour.png" % tag))
    save_png(grab(as_ids), os.path.join(OUT, "%s_ids.png" % tag))
    if MOTION:
        depth, vp = grab_depth()
        np.save(os.path.join(OUT, "%s_depth.npy" % tag), depth.astype(np.float32))
        PER_FRAME[tag] = {"vp": vp.tolist(), "monkey": [list(r) for r in S["win"].scene.objects["Monkey"].matrix_world],
                          "depth_min_max": [float(depth.min()), float(depth.max())]}


def tick():
    try:
        ph = S["phase"]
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
            region = next(r for r in area.regions if r.type == 'WINDOW')
            S.update(win=win, area=area, region=region, space=area.spaces.active)
            S["w"], S["h"] = W, int(round(W * region.height / region.width / 16.0)) * 16
            S["ofs"] = gpu.types.GPUOffScreen(S["w"], S["h"])
            build(win.scene)
            set_view(35)
            S["phase"] = "shoot"
            return 0.6
        if ph == "shoot":
            scene = S["win"].scene
            monkey = scene.objects["Monkey"]
            for _ in range(3):
                grab(as_material)
            for i in range(FRAMES):                       # move A: the object moves, camera still
                t = i / (FRAMES - 1)
                monkey.location = (-2.2 + 1.6 * t, -1.6 * t, 1.0)
                monkey.rotation_euler = (0.0, 0.0, math.radians(70 * t))
                bpy.context.view_layer.update()
                shoot("A_%02d" % i)
            for i in range(FRAMES):                       # move B: the camera moves, objects still
                set_view(35 + 50 * i / (FRAMES - 1))
                shoot("B_%02d" % i)
            meta = {"per_frame": PER_FRAME, "backend": gpu.platform.backend_type_get(), "grey_materials": GREY, "size": [S["w"], S["h"]], "frames": FRAMES, "style": scene["dreamer_style"],
                    "objects": [{"name": n, "colour": c, "rgba": list(rgba), "prompt": scene.objects[n]["dreamer_prompt"]} for n, c, rgba, _p in OBJECTS]}
            with open(os.path.join(OUT, "scene.json"), "w", encoding="utf-8") as fh:
                json.dump(meta, fh, indent=1)
            S["phase"] = "quit"
            return 0.3
        if ph == "quit":
            S["ofs"].free()
            bpy.ops.wm.quit_blender()
            return None
    except Exception:
        import traceback
        with open(os.path.join(OUT, "error.txt"), "w") as fh:
            fh.write(traceback.format_exc())
        bpy.ops.wm.quit_blender()
    return None


bpy.app.timers.register(tick, first_interval=3.0)
