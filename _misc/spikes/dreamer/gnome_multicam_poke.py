"""Dreamer spike: from one dream camera to a ring of cameras, towards a scene that holds from any side.

Throwaway (not shipped).  Run in a window, with ComfyUI (FLUX.2 klein 4B) reachable:

    bforartists --factory-startup --enable-event-simulate --python gnome_multicam_poke.py -- <out_dir> <comfy_url> <dir with comfy_client.py> [views]

Second iteration of ``gnome_poke.py``.  What is new:

* **A ring of dream cameras** (6 by default, 60 degrees apart) instead of one.
* **Each new view is dreamed with what is already painted.**  Before dreaming view N the scene is
  captured from camera N showing the paint from the earlier views (mid-grey where nothing is painted
  yet); that picture goes to klein as a second reference next to the blockout capture.  Views are
  taken in the order 0, 1, 5, 2, 4, 3 so every new one overlaps painted surface on a side.
* **All views are blended on the surfaces with a visibility test.**  One material for everything:
  for every view it looks up the dream through that camera, checks against that camera's own depth
  picture whether this surface point was visible to it (so paint no longer goes through objects), and
  weights it by how squarely the surface faced that camera.  Still no UVs: it is a lookup, not a bake.
* **A backdrop dome** around the scene, part of the blockout, so the forest the model dreams behind
  the gnome lands on something and is there from the other side too.
* **Moss splats from three of the views**, only on surface that faces the view they were read from,
  with the colour converted for how splat files store it.

At the end the built scene is captured from 12 places that are **not** dream cameras, and from above.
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
VIEWS = int(ARGS[3]) if len(ARGS) > 3 else 6
os.makedirs(OUT, exist_ok=True)
sys.path.insert(0, COMFY_DIR)
SIZE = 1024
TARGET = Vector((0.0, 0.0, 1.55))
RING_R, RING_Z = 7.66, 3.0
S = {"phase": "wait", "k": 0}
R = {"size": SIZE, "views": VIEWS, "errors": [], "notes": [], "dreams": [], "order": []}

PARTS = [
    ("Hat", "red", (0.85, 0.05, 0.05, 1), "his tall pointed hat, carved stone almost hidden under thick green moss"),
    ("Head", "orange", (0.95, 0.45, 0.1, 1), "his round carved stone head, weathered grey stone with lichen"),
    ("Nose", "pink", (1.0, 0.35, 0.65, 1), "his big round stone nose, smooth worn grey stone"),
    ("Beard", "yellow", (0.95, 0.85, 0.1, 1), "his long carved stone beard with tufts of moss"),
    ("Body", "blue", (0.08, 0.2, 0.85, 1), "his stout carved stone body, grey stone with patches of moss"),
    ("Boots", "purple", (0.45, 0.1, 0.7, 1), "his chunky carved stone boots"),
    ("Stone", "teal", (0.05, 0.65, 0.65, 1), "a low boulder he sits on, covered in moss with tiny mushrooms"),
]
STYLE = "a stylised cartoon 3D illustration, hand-painted look, chunky shapes, soft green forest light"
SPLAT_ON = ("Hat", "Beard", "Body", "Stone", "Head")


def save():
    with open(os.path.join(OUT, "gnome_multicam_results.json"), "w", encoding="utf-8") as fh:
        json.dump(R, fh, indent=1)


def look_at(ob, loc, target):
    ob.location = loc
    ob.rotation_euler = (Vector(target) - Vector(loc)).to_track_quat('-Z', 'Y').to_euler()


def ring(deg, radius=RING_R, z=RING_Z):
    a = math.radians(deg - 59.4)                              # view 0 is where the first poke's camera stood
    return (math.cos(a) * radius, math.sin(a) * radius, z)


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
        me.transform(matrix)                                  # geometry in world space, object transform stays identity
        me.polygons.foreach_set("use_smooth", [smooth] * len(me.polygons))
        ob = bpy.data.objects.new(name, me)
        m = bpy.data.materials.new("Key " + name)
        m.use_nodes = True
        bsdf = next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
        bsdf.inputs["Base Color"].default_value = rgba
        bsdf.inputs["Roughness"].default_value = 0.7
        me.materials.append(m)
        ob["key_material"] = m.name
        scene.collection.objects.link(ob)
        return ob

    T, Sc, Rx = Matrix.Translation, Matrix.Diagonal, lambda deg: Matrix.Rotation(math.radians(deg), 4, 'X')
    cone = lambda r1, r2, d: (lambda bm: bmesh.ops.create_cone(bm, cap_ends=True, segments=64, radius1=r1, radius2=r2, depth=d))
    ball = lambda r: (lambda bm: bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=r))
    col = {n: c for n, _w, c, _p in PARTS}
    add("Floor", lambda bm: bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=11.0), Matrix.Identity(4), (0.42, 0.42, 0.42, 1), False)

    def dome(bm):
        bmesh.ops.create_uvsphere(bm, u_segments=64, v_segments=32, radius=10.5)
        bmesh.ops.reverse_faces(bm, faces=bm.faces)            # seen from inside
    add("Backdrop", dome, Matrix.Identity(4), (0.55, 0.75, 0.95, 1))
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
    cams = []
    for i in range(VIEWS):
        c = bpy.data.objects.new("DreamCam%d" % i, bpy.data.cameras.new("DreamCam%d" % i))
        scene.collection.objects.link(c)
        c.data.lens = 50
        look_at(c, ring(360.0 * i / VIEWS), TARGET)
        cams.append(c)
    view = bpy.data.objects.new("ViewCam", bpy.data.cameras.new("ViewCam"))
    scene.collection.objects.link(view)
    view.data.lens = 50
    look_at(view, ring(0), TARGET)
    scene.camera = view
    bpy.context.view_layer.update()
    S["cams"] = cams


def draw(cam, overlays):
    """One offscreen draw through ``cam``.  Returns (rgba bytes array, depth array, projection matrix)."""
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
                fb = gpu.state.active_framebuffer_get()
                buf = fb.read_color(0, 0, SIZE, SIZE, 4, 0, 'UBYTE')
                dep = fb.read_depth(0, 0, SIZE, SIZE)
        rgba = np.frombuffer(buf, dtype=np.uint8).reshape(SIZE, SIZE, 4).copy()
        depth = np.frombuffer(dep, dtype=np.float32).reshape(SIZE, SIZE).copy()
    finally:
        space.shading.type, space.overlay.show_overlays = old
        ofs.free()
    return rgba, depth, proj


def capture(cam, name):
    rgba, _d, _p = draw(cam, False)
    img = bpy.data.images.new("dreamer_capture", SIZE, SIZE, alpha=True)
    img.pixels.foreach_set((rgba.astype(np.float32) / 255.0).ravel())
    path = os.path.join(OUT, name + ".png")
    img.filepath_raw, img.file_format = path, 'PNG'
    img.save()
    bpy.data.images.remove(img)
    return open(path, "rb").read()


def depth_image(cam, i):
    """Distance along the camera's forward axis for every pixel, as a float image the shader can read.
    Drawn with overlays on: with them off the depth read back empty in earlier pokes (cause unknown)."""
    ov = S["space"].overlay
    keep = {}
    for name in ("show_extras", "show_floor", "show_axis_x", "show_axis_y", "show_cursor", "show_object_origins", "show_relationship_lines", "show_text"):
        if hasattr(ov, name):                                  # overlays stay on, but nothing that could draw into the depth
            keep[name] = getattr(ov, name)
            setattr(ov, name, False)
    try:
        _rgba, depth, proj = draw(cam, True)
    finally:
        for name, v in keep.items():
            setattr(ov, name, v)
    ndc = depth.astype(np.float64) * 2.0 - 1.0               # the convention the motion test found on this build
    dist = np.abs(proj[2][3] / np.minimum(-1e-9, ndc + proj[2][2]))     # both terms are negative for a perspective camera
    dist = np.where(depth >= 0.9999999, 1e4, dist)
    R.setdefault("depth_check", {})["cam%d" % i] = {"raw_min": float(depth.min()), "raw_max": float(depth.max()),
                                                    "distance_min": round(float(dist.min()), 3), "distance_median": round(float(np.median(dist)), 3)}
    img = bpy.data.images.new("DreamDepth%d" % i, SIZE, SIZE, alpha=False, float_buffer=True, is_data=True)
    px = np.zeros((SIZE, SIZE, 4), dtype=np.float32)
    px[..., 0] = px[..., 1] = px[..., 2] = dist              # all three, so the shader's colour-to-number step returns it unchanged
    px[..., 3] = 1.0
    img.pixels.foreach_set(px.ravel())
    img.pack()
    return img


def cam_frame(cam):
    m = cam.matrix_world
    rot = m.to_3x3()
    return m.translation.copy(), rot @ Vector((1, 0, 0)), rot @ Vector((0, 1, 0)), rot @ Vector((0, 0, -1)), cam.data.lens / cam.data.sensor_width


def blend_material(cams, colour_images, depth_images):
    """One material: every view's dream looked up through its camera, kept only where that camera saw
    this surface point, weighted by how squarely the surface faced it.  Grey where no view painted."""
    mat = bpy.data.materials.new("Dreamer Blend")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    N, L = nt.nodes.new, nt.links.new

    def fmath(op, a, b=None, clamp=False):
        n = N("ShaderNodeMath")
        n.operation, n.use_clamp = op, clamp
        for sock, v in zip(n.inputs, (a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                sock.default_value = v
            else:
                L(v, sock)
        return n.outputs[0]

    def vmath(op, a, b=None, scale=None):
        n = N("ShaderNodeVectorMath")
        n.operation = op
        for sock, v in zip(n.inputs, (a, b)):
            if v is None:
                continue
            if isinstance(v, Vector):
                sock.default_value = v
            else:
                L(v, sock)
        if scale is not None:
            L(scale, n.inputs["Scale"])
        return n

    geo = N("ShaderNodeNewGeometry")
    total_c, total_w, switches = None, None, []
    for cam, cimg, dimg in zip(cams, colour_images, depth_images):
        pos, right, up, fwd, k = cam_frame(cam)
        rel = vmath('SUBTRACT', geo.outputs["Position"], pos).outputs["Vector"]
        x = vmath('DOT_PRODUCT', rel, right).outputs["Value"]
        y = vmath('DOT_PRODUCT', rel, up).outputs["Value"]
        z = vmath('DOT_PRODUCT', rel, fwd).outputs["Value"]
        u = fmath('ADD', fmath('MULTIPLY', fmath('DIVIDE', x, z), k), 0.5)
        v = fmath('ADD', fmath('MULTIPLY', fmath('DIVIDE', y, z), k), 0.5)
        uv = N("ShaderNodeCombineXYZ")
        L(u, uv.inputs[0])
        L(v, uv.inputs[1])
        ctex, dtex = N("ShaderNodeTexImage"), N("ShaderNodeTexImage")
        ctex.image, dtex.image = cimg, dimg
        ctex.extension = dtex.extension = 'EXTEND'
        dtex.interpolation = 'Closest'
        L(uv.outputs[0], ctex.inputs["Vector"])
        L(uv.outputs[0], dtex.inputs["Vector"])
        seen = fmath('LESS_THAN', fmath('SUBTRACT', z, dtex.outputs["Color"]), 0.06)      # not behind what this camera saw
        inside = fmath('MULTIPLY', fmath('MULTIPLY', fmath('GREATER_THAN', u, 0.004), fmath('LESS_THAN', u, 0.996)),
                       fmath('MULTIPLY', fmath('GREATER_THAN', v, 0.004), fmath('LESS_THAN', v, 0.996)))
        # rel points away from the camera, so "facing" is the negative dot with the normal
        facing = fmath('MULTIPLY', vmath('DOT_PRODUCT', geo.outputs["Normal"], vmath('NORMALIZE', rel).outputs["Vector"]).outputs["Value"], -1.0, clamp=True)
        sharp = fmath('POWER', facing, 3.0)
        on = N("ShaderNodeValue")                               # 0 until this view has been dreamed
        on.outputs[0].default_value = 0.0
        on.label = "view %d on" % len(switches)
        switches.append(on)
        w = fmath('MULTIPLY', fmath('MULTIPLY', fmath('MULTIPLY', sharp, seen), inside), on.outputs[0])
        wc = vmath('SCALE', ctex.outputs["Color"], scale=w).outputs["Vector"]
        total_c = wc if total_c is None else vmath('ADD', total_c, wc).outputs["Vector"]
        total_w = w if total_w is None else fmath('ADD', total_w, w)
    avg = vmath('SCALE', total_c, scale=fmath('DIVIDE', 1.0, fmath('MAXIMUM', total_w, 1e-5))).outputs["Vector"]
    mix = N("ShaderNodeMix")
    mix.data_type = 'RGBA'
    L(fmath('GREATER_THAN', total_w, 0.002), mix.inputs["Factor"])
    a_in = next(s for s in mix.inputs if s.name == "A" and s.type == 'RGBA')
    b_in = next(s for s in mix.inputs if s.name == "B" and s.type == 'RGBA')
    a_in.default_value = (0.216, 0.216, 0.216, 1.0)             # mid-grey on screen: "not painted yet"
    L(avg, b_in)
    em = N("ShaderNodeEmission")
    L(next(s for s in mix.outputs if s.type == 'RGBA'), em.inputs["Color"])
    out = N("ShaderNodeOutputMaterial")
    L(em.outputs[0], out.inputs["Surface"])
    return mat, switches


def use_material(scene, which):
    for ob in scene.objects:
        if ob.type == 'MESH':
            ob.data.materials[0] = S["blend"] if which == "blend" else bpy.data.materials[ob["key_material"]]
    bpy.context.view_layer.update()


def prompt(second):
    parts = []
    if second:
        parts.append("Image 1 is a 3D blockout in flat key colours. Image 2 is the finished painting of this exact view; "
                     "flat mid-grey areas in it are not painted yet. Paint image 1 as %s, with exactly the look, colours, "
                     "light and background of image 2, and fill the grey areas to match." % STYLE)
    else:
        parts.append("Redraw this picture as %s." % STYLE)
    parts.append("It is a garden gnome statue carved from weathered grey stone, sitting on a boulder in a forest clearing, overgrown with moss.")
    for _n, word, _c, text in PARTS:
        parts.append("The %s object is %s." % (word, text))
    parts.append("The grey ground is forest floor with short grass and fallen leaves. The pale blue surroundings are a misty forest of tall trees.")
    parts.append("Do not keep the flat key colours. Keep every object's position, size and shape exactly; add no new objects.")
    return " ".join(parts)


def moss_group(image, cam, index):
    """Moss where this view's dream is green, on surface facing this view, as native Gaussian splats."""
    pos, right, up, fwd, k = cam_frame(cam)
    ng = bpy.data.node_groups.new("Dreamer Moss Splats %d" % index, "GeometryNodeTree")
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
        n.operation, n.use_clamp = op, clamp
        for sock, v in zip(n.inputs, (a, b)):
            if v is None:
                continue
            if isinstance(v, (int, float)):
                sock.default_value = v
            else:
                L(v, sock)
        return n.outputs[0]

    rel = vmath('SUBTRACT', N("GeometryNodeInputPosition").outputs[0], pos).outputs["Vector"]
    x = vmath('DOT_PRODUCT', rel, right).outputs["Value"]
    y = vmath('DOT_PRODUCT', rel, up).outputs["Value"]
    z = vmath('DOT_PRODUCT', rel, fwd).outputs["Value"]
    uv = N("ShaderNodeCombineXYZ")
    L(fmath('ADD', fmath('MULTIPLY', fmath('DIVIDE', x, z), k), 0.5), uv.inputs[0])
    L(fmath('ADD', fmath('MULTIPLY', fmath('DIVIDE', y, z), k), 0.5), uv.inputs[1])
    tex = N("GeometryNodeImageTexture")
    tex.inputs["Image"].default_value = image
    try:
        tex.extension = 'EXTEND'
    except Exception:
        pass
    L(uv.outputs[0], tex.inputs["Vector"])
    rgb = N("FunctionNodeSeparateColor")
    L(tex.outputs["Color"], rgb.inputs[0])
    green = fmath('MULTIPLY', fmath('SUBTRACT', rgb.outputs["Green"], fmath('MAXIMUM', rgb.outputs["Red"], rgb.outputs["Blue"])), 9.0, clamp=True)
    facing = fmath('MULTIPLY', vmath('DOT_PRODUCT', N("GeometryNodeInputNormal").outputs[0], vmath('NORMALIZE', rel).outputs["Vector"]).outputs["Value"], -1.0)
    front = fmath('GREATER_THAN', facing, 0.45)                 # only surface that looks at this camera: no rim, no back side
    dist = N("GeometryNodeDistributePointsOnFaces")
    dist.distribute_method = 'RANDOM'
    L(gin.outputs[0], dist.inputs["Mesh"])
    L(fmath('MULTIPLY', fmath('MULTIPLY', green, front), 7000.0), dist.inputs["Density"])
    dist.inputs["Seed"].default_value = index

    def store(geo, name, data_type, value):
        n = N("GeometryNodeStoreNamedAttribute")
        n.data_type, n.domain = data_type, 'POINT'
        n.inputs["Name"].default_value = name
        L(geo, n.inputs["Geometry"])
        L(value, next(s for s in n.inputs if s.name == "Value" and s.enabled))
        return n.outputs["Geometry"]

    colour = N("FunctionNodeCombineColor")
    for c in ("Red", "Green", "Blue"):
        # the texture gives scene-linear values; splat files hold display values, as the constant
        # spherical-harmonic term: shown = 0.5 + 0.2821 * stored
        display = fmath('POWER', fmath('MAXIMUM', rgb.outputs[c], 0.0), 1.0 / 2.2)
        L(fmath('DIVIDE', fmath('SUBTRACT', display, 0.5), 0.28209), colour.inputs[c])
    colour.inputs["Alpha"].default_value = 0.8
    geo = store(dist.outputs["Points"], "radiance:base", 'FLOAT_COLOR', colour.outputs[0])
    geo = store(geo, "rotation", 'QUATERNION', dist.outputs["Rotation"])
    rnd = N("FunctionNodeRandomValue")
    rnd.data_type = 'FLOAT'
    out_val = next(s for s in rnd.outputs if s.enabled)
    for s in rnd.inputs:
        if s.enabled and s.name == "Min":
            s.default_value = 0.6
        if s.enabled and s.name == "Max":
            s.default_value = 1.6
    size = vmath('SCALE', Vector((0.014, 0.014, 0.03)))
    L(out_val, size.inputs["Scale"])
    geo = store(geo, "scale", 'FLOAT_VECTOR', size.outputs["Vector"])
    lift = vmath('SCALE', dist.outputs["Normal"])
    L(fmath('MULTIPLY', out_val, 0.016), lift.inputs["Scale"])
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


def turntable(tag):
    view = S["win"].scene.objects["ViewCam"]
    for i in range(12):
        look_at(view, ring(i * 30.0 + 15.0), TARGET)          # 15, 45, 75 ...: never where a dream camera stands (with 6 views)
        bpy.context.view_layer.update()
        capture(view, "%s_%02d" % (tag, i))
    look_at(view, ring(20.0, radius=4.2, z=6.2), TARGET)
    bpy.context.view_layer.update()
    capture(view, "%s_high" % tag)
    look_at(view, ring(0), TARGET)
    bpy.context.view_layer.update()


def order():
    out, lo, hi = [0], 1, VIEWS - 1
    while lo <= hi:
        out.append(lo)
        if hi != lo:
            out.append(hi)
        lo, hi = lo + 1, hi - 1
    return out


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
            S["phase"] = "prepare"
            return 0.6
        if ph == "prepare":
            cams = S["cams"]
            S["blockouts"] = [capture(c, "blockout_%d" % i) for i, c in enumerate(cams)]
            depths = [depth_image(c, i) for i, c in enumerate(cams)]
            grey = []
            for i in range(VIEWS):
                img = bpy.data.images.new("Dream%d" % i, SIZE, SIZE, alpha=False)
                grey.append(img)
            S["dream_images"] = grey
            S["blend"], S["switches"] = blend_material(cams, grey, depths)
            S["order"] = order()
            R["order"] = S["order"]
            from comfy_client import ComfyClient
            S["client"] = ComfyClient(URL, timeout=600.0)
            save()
            S["phase"] = "dream"
            return 0.3
        if ph == "dream":
            from round_trip_real import timed_job
            from object_mask_round_trip import build as klein
            i = S["order"][S["k"]]
            cam = S["cams"][i]
            uploads = {"dreamer_a.png": S["blockouts"][i]}
            second = S["k"] > 0
            if second:
                use_material(scene, "blend")                  # what the earlier views already painted, seen from here
                uploads["dreamer_b.png"] = capture(cam, "anchor_%d" % i)
            text = prompt(second)
            t0 = time.perf_counter()
            data, _t = timed_job(S["client"], klein("flux-2-klein-4b-fp8.safetensors", 4, 7, sorted(uploads), SIZE, SIZE, text), uploads)
            ms = (time.perf_counter() - t0) * 1000.0
            path = os.path.join(OUT, "dream_%d.png" % i)
            with open(path, "wb") as fh:
                fh.write(data)
            img = S["dream_images"][i]
            img.filepath = path
            img.source = 'FILE'
            img.reload()
            img.pack()
            S["switches"][i].outputs[0].default_value = 1.0
            R["dreams"].append({"view": i, "with_anchor": second, "ms": round(ms, 1)})
            R.setdefault("prompts", {})["with_anchor" if second else "first"] = text
            save()
            S["k"] += 1
            if S["k"] >= VIEWS:
                use_material(scene, "blend")
                S["phase"] = "shots"
            return 0.3
        if ph == "shots":
            turntable("built")
            save()
            S["phase"] = "splats"
            return 0.3
        if ph == "splats":
            try:
                picks = sorted(set([0, VIEWS // 3, (2 * VIEWS) // 3]))
                for n, i in enumerate(picks):
                    ng = moss_group(S["dream_images"][i], S["cams"][i], i)
                    for name in SPLAT_ON:
                        mod = scene.objects[name].modifiers.new("Dreamer Moss %d" % i, 'NODES')
                        mod.node_group = ng
                bpy.context.view_layer.update()
                deps = bpy.context.evaluated_depsgraph_get()
                info = {}
                for name in SPLAT_ON:
                    try:
                        gs = scene.objects[name].evaluated_get(deps).evaluated_geometry()   # keep it alive while reading
                        pc = gs.pointcloud
                        info[name] = None if pc is None else len(pc.points)
                    except Exception as exc:
                        info[name] = "could not read: %r" % (exc,)
                R["splat_points"] = info
                R["splat_views"] = picks
                turntable("built_moss")
            except Exception:
                R["errors"].append("splats: " + traceback.format_exc()[-1500:])
            save()
            S["phase"] = "window"
            return 0.3
        if ph == "window":
            win = S["win"]
            S["space"].shading.type = 'MATERIAL'
            S["space"].overlay.show_overlays = True
            with bpy.context.temp_override(window=win, screen=win.screen, area=S["area"], region=S["region"]):
                bpy.ops.view3d.view_camera()
                bpy.ops.wm.redraw_timer(type='DRAW_WIN_SWAP', iterations=4)
                bpy.ops.screen.screenshot(filepath=os.path.join(OUT, "multicam_window.png"))
            bpy.ops.wm.save_as_mainfile(filepath=os.path.join(OUT, "gnome_multicam.blend"))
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
