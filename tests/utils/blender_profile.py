# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
One helper for every test that starts Blender or Bforartists (#752).

Blender writes the user's preferences (``userpref.blend``) when an extension is installed or
enabled.  On Windows ``HOME`` is not what Blender reads, so a test that only sets ``HOME`` still
touched the real profile.  ``BLENDER_USER_RESOURCES`` moves config, scripts and extensions at
once; the narrower ``BLENDER_USER_*`` variables override it when set, so they are cleared.

Use::

    from tests.utils.blender_profile import isolate_blender_profile
    env = isolate_blender_profile(os.environ.copy(), tmpdir)
"""

__all__ = (
    "PROFILE_ENV_VARS",
    "isolate_blender_profile",
)

import os

PROFILE_ENV_VARS = (
    "BLENDER_USER_CONFIG",
    "BLENDER_USER_SCRIPTS",
    "BLENDER_USER_EXTENSIONS",
    "BLENDER_USER_DATAFILES",
)


def isolate_blender_profile(env: dict, directory: str) -> dict:
    """Point the user files of Blender at ``<directory>/blender_user`` in ``env`` (changed in place and returned)."""
    for name in PROFILE_ENV_VARS:
        env.pop(name, None)
    profile = os.path.join(directory, "blender_user")
    os.makedirs(profile, exist_ok=True)
    env["BLENDER_USER_RESOURCES"] = profile
    return env
