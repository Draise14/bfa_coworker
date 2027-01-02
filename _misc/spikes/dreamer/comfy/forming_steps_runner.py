"""Dreamer spike: the dream forming, step by step, for chosen stops of the orbit run; and the numbers a film needs to push pixels about.  Throwaway (not shipped).

For each chosen stop the full dream (1024 px, started from the plain view at step 1 of 8) is run again and stopped after 1, 2, ... steps;
each time the dream's own guess of the finished picture is kept.  Same seed, so these are the very pictures the full dream passed through.

    python forming_steps_runner.py <spike temp folder> <pid of the image server this run may stop> <the orbit run's work folder> <stops, e.g. 4,8>
"""
import io
import json
import os
import subprocess
import sys
import time
import urllib.request
import zipfile

import numpy as np
from PIL import Image

T, PID, D, STOPS = sys.argv[1], int(sys.argv[2]), sys.argv[3], [int(x) for x in sys.argv[4].split(",")]
sys.path.insert(0, os.path.join(T, "comfy_scripts"))
from comfy_client import ComfyClient                              # noqa: E402
from orbit_redream_round_trip import N, WORDS, job               # noqa: E402
from round_trip_real import timed_job                             # noqa: E402

URL = "http://127.0.0.1:8199"
V, O = os.path.join(D, "views"), os.path.join(D, "forming")
os.makedirs(O, exist_ok=True)
for _ in range(150):
    try:
        urllib.request.urlopen(URL + "/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
client = ComfyClient(URL, timeout=900.0)
png = lambda im: (lambda b: (im.save(b, format="PNG"), b.getvalue())[1])(io.BytesIO())
R = {"seconds": {}}
try:
    for k in STOPS:
        src = Image.open(os.path.join(V, "view_o%02d.png" % k)).convert("RGB").resize((N, N), Image.LANCZOS)
        ups = {"dreamer_fs_ref.png": png(src), "dreamer_fs_start.png": png(src)}
        timed_job(client, job(WORDS, 41, ["dreamer_fs_ref.png"], N, 8, "dreamer_fs_start.png", 1), ups)      # loads the models; not timed
        R["seconds"]["o%02d" % k] = []
        for j in range(1, 8):                                     # 7 steps are left after starting at step 1
            t = time.perf_counter()
            data, _t = timed_job(client, job(WORDS, 41, ["dreamer_fs_ref.png"], N, 8, "dreamer_fs_start.png", 1, stop_after=j), ups)
            R["seconds"]["o%02d" % k].append(round(time.perf_counter() - t, 2))
            Image.open(io.BytesIO(data)).convert("RGB").resize((720, 720), Image.LANCZOS).save(os.path.join(O, "form_o%02d_s%d.jpg" % (k, j)), quality=90)
    print("FORMING DONE", json.dumps(R), flush=True)
except Exception as e:
    print("FORMING FAILED", repr(e)[:400], flush=True)
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (PID, PID)])
print("IMAGE SERVER STOPPED", flush=True)
z = zipfile.ZipFile(os.path.join(os.path.dirname(D), "forming.zip"), "w", zipfile.ZIP_DEFLATED)
for f in sorted(os.listdir(O)):
    z.write(os.path.join(O, f), f)
for k in STOPS:                                                   # where each pixel of the stop is in the scene, small enough to send
    P = np.load(os.path.join(V, "pos_o%02d.npy" % k))
    idx = (np.arange(720) * P.shape[0] / 720.0).astype(int)
    b = io.BytesIO()
    np.save(b, P[idx][:, idx].astype(np.float16))
    z.writestr("pos_o%02d.npy" % k, b.getvalue())
z.write(os.path.join(D, "cams.json"), "cams.json")
z.writestr("forming_results.json", json.dumps(R))
z.close()
print("RUNNER DONE", flush=True)
