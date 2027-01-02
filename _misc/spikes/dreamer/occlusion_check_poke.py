"""Dreamer spike: is the stencil right?  Throwaway (not shipped).

Checks the two ways a thrown dream can show up where it should not:
  1. the "seen by this camera" test used when pictures are written to the UV map (a point is seen if the camera's position picture
     shows a point within a tolerance of it) against true rays cast at the mesh;
  2. the prop's own UV map: do two different places on the prop share the same texels?

    bforartists -b --factory-startup --python occlusion_check_poke.py -- <blockout spec json> <part name> <props folder> <cams.json> <views folder> <prop> <out json>
"""
import json
import math
import os
import sys

import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

spec_path, part_name, props, cams_path, views, prop, out = sys.argv[sys.argv.index("--") + 1:]
spec = json.load(open(spec_path, encoding="utf-8"))
part = next(p for p in spec["parts"] if p["name"] == part_name)
turn = Matrix.Rotation(math.radians(float(spec.get("turn_degrees", 0.0))), 4, 'Z') @ Matrix.Scale(float(spec.get("scale_all", 1.0)), 4)
before = set(bpy.data.objects)
bpy.ops.import_scene.gltf(filepath=os.path.join(props, part["asset"], part["asset"] + "_1k.gltf"))
new = [o for o in bpy.data.objects if o not in before]
meshes = [o for o in new if o.type == 'MESH']
bpy.context.view_layer.update()
pts = np.array([o.matrix_world @ Vector(c) for o in meshes for c in o.bound_box])
lo, hi = pts.min(axis=0), pts.max(axis=0)
k = float(part["height"]) / max(float(hi[2] - lo[2]), 1e-6)
place = (turn @ Matrix.Translation(part["at"]) @ Matrix.Rotation(math.radians(part.get("rot_z", 0.0)), 4, 'Z') @ Matrix.Scale(k, 4)
         @ Matrix.Translation((-(lo[0] + hi[0]) / 2.0, -(lo[1] + hi[1]) / 2.0, -lo[2])))
for o in (o2 for o2 in new if o2.parent is None):
    o.matrix_world = place @ o.matrix_world
bpy.context.view_layer.update()
ob = meshes[0]
me = ob.data
me.calc_loop_triangles()
V = np.array([ob.matrix_world @ v.co for v in me.vertices])
tris = np.array([t.vertices[:] for t in me.loop_triangles])
bvh = BVHTree.FromPolygons([Vector(v) for v in V], [tuple(t) for t in tris])
R = {"points": len(V), "triangles": len(tris)}

# 2. the UV map: texels claimed by places on the prop that are far apart
uvl = me.uv_layers.active.data
G = 512
first = np.full((G, G, 3), np.nan)
spreadm = np.zeros((G, G))
count = np.zeros((G, G), dtype=np.int32)
for t in me.loop_triangles:
    uv = np.array([uvl[l].uv[:] for l in t.loops]) * G
    P3 = V[list(t.vertices)]
    x0, x1 = int(max(math.floor(uv[:, 0].min()), 0)), int(min(math.ceil(uv[:, 0].max()), G - 1))
    y0, y1 = int(max(math.floor(uv[:, 1].min()), 0)), int(min(math.ceil(uv[:, 1].max()), G - 1))
    if x1 < x0 or y1 < y0:
        continue
    xs, ys = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
    d = (uv[1, 1] - uv[2, 1]) * (uv[0, 0] - uv[2, 0]) + (uv[2, 0] - uv[1, 0]) * (uv[0, 1] - uv[2, 1])
    if abs(d) < 1e-9:
        continue
    a = ((uv[1, 1] - uv[2, 1]) * (xs - uv[2, 0]) + (uv[2, 0] - uv[1, 0]) * (ys - uv[2, 1])) / d
    b = ((uv[2, 1] - uv[0, 1]) * (xs - uv[2, 0]) + (uv[0, 0] - uv[2, 0]) * (ys - uv[2, 1])) / d
    c = 1.0 - a - b
    ins = (a > 0) & (b > 0) & (c > 0)
    if not ins.any():
        continue
    pos = a[..., None] * P3[0] + b[..., None] * P3[1] + c[..., None] * P3[2]
    yy, xx = np.nonzero(ins)
    gy, gx = yy + y0, xx + x0
    p = pos[yy, xx]
    seen = count[gy, gx] > 0
    dist = np.where(seen, np.linalg.norm(p - np.nan_to_num(first[gy, gx]), axis=1), 0.0)
    np.maximum.at(spreadm, (gy, gx), dist)
    fresh = ~seen
    first[gy[fresh], gx[fresh]] = p[fresh]
    np.add.at(count, (gy, gx), 1)
used = count > 0
R["uv"] = {"texels_used": int(used.sum()), "claimed_twice_or_more": round(float((count > 1).sum()) / max(float(used.sum()), 1.0), 3),
           "claimed_by_places_over_2cm_apart": round(float((spreadm > 0.02).sum()) / max(float(used.sum()), 1.0), 3),
           "claimed_by_places_over_10cm_apart": round(float((spreadm > 0.10).sum()) / max(float(used.sum()), 1.0), 3)}

# 1. the stencil against true rays
cams = json.load(open(cams_path, encoding="utf-8"))
UP, UN = np.load(os.path.join(views, "uv_pos_%s.npy" % prop)).astype(np.float64), np.load(os.path.join(views, "uv_nrm_%s.npy" % prop)).astype(np.float64)
nl = np.linalg.norm(UN[..., :3], axis=2)
ys, xs = np.nonzero(nl > 0.5)
rng = np.random.default_rng(3)
pick = rng.choice(len(ys), size=min(12000, len(ys)), replace=False)
X, Nn = UP[ys[pick], xs[pick], :3], UN[ys[pick], xs[pick], :3] / nl[ys[pick], xs[pick], None]
# does the UV bake agree with the mesh at all?  each sampled texel's position should lie on the surface
near = np.array([bvh.find_nearest(Vector(x))[3] for x in X])
R["uv_positions_off_the_mesh_m"] = {"median": round(float(np.median(near)), 4), "p99": round(float(np.percentile(near, 99)), 4)}
R["cameras"] = {}
for name, c in sorted(cams.items()):
    m = np.array(c["matrix"], dtype=np.float64)
    Mi, eye, f = np.linalg.inv(m), m[:3, 3], float(c["lens"]) / 36.0
    P = np.load(os.path.join(views, "pos_%s.npy" % name)).astype(np.float64)
    n = P.shape[0]
    cc = X @ Mi[:3, :3].T + Mi[:3, 3]
    z = -cc[:, 2]
    col = np.floor((0.5 + f * cc[:, 0] / np.maximum(z, 1e-6)) * n).astype(int)
    row = np.floor((0.5 - f * cc[:, 1] / np.maximum(z, 1e-6)) * n).astype(int)
    ok = (z > 1e-6) & (col >= 0) & (col < n) & (row >= 0) & (row < n)
    col, row = np.clip(col, 0, n - 1), np.clip(row, 0, n - 1)
    gap = np.linalg.norm(P[row, col, :3] - X, axis=1)
    to = eye - X
    dist = np.linalg.norm(to, axis=1)
    facing = np.sum(Nn * to / dist[:, None], axis=1)
    rec = {}
    for tol in (0.03, 0.01):
        mine = ok & (P[row, col, 3] > 0.5) & (gap < tol) & (facing > 0.15)
        true = np.zeros(len(X), dtype=bool)
        for i in np.nonzero(facing > 0.15)[0]:
            d = Vector((X[i] - eye) / dist[i])
            hit = bvh.ray_cast(Vector(eye), d, float(dist[i]) + 1.0)
            true[i] = hit[0] is not None and hit[3] >= dist[i] - 0.005
        rec["tolerance_%dcm" % int(tol * 100)] = {"stencil_says_seen": int(mine.sum()), "rays_say_seen": int(true.sum()),
                                                  "painted_but_hidden": int((mine & ~true).sum()), "share_of_painted_that_is_hidden": round(float((mine & ~true).sum()) / max(float(mine.sum()), 1.0), 4),
                                                  "seen_but_not_painted": int((true & ~mine).sum())}
    up = os.path.join(views, "uvp_%s.npy" % name)
    if os.path.exists(up):                                        # the tighter stencil: the camera's pixel must show this very texel
        Q = np.load(up).astype(np.float64)
        U = UP.shape[0]
        d_uv = np.hypot(Q[row, col, 0] - (xs[pick] + 0.5) / U, Q[row, col, 1] - (1.0 - (ys[pick] + 0.5) / U)) * U
        mine = ok & (Q[row, col, 3] > 0.5) & (d_uv < 3.0) & (facing > 0.15)
        rec["same_texel"] = {"stencil_says_seen": int(mine.sum()), "rays_say_seen": int(true.sum()), "painted_but_hidden": int((mine & ~true).sum()),
                             "share_of_painted_that_is_hidden": round(float((mine & ~true).sum()) / max(float(mine.sum()), 1.0), 4), "seen_but_not_painted": int((true & ~mine).sum())}
    R["cameras"][name] = rec
json.dump(R, open(out, "w"), indent=1)
print("CHECK " + json.dumps(R), flush=True)
