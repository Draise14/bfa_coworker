"""Dreamer spike, stability ladder rung 3: feed the last result back in, moved with the camera.

Throwaway (not shipped).  Start ``streamdiffusion/stream_worker.py`` with ONE step first (``--t-index 25``; with more
steps the answer belongs to an earlier picture and the scores are off), then, in a window:

    bforartists --factory-startup --enable-event-simulate --python stability_poke.py -- <out_dir> [port]

Same orbit around the patterned vase as ``live_viewport_spike.py``, run several times:

* ``baseline``      every picture is made from the EEVEE capture alone (what the first clip showed)
* ``feedback_NN``   the previous result is reprojected into the new view with the depth buffer and
                    the two camera matrices, and mixed NN % into the capture before it is sent

For every run it scores steadiness as the mean difference between each result and the previous
result reprojected into its view (0 to 255, lower is steadier; only pixels visible in both).
The same score for the raw EEVEE captures is the floor: what a perfectly steady renderer gets.
Writes ``stability_results.json`` and one ``.npy`` stack of results per run for making clips.
"""

import json
import math
import os
import socket
import struct
import sys
import time
import traceback

import bmesh
import bpy
import gpu
import numpy as np
from gpu_extras.presets import draw_texture_2d
from mathutils import Euler

ARGS = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
OUT = ARGS[0] if ARGS else os.path.join(os.path.expanduser("~"), "dreamer_stability")
PORT = int(ARGS[1]) if len(ARGS) > 1 else 8765
SEND_DEPTH = len(ARGS) > 2 and ARGS[2] == "depth"      # also send a depth picture as guidance (needs stream_worker_dd.py)
os.makedirs(OUT, exist_ok=True)
RESULTS = os.path.join(OUT, "stability_results.json")

SIZE = 512
ORBIT_STEPS = 60
RUNS = [("baseline", 0.0), ("feedback_30", 0.3), ("feedback_50", 0.5), ("feedback_70", 0.7), ("still_camera", 0.0)]
R = {"app": bpy.app.version_string, "errors": [], "runs": {}, "depth_guidance_sent": SEND_DEPTH}
S = {"tex": None, "offscreen": None, "sock": None, "w": SIZE, "h": SIZE, "win": None, "area": None, "region": None, "space": None,
     "phase": "wait", "run": 0, "depth_is_half_range": True, "depth_mode": "same_draw", "depth_via_list": False}


def save():
    with open(RESULTS, "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1, default=str)


class DREAMER_STAB_engine(bpy.types.RenderEngine):
    bl_idname = "DREAMER_STAB"
    bl_label = "Dreamer Stability Spike"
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


def build_scene(scene):
    for ob in list(scene.objects):
        if ob.type == 'MESH':
            bpy.data.objects.remove(ob)

    def principled(name):
        m = bpy.data.materials.new(name)
        m.use_nodes = True
        return m, next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')

    profile = [(0.0, 0.0), (0.55, 0.0), (0.75, 0.25), (0.95, 0.7), (1.0, 1.1), (0.9, 1.5), (0.65, 1.9), (0.42, 2.2), (0.36, 2.45), (0.45, 2.7), (0.5, 2.75), (0.4, 2.72)]
    seg = 64
    bm = bmesh.new()
    rings = []
    for r, z in profile:
        if r == 0.0:
            rings.append([bm.verts.new((0, 0, z))])
        else:
            rings.append([bm.verts.new((r * math.cos(2 * math.pi * k / seg), r * math.sin(2 * math.pi * k / seg), z)) for k in range(seg)])
    for a, b in zip(rings, rings[1:]):
        for k in range(seg):
            k2 = (k + 1) % seg
            if len(a) == 1:
                bm.faces.new((a[0], b[k], b[k2]))
            else:
                bm.faces.new((a[k], a[k2], b[k2], b[k]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    me = bpy.data.meshes.new("Vase")
    bm.to_mesh(me)
    bm.free()
    me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
    vase = bpy.data.objects.new("Vase", me)
    scene.collection.objects.link(vase)
    clay, bsdf = principled("clay_pattern")
    bsdf.inputs["Roughness"].default_value = 0.75
    nt = clay.node_tree
    coord = nt.nodes.new("ShaderNodeTexCoord")
    wave = nt.nodes.new("ShaderNodeTexWave")
    wave.wave_type = 'BANDS'
    wave.bands_direction = 'Z'
    wave.inputs["Scale"].default_value = 2.2
    wave.inputs["Distortion"].default_value = 6.0
    wave.inputs["Detail"].default_value = 0.0
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.interpolation = 'CONSTANT'
    ramp.color_ramp.elements[0].color = (0.45, 0.13, 0.05, 1)
    ramp.color_ramp.elements[1].color = (0.9, 0.8, 0.6, 1)
    ramp.color_ramp.elements[1].position = 0.62
    nt.links.new(coord.outputs["Object"], wave.inputs["Vector"])
    nt.links.new(wave.outputs[0], ramp.inputs[0])
    nt.links.new(ramp.outputs[0], bsdf.inputs["Base Color"])
    me.materials.append(clay)
    bm = bmesh.new()
    bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=7.0)
    fme = bpy.data.meshes.new("Table")
    bm.to_mesh(fme)
    bm.free()
    table = bpy.data.objects.new("Table", fme)
    scene.collection.objects.link(table)
    wood, wb = principled("wood")
    wb.inputs["Base Color"].default_value = (0.32, 0.2, 0.11, 1)
    fme.materials.append(wood)


def set_orbit(i):
    rv3d = S["space"].region_3d
    rv3d.view_perspective = 'PERSP'
    rv3d.view_location = (0.0, 0.0, 1.25)
    rv3d.view_distance = 9.0
    rv3d.view_rotation = Euler((math.radians(68), 0.0, 2 * math.pi * i / ORBIT_STEPS)).to_quaternion()
    rv3d.update()                            # the matrices are otherwise only refreshed at the next redraw


def capture():
    """Colour (h, w, 3 uint8), depth (h, w float32) and the view-projection matrix.  Rows bottom first."""
    space = S["space"]
    if S["offscreen"] is None:
        S["offscreen"] = gpu.types.GPUOffScreen(S["w"], S["h"])
    ofs = S["offscreen"]
    space.shading.type = 'MATERIAL'
    space.overlay.show_overlays = False
    try:
        with override():
            rv3d = space.region_3d
            vp = np.array(rv3d.window_matrix, dtype=np.float64) @ np.array(rv3d.view_matrix, dtype=np.float64)
            with ofs.bind():                 # without this clear the depth buffer reads back as all zero
                gpu.state.active_framebuffer_get().clear(color=(0.0, 0.0, 0.0, 1.0), depth=1.0)
            ofs.draw_view3d(S["win"].scene, S["win"].view_layer, space, S["region"], rv3d.view_matrix, rv3d.window_matrix,
                            do_color_management=True)
            with ofs.bind():                 # colour and depth in separate binds: read together, depth came back empty
                col = gpu.state.active_framebuffer_get().read_color(0, 0, S["w"], S["h"], 4, 0, 'UBYTE')
            if S["depth_mode"] == "second_draw":     # draw once more without colour management
                ofs.draw_view3d(S["win"].scene, S["win"].view_layer, space, S["region"], rv3d.view_matrix, rv3d.window_matrix,
                                do_color_management=False)
            elif S["depth_mode"] == "overlay_draw":  # draw once more with overlays on (colour of this draw is not used)
                space.overlay.show_overlays = True
                ofs.draw_view3d(S["win"].scene, S["win"].view_layer, space, S["region"], rv3d.view_matrix, rv3d.window_matrix,
                                do_color_management=True)
            with ofs.bind():
                dep = gpu.state.active_framebuffer_get().read_depth(0, 0, S["w"], S["h"])
                depth = np.array(dep.to_list(), dtype=np.float32).reshape(S["h"], S["w"]) if S["depth_via_list"] else \
                    np.frombuffer(dep, dtype=np.float32).reshape(S["h"], S["w"]).copy()
    finally:
        space.overlay.show_overlays = True
        space.shading.type = 'RENDERED'
    rgb = np.frombuffer(col, dtype=np.uint8).reshape(S["h"], S["w"], 4)[:, :, :3].copy()
    return rgb, depth, vp


def world_points(depth, vp):
    """Where every pixel is in the world, from its depth and the view-projection matrix."""
    h, w = depth.shape
    xs = (np.arange(w) + 0.5) / w * 2.0 - 1.0
    ys = (np.arange(h) + 0.5) / h * 2.0 - 1.0
    gx, gy = np.meshgrid(xs, ys)
    z = depth.astype(np.float64)
    if S["depth_is_half_range"]:           # depth buffer holds (z + 1) / 2 of the matrix's z, the OpenGL way
        z = z * 2.0 - 1.0
    clip = np.stack([gx, gy, z, np.ones_like(gx)], axis=-1)
    world = clip @ np.linalg.inv(vp).T
    return world / world[..., 3:4]


def reproject(prev_img, prev_world, prev_depth, prev_vp, depth, vp):
    """Bring ``prev_img`` into the current view.  Returns (image, valid mask).

    For every pixel now: go from screen and depth to a point in the world, then to where that
    point was on screen before.  A pixel is valid if it lands inside the old picture and the old
    picture showed the same point there (within 5 cm; otherwise it was hidden or off screen)."""
    h, w = depth.shape
    world = world_points(depth, vp)
    old = world @ prev_vp.T
    wv = old[..., 3]
    ok = (wv > 1e-6) & (depth < 0.99999)
    wv = np.where(ok, wv, 1.0)
    ix = np.rint((old[..., 0] / wv + 1.0) * 0.5 * w - 0.5).astype(np.int64)
    iy = np.rint((old[..., 1] / wv + 1.0) * 0.5 * h - 0.5).astype(np.int64)
    ok &= (ix >= 0) & (ix < w) & (iy >= 0) & (iy < h)
    ix = np.clip(ix, 0, w - 1)
    iy = np.clip(iy, 0, h - 1)
    ok &= prev_depth[iy, ix] < 0.99999
    ok &= np.linalg.norm(prev_world[iy, ix, :3] - world[..., :3], axis=-1) < 0.05
    return prev_img[iy, ix], ok


def depth_picture(depth):
    """Depth as a guidance picture: near is white, empty background black (normalised disparity)."""
    near = float(depth.min())
    disp = np.clip((1.0 - depth) / max(1e-9, 1.0 - near), 0.0, 1.0)
    disp[depth >= 0.99999] = 0.0
    g = (disp * 255.0).astype(np.uint8)
    return np.stack([g, g, g], axis=-1)


def dream(rgb_bottom_up, depth=None):
    w, h = S["w"], S["h"]
    data = np.ascontiguousarray(rgb_bottom_up[::-1]).tobytes()
    if SEND_DEPTH and depth is not None:
        data += np.ascontiguousarray(depth_picture(depth)[::-1]).tobytes()
    S["sock"].sendall(struct.pack("<III", w, h, len(data)) + data)
    head = b""
    while len(head) < 12:
        head += S["sock"].recv(12 - len(head))
    _w, _h, n = struct.unpack("<III", head)
    buf = bytearray()
    while len(buf) < n:
        buf.extend(S["sock"].recv(n - len(buf)))
    return np.frombuffer(bytes(buf), dtype=np.uint8).reshape(h, w, 3)[::-1].copy()


def show(rgb_bottom_up):
    f = rgb_bottom_up.astype(np.float32) / 255.0
    lin = np.where(f <= 0.04045, f / 12.92, ((f + 0.055) / 1.055) ** 2.4)
    flat = np.ascontiguousarray(np.concatenate([lin, np.ones((S["h"], S["w"], 1), dtype=np.float32)], axis=2)).ravel()
    S["tex"] = gpu.types.GPUTexture((S["w"], S["h"]), format='RGBA16F', data=gpu.types.Buffer('FLOAT', flat.size, flat))
    S["area"].tag_redraw()
    with override():
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=1)


def pick_depth_convention():
    """The depth buffer may hold the projection's z as it is or squeezed into half range, depending
    on the graphics backend.  Try both on two nearby views and keep the one that reprojects."""
    out = {}
    probe = {}
    vs = S["win"].scene.view_settings
    factory = vs.view_transform
    d = None
    for transform in (factory, 'Standard'):          # which settings give a depth buffer at all?
        for mode in ("same_draw", "second_draw", "overlay_draw", "same_draw_list"):
            vs.view_transform = transform
            S["depth_mode"] = mode.replace("_list", "")
            S["depth_via_list"] = mode.endswith("_list")
            _rgb, dd, _vp = capture()
            probe["%s / %s" % (transform, mode)] = [float(dd.min()), float(dd.max()), "colour mean %.1f" % float(_rgb.mean())]
            if d is None and dd.max() > dd.min():
                d, picked, via_list = dd, (transform, S["depth_mode"]), S["depth_via_list"]
    out["depth_min_max_by_setting"] = probe
    if d is None:
        raise RuntimeError("no usable depth from the off-screen draw: %s" % probe)
    vs.view_transform, S["depth_mode"] = picked
    S["depth_via_list"] = via_list
    out["depth_via_list"] = via_list
    out["used"] = "%s / %s" % picked
    for flag in (True, False):
        S["depth_is_half_range"] = flag
        set_orbit(0)
        rgb0, d0, vp0 = capture()
        set_orbit(1)
        rgb1, d1, vp1 = capture()
        w, ok = reproject(rgb0, world_points(d0, vp0), d0, vp0, d1, vp1)
        err = float(np.abs(w.astype(np.float32) - rgb1.astype(np.float32))[ok].mean()) if ok.any() else None
        out["half_range" if flag else "as_is"] = {"share_valid": round(float(ok.mean()), 3), "error": None if err is None else round(err, 2)}
    S["depth_is_half_range"] = out["half_range"]["share_valid"] >= out["as_is"]["share_valid"]
    out["picked"] = "half_range" if S["depth_is_half_range"] else "as_is"
    out["backend"] = gpu.platform.backend_type_get()
    out["depth_min_max"] = [float(d1.min()), float(d1.max())]
    R["depth_convention"] = out
    save()


def do_run(name, mix):
    still = name == "still_camera"
    steps = 30 if still else ORBIT_STEPS + 10          # 10 extra steps to settle before scoring
    prev = None            # (result, world points, depth, vp)
    prev_cap = None
    outs, err_out, err_cap, share, times, warp_ms = [], [], [], [], [], []
    for n in range(steps):
        i = 0 if still else n - 10
        t0 = time.perf_counter()
        set_orbit(i)
        rgb, depth, vp = capture()
        t1 = time.perf_counter()
        src = rgb
        warped = valid = None
        if prev is not None:
            warped, valid = reproject(prev[0], prev[1], prev[2], prev[3], depth, vp)
            if mix > 0.0:
                blend = (rgb.astype(np.float32) * (1.0 - mix) + warped.astype(np.float32) * mix).astype(np.uint8)
                src = np.where(valid[..., None], blend, rgb)
        t2 = time.perf_counter()
        out = dream(src, depth)
        t3 = time.perf_counter()
        show(out)
        t4 = time.perf_counter()
        if n >= 10 and prev is not None:
            share.append(float(valid.mean()))
            if valid.any():
                err_out.append(float(np.abs(out.astype(np.float32) - warped.astype(np.float32))[valid].mean()))
                wc, vc = reproject(prev_cap, prev[1], prev[2], prev[3], depth, vp)
                if vc.any():
                    err_cap.append(float(np.abs(rgb.astype(np.float32) - wc.astype(np.float32))[vc].mean()))
            times.append((t4 - t0) * 1000.0)
            warp_ms.append((t2 - t1) * 1000.0)
        if n >= 10 or still:
            outs.append(out[::-1].copy())
        prev, prev_cap = (out, world_points(depth, vp), depth, vp), rgb
    np.save(os.path.join(OUT, name + ".npy"), np.stack(outs))
    med = lambda v: round(sorted(v)[len(v) // 2], 2)
    R["runs"][name] = {
        "mix_of_previous_result": mix, "scored_steps": len(err_out),
        "unsteadiness_result": round(sum(err_out) / len(err_out), 2) if err_out else None,
        "unsteadiness_result_worst": round(max(err_out), 2) if err_out else None,
        "unsteadiness_eevee_capture_floor": round(sum(err_cap) / len(err_cap), 2) if err_cap else None,
        "share_of_pixels_compared": round(sum(share) / len(share), 3),
        "ms_per_step_median": med(times), "ms_reproject_median": med(warp_ms),
        "pictures_per_second": round(1000.0 / med(times), 1),
    }
    save()


def tick():
    try:
        return _tick()
    except Exception:
        R["errors"].append({"where": S["phase"], "trace": traceback.format_exc()[-1500:]})
        save()
        S["phase"] = "quit"
        return 0.5


def _tick():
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
        S["w"], S["h"] = SIZE, max(8, int(round(SIZE * region.height / region.width / 8.0)) * 8)
        R["capture_px"] = [S["w"], S["h"]]
        bpy.utils.register_class(DREAMER_STAB_engine)
        build_scene(win.scene)
        win.scene.render.engine = "DREAMER_STAB"
        S["space"].shading.type = 'RENDERED'
        S["sock"] = socket.create_connection(("127.0.0.1", PORT), timeout=20)
        S["sock"].setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        S["phase"] = "probe"
        return 0.5
    if ph == "probe":                           # a tick later, so the window has drawn the new scene once
        with override():
            bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=2)
        for _ in range(3):
            capture()
        pick_depth_convention()
        S["phase"] = "run"
        return 0.2
    if ph == "run":
        name, mix = RUNS[S["run"]]
        do_run(name, mix)
        S["run"] += 1
        if S["run"] >= len(RUNS):
            R["finished"] = True
            save()
            S["phase"] = "quit"
        return 0.05
    if ph == "quit":
        try:
            if S["sock"]:
                S["sock"].sendall(struct.pack("<III", 0, 0, 0))
                S["sock"].close()
        except Exception:
            pass
        S["tex"] = None
        if S["offscreen"] is not None:
            S["offscreen"].free()
            S["offscreen"] = None
        save()
        bpy.ops.wm.quit_blender()
        return None
    return None


bpy.app.timers.register(tick, first_interval=3.0)
