"""Tests for the Dreamer ComfyUI spike (throwaway, not shipped code)."""

import json
import os
import time
import unittest

import fake_comfy_server
from comfy_client import ComfyClient, ComfyError, ComfyStopped

WORKFLOW_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "workflows", "img2img_depth_sdxl.json"
)


def load_workflow():
    with open(WORKFLOW_PATH, encoding="utf-8") as handle:
        return json.load(handle)


# Bytes that would expose sloppy multipart handling.
SOURCE = b"\x89PNG\r\n\x1a\n--fake\r\n\r\n" + bytes(range(256)) + b"\r\n"
IMAGES = {"SOURCE.png": SOURCE, "DEPTH.png": b"depth"}


class ComfySpikeTest(unittest.TestCase):
    def make(self, **kwargs):
        server, port = fake_comfy_server.start(**kwargs)
        self.addCleanup(fake_comfy_server.stop, server)
        return ComfyClient("http://127.0.0.1:%d" % port)

    def test_round_trip_returns_uploaded_bytes(self):
        result, timings = self.make().round_trip(load_workflow(), IMAGES)
        self.assertEqual(result, SOURCE)
        self.assertEqual(set(timings), {"upload", "submit", "wait", "fetch", "total"})
        self.assertGreaterEqual(timings["total"], timings["wait"])

    def test_unknown_node_class(self):
        client = self.make()
        workflow = load_workflow()
        workflow["99"] = {"class_type": "NoSuchNode", "inputs": {}}
        with self.assertRaises(ComfyError) as caught:
            client.submit(workflow)
        self.assertIn("99", caught.exception.details["node_errors"])
        self.assertEqual(client.missing_nodes(workflow), ["NoSuchNode"])

    def test_should_stop_interrupts_slow_job(self):
        client = self.make(work_seconds=2)
        prompt_id = client.submit(load_workflow())
        start = time.monotonic()
        with self.assertRaises(ComfyStopped):
            client.wait(prompt_id, should_stop=lambda: time.monotonic() - start > 0.2)
        # The server must record the interrupt before the job would have ended.
        with self.assertRaises(ComfyError) as caught:
            client.wait(prompt_id, timeout=0.5)
        # A timeout raises ComfyError too; only a recorded failure carries the status.
        self.assertEqual((caught.exception.details or {}).get("status_str"), "error")
        self.assertLess(time.monotonic() - start, 1.0)

    def test_draft_workflow_uses_core_nodes(self):
        classes = {node["class_type"] for node in load_workflow().values()}
        self.assertEqual(classes, set(fake_comfy_server.DEFAULT_NODES))

    def test_two_round_trips(self):
        client = self.make()
        for data in (SOURCE, SOURCE[::-1]):
            result, _ = client.round_trip(load_workflow(), {"SOURCE.png": data})
            self.assertEqual(result, data)


if __name__ == "__main__":
    unittest.main()
