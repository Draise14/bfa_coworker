"""Dreamer spike: the stills path shown where it belongs, in the viewport under Blender's gizmos.

Throwaway (not shipped).  Needs a running ComfyUI with FLUX.2 klein 4B.  In a window:

    bforartists --factory-startup --enable-event-simulate --python paused_viewport_spike.py -- <out_dir> <comfy url> <folder with comfy_client.py>

The "paused" state of Dreamer: the view is at rest, so the add-on captures it as EEVEE draws it,
sends it with the per-object prompts and the view style to ComfyUI, and the custom render engine
draws the answer in the Rendered view.  Blender puts selection outline, gizmo and grid on top.
Takes a window screenshot per shot: the plain viewport first, then dreamed versions, with the
monkey moved and the camera turned in between.
"""

import json
import math
import os
import sys
import time
import traceback

import bmesh
import bpy
import gpu
import numpy as np
from gpu_extras.presets import draw_texture_2d
from mathutils import Euler

ARGS = sys.argv[sys.argv.index("--") + 1:]
OUT, URL, COMFY_DIR = ARGS[0], ARGS[1], ARGS[2]
os.makedirs(OUT, exist_ok=True)
sys.path.insert(0, COMFY_DIR)
from comfy_client import ComfyClient  # noqa: E402
import round_trip_real  # noqa: E402

W = 768
S = {"phase": "wait", "tex": None, "ofs": None, "shot": 0}
R = {"shots": [], "errors": []}

OBJECTS = [("Monkey", "red", (0.8, 0.04, 0.04, 1), "fluffy pink fur, soft plush toy"),
           ("Ball", "blue", (0.03, 0.12, 0.8, 1), "polished chrome metal, mirror reflections"),
           ("Block", "green", (0.03, 0.55, 0.08, 1), "glossy translucent plastic")]
STYLES = {"photo": "A studio product photograph, soft light, shallow depth of field.",
          "watercolor": "A light watercolor painting on textured paper, soft washes and bleeding edges.",
          "oil": "A thick impasto oil painting, visible brush strokes, rich colour.",
          "pencil": "A loose graphite pencil sketch on cream paper, visible hatching."}
# name, style (None = just show the viewport), monkey position 0..1, view angle
SHOTS = [("1_viewport", None, 0.0, 35), ("2_photo", "photo", 0.0, 35), ("3_photo_monkey_moved", "photo", 1.0, 35),
         ("4_watercolor", "watercolor", 1.0, 35), ("5_oil_camera_turned", "oil", 1.0, 62), ("6_pencil_camera_turned", "pencil", 1.0, 62)]


class DREAMER_PAUSED_engine(bpy.types.RenderEngine):
    bl_idname = "DREAMER_PAUSED"
    bl_label = "Dreamer"
    bl_use_preview = False
    bl_use_eevee_viewport = True

    def view_update(self, context, depsgraph):
        pass

    def view_draw(self, context, depsgraph):
        if S["tex"] is None:
            return
        gpu.state.blend_set('ALPHA_PREMULT')
        self.bind_display_space_shader(depsgraph.scene)
        draw_texture_2d(S["tex"], (0, 0), context.region.width, context.region.height)
        self.unbind_display_space_shader()
        gpu.state.blend_set('NONE')


def override():
    return bpy.context.temp_override(window=S["win"], screen=S["win"].screen, area=S["area"], region=S["region"])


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
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Roughness"].default_value = 0.6
        me.materials.append(m)
        if prompt:
            ob["dreamer_prompt"] = prompt
        scene.collection.objects.link(ob)
        return ob

    add("Floor", lambda bm: bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=9.0), (0, 0, 0), (0.45, 0.45, 0.45, 1))
    monkey = add("Monkey", lambda bm: (bmesh.ops.create_monkey(bm), bmesh.ops.subdivide_edges(bm, edges=bm.edges, cuts=1, use_grid_fill=True, smooth=1.0)),
                 (-2.2, 0.0, 1.0), OBJECTS[0][2], OBJECTS[0][3], 1.1)
    add("Ball", lambda bm: bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=1.0), (0.6, 1.6, 1.0), OBJECTS[1][2], OBJECTS[1][3])
    add("Block", lambda bm: bmesh.ops.create_cube(bm, size=1.7), (2.6, -0.8, 0.85), OBJECTS[2][2], OBJECTS[2][3])
    scene.view_settings.view_transform = 'Standard'
    for ob in scene.objects:
        ob.select_set(False)
    monkey.select_set(True)
    bpy.context.view_layer.objects.active = monkey


def set_view(angle_deg):
    rv3d = S["space"].region_3d
    rv3d.view_perspective = 'PERSP'
    rv3d.view_location = (0.3, 0.2, 0.9)
    rv3d.view_distance = 11.5
    rv3d.view_rotation = Euler((math.radians(66), 0.0, math.radians(angle_deg))).to_quaternion()
    rv3d.update()


def capture_png():
    """The view as EEVEE draws it, without overlays, as PNG bytes."""
    space, win = S["space"], S["win"]
    space.shading.type = 'MATERIAL'
    space.overlay.show_overlays = False
    try:
        with override():
            rv3d = space.region_3d
            with S["ofs"].bind():
                gpu.state.active_framebuffer_get().clear(color=(0.0, 0.0, 0.0, 1.0), depth=1.0)
            S["ofs"].draw_view3d(win.scene, win.view_layer, space, S["region"], rv3d.view_matrix, rv3d.window_matrix, do_color_management=True)
            with S["ofs"].bind():
                buf = gpu.state.active_framebuffer_get().read_color(0, 0, S["w"], S["h"], 4, 0, 'UBYTE')
    finally:
        space.overlay.show_overlays = True
        space.shading.type = 'RENDERED'
    arr = np.frombuffer(buf, dtype=np.uint8).reshape(S["h"], S["w"], 4)
    img = bpy.data.images.new("dreamer_capture", S["w"], S["h"], alpha=True)
    img.pixels.foreach_set((arr.astype(np.float32) / 255.0).ravel())
    path = os.path.join(OUT, "_capture.png")
    img.filepath_raw, img.file_format = path, 'PNG'
    img.save()
    bpy.data.images.remove(img)
    with open(path, "rb") as fh:
        return fh.read()


def prompt_for(style):
    parts = ["Redraw this picture as: " + STYLES[style]]
    for ob in S["win"].scene.objects:
        if "dreamer_prompt" in ob:
            colour = next(c for n, c, _r, _p in OBJECTS if n == ob.name)
            parts.append("The %s object is made of %s." % (colour, ob["dreamer_prompt"]))
    parts.append("Do not keep the flat red, blue and green colours.")
    parts.append("The grey ground stays a plain floor. Keep every object's position, size and shape exactly.")
    return " ".join(parts)


def dream(style):
    t0 = time.perf_counter()
    src = capture_png()
    t1 = time.perf_counter()
    round_trip_real.KLEIN_PROMPT = prompt_for(style)
    wf = round_trip_real.build_klein("flux-2-klein-4b-fp8.safetensors", 4, 7, "dreamer_view.png", S["w"], S["h"])
    data, _t = round_trip_real.timed_job(S["client"], wf, {"dreamer_view.png": src})
    t2 = time.perf_counter()
    path = os.path.join(OUT, "_dream.png")
    with open(path, "wb") as fh:
        fh.write(data)
    old = bpy.data.images.get("dreamer_result")
    if old:
        bpy.data.images.remove(old)
    img = bpy.data.images.load(path)
    img.name = "dreamer_result"
    S["tex"] = gpu.texture.from_image(img)
    return {"capture_ms": round((t1 - t0) * 1000, 1), "comfyui_ms": round((t2 - t1) * 1000, 1), "to_viewport_ms": round((time.perf_counter() - t2) * 1000, 1)}


def screenshot(name):
    S["area"].tag_redraw()
    with override():
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=2)
        png = os.path.join(OUT, name + ".png")
        bpy.ops.screen.screenshot(filepath=png)
    img = bpy.data.images.load(png)
    img.filepath_raw, img.file_format = os.path.join(OUT, name + ".jpg"), 'JPEG'
    img.save()
    bpy.data.images.remove(img)
    os.remove(png)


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
            S["client"] = ComfyClient(URL, timeout=300.0)
            bpy.utils.register_class(DREAMER_PAUSED_engine)
            build(win.scene)
            set_view(35)
            S["space"].show_gizmo = True
            try:
                with override():
                    bpy.ops.wm.tool_set_by_id(name="builtin.move")
            except Exception:
                pass
            S["phase"] = "shots"
            return 0.6
        if ph == "shots":
            name, style, t, angle = SHOTS[S["shot"]]
            scene = S["win"].scene
            monkey = scene.objects["Monkey"]
            monkey.location = (-2.2 + 1.6 * t, -1.6 * t, 1.0)
            monkey.rotation_euler = (0.0, 0.0, math.radians(70 * t))
            bpy.context.view_layer.update()
            set_view(angle)
            rec = {"shot": name}
            if style is None:
                scene.render.engine = 'BLENDER_EEVEE'
                S["space"].shading.type = 'MATERIAL'
            else:
                scene.render.engine = "DREAMER_PAUSED"
                S["space"].shading.type = 'RENDERED'
                rec.update(dream(style))
                rec["prompt"] = round_trip_real.KLEIN_PROMPT
            screenshot(name)
            R["shots"].append(rec)
            with open(os.path.join(OUT, "paused_results.json"), "w", encoding="utf-8") as fh:
                json.dump(R, fh, indent=1)
            S["shot"] += 1
            if S["shot"] >= len(SHOTS):
                S["phase"] = "quit"
            return 0.3
        if ph == "quit":
            S["tex"] = None
            S["ofs"].free()
            for img in list(bpy.data.images):
                if img.name.startswith("dreamer_"):
                    bpy.data.images.remove(img)
            bpy.ops.wm.quit_blender()
            return None
    except Exception:
        R["errors"].append(traceback.format_exc()[-1500:])
        with open(os.path.join(OUT, "paused_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)
        bpy.ops.wm.quit_blender()
    return None


bpy.app.timers.register(tick, first_interval=3.0)
