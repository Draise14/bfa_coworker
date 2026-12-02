# SPDX-FileCopyrightText: 2026 Blender Authors
#
# SPDX-License-Identifier: GPL-3.0-or-later

r"""
Build script for the Coworker extension.

Step1 - Set the build environment like this in Powershell:
#    $env:BLENDER_BIN="D:\Software\Blender\stable\blender-5.2.0-lts.fbe6228777e7\blender.exe"
#    python build_addon.py

Step2 - Usage:
    python build_addon.py                  # Build the addon
    python build_addon.py --install        # Build and install
    python build_addon.py --install --enable  # Build, install, and enable
    python build_addon.py --repo-tag v1.1.38  # Build + installer + list in extensions/index.json

Every build also writes the Coworker Installer zip (bfa_coworker_installer.zip, no version in the name)
next to the Coworker zip; pass --no-installer to skip it.  See extension_repo.py.

The environment will persist, or use this command with the path to the Blender executable, example:
    python build_addon.py --blender "C:\3D_Stuff\Devbuild\bforartists.exe"

What the script does to your Blender / Bforartists profile (#752):
  * The build step (``extension build``) runs with ``--factory-startup`` and with
    BLENDER_USER_RESOURCES pointed at a temporary folder that is removed afterwards: it reads
    and writes nothing in your real profile.
  * ``--install`` runs ``extension install-file`` WITHOUT ``--factory-startup``: your own
    preferences are loaded, so what Blender saves (``--enable`` saves the preferences, to list the
    add-on as enabled) is your preferences plus Coworker, never the factory ones.  A broken
    add-on of yours may print a traceback there; the install still goes on, and the script prints
    Blender's exit code and the last lines of its output when it fails.
  * Before that step the script asks the binary where its config folder is, and copies
    ``userpref.blend`` to ``userpref.blend.before-coworker-install.<YYYYMMDD-HHMMSS>`` next to it
    (a new copy before every install; the newest 5 are kept, older ones of exactly that name are
    deleted, nothing else in the folder is touched) and prints where.  If the file is less than
    half the size of the copy just made afterwards, the script prints a loud warning with the
    command that puts that copy back (PowerShell and cmd on Windows).
  * Without a copy the install does not run: exit code 4, unless ``--install-without-copy`` is
    given.  A profile with no ``userpref.blend`` yet is no failure: there is nothing to copy.
  * The install's output is shown as it comes (it can take a while when your add-ons load), with a
    10 minute limit.  It runs without ``--online-mode``: a local file needs no network.
  * The stale installed copy of the extension (``extensions/user_default/<id>``) is removed only in
    the version folder the script installs into, and the script prints what it removes; if it is a
    link, or is still there afterwards (Bforartists open?), the install stops.
"""

import argparse
import collections
import datetime
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

# Paths relative to this script.
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ADDON_DIR = os.path.join(SCRIPT_DIR, "addon", "bfa_coworker")
MCP_SRC_DIR = os.path.join(SCRIPT_DIR, "mcp")
# The addon will have vendor/deps/ (pip-installed pure-Python deps)
# and vendor/blmcp/ (blmcp source package) instead of a bundled .venv.
# (The old vendor/python_env/ layout was not portable across machines
# because uv-created venvs hardcode the base Python path in pyvenv.cfg.)
VENDOR_DIR = os.path.join(ADDON_DIR, "vendor")
VENDOR_DEPS_DIR = os.path.join(VENDOR_DIR, "deps")
VENDOR_BLMCP_DIR = os.path.join(VENDOR_DIR, "blmcp")
# Old layout — kept for cleanup.
VENDOR_VENV_DIR = os.path.join(VENDOR_DIR, "python_env")
DIST_DIR = os.path.join(SCRIPT_DIR, "releases")
# Folders of the add-on that stay out of the built zip: the copies of Bforartists' icon
# SVGs the operator icons are composed from (#563; the composed SVGs and PNGs ship).
SOURCE_ONLY = ("icons/wand/bfa_src/", "icons/captions/src/")

# Find Blender executable.
def find_blender() -> str:
    """Find the Blender (or Bforartists) binary.

    Resolution order:
    1. ``BLENDER_BIN`` environment variable.
    2. ``blender`` / ``bforartists`` on PATH.
    3. Common install locations on Windows.
    4. Literal ``"blender"`` as last resort (will fail with a clear error).
    """
    blender = os.environ.get("BLENDER_BIN")
    if blender:
        return blender

    # Try PATH candidates — Bforartists ships as "bforartists" not "blender".
    for name in ("blender", "bforartists", "blender.exe", "bforartists.exe"):
        found = shutil.which(name)
        if found:
            return found

    # Probe common Windows install locations.
    if sys.platform == "win32":
        import glob as _glob
        for pattern in (
            "C:/3D_Stuff/Devbuild/bforartists.exe",
            "C:/Program Files/Blender Foundation/Blender/*/blender.exe",
            "C:/Program Files/Bforartists/Bforartists/*/bforartists.exe",
        ):
            matches = _glob.glob(pattern)
            if matches:
                return max(matches)  # Highest version.

    return "blender"


# The Python of the oldest supported Blender (5.2 ships 3.13).  The zip is ALWAYS checked
# against this, whichever Python installed the packages: a different Python (a 3.11 in
# BLENDER_PYTHON, a future Blender with 3.14) stops the build unless --allow-other-python.
DEFAULT_TARGET_PYTHON = (3, 13)
# The ``pip --version`` check on Blender's Python timed out at 10 s on a cold disk and the
# build then quietly used the system Python (#683).  Give it a minute, and one more try.
PIP_CHECK_TIMEOUT = 60
PIP_CHECK_ATTEMPTS = 2


class BuildPythonError(Exception):
    """The Python the build needs cannot be used; the message says what and how to go on."""


def _blender_python_candidates(blender_bin: str) -> list:
    """Where Blender's bundled Python may live next to *blender_bin*."""
    blender_dir = os.path.dirname(blender_bin)
    names = ("python.exe", "python3.13", "python3", "python")
    roots = [blender_dir]
    if os.path.isdir(blender_dir):
        roots += [os.path.join(blender_dir, entry) for entry in sorted(os.listdir(blender_dir))]
    # macOS app bundle: Blender.app/Contents/MacOS/Blender, Python in Contents/Resources/<ver>/.
    resources = os.path.join(os.path.dirname(blender_dir), "Resources")
    if os.path.isdir(resources):
        roots += [resources] + [os.path.join(resources, entry) for entry in sorted(os.listdir(resources))]
    found = [os.path.join(root, "python", "bin", name) for root in roots for name in names]
    return [c for c in found if os.path.isfile(c)]


def _find_blender_python(environ=None):
    """Blender's bundled Python: ``(path, warning)``.  *path* is ``""`` when not found.

    ``BLENDER_PYTHON`` wins when it exists.  When it points at a file that does not exist,
    the build does not stop on it if ``BLENDER_BIN`` leads to a Python: it falls through
    to that one and returns a *warning* naming the stale path (which the caller prints).
    """
    environ = os.environ if environ is None else environ
    warning = ""
    blender_py = environ.get("BLENDER_PYTHON")
    if blender_py:
        if os.path.isfile(blender_py):
            return blender_py, ""
        warning = ("BLENDER_PYTHON points to {:s}, which does not exist; unset it or fix it."
                   .format(blender_py))
    blender_bin = environ.get("BLENDER_BIN")
    if blender_bin:
        found = _blender_python_candidates(blender_bin)
        if found:
            return found[0], warning
    return "", warning


def _pip_check(py: str, run=subprocess.run, timeout: int = PIP_CHECK_TIMEOUT,
               attempts: int = PIP_CHECK_ATTEMPTS):
    """Ask *py* for ``pip --version``.  Returns ``(ok, why_not)``; retries once on a timeout."""
    why = ""
    for attempt in range(1, attempts + 1):
        print("  Checking pip on {:s} (up to {:d} s, attempt {:d} of {:d})...".format(
            py, timeout, attempt, attempts), flush=True)
        try:
            result = run([py, "-m", "pip", "--version"], capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            why = "no answer within {:d} s (attempt {:d} of {:d})".format(timeout, attempt, attempts)
            continue
        except (FileNotFoundError, OSError) as exc:
            return False, "could not be started: {!s}".format(exc)
        if result.returncode == 0:
            return True, ""
        why = "pip --version exited with code {:d}: {:s}".format(
            result.returncode, (result.stderr or result.stdout or "").strip()[-200:])
    return False, why


def _python_version(py: str, run=subprocess.run, timeout: int = PIP_CHECK_TIMEOUT):
    """``(major, minor)`` of the interpreter *py*, or ``None``."""
    try:
        result = run([py, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                     capture_output=True, text=True, timeout=timeout)
        major, minor = result.stdout.strip().split(".")
        return int(major), int(minor)
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError, ValueError):
        return None


def _select_python(environ=None, run=subprocess.run, allow_other: bool = False,
                   other_candidates=None, which=shutil.which):
    """Choose the Python that installs the bundled packages.

    Returns ``(python, target_version, cross)``.  *python* is ``"uv"`` for uv; *target_version*
    is always ``DEFAULT_TARGET_PYTHON``; *cross* says the installer is not Blender's own
    Python for that version, so it must be told to fetch wheels for the target
    (``_pip_target_args``).  Blender's Python is the only default (#458).  When it cannot be
    found or used, or is another version than the target, the build stops
    (``BuildPythonError``) unless *allow_other* names another interpreter on purpose; the
    tag check after the build then decides.
    """
    target = DEFAULT_TARGET_PYTHON
    blender_py, warning = _find_blender_python(environ)
    if warning:
        print("  WARNING: " + warning + (" Using the Blender next to BLENDER_BIN instead."
                                        if blender_py else ""))
    problem = ""
    if blender_py:
        ok, why = _pip_check(blender_py, run=run)
        if ok:
            version = _python_version(blender_py, run=run)
            if version == target:
                return blender_py, target, False
            problem = ("Blender's Python ({:s}) is Python {:s}, not {:d}.{:d}, the version the "
                       "zip must carry packages for.".format(
                           blender_py, "{:d}.{:d}".format(*version) if version else "of unknown version", *target))
        else:
            problem = "Blender's Python ({:s}) cannot be used: {:s}.".format(blender_py, why)
    else:
        problem = ("Blender's Python was not found (set BLENDER_BIN to the Blender or "
                   "Bforartists executable, or BLENDER_PYTHON to its python.exe).")
        if warning:
            problem = warning + " " + problem
    if not allow_other:
        raise BuildPythonError(
            "ERROR: " + problem + "\n"
            "  Nothing was built, so no zip with packages for the wrong Python can come out of this.\n"
            "  To go on: run the build again (a cold disk is often just slow the first time), or\n"
            "  point BLENDER_PYTHON at Blender's python.exe, or pass --allow-other-python to\n"
            "  install the packages with another interpreter for Python {:d}.{:d} (the wheels are\n"
            "  checked afterwards and the build fails if they do not fit).".format(*target))

    print("  WARNING: " + problem)
    print("  WARNING: --allow-other-python: using another interpreter; wheels are requested for "
          "Python {:d}.{:d} and checked after the build.".format(*target))
    # uv first: it evaluates environment markers for the target Python, pip does not.
    if which("uv"):
        return "uv", target, True
    if other_candidates is None:
        other_candidates = ([blender_py] if blender_py else []) + [sys.executable]
        for name in ("python", "python3"):
            py = which(name)
            if py and py not in other_candidates:
                other_candidates.append(py)
    for py in other_candidates:
        ok, _why = _pip_check(py, run=run)
        if ok:
            return py, target, True
    raise BuildPythonError(
        "ERROR: no other Python with pip (and no uv) was found either. Install pip or uv, "
        "or fix Blender's Python and build without --allow-other-python. By hand: "
        'uv pip install --target deps/ "mcp[cli]>=1.2.0,<2.0.0" pyyaml docutils')


def _pip_target_args(python: str, target, cross: bool, platform: str = None, machine: str = None) -> list:
    """Extra install arguments that make another interpreter fetch wheels for the target.

    Note: pip with ``--python-version`` still evaluates environment markers (``sys_platform``,
    ``python_version``) against the machine's own Python; uv evaluates them for the target.
    """
    if not cross:
        return []
    platform = platform or sys.platform
    machine = (machine or _machine()).lower()
    version = "{:d}.{:d}".format(*target)
    if python == "uv":
        args = ["--no-build", "--python-version", version]
        if platform == "win32":
            args += ["--python-platform",
                     "aarch64-pc-windows-msvc" if machine == "arm64" else "x86_64-pc-windows-msvc"]
        return args
    args = ["--python-version", version, "--only-binary=:all:"]
    if platform == "win32":
        args += ["--platform", "win_arm64" if machine == "arm64" else "win_amd64"]
    return args


def _machine() -> str:
    import platform
    return platform.machine()


# ---------------------------------------------------------------------------
# Wheel tags inside the built zip (#683)
# ---------------------------------------------------------------------------

def _expected_platform_ok(plat: str, sys_platform: str = None, machine: str = None) -> bool:
    """Is the platform part of a wheel tag one this OS and CPU can load?"""
    sys_platform = sys_platform or sys.platform
    machine = (machine or _machine()).lower()
    arm = machine in ("arm64", "aarch64")
    parts = plat.split(".")          # a tag may list several, e.g. manylinux1.manylinux2014
    if sys_platform == "win32":
        return all(p == ("win_arm64" if arm else "win_amd64") for p in parts)
    if sys_platform == "darwin":
        want = ("arm64", "universal2") if arm else ("x86_64", "universal2")
        return all(p.startswith("macosx_") and p.rpartition("_")[2] in want for p in parts)
    cpu = "aarch64" if arm else "x86_64"
    return all(p.startswith(("manylinux", "musllinux", "linux_")) and cpu in p for p in parts)


def check_zip_tags(zip_path: str, target=DEFAULT_TARGET_PYTHON, sys_platform: str = None,
                   machine: str = None):
    """Compare the wheel and binary tags inside a built zip with the target Python.

    Fine: pure-Python wheels (``none-any``), ``abi3`` wheels for the target or older, wheels
    and ``.pyd``/``.so`` files for exactly the target (``cp313``) on this platform,
    ``pythoncomNNN.dll`` / ``pywintypesNNN.dll`` of the target.

    Returns ``(summary, problems)``: *summary* maps each wheel tag to how many wheels carry
    it; *problems* is a list of ``"file: what is wrong"`` lines (empty when all fit).
    """
    import re
    import zipfile
    cp = "cp{:d}{:d}".format(*target)
    digits = "{:d}{:d}".format(*target)
    summary: dict = {}
    problems: list = []
    with zipfile.ZipFile(zip_path) as z:
        for name in z.namelist():
            if name.endswith(".dist-info/WHEEL"):
                for line in z.read(name).decode("utf-8", "replace").splitlines():
                    if not line.startswith("Tag:"):
                        continue
                    tag = line[4:].strip()
                    summary[tag] = summary.get(tag, 0) + 1
                    py, _, rest = tag.partition("-")
                    abi, _, plat = rest.partition("-")
                    if abi == "none" and plat == "any":
                        continue
                    if not _expected_platform_ok(plat, sys_platform, machine):
                        problems.append("{:s}: tag {:s} is for another platform".format(name, tag))
                    elif abi == "abi3":
                        m = re.fullmatch(r"cp(\d)(\d+)", py)
                        if not m or (int(m.group(1)), int(m.group(2))) > tuple(target):
                            problems.append("{:s}: tag {:s} needs a newer Python than {:s}".format(name, tag, cp))
                    elif abi == "none":
                        # Platform wheel without extension modules (py3-none-win_amd64): any
                        # Python of that family loads it; cpXY-none needs XY not above the target.
                        m = re.fullmatch(r"cp(\d)(\d+)", py)
                        if m and (int(m.group(1)), int(m.group(2))) > tuple(target):
                            problems.append("{:s}: tag {:s} needs a newer Python than {:s}".format(name, tag, cp))
                    elif abi != cp:
                        problems.append("{:s}: tag {:s} is not for {:s}".format(name, tag, cp))
            # Windows: x.cp313-win_amd64.pyd; Linux / macOS: x.cpython-313-x86_64-linux-gnu.so.
            m = re.search(r"\.(?:cp|cpython-)(\d+)[-.][\w.-]*\.(?:pyd|so)$", name)
            if m and m.group(1) != digits:
                problems.append("{:s}: binary built for Python {:s}, not {:s}".format(name, m.group(1), digits))
            m = re.search(r"/(?:pythoncom|pywintypes)(\d+)\.dll$", name)
            if m and m.group(1) != digits:
                problems.append("{:s}: pywin32 library for Python {:s}, not {:s}".format(name, m.group(1), digits))
    if not summary:
        problems.append("no wheel metadata (*.dist-info/WHEEL) found: no bundled packages in this zip?")
    return summary, problems


def _report_tag_check(zip_path: str, python: str, target, sys_platform: str = None,
                      machine: str = None) -> bool:
    """Print the tag check for *zip_path*; True when it passes."""
    summary, problems = check_zip_tags(zip_path, target, sys_platform, machine)
    print("  Wheel tags in the zip: " + (", ".join(
        "{:s} x{:d}".format(t, n) for t, n in sorted(summary.items())) or "none"))
    print("  Target: Python {:d}.{:d} (cp{:d}{:d}), installed with {:s}".format(
        target[0], target[1], target[0], target[1], python))
    if problems:
        print("ERROR: the zip carries packages for the wrong Python ({:d} problem(s)):".format(len(problems)))
        for line in problems:
            print("  - " + line)
        return False
    print("  Tag check passed.")
    return True


def _bundle_deps_and_source(allow_other_python: bool = False):
    """Install MCP dependencies and copy blmcp source into the addon's vendor directory.

    This replaces the old approach of copying the uv-managed .venv (which was
    not portable because pyvenv.cfg hardcodes a machine-specific Python path).

    New layout::

        vendor/
        ├── deps/          # pip-installed pure-Python packages (mcp, pyyaml, docutils)
        └── blmcp/         # blmcp source package (copied from mcp/blmcp/)

    Installs with Blender's Python.  If that cannot be used the build stops (#683);
    ``allow_other_python`` lets another interpreter do it, asked for wheels of the target
    Python.  Returns ``(python, target_version)`` for the tag check after the build.
    """
    print("=" * 60)
    print("Bundling MCP dependencies and source into extension...")

    # Choose and check the Python FIRST: a refused build leaves vendor/ as it was (#683).
    pip_python, target, cross = _select_python(allow_other=allow_other_python)
    print("  Python for the packages: {:s} (target Python {:d}.{:d}{:s})".format(
        pip_python, target[0], target[1],
        ", installing for it from another interpreter" if cross else ", Blender's own"))
    extra = _pip_target_args(pip_python, target, cross)

    # Clean old vendor/python_env/ if it exists.
    if os.path.isdir(VENDOR_VENV_DIR):
        print("  Removing old vendor/python_env/ (non-portable layout)...")
        shutil.rmtree(VENDOR_VENV_DIR)

    # Clean any previous vendor/deps/ and vendor/blmcp/.
    if os.path.isdir(VENDOR_DEPS_DIR):
        shutil.rmtree(VENDOR_DEPS_DIR)
    if os.path.isdir(VENDOR_BLMCP_DIR):
        shutil.rmtree(VENDOR_BLMCP_DIR)

    # Step 1: Install dependencies into vendor/deps/.
    os.makedirs(VENDOR_DEPS_DIR, exist_ok=True)
    print("  Installing dependencies to {:s}...".format(VENDOR_DEPS_DIR))

    if pip_python == "uv":
        pip_cmd = [
            "uv", "pip", "install",
            "--target", VENDOR_DEPS_DIR,
            # Pin below 2.0: FastMCP was removed from mcp 2.0.0, but blmcp
            # imports ``from mcp.server.fastmcp import FastMCP``.
            "mcp[cli]>=1.2.0,<2.0.0",
            "pyyaml",
            "docutils",
        ]
        pip_cmd += extra
        if sys.platform == "win32":
            pip_cmd.append("pywin32")
    else:
        pip_cmd = [
            pip_python, "-m", "pip", "install",
            "--target", VENDOR_DEPS_DIR,
            "--no-compile",  # Skip .pyc to save space.
            "mcp[cli]>=1.2.0,<2.0.0",
            "pyyaml",
            "docutils",
        ]
        pip_cmd += extra
        if sys.platform == "win32":
            pip_cmd.append("pywin32")

    result = subprocess.run(pip_cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print("ERROR: pip install failed with exit code {:d}".format(result.returncode))
        print("stdout:", result.stdout[-500:])
        print("stderr:", result.stderr[-500:])
        sys.exit(1)
    print("  Dependencies installed successfully.")

    # Remove __pycache__ from deps to save space.
    for root, dirs, _files in os.walk(VENDOR_DEPS_DIR):
        if '__pycache__' in dirs:
            shutil.rmtree(os.path.join(root, '__pycache__'))

    # Step 2: Copy blmcp source into vendor/blmcp/.
    blmcp_src = os.path.join(SCRIPT_DIR, "mcp", "blmcp")
    if not os.path.isdir(blmcp_src):
        print("ERROR: {:s} not found".format(blmcp_src))
        sys.exit(1)
    shutil.copytree(
        blmcp_src, VENDOR_BLMCP_DIR,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    print("  Copied blmcp package to {:s}".format(VENDOR_BLMCP_DIR))

    print("Bundled successfully!")
    return pip_python, target


# --- Profile safety (#752) -------------------------------------------------------------------
# The profile variables Blender reads, most general first: ``BLENDER_USER_RESOURCES`` sets all of
# them and the others override it when set, so an isolated profile clears the others.
PROFILE_ENV_VARS = ("BLENDER_USER_CONFIG", "BLENDER_USER_SCRIPTS", "BLENDER_USER_EXTENSIONS",
                    "BLENDER_USER_DATAFILES")
USERPREF_NAME = "userpref.blend"
SAFETY_PREFIX = "userpref.blend.before-coworker-install."
# The only file names the script ever deletes: the dated copies it made itself.
SAFETY_COPY_RE = re.compile(r"userpref\.blend\.before-coworker-install\.\d{8}-\d{6}")
SAFETY_KEEP = 5
CONFIG_MARK = "BFA_CONFIG_DIR="
EXTENSIONS_MARK = "BFA_EXTENSIONS_DIR="
PROFILE_QUERY = ("import bpy; print('{:s}' + bpy.utils.user_resource('CONFIG')); "
                 "print('{:s}' + bpy.utils.user_resource('EXTENSIONS'))").format(CONFIG_MARK, EXTENSIONS_MARK)
OUTPUT_TAIL_LINES = 15
QUERY_TIMEOUT = 300
INSTALL_TIMEOUT = 600
EXT_ID_RE = re.compile(r"[A-Za-z0-9_]+")
# Exit codes of the install step.
EXIT_NO_COPY = 4
EXIT_TIMEOUT = 5
EXIT_STALE = 6


class NoCopy(Exception):
    """No copy of the preferences could be made; the message says why."""


def _say(text: str = "", stream=None) -> None:
    """Print a line that can never raise: an unencodable character becomes ``?``."""
    stream = stream or sys.stdout
    enc = getattr(stream, "encoding", None) or "utf-8"
    try:
        stream.write(text.encode(enc, "replace").decode(enc, "replace") + "\n")
        stream.flush()
    except (OSError, ValueError):
        pass


def _isolated_environ(profile_dir: str, environ=None) -> dict:
    """A copy of the environment in which Blender's user files live in ``profile_dir``."""
    env = dict(os.environ if environ is None else environ)
    for name in PROFILE_ENV_VARS:
        env.pop(name, None)
    env["BLENDER_USER_RESOURCES"] = profile_dir
    return env


def _query_profile(blender: str, environ=None, run=None):
    """Ask the binary for its user config and extensions folders (read only).

    Runs in the user's own environment, with ``--factory-startup`` so no add-on of theirs
    starts; nothing is saved.  Returns ``(config_dir, extensions_dir, problem)``: an entry is
    None when the binary did not answer, and ``problem`` then says why.
    """
    run = run or subprocess.run
    cmd = [blender, "--background", "--factory-startup", "--python-expr", PROFILE_QUERY]
    try:
        # Blender writes UTF-8 whatever the code page of this console is.
        result = run(cmd, env=environ, capture_output=True, text=True, encoding="utf-8", errors="replace",
                     timeout=QUERY_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, None, "the question to {:s} timed out after {:d} s".format(blender, QUERY_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, None, "{:s} could not be started: {!s}".format(blender, exc)
    found = {}
    for line in (getattr(result, "stdout", "") or "").splitlines():
        for mark in (CONFIG_MARK, EXTENSIONS_MARK):
            if line.startswith(mark):
                found[mark] = line[len(mark):].strip()
    config = found.get(CONFIG_MARK) or None
    extensions = found.get(EXTENSIONS_MARK) or None
    problem = None
    if not config:
        problem = "{:s} did not say where its config folder is (exit code {!s})".format(
            blender, getattr(result, "returncode", "?"))
    return (os.path.normpath(config) if config else None,
            os.path.normpath(extensions) if extensions else None, problem)


def _restore_lines(copy: str, target: str, platform: str = None) -> list:
    """The command lines that put the copy back, labelled for the shell they are typed in."""
    if (platform or sys.platform) == "win32":
        return ['PowerShell:  Copy-Item -Force "{:s}" "{:s}"'.format(copy, target),
                'cmd:         copy /Y "{:s}" "{:s}"'.format(copy, target)]
    return ['cp "{:s}" "{:s}"'.format(copy, target)]


def _is_link(path: str) -> bool:
    """A symbolic link or, on Windows, a junction / any reparse point."""
    if os.path.islink(path):
        return True
    try:
        attrs = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & 0x400)         # FILE_ATTRIBUTE_REPARSE_POINT


def _prune_copies(config_dir: str, keep: int = SAFETY_KEEP) -> None:
    """Delete the dated copies older than the newest ``keep``; nothing else in the folder is touched."""
    names = sorted(n for n in os.listdir(config_dir) if SAFETY_COPY_RE.fullmatch(n)
                   and os.path.isfile(os.path.join(config_dir, n)) and not _is_link(os.path.join(config_dir, n)))
    for name in names[:-keep] if keep > 0 else names:
        try:
            os.remove(os.path.join(config_dir, name))
            _say("  Removed an old copy: {:s}".format(name))
        except OSError as exc:
            _say("  Could not remove the old copy {:s}: {!s}".format(name, exc))


def _safety_copy(config_dir, stamp: str):
    """Copy ``userpref.blend`` to ``userpref.blend.before-coworker-install.<stamp>`` before the install.

    Returns ``(userpref_path, copy_path, size)``, or None when the profile has no preferences
    file yet (a fresh install: nothing to lose).  Raises ``NoCopy`` when a copy could not be made.
    """
    if not config_dir:
        raise NoCopy("the config folder is not known")
    if not os.path.isdir(config_dir):
        raise NoCopy("the answer could not be used: the config folder it named is not a folder: {:s}"
                     .format(config_dir))
    src = os.path.join(config_dir, USERPREF_NAME)
    if not os.path.isfile(src):
        _say("  No preferences file yet in {:s}: nothing to copy.".format(config_dir))
        return None
    copy = os.path.join(config_dir, SAFETY_PREFIX + stamp)
    try:
        size = os.path.getsize(src)
        shutil.copy2(src, copy)
        if os.path.getsize(copy) != size:
            raise OSError("the copy has another size than the file")
    except OSError as exc:
        raise NoCopy("the copy of {:s} failed: {!s}".format(src, exc))
    _say("  Copy of your preferences: {:s}".format(copy))
    try:
        _prune_copies(config_dir)
    except OSError as exc:
        _say("  WARNING: the old copies could not be listed: {!s}".format(exc))
    return src, copy, size


def _check_userpref_size(saved) -> bool:
    """After the install: a loud warning when the preferences file shrank to under half.

    Compares with the copy just made and names it.  Returns True when the file looks fine.
    """
    if not saved:
        return True
    src, copy, size_before = saved
    size_after = os.path.getsize(src) if os.path.isfile(src) else 0
    if size_after * 2 < size_before:
        bar = "!" * 70
        _say(bar)
        _say("WARNING: your preferences file shrank from {:d} to {:d} bytes during the install.".format(
            size_before, size_after))
        _say("It may have been reset.  Your copy from before the install is kept here:")
        _say("  {:s}".format(copy))
        _say("To put it back (close Blender first):")
        for line in _restore_lines(copy, src):
            _say("  " + line)
        _say(bar)
        return False
    return True


def _remove_stale_extension(extensions_dir, ext_id: str) -> bool:
    """Remove ``<extensions>/user_default/<id>`` of the version being installed into, only.

    Returns False (after saying why) when it is still there afterwards: Blender would then load a
    half-deleted add-on, so the install must not go on.
    """
    if not extensions_dir:
        _say("  The extensions folder is not known: no stale copy of {:s} was looked for.".format(ext_id))
        return True
    ext_dir = os.path.join(extensions_dir, "user_default", ext_id)
    if not os.path.lexists(ext_dir):
        _say("  No stale installed extension at {:s}.".format(ext_dir))
        return True
    if _is_link(ext_dir):
        _say("  WARNING: {:s} is a link (or junction) and was left alone: remove the link by hand "
             "and build again.".format(ext_dir))
        return False
    _say("  Removing stale installed extension: {:s}".format(ext_dir))
    shutil.rmtree(ext_dir, ignore_errors=True)
    if os.path.lexists(ext_dir):
        _say("  WARNING: {:s} could not be removed completely: is Bforartists open?".format(ext_dir))
        return False
    return True


def _build_extension(blender: str, source_dir: str, output_dir: str, environ=None, run=None) -> int:
    """``extension build`` with the user files of the process in a throwaway folder."""
    run = run or subprocess.run
    profile = tempfile.mkdtemp(prefix="bfa_build_profile_")
    try:
        cmd = [
            blender,
            "--background",
            "--factory-startup",
            "--command", "extension", "build",
            "--source-dir", source_dir,
            "--output-dir", output_dir,
        ]
        return run(cmd, env=_isolated_environ(profile, environ)).returncode
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def _run_streaming(cmd, environ, timeout: float, tail, popen=None):
    """Run ``cmd``, writing its output line by line as it comes; returns ``(exit_code, timed_out)``.

    The output is decoded as UTF-8 (bad bytes replaced) and written so that no character can
    raise; the last lines also go into ``tail`` (a deque) for the failure message.  On a timeout
    the child is killed.
    """
    popen = popen or subprocess.Popen
    proc = popen(cmd, env=environ, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def pump():
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                tail.append(line)
                _say(line)
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    timed_out = False
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
    reader.join(10)
    return proc.returncode, timed_out


def _install_extension(blender: str, zip_path: str, ext_id: str, enable: bool, environ=None, run=None,
                       popen=None, stamp: str = None, allow_no_copy: bool = False,
                       timeout: float = INSTALL_TIMEOUT) -> int:
    """``extension install-file`` into the user's profile, with their preferences loaded (#752).

    No ``--factory-startup``: what Blender saves is the user's preferences plus the extension.
    Without a copy of ``userpref.blend`` the install does not run (exit code 4) unless
    ``allow_no_copy``.
    """
    run = run or subprocess.run
    if stamp is None:
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")      # one call; every copy uses it
    if not EXT_ID_RE.fullmatch(ext_id or ""):
        _say("ERROR: the extension id {!r} is not letters, digits and underscores: nothing was installed.".format(ext_id))
        return 1
    config_dir, extensions_dir, problem = _query_profile(blender, environ, run)
    if config_dir:
        _say("  Config folder: {:s}".format(config_dir))
    saved = None
    try:
        if problem:
            raise NoCopy(problem)
        saved = _safety_copy(config_dir, stamp)
    except NoCopy as exc:
        if not allow_no_copy:
            _say("ERROR: no copy of your preferences could be made: {!s}.".format(exc))
            _say("The install was NOT run.  Pass --install-without-copy to go ahead without a copy.")
            return EXIT_NO_COPY
        _say("WARNING: no copy of your preferences was made ({!s}); going on because of "
             "--install-without-copy.".format(exc))
    if not _remove_stale_extension(extensions_dir, ext_id):
        _say("ERROR: the stale copy of the extension is still there: the install was NOT run.")
        return EXIT_STALE
    # No --online-mode: installing a local file needs no network, and with the user's preferences
    # loaded it would switch online access on for their add-ons during the run.
    install_cmd = [
        blender,
        "--background",
        "--command", "extension", "install-file", zip_path,
        "--repo", "user_default",
    ]
    if enable:
        install_cmd.append("--enable")
    tail = collections.deque(maxlen=OUTPUT_TAIL_LINES)
    code, timed_out = 1, False
    try:
        code, timed_out = _run_streaming(install_cmd, environ, timeout, tail, popen)
    finally:
        _check_userpref_size(saved)
    if timed_out:
        _say("ERROR: the install did not finish within {:d} s and Blender was stopped.".format(int(timeout)))
        return EXIT_TIMEOUT
    if code != 0:
        _say("ERROR: Install failed with exit code {!s}".format(code))
        if tail:
            _say("Last lines of Blender's output:")
            for line in tail:
                _say("  " + line)
        return code if isinstance(code, int) and code != 0 else 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the Coworker extension.")
    parser.add_argument("--install", action="store_true", help="Install after build")
    parser.add_argument("--enable", action="store_true", help="Enable after install")
    parser.add_argument("--blender", default=find_blender(), help="Blender executable path")
    parser.add_argument("--output-dir", default=DIST_DIR, help="Output directory for the .zip")
    parser.add_argument("--no-installer", action="store_true",
                        help="Skip building the Coworker Installer zip (bundles the Coworker zip)")
    parser.add_argument("--repo-tag", default="",
                        help="Release tag (e.g. v1.1.38): also list the built zip in extensions/index.json "
                             "at that release's download URL (issue #86)")
    parser.add_argument("--install-without-copy", action="store_true",
                        help="With --install: go ahead even when no copy of userpref.blend could be made "
                             "first (without this flag the install stops with exit code 4, #752)")
    parser.add_argument("--allow-other-python", action="store_true",
                        help="If Blender's Python cannot be used, install the packages with another "
                             "interpreter (asked for Python 3.13 wheels; the zip is checked afterwards). "
                             "Without this flag the build stops instead (#683)")
    args = parser.parse_args()

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print("Build started at: {:s}".format(now))

    os.makedirs(args.output_dir, exist_ok=True)

    # Step 0: Bundle MCP deps and source into vendor/.
    # Compiled packages (pydantic_core, rpds) must match Blender's Python, not this
    # script's: 1.1.42 shipped cp312 builds that Python 3.13 can't load (#458).  Use
    # the Blender this build found unless BLENDER_BIN / BLENDER_PYTHON say otherwise.
    if not os.environ.get("BLENDER_BIN") and os.path.isfile(args.blender):
        os.environ["BLENDER_BIN"] = args.blender
    try:
        pip_python, target = _bundle_deps_and_source(args.allow_other_python)
    except BuildPythonError as exc:
        print(str(exc))
        return 2

    # Step 1: Build.
    print("\n" + "=" * 60)
    print("Building extension from: {:s}".format(ADDON_DIR))
    print("Output to: {:s}".format(args.output_dir))
    print("=" * 60)

    returncode = _build_extension(args.blender, ADDON_DIR, args.output_dir)
    if returncode != 0:
        print("ERROR: Build failed with exit code {:d}".format(returncode))
        return returncode

    # Find the newest built zip (by modification time).
    zips = [os.path.join(args.output_dir, f) for f in os.listdir(args.output_dir) if f.endswith(".zip")]
    if not zips:
        print("ERROR: No .zip file found in {:s}".format(args.output_dir))
        return 1

    zip_path = max(zips, key=os.path.getmtime)
    print("Built: {:s}".format(zip_path))

    # Repack the zip so all files are inside a top-level folder named after
    # the extension ID.  Blender's drag-and-drop installer requires this
    # structure; the "extension build" command produces a flat zip.
    import zipfile as _zf
    ext_id = "bfa_coworker"
    ext_ver = "0.0.0"
    # Read id and version from the manifest inside the zip.
    with _zf.ZipFile(zip_path, "r") as _z:
        if "blender_manifest.toml" in _z.namelist():
            _raw = _z.read("blender_manifest.toml").decode("utf-8")
            for _line in _raw.splitlines():
                if _line.startswith("id "):
                    ext_id = _line.split("=", 1)[1].strip().strip('"').strip("'")
                elif _line.startswith("version "):
                    ext_ver = _line.split("=", 1)[1].strip().strip('"').strip("'")
    repacked_path = zip_path + ".repacked"
    with _zf.ZipFile(zip_path, "r") as zin:
        with _zf.ZipFile(repacked_path, "w", compression=_zf.ZIP_DEFLATED) as zout:
            for orig_name in zin.namelist():
                # Skip directories and __pycache__/.pyc files.
                if orig_name.endswith("/"):
                    continue
                if "__pycache__" in orig_name or orig_name.endswith(".pyc"):
                    continue
                if orig_name.startswith(SOURCE_ONLY):
                    continue        # kept in the repo for whoever edits them, not shipped
                try:
                    data = zin.read(orig_name)
                except Exception:
                    print("  Skipping unreadable entry: {:s}".format(orig_name))
                    continue
                info = _zf.ZipInfo("{:s}/{:s}".format(ext_id, orig_name))
                info.compress_type = _zf.ZIP_DEFLATED
                zout.writestr(info, data)
    # Replace the original zip with the repacked one.
    # On Windows, os.replace() may fail if the zip is locked
    # (Explorer preview, antivirus, etc.). Remove first, then rename.
    try:
        os.replace(repacked_path, zip_path)
    except PermissionError:
        import time as _time
        _time.sleep(1.0)
        if os.path.exists(zip_path):
            os.remove(zip_path)
        os.rename(repacked_path, zip_path)
    print("Repacked: {:s} (top-level folder: {:s}/)".format(zip_path, ext_id))

    # Step 1a (#683): the packages in the zip must be for the target Python.
    if not _report_tag_check(zip_path, pip_python, target):
        os.remove(zip_path)
        print("  Removed {:s} so it cannot be mistaken for a release. Fix the Python and build again.".format(zip_path))
        if os.path.normcase(os.path.abspath(args.output_dir)) == os.path.normcase(os.path.abspath(DIST_DIR)):
            print("  The output folder is releases/: the tracked zip this overwrote can be restored with "
                  "`git checkout -- releases/{:s}`.".format(os.path.basename(zip_path)))
        return 3

    # Step 1b (issue #86): the Coworker Installer -- one download that adds
    # the update repository and installs this zip into it.
    sys.path.insert(0, SCRIPT_DIR)
    import extension_repo
    if not args.no_installer:
        installer_path = extension_repo.build_installer(zip_path, args.output_dir)
        print("Installer: {:s}".format(installer_path))

    # Step 1c (issue #86): list the zip in the extension repository.  Commit
    # extensions/index.json AFTER the release with this tag is published --
    # Blender downloads the zip from that release.
    if args.repo_tag:
        entry = extension_repo.index_entry(zip_path, extension_repo.RELEASE_ASSET_URL.format(
            tag=args.repo_tag, filename=os.path.basename(zip_path)))
        extension_repo.save_index(extension_repo.upsert(extension_repo.load_index(), entry))
        print("Listed in extensions/index.json: {:s} {:s}".format(entry["id"], entry["version"]))
        print("Drag-to-install link: {:s}".format(extension_repo.drag_install_url(entry)))

    # Step 2: Install (optional).
    if args.install:
        print("\n" + "=" * 60)
        print("Installing extension...")
        print("=" * 60)
        code = _install_extension(args.blender, zip_path, ext_id, args.enable,
                                  allow_no_copy=args.install_without_copy)
        if code != 0:
            return code
        print("Installed successfully!")
        if args.enable:
            print("Extension enabled!")

    print("\nDone!")
    return 0


if __name__ == "__main__":
    sys.exit(main())