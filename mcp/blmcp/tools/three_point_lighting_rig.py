# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Composite tool: set up a three-point lighting rig in one call.

Creates a key light, fill light, and rim light with proper positioning,
colors, and energy -- all in a single ``execute_blender_code`` call.
Saves the LLM 3-5 round-trips.
"""

__all__ = (
    "register",
)

from blmcp.tools_helpers.connection import send_code
from mcp.server.fastmcp import FastMCP  # pylint: disable=import-error,no-name-in-module
from mcp.types import ToolAnnotations  # pylint: disable=import-error,no-name-in-module


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        annotations=ToolAnnotations(
            title="Three-Point Lighting Rig",
            destructiveHint=True,
        )
    )
    def three_point_lighting_rig(
        target_object: str = "",
        key_energy: float = 1000.0,
        fill_energy: float = 500.0,
        rim_energy: float = 800.0,
        key_color: str = "1.0, 0.95, 0.9",
        fill_color: str = "0.9, 0.95, 1.0",
        rim_color: str = "1.0, 1.0, 1.0",
        distance: float = 5.0,
    ) -> dict[str, object]:
        """
        Create a three-point lighting rig (key, fill, rim) targeting an object.

        *target_object* -- name of the object to light (empty string = active object).
        *distance* -- how far from the target the lights are placed.
        Colors are comma-separated RGB strings (e.g. "1.0, 0.95, 0.9").
        """
        import math
        for label, value in (("key_energy", key_energy), ("fill_energy", fill_energy),
                             ("rim_energy", rim_energy), ("distance", distance)):
            if not math.isfinite(value):
                return {"status": "error", "message": "{:s} must be a number, got {!r}.".format(label, value)}
        notes = []
        colors = []
        try:
            for label, text in (("key_color", key_color), ("fill_color", fill_color), ("rim_color", rim_color)):
                color, scaled = _parse_color(label, text)
                colors.append(color)
                if scaled:
                    notes.append("{:s} had values above 1, read as 0-255 and divided by 255.".format(label))
        except ValueError as ex:
            return {"status": "error", "message": str(ex)}
        code = _build_rig_code(
            target=target_object,
            key_energy=key_energy,
            fill_energy=fill_energy,
            rim_energy=rim_energy,
            key_color=colors[0],
            fill_color=colors[1],
            rim_color=colors[2],
            dist=distance,
        )
        answer = send_code(code, strict_json=True)
        if notes and isinstance(answer, dict):
            answer["note"] = " ".join(notes)
        return answer


def _parse_color(label: str, text: str) -> tuple[str, bool]:
    """``"1.0, 0.95, 0.9"`` -> (``"1.0, 0.95, 0.9"``, scaled); else ``ValueError`` naming *label*.

    Takes 3 numbers, or 4 (the alpha is dropped), separated by commas and/or spaces, with
    ``()`` or ``[]`` around.  When every value is above 1 and at most 255 they are 0-255
    values: divided by 255 (``scaled``).  The text is put into the code Blender runs, so
    only numbers get through."""
    bad = ValueError("{:s} must be three numbers like 1.0, 0.9, 0.8 (got {!r}).".format(label, text))
    cleaned = str(text)
    for ch in "()[]":
        cleaned = cleaned.replace(ch, " ")
    try:
        parts = [float(p) for p in cleaned.replace(",", " ").split()]
    except ValueError:
        raise bad from None
    if len(parts) == 4:
        parts = parts[:3]
    if len(parts) != 3 or any(p != p or p in (float("inf"), float("-inf")) for p in parts):
        raise bad
    scaled = all(1.0 < p <= 255.0 for p in parts)
    if scaled:
        parts = [p / 255.0 for p in parts]
    return ", ".join(repr(p) for p in parts), scaled


def _build_rig_code(
    target: str,
    key_energy: float,
    fill_energy: float,
    rim_energy: float,
    key_color: str,
    fill_color: str,
    rim_color: str,
    dist: float,
) -> str:
    """Generate Blender Python code for the three-point lighting rig."""
    return (
        "import bpy\n"
        "import math\n"
        # The text goes through str.format() below: a literal brace must be doubled
        # (#681: an undoubled dict here raised KeyError 'status' on every call).
        "result = {{'status': 'ok', 'lights': []}}\n"
        "\n"
        "# Find target object: the named one, else the active one, else the scene's only one.\n"
        "target = None\n"
        "message = ''\n"
        "if {target!r}:\n"
        "    target = bpy.data.objects.get({target!r})\n"
        "    if target is None:\n"
        "        message = 'No object named ' + {target!r} + '. Pass target_object = an existing object name "
        "(get_scene_digest lists them).'\n"
        "else:\n"
        "    target = bpy.context.view_layer.objects.active\n"
        "    if target is None and len(bpy.context.scene.objects) == 1:\n"
        "        target = bpy.context.scene.objects[0]\n"
        "    if target is None:\n"
        "        message = 'No target: pass target_object, or select an object first.'\n"
        "\n"
        "if target is None:\n"
        "    result = {{'status': 'error', 'message': message}}\n"
        "else:\n"
        "    center = target.matrix_world.translation\n"
        "    angle = math.radians(45)\n"
        "    # Key light (45 degrees right, 45 degrees up)\n"
        "    key = bpy.data.lights.new(name='Key_Light', type='AREA')\n"
        "    key.energy = {key_energy:f}\n"
        "    _kc = [{key_color}]\n"
        "    key.color = (_kc[0], _kc[1], _kc[2])\n"
        "    key_obj = bpy.data.objects.new(name='Key_Light', object_data=key)\n"
        "    bpy.context.collection.objects.link(key_obj)\n"
        "    key_obj.location = (\n"
        "        center.x + {dist:f} * math.cos(angle),\n"
        "        center.y + {dist:f} * math.sin(angle),\n"
        "        center.z + {dist:f} * 0.7,\n"
        "    )\n"
        "    key_obj.constraints.new(type='TRACK_TO').target = target\n"
        "    result['lights'].append(key_obj.name)\n"
        "\n"
        "    # Fill light (45 degrees left, 30 degrees up, softer)\n"
        "    fill = bpy.data.lights.new(name='Fill_Light', type='AREA')\n"
        "    fill.energy = {fill_energy:f}\n"
        "    _fc = [{fill_color}]\n"
        "    fill.color = (_fc[0], _fc[1], _fc[2])\n"
        "    fill_obj = bpy.data.objects.new(name='Fill_Light', object_data=fill)\n"
        "    bpy.context.collection.objects.link(fill_obj)\n"
        "    fill_obj.location = (\n"
        "        center.x - {dist:f} * math.cos(angle),\n"
        "        center.y + {dist:f} * math.sin(angle) * 0.5,\n"
        "        center.z + {dist:f} * 0.5,\n"
        "    )\n"
        "    fill_obj.constraints.new(type='TRACK_TO').target = target\n"
        "    result['lights'].append(fill_obj.name)\n"
        "\n"
        "    # Rim light (behind and above)\n"
        "    rim = bpy.data.lights.new(name='Rim_Light', type='AREA')\n"
        "    rim.energy = {rim_energy:f}\n"
        "    _rc = [{rim_color}]\n"
        "    rim.color = (_rc[0], _rc[1], _rc[2])\n"
        "    rim_obj = bpy.data.objects.new(name='Rim_Light', object_data=rim)\n"
        "    bpy.context.collection.objects.link(rim_obj)\n"
        "    rim_obj.location = (\n"
        "        center.x,\n"
        "        center.y - {dist:f} * 1.2,\n"
        "        center.z + {dist:f} * 0.8,\n"
        "    )\n"
        "    rim_obj.constraints.new(type='TRACK_TO').target = target\n"
        "    result['lights'].append(rim_obj.name)\n"
        "\n"
        "    result['message'] = 'Created 3-point lighting rig around ' + target.name + ': ' + ', '.join(result['lights'])\n"
    ).format(
        target=target,
        key_energy=key_energy, key_color=key_color,
        fill_energy=fill_energy, fill_color=fill_color,
        rim_energy=rim_energy, rim_color=rim_color,
        dist=dist,
    )
