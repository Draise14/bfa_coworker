"""Dreamer spike: both halves joined.  EEVEE capture -> StreamDiffusion worker -> picture in the viewport.

Throwaway (not shipped).  Start ``streamdiffusion/stream_worker.py`` first, then, in a window:

    bforartists --factory-startup --enable-event-simulate --python live_viewport_spike.py -- <out_dir> [port]

A custom render engine owns the Rendered view and draws whatever picture came back last.  A timer
orbits the view around a patterned clay vase and, for every step: captures the view as EEVEE
(Material Preview) at 512 px, sends it to the worker, and hands the answer to the engine.  Blender
draws its gizmo, outline and grid on top by itself.

Two passes: a timed one without screenshots (the real speed), then one that saves a screenshot per
step for a clip.  Results go to ``<out_dir>/live_results.json`` and ``<out_dir>/frames/``.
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
OUT = ARGS[0] if ARGS else os.path.join(os.path.expanduser("~"), "dreamer_live")
PORT = int(ARGS[1]) if len(ARGS) > 1 else 8765
FRAMES_DIR = os.path.join(OUT, "frames")
os.makedirs(FRAMES_DIR, exist_ok=True)
RESULTS = os.path.join(OUT, "live_results.json")

SIZE = 512
ORBIT_STEPS = 60          # one full turn
R = {"app": bpy.app.version_string, "errors": [], "steps": {}}
S = {"tex": None, "offscreen": None, "sock": None, "w": SIZE, "h": SIZE, "win": None, "area": None, "region": None, "space": None,
     "phase": "wait", "i": 0, "rows": [], "show_source": False}


def save():
    with open(RESULTS, "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1, default=str)


def note_error(where):
    R["errors"].append({"where": where, "trace": traceback.format_exc()[-1200:]})
    save()


class DREAMER_LIVE_engine(bpy.types.RenderEngine):
    bl_idname = "DREAMER_LIVE"
    bl_label = "Dreamer Live Spike"
    bl_use_preview = False
    bl_use_eevee_viewport = True

    def view_update(self, context, depsgraph):
        pass

    def view_draw(self, context, depsgraph):
        tex = S["tex"]
        if tex is None:
            return
        region = context.region
        gpu.state.blend_set('ALPHA_PREMULT')
        self.bind_display_space_shader(depsgraph.scene)
        draw_texture_2d(tex, (0, 0), region.width, region.height)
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

    # Vase: a profile turned around Z.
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
    try:
        nt = clay.node_tree
        coord = nt.nodes.new("ShaderNodeTexCoord")
        wave = nt.nodes.new("ShaderNodeTexWave")
        wave.wave_type = 'BANDS'
        wave.bands_direction = 'Z'
        wave.inputs["Scale"].default_value = 2.2
        wave.inputs["Distortion"].default_value = 6.0
        wave.inputs["Detail"].default_value = 0.0
        wave.inputs["Detail Scale"].default_value = 3.0
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.interpolation = 'CONSTANT'
        ramp.color_ramp.elements[0].color = (0.45, 0.13, 0.05, 1)
        ramp.color_ramp.elements[1].color = (0.9, 0.8, 0.6, 1)
        ramp.color_ramp.elements[1].position = 0.62
        nt.links.new(coord.outputs["Object"], wave.inputs["Vector"])
        nt.links.new(wave.outputs[0], ramp.inputs[0])
        nt.links.new(ramp.outputs[0], bsdf.inputs["Base Color"])
        R["steps"]["material"] = "wave pattern"
    except Exception as ex:
        bsdf.inputs["Base Color"].default_value = (0.45, 0.13, 0.05, 1)
        R["steps"]["material"] = "flat colour, pattern failed: %s" % ex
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
    wb.inputs["Roughness"].default_value = 0.6
    fme.materials.append(wood)

    for ob in scene.objects:
        ob.select_set(False)
    vase.select_set(True)
    bpy.context.view_layer.objects.active = vase
    scene.view_settings.view_transform = 'Standard'     # so the returned sRGB picture can be shown unchanged


def set_orbit(i):
    rv3d = S["space"].region_3d
    rv3d.view_perspective = 'PERSP'
    rv3d.view_location = (0.0, 0.0, 1.25)
    rv3d.view_distance = 9.0
    rv3d.view_rotation = Euler((math.radians(68), 0.0, 2 * math.pi * i / ORBIT_STEPS)).to_quaternion()
    rv3d.update()        # added after the recorded run: without it each capture used the previous step's view


def capture():
    """The view as EEVEE draws it, overlays off, as RGB bytes with the top row first."""
    space = S["space"]
    if S["offscreen"] is None:
        S["offscreen"] = gpu.types.GPUOffScreen(S["w"], S["h"])
    ofs = S["offscreen"]
    space.shading.type = 'MATERIAL'
    space.overlay.show_overlays = False
    try:
        with override():
            rv3d = space.region_3d
            ofs.draw_view3d(S["win"].scene, S["win"].view_layer, space, S["region"], rv3d.view_matrix, rv3d.window_matrix,
                            do_color_management=True)
            with ofs.bind():
                buf = gpu.state.active_framebuffer_get().read_color(0, 0, S["w"], S["h"], 4, 0, 'UBYTE')
    finally:
        space.overlay.show_overlays = True
        space.shading.type = 'RENDERED'
    arr = np.frombuffer(buf, dtype=np.uint8).reshape(S["h"], S["w"], 4)
    return np.ascontiguousarray(arr[::-1, :, :3])


def dream(rgb):
    w, h = S["w"], S["h"]
    data = rgb.tobytes()
    S["sock"].sendall(struct.pack("<III", w, h, len(data)) + data)
    head = b""
    while len(head) < 12:
        head += S["sock"].recv(12 - len(head))
    _w, _h, n = struct.unpack("<III", head)
    buf = bytearray()
    while len(buf) < n:
        buf.extend(S["sock"].recv(n - len(buf)))
    return np.frombuffer(bytes(buf), dtype=np.uint8).reshape(h, w, 3)


def show(rgb):
    """Hand a display-ready sRGB picture to the engine.  The engine's shader expects scene-linear."""
    f = rgb[::-1].astype(np.float32) / 255.0
    lin = np.where(f <= 0.04045, f / 12.92, ((f + 0.055) / 1.055) ** 2.4)
    rgba = np.concatenate([lin, np.ones((S["h"], S["w"], 1), dtype=np.float32)], axis=2)
    flat = np.ascontiguousarray(rgba).ravel()
    try:
        buf = gpu.types.Buffer('FLOAT', flat.size, flat)
    except Exception:
        buf = gpu.types.Buffer('FLOAT', flat.size, flat.tolist())
    S["tex"] = gpu.types.GPUTexture((S["w"], S["h"]), format='RGBA16F', data=buf)


def redraw():
    S["area"].tag_redraw()
    with override():
        bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=1)


def one_step(i, shot=None):
    t0 = time.perf_counter()
    set_orbit(i)
    rgb = capture()
    t1 = time.perf_counter()
    out = rgb if S["show_source"] else dream(rgb)
    t2 = time.perf_counter()
    show(out)
    t3 = time.perf_counter()
    redraw()
    t4 = time.perf_counter()
    if shot:
        with override():
            bpy.ops.screen.screenshot(filepath=shot)
    return {"capture": (t1 - t0) * 1000, "dream": (t2 - t1) * 1000, "to_texture": (t3 - t2) * 1000, "redraw": (t4 - t3) * 1000, "total": (t4 - t0) * 1000}


def med(rows, key):
    v = sorted(r[key] for r in rows)
    return round(v[len(v) // 2], 1)


def summary(rows):
    out = {k: med(rows, k) for k in ("capture", "dream", "to_texture", "redraw", "total")}
    out["pictures_per_second"] = round(1000.0 / out["total"], 1)
    out["slowest_ms"] = round(max(r["total"] for r in rows), 1)
    return out


def tick():
    try:
        return _tick()
    except Exception:
        note_error("tick " + S["phase"])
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
        R["region_px"] = [region.width, region.height]
        bpy.utils.register_class(DREAMER_LIVE_engine)
        build_scene(win.scene)
        win.scene.render.engine = "DREAMER_LIVE"
        S["space"].shading.type = 'RENDERED'
        S["space"].show_gizmo = True
        try:
            with override():
                bpy.ops.wm.tool_set_by_id(name="builtin.move")
        except Exception:
            pass
        S["sock"] = socket.create_connection(("127.0.0.1", PORT), timeout=20)
        S["sock"].setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for i in range(6):                     # warm up EEVEE and the worker's buffer
            one_step(0)
        S["phase"], S["i"], S["rows"] = "timed", 0, []
        save()
        return 0.2
    if ph == "timed":                          # the real speed: no screenshots, as fast as it goes
        for _ in range(10):
            S["rows"].append(one_step(S["i"]))
            S["i"] += 1
        if S["i"] >= ORBIT_STEPS:
            R["steps"]["live_loop_orbit"] = summary(S["rows"])
            S["show_source"] = True
            rows = [one_step(i) for i in range(20)]
            R["steps"]["same_loop_without_the_model"] = summary(rows)
            S["show_source"] = False
            for i in range(4):
                one_step(0)
            S["phase"], S["i"] = "record", 0
            save()
        return 0.01
    if ph == "record":                         # the same orbit again, one screenshot per step
        for _ in range(6):
            one_step(S["i"], os.path.join(FRAMES_DIR, "dream_%03d.png" % S["i"]))
            S["i"] += 1
        if S["i"] >= ORBIT_STEPS:
            S["show_source"] = True
            for i in (0, 15):
                one_step(i, os.path.join(FRAMES_DIR, "source_%03d.png" % i))
            S["show_source"] = False
            R["finished"] = True
            S["phase"] = "quit"
            save()
        return 0.01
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
