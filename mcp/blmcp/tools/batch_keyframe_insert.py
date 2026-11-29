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
        except (json.JSONDecodeError, TypeError) as ex:
            return {"status": "error", "message": "Invalid JSON: {:s}".format(str(ex))}

        try:
            code = _build_keyframe_code(data)
        except ValueError as ex:
            return {"status": "error", "message": str(ex)}
        return send_code(code, strict_json=True)


def _build_keyframe_code(data: object) -> str:
    """Generate Blender Python code for batch keyframe insertion.

    Every value from *data* goes into the code as a literal (``repr``): an object name or a
    data path is text, never code (#691).  A value that is not what it should be is a
    ``ValueError`` with a message for the model.
    """
    if not isinstance(data, dict) or not isinstance(data.get("objects", []), list):
        raise ValueError('keyframes_json must be an object like {"objects": [{"name": ..., "frames": [...]}]}.')
    objects = data.get("objects", [])
    lines = [
        "import bpy",
        "result = {'status': 'ok', 'keyframed': []}",
        "scene = bpy.context.scene",
        "",
    ]

    for n, obj_data in enumerate(objects):
        if not isinstance(obj_data, dict):
            raise ValueError("objects[{:d}] must be an object with a name and frames, got {!r}.".format(n, obj_data))
        name = obj_data.get("name", "")
        frames = obj_data.get("frames", [])
        if not isinstance(name, str):
            raise ValueError("objects[{:d}].name must be text, got {!r}.".format(n, name))
        if not isinstance(frames, list):
            raise ValueError("objects[{:d}].frames must be a list, got {!r}.".format(n, frames))

        lines.append("# Object " + str(n + 1))
        lines.append("obj = bpy.data.objects.get({!r})".format(name))
        lines.append("if obj is None:")
        lines.append("    result['status'] = 'error'")
        lines.append("    result['message'] = 'Object ' + {!r} + ' not found'".format(name))
        lines.append("    result['keyframed'] = []")
        lines.append("    raise SystemExit(0)")

        for k, f in enumerate(frames):
            here = "objects[{:d}].frames[{:d}]".format(n, k)
            if not isinstance(f, dict):
                raise ValueError("{:s} must be an object with a frame number, got {!r}.".format(here, f))
            frame = int_literal(here + ".frame", f.get("frame", 1))
            lines.append("")
            lines.append("scene.frame_set({:s})".format(frame))

            for key, prop in (("location", "location"), ("rotation", "rotation_euler"), ("scale", "scale")):
                if key in f:
                    values = number_list_literal(here + "." + key, f[key], 3)
                    lines.append("obj.{:s} = {:s}".format(prop, values))
                    lines.append("obj.keyframe_insert(data_path={!r}, frame={:s})".format(prop, frame))

            data_paths = f.get("data_paths", [])
            if not isinstance(data_paths, list):
                raise ValueError("{:s}.data_paths must be a list, got {!r}.".format(here, data_paths))
            for j, dp in enumerate(data_paths):
                where = "{:s}.data_paths[{:d}]".format(here, j)
                if not isinstance(dp, dict):
                    raise ValueError('{:s} must be {{"path": ..., "value": ...}}, got {!r}.'.format(where, dp))
                owner, prop, index = split_property_path(dp.get("path", ""))
                value = number_literal(where + ".value", dp.get("value", 0.0))
                # The path is only ever passed to Blender as a string (path_resolve / data_path),
                # never joined into code as ``obj.<path>``.
                lines.append("_owner = obj.path_resolve({!r}) if {!r} else obj".format(owner, owner))
                if index is None:
                    lines.append("setattr(_owner, {!r}, {:s})".format(prop, value))
                    lines.append("obj.keyframe_insert(data_path={!r}, frame={:s})".format(
                        (owner + "." if owner else "") + prop, frame))
                else:
                    lines.append("getattr(_owner, {!r})[{:d}] = {:s}".format(prop, index, value))
                    lines.append("obj.keyframe_insert(data_path={!r}, index={:d}, frame={:s})".format(
                        (owner + "." if owner else "") + prop, index, frame))

        lines.append("result['keyframed'].append({!r})".format(name))
        lines.append("")

    lines.append("result['message'] = 'Keyframed {:d} objects'".format(len(objects)))
    return "\n".join(lines)
