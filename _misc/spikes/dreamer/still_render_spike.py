"""Dreamer spike: a render still at the scene's render size, through the camera, into the Image Editor and to disk.

Throwaway (not shipped).  Needs a running ComfyUI with FLUX.2 klein 4B.  In a window:

    bforartists --factory-startup --enable-event-simulate --python still_render_spike.py -- <out_dir> <comfy url> <folder with comfy_client.py> [width height]

What F12 would do in Dreamer, in its smallest form: take the scene camera and the render
resolution (default 1920 x 1080), capture that exact frame as EEVEE draws it (not the viewport's
shape), send it with the object prompts and the style to ComfyUI at full size, crop the answer to
the render size, save it as a PNG, load it as an image data-block and show it in an Image Editor.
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

ARGS = sys.argv[sys.argv.index("--") + 1:]
OUT, URL, COMFY_DIR = ARGS[0], ARGS[1], ARGS[2]
RES = (int(ARGS[3]), int(ARGS[4])) if len(ARGS) > 4 else (1920, 1080)
os.makedirs(OUT, exist_ok=True)
sys.path.insert(0, COMFY_DIR)
from comfy_client import ComfyClient  # noqa: E402
import round_trip_real  # noqa: E402

S = {"phase": "wait", "i": 0}
R = {"render_size": list(RES), "stills": [], "errors": []}
OBJECTS = [("Monkey", "red", (0.8, 0.04, 0.04, 1), "fluffy pink fur, soft plush toy"),
           ("Ball", "blue", (0.03, 0.12, 0.8, 1), "polished chrome metal, mirror reflections"),
           ("Block", "green", (0.03, 0.55, 0.08, 1), "glossy translucent plastic")]
STYLES = [("photo", "A studio product photograph, soft light, shallow depth of field."),
          ("oil", "A thick impasto oil painting, visible brush strokes, rich colour.")]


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

    add("Floor", lambda bm: bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=9.0), (0, 0, 0), (0.45, 0.45, 0.45, 1))
    add("Monkey", lambda bm: (bmesh.ops.create_monkey(bm), bmesh.ops.subdivide_edges(bm, edges=bm.edges, cuts=2, use_grid_fill=True, smooth=1.0)),
        (-1.6, -0.4, 1.0), OBJECTS[0][2], OBJECTS[0][3], 1.1)
    add("Ball", lambda bm: bmesh.ops.create_uvsphere(bm, u_segments=64, v_segments=32, radius=1.0), (0.6, 1.6, 1.0), OBJECTS[1][2], OBJECTS[1][3])
    add("Block", lambda bm: bmesh.ops.create_cube(bm, size=1.7), (2.6, -0.8, 0.85), OBJECTS[2][2], OBJECTS[2][3])
    scene.view_settings.view_transform = 'Standard'
    cam = scene.camera
    if cam is None:
        cam = bpy.data.objects.new("Camera", bpy.data.cameras.new("Camera"))
        scene.collection.objects.link(cam)
        scene.camera = cam
    cam.location = (7.4, -7.0, 4.6)
    cam.rotation_euler = (math.radians(66), 0.0, math.radians(46))
    cam.data.lens = 50
    scene.render.resolution_x, scene.render.resolution_y = RES
    scene.render.resolution_percentage = 100
    bpy.context.view_layer.update()


def camera_capture():
    """The camera's frame at the render size (rounded up to 16), as EEVEE draws it.  Returns PNG bytes and the padded size."""
    win, space, scene = S["win"], S["space"], S["win"].scene
    w = int(math.ceil(RES[0] / 16.0)) * 16
    h = int(math.ceil(RES[1] / 16.0)) * 16
    cam = scene.camera
    deps = bpy.context.evaluated_depsgraph_get()
    view = cam.matrix_world.inverted()
    proj = cam.calc_matrix_camera(deps, x=w, y=h)
    ofs = gpu.types.GPUOffScreen(w, h)
    old = (space.shading.type, space.overlay.show_overlays)
    space.shading.type = 'MATERIAL'
    space.overlay.show_overlays = False
    try:
        with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
            for _ in range(3):                           # a few draws so EEVEE settles
                with ofs.bind():
                    gpu.state.active_framebuffer_get().clear(color=(0.0, 0.0, 0.0, 1.0), depth=1.0)
                ofs.draw_view3d(scene, win.view_layer, space, S["region"], view, proj, do_color_management=True)
            with ofs.bind():
                buf = gpu.state.active_framebuffer_get().read_color(0, 0, w, h, 4, 0, 'UBYTE')
    finally:
        space.shading.type, space.overlay.show_overlays = old
        ofs.free()
    arr = np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 4)
    img = bpy.data.images.new("dreamer_capture", w, h, alpha=True)
    img.pixels.foreach_set((arr.astype(np.float32) / 255.0).ravel())
    path = os.path.join(OUT, "capture_camera.png")
    img.filepath_raw, img.file_format = path, 'PNG'
    img.save()
    bpy.data.images.remove(img)
    return open(path, "rb").read(), w, h


def prompt_for(style_text):
    parts = ["Redraw this picture as: " + style_text]
    for name, colour, _rgba, prompt in OBJECTS:
        parts.append("The %s object is made of %s." % (colour, prompt))
    parts.append("Do not keep the flat red, blue and green colours.")
    parts.append("The grey ground stays a plain floor. Keep every object's position, size and shape exactly.")
    return " ".join(parts)


def still(name, style_text, steps):
    t0 = time.perf_counter()
    src, w, h = camera_capture()
    t1 = time.perf_counter()
    round_trip_real.KLEIN_PROMPT = prompt_for(style_text)
    wf = round_trip_real.build_klein("flux-2-klein-4b-fp8.safetensors", steps, 7, "dreamer_still.png", w, h)
    data, _t = round_trip_real.timed_job(S["client"], wf, {"dreamer_still.png": src})
    t2 = time.perf_counter()
    raw = os.path.join(OUT, "_raw_%s.png" % name)
    with open(raw, "wb") as fh:
        fh.write(data)
    img = bpy.data.images.load(raw)
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    bpy.data.images.remove(img)
    top_first = px.reshape(h, w, 4)[::-1]
    oy, ox = (h - RES[1]) // 2, (w - RES[0]) // 2                           # the padding sits evenly around the camera frame
    crop = np.ascontiguousarray(top_first[oy:oy + RES[1], ox:ox + RES[0]][::-1])
    result = bpy.data.images.get("Dreamer Result") or bpy.data.images.new("Dreamer Result", RES[0], RES[1], alpha=True)
    if tuple(result.size) != RES:
        result.scale(RES[0], RES[1])
    result.pixels.foreach_set(crop.ravel())
    final = os.path.join(OUT, "dreamer_still_%s_%dx%d.png" % (name, RES[0], RES[1]))
    result.filepath_raw, result.file_format = final, 'PNG'
    result.save()
    t3 = time.perf_counter()
    os.remove(raw)
    return result, {"still": name, "steps": steps, "sent_size": [w, h], "saved": os.path.basename(final), "bytes": os.path.getsize(final),
                    "capture_ms": round((t1 - t0) * 1000, 1), "comfyui_ms": round((t2 - t1) * 1000, 1), "crop_save_ms": round((t3 - t2) * 1000, 1)}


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
            S.update(win=win, area=area, region=next(r for r in area.regions if r.type == 'WINDOW'), space=area.spaces.active)
            S["client"] = ComfyClient(URL, timeout=600.0)
            build(win.scene)
            S["phase"] = "stills"
            return 0.6
        if ph == "stills":
            name, text = STYLES[S["i"]]
            result, rec = still(name, text, 4)
            R["stills"].append(rec)
            with open(os.path.join(OUT, "still_results.json"), "w", encoding="utf-8") as fh:
                json.dump(R, fh, indent=1)
            S["i"] += 1
            if S["i"] >= len(STYLES):
                S["phase"] = "show"
            return 0.3
        if ph == "show":                                  # result in an Image Editor, scene through the camera beside it
            win = S["win"]
            with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
                bpy.ops.view3d.view_camera()
            other = max((a for a in win.screen.areas if a.type != 'VIEW_3D'), key=lambda a: a.width * a.height)
            other.ui_type = 'IMAGE_EDITOR'
            other.spaces.active.image = bpy.data.images["Dreamer Result"]
            S["editor"] = other
            S["phase"] = "shot"
            return 0.8
        if ph == "shot":
            win = S["win"]
            ed = S["editor"]
            try:
                with bpy.context.temp_override(window=win, screen=win.screen, area=ed, region=next(r for r in ed.regions if r.type == 'WINDOW')):
                    bpy.ops.image.view_all(fit_view=True)
            except Exception:
                pass
            with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
                bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=3)
                bpy.ops.screen.screenshot(filepath=os.path.join(OUT, "window_with_image_editor.png"))
            R["finished"] = True
            with open(os.path.join(OUT, "still_results.json"), "w", encoding="utf-8") as fh:
                json.dump(R, fh, indent=1)
            S["phase"] = "quit"
            return 0.3
        if ph == "quit":
            bpy.ops.wm.quit_blender()
            return None
    except Exception:
        R["errors"].append(traceback.format_exc()[-1500:])
        with open(os.path.join(OUT, "still_results.json"), "w", encoding="utf-8") as fh:
            json.dump(R, fh, indent=1)
        bpy.ops.wm.quit_blender()
    return None


bpy.app.timers.register(tick, first_interval=3.0)
