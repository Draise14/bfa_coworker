"""Dreamer spike: a tiny StreamDiffusion worker that Blender can talk to over a local socket.

Throwaway (not shipped).  Runs in the StreamDiffusion environment:

    python stream_worker.py --model <sd-turbo folder> --taesd <taesd folder> --port 8765 --t-index 22 32

Protocol, one picture per request, on 127.0.0.1 only:
    request : 12-byte header  <width u32> <height u32> <length u32>, then width*height*3 bytes RGB, top row first
    answer  : the same header, then the result as RGB bytes of the same size
A request with length 0 asks the worker to quit.
"""

import argparse
import socket
import struct
import time

import numpy as np
import torch
from diffusers import AutoencoderTiny, StableDiffusionPipeline

from streamdiffusion import StreamDiffusion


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
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--width", type=int, default=512)
    ap.add_argument("--height", type=int, default=336)
    ap.add_argument("--t-index", type=int, nargs="+", default=[22, 32])
    ap.add_argument("--prompt", default="a handmade terracotta clay vase with a painted cream zigzag pattern on a wooden table, "
                                        "studio product photo, soft daylight, shallow depth of field")
    args = ap.parse_args()

    pipe = StableDiffusionPipeline.from_pretrained(args.model, torch_dtype=torch.float16, variant="fp16").to("cuda")
    stream = StreamDiffusion(pipe, t_index_list=args.t_index, torch_dtype=torch.float16, width=args.width, height=args.height,
                             cfg_type="none")
    stream.vae = AutoencoderTiny.from_pretrained(args.taesd).to(device="cuda", dtype=torch.float16)
    stream.prepare(prompt=args.prompt, num_inference_steps=50, guidance_scale=0.0)   # fixed start noise: same seed every picture

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", args.port))
    srv.listen(1)
    print("READY", args.port, args.t_index, flush=True)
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
                arr = np.frombuffer(recv_exact(conn, n), dtype=np.uint8).reshape(h, w, 3)
                x = torch.from_numpy(arr.copy()).to("cuda").permute(2, 0, 1).unsqueeze(0).to(torch.float16) / 255.0
                y = stream(x)
                y = ((y / 2 + 0.5).clamp(0, 1) * 255).round().to(torch.uint8)
                if y.dim() == 4:
                    y = y[0]
                out = y.permute(1, 2, 0).contiguous().cpu().numpy().tobytes()
                conn.sendall(struct.pack("<III", w, h, len(out)) + out)
                print("%.1f" % ((time.perf_counter() - t0) * 1000.0), flush=True)
        except ConnectionError:
            pass
        finally:
            conn.close()


if __name__ == "__main__":
    main()
