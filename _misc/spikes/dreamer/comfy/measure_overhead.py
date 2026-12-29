"""Measure HTTP + polling overhead against the fake server (spike code).

Loopback only, no image generation.
"""

import json
import math
import os
import platform
import statistics
import struct
import zlib

import fake_comfy_server
from comfy_client import ComfyClient

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = 30
STAGES = ("upload", "submit", "wait", "fetch", "total")


def make_png(w, h):
    """Return an 8-bit RGB PNG of a gradient."""

    def chunk(tag, data):
        return (
            struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data))
        )

    reds = [x * 255 // max(w - 1, 1) for x in range(w)]
    rows = bytearray()
    for y in range(h):
        green = y * 255 // max(h - 1, 1)
        rows.append(0)  # filter: none
        for red in reds:
            rows += bytes((red, green, (red + green) // 2))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(rows)))
        + chunk(b"IEND", b"")
    )


def p90(values):
    """Nearest-rank 90th percentile."""
    return sorted(values)[math.ceil(0.9 * len(values)) - 1]


def main():
    with open(os.path.join(HERE, "workflows", "img2img_depth_sdxl.json"), encoding="utf-8") as f:
        workflow = json.load(f)
    server, port = fake_comfy_server.start(work_seconds=0.0)
    report = {
        "runs": RUNS,
        "python": platform.python_version(),
        "note": "fake server on loopback, no generation; one image uploaded per round trip",
        "sizes": {},
    }
    try:
        client = ComfyClient("http://127.0.0.1:%d" % port)
        for size in (512, 1024):
            png = make_png(size, size)
            samples = []
            for _ in range(RUNS):
                result, timings = client.round_trip(workflow, {"SOURCE.png": png})
                if result != png:
                    raise RuntimeError("round trip changed the payload")
                samples.append(timings)
            report["sizes"]["%dx%d" % (size, size)] = {
                "payload_bytes": len(png),
                "ms": {
                    stage: {
                        "median": round(statistics.median(s[stage] for s in samples) * 1000, 2),
                        "p90": round(p90([s[stage] for s in samples]) * 1000, 2),
                    }
                    for stage in STAGES
                },
            }
    finally:
        fake_comfy_server.stop(server)

    text = json.dumps(report, indent=2)
    print(text)
    os.makedirs(os.path.join(HERE, "results"), exist_ok=True)
    with open(os.path.join(HERE, "results", "overhead_fake_server.json"), "w", encoding="utf-8") as f:
        f.write(text + "\n")


if __name__ == "__main__":
    main()
