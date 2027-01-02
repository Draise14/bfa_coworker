"""Dreamer spike: can an add-on render engine own the 3D viewport, and get EEVEE's picture too?

Throwaway measuring script (not shipped, nothing imports it).  Run it in a window, not
in background mode, because it needs the GPU and a 3D View:

    bforartists --factory-startup --enable-event-simulate --python viewport_engine_spike.py -- <out_dir>

(``--enable-event-simulate`` lets the script press Escape to close the splash screen, which
otherwise covers the middle of the screenshots.  Without the flag the rest still runs.)

It answers, with numbers and two screenshots:

* Poke 2: a custom ``RenderEngine`` draws its own texture in the Rendered view.  Are
  Blender's overlays (grid, selection outline, gizmos) still drawn on top?
* Poke 3: while that engine owns the Rendered view, can we get the scene as EEVEE (Material
  Preview) or Workbench (Solid) draws it, as pixels?  Tried two ways: from inside
  ``view_draw``, and from a timer with the view's shading switched for the capture.
* Poke 7 (Blender side only): how long capture, read-back and PNG encoding take at 512 px.

Everything is written to ``<out_dir>/viewport_results.json`` after every step, so a crash
still leaves the steps before it.  The app quits itself at the end.
"""

import json
import os
import sys
import time
import traceback

import bmesh
import bpy
import gpu
from mathutils import Euler
from gpu_extras.presets import draw_texture_2d

OUT = sys.argv[sys.argv.index("--") + 1] if "--" in sys.argv else os.path.join(os.path.expanduser("~"), "dreamer_spike")
os.makedirs(OUT, exist_ok=True)
RESULTS_PATH = os.path.join(OUT, "viewport_results.json")

SIZE = 512  # long side of the capture; the short side follows the 3D View's shape
R = {"app": bpy.app.version_string, "binary": bpy.app.binary_path, "gpu_backend": "", "steps": {}, "errors": []}
S = {
    "inits": 0, "updates": 0, "draws": 0,
    "mode": "checker",          # checker | capture_in_draw | passthrough
    "in_capture": False, "checker": None, "captured": None, "offscreen": None,
    "in_draw_result": None, "helper_area": None, "helper_old_type": None,
    "w": SIZE, "h": SIZE,
    "win": None, "area": None, "region": None, "space": None,
}


def save():
    with open(RESULTS_PATH, "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1, default=str)


def note_error(where):
    R["errors"].append({"where": where, "trace": traceback.format_exc()[-1500:]})
    save()


def checker_texture():
    """A loud magenta / teal checker, so it can't be mistaken for anything Blender draws."""
    if S["checker"] is None:
        n = 64
        data = []
        for y in range(n):
            for x in range(n):
                on = ((x // 8) + (y // 8)) % 2
                data.extend((1.0, 0.0, 1.0, 1.0) if on else (0.0, 0.6, 0.6, 1.0))
        buf = gpu.types.Buffer('FLOAT', n * n * 4, data)
        S["checker"] = gpu.types.GPUTexture((n, n), format='RGBA16F', data=buf)
    return S["checker"]


def offscreen():
    if S["offscreen"] is None:
        S["offscreen"] = gpu.types.GPUOffScreen(S["w"], S["h"])
    return S["offscreen"]


def clear_offscreen(ofs):
    """Fill with pure green first, so a capture that draws nothing is seen as stale."""
    with ofs.bind():
        gpu.state.active_framebuffer_get().clear(color=(0.0, 1.0, 0.0, 1.0), depth=1.0)


def capture(context_space, context_region, scene, view_layer, rv3d=None):
    """Draw the 3D view into the off-screen buffer with whatever shading the space has now."""
    ofs = offscreen()
    clear_offscreen(ofs)
    rv3d = rv3d or context_space.region_3d
    ofs.draw_view3d(scene, view_layer, context_space, context_region,
                    rv3d.view_matrix, rv3d.window_matrix, do_color_management=True)
    return ofs


def read_color(ofs):
    with ofs.bind():
        fb = gpu.state.active_framebuffer_get()
        return fb.read_color(0, 0, S["w"], S["h"], 4, 0, 'UBYTE')


def read_depth(ofs):
    with ofs.bind():
        fb = gpu.state.active_framebuffer_get()
        return fb.read_depth(0, 0, S["w"], S["h"])


def to_numpy(buf, dtype):
    import numpy as np
    try:
        arr = np.frombuffer(buf, dtype=dtype)
        how = "frombuffer"
    except Exception:
        arr = np.array(buf.to_list(), dtype=dtype).ravel()
        how = "to_list"
    return arr, how


def color_stats(buf):
    import numpy as np
    arr, how = to_numpy(buf, np.uint8)
    px = arr.reshape(-1, 4)[:, :3].astype(np.int32)
    magenta = np.all(np.abs(px - np.array([255, 0, 255])) < 40, axis=1).mean()
    teal = np.all(np.abs(px - np.array([0, 153, 153])) < 40, axis=1).mean()
    return {
        "read_via": how,
        "mean_rgb": [round(float(v), 1) for v in px.mean(axis=0)],
        "std_rgb": [round(float(v), 1) for v in px.std(axis=0)],
        "distinct_colors": int(len(np.unique(px.reshape(-1, 3), axis=0))),
        "share_checker_colors": round(float(magenta + teal), 4),
        "share_black": round(float(np.all(px < 4, axis=1).mean()), 4),
        "share_stale_green": round(float(np.all(np.abs(px - np.array([0, 255, 0])) < 6, axis=1).mean()), 4),
        "share_red_material": round(float(((px[:, 0] > 110) & (px[:, 1] < 70) & (px[:, 2] < 70)).mean()), 4),
    }


class DREAMER_SPIKE_engine(bpy.types.RenderEngine):
    bl_idname = "DREAMER_SPIKE"
    bl_label = "Dreamer Spike"
    bl_use_preview = False
    bl_use_eevee_viewport = True  # Material Preview and Solid stay Blender's own.

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        S["inits"] += 1

    def view_update(self, context, depsgraph):
        S["updates"] += 1

    def view_draw(self, context, depsgraph):
        S["draws"] += 1
        region = context.region
        tex = checker_texture()
        if S["mode"] == "passthrough" and S["captured"] is not None:
            tex = S["captured"]
        elif S["mode"] == "capture_in_draw" and not S["in_capture"] and S["in_draw_result"] is None:
            S["in_capture"] = True
            try:
                t0 = time.perf_counter()
                ofs = capture(context.space_data, region, depsgraph.scene, context.view_layer)
                ms = (time.perf_counter() - t0) * 1000.0
                stats = color_stats(read_color(ofs))
                S["in_draw_result"] = {"ok": True, "ms": round(ms, 2), "stats": stats}
            except Exception as ex:
                S["in_draw_result"] = {"ok": False, "error": "%s: %s" % (type(ex).__name__, ex)}
            finally:
                S["in_capture"] = False
        gpu.state.blend_set('ALPHA_PREMULT')
        self.bind_display_space_shader(depsgraph.scene)
        draw_texture_2d(tex, (0, 0), region.width, region.height)
        self.unbind_display_space_shader()
        gpu.state.blend_set('NONE')


def override():
    return bpy.context.temp_override(window=S["win"], screen=S["win"].screen, area=S["area"], region=S["region"])


def redraw(times=1):
    for _ in range(times):
        S["area"].tag_redraw()
        with override():
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=1)


def screenshot(name):
    path = os.path.join(OUT, name + ".png")
    with override():
        bpy.ops.screen.screenshot(filepath=path)
    small = os.path.join(OUT, name + "_small.jpg")
    img = bpy.data.images.load(path)
    w, h = img.size
    img.scale(480, max(1, int(480 * h / w)))
    img.filepath_raw = small
    img.file_format = 'JPEG'
    img.save()
    bpy.data.images.remove(img)
    try:
        import numpy as np
        full = bpy.data.images.load(path)
        px = np.empty(w * h * 4, dtype=np.float32)
        full.pixels.foreach_get(px)
        rg = S["region"]
        crop = px.reshape(h, w, 4)[rg.y:rg.y + rg.height, rg.x:rg.x + rg.width, :]
        cimg = bpy.data.images.new(name + "_crop", rg.width, rg.height, alpha=True)
        cimg.pixels.foreach_set(np.ascontiguousarray(crop).ravel())
        cimg.scale(900, max(1, int(900 * rg.height / rg.width)))
        cimg.filepath_raw = os.path.join(OUT, name + "_view.jpg")
        cimg.file_format = 'JPEG'
        cimg.save()
        bpy.data.images.remove(cimg)
        bpy.data.images.remove(full)
    except Exception:
        note_error("crop " + name)
    return {"png": path, "small": small, "window_size": [w, h],
            "region": [S["region"].x, S["region"].y, S["region"].width, S["region"].height]}


# ---------------------------------------------------------------------------------- steps

def build_scene(scene):
    """Grey floor, red cube, blue metal ball.  The colours live in the node materials only, so
    Solid shading (viewport colour, grey) and Material Preview (EEVEE, coloured) look different."""
    for ob in list(scene.objects):
        if ob.type == 'MESH':
            bpy.data.objects.remove(ob)

    def mat(name, rgba, metallic=0.0, rough=0.5):
        m = bpy.data.materials.new(name)
        m.use_nodes = True
        bsdf = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Metallic"].default_value = metallic
        bsdf.inputs["Roughness"].default_value = rough
        return m

    def add(name, make, loc, material):
        bm = bmesh.new()
        make(bm)
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        bm.free()
        ob = bpy.data.objects.new(name, me)
        ob.location = loc
        me.materials.append(material)
        scene.collection.objects.link(ob)
        return ob

    add("Floor", lambda bm: bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=6.0), (0, 0, 0), mat("floor", (0.5, 0.5, 0.5, 1)))
    cube = add("RedCube", lambda bm: bmesh.ops.create_cube(bm, size=2.0), (0, 0, 1), mat("red", (1.0, 0.01, 0.01, 1)))
    add("BlueBall", lambda bm: bmesh.ops.create_uvsphere(bm, u_segments=32, v_segments=16, radius=1.0), (2.6, 0.4, 1),
        mat("blue_metal", (0.02, 0.1, 1.0, 1), metallic=1.0, rough=0.25))
    for ob in scene.objects:
        ob.select_set(False)
    cube.select_set(True)
    bpy.context.view_layer.objects.active = cube
    rv3d = S["space"].region_3d
    rv3d.view_perspective = 'PERSP'
    rv3d.view_location = (0.8, 0.0, 0.8)
    rv3d.view_distance = 11.0
    rv3d.view_rotation = Euler((1.1, 0.0, 0.75)).to_quaternion()


def step_splash():
    win = bpy.context.window_manager.windows[0]
    try:
        win.event_simulate(type='MOUSEMOVE', value='NOTHING', x=win.width // 2, y=win.height // 2)
        win.event_simulate(type='ESC', value='PRESS')
        win.event_simulate(type='ESC', value='RELEASE')
        R["splash"] = "escape sent"
    except Exception as ex:
        R["splash"] = "not closed: %s" % ex


def step_setup():
    prefs = bpy.context.preferences
    prefs.view.show_splash = False
    prefs.use_preferences_save = False
    try:
        prefs.view.use_save_prompt = False
    except Exception:
        pass
    win = bpy.context.window_manager.windows[0]
    area = next(a for a in win.screen.areas if a.type == 'VIEW_3D')
    region = next(r for r in area.regions if r.type == 'WINDOW')
    S.update(win=win, area=area, region=region, space=area.spaces.active)
    if region.width >= region.height:
        S["w"], S["h"] = SIZE, max(8, int(round(SIZE * region.height / region.width / 8.0)) * 8)
    else:
        S["w"], S["h"] = max(8, int(round(SIZE * region.width / region.height / 8.0)) * 8), SIZE
    R["capture_px"] = [S["w"], S["h"]]
    R["gpu_backend"] = gpu.platform.backend_type_get()
    R["gpu"] = gpu.platform.renderer_get()
    bpy.utils.register_class(DREAMER_SPIKE_engine)
    scene = win.scene
    build_scene(scene)
    R["steps"]["setup"] = {"engine_before": scene.render.engine, "shading_before": S["space"].shading.type,
                           "region_px": [region.width, region.height]}
    scene.render.engine = "DREAMER_SPIKE"
    S["space"].shading.type = 'RENDERED'
    S["space"].overlay.show_overlays = True
    S["space"].show_gizmo = True
    try:
        with override():
            bpy.ops.wm.tool_set_by_id(name="builtin.move")
        R["steps"]["setup"]["tool"] = "builtin.move"
    except Exception as ex:
        R["steps"]["setup"]["tool"] = "not set: %s" % ex


def step_poke2_draw():
    before = S["draws"]
    t0 = time.perf_counter()
    redraw(10)
    ms = (time.perf_counter() - t0) * 1000.0
    R["steps"]["poke2_engine_draws"] = {
        "engine_instances": S["inits"], "view_update_calls": S["updates"],
        "view_draw_calls_for_10_redraws": S["draws"] - before, "ms_per_redraw": round(ms / 10.0, 2),
        "shading": S["space"].shading.type, "engine": S["win"].scene.render.engine,
    }
    R["steps"]["poke2_screenshot"] = screenshot("poke2_checker_under_overlays")


def step_poke3a_in_draw():
    S["mode"] = "capture_in_draw"
    redraw(2)
    S["mode"] = "checker"
    R["steps"]["poke3a_capture_inside_view_draw"] = S["in_draw_result"] or {"ok": False, "error": "view_draw never ran the capture"}


def _timed_capture(shading, repeats=10):
    space, scene = S["space"], S["win"].scene
    inits_before, draws_before = S["inits"], S["draws"]
    out = {"shading": shading}
    try:
        space.shading.type = shading
        with override():
            ofs = capture(space, S["region"], scene, S["win"].view_layer)
            out["color_with_overlays_on"] = color_stats(read_color(ofs))
        space.overlay.show_overlays = False
        cap, rd, dp = [], [], []
        with override():
            for i in range(repeats):
                t0 = time.perf_counter()
                ofs = capture(space, S["region"], scene, S["win"].view_layer)
                t1 = time.perf_counter()
                col = read_color(ofs)
                t2 = time.perf_counter()
                dep = read_depth(ofs)
                t3 = time.perf_counter()
                cap.append((t1 - t0) * 1000.0)
                rd.append((t2 - t1) * 1000.0)
                dp.append((t3 - t2) * 1000.0)
        import numpy as np
        darr, _how = to_numpy(dep, np.float32)
        out.update({
            "ok": True,
            "capture_ms_first": round(cap[0], 2), "capture_ms_median_rest": round(sorted(cap[1:])[len(cap[1:]) // 2], 2),
            "read_color_ms_median": round(sorted(rd)[len(rd) // 2], 2),
            "read_depth_ms_median": round(sorted(dp)[len(dp) // 2], 2),
            "color": color_stats(col),
            "depth": {"min": round(float(darr.min()), 5), "max": round(float(darr.max()), 5),
                      "share_at_far_plane": round(float((darr >= 0.99999).mean()), 4)},
        })
        # Keep the picture as a texture for the pass-through step, and as a PNG.
        if shading == 'MATERIAL':
            carr, _h = to_numpy(col, np.uint8)
            fl = (carr.astype(np.float32) / 255.0)
            img = bpy.data.images.new("dreamer_capture", S["w"], S["h"], alpha=True)
            img.pixels.foreach_set(fl)
            t0 = time.perf_counter()
            img.filepath_raw = os.path.join(OUT, "poke3_eevee_capture.png")
            dimg = bpy.data.images.new("dreamer_depth", S["w"], S["h"], alpha=True)
            near = float(darr.min())
            dn = np.clip((darr - near) / max(1e-9, 1.0 - near), 0.0, 1.0)
            dimg.pixels.foreach_set(np.stack([1.0 - dn, 1.0 - dn, 1.0 - dn, np.ones_like(dn)], axis=1).ravel())
            dimg.filepath_raw = os.path.join(OUT, "poke3_depth_capture.png")
            dimg.file_format = 'PNG'
            dimg.save()
            img.file_format = 'PNG'
            img.save()
            out["png_encode_and_write_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
            out["png_bytes"] = os.path.getsize(img.filepath_raw)
            S["captured"] = gpu.texture.from_image(img)
    except Exception as ex:
        out.update({"ok": False, "error": "%s: %s" % (type(ex).__name__, ex)})
        note_error("capture " + shading)
    finally:
        space.overlay.show_overlays = True
        space.shading.type = 'RENDERED'
    out["engine_instances_created_by_the_switch"] = S["inits"] - inits_before
    out["view_draw_calls_during"] = S["draws"] - draws_before
    return out


def step_poke3b_material():
    R["steps"]["poke3b_capture_from_timer_material_preview"] = _timed_capture('MATERIAL')


def step_poke3c_solid():
    R["steps"]["poke3c_capture_from_timer_solid"] = _timed_capture('SOLID')


def step_poke3d_rendered():
    # Control: the same capture with the view left in Rendered (our own engine).
    R["steps"]["poke3d_capture_from_timer_rendered_control"] = _timed_capture('RENDERED', repeats=3)


def step_passthrough():
    S["mode"] = "passthrough"
    redraw(3)
    R["steps"]["passthrough_screenshot"] = screenshot("passthrough_eevee_capture_under_overlays")
    inits_before = S["inits"]
    t0 = time.perf_counter()
    loops = 20
    for _ in range(loops):
        S["space"].shading.type = 'MATERIAL'
        S["space"].overlay.show_overlays = False
        with override():
            capture(S["space"], S["region"], S["win"].scene, S["win"].view_layer)
        S["space"].overlay.show_overlays = True
        S["space"].shading.type = 'RENDERED'
        redraw(1)
    ms = (time.perf_counter() - t0) * 1000.0
    R["steps"]["live_loop_capture_then_draw"] = {
        "loops": loops, "ms_per_loop": round(ms / loops, 2), "fps": round(1000.0 * loops / ms, 1),
        "engine_instances_created": S["inits"] - inits_before,
        "note": "each loop: switch to Material Preview, capture 512 px, switch back, redraw the Rendered view once",
    }
    S["mode"] = "checker"


def step_helper_view():
    """Avoid switching the visible view: turn another editor into a second 3D View that stays
    in Material Preview with overlays off, and capture through it with the visible view's camera."""
    out = {}
    R["steps"]["poke3e_capture_through_second_view"] = out
    win = S["win"]
    others = [a for a in win.screen.areas if a.type != 'VIEW_3D']
    area = max(others, key=lambda a: a.width * a.height)
    S["helper_area"], S["helper_old_type"] = area, area.ui_type
    out["helper_was"] = area.ui_type
    area.ui_type = 'VIEW_3D'
    hspace = area.spaces.active
    hspace.shading.type = 'MATERIAL'
    hspace.overlay.show_overlays = False
    hspace.show_gizmo = False
    hregion = next(r for r in area.regions if r.type == 'WINDOW')
    redraw(2)
    main_rv3d = S["space"].region_3d
    S["mode"] = "passthrough"
    inits_before, loops = S["inits"], 20
    cap, rd = [], []
    t_all = time.perf_counter()
    for _ in range(loops):
        with bpy.context.temp_override(window=win, screen=win.screen, area=area, region=hregion):
            t0 = time.perf_counter()
            ofs = capture(hspace, hregion, win.scene, win.view_layer, rv3d=main_rv3d)
            t1 = time.perf_counter()
            col = read_color(ofs)
            t2 = time.perf_counter()
        cap.append((t1 - t0) * 1000.0)
        rd.append((t2 - t1) * 1000.0)
        redraw(1)
    ms = (time.perf_counter() - t_all) * 1000.0
    out.update({
        "ok": True, "loops": loops, "ms_per_loop_capture_read_redraw": round(ms / loops, 2), "fps": round(1000.0 * loops / ms, 1),
        "capture_ms_first": round(cap[0], 2), "capture_ms_median_rest": round(sorted(cap[1:])[len(cap[1:]) // 2], 2),
        "read_color_ms_median": round(sorted(rd)[len(rd) // 2], 2),
        "engine_instances_created": S["inits"] - inits_before, "main_view_shading": S["space"].shading.type,
        "color": color_stats(col),
    })
    S["mode"] = "checker"


def step_finish():
    if S["helper_area"] is not None:
        try:
            S["helper_area"].ui_type = S["helper_old_type"]
        except Exception:
            note_error("restore helper area")
    scene = S["win"].scene
    S["space"].shading.type = 'SOLID'
    scene.render.engine = R["steps"]["setup"]["engine_before"]
    R["totals"] = {"engine_instances": S["inits"], "view_update_calls": S["updates"], "view_draw_calls": S["draws"]}
    R["finished"] = True
    save()


def step_quit():
    # Let go of everything we made on the GPU before quitting.
    S["checker"] = S["captured"] = None
    if S["offscreen"] is not None:
        S["offscreen"].free()
        S["offscreen"] = None
    for img in list(bpy.data.images):
        if img.name.startswith("dreamer_"):
            bpy.data.images.remove(img)
    R["quit_requested"] = True
    save()
    bpy.ops.wm.quit_blender()


STEPS = [step_splash, step_setup, step_poke2_draw, step_poke3a_in_draw, step_poke3b_material, step_poke3c_solid,
         step_poke3d_rendered, step_passthrough, step_helper_view, step_finish, step_quit]
_i = [0]


def _tick():
    if _i[0] >= len(STEPS):
        return None
    step = STEPS[_i[0]]
    _i[0] += 1
    try:
        R["last_step_started"] = step.__name__
        save()
        step()
    except Exception:
        note_error(step.__name__)
        if step is step_setup:
            R["finished"] = False
            save()
            bpy.ops.wm.quit_blender()
            return None
    save()
    return 0.6


bpy.app.timers.register(_tick, first_interval=3.0)
