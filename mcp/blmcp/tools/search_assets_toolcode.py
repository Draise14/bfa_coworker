# SPDX-FileCopyrightText: 2026 Blender Authors
# (Bforartists-maintained fork)
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Tool-code for searching across asset libraries.
"""

__all__ = (
    "Result",
    "Params",
    "main",
)

from typing import Any, NamedTuple

# @include_begin: _asset_index_shared.py
# @include_end


class Result(NamedTuple):
    status: str
    query: str
    matches: list[dict[str, Any]]
    total_found: int


class Params(NamedTuple):
    query: str
    library_name: str = ""
    asset_type: str = ""


# How long the fallback may keep the window busy in one call; the index makes the search complete (#706).
_BLMCP_SEARCH_BUDGET_S = 5.0


def main(params: Params) -> Result:
    query, library_name, asset_type = params.query, params.library_name, params.asset_type
    """Search across asset libraries by name, tag, and description.

    Matches are returned when the query appears in the asset name,
    any of its tags, or its description text.
    """
    import bpy  # pylint: disable=import-error
    import os

    import time

    matches = []
    query_lower = query.lower()
    deadline = time.monotonic() + _BLMCP_SEARCH_BUDGET_S
    cut_short = False

    try:
        for lib in bpy.context.preferences.filepaths.asset_libraries:
            if library_name and lib.name != library_name:
                continue
            lib_path = str(lib.path) if lib.path else ""
            if not lib_path or not os.path.isdir(lib_path):
                continue

            # Fast path: match against the on-disk metadata index (Tier 3d
            # Phase C). This never appends datablocks into the session, so
            # searching is cheap and leaves bpy.data untouched.
            index = _blmcp_index_ensure(lib_path, bpy)
            if isinstance(index, dict):
                assets = index.get("assets")
                if isinstance(assets, dict):
                    for name_i, entry in assets.items():
                        if not isinstance(entry, dict):
                            continue
                        entry_type = str(entry.get("type", ""))
                        if asset_type and entry_type != asset_type:
                            continue
                        haystack = "{} {} {}".format(
                            str(name_i).lower(),
                            " ".join(str(t).lower() for t in entry.get("tags", [])),
                            str(entry.get("description", "") or "").lower(),
                        )
                        if query_lower not in haystack:
                            continue
                        matches.append({
                            "name": str(name_i),
                            "type": entry_type,
                            "library": lib.name,
                            "file": str(entry.get("file", "") or "").rsplit("/", 1)[-1],
                        })
                        if len(matches) >= 20:
                            break
                if len(matches) >= 20:
                    break
                continue

            # Fallback: scan blend files for assets.
            for root, _dirs, files in os.walk(lib_path):
                for f in files:
                    if not f.endswith(".blend"):
                        continue
                    blend_path = os.path.join(root, f)
                    if time.monotonic() > deadline:
                        cut_short = True
                        break
                    # Try to open and scan for assets.  The names are listed inside the load block; the
                    # tags and descriptions are read after it has closed (#706).
                    try:
                        with _blmcp_load_assets_only(bpy, blend_path) as (data_from, _data_to):
                            listed = {kind: list(getattr(data_from, attr)) for kind, attr in _BLMCP_ASSET_ATTR.items()}
                        for kind in ("MATERIAL", "NODETREE", "OBJECT", "WORLD", "COLLECTION", "ACTION"):
                            if asset_type and asset_type != kind:
                                continue
                            for asset_name in listed[kind]:
                                if time.monotonic() > deadline:
                                    cut_short = True
                                    break
                                if _matches_query(blend_path, asset_name, kind, query_lower):
                                    matches.append({
                                        "name": asset_name,
                                        "type": kind,
                                        "library": lib.name,
                                        "file": f,
                                    })
                    except Exception:
                        continue  # Skip files that can't be opened.

                    # Limit results.
                    if len(matches) >= 20:
                        break
                if len(matches) >= 20:
                    break
            if len(matches) >= 20:
                break

    except Exception as ex:
        return Result(
            status="error: {:s}".format(str(ex)),
            query=query,
            matches=[],
            total_found=0,
        )

    status = "ok"
    if cut_short:
        # No separate note field exists: the status line (still starting with "ok") carries it.
        status = ("ok: the search was cut short after {:g} s (this library has no index yet, so each asset is "
                  "opened to be read); the matches are incomplete. Once the index is built the search is "
                  "complete and fast; ask again in a few minutes".format(_BLMCP_SEARCH_BUDGET_S))
    return Result(
        status=status,
        query=query,
        matches=matches[:20],
        total_found=len(matches),
    )


def _matches_query(blend_path: str, asset_name: str, asset_type: str, query_lower: str) -> bool:
    """Check if an asset matches the query by name, tags, or description."""
    # Fast path: name match.
    if query_lower in asset_name.lower():
        return True

    # Slower path: inspect asset_data for tags and description.
    attr = _BLMCP_ASSET_ATTR.get(asset_type)
    if not attr:
        return False
    try:
        import bpy  # pylint: disable=import-error

        # Appended to be read, removed again at once: the open file is left as it was (#702).
        with _blmcp_remove_appended(bpy):
            datablock, asset_data = _blmcp_load_asset(bpy, blend_path, attr, asset_name)
            if datablock is None or asset_data is None:
                return False        # not there, or not an asset: its own description does not count (#706)

            # Check description (the asset's, #706).
            if query_lower in _blmcp_asset_description(datablock, asset_data).lower():
                return True

            # Check tags.
            if asset_data is not None and hasattr(asset_data, "tags"):
                for tag in asset_data.tags:
                    if query_lower in tag.name.lower():
                        return True

    except Exception:
        pass

    return False


def _blmcp_load_assets_only(bpy, blend_path: str):
    """``bpy.data.libraries.load`` that lists only the assets of the file (the other datablocks are not listed)."""
    try:
        return bpy.data.libraries.load(blend_path, assets_only=True)
    except TypeError:
        return bpy.data.libraries.load(blend_path)
