# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tool-code for getting detailed asset tags and metadata.
"""

__all__ = (
    "Result",
    "Params",
    "main",
)

from typing import Any, NamedTuple

# @include_begin: _asset_index_shared.py
# @include_end
# @include_begin: _asset_catalogs_shared.py
# @include_end


_TREE_TYPE_ALIASES = {
    "SHADER": "ShaderNodeTree",
    "COMPOSITING": "CompositorNodeTree",
    "GEOMETRY": "GeometryNodeTree",
    "TEXTURE": "TextureNodeTree",
}


def _tree_type_name(value: Any) -> str:
    """Map real Blender ``NodeTree.type`` values (SHADER/COMPOSITING/GEOMETRY)
    to the friendly names used across the asset tools."""
    name = str(value)
    return _TREE_TYPE_ALIASES.get(name, name)


class Result(NamedTuple):
    status: str
    asset_name: str
    asset_type: str
    tags: list[str]
    editor_type: str
    color_tag: str
    description: str
    metadata: dict[str, Any]
    # The asset's catalog: its path from the library's catalog file and its UUID. Both are "" for an
    # asset without a catalog (never the null UUID); the path is "" when the file does not name the UUID.
    catalog: str = ""
    catalog_id: str = ""


class Params(NamedTuple):
    library_name: str
    asset_name: str
    asset_type: str = ""


def main(params: Params) -> Result:
    library_name, asset_name, asset_type = (
        params.library_name, params.asset_name, params.asset_type,
    )
    """Get detailed tags and metadata for an asset."""
    import bpy  # pylint: disable=import-error
    import os

    # Find the library path.
    lib_path = None
    for lib in bpy.context.preferences.filepaths.asset_libraries:
        if lib.name == library_name:
            lib_path = str(lib.path) if lib.path else None
            break

    if not lib_path or not os.path.isdir(lib_path):
        return Result(
            status="error: Library '{:s}' not found or path invalid".format(library_name),
            asset_name=asset_name,
            asset_type=asset_type or "unknown",
            tags=[],
            editor_type="",
            color_tag="NONE",
            description="",
            metadata={},
        )

    # Fast path: answer from the on-disk metadata index (Tier 3d Phase C).
    # This never appends the datablock into the live session, so repeated
    # calls don't accumulate junk in bpy.data or trigger undo steps.
    entry = _blmcp_index_lookup(lib_path, asset_name, bpy, asset_type)
    if isinstance(entry, dict):
        entry_type = str(entry.get("type", asset_type or "UNKNOWN"))
        editor_type = ""
        metadata: dict[str, Any] = {}
        # Mirror the metadata fields of the inspect path below.
        if entry_type == "NODETREE":
            raw_type = str(entry.get("editor_type", ""))
            editor_type = _tree_type_name(raw_type)
            interface = entry.get("interface") or {}
            metadata = {
                "node_count": int(entry.get("node_count", 0)),
                "input_count": int(entry.get("input_count", len(interface.get("inputs", [])))),
                "output_count": int(entry.get("output_count", len(interface.get("outputs", [])))),
                "is_modifier": editor_type == "GeometryNodeTree",
                "is_shader": editor_type == "ShaderNodeTree",
                "is_compositor": editor_type == "CompositorNodeTree",
            }
            editor_names = {
                "GeometryNodeTree": "Geometry Nodes",
                "ShaderNodeTree": "Shader Editor",
                "CompositorNodeTree": "Compositor",
            }
            metadata["editor_name"] = editor_names.get(editor_type, editor_type)
            metadata["preview_image_path"] = ""
            if interface.get("inputs") or interface.get("outputs"):
                metadata["interface"] = interface
        elif entry_type == "MATERIAL":
            metadata = {
                "has_nodes": bool(entry.get("use_nodes", False)),
                "blend_method": str(entry.get("blend_method", "")),
            }
            metadata["preview_image_path"] = ""
        elif entry_type == "OBJECT":
            metadata = {
                "object_type": str(entry.get("object_type", "")),
                "vertex_count": int(entry.get("vertex_count", 0)),
            }
            metadata["preview_image_path"] = ""
        elif entry_type == "COLLECTION":
            metadata = {
                "object_count": int(entry.get("object_count", 0)),
                "child_collection_count": int(entry.get("child_collection_count", 0)),
                "objects": list(entry.get("objects", []))[:10],
            }
            metadata["preview_image_path"] = ""
        elif entry_type == "WORLD":
            metadata = {
                "use_nodes": bool(entry.get("use_nodes", False)),
                "node_count": int(entry.get("node_count", 0)),
            }
            metadata["preview_image_path"] = ""
        elif entry_type == "ACTION":
            metadata = {
                "frame_range": list(entry.get("frame_range", [0.0, 0.0])),  # pyright: ignore
                "fcurves_count": int(entry.get("fcurves_count", 0)),
            }
        else:
            metadata = {"note": "Detailed inspection not supported for {:s}".format(entry_type)}
        if entry.get("preferred_import_method"):
            metadata["preferred_import_method"] = str(entry["preferred_import_method"])
            metadata["use_preferred_import_method"] = bool(entry.get("use_preferred_import_method", False))

        return Result(
            status="ok",
            asset_name=asset_name,
            asset_type=entry_type,
            tags=[str(t) for t in entry.get("tags", [])],
            editor_type=editor_type,
            color_tag=str(entry.get("color_tag", "NONE") or "NONE"),
            description=str(entry.get("description", "") or ""),
            metadata=metadata,
            **_catalog_fields(library_name, entry.get("catalog_id", "")),
        )

    # Fallback: live inspection (append in the session -- the pre-Phase C path).  Whatever it appends is removed
    # again before the answer leaves, so the open file is left as it was (#702).
    with _blmcp_remove_appended(bpy):
        return _inspect_by_appending(bpy, os, lib_path, library_name, asset_name, asset_type)


def _inspect_by_appending(bpy, os, lib_path, library_name, asset_name, asset_type):
    """Find the asset's blend file and read its tags and facts by appending it (the caller removes it again)."""
    # Find the blend file containing this asset.
    blend_path = None
    for root, _dirs, files in os.walk(lib_path):
        for f in files:
            if f.endswith(".blend"):
                candidate = os.path.join(root, f)
                try:
                    with bpy.data.libraries.load(candidate) as (data_from, _data_to):
                        all_names = (
                            list(data_from.materials)
                            + list(data_from.node_groups)
                            + list(data_from.objects)
                            + list(data_from.worlds)
                            + list(data_from.actions)
                            + list(data_from.collections)
                        )
                        if asset_name in all_names:
                            blend_path = candidate
                            break
                except Exception:
                    continue
        if blend_path:
            break

    if not blend_path:
        return Result(
            status="error: Asset '{:s}' not found in library '{:s}'".format(asset_name, library_name),
            asset_name=asset_name,
            asset_type=asset_type or "unknown",
            tags=[],
            editor_type="",
            color_tag="NONE",
            description="",
            metadata={},
        )

    # Auto-detect type if not provided.
    if not asset_type:
        try:
            with bpy.data.libraries.load(blend_path) as (data_from, _data_to):
                if asset_name in data_from.materials:
                    asset_type = "MATERIAL"
                elif asset_name in data_from.node_groups:
                    asset_type = "NODETREE"
                elif asset_name in data_from.collections:
                    asset_type = "COLLECTION"
                elif asset_name in data_from.objects:
                    asset_type = "OBJECT"
                elif asset_name in data_from.worlds:
                    asset_type = "WORLD"
                elif asset_name in data_from.actions:
                    asset_type = "ACTION"
                else:
                    asset_type = "UNKNOWN"
        except Exception:
            asset_type = "UNKNOWN"

    # Load the asset to inspect its properties.
    tags = []
    editor_type = ""
    color_tag = "NONE"
    description = ""
    metadata = {}
    catalog_id = ""

    try:
        if asset_type == "NODETREE":
            # Load node group to inspect its type.
            ng, asset_data = _blmcp_load_asset(bpy, blend_path, "node_groups", asset_name)
            if ng is not None and asset_data is None:
                return _not_an_asset(asset_name, asset_type)
            if ng is not None:
                editor_type = _tree_type_name(ng.type)  # 'GeometryNodeTree' / 'ShaderNodeTree' / 'CompositorNodeTree'

                if hasattr(ng, "color_tag"):
                    color_tag = str(ng.color_tag)

                description = _blmcp_asset_description(ng, asset_data)

                if asset_data:
                    catalog_id = str(getattr(asset_data, "catalog_id", "") or "")
                    if hasattr(asset_data, "tags"):
                        for tag in asset_data.tags:
                            tags.append(tag.name)

                metadata = {
                    "node_count": len(ng.nodes),
                    "input_count": _socket_count(ng, "INPUT"),
                    "output_count": _socket_count(ng, "OUTPUT"),
                    "is_modifier": editor_type == "GeometryNodeTree",
                    "is_shader": editor_type == "ShaderNodeTree",
                    "is_compositor": editor_type == "CompositorNodeTree",
                }

                editor_names = {
                    "GeometryNodeTree": "Geometry Nodes",
                    "ShaderNodeTree": "Shader Editor",
                    "CompositorNodeTree": "Compositor",
                }
                metadata["editor_name"] = editor_names.get(editor_type, editor_type)

                # Preview image path.
                metadata["preview_image_path"] = _get_preview_path(ng)

        elif asset_type == "MATERIAL":
            mat, asset_data = _blmcp_load_asset(bpy, blend_path, "materials", asset_name)
            if mat is not None and asset_data is None:
                return _not_an_asset(asset_name, asset_type)
            if mat is not None:
                if hasattr(mat, "color_tag"):
                    color_tag = str(mat.color_tag)
                description = _blmcp_asset_description(mat, asset_data)
                if asset_data:
                    catalog_id = str(getattr(asset_data, "catalog_id", "") or "")
                    if hasattr(asset_data, "tags"):
                        for tag in asset_data.tags:
                            tags.append(tag.name)
                metadata = {
                    "has_nodes": mat.use_nodes if hasattr(mat, "use_nodes") else False,
                    "blend_method": str(mat.blend_method) if hasattr(mat, "blend_method") else "",
                }
                metadata["preview_image_path"] = _get_preview_path(mat)

        elif asset_type == "OBJECT":
            obj, asset_data = _blmcp_load_asset(bpy, blend_path, "objects", asset_name)
            if obj is not None and asset_data is None:
                return _not_an_asset(asset_name, asset_type)
            if obj is not None:
                if hasattr(obj, "color_tag"):
                    color_tag = str(obj.color_tag)
                description = _blmcp_asset_description(obj, asset_data)
                if asset_data:
                    catalog_id = str(getattr(asset_data, "catalog_id", "") or "")
                    if hasattr(asset_data, "tags"):
                        for tag in asset_data.tags:
                            tags.append(tag.name)
                metadata = {
                    "object_type": obj.type,
                    "vertex_count": len(obj.data.vertices) if hasattr(obj, "data") and hasattr(obj.data, "vertices") else 0,
                }
                metadata["preview_image_path"] = _get_preview_path(obj)

        elif asset_type == "COLLECTION":
            col, asset_data = _blmcp_load_asset(bpy, blend_path, "collections", asset_name)
            if col is not None and asset_data is None:
                return _not_an_asset(asset_name, asset_type)
            if col is not None:
                if hasattr(col, "color_tag"):
                    color_tag = str(col.color_tag)
                description = _blmcp_asset_description(col, asset_data)
                if asset_data:
                    catalog_id = str(getattr(asset_data, "catalog_id", "") or "")
                    if hasattr(asset_data, "tags"):
                        for tag in asset_data.tags:
                            tags.append(tag.name)
                metadata = {
                    "object_count": len(col.objects),
                    "child_collection_count": len(col.children),
                    "objects": [o.name for o in col.objects[:10]],
                }
                metadata["preview_image_path"] = _get_preview_path(col)

        elif asset_type == "WORLD":
            world, asset_data = _blmcp_load_asset(bpy, blend_path, "worlds", asset_name)
            if world is not None and asset_data is None:
                return _not_an_asset(asset_name, asset_type)
            if world is not None:
                if hasattr(world, "color_tag"):
                    color_tag = str(world.color_tag)
                description = _blmcp_asset_description(world, asset_data)
                if asset_data:
                    catalog_id = str(getattr(asset_data, "catalog_id", "") or "")
                    if hasattr(asset_data, "tags"):
                        for tag in asset_data.tags:
                            tags.append(tag.name)
                metadata = {
                    "use_nodes": world.use_nodes if hasattr(world, "use_nodes") else False,
                    "node_count": len(world.node_tree.nodes) if world.use_nodes and world.node_tree else 0,
                }
                metadata["preview_image_path"] = _get_preview_path(world)

        elif asset_type == "ACTION":
            action, asset_data = _blmcp_load_asset(bpy, blend_path, "actions", asset_name)
            if action is not None and asset_data is None:
                return _not_an_asset(asset_name, asset_type)
            if action is not None:
                if hasattr(action, "color_tag"):
                    color_tag = str(action.color_tag)
                description = _blmcp_asset_description(action, asset_data)
                if asset_data:
                    catalog_id = str(getattr(asset_data, "catalog_id", "") or "")
                    if hasattr(asset_data, "tags"):
                        for tag in asset_data.tags:
                            tags.append(tag.name)
                metadata = {
                    "frame_range": [action.frame_range[0], action.frame_range[1]],
                    # Blender 5.x layered actions: F-Curves live in each
                    # strip's channelbags (action.fcurves was removed).
                    "fcurves_count": sum(
                        len(cb.fcurves)
                        for layer in getattr(action, "layers", ())
                        for strip in layer.strips
                        for cb in getattr(strip, "channelbags", ())
                    ),
                }

        else:
            metadata = {"note": "Detailed inspection not supported for {:s}".format(asset_type)}

    except Exception as ex:
        return Result(
            status="error: Failed to inspect asset: {:s}".format(str(ex)),
            asset_name=asset_name,
            asset_type=asset_type,
            tags=[],
            editor_type="",
            color_tag="NONE",
            description="",
            metadata={},
        )

    return Result(
        status="ok",
        asset_name=asset_name,
        asset_type=asset_type,
        tags=tags,
        editor_type=editor_type,
        color_tag=color_tag,
        description=description,
        metadata=metadata,
        **_catalog_fields(library_name, catalog_id),
    )


def _not_an_asset(asset_name: str, asset_type: str) -> "Result":
    """The answer for a datablock of a library file that is not marked as an asset (#706)."""
    return Result(
        status="error: '{:s}' is not an asset: it is in the library's file but was not marked as an asset".format(asset_name),
        asset_name=asset_name,
        asset_type=asset_type,
        tags=[],
        editor_type="",
        color_tag="NONE",
        description="",
        metadata={},
    )


def _catalog_fields(library_name: str, catalog_id: Any) -> dict[str, str]:
    """``{"catalog": path, "catalog_id": UUID}`` for the asset's catalog UUID; empty strings for no catalog.

    The path comes from the library's ``blender_assets.cats.txt`` (empty when the file does not name it)."""
    uuid = catalog_uuid_or_empty(catalog_id)
    if not uuid:
        return {"catalog": "", "catalog_id": ""}
    entries, _notes = _catalog_entries_for(library_name, {})
    return describe_catalog(uuid, catalog_paths_by_uuid(entries))


def _socket_count(ng, direction: str) -> int:
    """Count interface sockets in a direction (``ng.interface.items_tree``).

    Sockets are per-type subclasses (``NodeTreeInterfaceSocketFloat``, ...),
    so ``item_type`` tells them from panels, not the class name.
    """
    interface = getattr(ng, "interface", None)
    if interface is not None and hasattr(interface, "items_tree"):
        count = 0
        for item in interface.items_tree:
            if item.item_type != "SOCKET":
                continue
            if getattr(item, "in_out", "") == direction:
                count += 1
        return count
    return 0


def _get_preview_path(datablock) -> str:
    """Return the preview image path for a datablock, or empty string."""
    try:
        if hasattr(datablock, "preview") and datablock.preview:
            # Blender preview image -- try to get the file path.
            preview = datablock.preview
            if hasattr(preview, "image_size_raw"):
                return ""  # In-memory only, no file path.
    except Exception:
        pass
    return ""
