"""Dreamer spike: blockout -> dream -> back into the scene (projection, and moss as surface-bound Gaussian splats).

Throwaway (not shipped).  Run in a window, with ComfyUI (FLUX.2 klein 4B) reachable:

    bforartists --factory-startup --enable-event-simulate --python gnome_poke.py -- <out_dir> <comfy_url> <dir with comfy_client.py>

1. Builds a gnome blockout from primitives, each in a flat key colour, with a fixed "dream camera".
2. Captures the camera frame as EEVEE draws it (1024 x 1024) and sends it to klein with one prompt
   that names each key colour ("3D to dream").
3. Puts the dream back on the blockout: every material becomes "the dream projected from the dream
   camera" (camera-space projection in the shader, no UVs needed).  Looks identical from the dream
   camera; from elsewhere it shows what a single view can and cannot give.
4. Adds a Geometry Nodes layer on the gnome: points scattered on the surface **only where the dream
   is green**, pushed out a little along the normal, coloured from the dream, and turned into
   Blender's native Gaussian-splat point cloud type.  They are generated from the mesh, so they
   follow it when it moves or deforms.
5. Captures everything from the dream camera and from three other angles, and saves the .blend.

Splat attributes were found by importing a small 3DGS .ply into Bforartists 5.3.1 and listing what
arrived: ``radiance:base`` (4 floats: colour and opacity), ``scale`` (vector), ``rotation`` (quaternion).
The colour is kept the way such files store it (shown colour = 0.5 + 0.2821 * value): a first run
that stored plain colours came out pale grey.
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
from mathutils import Matrix, Vector

ARGS = sys.argv[sys.argv.index("--") + 1:]
OUT, URL, COMFY_DIR = ARGS[0], ARGS[1], ARGS[2]
os.makedirs(OUT, exist_ok=True)
sys.path.insert(0, COMFY_DIR)
SIZE = 1024
TARGET = Vector((0.0, 0.0, 1.55))
S = {"phase": "wait"}
R = {"size": SIZE, "errors": [], "notes": [], "views": []}

# name, key colour word, rgba, what it should become
PARTS = [
    ("Hat", "red", (0.85, 0.05, 0.05, 1), "his tall pointed hat, carved stone almost hidden under thick green moss"),
    ("Head", "orange", (0.95, 0.45, 0.1, 1), "his round carved stone face, weathered grey stone with lichen"),
    ("Nose", "pink", (1.0, 0.35, 0.65, 1), "his big round stone nose, smooth worn grey stone"),
    ("Beard", "yellow", (0.95, 0.85, 0.1, 1), "his long carved stone beard with tufts of moss"),
    ("Body", "blue", (0.08, 0.2, 0.85, 1), "his stout carved stone body, grey stone with patches of moss"),
    ("Boots", "purple", (0.45, 0.1, 0.7, 1), "his chunky carved stone boots"),
    ("Stone", "teal", (0.05, 0.65, 0.65, 1), "a boulder he sits on, covered in moss with tiny mushrooms"),
]
STYLE = "a stylised cartoon 3D illustration, hand-painted look, chunky shapes, soft green forest light"
SPLAT_ON = ("Hat", "Beard", "Body", "Stone", "Head")


def save():
    with open(os.path.join(OUT, "gnome_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)


def look_at(ob, loc, target):
    ob.location = loc
    ob.rotation_euler = (Vector(target) - Vector(loc)).to_track_quat('-Z', 'Y').to_euler()


def build(scene):
    for ob in list(scene.objects):
        if ob.type in {'MESH', 'CAMERA'}:
            bpy.data.objects.remove(ob)

    def add(name, make, matrix, rgba, smooth=True):
        bm = bmesh.new()
        make(bm)
        me = bpy.data.meshes.new(name)
        bm.to_mesh(me)
        bm.free()
        me.transform(matrix)                               # geometry sits in world space, object transform stays identity
        me.polygons.foreach_set("use_smooth", [smooth] * len(me.polygons))
        ob = bpy.data.objects.new(name, me)
        m = bpy.data.materials.new(name)
        m.use_nodes = True
        bsdf = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Roughness"].default_value = 0.7
        me.materials.append(m)
        scene.collection.objects.link(ob)
        return ob

    T, Sc, Rx = Matrix.Translation, Matrix.Diagonal, lambda deg: Matrix.Rotation(math.radians(deg), 4, 'X')
    cone = lambda r1, r2, d: (lambda bm: bmesh.ops.create_cone(bm, cap_ends=True, segments=64, radius1=r1, radius2=r2, depth=d))
    ball = lambda r: (lambda bm: bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=r))
    col = {n: c for n, _w, c, _p in PARTS}
    add("Floor", lambda bm: bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=9.0), Matrix.Identity(4), (0.42, 0.42, 0.42, 1), False)
    add("Stone", lambda bm: bmesh.ops.create_icosphere(bm, subdivisions=4, radius=1.0), T((0, 0.1, 0.42)) @ Sc((1.25, 1.05, 0.55, 1)), col["Stone"])
    add("Body", cone(0.58, 0.36, 0.95), T((0, 0, 1.38)), col["Body"])
    add("Head", ball(0.40), T((0, -0.02, 2.02)), col["Head"])
    add("Nose", ball(0.15), T((0, -0.42, 1.98)), col["Nose"])
    add("Beard", cone(0.36, 0.03, 0.85), T((0, -0.36, 1.52)) @ Rx(200), col["Beard"])
    add("Hat", cone(0.50, 0.0, 1.35), T((0, 0.03, 2.92)) @ Rx(-6), col["Hat"])

    def boots(bm):
        for x in (-0.27, 0.27):
            geom = bmesh.ops.create_uvsphere(bm, u_segments=32, v_segments=16, radius=0.2)
            bmesh.ops.transform(bm, matrix=T((x, -0.62, 0.98)) @ Sc((1.0, 1.5, 0.8, 1)), verts=geom["verts"])
    add("Boots", boots, Matrix.Identity(4), col["Boots"])

    scene.view_settings.view_transform = 'Standard'
    scene.render.resolution_x = scene.render.resolution_y = SIZE
    dream = bpy.data.objects.new("DreamCam", bpy.data.cameras.new("DreamCam"))
    view = bpy.data.objects.new("ViewCam", bpy.data.cameras.new("ViewCam"))
    for c in (dream, view):
        scene.collection.objects.link(c)
        c.data.lens = 50
    look_at(dream, (3.9, -6.6, 3.0), TARGET)
    look_at(view, (3.9, -6.6, 3.0), TARGET)
    scene.camera = view
    bpy.context.view_layer.update()


def capture(cam, name, overlays=False):
    """The camera's frame as EEVEE draws it.  Saves a PNG, returns its bytes."""
    win, space, scene = S["win"], S["space"], S["win"].scene
    deps = bpy.context.evaluated_depsgraph_get()
    view = cam.matrix_world.inverted()
    proj = cam.calc_matrix_camera(deps, x=SIZE, y=SIZE)
    ofs = gpu.types.GPUOffScreen(SIZE, SIZE)
    old = (space.shading.type, space.overlay.show_overlays)
    space.shading.type = 'MATERIAL'
    space.overlay.show_overlays = overlays
    try:
        with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
            for _ in range(4):
                with ofs.bind():
                    gpu.state.active_framebuffer_get().clear(color=(0.0, 0.0, 0.0, 1.0), depth=1.0)
                ofs.draw_view3d(scene, win.view_layer, space, S["region"], view, proj, do_color_management=True)
            with ofs.bind():
                buf = gpu.state.active_framebuffer_get().read_color(0, 0, SIZE, SIZE, 4, 0, 'UBYTE')
    finally:
        space.shading.type, space.overlay.show_overlays = old
        ofs.free()
    arr = np.frombuffer(buf, dtype=np.uint8).reshape(SIZE, SIZE, 4)
    img = bpy.data.images.new("dreamer_capture", SIZE, SIZE, alpha=True)
    img.pixels.foreach_set((arr.astype(np.float32) / 255.0).ravel())
    path = os.path.join(OUT, name + ".png")
    img.filepath_raw, img.file_format = path, 'PNG'
    img.save()
    bpy.data.images.remove(img)
    return open(path, "rb").read()


def prompt():
    parts = ["Redraw this picture as %s." % STYLE,
             "It is a garden gnome statue carved from weathered grey stone, sitting on a boulder in a forest, overgrown with moss."]
    for _n, word, _c, text in PARTS:
        parts.append("The %s object is %s." % (word, text))
    parts.append("The grey ground is forest floor with short grass and fallen leaves.")
    parts.append("Do not keep the flat key colours. Keep every object's position, size and shape exactly.")
    return " ".join(parts)


def cam_frame(cam):
    """Dream camera as plain numbers: position, right, up, forward, and the projection factor."""
    m = cam.matrix_world
    rot = m.to_3x3()
    k = cam.data.lens / cam.data.sensor_width              # square picture, sensor fit AUTO
    return m.translation.copy(), rot @ Vector((1, 0, 0)), rot @ Vector((0, 1, 0)), rot @ Vector((0, 0, -1)), k


def projection_material(mat, image, cam):
    """Emission = the dream, projected from the dream camera (camera-space coordinates in the shader)."""
    nt = mat.node_tree
    nt.nodes.clear()
    N, L = nt.nodes.new, nt.links.new
    tc = N("ShaderNodeTexCoord")
    tc.object = cam
    sep = N("ShaderNodeSeparateXYZ")
    L(tc.outputs["Object"], sep.inputs[0])
    k = cam.data.lens / cam.data.sensor_width

    def math_node(op, a, b):
        n = N("ShaderNodeMath")
        n.operation = op
        for sock, v in zip(n.inputs, (a, b)):
            if isinstance(v, (int, float)):
                sock.default_value = v
            else:
                L(v, sock)
        return n.outputs[0]

    depth = math_node('MULTIPLY', sep.outputs["Z"], -1.0)
    u = math_node('ADD', math_node('MULTIPLY', math_node('DIVIDE', sep.outputs["X"], depth), k), 0.5)
    v = math_node('ADD', math_node('MULTIPLY', math_node('DIVIDE', sep.outputs["Y"], depth), k), 0.5)
    comb = N("ShaderNodeCombineXYZ")
    L(u, comb.inputs[0])
    L(v, comb.inputs[1])
    tex = N("ShaderNodeTexImage")
    tex.image = image
    tex.extension = 'EXTEND'
    L(comb.outputs[0], tex.inputs["Vector"])
    em = N("ShaderNodeEmission")
    L(tex.outputs["Color"], em.inputs["Color"])
    out = N("ShaderNodeOutputMaterial")
    L(em.outputs[0], out.inputs["Surface"])


def moss_group(image, cam):
    """Geometry Nodes: moss points where the dream is green, as native Gaussian splats, joined to the mesh."""
    pos, right, up, fwd, k = cam_frame(cam)
    ng = bpy.data.node_groups.new("Dreamer Moss Splats", "GeometryNodeTree")
    ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    N, L = ng.nodes.new, ng.links.new
    gin, gout = N("NodeGroupInput"), N("NodeGroupOutput")

    def vmath(op, a, b=None):
        n = N("ShaderNodeVectorMath")
        n.operation = op
        for sock, v in zip(n.inputs, (a, b)):
            if v is None:
                continue
            if isinstance(v, Vector):
                sock.default_value = v
            else:
                L(v, sock)
        return n

    def fmath(op, a, b=None, clamp=False):
        n = N("ShaderNodeMath")
        n.operation = op
        n.use_clamp = clamp
        for sock, v in zip(n.inputs, (a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                sock.default_value = v
            else:
                L(v, sock)
        return n.outputs[0]

    # where does this surface point land in the dream?  (the mesh is in world space already)
    rel = vmath('SUBTRACT', N("GeometryNodeInputPosition").outputs[0], pos).outputs["Vector"]
    x = vmath('DOT_PRODUCT', rel, right).outputs["Value"]
    y = vmath('DOT_PRODUCT', rel, up).outputs["Value"]
    z = vmath('DOT_PRODUCT', rel, fwd).outputs["Value"]
    u = fmath('ADD', fmath('MULTIPLY', fmath('DIVIDE', x, z), k), 0.5)
    v = fmath('ADD', fmath('MULTIPLY', fmath('DIVIDE', y, z), k), 0.5)
    uv = N("ShaderNodeCombineXYZ")
    L(u, uv.inputs[0])
    L(v, uv.inputs[1])
    tex = N("GeometryNodeImageTexture")
    tex.inputs["Image"].default_value = image
    try:
        tex.extension = 'EXTEND'
    except Exception:
        pass
    L(uv.outputs[0], tex.inputs["Vector"])
    rgb = N("FunctionNodeSeparateColor")
    L(tex.outputs["Color"], rgb.inputs[0])
    # "how mossy is the dream here": green well above red and blue
    green = fmath('MULTIPLY', fmath('SUBTRACT', rgb.outputs["Green"], fmath('MAXIMUM', rgb.outputs["Red"], rgb.outputs["Blue"])), 9.0, clamp=True)

    dist = N("GeometryNodeDistributePointsOnFaces")
    dist.distribute_method = 'RANDOM'
    L(gin.outputs[0], dist.inputs["Mesh"])
    L(fmath('MULTIPLY', green, 9000.0), dist.inputs["Density"])   # points per square metre, zero where the dream is not green

    def store(geo, name, data_type, value):
        n = N("GeometryNodeStoreNamedAttribute")
        n.data_type = data_type
        n.domain = 'POINT'
        n.inputs["Name"].default_value = name
        L(geo, n.inputs["Geometry"])
        sock = next(s for s in n.inputs if s.name == "Value" and s.enabled)
        if hasattr(value, "is_output"):
            L(value, sock)
        else:
            sock.default_value = value
        return n.outputs["Geometry"]

    colour = N("FunctionNodeCombineColor")                       # colour from the dream, opacity in alpha
    for c in ("Red", "Green", "Blue"):                           # stored as the constant spherical-harmonic term: shown colour = 0.5 + 0.2821 * value
        L(fmath('DIVIDE', fmath('SUBTRACT', rgb.outputs[c], 0.5), 0.28209), colour.inputs[c])
    colour.inputs["Alpha"].default_value = 0.85
    geo = dist.outputs["Points"]
    radiance_type = 'FLOAT_COLOR'
    geo = store(geo, "radiance:base", radiance_type, colour.outputs[0])
    geo = store(geo, "rotation", 'QUATERNION', dist.outputs["Rotation"])
    rnd = N("FunctionNodeRandomValue")
    rnd.data_type = 'FLOAT'
    out_val = next(s for s in rnd.outputs if s.enabled)
    for s in rnd.inputs:
        if s.enabled and s.name == "Min":
            s.default_value = 0.6
        if s.enabled and s.name == "Max":
            s.default_value = 1.6
    size = vmath('SCALE', Vector((0.016, 0.016, 0.034)))          # a little taller than wide: tufts standing on the surface
    L(out_val, size.inputs["Scale"])
    geo = store(geo, "scale", 'FLOAT_VECTOR', size.outputs["Vector"])
    lift = vmath('SCALE', dist.outputs["Normal"])
    L(fmath('MULTIPLY', out_val, 0.018), lift.inputs["Scale"])
    setp = N("GeometryNodeSetPosition")
    L(geo, setp.inputs["Geometry"])
    L(lift.outputs["Vector"], setp.inputs["Offset"])
    kind = N("GeometryNodePointsSetType")
    kind.inputs["Type"].default_value = "3D Gaussian Splat"
    L(setp.outputs["Geometry"], kind.inputs["Points"])
    join = N("GeometryNodeJoinGeometry")
    L(gin.outputs[0], join.inputs[0])
    L(kind.outputs[0], join.inputs[0])
    L(join.outputs[0], gout.inputs[0])
    return ng


def shots(tag):
    """From the dream camera and from three other places."""
    view = S["win"].scene.objects["ViewCam"]
    places = [("dream_camera", (3.9, -6.6, 3.0)), ("left_40", (-1.1, -7.5, 3.0)), ("right_45", (7.5, -1.6, 3.0)), ("high_close", (2.2, -3.6, 4.6))]
    for name, loc in places:
        look_at(view, loc, TARGET)
        bpy.context.view_layer.update()
        capture(view, "%s_%s" % (tag, name))
        R["views"].append("%s_%s.png" % (tag, name))
    look_at(view, places[0][1], TARGET)
    bpy.context.view_layer.update()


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
            build(win.scene)
            S["phase"] = "dream"
            return 0.6
        if ph == "dream":
            from comfy_client import ComfyClient
            from round_trip_real import timed_job
            from object_mask_round_trip import build as klein
            cam = scene.objects["DreamCam"]
            src = capture(cam, "gnome_blockout")
            scene.objects["Floor"].hide_viewport = True           # the same frame without the floor: a mask of the gnome
            bpy.context.view_layer.update()
            capture(cam, "gnome_blockout_no_floor")
            scene.objects["Floor"].hide_viewport = False
            bpy.context.view_layer.update()
            R["prompt"] = prompt()
            client = ComfyClient(URL, timeout=600.0)
            t0 = time.perf_counter()
            data, _t = timed_job(client, klein("flux-2-klein-4b-fp8.safetensors", 4, 7, ["dreamer_gnome.png"], SIZE, SIZE, R["prompt"]), {"dreamer_gnome.png": src})
            R["dream_ms_including_model_load"] = round((time.perf_counter() - t0) * 1000.0, 1)
            with open(os.path.join(OUT, "gnome_dream.png"), "wb") as fh:
                fh.write(data)
            save()
            S["phase"] = "project"
            return 0.3
        if ph == "project":
            img = bpy.data.images.load(os.path.join(OUT, "gnome_dream.png"))
            img.pack()
            S["dream"] = img
            cam = scene.objects["DreamCam"]
            for ob in scene.objects:
                if ob.type == 'MESH':
                    projection_material(ob.data.materials[0], img, cam)
            bpy.context.view_layer.update()
            S["phase"] = "shots1"
            return 0.6
        if ph == "shots1":
            shots("gnome_projected")
            save()
            S["phase"] = "splats"
            return 0.3
        if ph == "splats":
            try:
                ng = moss_group(S["dream"], scene.objects["DreamCam"])
                for name in SPLAT_ON:
                    mod = scene.objects[name].modifiers.new("Dreamer Moss", 'NODES')
                    mod.node_group = ng
                bpy.context.view_layer.update()
                deps = bpy.context.evaluated_depsgraph_get()
                info = {}
                for name in SPLAT_ON:
                    try:
                        gs = scene.objects[name].evaluated_get(deps).evaluated_geometry()
                        pc = gs.pointcloud
                        info[name] = None if pc is None else {"points": len(pc.points), "type": pc.type,
                                                             "attributes": {a.name: a.data_type for a in pc.attributes}}
                    except Exception as exc:
                        info[name] = "could not read: %r" % (exc,)
                R["splats"] = info
            except Exception:
                R["errors"].append("splats: " + traceback.format_exc()[-1500:])
            save()
            S["phase"] = "shots2"
            return 0.8
        if ph == "shots2":
            shots("gnome_moss_splats")
            S["phase"] = "moved"
            return 0.3
        if ph == "moved":                                      # tilt the hat: do the splats follow the mesh?
            try:
                hat = scene.objects["Hat"]
                pivot = Matrix.Translation((0.0, 0.03, 2.25))        # tilt the hat about its base, as an animator would
                hat.matrix_world = pivot @ Matrix.Rotation(math.radians(28), 4, 'Y') @ pivot.inverted()
                bpy.context.view_layer.update()
                R["notes"].append("the hat object was tilted 28 degrees about its base. The moss is generated in the hat's own space, "
                                  "so it should stay on the same spots; the projected picture is in world space, so it slides on the hat")
                shots("gnome_hat_tilted")
            except Exception:
                R["errors"].append("moved: " + traceback.format_exc()[-1200:])
            S["phase"] = "window"
            return 0.3
        if ph == "window":
            win = S["win"]
            S["space"].shading.type = 'MATERIAL'
            S["space"].overlay.show_overlays = True
            bpy.context.view_layer.objects.active = scene.objects["Hat"]
            scene.objects["Hat"].select_set(True)
            with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
                bpy.ops.view3d.view_camera()
                bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=4)
                bpy.ops.screen.screenshot(filepath=os.path.join(OUT, "gnome_window.png"))
            bpy.ops.wm.save_as_mainfile(filepath=os.path.join(OUT, "gnome.blend"))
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
