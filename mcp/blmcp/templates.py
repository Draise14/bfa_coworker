# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tested Blender code templates for common operations (bpy-free).

Used by the ``execute_blender_plan`` and ``list_blender_templates`` MCP
tools.  The MCP server renders a plan here and sends the code over the
bridge, so the registry lives with the server, not the add-on.
Each template is pre-validated for Blender 5.3.
"""

__all__ = (
    "get_templates_for_editor",
    "template_params",
)

import math
import string

# Parameters that are text (they go inside "..." in a template); every other parameter is a number.
# A value is never pasted into the code as it came: text is escaped, numbers are checked (#691).
_TEXT_PARAMS = ("name", "mat_name", "engine")


def _escape_text(text):
    """*text* as the inside of a double-quoted Python literal: plain printable ASCII stays as it is,
    everything else is a backslash-u or backslash-U escape (one escape per character, so an emoji
    or a lone surrogate comes back exactly; JSON would split an emoji into two surrogates)."""
    out = []
    for ch in text:
        code = ord(ch)
        if ch == '"' or ch == "\\":
            out.append("\\" + ch)
        elif 32 <= code < 127:
            out.append(ch)
        else:
            out.append("\\u{:04x}".format(code) if code <= 0xFFFF else "\\U{:08x}".format(code))
    return "".join(out)


def _merge_params(params=None):
    """The template defaults updated by *params*, every value made safe to paste into code.

    Text is escaped for a double-quoted literal (a quote, a backslash or a line break in an
    object name stays inside the string); a number must be finite (``"2.5"`` is read as 2.5).
    Anything else raises ``ValueError`` naming the parameter.
    """
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError("params must be an object like {{\"name\": \"Cube\"}}, got {!r}.".format(params))
    merged = dict(_TEMPLATE_DEFAULTS)
    # A key no template uses is dropped: it never reaches the code.
    merged.update({k: v for k, v in params.items() if k in _TEMPLATE_DEFAULTS})
    for key, value in merged.items():
        if key in _TEXT_PARAMS:
            merged[key] = _escape_text(str(value))
        elif isinstance(value, (bool, int)):
            merged[key] = int(value)
        elif isinstance(value, float) and math.isfinite(value):
            merged[key] = value
        elif isinstance(value, str):
            merged[key] = _number_from_text(key, value)
        else:
            raise ValueError("{:s} must be a number, got {!r}.".format(key, value))
    return merged


def _number_from_text(key, text):
    try:
        number = int(text.strip())
    except ValueError:
        try:
            number = float(text.strip())
        except ValueError:
            raise ValueError("{:s} must be a number, got {!r}.".format(key, text)) from None
    if isinstance(number, float) and not math.isfinite(number):
        raise ValueError("{:s} must be a number, got {!r}.".format(key, text))
    return number


def _tmpl_create_torus(params=None):
    """Template: create_torus"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'bpy.ops.mesh.primitive_torus_add(major_radius={major_radius}, minor_radius={minor_radius}, major_segments={major_segments}, minor_segments={minor_segments})\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'obj.name = "{name}"\n'
        'obj.location = ({x}, {y}, {z})\n'
    ).format(**p)


def _tmpl_create_cube(params=None):
    """Template: create_cube"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'bpy.ops.mesh.primitive_cube_add(size={size})\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'obj.name = "{name}"\n'
        'obj.location = ({x}, {y}, {z})\n'
    ).format(**p)


def _tmpl_create_uv_sphere(params=None):
    """Template: create_uv_sphere"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'bpy.ops.mesh.primitive_uv_sphere_add(segments={segments}, ring_count={ring_count})\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'obj.name = "{name}"\n'
        'obj.location = ({x}, {y}, {z})\n'
    ).format(**p)


def _tmpl_create_cylinder(params=None):
    """Template: create_cylinder"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'bpy.ops.mesh.primitive_cylinder_add(vertices={vertices}, radius={radius}, depth={depth})\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'obj.name = "{name}"\n'
        'obj.location = ({x}, {y}, {z})\n'
    ).format(**p)


def _tmpl_create_plane(params=None):
    """Template: create_plane"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'bpy.ops.mesh.primitive_plane_add(size={size})\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'obj.name = "{name}"\n'
        'obj.location = ({x}, {y}, {z})\n'
    ).format(**p)


def _tmpl_add_material(params=None):
    """Template: add_material"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'mat = bpy.data.materials.new(name="{mat_name}")\n'
        'principled = mat.node_tree.nodes.get("Principled BSDF")\n'
        'if principled:\n'
        '    principled.inputs["Base Color"].default_value = ({r}, {g}, {b}, 1.0)\n'
        '    principled.inputs["Roughness"].default_value = {roughness}\n'
        'obj.data.materials.append(mat)\n'
    ).format(**p)


def _tmpl_smooth_shade(params=None):
    """Template: smooth_shade"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'bpy.ops.object.shade_smooth()\n'
    ).format(**p)


def _tmpl_auto_smooth(params=None):
    """Template: auto_smooth"""
    p = _merge_params(params)
    return (
        'import bpy, math\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'obj.data.auto_smooth_angle = math.radians({angle_degrees})\n'
    ).format(**p)


def _tmpl_add_subsurf(params=None):
    """Template: add_subsurf"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'mod = obj.modifiers.new(name="Subdivision", type="SUBSURF")\n'
        'mod.levels = {viewport_levels}\n'
        'mod.render_levels = {render_levels}\n'
    ).format(**p)


def _tmpl_add_array(params=None):
    """Template: add_array"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'mod = obj.modifiers.new(name="Array", type="ARRAY")\n'
        'mod.count = {count}\n'
        'mod.relative_offset_displace[0] = {offset_x}\n'
    ).format(**p)


def _tmpl_add_bevel(params=None):
    """Template: add_bevel"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'mod = obj.modifiers.new(name="Bevel", type="BEVEL")\n'
        'mod.width = {width}\n'
        'mod.segments = {segments_bevel}\n'
    ).format(**p)


def _tmpl_add_solidify(params=None):
    """Template: add_solidify"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'mod = obj.modifiers.new(name="Solidify", type="SOLIDIFY")\n'
        'mod.thickness = {thickness}\n'
    ).format(**p)


def _tmpl_add_smooth(params=None):
    """Template: add_smooth"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'mod = obj.modifiers.new(name="Smooth", type="SMOOTH")\n'
        'mod.factor = {factor}\n'
        'mod.iterations = {iterations}\n'
    ).format(**p)


def _tmpl_add_remesh(params=None):
    """Template: add_remesh"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'mod = obj.modifiers.new(name="Remesh", type="REMESH")\n'
        'mod.mode = "VOXEL"\n'
        'mod.voxel_size = {voxel_size}\n'
    ).format(**p)


def _tmpl_set_render_engine(params=None):
    """Template: set_render_engine"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'bpy.context.scene.render.engine = "{engine}"\n'
        'bpy.context.scene.render.resolution_x = {resolution_x}\n'
        'bpy.context.scene.render.resolution_y = {resolution_y}\n'
    ).format(**p)


def _tmpl_setup_camera(params=None):
    """Template: setup_camera"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'bpy.ops.object.camera_add(location=({x}, {y}, {z}))\n'
        'cam = bpy.context.view_layer.objects.active\n'
        'cam.name = "{name}"\n'
        'cam.rotation_euler = ({rx}, {ry}, {rz})\n'
        'bpy.context.scene.camera = cam\n'
        'cam.data.lens = {lens}\n'
    ).format(**p)


def _tmpl_keyframe_location(params=None):
    """Template: keyframe_location"""
    p = _merge_params(params)
    return (
        'import bpy\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'obj.location = ({x}, {y}, {z})\n'
        'obj.keyframe_insert(data_path="location", frame={frame})\n'
    ).format(**p)


def _tmpl_keyframe_rotation(params=None):
    """Template: keyframe_rotation"""
    p = _merge_params(params)
    return (
        'import bpy, math\n'
        'obj = bpy.context.view_layer.objects.active\n'
        'obj.rotation_euler = (math.radians({rx_deg}), math.radians({ry_deg}), math.radians({rz_deg}))\n'
        'obj.keyframe_insert(data_path="rotation_euler", frame={frame})\n'
    ).format(**p)


_TEMPLATE_DEFAULTS = {
    "name": "Object", "mat_name": "Material",
    "x": 0, "y": 0, "z": 0, "rx": 0, "ry": 0, "rz": 0,
    "rx_deg": 0, "ry_deg": 0, "rz_deg": 0,
    "size": 1.0, "major_radius": 1.0, "minor_radius": 0.3,
    "major_segments": 48, "minor_segments": 12,
    "segments": 32, "ring_count": 16,
    "vertices": 32, "radius": 1.0, "depth": 2.0,
    "r": 0.8, "g": 0.2, "b": 0.2, "roughness": 0.5,
    "count": 3, "offset_x": 2.5,
    "width": 0.05, "segments_bevel": 2, "thickness": 0.1,
    "factor": 0.5, "iterations": 3, "voxel_size": 0.1,
    "angle_degrees": 30,
    "engine": "BLENDER_EEVEE", "resolution_x": 1920, "resolution_y": 1080,
    "lens": 50,
    "viewport_levels": 2, "render_levels": 2,
    "frame": 1,
}

_TEMPLATES = {
    "create_torus": _tmpl_create_torus,
    "create_cube": _tmpl_create_cube,
    "create_uv_sphere": _tmpl_create_uv_sphere,
    "create_cylinder": _tmpl_create_cylinder,
    "create_plane": _tmpl_create_plane,
    "add_material": _tmpl_add_material,
    "smooth_shade": _tmpl_smooth_shade,
    "auto_smooth": _tmpl_auto_smooth,
    "add_subsurf": _tmpl_add_subsurf,
    "add_array": _tmpl_add_array,
    "add_bevel": _tmpl_add_bevel,
    "add_solidify": _tmpl_add_solidify,
    "add_smooth": _tmpl_add_smooth,
    "add_remesh": _tmpl_add_remesh,
    "set_render_engine": _tmpl_set_render_engine,
    "setup_camera": _tmpl_setup_camera,
    "keyframe_location": _tmpl_keyframe_location,
    "keyframe_rotation": _tmpl_keyframe_rotation,
}


# ---------------------------------------------------------------------------
# Template metadata -- prepared for Tier 4 (per-editor registries, CHOYA
# next-step buttons, contextual panels).

# Editor identifiers use the same values as bpy.types.Area.type.
_TEMPLATE_META: dict[str, dict[str, object]] = {
    "create_torus":        {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": True, "is_destructive": False, "chainable": True},
    "create_cube":         {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": True, "is_destructive": False, "chainable": True},
    "create_uv_sphere":    {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": True, "is_destructive": False, "chainable": True},
    "create_cylinder":     {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": True, "is_destructive": False, "chainable": True},
    "create_plane":        {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": True, "is_destructive": False, "chainable": True},
    "add_material":        {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": True, "is_destructive": False, "chainable": True},
    "smooth_shade":        {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": True},
    "auto_smooth":         {"tier": 2, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": True},
    "add_subsurf":         {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": True},
    "add_array":           {"tier": 2, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": True},
    "add_bevel":           {"tier": 2, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": True},
    "add_solidify":        {"tier": 2, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": True},
    "add_smooth":          {"tier": 2, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": True},
    "add_remesh":          {"tier": 2, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": False},
    "set_render_engine":   {"tier": 1, "editor": "PROPERTIES", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": False},
    "setup_camera":        {"tier": 2, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": True, "is_destructive": False, "chainable": True},
    "keyframe_location":   {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": True},
    "keyframe_rotation":   {"tier": 1, "editor": "VIEW_3D", "mode": "OBJECT",
                            "creates_datablocks": False, "is_destructive": False, "chainable": True},
}

def get_templates_for_editor(editor: str, mode: str = "OBJECT") -> list[str]:
    """Return template names valid for an editor (and optional mode).

    *editor* uses the same value as ``bpy.types.Area.type`` (e.g. "VIEW_3D",
    "NODE_EDITOR"). Templates with no editor restriction return for every
    query. Unknown editors return an empty list.
    """
    result = []
    for name, meta in _TEMPLATE_META.items():
        if meta.get("editor") == editor and (not mode or meta.get("mode") == mode):
            result.append(name)
    return sorted(result)


def template_params(name: str) -> list[str]:
    """Return the sorted parameter names template *name* uses.

    Every template formats one string literal, so the names are read from
    that literal's replacement fields -- nothing is rendered.  Unknown
    names return an empty list.
    """
    fn = _TEMPLATES.get(name)
    if fn is None:
        return []
    fields: set[str] = set()
    for const in fn.__code__.co_consts:
        if isinstance(const, str) and "{" in const:
            fields.update(f for _, f, _, _ in string.Formatter().parse(const) if f)
    return sorted(fields)


def _render_template(name, params=None):
    """Render a named template with given parameters."""
    tmpl = _TEMPLATES.get(name)
    if tmpl is None:
        return None
    return tmpl(params)


def _plan_to_code(steps):
    """Convert plan steps into executable Blender code.

    A step that is not an object, a parameter that is not a number or text, or a ``code``
    that is not text is a ``ValueError`` naming the step (the tool answers it as an error).
    """
    parts = ["import bpy", "import math", ""]
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError("Step {:d} must be an object like {{\"template\": \"create_cube\", \"params\": {{}}}} "
                             "or {{\"code\": \"...\"}}, got {!r}.".format(i + 1, step))
        tmpl_name = step.get("template")
        if tmpl_name is not None and not isinstance(tmpl_name, str):
            raise ValueError("Step {:d}: template must be a name like create_cube, got {!r}.".format(i + 1, tmpl_name))
        params = step.get("params", {})
        if tmpl_name and tmpl_name in _TEMPLATES:
            try:
                code_block = _render_template(tmpl_name, params)
            except ValueError as ex:
                raise ValueError("Step {:d} ({:s}): {:s}".format(i + 1, str(tmpl_name), str(ex))) from None
            if code_block:
                parts.append("# Step {:d}: {}".format(i+1, tmpl_name))
                for line in code_block.split(chr(10)):
                    s = line.strip()
                    if s.startswith("import ") and s in ("import bpy", "import math"):
                        continue
                    parts.append(line)
                parts.append("")
        elif "code" in step:
            if not isinstance(step["code"], str):
                raise ValueError("Step {:d}: code must be text, got {!r}.".format(i + 1, step["code"]))
            parts.append("# Step {:d}: custom".format(i+1))
            parts.append(step["code"])
            parts.append("")
    return chr(10).join(parts)