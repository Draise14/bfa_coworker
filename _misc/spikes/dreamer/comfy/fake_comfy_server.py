"""Fake ComfyUI HTTP server for the Dreamer spike.

This is a throwaway spike, not shipped code. It copies only the routes the
client uses. It does not generate images: the output is the uploaded source.
"""

import json
import struct
import threading
import uuid
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

DEFAULT_NODES = frozenset((
    "CheckpointLoaderSimple",
    "CLIPTextEncode",
    "LoadImage",
    "VAEEncode",
    "ControlNetLoader",
    "ControlNetApplyAdvanced",
    "KSampler",
    "VAEDecode",
    "SaveImage",
))


def _chunk(tag, data):
    return (
        struct.pack(">I", len(data)) + tag + data
        + struct.pack(">I", zlib.crc32(tag + data))
    )


def tiny_png():
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(b"\x00\x00\x00\x00"))
        + _chunk(b"IEND", b"")
    )


def parse_multipart(content_type, body):
    """Return {field name: (filename or None, bytes)}."""
    boundary = content_type.split("boundary=", 1)[1].split(";")[0].strip().strip('"')
    fields = {}
    # Every delimiter after the first is preceded by CRLF.
    for part in (b"\r\n" + body).split(b"\r\n--" + boundary.encode())[1:]:
        if part.startswith(b"--"):
            break
        head, _, data = part[2:].partition(b"\r\n\r\n")
        params = {}
        for line in head.decode("utf-8", "replace").split("\r\n"):
            if line.lower().startswith("content-disposition:"):
                for item in line.split(";")[1:]:
                    key, _, value = item.strip().partition("=")
                    params[key] = value.strip('"')
        if "name" in params:
            fields[params["name"]] = (params.get("filename"), data)
    return fields


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, work_seconds, known_nodes):
        super().__init__(address, _Handler)
        self.work_seconds = work_seconds
        self.known_nodes = set(DEFAULT_NODES if known_nodes is None else known_nodes)
        self.lock = threading.Lock()
        self.uploads = {}
        self.outputs = {}
        self.history = {}
        self.running = {}  # prompt_id -> (number, interrupt event)
        self.number = 0

    def run_job(self, prompt_id, workflow, interrupted):
        stopped = interrupted.wait(self.work_seconds)
        with self.lock:
            # /interrupt may land after the wait returned but before this lock.
            stopped = stopped or interrupted.is_set()
            self.running.pop(prompt_id, None)
            if stopped:
                self.history[prompt_id] = {
                    "outputs": {},
                    "status": {"status_str": "error", "completed": False},
                }
                return
            data = None
            for node in workflow.values():
                if node["class_type"] == "LoadImage":
                    # The first uploaded LoadImage wins: the source comes first.
                    data = self.uploads.get(node.get("inputs", {}).get("image"))
                    if data is not None:
                        break
            # ComfyUI numbers its files; the spec fixes this name, so the
            # fake overwrites it on every job.
            name = "dreamer_00001_.png"
            self.outputs[name] = tiny_png() if data is None else data
            save_id = next(
                (i for i, n in workflow.items() if n["class_type"] == "SaveImage"), "0"
            )
            self.history[prompt_id] = {
                "outputs": {
                    save_id: {
                        "images": [{"filename": name, "subfolder": "", "type": "output"}]
                    }
                },
                "status": {"status_str": "success", "completed": True},
            }


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def _send(self, code, body, content_type="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        server = self.server
        if url.path == "/system_stats":
            self._send(200, {
                "system": {"os": "fake"},
                "devices": [{"name": "fake", "vram_total": 0, "vram_free": 0}],
            })
        elif url.path == "/object_info":
            self._send(200, {name: {} for name in server.known_nodes})
        elif url.path.startswith("/history/"):
            prompt_id = url.path[len("/history/"):]
            with server.lock:
                entry = server.history.get(prompt_id)
            self._send(200, {} if entry is None else {prompt_id: entry})
        elif url.path == "/view":
            name = parse_qs(url.query).get("filename", [""])[0]
            with server.lock:
                data = server.outputs.get(name)
            if data is None:
                self._send(404, {"error": "no such file"})
            else:
                self._send(200, data, "image/png")
        elif url.path == "/queue":
            with server.lock:
                running = [[number, pid] for pid, (number, _) in server.running.items()]
            self._send(200, {"queue_running": running, "queue_pending": []})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        path = urlsplit(self.path).path
        server = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if path == "/upload/image":
            fields = parse_multipart(self.headers.get("Content-Type", ""), body)
            filename, data = fields.get("image", (None, b""))
            if not filename:
                self._send(400, {"error": "missing image"})
                return
            with server.lock:
                server.uploads[filename] = data
            self._send(200, {"name": filename, "subfolder": "", "type": "input"})
        elif path == "/prompt":
            self._prompt(body)
        elif path == "/interrupt":
            with server.lock:
                for _, interrupted in server.running.values():
                    interrupted.set()
            self._send(200, b"")
        else:
            self._send(404, {"error": "not found"})

    def _prompt(self, body):
        server = self.server
        try:
            workflow = json.loads(body)["prompt"]
            errors = {
                node_id: {"class_type": node["class_type"], "errors": ["unknown node class"]}
                for node_id, node in workflow.items()
                if node["class_type"] not in server.known_nodes
            }
        except (ValueError, KeyError, TypeError, AttributeError):
            self._send(400, {"error": {"type": "invalid_prompt"}, "node_errors": {}})
            return
        if errors:
            self._send(400, {"error": {"type": "invalid_prompt"}, "node_errors": errors})
            return
        prompt_id = str(uuid.uuid4())
        interrupted = threading.Event()
        with server.lock:
            server.number += 1
            number = server.number
            server.running[prompt_id] = (number, interrupted)
        threading.Thread(
            target=server.run_job, args=(prompt_id, workflow, interrupted), daemon=True
        ).start()
        self._send(200, {"prompt_id": prompt_id, "number": number})


def start(port=0, work_seconds=0.0, known_nodes=None):
    server = _Server(("127.0.0.1", port), work_seconds, known_nodes)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    ).start()
    return server, server.server_address[1]


def stop(server):
    with server.lock:
        for _, interrupted in server.running.values():
            interrupted.set()
    server.shutdown()
    server.server_close()
