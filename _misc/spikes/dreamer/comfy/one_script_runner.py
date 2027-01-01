"""Dreamer spike: wait for the image server, run one script against it, stop the server (only the process given and its children).

    python one_script_runner.py <pid of the image server> <script> [its arguments...]
"""
import subprocess
import sys
import time
import urllib.request

for _ in range(150):
    try:
        urllib.request.urlopen("http://127.0.0.1:8199/system_stats", timeout=2)
        break
    except Exception:
        time.sleep(1)
subprocess.run([sys.executable, "-B"] + sys.argv[2:])
pid = int(sys.argv[1])
subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -eq %d -or $_.ParentProcessId -eq %d } | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" % (pid, pid)])
print("RUNNER DONE", flush=True)
