# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Composite tool: keyframe multiple properties on multiple objects in one call.

Sets keyframes on one or more objects across multiple frames, all in a
single ``execute_blender_code`` call.  Saves the LLM N round-trips
(one per object per frame per property).
"""

__all__ = (
    "register",
)

import json

from blmcp.tools_helpers.code_literals import int_literal, number_list_literal, number_literal, split_property_path
from blmcp.tools_helpers.connection import send_code
from mcp.server.fastmcp import FastMCP  # pylint: disable=import-error,no-name-in-module
from mcp.types import ToolAnnotations  # pylint: disable=import-error,no-name-in-module


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        annotations=ToolAnnotations(
            title="Batch Keyframe Insert",
            destructiveHint=True,
        )
    )
    def batch_keyframe_insert(
        keyframes_json: str,
    ) -> dict[str, object]:
        """
        Insert keyframes on multiple objects across multiple frames.

        *keyframes_json* is a JSON string of the form::

            {
              "objects": [
                {
                  "name": "Cube",
                  "frames": [
                    {"frame": 1, "location": [0, 0, 0], "rotation": [0, 0, 0]},
                    {"frame": 50, "location": [5, 0, 0], "rotation": [0, 0, 1.57]}
                  ]
                },
                {
                  "name": "Sphere",
                  "frames": [
                    {"frame": 1, "location": [0, 2, 0], "scale": [1, 1, 1]},
                    {"frame": 30, "location": [0, 5, 0], "scale": [2, 2, 2]}
                  ]
                }
              ]
            }

        Each frame entry can include ``location``, ``rotation`` (euler radians),
        ``scale``, or custom ``data_path`` keyframes.
        Rotation is in radians, XYZ Euler.
        """
        try:
            data = json.loads(keyframes_json)
        except (ValueError, TypeError, RecursionError) as ex:
            return {"status": "error", "message": "Invalid JSON: {:s}".format(str(ex))}

        try:
            code = _build_keyframe_code(data)
        except ValueError as ex:
            return {"status": "error", "message": str(ex)}
        return send_code(code, strict_json=True)


# Runs in Blender.  The checks come first and write nothing: a path that cannot be keyed is
# refused with a message, never half done (the value is written before the key otherwise).
_HELPERS = """
def _check(obj, owner_path, prop, index, value):
    try:
        owner = obj.path_resolve(owner_path) if owner_path else obj
    except Exception:
        return 'cannot find ' + repr(owner_path) + ' on ' + obj.name
    rna = getattr(getattr(owner, 'bl_rna', None), 'properties', None)
    where = (owner_path + '.' if owner_path else '') + prop
    if rna is None or prop not in rna.keys():
        return repr(where) + ' is not a property of ' + obj.name + ' (a light value is data.energy, a modifier value modifiers["Name"].width)'
    pr = rna[prop]
    if pr.type not in ('BOOLEAN', 'INT', 'FLOAT'):
        return repr(where) + ' is not a number or on/off property; only those can be keyed'
    if pr.is_readonly or not pr.is_animatable:
        return repr(where) + ' is read-only or cannot be animated; choose another property'
    if pr.is_array and (index is None or index >= pr.array_length):
        return repr(where) + ' has ' + str(pr.array_length) + ' values; name one, e.g. ' + prop + '[0]'
    if not pr.is_array and index is not None:
        return repr(where) + ' is a single value; leave out the [n]'
    if pr.type == 'INT' and float(value) != int(value):
        return repr(where) + ' is a whole-number property; send a whole number'
    return ''

def _put(obj, owner_path, prop, index, value, frame):
    owner = obj.path_resolve(owner_path) if owner_path else obj
    kind = owner.bl_rna.properties[prop].type
    value = bool(value) if kind == 'BOOLEAN' else int(value) if kind == 'INT' else float(value)
    if index is None:
        setattr(owner, prop, value)
    else:
        getattr(owner, prop)[index] = value
    owner.keyframe_insert(prop, index=-1 if index is None else index, frame=frame)
"""


def _build_keyframe_code(data: object) -> str:
    """Generate Blender Python code for batch keyframe insertion.

    Every value from *data* goes into the code as a literal (``repr``): an object name or a
    data path is text, never code (#691).  A value that is not what it should be is a
    ``ValueError`` with a message for the model.
    """
    if not isinstance(data, dict) or not isinstance(data.get("objects", []), list):
        raise ValueError('keyframes_json must be an object like {"objects": [{"name": ..., "frames": [...]}]}.')
    objects = data.get("objects", [])
    names: list[str] = []
    specs: list[str] = []          # (object index, owner path, property, index, value) of every data path
    body: list[str] = []

    for n, obj_data in enumerate(objects):
        if not isinstance(obj_data, dict):
            raise ValueError("objects[{:d}] must be an object with a name and frames, got {!r}.".format(n, obj_data))
        name = obj_data.get("name", "")
        frames = obj_data.get("frames", [])
        if not isinstance(name, str):
            raise ValueError("objects[{:d}].name must be text, got {!r}.".format(n, name))
        if not isinstance(frames, list):
            raise ValueError("objects[{:d}].frames must be a list, got {!r}.".format(n, frames))
        names.append(name)

        body.append("# Object " + str(n + 1))
        body.append("obj = _objs[{:d}]".format(n))
        for k, f in enumerate(frames):
            here = "objects[{:d}].frames[{:d}]".format(n, k)
            if not isinstance(f, dict):
                raise ValueError("{:s} must be an object with a frame number, got {!r}.".format(here, f))
            frame = int_literal(here + ".frame", f.get("frame", 1))
            body.append("")
            body.append("scene.frame_set({:s})".format(frame))

            for key, prop in (("location", "location"), ("rotation", "rotation_euler"), ("scale", "scale")):
                if key in f:
                    values = number_list_literal(here + "." + key, f[key], 3)
                    body.append("obj.{:s} = {:s}".format(prop, values))
                    body.append("obj.keyframe_insert(data_path={!r}, frame={:s})".format(prop, frame))

            data_paths = f.get("data_paths", [])
            if not isinstance(data_paths, list):
                raise ValueError("{:s}.data_paths must be a list, got {!r}.".format(here, data_paths))
            for j, dp in enumerate(data_paths):
                where = "{:s}.data_paths[{:d}]".format(here, j)
                if not isinstance(dp, dict):
                    raise ValueError('{:s} must be {{"path": ..., "value": ...}}, got {!r}.'.format(where, dp))
                owner, prop, index = split_property_path(dp.get("path", ""))
                value = number_literal(where + ".value", dp.get("value", 0.0))
                # The path is only ever passed to Blender as a string (path_resolve), never joined
                # into code as ``obj.<path>``; the key goes on the owner (a light's own energy), not
                # on the object, which Blender refuses for a path that spans datablocks.
                specs.append("({:d}, {!r}, {!r}, {!r}, {:s})".format(n, owner, prop, index, value))
                body.append("_put(obj, {!r}, {!r}, {!r}, {:s}, {:s})".format(owner, prop, index, value, frame))
        body.append("result['keyframed'].append({!r})".format(name))
        body.append("")

    lines = [
        "import bpy",
        "result = {'status': 'ok', 'keyframed': []}",
        "scene = bpy.context.scene",
        _HELPERS,
        "_names = {!r}".format(names),
        "_objs = [bpy.data.objects.get(_n) for _n in _names]",
        "_specs = [{:s}]".format(", ".join(specs)),
        "_problem = ''",
        "for _n, _o in zip(_names, _objs):",
        "    if _o is None:",
        "        _problem = 'Object ' + _n + ' not found'",
        "        break",
        "if not _problem:",
        "    for _i, _owner, _prop, _idx, _val in _specs:",
        "        _problem = _check(_objs[_i], _owner, _prop, _idx, _val)",
        "        if _problem:",
        "            break",
        "if _problem:",
        "    result['status'] = 'error'",
        "    result['message'] = _problem + '. Nothing was changed.'",
        "    result['keyframed'] = []",
        "    raise SystemExit(0)",
        "",
    ] + body + ["result['message'] = 'Keyframed {:d} objects'".format(len(objects))]
    return "\n".join(lines)
