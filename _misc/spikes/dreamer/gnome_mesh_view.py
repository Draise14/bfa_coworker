"""Dreamer spike: look at the mesh that image-to-3D made from the dreamed gnome.

Throwaway (not shipped).  Run in a window:

    bforartists --factory-startup --enable-event-simulate --python gnome_mesh_view.py -- <mesh.glb> <out_dir> [name] [keep]

Imports the .glb and captures it from four sides as EEVEE draws it.  It gets a plain clay material
unless ``keep`` is given, which leaves the file's own materials and textures on.  Writes the vertex
and face counts, the size of the mesh and what textures it came with.
"""

import json
import math
import os
import sys
import traceback

import bpy
import gpu
import numpy as np
from mathutils import Vector

ARGS = sys.argv[sys.argv.index("--") + 1:]
GLB, OUT = ARGS[0], ARGS[1]
NAME = ARGS[2] if len(ARGS) > 2 else "gnome_mesh"
KEEP = "keep" in ARGS[3:]
os.makedirs(OUT, exist_ok=True)
SIZE = 768
S = {"phase": "wait"}
R = {"errors": []}


def save():
    with open(os.path.join(OUT, NAME + "_view.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)


def capture(cam, name):
    win, space, scene = S["win"], S["space"], S["win"].scene
    deps = bpy.context.evaluated_depsgraph_get()
    ofs = gpu.types.GPUOffScreen(SIZE, SIZE)
    old = (space.shading.type, space.overlay.show_overlays)
    space.shading.type = 'MATERIAL'
    space.overlay.show_overlays = False
    try:
        with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
            for _ in range(4):
                with ofs.bind():
                    gpu.state.active_framebuffer_get().clear(color=(0.0, 0.0, 0.0, 1.0), depth=1.0)
                ofs.draw_view3d(scene, win.view_layer, space, S["region"], cam.matrix_world.inverted(),
                                cam.calc_matrix_camera(deps, x=SIZE, y=SIZE), do_color_management=True)
            with ofs.bind():
                buf = gpu.state.active_framebuffer_get().read_color(0, 0, SIZE, SIZE, 4, 0, 'UBYTE')
    finally:
        space.shading.type, space.overlay.show_overlays = old
        ofs.free()
    arr = np.frombuffer(buf, dtype=np.uint8).reshape(SIZE, SIZE, 4)
    img = bpy.data.images.new("c", SIZE, SIZE, alpha=True)
    img.pixels.foreach_set((arr.astype(np.float32) / 255.0).ravel())
    img.filepath_raw, img.file_format = os.path.join(OUT, name + ".png"), 'PNG'
    img.save()
    bpy.data.images.remove(img)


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
            win = bpy.context.window_manager.windows[0]
            area = next(a for a in win.screen.areas if a.type == 'VIEW_3D')
            S.update(win=win, area=area, region=next(r for r in area.regions if r.type == 'WINDOW'), space=area.spaces.active)
            scene = win.scene
            for ob in list(scene.objects):
                if ob.type == 'MESH':
                    bpy.data.objects.remove(ob)
            scene.view_settings.view_transform = 'Standard'
            with bpy.context.temp_override(window=win, screen=win.screen, area=area, region=S["region"]):
                bpy.ops.import_scene.gltf(filepath=GLB)
            meshes = [o for o in scene.objects if o.type == 'MESH']
            clay = bpy.data.materials.new("Clay")
            clay.use_nodes = True
            bsdf = next(n for n in clay.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
            bsdf.inputs["Base Color"].default_value = (0.55, 0.5, 0.45, 1)
            bsdf.inputs["Roughness"].default_value = 0.75
            lo, hi = Vector((1e9,) * 3), Vector((-1e9,) * 3)
            R["textures"] = sorted({"%s %dx%d" % (n.image.name, n.image.size[0], n.image.size[1]) for o in meshes for m in o.data.materials if m and m.use_nodes
                                    for n in m.node_tree.nodes if n.type == 'TEX_IMAGE' and n.image})
            for o in meshes:
                if not KEEP:
                    o.data.materials.clear()
                    o.data.materials.append(clay)
                for c in o.bound_box:
                    w = o.matrix_world @ Vector(c)
                    lo, hi = Vector(map(min, lo, w)), Vector(map(max, hi, w))
            R.update(objects=len(meshes), vertices=sum(len(o.data.vertices) for o in meshes), faces=sum(len(o.data.polygons) for o in meshes),
                     size=[round(v, 3) for v in (hi - lo)], has_uv=any(len(o.data.uv_layers) for o in meshes))
            S["centre"], S["radius"] = (lo + hi) * 0.5, max((hi - lo)) * 1.9
            cam = scene.camera
            cam.data.lens = 50
            S["cam"] = cam
            S["phase"] = "shots"
            return 0.6
        if ph == "shots":
            cam, c, r = S["cam"], S["centre"], S["radius"]
            for name, deg in (("front", -90), ("three_quarter", -45), ("side", 0), ("back", 90)):
                a = math.radians(deg)
                loc = c + Vector((math.cos(a) * r, math.sin(a) * r, r * 0.35))
                cam.location = loc
                cam.rotation_euler = (c - loc).to_track_quat('-Z', 'Y').to_euler()
                bpy.context.view_layer.update()
                capture(cam, NAME + "_" + name)
            R["finished"] = True
            save()
            S["phase"] = "quit"
            return 0.3
        if ph == "quit":
            bpy.ops.wm.quit_blender()
            return None
    except Exception:
        R["errors"].append(traceback.format_exc()[-1500:])
        save()
        bpy.ops.wm.quit_blender()
    return None


bpy.app.timers.register(tick, first_interval=3.0)
