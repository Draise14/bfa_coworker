"""Minimal ComfyUI HTTP client for the Dreamer spike.

This is a throwaway spike, not shipped code. Standard library only, no bpy.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


class ComfyError(Exception):
    """A request or a job failed. ``details`` holds the server's JSON, if any."""

    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details


class ComfyStopped(Exception):
    """The caller asked to stop while waiting for a job."""


class ComfyClient:
    def __init__(self, base_url="http://127.0.0.1:8188", timeout=10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.client_id = str(uuid.uuid4())

    def _request(self, path, data=None, headers=None, method=None):
        req = urllib.request.Request(
            self.base_url + path, data=data, headers=headers or {}, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as ex:
            body = ex.read().decode("utf-8", "replace")
            try:
                details = json.loads(body)
            except ValueError:
                details = body
            raise ComfyError("HTTP %d on %s: %s" % (ex.code, path, body), details) from ex

    def _get_json(self, path):
        return json.loads(self._request(path))

    def system_stats(self):
        return self._get_json("/system_stats")

    def node_classes(self):
        return set(self._get_json("/object_info"))

    def missing_nodes(self, workflow):
        used = {node["class_type"] for node in workflow.values()}
        return sorted(used - self.node_classes())

    def upload_image(self, name, data_bytes):
        boundary = uuid.uuid4().hex
        safe_name = name.replace('"', "_").replace("\r", "_").replace("\n", "_")
        parts = []
        for field, value in (("type", "input"), ("overwrite", "true")):
            parts.append(
                (
                    "--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                    % (boundary, field, value)
                ).encode()
            )
        parts.append(
            (
                "--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"%s\"\r\n"
                "Content-Type: application/octet-stream\r\n\r\n" % (boundary, safe_name)
            ).encode()
        )
        parts.append(data_bytes)
        parts.append(("\r\n--%s--\r\n" % boundary).encode())
        headers = {"Content-Type": "multipart/form-data; boundary=" + boundary}
        return json.loads(self._request("/upload/image", b"".join(parts), headers))

    def submit(self, workflow):
        body = json.dumps({"prompt": workflow, "client_id": self.client_id}).encode()
        reply = self._request("/prompt", body, {"Content-Type": "application/json"})
        return json.loads(reply)["prompt_id"]

    def wait(self, prompt_id, poll=0.05, timeout=120, should_stop=None):
        deadline = time.monotonic() + timeout
        while True:
            if should_stop is not None and should_stop():
                self.interrupt()
                raise ComfyStopped(prompt_id)
            entry = self._get_json("/history/" + urllib.parse.quote(prompt_id)).get(prompt_id)
            if entry is not None:
                status = entry.get("status", {})
                if status.get("status_str") == "error":
                    raise ComfyError("job %s failed" % prompt_id, status)
                return [
                    image
                    for output in entry.get("outputs", {}).values()
                    for image in output.get("images", [])
                ]
            if time.monotonic() >= deadline:
                raise ComfyError("timed out waiting for job %s" % prompt_id)
            time.sleep(poll)

    def fetch_image(self, ref):
        query = urllib.parse.urlencode(
            {key: ref.get(key, "") for key in ("filename", "subfolder", "type")}
        )
        return self._request("/view?" + query)

    def interrupt(self):
        self._request("/interrupt", b"", method="POST")

    def round_trip(self, workflow, images):
        """Upload ``images``, run ``workflow``, return (first output bytes, timings).

        The workflow is submitted as given: its LoadImage inputs must already
        name the uploaded files.
        """
        timings = {}
        start = mark = time.perf_counter()

        def lap(stage):
            nonlocal mark
            now = time.perf_counter()
            timings[stage] = now - mark
            mark = now

        for name, data in images.items():
            self.upload_image(name, data)
        lap("upload")
        prompt_id = self.submit(workflow)
        lap("submit")
        refs = self.wait(prompt_id)
        lap("wait")
        if not refs:
            raise ComfyError("job %s produced no image" % prompt_id)
        result = self.fetch_image(refs[0])
        lap("fetch")
        timings["total"] = mark - start
        return result, timings
