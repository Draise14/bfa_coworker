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
5. Hides the blockout parts that were replaced, and lets every thing rest on the floor or on the
   thing under it.
6. Second round: a copy of every splat as plain **lit points** (a diffuse surface under a sun, so
   shadows are cast and received), the **forest as a set** (a splat of the dream without gnome and
   boulder), and the **hybrid**: a generated mesh of the gnome (``"kind": "mesh"``) registered the
   same way, with moss as splats scattered where the mesh's own colour is green.
7. Optional (``"bind"`` in the manifest): the generated splat is stuck to the blockout it replaced,
   and the blockout is posed (hat tilted, head turned) to see the splat follow.
8. Screenshots of the window for each combination, saves the .blend.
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


BASE_SPLAT = np.array([[1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [0.0, -1.0, 0.0]])     # the generator's files are Y-down: x -> right, z -> away, -y -> up
BASE_MESH = np.eye(3)                                                           # a glTF import is already Z-up


def rotations(base):
    """Upright turns, every 5 degrees.

    A first run tried the 24 axis-to-axis turns and scored them by outline alone: the gnome came out
    upright but in profile, and the boulder upside down.  The generator does not put the input view
    on an axis, so the turn about the up axis has to be searched finely, and "which way is up" is
    taken as known.
    """
    out = []
    for deg in range(0, 360, 5):
        a = math.radians(deg)
        yaw = np.array([[math.cos(a), -math.sin(a), 0.0], [math.sin(a), math.cos(a), 0.0], [0.0, 0.0, 1.0]])
        out.append((deg, yaw @ base))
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


def import_mesh(name, path):
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=path)
    new = [o for o in bpy.data.objects if o not in before]
    ob = max((o for o in new if o.type == 'MESH'), key=lambda o: len(o.data.vertices))
    world = ob.matrix_world.copy()
    ob.parent = None
    ob.data.transform(world)
    ob.matrix_world = Matrix.Identity(4)
    for o in new:
        if o is not ob:
            bpy.data.objects.remove(o)
    ob.name = "Dream_" + name
    return ob


def sample(ob, name):
    """Up to 30,000 points of an object in its own space, with the colour each one shows (or None)."""
    C = None
    if ob.type == 'MESH':
        me = ob.data
        n = len(me.vertices)
        P = np.empty(n * 3, dtype=np.float32)
        me.vertices.foreach_get("co", P)
        P = P.reshape(n, 3).astype(np.float64)
        keep = np.ones(n, dtype=bool)
        if me.color_attributes:
            ca = me.color_attributes[0]
            c4 = np.empty(len(ca.data) * 4, dtype=np.float32)
            ca.data.foreach_get("color", c4)
            c4 = c4.reshape(-1, 4)
            if ca.domain == 'CORNER':
                vi = np.empty(len(me.loops), dtype=np.int32)
                me.loops.foreach_get("vertex_index", vi)
                per = np.zeros((n, 4), dtype=np.float32)
                per[vi] = c4
                c4 = per
            C = np.clip(c4[:, :3], 0.0, 1.0) ** (1.0 / 2.2)       # stored linear, shown through the display curve
    else:
        pc = ob.data
        n = len(pc.points)
        P = np.empty(n * 3, dtype=np.float32)
        pc.attributes["position"].data.foreach_get("vector", P)
        P = P.reshape(n, 3).astype(np.float64)
        keep = np.ones(n, dtype=bool)
        try:
            c4 = np.empty(n * 4, dtype=np.float32)
            for prop in ("value", "color", "vector"):             # the import stores it as a plain 4-float attribute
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
            R["notes"].append("%s: no colour read, facing chosen by outline only" % name)
    step = max(1, int(keep.sum()) // 30000)
    idx = np.nonzero(keep)[0][::step]
    return n, P[idx], (None if C is None else C[idx])


def world_points(ob, P):
    m = np.array(ob.matrix_world)
    return P @ m[:3, :3].T + m[:3, 3]


def rest(ob, P, on, name):
    """Lower or lift an object until it stands on the floor or on another object."""
    W = world_points(ob, P)
    bottom = np.percentile(W[:, 2], 2)
    if on == "floor":
        top = 0.0
    else:
        other = world_points(*S["pts"][on])
        low = W[W[:, 2] < np.percentile(W[:, 2], 20)]
        cxy = np.median(low[:, :2], axis=0)
        radius = 0.35 * float(np.max(W[:, :2].max(axis=0) - W[:, :2].min(axis=0))) / 2.0
        near = other[np.linalg.norm(other[:, :2] - cxy, axis=1) < max(radius, 0.05)]
        top = float(np.percentile(near[:, 2], 90)) if len(near) else float(other[:, 2].max())
    dz = top - bottom
    ob.matrix_world = Matrix.Translation((0.0, 0.0, dz)) @ ob.matrix_world
    return round(float(dz), 3)


def register(ob, item, dream, cam_ob, scene, n, P, C):
    """Place, size and turn an object so that it sits where its cut-out sits in the dream."""
    lo, hi = np.percentile(P, 1, axis=0), np.percentile(P, 99, axis=0)
    centre_local = (lo + hi) / 2.0
    Q = P - centre_local

    # the cut-out's mask, back in dream pixels (GRID x GRID)
    M = np.ones((GRID, GRID), dtype=bool)
    if not item.get("whole_picture"):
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
    D = (pixels(item["picture"]) if item.get("picture") else dream)[::SIZE // GRID, ::SIZE // GRID, :3]

    cam = cam_numbers(cam_ob)
    o, right, up, fwd, k = cam
    ray = fwd + right * ((mx0 + mx1) / 2 / SIZE - 0.5) / k + up * (0.5 - (my0 + my1) / 2 / SIZE) / k
    if item.get("centre_at"):                                     # built for a known place (a block of world): no guessing
        depth, depth_from = float((np.array(item["centre_at"], dtype=float) - o) @ fwd), "the place it was built for"
    elif item.get("foot_on_floor"):                               # a thing standing on the known floor: its lowest point says how far away it is
        foot = fwd + right * ((mx0 + mx1) / 2 / SIZE - 0.5) / k + up * (0.5 - my1 / SIZE) / k
        if foot[2] < -1e-3:
            depth, depth_from = float(-o[2] / foot[2]), "where its foot meets the floor"
        else:
            depth, depth_from = 8.0, "its foot is not below the horizon, a guess"
    elif item.get("fit_to"):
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
    for deg, Rk in rotations(BASE_MESH if ob.type == 'MESH' else BASE_SPLAT):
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
            best = (score, Rk, s, centre, iou, err, deg)
    score, Rk, s, centre, iou, err, deg = best
    rot4 = Matrix((B @ Rk).tolist()).to_4x4()
    ob.matrix_world = Matrix.Translation(Vector(centre)) @ Matrix.Scale(s, 4) @ rot4 @ Matrix.Translation(Vector(-centre_local))
    scores = sorted(a - b for a, b in table)
    return {"points": n, "depth_from": depth_from, "scale": round(float(s), 4), "outline_overlap": round(iou, 3), "colour_difference": round(err, 3),
            "best_score": round(score, 3), "second_best_score": round(scores[-2], 3), "worst_score": round(scores[0], 3),
            "turn_about_up_degrees": deg}


def place_block(ob, item, cam_ob, P, C):
    """Stand a block of world on the square it was built for.  Nothing is fitted to a picture except which of four ways round it goes.

    The block's own slab says everything: its lowest layer is a square, so its turn, its size (the square
    is ``side`` metres) and its ground level come from the points alone.  A square fits four ways round;
    the layout camera's picture picks one.
    """
    side = float(item.get("side", 10.0))
    X = (P - np.median(P, axis=0)) @ BASE_SPLAT.T                 # upright: z up
    z_low, z_high = np.percentile(X[:, 2], 3), np.percentile(X[:, 2], 99.5)
    low = X[X[:, 2] < z_low + 0.08 * (z_high - z_low)]            # the slab and what lies on it
    best = None
    for deg in range(0, 90):
        a = math.radians(deg)
        c, sn = math.cos(a), math.sin(a)
        u, v = low[:, 0] * c + low[:, 1] * sn, -low[:, 0] * sn + low[:, 1] * c
        w, h = np.percentile(u, 99) - np.percentile(u, 1), np.percentile(v, 99) - np.percentile(v, 1)
        if best is None or w * h < best[0]:
            best = (w * h, deg, w, h, (np.percentile(u, 99) + np.percentile(u, 1)) / 2.0, (np.percentile(v, 99) + np.percentile(v, 1)) / 2.0)
    _area, deg, w, h, cu, cv = best
    a = math.radians(deg)
    mid = np.array([cu * math.cos(a) - cv * math.sin(a), cu * math.sin(a) + cv * math.cos(a), float(np.percentile(low[:, 2], 75))])   # middle of the square, at ground level
    s = side / ((w + h) / 2.0)
    target = np.array([item["centre_at"][0], item["centre_at"][1], 0.0])

    # the picture the block was dreamed as, to choose between the four ways round
    x0, y0, x1, y1 = item["box"]
    sq, cx, cy = int(max(x1 - x0, y1 - y0) * 1.25), (x0 + x1) // 2, (y0 + y1) // 2
    alpha = pixels(item["cut"])[:, :, 3]
    g = (np.arange(GRID) + 0.5) * SIZE / GRID
    gx, gy = np.meshgrid(g, g)
    uu, vv = ((gx - cx) / sq + 0.5) * alpha.shape[1], ((gy - cy) / sq + 0.5) * alpha.shape[0]
    ok = (uu >= 0) & (uu < alpha.shape[1]) & (vv >= 0) & (vv < alpha.shape[0])
    M = np.zeros((GRID, GRID), dtype=bool)
    M[ok] = alpha[vv[ok].astype(int), uu[ok].astype(int)] > 0.5
    D = pixels(item["picture"])[::SIZE // GRID, ::SIZE // GRID, :3]
    cam = cam_numbers(cam_ob)
    tried, pick = [], None
    for quarter in range(4):
        b = math.radians(90.0 * quarter - deg)
        Rz = np.array([[math.cos(b), -math.sin(b), 0.0], [math.sin(b), math.cos(b), 0.0], [0.0, 0.0, 1.0]])
        W = (X - mid) @ Rz.T * s + target
        px, py, z = project(W, cam)
        ix, iy = (px * GRID / SIZE).astype(int), (py * GRID / SIZE).astype(int)
        inside = (ix >= 0) & (ix < GRID) & (iy >= 0) & (iy < GRID) & (z > 0)
        order = np.argsort(-z[inside])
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
        tried.append([round(iou, 3), round(err, 3)])
        if pick is None or iou - err > pick[0]:
            pick = (iou - err, Rz, quarter, iou, err)
    _score, Rz, quarter, iou, err = pick
    rot4 = Matrix((Rz @ BASE_SPLAT).tolist()).to_4x4()
    local_mid = np.median(P, axis=0) + BASE_SPLAT.T @ mid          # the square's middle, back in the file's own coordinates
    ob.matrix_world = Matrix.Translation(Vector(target.tolist())) @ Matrix.Scale(s, 4) @ rot4 @ Matrix.Translation(Vector((-local_mid).tolist()))
    return {"placed_by": "its own slab on the square it was built for", "slab_turn_degrees": deg, "slab_sides_before_scaling": [round(float(w), 3), round(float(h), 3)],
            "slab_is_square_within": round(float(abs(w - h) / max(w, h)), 3), "scale": round(float(s), 3), "way_round_chosen": quarter,
            "the_four_ways_round_outline_overlap_and_colour_difference": tried, "outline_overlap": round(iou, 3), "colour_difference": round(err, 3),
            "height_metres": round(float((z_high - mid[2]) * s), 2)}


def splice(grp, items):
    """One splat out of several splats of the same thing, each made from a dream of another side.

    Every member is already placed in the scene.  From each member only what its own camera saw is
    kept: the Gaussians of the nearest layer, looking through that camera.  What a member shows
    behind that layer is the generator's guess, and another member saw it for real.  Where no
    camera saw anything, the first member's guess fills in.  Colours of the other members are
    moved to the first member's (middle value per channel), since each dream mixed its own paint.

    (A first try kept each Gaussian from the member whose camera stood nearest around the thing's
    middle.  On a wide couch that gave the right end of the front to a camera that stood behind it.)
    """
    got = []
    for m in grp["members"]:
        ob = S["obs"].get(m["item"])
        if ob is None:
            continue
        v = read_ply(items[m["item"]]["ply"])
        M = np.array(ob.matrix_world, dtype=np.float64)
        A = M[:3, :3]
        sc = float(abs(np.linalg.det(A)) ** (1.0 / 3.0))
        p = np.stack([v["x"], v["y"], v["z"]], 1).astype(np.float64) @ A.T + M[:3, 3]
        got.append((m, v, p, sc, A / sc))
    if len(got) < 2:
        return {"skipped": "fewer than two sides were made"}
    solid = [p[v["opacity"] > 0.0] for _m, v, p, _s, _r in got]
    mids = [np.median(q, axis=0) for q in solid]
    size = float(np.linalg.norm(np.percentile(solid[0], 99, axis=0) - np.percentile(solid[0], 1, axis=0)))
    tol, cell = float(grp.get("layer", 0.035)) * size, float(grp.get("cell", 0.02)) * size
    rec = {"kept_from": {}, "middles_apart_at_most": round(float(max(np.linalg.norm(a - b) for a in mids for b in mids)), 3),
           "heights": [round(float(np.percentile(q[:, 2], 99) - np.percentile(q[:, 2], 1)), 3) for q in solid],
           "widths": [round(float(np.max(np.percentile(q[:, :2], 99, axis=0) - np.percentile(q[:, :2], 1, axis=0))), 3) for q in solid],
           "layer_kept_within": round(tol, 3)}
    tgt = np.array(grp.get("target", tuple(TARGET)), dtype=np.float64)
    G_ = 96
    parts, seen_all, base_mid = [], [], None
    for i, (m, v, p, sc, Rm) in enumerate(got):
        o = np.array(m["camera"], dtype=np.float64)
        fwd = (tgt - o) / np.linalg.norm(tgt - o)
        right = np.cross(fwd, [0.0, 0.0, 1.0])
        right /= np.linalg.norm(right)
        up = np.cross(right, fwd)
        z = (p - o) @ fwd
        a, b = (p - o) @ right / z, (p - o) @ up / z
        ok = v["opacity"] > 0.0
        ia = np.clip(((a - a[ok].min()) / max(float(a[ok].max() - a[ok].min()), 1e-9) * (G_ - 1)).astype(int), 0, G_ - 1)
        ib = np.clip(((b - b[ok].min()) / max(float(b[ok].max() - b[ok].min()), 1e-9) * (G_ - 1)).astype(int), 0, G_ - 1)
        near = np.full((G_, G_), np.inf)
        np.minimum.at(near, (ib[ok], ia[ok]), z[ok])
        pad = np.pad(near, 1, constant_values=np.inf)                # a cell with no near Gaussian of its own takes its neighbours' nearest
        near = np.min([pad[dy:dy + G_, dx:dx + G_] for dy in range(3) for dx in range(3)], axis=0)
        seen = z <= near[ib, ia] + tol
        w = v.copy()
        w["x"], w["y"], w["z"] = p[:, 0], p[:, 1], p[:, 2]
        for k in ("scale_0", "scale_1", "scale_2"):
            w[k] = w[k] + math.log(sc)
        qm = Matrix(Rm.tolist()).to_quaternion()
        a0, a1, a2, a3 = qm.w, qm.x, qm.y, qm.z
        b0, b1, b2, b3 = (v["rot_%d" % k].astype(np.float64) for k in range(4))
        w["rot_0"] = a0 * b0 - a1 * b1 - a2 * b2 - a3 * b3
        w["rot_1"] = a0 * b1 + a1 * b0 + a2 * b3 - a3 * b2
        w["rot_2"] = a0 * b2 - a1 * b3 + a2 * b0 + a3 * b1
        w["rot_3"] = a0 * b3 + a1 * b2 - a2 * b1 + a3 * b0
        mid = np.array([float(np.median(v[k][ok & seen])) for k in ("f_dc_0", "f_dc_1", "f_dc_2")])
        if i == 0:
            base_mid, first = mid, (w, p, seen)
        elif grp.get("match_colour", True):
            for n_k, k in enumerate(("f_dc_0", "f_dc_1", "f_dc_2")):
                w[k] = w[k] + (base_mid[n_k] - mid[n_k])
            rec.setdefault("colour_moved_by", {})[m["item"]] = [round(float(x) * 0.28209, 3) for x in (base_mid - mid)]
        parts.append(w[seen])
        seen_all.append(p[seen])
        rec["kept_from"][m["item"]] = int(seen.sum())
    # what no camera saw: the first member's guess, wherever nothing seen lies near
    key = lambda q: (np.floor(q / cell).astype(np.int64) + 4096) @ np.array([1, 8192, 8192 * 8192], dtype=np.int64)
    have = np.unique(key(np.concatenate(seen_all)))
    w, p, seen = first
    fill = ~seen & ~np.isin(key(p), have)
    parts.append(w[fill])
    rec["filled_from_the_first_members_guess"] = int(fill.sum())
    allv = np.concatenate(parts)
    with open(grp["out"], "wb") as fh:
        fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(allv)).encode("ascii"))
        for k in allv.dtype.names:
            fh.write(("property float %s\n" % k).encode("ascii"))
        fh.write(b"end_header\n")
        fh.write(allv.tobytes())
    ob, how = import_splat(grp["name"], grp["out"])
    S["obs"][grp["name"]] = ob
    rec["points"], rec["import"] = len(allv), how
    return rec


def recolour(spec, items, scene):
    """New colour on the back of ONE splat, from repainted photographs of it.  No second shape.

    Each photograph was taken through a known camera of the splat where it stands, then repainted
    clean.  Every Gaussian that camera sees (nearest layer), and that the dream camera did not
    see, takes the colour of the repainted picture where it falls.  Pixels of the repaint that are
    plain background are left alone: there the repaint moved an edge.
    """
    ob0 = S["obs"][spec["item"]]
    v = read_ply(items[spec["item"]]["ply"]).copy()
    M = np.array(ob0.matrix_world, dtype=np.float64)
    p = np.stack([v["x"], v["y"], v["z"]], 1).astype(np.float64) @ M[:3, :3].T + M[:3, 3]
    ok = v["opacity"] > 0.0
    size = float(np.linalg.norm(np.percentile(p[ok], 99, axis=0) - np.percentile(p[ok], 1, axis=0)))
    tol, G_ = float(spec.get("layer", 0.035)) * size, 128

    def seen_by(cam):
        px, py, z = project(p, cam)
        ix, iy = np.clip((px * G_ / SIZE).astype(int), 0, G_ - 1), np.clip((py * G_ / SIZE).astype(int), 0, G_ - 1)
        inside = (px >= 0) & (px < SIZE) & (py >= 0) & (py < SIZE) & (z > 0)
        near = np.full((G_, G_), np.inf)
        np.minimum.at(near, (iy[ok & inside], ix[ok & inside]), z[ok & inside])
        pad = np.pad(near, 1, constant_values=np.inf)
        near = np.min([pad[dy:dy + G_, dx:dx + G_] for dy in range(3) for dx in range(3)], axis=0)
        return inside & (z <= near[iy, ix] + tol), px, py

    front, _x, _y = seen_by(cam_numbers(S["cams"][0]))
    rec = {"gaussians": int(len(v)), "seen_by_the_dream_camera": int(front.sum()), "recoloured_from": {}}
    done = front.copy()
    for vw in spec["views"]:
        cd = bpy.data.cameras.new("Recolour_" + vw["name"])
        cd.lens, cd.sensor_width = float(vw.get("lens", 50.0)), 36.0
        co = bpy.data.objects.new("Recolour_" + vw["name"], cd)
        scene.collection.objects.link(co)
        G["look_at"](co, tuple(vw["location"]), Vector(vw["target"]))
        bpy.context.view_layer.update()
        seen, px, py = seen_by(cam_numbers(co))
        bpy.data.objects.remove(co)
        pic = pixels(vw["picture"])[:, :, :3]
        h, w = pic.shape[:2]
        u, t = np.clip((px / SIZE * w).astype(int), 0, w - 1), np.clip((py / SIZE * h).astype(int), 0, h - 1)
        col = pic[t, u].astype(np.float64)
        bg = np.median(np.concatenate([pic[:40, :40].reshape(-1, 3), pic[:40, -40:].reshape(-1, 3)]), axis=0)
        take = seen & ~done & (np.abs(col - bg).max(axis=1) > float(spec.get("not_background", 0.07)))
        if spec.get("drop_background"):                          # the repaint says "nothing here": the generator's stray sheets go
            gone = seen & ~done & ~take
            v["opacity"][gone] = -12.0
            done |= gone
            rec.setdefault("dropped_as_background", {})[vw["name"]] = int(gone.sum())
        for n_k, k in enumerate(("f_dc_0", "f_dc_1", "f_dc_2")):
            v[k][take] = ((col[take, n_k] - 0.5) / 0.28209).astype(np.float32)
        done |= take
        rec["recoloured_from"][vw["name"]] = int(take.sum())
    rec["seen_by_no_camera_left_as_guessed"] = int((~done & ok).sum())
    with open(spec["out"], "wb") as fh:
        fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % len(v)).encode("ascii"))
        for k in v.dtype.names:
            fh.write(("property float %s\n" % k).encode("ascii"))
        fh.write(b"end_header\n")
        fh.write(v.tobytes())
    ob, how = import_splat(spec["name"], spec["out"])
    ob.matrix_world = ob0.matrix_world.copy()
    S["obs"][spec["name"]] = ob
    if spec.get("also_solid"):                                    # the same splat without its faint Gaussians, to see what they do to shadows
        lim = float(spec["also_solid"])
        keep = v["opacity"] > math.log(lim / (1.0 - lim))
        path = spec["out"].replace(".ply", "_solid.ply")
        with open(path, "wb") as fh:
            fh.write(("ply\nformat binary_little_endian 1.0\nelement vertex %d\n" % int(keep.sum())).encode("ascii"))
            for k in v.dtype.names:
                fh.write(("property float %s\n" % k).encode("ascii"))
            fh.write(b"end_header\n")
            fh.write(v[keep].tobytes())
        ob2, _how = import_splat(spec["name"] + "_solid", path)
        ob2.matrix_world = ob0.matrix_world.copy()
        S["obs"][spec["name"] + "_solid"] = ob2
        rec["without_faint_gaussians"] = {"kept": int(keep.sum()), "cut": int((~keep).sum()), "faint_means_opacity_under": lim}
    return rec


def splat_material(ob, on=True, mix=1.0):
    """A real splat that takes light: it arrives with no material; give it one whose surface is diffuse, not emission.

    (From the maintainer: new material slot, swap the emission for a diffuse BSDF.)  The colour is the
    splat's own, read from the attribute the import stores.  ``mix`` is a dial: 0 = emission only (the
    picture exactly as made, lamps do nothing), 1 = diffuse only (lamps decide), between = both.
    """
    pc = ob.data
    pc.materials.clear()
    if not on:
        return
    name = "Dreamer splat diffuse" if mix >= 0.999 else "Dreamer splat dial %.2f" % mix
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        nt = mat.node_tree
        for nd in list(nt.nodes):
            nt.nodes.remove(nd)
        N, L = nt.nodes.new, nt.links.new
        att = N("ShaderNodeAttribute")
        att.attribute_type, att.attribute_name = 'GEOMETRY', "radiance:base"
        mad = N("ShaderNodeVectorMath")
        mad.operation = 'MULTIPLY_ADD'                              # shown colour = 0.5 + 0.2821 * stored value
        L(att.outputs["Vector"], mad.inputs[0])
        mad.inputs[1].default_value = (0.28209, 0.28209, 0.28209)
        mad.inputs[2].default_value = (0.5, 0.5, 0.5)
        gam = N("ShaderNodeGamma")
        L(mad.outputs["Vector"], gam.inputs["Color"])
        gam.inputs["Gamma"].default_value = 2.2
        dif = N("ShaderNodeBsdfDiffuse")
        L(gam.outputs["Color"], dif.inputs["Color"])
        out = N("ShaderNodeOutputMaterial")
        if mix >= 0.999:
            L(dif.outputs["BSDF"], out.inputs["Surface"])
        else:
            emi = N("ShaderNodeEmission")
            L(gam.outputs["Color"], emi.inputs["Color"])
            mx = N("ShaderNodeMixShader")
            mx.inputs[0].default_value = mix
            L(emi.outputs["Emission"], mx.inputs[1])
            L(dif.outputs["BSDF"], mx.inputs[2])
            L(mx.outputs["Shader"], out.inputs["Surface"])
    pc.materials.append(mat)


def splats_take_light(on, mix=1.0):
    n = 0
    for ob in S["obs"].values():
        if getattr(ob.data, "type", None) == 'GAUSSIAN_SPLAT':
            splat_material(ob, on, mix)
            n += 1
    return n


def lit_copy(ob):
    """The same points as plain lit points: a diffuse surface that takes light and casts shadows."""
    lit = ob.copy()
    lit.data = ob.data.copy()
    lit.name = "Lit_" + ob.name
    pc = lit.data
    n = len(pc.points)
    sc = np.empty(n * 3, dtype=np.float32)
    pc.attributes["scale"].data.foreach_get("vector", sc)
    pc.type = 'POINTS'
    rad = pc.attributes.get("radius") or pc.attributes.new("radius", 'FLOAT', 'POINT')
    size = np.clip(sc.reshape(n, 3).mean(axis=1) * 1.6, 0.0, 0.05).astype(np.float32)
    try:                                                          # what the splat drew as nearly transparent would become a solid dark ball
        c4 = np.empty(n * 4, dtype=np.float32)
        pc.attributes["radiance:base"].data.foreach_get("value", c4)
        size[c4.reshape(n, 4)[:, 3] < 0.5] = 0.0
    except Exception:
        pass
    rad.data.foreach_set("value", size)
    mat = bpy.data.materials.get("Dreamer lit points")
    if mat is None:
        mat = bpy.data.materials.new("Dreamer lit points")
        mat.use_nodes = True
        N, L = mat.node_tree.nodes.new, mat.node_tree.links.new
        bsdf = next(x for x in mat.node_tree.nodes if x.type == 'BSDF_PRINCIPLED')
        att = N("ShaderNodeAttribute")
        att.attribute_type, att.attribute_name = 'GEOMETRY', "radiance:base"
        mad = N("ShaderNodeVectorMath")
        mad.operation = 'MULTIPLY_ADD'                              # shown colour = 0.5 + 0.2821 * stored value
        L(att.outputs["Vector"], mad.inputs[0])
        mad.inputs[1].default_value = (0.28209, 0.28209, 0.28209)
        mad.inputs[2].default_value = (0.5, 0.5, 0.5)
        gam = N("ShaderNodeGamma")                                  # display values back to linear for the shader
        L(mad.outputs["Vector"], gam.inputs["Color"])
        gam.inputs["Gamma"].default_value = 2.2
        L(gam.outputs["Color"], bsdf.inputs["Base Color"])
        bsdf.inputs["Roughness"].default_value = 0.85
    pc.materials.clear()
    pc.materials.append(mat)
    bpy.context.scene.collection.objects.link(lit)
    return lit


def moss_on_mesh(ob):
    """Geometry Nodes on the generated mesh: splats where its own colour is green, joined to the mesh."""
    me = ob.data
    if not me.color_attributes:
        return "no colour on the mesh, no moss"
    attr, k = me.color_attributes[0].name, 1.0 / max(ob.matrix_world.to_scale()[0], 1e-6)     # sizes are in the mesh's own space
    ng = bpy.data.node_groups.new("Dreamer Moss On Mesh", "GeometryNodeTree")
    ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    N, L = ng.nodes.new, ng.links.new
    gin, gout = N("NodeGroupInput"), N("NodeGroupOutput")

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

    def store(geo, name, data_type, value):
        n = N("GeometryNodeStoreNamedAttribute")
        n.data_type, n.domain = data_type, 'POINT'
        n.inputs["Name"].default_value = name
        L(geo, n.inputs["Geometry"])
        L(value, next(x for x in n.inputs if x.name == "Value" and x.enabled))
        return n.outputs["Geometry"]

    col = N("GeometryNodeInputNamedAttribute")
    col.data_type = 'FLOAT_COLOR'
    col.inputs["Name"].default_value = attr
    rgb = N("FunctionNodeSeparateColor")
    L(next(x for x in col.outputs if x.name == "Attribute" and x.enabled), rgb.inputs[0])
    green = fmath('MULTIPLY', fmath('SUBTRACT', rgb.outputs["Green"], fmath('ADD', fmath('MAXIMUM', rgb.outputs["Red"], rgb.outputs["Blue"]), 0.05)), 8.0, clamp=True)
    dist = N("GeometryNodeDistributePointsOnFaces")
    dist.distribute_method = 'RANDOM'
    L(gin.outputs[0], dist.inputs["Mesh"])
    L(fmath('MULTIPLY', green, 7000.0 / (k * k)), dist.inputs["Density"])
    out = N("FunctionNodeCombineColor")
    for c in ("Red", "Green", "Blue"):                               # mesh colour is linear; splats keep display values as 0.5 + 0.2821 * v
        L(fmath('DIVIDE', fmath('SUBTRACT', fmath('POWER', rgb.outputs[c], 1.0 / 2.2), 0.5), 0.28209), out.inputs[c])
    out.inputs["Alpha"].default_value = 0.85
    geo = store(dist.outputs["Points"], "radiance:base", 'FLOAT_COLOR', out.outputs[0])
    geo = store(geo, "rotation", 'QUATERNION', dist.outputs["Rotation"])
    rnd = N("FunctionNodeRandomValue")
    rnd.data_type = 'FLOAT'
    for x in rnd.inputs:
        if x.enabled and x.name == "Min":
            x.default_value = 0.6
        if x.enabled and x.name == "Max":
            x.default_value = 1.6
    val = next(x for x in rnd.outputs if x.enabled)
    size = N("ShaderNodeVectorMath")
    size.operation = 'SCALE'
    size.inputs[0].default_value = Vector((0.012, 0.012, 0.024)) * k
    L(val, size.inputs["Scale"])
    geo = store(geo, "scale", 'FLOAT_VECTOR', size.outputs["Vector"])
    lift = N("ShaderNodeVectorMath")
    lift.operation = 'SCALE'
    L(dist.outputs["Normal"], lift.inputs[0])
    L(fmath('MULTIPLY', val, 0.012 * k), lift.inputs["Scale"])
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
    ob.modifiers.new("Dreamer Moss", 'NODES').node_group = ng
    bpy.context.view_layer.update()
    try:
        gs = ob.evaluated_get(bpy.context.evaluated_depsgraph_get()).evaluated_geometry()
        pc = gs.pointcloud
        ca = me.color_attributes[0]
        return {"points": 0 if pc is None else len(pc.points), "colour_attribute": attr, "domain": ca.domain, "data_type": ca.data_type}
    except Exception as exc:
        return "could not count: %r" % (exc,)


def bind_to_parts(ob, parts, scene, soft=0.0):
    """Stick a generated splat to the blockout it replaced: every point follows the blockout part nearest to it.

    Live (Geometry Nodes reads each part's transform), so moving or turning a blockout part moves and
    turns its share of the splat.  ``soft`` = 0: rigid, each point goes with one part.  ``soft`` > 0
    (metres): a soft falloff, like weight painting: near a seam a point follows several parts, each by
    a weight that fades with how much further away that part is than the nearest one.
    """
    from mathutils.bvhtree import BVHTree
    pc = ob.data
    n = len(pc.points)
    P = np.empty(n * 3, dtype=np.float32)
    pc.attributes["position"].data.foreach_get("vector", P)
    W = world_points(ob, P.reshape(n, 3).astype(np.float64))
    deps = bpy.context.evaluated_depsgraph_get()
    best, part, D = np.full(n, 1e9), np.zeros(n, dtype=np.int32), np.zeros((n, len(parts)))
    for i, nm in enumerate(parts):                                # the blockout's geometry is in world space (identity transforms)
        tree = BVHTree.FromObject(scene.objects[nm], deps)
        d = np.fromiter((tree.find_nearest(w)[3] for w in W.tolist()), dtype=np.float64, count=n)
        D[:, i] = d
        closer = d < best
        best[closer], part[closer] = d[closer], i
    pc.attributes.new("dream_part", 'INT', 'POINT').data.foreach_set("value", part)
    shared = 0.0
    if soft > 0.0:
        Wt = np.exp(-(D - best[:, None]) / soft)
        Wt[Wt < 0.02] = 0.0
        Wt /= Wt.sum(axis=1, keepdims=True)
        shared = float((Wt.max(axis=1) < 0.95).mean())
        for i in range(len(parts)):
            pc.attributes.new("dream_w_%d" % i, 'FLOAT', 'POINT').data.foreach_set("value", Wt[:, i].astype(np.float32))

    ng = bpy.data.node_groups.new("Dreamer Bind To Blockout", "GeometryNodeTree")
    ng.interface.new_socket(name="Geometry", in_out='INPUT', socket_type='NodeSocketGeometry')
    ng.interface.new_socket(name="Geometry", in_out='OUTPUT', socket_type='NodeSocketGeometry')
    N, L = ng.nodes.new, ng.links.new
    gin, gout = N("NodeGroupInput"), N("NodeGroupOutput")
    which = N("GeometryNodeInputNamedAttribute")
    which.data_type = 'INT'
    which.inputs["Name"].default_value = "dream_part"
    which_out = next(x for x in which.outputs if x.name == "Attribute" and x.enabled)
    pos = N("GeometryNodeInputPosition")
    geo, turned, total = gin.outputs[0], True, None
    for i, nm in enumerate(parts):
        info = N("GeometryNodeObjectInfo")
        info.transform_space = 'RELATIVE'
        info.inputs["Object"].default_value = scene.objects[nm]
        rest_inv = (ob.matrix_world.inverted() @ scene.objects[nm].matrix_world).inverted()
        const = N("FunctionNodeCombineMatrix")
        for c in range(4):
            for r in range(4):
                const.inputs[c * 4 + r].default_value = rest_inv[r][c]
        mul = N("FunctionNodeMatrixMultiply")
        L(info.outputs["Transform"], mul.inputs[0])
        L(const.outputs[0], mul.inputs[1])
        move = N("FunctionNodeTransformPoint")
        L(pos.outputs[0], move.inputs[0])
        L(mul.outputs[0], move.inputs[1])
        same = N("FunctionNodeCompare")
        same.data_type, same.operation = 'INT', 'EQUAL'
        ints = [x for x in same.inputs if x.enabled and x.type == 'INT']
        L(which_out, ints[0])
        ints[1].default_value = i
        if soft > 0.0:                                            # weighted sum of where each part would take the point
            wt = N("GeometryNodeInputNamedAttribute")
            wt.data_type = 'FLOAT'
            wt.inputs["Name"].default_value = "dream_w_%d" % i
            sc = N("ShaderNodeVectorMath")
            sc.operation = 'SCALE'
            L(move.outputs[0], sc.inputs[0])
            L(next(x for x in wt.outputs if x.name == "Attribute" and x.enabled), sc.inputs["Scale"])
            if total is None:
                total = sc.outputs["Vector"]
            else:
                add = N("ShaderNodeVectorMath")
                add.operation = 'ADD'
                L(total, add.inputs[0])
                L(sc.outputs["Vector"], add.inputs[1])
                total = add.outputs["Vector"]
        else:
            setp = N("GeometryNodeSetPosition")
            L(geo, setp.inputs["Geometry"])
            L(same.outputs[0], setp.inputs["Selection"])
            L(move.outputs[0], setp.inputs["Position"])
            geo = setp.outputs["Geometry"]
        try:                                                      # each Gaussian's own orientation turns with its part
            sep = N("FunctionNodeSeparateTransform")
            L(mul.outputs[0], sep.inputs[0])
            old = N("GeometryNodeInputNamedAttribute")
            old.data_type = 'QUATERNION'
            old.inputs["Name"].default_value = "rotation"
            rot = N("FunctionNodeRotateRotation")
            rot.rotation_space = 'GLOBAL'
            L(next(x for x in old.outputs if x.name == "Attribute" and x.enabled), rot.inputs[0])
            L(sep.outputs["Rotation"], rot.inputs[1])
            st = N("GeometryNodeStoreNamedAttribute")
            st.data_type, st.domain = 'QUATERNION', 'POINT'
            st.inputs["Name"].default_value = "rotation"
            L(geo, st.inputs["Geometry"])
            L(same.outputs[0], st.inputs["Selection"])
            L(rot.outputs[0], next(x for x in st.inputs if x.name == "Value" and x.enabled))
            geo = st.outputs["Geometry"]
        except Exception:
            turned = False
    if total is not None:
        setp = N("GeometryNodeSetPosition")
        L(geo, setp.inputs["Geometry"])
        L(total, setp.inputs["Position"])
        geo = setp.outputs["Geometry"]
    L(geo, gout.inputs[0])
    ob.modifiers.new("Dreamer Bind", 'NODES').node_group = ng
    return {"falloff_m": soft, "share_of_points_following_more_than_one_part": round(shared, 3), "points_per_part": {nm: int((part == i).sum()) for i, nm in enumerate(parts)}, "gaussians_turn_with_their_part": turned,
            "furthest_point_from_its_part_m": round(float(best.max()), 3), "median_distance_m": round(float(np.median(best)), 3)}


def pose(what, scene):
    """Move the blockout the way an animator would."""
    hat = Matrix.Translation((0.0, 0.03, 2.25))
    tilt = hat @ Matrix.Rotation(math.radians(28.0), 4, 'Y') @ hat.inverted()
    neck = Matrix.Translation((0.0, -0.02, 1.9))
    turn = neck @ Matrix.Rotation(math.radians(45.0), 4, 'Z') @ neck.inverted()
    if what == "tilt_hat":
        scene.objects["Hat"].matrix_world = tilt
    elif what == "turn_head":
        for nm in ("Head", "Nose", "Beard"):
            scene.objects[nm].matrix_world = turn
        scene.objects["Hat"].matrix_world = turn @ tilt
    elif what == "cage":
        for nm in S["man"]["bind"]["parts"]:
            scene.objects[nm].hide_viewport = False
            scene.objects[nm].display_type = 'WIRE'
    elif what == "no_cage":
        for nm in S["man"]["bind"]["parts"]:
            scene.objects[nm].hide_viewport = True
    bpy.context.view_layer.update()


IFACE = [("Scene", [("direction", "Dream direction"), ("dream_weight", "Dream weight"), ("seed", "Seed"), ("scene_light", "Scene-light influence"),
                    ("delight_weight", "Delight weight")]),
         ("Tag: fireplace, walls, rug…", [("tag_direction", "Tag direction"), ("tag_bias", "Tag bias"), ("reference", "Reference"), ("reference_weight", "Reference weight")]),
         ("Object: Gnome", [("use_scene_weight", "Use scene dream weight"), ("object_weight", "Own dream weight"), ("object_seed", "Own seed")]),
         ("World", [("world_direction", "World direction"), ("world_backdrop", "Backdrop influence"), ("world_light", "World-light influence")])]


class DREAMER_PT_mock(bpy.types.Panel):
    """A mock-up for the spike: the controls as drafted, showing the settings of the dream in the viewport.  Nothing here is wired to a dream."""
    bl_label = "Dreamer (mock-up)"
    bl_idname = "DREAMER_PT_mock"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Dreamer"

    def draw(self, context):
        sc = context.scene
        for title, rows in IFACE:
            box = self.layout.box()
            box.label(text=title)
            for key, label in rows:
                row = box.row()
                row.alert = sc.dreamer_active == key               # the control this picture is about
                row.prop(sc, "dreamer_" + key, text=label)


def interface_setup(cam):
    pct = lambda d=0.0: bpy.props.FloatProperty(min=0.0, max=100.0, default=d, subtype='PERCENTAGE', precision=0)
    T = bpy.types.Scene
    T.dreamer_active = bpy.props.StringProperty()
    T.dreamer_direction = bpy.props.StringProperty(default="a cozy hobbit-hole room, watercolour")
    T.dreamer_dream_weight, T.dreamer_scene_light, T.dreamer_delight_weight = pct(75.0), pct(), pct()
    T.dreamer_seed, T.dreamer_object_seed = bpy.props.IntProperty(default=31), bpy.props.IntProperty(default=38)
    T.dreamer_tag_direction = bpy.props.StringProperty(default="a stone fireplace with a mantel")
    T.dreamer_tag_bias, T.dreamer_reference_weight = pct(100.0), pct()
    T.dreamer_reference = bpy.props.StringProperty(default="(none)")
    T.dreamer_use_scene_weight = bpy.props.BoolProperty(default=True)
    T.dreamer_object_weight = pct(75.0)
    T.dreamer_world_direction = bpy.props.StringProperty(default="a starry night over hills")
    T.dreamer_world_backdrop, T.dreamer_world_light = pct(), pct()
    bpy.utils.register_class(DREAMER_PT_mock)
    sp = S["space"]
    sp.show_region_ui = True
    sp.shading.type = 'SOLID'
    sp.overlay.show_overlays = True
    for rg in S["area"].regions:
        if rg.type == 'UI':
            try:
                rg.active_panel_category = "Dreamer"
            except Exception as ex:
                R["notes"].append("sidebar tab could not be chosen: " + str(ex)[:100])
    bg = cam.data.background_images.new()
    bg.alpha, bg.display_depth = 1.0, 'FRONT'
    cam.data.show_background_images = True
    S["iface_bg"] = bg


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


def show(names, lights, world=False):
    """Only these made objects are visible; the grey floor only when no forest set covers it.

    ``world``: the scene's world (an all-round picture as a dome shader) is what stands behind
    everything and what lights it; floor, sky dome and sun are taken away.
    """
    scene = S["win"].scene
    for key, ob in S["obs"].items():
        ob.hide_viewport = key not in names and "shadow:" + key not in names
        ob.visible_camera = "shadow:" + key not in names          # "shadow:name": not seen, but still in the sun's way
    scene.objects["Floor"].hide_viewport = any(n.endswith("forest") for n in names)
    if S["man"].get("set_is_wide"):                                # a set that reaches past the sky dome: the dome would hide it
        scene.objects["Backdrop"].hide_viewport = any(n.endswith("forest") for n in names)
    S["space"].shading.type = 'RENDERED' if lights else 'MATERIAL'   # material preview draws no cast shadows from the sun here; rendered mode does
    S["space"].shading.use_scene_lights = lights
    S["sun"].hide_viewport = not lights
    S["space"].shading.use_scene_world = world
    S["space"].shading.use_scene_world_render = world
    if world:
        scene.objects["Floor"].hide_viewport = True
        scene.objects["Backdrop"].hide_viewport = True
        S["sun"].hide_viewport = True
    for ob in bpy.context.selected_objects:
        ob.select_set(False)
    bpy.context.view_layer.update()


def blockout(scene, spec):
    """Replace the gnome's blockout with another one, from a list of plain shapes (cones and balls) in the manifest."""
    import bmesh
    for nm in ("Stone", "Body", "Head", "Nose", "Beard", "Hat", "Boots"):
        if nm in scene.objects:
            bpy.data.objects.remove(scene.objects[nm])
    turn = Matrix.Rotation(math.radians(float(spec.get("turn_degrees", 0.0))), 4, 'Z')
    turn = turn @ Matrix.Scale(float(spec.get("scale_all", 1.0)), 4)
    mat = bpy.data.materials.new("Blockout grey")
    mat.use_nodes = True
    bsdf = next(n for n in mat.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
    bsdf.inputs["Base Color"].default_value = tuple(spec.get("color", (0.62, 0.62, 0.62))) + (1.0,)
    bsdf.inputs["Roughness"].default_value = 0.8
    names = []
    for part in spec["parts"]:
        if part["kind"] == "gltf":                                 # a finished, textured prop from a file, stood at a place and given a height
            before = set(bpy.data.objects)
            bpy.ops.import_scene.gltf(filepath=part["path"])
            new = [o for o in bpy.data.objects if o not in before]
            meshes = [o for o in new if o.type == 'MESH']
            bpy.context.view_layer.update()
            pts = np.array([o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box])
            lo, hi = pts.min(axis=0), pts.max(axis=0)
            k = float(part["height"]) / max(float(hi[2] - lo[2]), 1e-6)
            place = (turn @ Matrix.Translation(part["at"]) @ Matrix.Rotation(math.radians(part.get("rot_z", 0.0)), 4, 'Z') @ Matrix.Scale(k, 4)
                     @ Matrix.Translation((-(lo[0] + hi[0]) / 2.0, -(lo[1] + hi[1]) / 2.0, -lo[2])))
            for n_o, o in enumerate(o2 for o2 in new if o2.parent is None):
                o.matrix_world = place @ o.matrix_world
            for n_o, o in enumerate(meshes):
                o.name = "%s %d" % (part["name"], n_o) if len(meshes) > 1 else part["name"]
                names.append(o.name)
            bpy.context.view_layer.update()
            continue
        bm = bmesh.new()
        if part["kind"] == "box":
            bmesh.ops.create_cube(bm, size=1.0)
        elif part["kind"] == "cone":
            bmesh.ops.create_cone(bm, cap_ends=True, segments=64, radius1=part["r1"], radius2=part["r2"], depth=part["depth"])
        else:
            bmesh.ops.create_uvsphere(bm, u_segments=48, v_segments=24, radius=part.get("r", 1.0))
        me = bpy.data.meshes.new(part["name"])
        bm.to_mesh(me)
        bm.free()
        sc = part.get("scale", (1.0, 1.0, 1.0))
        me.transform(turn @ Matrix.Translation(part["at"]) @ Matrix.Rotation(math.radians(part.get("rot_x", 0.0)), 4, 'X') @ Matrix.Diagonal((sc[0], sc[1], sc[2], 1.0)))
        me.polygons.foreach_set("use_smooth", [part["kind"] != "box"] * len(me.polygons))
        me.materials.append(mat)
        scene.collection.objects.link(bpy.data.objects.new(part["name"], me))
        names.append(part["name"])
    bpy.context.view_layer.update()
    return names


def position_material(what="Position", lo=None, size=None):
    """A material that shows where each point of a surface is in the scene (or which way it faces), as plain numbers.

    ``lo`` and ``size``: the numbers are written as a share of that box (0 to 1), because a rendered picture drops negative colours.
    """
    m = bpy.data.materials.new("Dreamer " + what)
    m.use_nodes = True
    nt = m.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    em = nt.nodes.new("ShaderNodeEmission")
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    src = nt.nodes.new("ShaderNodeTexCoord").outputs["UV"] if what == "UV" else geo.outputs[what]
    if lo is not None:
        sub = nt.nodes.new("ShaderNodeVectorMath")
        sub.operation = 'SUBTRACT'
        sub.inputs[1].default_value = tuple(lo)
        nt.links.new(src, sub.inputs[0])
        div = nt.nodes.new("ShaderNodeVectorMath")
        div.operation = 'DIVIDE'
        div.inputs[1].default_value = tuple(size)
        nt.links.new(sub.outputs["Vector"], div.inputs[0])
        src = div.outputs["Vector"]
    nt.links.new(src, em.inputs["Color"])
    nt.links.new(em.outputs["Emission"], out.inputs["Surface"])
    return m


def numbers_pass(scene, path, what, lo=None, size=None):
    """One picture of numbers through the scene's camera (where each pixel is, or which texel it shows), saved as an array, top row first."""
    vl = bpy.context.view_layer
    st = scene.render.image_settings
    keep = (st.file_format, st.color_depth, st.color_mode, scene.render.filter_size, scene.eevee.taa_render_samples, scene.render.film_transparent)
    vl.material_override = position_material(what, lo, size)
    scene.render.film_transparent = True
    st.file_format, st.color_depth, st.color_mode = 'OPEN_EXR', '32', 'RGBA'
    scene.render.filter_size, scene.eevee.taa_render_samples = 0.01, 1
    scene.render.filepath = path + ".exr"
    try:
        bpy.ops.render.render(write_still=True)
    finally:
        vl.material_override = None
        st.file_format = keep[0]
        st.color_depth, st.color_mode = keep[1], keep[2]
        scene.render.filter_size, scene.eevee.taa_render_samples, scene.render.film_transparent = keep[3], keep[4], keep[5]
    pim = bpy.data.images.load(path + ".exr")
    buf = np.empty(pim.size[0] * pim.size[1] * 4, dtype=np.float32)
    pim.pixels.foreach_get(buf)
    arr = buf.reshape(pim.size[1], pim.size[0], 4)[::-1].copy()
    if lo is not None:
        arr[..., :3] = arr[..., :3] * np.array(size, dtype=np.float32) + np.array(lo, dtype=np.float32)
    np.save(path, arr)
    bpy.data.images.remove(pim)
    try:
        os.remove(path + ".exr")
    except OSError:
        pass
    return os.path.exists(path)


def bake_numbers(src, what, path, scene, size=1024):
    """Where each texel of a thing's own UV map is in the scene (or which way it faces), saved as an array, top row first."""
    ob = src.copy()
    ob.data = src.data.copy()
    scene.collection.objects.link(ob)
    mat = position_material(what)
    ob.data.materials.clear()
    ob.data.materials.append(mat)
    img = bpy.data.images.new("Numbers " + what, size, size, alpha=True, float_buffer=True)
    img.colorspace_settings.name = 'Non-Color'
    bn = mat.node_tree.nodes.new("ShaderNodeTexImage")
    bn.image = img
    for nd in mat.node_tree.nodes:
        nd.select = False
    bn.select = True
    mat.node_tree.nodes.active = bn
    eng = scene.render.engine
    scene.render.engine = 'CYCLES'
    scene.cycles.samples = 1
    for o in bpy.context.selected_objects:
        o.select_set(False)
    ob.hide_viewport = ob.hide_render = False
    ob.select_set(True)
    bpy.context.view_layer.objects.active = ob
    bpy.context.view_layer.update()
    try:
        with bpy.context.temp_override(window=S["win"], screen=S["win"].screen, area=S["area"], region=S["region"], active_object=ob, object=ob, selected_objects=[ob]):
            bpy.ops.object.bake(type='EMIT', margin=0)
        buf = np.empty(size * size * 4, dtype=np.float32)
        img.pixels.foreach_get(buf)
        np.save(path, buf.reshape(size, size, 4)[::-1])
    finally:
        scene.render.engine = eng
        bpy.data.objects.remove(ob)
    return os.path.exists(path)


def displace_by_view(ob, spec):
    """Move the points of a mesh that one camera sees, along that camera's line of sight, by a map of distances (metres, positive = away)."""
    D, P = np.load(spec["delta"]), np.load(spec["position"])
    H, W = D.shape
    M = Matrix(spec["matrix"])
    Mi, eye, f = M.inverted(), M.translation, float(spec.get("lens", 50.0)) / 36.0
    k, tol = float(spec.get("strength", 1.0)), float(spec.get("tolerance", 0.03))
    mw = ob.matrix_world
    mwi, rot = mw.inverted(), mw.to_3x3()
    moved, far = 0, 0.0
    for v in ob.data.vertices:
        w = mw @ v.co
        c = Mi @ w
        if c.z > -1e-6:
            continue
        col, row = int((0.5 + f * c.x / -c.z) * W), int((0.5 - f * c.y / -c.z) * H)
        if not (0 <= col < W and 0 <= row < H) or P[row, col, 3] < 0.5 or (Vector(P[row, col, :3].tolist()) - w).length > tol:
            continue                                               # outside the picture, or behind something from this camera
        ray = (w - eye).normalized()
        facing = max(0.0, -ray.dot((rot @ v.normal).normalized()))   # fades out towards the outline, so the seen and unseen parts stay joined
        d = float(D[row, col]) * k * facing
        if abs(d) > 1e-5:
            v.co = mwi @ (w + ray * d)
            moved += 1
            far = max(far, abs(d))
    ob.data.update()
    return {"points": len(ob.data.vertices), "moved": moved, "furthest_m": round(far, 4)}


def hands_on(spec, base):
    """One file to open and play with: a scene per light setup, each with the splat, its own lamps, world and backdrop.

    Everything is real scene data (lamps, a world), nothing depends on the viewport's own studio light,
    so what is seen in rendered mode is what a render gives.
    """
    made = []
    floor, back, cam0 = base.objects["Floor"], base.objects["Backdrop"], S["cams"][0]
    for sc in spec["scenes"]:
        rig = S["man"]["rigs"][sc["rig"]]
        scene = bpy.data.scenes.new(sc["name"])
        scene.render.engine = base.render.engine
        scene.render.resolution_x = scene.render.resolution_y = base.render.resolution_x
        scene.view_settings.view_transform = base.view_settings.view_transform
        for thing in sc.get("things", [sc["thing"]] if sc.get("thing") else []):
            if thing not in S["obs"]:                              # a thing that failed to be made: the file is still saved without it
                continue
            ob = S["obs"][thing]
            if not sc.get("material", True):                     # the splat exactly as made: its own copy, with no material
                ob = ob.copy()
                ob.data = ob.data.copy()
                ob.data.materials.clear()
                ob.name = thing + " (no material)"
            ob.hide_viewport = False
            scene.collection.objects.link(ob)
        if sc.get("blockout"):                                    # the ground truth the dream was painted over, as wires, in its own collection
            col = bpy.data.collections.new("Blockout (ground truth) " + sc["name"])
            scene.collection.children.link(col)
            for nm in R.get("blockout_parts", []):
                bo = base.objects[nm]
                bo.hide_viewport = False
                bo.display_type = 'WIRE'
                col.objects.link(bo)
        scene.collection.objects.link(floor)
        bd = back.copy()
        bd.data = back.data.copy()
        bm = bpy.data.materials.new("Backdrop " + sc["name"])
        bm.use_nodes = True
        next(n for n in bm.node_tree.nodes if n.type == 'BSDF_PRINCIPLED').inputs["Base Color"].default_value = tuple(rig.get("backdrop", (0.55, 0.75, 0.95))) + (1.0,)
        bd.data.materials.clear()
        bd.data.materials.append(bm)
        bd.visible_shadow = False
        bd.hide_viewport = False
        scene.collection.objects.link(bd)
        cam = cam0.copy()
        cam.data = cam0.data.copy()
        cam.name = "Camera " + sc["name"]
        cam.data.background_images.clear()
        cam.data.show_background_images = False
        if sc.get("behind"):                                      # the dream this setup is compared with: switch "Background Images" on at the camera
            bg = cam.data.background_images.new()
            bg.image = bpy.data.images.load(sc["behind"], check_existing=True)
            bg.alpha, bg.display_depth = 0.5, 'FRONT'
            bg.image.pack()
        scene.collection.objects.link(cam)
        scene.camera = cam

        def sun(name, towards, energy, color, angle, shadow=True):
            lo = bpy.data.objects.new(name, bpy.data.lights.new(name, 'SUN'))
            lo.data.energy, lo.data.color, lo.data.angle, lo.data.use_shadow = float(energy), tuple(color), math.radians(angle), shadow
            G["look_at"](lo, tuple(TARGET + Vector(towards).normalized() * 10.0), TARGET)
            scene.collection.objects.link(lo)

        if float(rig.get("sun_energy", 4.0)) > 0.0:
            sun("Sun " + sc["name"], rig.get("sun_towards", (-5.0, -5.0, 7.5)), rig.get("sun_energy", 4.0), rig.get("sun_color", (1.0, 1.0, 1.0)), rig.get("sun_angle_degrees", 3.0))
        if rig.get("fill"):
            sun("Fill " + sc["name"], rig["fill"]["towards"], rig["fill"]["energy"], rig["fill"].get("color", (1.0, 1.0, 1.0)), 10.0, False)
        for key in ("point", "point2"):
            if rig.get(key):
                lo = bpy.data.objects.new("Lamp %s %s" % (key, sc["name"]), bpy.data.lights.new("Lamp %s %s" % (key, sc["name"]), 'POINT'))
                lo.location = rig[key]["at"]
                lo.data.energy, lo.data.color = float(rig[key]["energy"]), tuple(rig[key].get("color", (1.0, 1.0, 1.0)))
                lo.data.shadow_soft_size = float(rig[key].get("soft", 0.25))
                scene.collection.objects.link(lo)
        w = bpy.data.worlds.new("World " + sc["name"])
        w.use_nodes = True
        bgn = next(x for x in w.node_tree.nodes if x.type == 'BACKGROUND')
        bgn.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
        bgn.inputs["Strength"].default_value = float(rig.get("ambient", 1.0)) * float(spec.get("ambient_scale", 0.5))
        scene.world = w
        made.append(sc["name"])
    for im in bpy.data.images:
        try:
            if im.filepath and not im.packed_file:
                im.pack()
        except Exception:
            pass
    first = bpy.data.scenes[made[0]]
    S["win"].scene = first
    sp = S["space"]
    sp.shading.type = 'RENDERED'
    sp.shading.use_scene_lights_render = True
    sp.shading.use_scene_world_render = True
    sp.overlay.show_overlays = True
    sp.region_3d.view_perspective = 'CAMERA'
    os.makedirs(os.path.dirname(spec["save_to"]), exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=spec["save_to"])
    return made


def film_frames(steps):
    """A list of steps (see the manifest's ``film``) spread into single frames."""
    out = []
    for st in steps:
        n = int(st.get("frames", 1))
        for i in range(n):
            out.append(dict(st, t=(i / (n - 1.0) if n > 1 else 0.0)))
    return out


def film_apply(fr, scene):
    """Set the viewport up for one frame of the capture."""
    man = S["man"]["film_setup"]
    parts, cam = man["parts"], S["cams"][0]
    what = fr["show"]
    if what in ("blockout", "dream"):
        for ob in S["obs"].values():
            ob.hide_viewport = True
        for nm in parts + man.get("blockout_extra", []):
            scene.objects[nm].hide_viewport = False
            scene.objects[nm].display_type = 'TEXTURED'
        scene.objects["Floor"].hide_viewport = False
        scene.objects["Backdrop"].hide_viewport = False
        S["space"].shading.type = 'MATERIAL'
        S["space"].shading.use_scene_world = False
        S["sun"].hide_viewport = True
    else:
        show(what, False, bool(fr.get("world")))
        for nm in parts + man.get("blockout_extra", []):
            scene.objects[nm].hide_viewport = True
        if fr.get("cage"):
            for nm in parts:
                scene.objects[nm].hide_viewport = False
                scene.objects[nm].display_type = 'WIRE'
        if fr.get("sun"):                                         # rendered mode with the sun: light and cast shadows
            S["space"].shading.type = 'RENDERED'
            S["space"].shading.use_scene_lights = True
            S["sun"].hide_viewport = False
    cam.data.show_background_images = what == "dream"
    if fr.get("head") is not None:
        deg = fr["head"][0] + (fr["head"][1] - fr["head"][0]) * fr["t"]
        neck = Matrix.Translation((0.0, -0.02, 1.9))
        turn = neck @ Matrix.Rotation(math.radians(deg), 4, 'Z') @ neck.inverted()
        for nm in man["head_parts"]:
            scene.objects[nm].matrix_world = turn
    bpy.context.view_layer.update()
    if fr.get("orbit") is not None:
        deg = fr["orbit"][0] + (fr["orbit"][1] - fr["orbit"][0]) * fr["t"]
        view = scene.objects["ViewCam"]
        G["look_at"](view, G["ring"](deg, radius=float(fr.get("radius", 7.66)), z=float(fr.get("z", 3.0))), Vector(fr.get("target", tuple(TARGET))))
        through(view)
    else:
        through(cam)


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
            win.scene.objects["Backdrop"].visible_shadow = False   # the sky dome is a closed shell: it must not stand in the sun's way
            S["man"] = json.load(open(MANIFEST, encoding="utf-8"))
            if S["man"].get("blockout"):                           # another subject than the gnome
                R["blockout_parts"] = blockout(win.scene, S["man"]["blockout"])
            else:
                R["blockout_parts"] = [n for n in ("Stone", "Body", "Head", "Nose", "Beard", "Hat", "Boots") if n in win.scene.objects]
            S["space"].shading.type = 'MATERIAL'
            S["space"].overlay.show_overlays = True
            sun = bpy.data.objects.new("DreamSun", bpy.data.lights.new("DreamSun", 'SUN'))
            sun.data.energy, sun.data.angle = 4.0, math.radians(3.0)
            G["look_at"](sun, (-5.0, -5.0, 8.0), Vector((0.0, 0.0, 0.5)))
            if S["man"].get("world_image"):                         # the far band: an all-round picture on the world
                w = bpy.data.worlds.new("Dreamer Dome")
                w.use_nodes = True
                tex = w.node_tree.nodes.new("ShaderNodeTexEnvironment")
                tex.image = bpy.data.images.load(S["man"]["world_image"])
                bg = next(x for x in w.node_tree.nodes if x.type == 'BACKGROUND')
                w.node_tree.links.new(tex.outputs["Color"], bg.inputs["Color"])
                if S["man"].get("world_heading_degrees") is not None:   # the picture's middle looks this way in the scene
                    # (the middle of an all-round picture faces +X here; a first run assumed -X and showed the back of the dome)
                    co = w.node_tree.nodes.new("ShaderNodeTexCoord")
                    mp = w.node_tree.nodes.new("ShaderNodeMapping")
                    mp.inputs["Rotation"].default_value = (0.0, 0.0, math.radians(-float(S["man"]["world_heading_degrees"])))
                    w.node_tree.links.new(co.outputs["Generated"], mp.inputs["Vector"])
                    w.node_tree.links.new(mp.outputs["Vector"], tex.inputs["Vector"])
                bg.inputs["Strength"].default_value = float(S["man"].get("world_strength", 1.0))
                win.scene.world = w
            if S["man"].get("sun_towards"):                         # a sun guessed from the dream (sun_from_dream.py)
                G["look_at"](sun, tuple(TARGET + Vector(S["man"]["sun_towards"]) * 10.0), TARGET)
            win.scene.collection.objects.link(sun)
            sun.hide_viewport = True
            S["sun"] = sun
            through(S["cams"][0])
            S["phase"] = "before"
            return 1.0
        if ph == "before":
            screenshot("ui_1_blockout")
            cam = S["cams"][0]
            if S["man"].get("render_blockout_to"):                 # the picture the dream is painted over: the blockout through the dream camera
                scene.camera = cam
                if S["man"].get("blockout_no_shadows"):            # a second picture of the blockout with no cast shadows: a dark patch is read as a thing
                    was = {}
                    for o in scene.objects:                        # every lamp, and the renderer's own switch: the first try turned off one sun and shadows stayed
                        if o.type == 'LIGHT':
                            was[o.name] = o.data.use_shadow
                            o.data.use_shadow = False
                    ev = getattr(scene.eevee, "use_shadows", None)
                    if ev is not None:
                        scene.eevee.use_shadows = False
                    bpy.context.view_layer.update()
                    scene.render.filepath = S["man"]["blockout_no_shadows"]
                    bpy.ops.render.render(write_still=True)
                    for o in scene.objects:
                        if o.type == 'LIGHT':
                            o.data.use_shadow = was[o.name]
                    if ev is not None:
                        scene.eevee.use_shadows = ev
                    R["no_shadow_render"] = {"lamps": was, "renderer_switch_was": ev}
                if S["man"].get("scene_lamps") and S["man"].get("render_lit_to"):   # the view lit by the scene's own lamps: the reference for "light from scene"
                    hidden = [o for o in scene.objects if o.type == 'LIGHT' and not o.hide_render]
                    for o in hidden:
                        o.hide_render = True
                    made = []
                    for lp in S["man"]["scene_lamps"]:
                        ld = bpy.data.lights.new(lp["name"], lp.get("type", 'POINT'))
                        ld.energy, ld.color = float(lp["energy"]), tuple(lp["color"])
                        lo = bpy.data.objects.new(lp["name"], ld)
                        scene.collection.objects.link(lo)
                        if ld.type == 'SUN':
                            G["look_at"](lo, tuple(TARGET + Vector(lp["towards"]).normalized() * 10.0), TARGET)
                        else:
                            lo.location = lp["at"]
                            ld.shadow_soft_size = float(lp.get("soft", 0.1))
                        made.append(lo)
                    bpy.context.view_layer.update()
                    scene.render.filepath = S["man"]["render_lit_to"]
                    bpy.ops.render.render(write_still=True)
                    for lo in made:
                        bpy.data.objects.remove(lo)
                    for o in hidden:
                        o.hide_render = False
                    R["lit_view_rendered"] = os.path.exists(S["man"]["render_lit_to"])
                masks = list(S["man"].get("render_masks", [])) + ([S["man"]["render_mask"]] if S["man"].get("render_mask") else [])
                for rm in masks:                                   # where one tagged thing shows in that picture: everything else holds it out
                    pre = tuple(rm.get("prefixes", [rm.get("prefix", "")]))
                    tagged = [o for o in scene.objects if o.name.startswith(pre)]
                    others = [o for o in scene.objects if o.type in ('MESH', 'POINTCLOUD') and o not in tagged]
                    for o in others:
                        o.is_holdout = True
                    film = scene.render.film_transparent
                    scene.render.film_transparent = True
                    scene.render.image_settings.color_mode = 'RGBA'
                    scene.render.filepath = rm["to"]
                    bpy.ops.render.render(write_still=True)
                    for o in others:
                        o.is_holdout = False
                    scene.render.film_transparent = film
                    scene.render.image_settings.color_mode = 'RGB'
                    R.setdefault("masks_rendered", {})[os.path.basename(rm["to"])] = [o.name for o in tagged]
                    if tagged:                                     # how far from the camera the tag stands: its nearest corner along the view
                        cn = cam_numbers(cam)
                        R.setdefault("mask_depths", {})[os.path.basename(rm["to"])] = round(float(min(
                            (np.array(o.matrix_world @ Vector(c)) - cn[0]) @ cn[3] for o in tagged for c in o.bound_box)), 3)
                S["sun"].hide_render = False
                scene.render.filepath = S["man"]["render_blockout_to"]
                scene.render.image_settings.file_format = 'PNG'
                bpy.ops.render.render(write_still=True)
                R["blockout_rendered"] = os.path.exists(S["man"]["render_blockout_to"])
                for vw in S["man"].get("render_blockout_views", []):   # the same blockout from other sides, for a dream of each side
                    cd = bpy.data.cameras.new("View_" + vw["name"])
                    cd.lens, cd.sensor_width = float(vw.get("lens", 50.0)), 36.0
                    vc = bpy.data.objects.new("View_" + vw["name"], cd)
                    scene.collection.objects.link(vc)
                    G["look_at"](vc, tuple(vw["location"]), Vector(vw["target"]))
                    bpy.context.view_layer.update()
                    scene.camera = vc
                    was_v = {}
                    if vw.get("no_shadows"):
                        was_v = {o.name: o.data.use_shadow for o in scene.objects if o.type == 'LIGHT'}
                        for o in scene.objects:
                            if o.type == 'LIGHT':
                                o.data.use_shadow = False
                        bpy.context.view_layer.update()
                    scene.render.filepath = vw["to"]
                    bpy.ops.render.render(write_still=True)
                    for nm, val in was_v.items():
                        scene.objects[nm].data.use_shadow = val
                    R.setdefault("blockout_views_rendered", {})[vw["name"]] = os.path.exists(vw["to"])
                    if vw.get("position_to"):                      # where each pixel of that view is in the scene, and the camera: a dream can then follow the camera
                        try:
                            box = vw.get("box", [[-12.0, -12.0, -2.0], [24.0, 24.0, 14.0]])
                            ok_p = numbers_pass(scene, vw["position_to"], "Position", box[0], box[1])
                            R.setdefault("blockout_view_cameras", {})[vw["name"]] = {"matrix": [[float(x) for x in row] for row in vc.matrix_world],
                                                                                      "lens": float(cd.lens), "position": ok_p}
                        except Exception:
                            R["errors"].append("view position %s: %s" % (vw["name"], traceback.format_exc()[-900:]))
                        save()
                    bpy.data.objects.remove(vc)
                for pv in S["man"].get("prop_views", []):          # one existing thing alone, close, no shadows, see-through around it: colour and mask in one picture
                    tagged = [o for o in scene.objects if o.type == 'MESH' and o.name.startswith(tuple(pv["prefixes"]))]
                    if not tagged:
                        continue
                    pts = np.array([o.matrix_world @ Vector(c) for o in tagged for c in o.bound_box])
                    lo, hi = pts.min(axis=0), pts.max(axis=0)
                    c = Vector(((lo + hi) / 2.0).tolist())
                    loc = c + Vector(pv.get("from", (0.5, -0.85, 0.35))).normalized() * (float(np.linalg.norm(hi - lo)) / 2.0 * 3.3)
                    cd = bpy.data.cameras.new("Prop_" + pv["name"])
                    cd.lens, cd.sensor_width = 50.0, 36.0
                    vc = bpy.data.objects.new("Prop_" + pv["name"], cd)
                    scene.collection.objects.link(vc)
                    G["look_at"](vc, tuple(loc), c)
                    others = [(o, o.hide_render) for o in scene.objects if o.type in ('MESH', 'POINTCLOUD') and o not in tagged]
                    for o, _h in others:
                        o.hide_render = True
                    was = {o.name: o.data.use_shadow for o in scene.objects if o.type == 'LIGHT'}
                    for o in scene.objects:
                        if o.type == 'LIGHT':
                            o.data.use_shadow = False
                    film = scene.render.film_transparent
                    scene.render.film_transparent = True
                    scene.render.image_settings.color_mode = 'RGBA'
                    head, dimmed = None, []
                    if pv.get("headlight"):                        # the same even light from every side: a lamp at the camera, the scene's own lamps off
                        dimmed = [(o, o.hide_render) for o in scene.objects if o.type == 'LIGHT']
                        for o, _h in dimmed:
                            o.hide_render = True
                        hd = bpy.data.lights.new("Headlight", 'SUN')
                        hd.energy, hd.use_shadow = float(pv["headlight"]), False
                        head = bpy.data.objects.new("Headlight", hd)
                        scene.collection.objects.link(head)
                        head.matrix_world = vc.matrix_world.copy()
                    bpy.context.view_layer.update()
                    scene.camera = vc
                    scene.render.filepath = pv["to"]
                    bpy.ops.render.render(write_still=True)
                    if head is not None:
                        bpy.data.objects.remove(head)
                        for o, h in dimmed:
                            o.hide_render = h
                    extra = {"matrix": [[float(x) for x in row] for row in vc.matrix_world]}
                    b_lo = [float(x) - 0.05 for x in lo]
                    b_size = [float(h - l) + 0.1 for l, h in zip(lo, hi)]
                    # numbers for each pixel of that picture, one sample a pixel, no blending at edges: where it is in the scene, and which texel of the UV map it is
                    for key, what, box in (("position_to", "Position", (b_lo, b_size)), ("uv_to", "UV", (None, None))):
                        if not pv.get(key):
                            continue
                        try:
                            vl = bpy.context.view_layer
                            st = scene.render.image_settings
                            keep = (st.file_format, st.color_depth, scene.render.filter_size, scene.eevee.taa_render_samples)
                            vl.material_override = position_material(what, box[0], box[1])
                            st.file_format, st.color_depth = 'OPEN_EXR', '32'
                            scene.render.filter_size, scene.eevee.taa_render_samples = 0.01, 1
                            scene.render.filepath = pv[key] + ".exr"
                            bpy.ops.render.render(write_still=True)
                            vl.material_override = None
                            st.file_format = keep[0]
                            st.color_depth = keep[1]
                            scene.render.filter_size, scene.eevee.taa_render_samples = keep[2], keep[3]
                            pim = bpy.data.images.load(pv[key] + ".exr")
                            buf = np.empty(pim.size[0] * pim.size[1] * 4, dtype=np.float32)
                            pim.pixels.foreach_get(buf)
                            arr = buf.reshape(pim.size[1], pim.size[0], 4)[::-1].copy()
                            if box[0] is not None:
                                arr[..., :3] = arr[..., :3] * np.array(box[1], dtype=np.float32) + np.array(box[0], dtype=np.float32)
                            np.save(pv[key], arr)
                            bpy.data.images.remove(pim)
                            extra[key.replace("_to", "")] = os.path.exists(pv[key])
                        except Exception:
                            R["errors"].append("%s %s: %s" % (key, pv["name"], traceback.format_exc()[-900:]))
                    for key, what in (("uv_position_to", "Position"), ("uv_normal_to", "Normal")):
                        if pv.get(key):
                            try:
                                extra[key] = bake_numbers(tagged[0], what, pv[key], scene)
                            except Exception:
                                R["errors"].append("%s %s: %s" % (key, pv["name"], traceback.format_exc()[-900:]))
                    for o, h in others:
                        o.hide_render = h
                    for o in scene.objects:
                        if o.type == 'LIGHT':
                            o.data.use_shadow = was[o.name]
                    scene.render.film_transparent = film
                    scene.render.image_settings.color_mode = 'RGB'
                    R.setdefault("prop_views", {})[pv["name"]] = {"location": [float(x) for x in loc], "target": [float(x) for x in c], "lens": 50.0,
                                                                   "meshes": [o.name for o in tagged], "rendered": os.path.exists(pv["to"])}
                    R["prop_views"][pv["name"]].update(extra)
                    bpy.data.objects.remove(vc)
                    save()
                scene.camera = cam
            if S["man"].get("interface"):                          # the dreams shown in the viewport, with a panel of the controls beside them
                interface_setup(cam)
                S["iface"] = list(S["man"]["interface"])
                S["phase"] = "iface_set"
                return 1.5
            if not S["man"].get("dream"):                          # only the blockout was asked for
                R["finished"] = True
                save()
                S["phase"] = "quit"
                return 0.3
            img = bpy.data.images.load(S["man"]["dream"])
            cam.data.show_background_images = True
            bg = cam.data.background_images.new()
            bg.image, bg.alpha, bg.display_depth = img, 1.0, 'FRONT'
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
            S["obs"], S["pts"] = {}, {}
            for item in S["man"]["items"]:
                name = item["name"]
                try:
                    if item.get("kind") == "placed":              # already in the scene's own coordinates: nothing to fit
                        ob, how = import_splat(name, item["ply"])
                        S["obs"][name] = ob
                        R["items"][name] = {"import": how, "type": ob.data.type, "points": len(ob.data.points), "placed_as_written": True,
                                            "materials_on_import": len(ob.data.materials)}
                        continue
                    if item.get("kind") == "mesh":
                        ob, rec = import_mesh(name, item["glb"]), {"import": "glTF import", "vertices": 0}
                        rec["vertices"] = len(ob.data.vertices)
                    else:
                        ob, how = import_splat(name, item["ply"])
                        rec = {"import": how, "type": ob.data.type}
                    n, P, C = sample(ob, name)
                    if C is not None:
                        rec["mean_colour_read"] = [round(float(x), 3) for x in C.mean(axis=0)]
                    cam_i = cam
                    if item.get("camera"):                        # found in another view than the dream camera's: fit it through that view
                        cd = bpy.data.cameras.new("Cam_" + name)
                        cd.lens, cd.sensor_width = float(item["camera"].get("lens", 18.0)), 36.0
                        cam_i = bpy.data.objects.new("Cam_" + name, cd)
                        scene.collection.objects.link(cam_i)
                        G["look_at"](cam_i, tuple(item["camera"]["location"]), tuple(item["camera"]["target"]))
                        bpy.context.view_layer.update()
                    if item.get("kind") == "block":
                        rec.update(place_block(ob, item, cam_i, P, C))
                    else:
                        rec.update(register(ob, item, dream, cam_i, scene, n, P, C))
                    if cam_i is not cam:
                        cam_i.hide_viewport = True
                        rec["stands_at"] = [round(float(x), 2) for x in ob.matrix_world.translation]
                    S["obs"][name], S["pts"][name] = ob, (ob, P)
                    if item.get("rest_on") and item.get("kind") != "block":
                        rec["moved_up_to_rest_on_" + item["rest_on"]] = rest(ob, P, item["rest_on"], name)
                    if item.get("match_to") in S["pts"]:          # same place and height as its partner (a splat of the same thing)
                        A, B2 = world_points(*S["pts"][item["match_to"]]), world_points(ob, P)
                        pa, pb = np.percentile(A, [1, 99], axis=0), np.percentile(B2, [1, 99], axis=0)
                        f = float((pa[1, 2] - pa[0, 2]) / max(pb[1, 2] - pb[0, 2], 1e-6))
                        cb = Vector(((pb[0] + pb[1]) / 2.0).tolist())
                        ca = Vector(((pa[0] + pa[1]) / 2.0).tolist())
                        ob.matrix_world = Matrix.Translation(ca) @ Matrix.Scale(f, 4) @ Matrix.Translation(-cb) @ ob.matrix_world
                        rec["matched_to_" + item["match_to"]] = {"size_factor": round(f, 3), "moved": [round(x, 3) for x in (ca - cb)]}
                    if item.get("kind") == "mesh":
                        if item.get("moss"):
                            rec["moss_splats"] = moss_on_mesh(ob)
                    else:
                        S["obs"]["lit_" + name] = lit_copy(ob)
                    R["items"][name] = rec
                    hide += item.get("hide", [])
                except Exception:
                    R["errors"].append("%s: %s" % (name, traceback.format_exc()[-1500:]))
                save()
            for pj in S["man"].get("projections", []):             # an existing thing with dreams laid on it as its texture, each thrown from its own camera
                try:
                    sides = pj.get("sides") or ([{"image": pj["image"], "camera": pj["camera"]}] if pj.get("image") else [])
                    cams_p, imgs = [], []
                    for n_s, sd in enumerate(sides):
                        cd = bpy.data.cameras.new("Proj_%s_%d" % (pj["name"], n_s))
                        cd.lens, cd.sensor_width = float(sd["camera"].get("lens", 50.0)), 36.0
                        pc = bpy.data.objects.new("Proj_%s_%d" % (pj["name"], n_s), cd)
                        scene.collection.objects.link(pc)
                        G["look_at"](pc, tuple(sd["camera"]["location"]), Vector(sd["camera"]["target"]))
                        cams_p.append(pc)
                        imgs.append(bpy.data.images.load(sd["image"], check_existing=True))
                    bpy.context.view_layer.update()
                    srcs = [o for o in scene.objects if o.type == 'MESH' and o.name.startswith(tuple(pj["prefixes"]))]
                    for n_o, src in enumerate(srcs):
                        ob = src.copy()
                        ob.data = src.data.copy()
                        ob.name = "%s#%d" % (pj["name"], n_o)
                        scene.collection.objects.link(ob)
                        S["obs"][ob.name] = ob
                        if pj.get("displace"):                      # reshaped: the points one camera sees are moved along its line of sight
                            R.setdefault("displaced", {})[ob.name] = displace_by_view(ob, pj["displace"])
                        if pj.get("uv_image"):                     # one finished texture on the thing's own UV map
                            m3 = bpy.data.materials.new("Texture on " + ob.name)
                            m3.use_nodes = True
                            t3 = m3.node_tree.nodes.new("ShaderNodeTexImage")
                            t3.image = bpy.data.images.load(pj["uv_image"], check_existing=True)
                            b3 = next(n for n in m3.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
                            b3.inputs["Roughness"].default_value = 0.8
                            m3.node_tree.links.new(t3.outputs["Color"], b3.inputs["Base Color"])
                            pb = pj.get("pbr", {})                     # more maps for the same UVs: roughness, normal, ambient occlusion, height
                            nt3 = m3.node_tree
                            def data_tex(path):
                                tn = nt3.nodes.new("ShaderNodeTexImage")
                                tn.image = bpy.data.images.load(path, check_existing=True)
                                tn.image.colorspace_settings.name = 'Non-Color'
                                return tn
                            if pb.get("roughness"):
                                nt3.links.new(data_tex(pb["roughness"]).outputs["Color"], b3.inputs["Roughness"])
                            if pb.get("normal"):
                                nm = nt3.nodes.new("ShaderNodeNormalMap")
                                nm.inputs["Strength"].default_value = float(pb.get("normal_strength", 1.0))
                                nt3.links.new(data_tex(pb["normal"]).outputs["Color"], nm.inputs["Color"])
                                nt3.links.new(nm.outputs["Normal"], b3.inputs["Normal"])
                            if pb.get("ao"):
                                mxn = nt3.nodes.new("ShaderNodeMix")
                                mxn.data_type, mxn.blend_type = 'RGBA', 'MULTIPLY'
                                mxn.inputs[0].default_value = float(pb.get("ao_strength", 1.0))
                                nt3.links.new(t3.outputs["Color"], mxn.inputs[6])
                                nt3.links.new(data_tex(pb["ao"]).outputs["Color"], mxn.inputs[7])
                                nt3.links.new(mxn.outputs[2], b3.inputs["Base Color"])
                            if pb.get("height"):                   # real relief: the mesh is divided finer and pushed along its normals by the height map
                                sub = ob.modifiers.new("Finer", 'SUBSURF')
                                sub.subdivision_type, sub.levels, sub.render_levels = 'SIMPLE', int(pb.get("divide", 3)), int(pb.get("divide", 3))
                                htex = bpy.data.textures.new("Height " + ob.name, 'IMAGE')
                                htex.image = bpy.data.images.load(pb["height"], check_existing=True)
                                htex.image.colorspace_settings.name = 'Non-Color'
                                dm = ob.modifiers.new("Relief", 'DISPLACE')
                                dm.texture, dm.texture_coords, dm.mid_level, dm.strength = htex, 'UV', 0.5, float(pb.get("height_strength", 0.02))
                                R.setdefault("relief", {})[ob.name] = {"divide": sub.levels, "strength_m": dm.strength}
                            ob.data.materials.clear()
                            ob.data.materials.append(m3)
                        if not sides:
                            continue
                        own_uv = ob.data.uv_layers.active.name if ob.data.uv_layers.active else None
                        mat = bpy.data.materials.new("Dream on " + ob.name)
                        mat.use_nodes = True
                        nt = mat.node_tree
                        bsdf = next(n for n in nt.nodes if n.type == 'BSDF_PRINCIPLED')
                        bsdf.inputs["Roughness"].default_value = 0.8
                        geo = nt.nodes.new("ShaderNodeNewGeometry")
                        sum_c = sum_w = None
                        for n_s, (pc, img) in enumerate(zip(cams_p, imgs)):
                            ob.data.uv_layers.new(name="dream_%d" % n_s)
                            md = ob.modifiers.new("Dream projection %d" % n_s, 'UV_PROJECT')
                            md.uv_layer, md.projector_count = "dream_%d" % n_s, 1
                            md.projectors[0].object = pc
                            md.aspect_x = md.aspect_y = 1.0
                            uv = nt.nodes.new("ShaderNodeUVMap")
                            uv.uv_map = "dream_%d" % n_s
                            tex = nt.nodes.new("ShaderNodeTexImage")
                            tex.image, tex.extension = img, 'CLIP'
                            nt.links.new(uv.outputs["UV"], tex.inputs["Vector"])
                            if len(sides) == 1:
                                sum_c = tex.outputs["Color"]
                                break
                            # how squarely this face looks at this side's camera: the side that sees it best paints it
                            to = nt.nodes.new("ShaderNodeVectorMath")
                            to.operation = 'SUBTRACT'
                            to.inputs[0].default_value = tuple(pc.matrix_world.translation)
                            nt.links.new(geo.outputs["Position"], to.inputs[1])
                            nr = nt.nodes.new("ShaderNodeVectorMath")
                            nr.operation = 'NORMALIZE'
                            nt.links.new(to.outputs["Vector"], nr.inputs[0])
                            dt = nt.nodes.new("ShaderNodeVectorMath")
                            dt.operation = 'DOT_PRODUCT'
                            nt.links.new(nr.outputs["Vector"], dt.inputs[0])
                            nt.links.new(geo.outputs["Normal"], dt.inputs[1])
                            mx = nt.nodes.new("ShaderNodeMath")
                            mx.operation = 'MAXIMUM'
                            mx.inputs[1].default_value = 0.0
                            nt.links.new(dt.outputs["Value"], mx.inputs[0])
                            pw = nt.nodes.new("ShaderNodeMath")
                            pw.operation = 'POWER'
                            pw.inputs[1].default_value = float(pj.get("sharpness", 4.0))
                            nt.links.new(mx.outputs["Value"], pw.inputs[0])
                            sc = nt.nodes.new("ShaderNodeVectorMath")
                            sc.operation = 'SCALE'
                            nt.links.new(tex.outputs["Color"], sc.inputs[0])
                            nt.links.new(pw.outputs["Value"], sc.inputs["Scale"])
                            if sum_c is None:
                                sum_c, sum_w = sc.outputs["Vector"], pw.outputs["Value"]
                            else:
                                ac = nt.nodes.new("ShaderNodeVectorMath")
                                ac.operation = 'ADD'
                                nt.links.new(sum_c, ac.inputs[0])
                                nt.links.new(sc.outputs["Vector"], ac.inputs[1])
                                aw = nt.nodes.new("ShaderNodeMath")
                                aw.operation = 'ADD'
                                nt.links.new(sum_w, aw.inputs[0])
                                nt.links.new(pw.outputs["Value"], aw.inputs[1])
                                sum_c, sum_w = ac.outputs["Vector"], aw.outputs["Value"]
                        if sum_w is not None:
                            fl = nt.nodes.new("ShaderNodeMath")
                            fl.operation = 'MAXIMUM'
                            fl.inputs[1].default_value = 1e-4
                            nt.links.new(sum_w, fl.inputs[0])
                            iv = nt.nodes.new("ShaderNodeMath")
                            iv.operation = 'DIVIDE'
                            iv.inputs[0].default_value = 1.0
                            nt.links.new(fl.outputs["Value"], iv.inputs[1])
                            fin = nt.nodes.new("ShaderNodeVectorMath")
                            fin.operation = 'SCALE'
                            nt.links.new(sum_c, fin.inputs[0])
                            nt.links.new(iv.outputs["Value"], fin.inputs["Scale"])
                            sum_c = fin.outputs["Vector"]
                        nt.links.new(sum_c, bsdf.inputs["Base Color"])
                        ob.data.materials.clear()
                        ob.data.materials.append(mat)
                        if pj.get("bake_to") and own_uv:            # the thrown pictures written into one texture on the thing's own UV map
                            eng = scene.render.engine
                            try:
                                ob.data.uv_layers.active = ob.data.uv_layers[own_uv]
                                bimg = bpy.data.images.new("Baked " + ob.name, 1024, 1024)
                                bn = nt.nodes.new("ShaderNodeTexImage")
                                bn.image = bimg
                                for nd in nt.nodes:
                                    nd.select = False
                                bn.select = True
                                nt.nodes.active = bn
                                scene.render.engine = 'CYCLES'
                                scene.cycles.samples = 4
                                for o in bpy.context.selected_objects:
                                    o.select_set(False)
                                ob.hide_viewport = False
                                ob.select_set(True)
                                bpy.context.view_layer.objects.active = ob
                                bpy.context.view_layer.update()
                                with bpy.context.temp_override(window=S["win"], screen=S["win"].screen, area=S["area"], region=S["region"],
                                                               active_object=ob, object=ob, selected_objects=[ob]):
                                    bpy.ops.object.bake(type='DIFFUSE', pass_filter={'COLOR'}, margin=8)
                                bimg.filepath_raw = pj["bake_to"] % n_o
                                bimg.file_format = 'PNG'
                                bimg.save()
                                ob2 = src.copy()
                                ob2.data = src.data.copy()
                                ob2.name = "%s_baked#%d" % (pj["name"], n_o)
                                scene.collection.objects.link(ob2)
                                m2 = bpy.data.materials.new("Baked dream on " + ob2.name)
                                m2.use_nodes = True
                                t2 = m2.node_tree.nodes.new("ShaderNodeTexImage")
                                t2.image = bimg
                                b2 = next(n for n in m2.node_tree.nodes if n.type == 'BSDF_PRINCIPLED')
                                b2.inputs["Roughness"].default_value = 0.8
                                m2.node_tree.links.new(t2.outputs["Color"], b2.inputs["Base Color"])
                                ob2.data.materials.clear()
                                ob2.data.materials.append(m2)
                                S["obs"][ob2.name] = ob2
                                R.setdefault("baked", {})[ob2.name] = os.path.exists(pj["bake_to"] % n_o)
                            except Exception:
                                R["errors"].append("bake %s: %s" % (ob.name, traceback.format_exc()[-900:]))
                            scene.render.engine = eng
                    for pc in cams_p:
                        pc.hide_viewport = True
                    R.setdefault("projections", {})[pj["name"]] = len(srcs)
                except Exception:
                    R["errors"].append("projection %s: %s" % (pj["name"], traceback.format_exc()[-1500:]))
                save()
            for o in scene.objects:                                # blockout things that the made things replace
                if S["man"].get("hide_prefixes") and o.name.startswith(tuple(S["man"]["hide_prefixes"])) and o.name not in S["obs"]:
                    o.hide_viewport = True
            for grp in S["man"].get("splice", []):                 # one splat out of the splats of several sides
                try:
                    R.setdefault("splice", {})[grp["name"]] = splice(grp, {it["name"]: it for it in S["man"]["items"]})
                except Exception:
                    R["errors"].append("splice %s: %s" % (grp["name"], traceback.format_exc()[-1500:]))
                save()
            for spec in S["man"].get("recolour", []):              # new colour on the back of one splat, from repainted photographs of it
                try:
                    R.setdefault("recolour", {})[spec["name"]] = recolour(spec, {it["name"]: it for it in S["man"]["items"]}, scene)
                except Exception:
                    R["errors"].append("recolour %s: %s" % (spec["name"], traceback.format_exc()[-1500:]))
                save()
            if S["man"].get("capture_views"):                      # photographs of the placed splats from other sides, then stop
                for nm in hide:
                    scene.objects[nm].hide_viewport = True
                S["capture"] = list(S["man"]["capture_views"])
                S["phase"] = "capture_set"
                return 0.5
            if S["man"].get("bind") and S["man"]["bind"]["item"] in S["obs"]:
                try:
                    R["bind"] = bind_to_parts(S["obs"][S["man"]["bind"]["item"]], S["man"]["bind"]["parts"], scene, float(S["man"]["bind"].get("soft", 0.0)))
                except Exception:
                    R["errors"].append("bind: " + traceback.format_exc()[-1500:])
                save()
            for nm in hide:                                       # only after everything is registered: rays need the blockout
                scene.objects[nm].hide_viewport = True
            scene.objects["Backdrop"].hide_viewport = False
            have = lambda names: [n for n in names if n.split(":")[-1] in S["obs"]]
            dreamcam = None
            mush = S["pts"].get("mushroom")
            close = None
            if mush:
                c = Vector(world_points(*mush).mean(axis=0).tolist())
                d = (S["cams"][0].matrix_world.translation - c).normalized()
                close = (tuple(c + d * 1.1 + Vector((0.0, 0.0, 0.25))), tuple(c))
            S["shots"] = [
                ("ui_3_splats", have(["forest", "boulder", "gnome", "mushroom"]), False, dreamcam),
                ("ui_4_lit_points_with_sun", have(["lit_boulder", "lit_gnome", "lit_mushroom"]), True, dreamcam),
                ("ui_5_lit_points_in_the_set", have(["lit_forest", "lit_boulder", "lit_gnome", "lit_mushroom"]), True, dreamcam),
                ("ui_6a_mesh_gnome_no_moss", have(["lit_boulder", "gnome_mesh", "lit_mushroom"]), True, dreamcam),
                ("ui_6_hybrid_mesh_and_moss", have(["forest", "lit_boulder", "gnome_mesh", "lit_mushroom"]), True, dreamcam),
                ("ui_7_hybrid_turned_75", have(["forest", "lit_boulder", "gnome_mesh", "lit_mushroom"]), True, (G["ring"](75.0), tuple(TARGET))),
                ("ui_8_hybrid_no_set_turned_75", have(["lit_boulder", "gnome_mesh", "lit_mushroom"]), True, (G["ring"](75.0), tuple(TARGET))),
                ("ui_9_splats_high", have(["forest", "boulder", "gnome", "mushroom"]), False, (G["ring"](20.0, radius=4.2, z=6.2), tuple(TARGET))),
            ]
            tandem = have(["gnome", "shadow:gnome_mesh", "lit_boulder", "lit_mushroom"])
            if "gnome_mesh" in S["obs"]:
                S["shots"] += [
                    ("ui_11_tandem_splat_seen_mesh_casts_shadow", tandem, True, dreamcam),
                    ("ui_12_tandem_turned_75", tandem, True, (G["ring"](75.0), tuple(TARGET))),
                    ("ui_13_tandem_both_seen", have(["gnome", "gnome_mesh", "lit_boulder", "lit_mushroom"]), True, dreamcam),
                    ("ui_14_splat_alone_for_comparison", have(["gnome", "lit_boulder", "lit_mushroom"]), True, dreamcam),
                    ("ui_15_check_only_the_splat", have(["gnome"]), True, dreamcam),                 # does a splat cast a shadow by itself?
                    ("ui_16_check_only_the_unseen_mesh", have(["shadow:gnome_mesh"]), True, dreamcam),  # does a mesh hidden from the camera still cast one?
                    ("ui_17_check_nothing", [], True, dreamcam),
                ]
            if S["man"].get("bind"):
                b = have(["boulder", "gnome", "mushroom"])
                S["shots"] += [
                    ("ui_20_bound_at_rest", b, False, dreamcam),
                    ("ui_21_hat_tilted", b, False, dreamcam, "tilt_hat"),
                    ("ui_22_head_turned", b, False, dreamcam, "turn_head"),
                    ("ui_23_head_turned_with_the_blockout_as_cage", b, False, dreamcam, "cage"),
                    ("ui_24_head_turned_from_the_side", b, False, (G["ring"](-60.0), tuple(TARGET)), "no_cage"),
                    ("ui_25_head_turned_in_the_sun", b, True, dreamcam),
                ]
            if close:
                S["shots"].append(("ui_10_mushroom_close", have(["boulder", "gnome", "mushroom"]), False, close))
            for sh in S["man"].get("shots", []):                  # [name, [things], lights, camera place or null, look-at or null]
                S["shots"].append((sh[0], have(sh[1]), bool(sh[2]), None if sh[3] is None else (tuple(sh[3]), tuple(sh[4]))))
            if S["man"].get("only"):
                S["shots"] = [x for x in S["shots"] if any(k in x[0] for k in S["man"]["only"])]
            S["phase"] = "shot_set"
            return 0.5
        if ph == "shot_set":
            if not S["shots"]:
                if S["man"].get("film") and "film" not in S:
                    S["film"], S["film_n"] = film_frames(S["man"]["film"]), 0
                    if S["man"].get("splat_material"):
                        R["splats_given_a_diffuse_material"] = splats_take_light(True)
                    R["film"] = {"frames": len(S["film"]), "labels": [[st["label"], int(st.get("frames", 1))] for st in S["man"]["film"]]}
                    S["phase"] = "film_set"
                    return 0.3
                S["phase"] = "end"
                return 0.3
            shot = S["shots"].pop(0)
            name, names, lights, place = shot[:4]
            show(names, lights, any(k in name for k in S["man"].get("world_shots", [])))
            if S["man"].get("splat_material"):
                dial = 1.0
                if "dial" in name:                                # "dial050" in a shot's name: half emission, half diffuse
                    dial = int(name.split("dial")[1][:3]) / 100.0
                R["splats_given_a_diffuse_material"] = splats_take_light("no_material" not in name, dial)
            if "DreamPoint" in bpy.data.objects:
                bpy.data.objects["DreamPoint"].hide_viewport = True
            if "DreamFill" in bpy.data.objects:
                bpy.data.objects["DreamFill"].hide_viewport = True
            if "DreamPoint2" in bpy.data.objects:
                bpy.data.objects["DreamPoint2"].hide_viewport = True
            S["space"].shading.studiolight_intensity = 1.0
            for key, rig in S["man"].get("rigs", {}).items():    # lamps for this shot, chosen by a word in its name
                if key not in name:
                    continue
                sun = S["sun"]
                sun.data.energy = float(rig.get("sun_energy", 4.0))
                sun.data.color = tuple(rig.get("sun_color", (1.0, 1.0, 1.0)))
                if rig.get("sun_towards"):
                    G["look_at"](sun, tuple(TARGET + Vector(rig["sun_towards"]).normalized() * 10.0), TARGET)
                sun.data.angle = math.radians(float(rig.get("sun_angle_degrees", 3.0)))   # small = hard-edged shadows
                sun.hide_viewport = sun.data.energy <= 0.0
                if rig.get("point"):
                    pt = bpy.data.objects.get("DreamPoint")
                    if pt is None:
                        pt = bpy.data.objects.new("DreamPoint", bpy.data.lights.new("DreamPoint", 'POINT'))
                        scene.collection.objects.link(pt)
                    pt.location = rig["point"]["at"]
                    pt.data.energy, pt.data.color = float(rig["point"]["energy"]), tuple(rig["point"].get("color", (1.0, 1.0, 1.0)))
                    pt.data.shadow_soft_size = float(rig["point"].get("soft", 0.25))
                    pt.hide_viewport = False
                if rig.get("point2"):
                    p2 = bpy.data.objects.get("DreamPoint2")
                    if p2 is None:
                        p2 = bpy.data.objects.new("DreamPoint2", bpy.data.lights.new("DreamPoint2", 'POINT'))
                        scene.collection.objects.link(p2)
                    p2.location = rig["point2"]["at"]
                    p2.data.energy, p2.data.color = float(rig["point2"]["energy"]), tuple(rig["point2"].get("color", (1.0, 1.0, 1.0)))
                    p2.data.shadow_soft_size = float(rig["point2"].get("soft", 0.25))
                    p2.hide_viewport = False
                if rig.get("ambient") is not None:                # how strong the viewport's own surrounding light is
                    S["space"].shading.studiolight_intensity = float(rig["ambient"])
                if rig.get("backdrop") is not None:               # the sky dome's colour (dark for a studio)
                    bd = scene.objects["Backdrop"]
                    m = bpy.data.materials[bd["key_material"]]
                    next(n for n in m.node_tree.nodes if n.type == 'BSDF_PRINCIPLED').inputs["Base Color"].default_value = tuple(rig["backdrop"]) + (1.0,)
                fill = bpy.data.objects.get("DreamFill")
                if rig.get("fill"):                               # a second, weaker sun: the light in the shade
                    if fill is None:
                        fill = bpy.data.objects.new("DreamFill", bpy.data.lights.new("DreamFill", 'SUN'))
                        scene.collection.objects.link(fill)
                    G["look_at"](fill, tuple(TARGET + Vector(rig["fill"]["towards"]).normalized() * 10.0), TARGET)
                    fill.data.energy, fill.data.color = float(rig["fill"]["energy"]), tuple(rig["fill"].get("color", (1.0, 1.0, 1.0)))
                    fill.data.use_shadow = False
                    fill.hide_viewport = False
                R.setdefault("rigs_used", {})[name] = key
            # settings tried per shot, by a word in the shot's name: {"word": [["eevee.taa_samples", 64], ["light.shadow_soft_size", 0.0], ...]}
            for path, old in S.pop("tweaked", []):                # first back to how it was
                try:
                    setattr(path[0], path[1], old)
                except Exception:
                    pass
            S["tweaked"], S["wait"] = [], None
            for word, sets in S["man"].get("tweaks", {}).items():
                if word not in name:
                    continue
                for key, val in sets:
                    kind, attr = key.split(".", 1)
                    if kind == "wait":
                        S["wait"] = float(val)
                        continue
                    targets = {"eevee": [scene.eevee], "light": [o.data for o in scene.objects if o.type == 'LIGHT' and not o.hide_viewport],
                               "material": [m for m in bpy.data.materials if m.name.startswith("Dreamer splat")]}.get(kind, [])
                    for tg in targets:
                        try:
                            old = getattr(tg, attr)
                            setattr(tg, attr, val)
                            S["tweaked"].append(((tg, attr), old))
                            R.setdefault("tweaks", {}).setdefault(name, {})[key] = [repr(old), repr(getattr(tg, attr))]
                        except Exception as ex:
                            R.setdefault("tweaks", {}).setdefault(name, {})[key] = "not there: " + str(ex)[:120]
            if "with_sun" in name:                                # sun together with the world (show() takes the sun away when the world is on)
                S["space"].shading.type = 'RENDERED'
                S["space"].shading.use_scene_lights = True
                S["sun"].hide_viewport = False
            if len(shot) > 4:
                pose(shot[4], scene)
            if "gnome_mesh" in S["obs"]:
                for m in S["obs"]["gnome_mesh"].modifiers:
                    m.show_viewport = "no_moss" not in name
            if place is None:
                through(S["cams"][0])
            else:
                view = scene.objects["ViewCam"]
                G["look_at"](view, place[0], Vector(place[1]))
                through(view)
            S["shot"] = name
            S["phase"] = "shot_take"
            if S.get("wait"):
                return S["wait"]
            return 4.0 if lights else 1.5
        if ph == "iface_set":
            if not S["iface"]:
                R["finished"] = True
                save()
                S["phase"] = "quit"
                return 0.3
            sh = S["iface"][0]
            win, cam = S["win"], S["cams"][0]
            sc = win.scene
            for rg in S["area"].regions:                           # the tab exists only once the panel has been drawn
                if rg.type == 'UI':
                    try:
                        rg.active_panel_category = "Dreamer"
                    except Exception:
                        pass
            for k, v in sh.get("params", {}).items():
                setattr(sc, "dreamer_" + k, v)
            sc.dreamer_active = sh.get("active", "")
            bg = S["iface_bg"]
            if sh.get("picture"):
                bg.image = bpy.data.images.load(sh["picture"], check_existing=True)
                cam.data.show_background_images = True
            else:
                cam.data.show_background_images = False        # dream weight 0: the viewport itself
            through(cam)
            for ar in win.screen.areas:
                ar.tag_redraw()
            S["phase"] = "iface_take"
            return 0.7
        if ph == "iface_take":
            sh = S["iface"].pop(0)
            screenshot(sh["name"])
            S["phase"] = "iface_set"
            return 0.1
        if ph == "capture_set":
            if not S["capture"]:
                S["space"].overlay.show_overlays = True
                R["finished"] = True
                save()
                S["phase"] = "quit"
                return 0.3
            vw = S["capture"][0]
            show(vw["things"], False)
            splats_take_light(False)                               # their own colour, as made
            scene.objects["Floor"].hide_viewport = False
            scene.objects["Backdrop"].hide_viewport = True
            S["space"].overlay.show_overlays = False
            view = scene.objects["ViewCam"]
            view.data.lens, view.data.sensor_width = float(vw.get("lens", 50.0)), 36.0
            G["look_at"](view, tuple(vw["location"]), Vector(vw["target"]))
            through(view)
            scene.camera = view
            S["phase"] = "capture_take"
            return 1.5
        if ph == "capture_take":
            vw = S["capture"].pop(0)
            scene.render.filepath = vw["to"]
            scene.render.image_settings.file_format = 'PNG'
            with bpy.context.temp_override(window=S["win"], area=S["area"], region=S["region"]):
                bpy.ops.render.opengl(write_still=True, view_context=True)
            R.setdefault("captured", {})[vw["name"]] = os.path.exists(vw["to"])
            save()
            S["phase"] = "capture_set"
            return 0.3
        if ph == "shot_take":
            screenshot(S["shot"])
            S["phase"] = "shot_set"
            return 0.2
        if ph == "film_set":
            if S["film_n"] >= len(S["film"]):
                S["cams"][0].data.show_background_images = False
                S["phase"] = "end"
                return 0.3
            film_apply(S["film"][S["film_n"]], scene)
            S["phase"] = "film_take"
            fr = S["film"][S["film_n"]]
            new = S["film_n"] == 0 or fr["label"] != S["film"][S["film_n"] - 1]["label"]
            if fr.get("sun"):                                     # rendered mode needs a moment to settle after every change
                return 2.5 if new else float(S["man"].get("film_wait", 0.6))
            return 0.45 if new else 0.12
        if ph == "film_take":
            screenshot("ui_film_%04d" % S["film_n"])
            R["screenshots"].pop()
            S["film_n"] += 1
            S["phase"] = "film_set"
            return 0.02
        if ph == "end":
            show([n for n in ("forest", "lit_boulder", "gnome_mesh", "lit_mushroom") if n in S["obs"]], True)
            through(S["cams"][0])
            if S["man"].get("hands_on"):
                R["hands_on_scenes"] = hands_on(S["man"]["hands_on"], scene)
                R["hands_on_file"] = S["man"]["hands_on"]["save_to"]
            if S["man"].get("save_blend"):                         # off unless asked: every run left an 80 MB file and filled the maintainer's C: drive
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
