import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cuda_area_probe as area
import cuda_check as cuda


class CudaCheckTests(unittest.TestCase):
    def test_gpu_and_container_evidence(self):
        with patch.object(cuda, "output", side_effect=[
            "GPU-test, Sample, 8192, 3012, 53", "GPU-test, 21, 2910",
        ]):
            snapshot = cuda.gpu_sample()
        self.assertEqual(cuda.gpu_evidence([snapshot], {21}), [])
        self.assertTrue(cuda.gpu_evidence([snapshot], {32}))
        self.assertTrue(cuda.gpu_evidence([snapshot], {21}, {99}))
        with patch.object(cuda, "output", return_value="GPU-test, Sample, 12288, 3000, 15"):
            with self.assertRaises(ValueError):
                cuda.gpu_sample()

    def test_ignore_client_overheads_and_idle_slots(self):
        inference = {"start": 4, "end": 5.2, "engine_seconds": 1}
        # Possible service start spans 4.0–4.2. Only an observation within 4.2–5.0 counts.
        self.assertEqual(area.overlap_seconds(inference, [(4.1, 4.15), (5.01, 5.1)]), 0)
        self.assertGreater(area.overlap_seconds(inference, [(4.4, 4.41)]), 0)
        with patch.object(area, "urlopen", return_value=io.BytesIO(b'[{"is_processing": false}]')):
            self.assertFalse(area.active_slots("http://vlm/slots"))

    def test_area_cpu_fallback_cannot_pass(self):
        result = {"engine_meta": {"effective_device": "cpu", "elapsed_ms": 12},
                  "overlay_png_b64": "value", "instances": []}
        with patch.object(area, "urlopen", return_value=io.BytesIO(json.dumps(result).encode())):
            with self.assertRaisesRegex(RuntimeError, "CUDA inference"):
                area.area_request("http://area/v1/infer", b"{}")

    def test_benchmark_failure_stored_with_elapsed_time_and_exit_code(self):
        def failing(cmd, **kwargs):
            Path(cmd[-1]).write_text(json.dumps({"errors": ["failed"], "jobs": []}))
            return subprocess.CompletedProcess(cmd, 7)

        with tempfile.TemporaryDirectory() as tmp, patch.object(cuda.subprocess, "run", side_effect=failing), \
             patch.object(cuda, "gpu_sample", return_value={"gpu_percent": 20, "used_mib": 140, "compute_mib": {7: 120}}):
            args = SimpleNamespace(output_dir=Path(tmp), url="http://example.invalid", interval=.05, timeout=5)
            result = cuda.benchmark(args, "solo", {7})
        self.assertEqual(result["benchmark_exit_code"], 7)
        self.assertGreaterEqual(result["seconds"], 0)
        self.assertIn("benchmark exited 7", result["errors"])

    def test_two_live_processes_and_eof_stop(self):
        # Run the real helper and its two threads over the same stdin/stdout protocol as docker exec.
        # Replace only the container's OCR/area endpoints with timed deterministic functions.
        prefix = """
import sys, time
sys.path.insert(0, sys.argv[1])
import cuda_area_probe as helper
def slot(_url):
    time.sleep(.004)
    return {active}
def infer(_url, _body):
    t = time.monotonic()
    time.sleep(.08)
    return dict(start=t, end=time.monotonic(), engine_seconds=.075, device='cuda:0')
helper.active_slots, helper.area_request = slot, infer
sys.exit(helper.main())
"""
        real_popen = subprocess.Popen
        def benchmark(*args):
            time.sleep(.34)
            return {"errors": [], "benchmark_exit_code": 0}

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            image = folder / "sample.png"
            image.write_bytes(b"sample")
            args = SimpleNamespace(area_image=image, model_name="model", model_file="file.pth", area_url="http://area",
                                   slots_url="http://slots", area_container="test-area", output_dir=folder)
            for active in (True, False):
                def run_worker(command, **kwargs):
                    self.assertEqual(command[:4], ["docker", "exec", "-i", "test-area"])
                    return real_popen([sys.executable, "-u", "-c", prefix.format(active=active), str(cuda.HERE)], **kwargs)

                with patch.object(cuda.subprocess, "Popen", side_effect=run_worker), \
                     patch.object(cuda, "benchmark", side_effect=benchmark), patch.object(cuda, "container_pids", return_value={4}):
                    result = cuda.concurrent(args, {3})
                self.assertEqual(result["area_probe_exit_code"], 0 if active else 1)
                self.assertEqual(bool(result["area"]["requests_overlapping_active_ocr"]), active)
                self.assertEqual(bool(result["errors"]), not active)


if __name__ == "__main__":
    unittest.main()
