"""Dreamer spike: the blockout seen all round, through a panoramic camera at the dream camera's place.

Throwaway (not shipped).  Run without a window:

    bforartists -b --factory-startup --python gnome_panorama_blockout.py -- <out_dir> - - 6 <gnome_multicam_poke.py>

Builds the same grey-box scene as the other pokes, puts a panoramic (equirectangular) camera where the
dream camera stands, level, looking the same way, and renders the scene all round: once with the
props and once without (the stage empty), with each render engine that will do it.  This is "scene
awareness" for a 360 dream: the layout, the stage and the floor are where the artist put them.
"""

import json
import math
import os
import sys
import time
import traceback

import bpy
from mathutils import Vector

ARGS = sys.argv[sys.argv.index("--") + 1:]
OUT, MC_SCRIPT = ARGS[0], ARGS[4]
_text = open(MC_SCRIPT, encoding="utf-8").read()
G = {"__name__": "gnome_multicam_head"}
exec(compile(_text[:_text.index("\ndef draw(")], MC_SCRIPT, "exec"), G)
R = {"errors": [], "renders": {}, "application": bpy.app.version_string}
PROPS = ("Hat", "Head", "Nose", "Beard", "Body", "Boots", "Stone")

try:
    scene = bpy.context.scene
    G["build"](scene)
    if len(ARGS) > 5:                                                        # a floor that reaches the horizon, for a layout capture
        scene.objects["Floor"].scale = (float(ARGS[5]), float(ARGS[5]), 1.0)
        scene.objects["Backdrop"].scale = (float(ARGS[5]), float(ARGS[5]), float(ARGS[5]))
    dream = G["S"]["cams"][0]
    pos = dream.matrix_world.translation.copy()
    look = Vector(G["TARGET"]) - pos
    heading = Vector((look.x, look.y, 0.0)).normalized()
    cam = bpy.data.objects.new("PanoCam", bpy.data.cameras.new("PanoCam"))
    scene.collection.objects.link(cam)
    cam.location = pos
    cam.rotation_euler = heading.to_track_quat('-Z', 'Y').to_euler()        # level, looking where the dream camera looks
    cam.data.type = 'PANO'
    cam.data.clip_end = 5000.0
    where = None
    for holder, name in ((cam.data, "camera"), (getattr(cam.data, "cycles", None), "camera.cycles")):
        if holder is not None and hasattr(holder, "panorama_type"):
            try:
                holder.panorama_type = 'EQUIRECTANGULAR'
                where = name
                break
            except Exception:
                pass
    R["panorama_setting_lives_on"] = where
    R["heading_degrees"] = round(math.degrees(math.atan2(heading.y, heading.x)), 2)
    R["viewpoint"] = [round(x, 3) for x in pos]
    scene.camera = cam
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = 2048, 1024, 100
    scene.render.image_settings.file_format = 'PNG'
    scene.view_settings.view_transform = 'Standard'
    world = bpy.data.worlds.new("Flat light")                                 # even light from everywhere: flat key colours, as in the viewport captures
    world.use_nodes = True
    bg = next(n for n in world.node_tree.nodes if n.type == 'BACKGROUND')
    bg.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    bg.inputs["Strength"].default_value = 1.0
    scene.world = world
    engines = [e.identifier for e in bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items]
    R["engines"] = engines
    for engine in [e for e in engines if "EEVEE" in e] + [e for e in engines if e == "CYCLES"]:
        for tag, hide in (("with_props", False), ("stage_empty", True)):
            name = "pano_%s_%s" % ("eevee" if "EEVEE" in engine else "cycles", tag)
            try:
                scene.render.engine = engine
                if engine == "CYCLES":
                    scene.cycles.samples = 24
                    scene.cycles.use_denoising = True
                for nm in PROPS:
                    scene.objects[nm].hide_render = hide
                scene.render.filepath = os.path.join(OUT, name + ".png")
                t0 = time.perf_counter()
                bpy.ops.render.render(write_still=True)
                img = bpy.data.images.load(scene.render.filepath)
                px = list(img.pixels[:])
                n = len(px) // 4
                mean = [sum(px[c::4]) / n for c in range(3)]
                spread = max(px[0::4]) - min(px[0::4])
                bpy.data.images.remove(img)
                R["renders"][name] = {"seconds": round(time.perf_counter() - t0, 1), "mean_colour": [round(x, 3) for x in mean], "red_range": round(spread, 3)}
            except Exception:
                R["renders"][name] = {"error": traceback.format_exc()[-600:]}
except Exception:
    R["errors"].append(traceback.format_exc()[-1800:])
with open(os.path.join(OUT, "panorama_blockout_results.json"), "w", encoding="utf-8") as fh:
    json.dump(R, fh, indent=1)
