"""Dreamer spike: worker on the Daydream fork of StreamDiffusion, with depth guidance and cached attention.

Throwaway (not shipped).  Runs in the environment of the fork (github.com/daydreamlive/StreamDiffusion, Apache-2.0):

    python stream_worker_dd.py --model <sd-turbo folder> --taesd <taesd folder> --controlnet <depth controlnet folder>
                               --port 8780 --t-index 25 [--cn-scale 0.6] [--cached-attn]

Same socket protocol as ``stream_worker.py``.  A request may carry two pictures (length = width*height*6):
the colour picture, then the guidance picture (depth, near is white).  The answer is always one picture.
"""

import argparse
import socket
import struct
import time

import numpy as np
import torch
from PIL import Image

from streamdiffusion import StreamDiffusionWrapper


def recv_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("closed")
        buf.extend(chunk)
    return bytes(buf)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--taesd", required=True)
    ap.add_argument("--controlnet", default="")
    ap.add_argument("--cn-scale", type=float, default=0.6)
    ap.add_argument("--controlnet-canny", default="", help="edge ControlNet; its edges are found in the colour picture itself")
    ap.add_argument("--canny-scale", type=float, default=0.5)
    ap.add_argument("--cached-attn", action="store_true")
    ap.add_argument("--port", type=int, default=8780)
    ap.add_argument("--width", type=int, default=512)
    ap.add_argument("--height", type=int, default=336)
    ap.add_argument("--t-index", type=int, nargs="+", default=[25])
    ap.add_argument("--prompt", default="a handmade terracotta clay vase with a painted cream zigzag pattern on a wooden table, "
                                        "studio product photo, soft daylight, shallow depth of field")
    args = ap.parse_args()

    kwargs = dict(
        model_id_or_path=args.model, t_index_list=args.t_index, mode="img2img", output_type="pt", vae_id=args.taesd,
        width=args.width, height=args.height, acceleration="none", use_tiny_vae=True, cfg_type="none", warmup=4,
        use_denoising_batch=True, seed=2, use_cached_attn=args.cached_attn,
    )
    nets, depth_index, canny_index = [], None, None
    if args.controlnet:
        depth_index = len(nets)
        nets.append({"model_id": args.controlnet, "conditioning_scale": args.cn_scale, "preprocessor": "passthrough",
                     "preprocessor_params": {"image_resolution": args.width}, "enabled": True})
    if args.controlnet_canny:
        canny_index = len(nets)
        nets.append({"model_id": args.controlnet_canny, "conditioning_scale": args.canny_scale, "preprocessor": "canny",
                     "preprocessor_params": {"low_threshold": 100, "high_threshold": 200}, "enabled": True})
    if nets:
        kwargs.update(use_controlnet=True, controlnet_config=nets)
    wrapper = StreamDiffusionWrapper(**kwargs)
    wrapper.prepare(prompt=args.prompt, negative_prompt="", num_inference_steps=50, guidance_scale=1.0)

    # Without TensorRT the fork (as of 2026-12-29) leaves the ControlNet on the CPU and every call then
    # fails quietly ("Expected all tensors to be on the same device"), giving unguided pictures.  Move it.
    moved = 0
    mod = getattr(wrapper.stream, "_controlnet_module", None)
    if mod is not None:
        for value in vars(mod).values():
            for item in (value if isinstance(value, (list, tuple)) else [value]):
                if isinstance(item, torch.nn.Module):
                    item.to(device="cuda", dtype=torch.float16)
                    moved += 1
    print("controlnet modules moved to the GPU:", moved, flush=True)

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", args.port))
    srv.listen(1)
    print("READY", args.port, args.t_index, "depth" if args.controlnet else "", "canny" if args.controlnet_canny else "",
          "cached_attn" if args.cached_attn else "", flush=True)
    while True:
        conn, _addr = srv.accept()
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            while True:
                w, h, n = struct.unpack("<III", recv_exact(conn, 12))
                if n == 0:
                    print("QUIT", flush=True)
                    return
                t0 = time.perf_counter()
                raw = np.frombuffer(recv_exact(conn, n), dtype=np.uint8)
                one = w * h * 3
                colour = Image.fromarray(raw[:one].reshape(h, w, 3))
                if depth_index is not None and n >= one * 2:
                    wrapper.update_control_image(depth_index, Image.fromarray(raw[one:one * 2].reshape(h, w, 3)))
                if canny_index is not None:
                    wrapper.update_control_image(canny_index, colour)
                y = wrapper(image=colour)
                if isinstance(y, (list, tuple)):
                    y = y[0]
                if y.dim() == 4:
                    y = y[0]
                out = (y.float().clamp(0, 1) * 255).round().to(torch.uint8).permute(1, 2, 0).contiguous().cpu().numpy().tobytes()
                conn.sendall(struct.pack("<III", w, h, len(out)) + out)
                print("%.1f" % ((time.perf_counter() - t0) * 1000.0), flush=True)
        except ConnectionError:
            pass
        finally:
            conn.close()


if __name__ == "__main__":
    main()
