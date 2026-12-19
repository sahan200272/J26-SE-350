"""Device selection (CPU/GPU) and resource monitoring."""

from __future__ import annotations

import time
import unittest
from unittest import mock

from hub_speech_pipeline.common import device, resources


class ResolveDeviceTest(unittest.TestCase):
    def test_cpu_is_always_cpu(self):
        with mock.patch.object(device, "torch_cuda_available", return_value=True):
            self.assertEqual(device.resolve_device("cpu"), "cpu")

    def test_auto_uses_gpu_only_when_available(self):
        with mock.patch.object(device, "torch_cuda_available", return_value=True):
            self.assertEqual(device.resolve_device("auto", "torch"), "cuda")
        with mock.patch.object(device, "torch_cuda_available", return_value=False):
            self.assertEqual(device.resolve_device("auto", "torch"), "cpu")
        with mock.patch.object(device, "ctranslate2_cuda_available", return_value=False):
            self.assertEqual(device.resolve_device("auto", "ctranslate2"), "cpu")

    def test_cuda_without_gpu_is_an_error_not_a_fallback(self):
        with mock.patch.object(device, "ctranslate2_cuda_available", return_value=False):
            with self.assertRaises(device.DeviceUnavailable):
                device.resolve_device("cuda", "ctranslate2")
        with mock.patch.object(device, "torch_cuda_available", return_value=True):
            self.assertEqual(device.resolve_device("cuda", "torch"), "cuda")

    def test_bad_choice(self):
        with self.assertRaises(ValueError):
            device.resolve_device("gpu")

    def test_compute_type(self):
        self.assertEqual(device.default_compute_type("cpu"), "int8")
        self.assertEqual(device.default_compute_type("cuda"), "float16")

    def test_this_machine(self):  # real call; the i5 laptop has no CUDA torch build
        self.assertIn(device.resolve_device("auto", "torch"), ("cpu", "cuda"))


class HardwareTest(unittest.TestCase):
    def test_hardware_info_fields(self):
        info = resources.hardware_info()
        for key in ("os", "cpu", "cpu_logical_cores", "ram_total_gb", "python", "gpus"):
            self.assertIn(key, info)
        self.assertGreater(info["ram_total_gb"], 0)
        self.assertIsInstance(info["gpus"], list)

    def test_nvidia_smi_parsing(self):
        out = mock.Mock(returncode=0, stdout="0, NVIDIA GeForce RTX 3060 Laptop GPU, 560.94, 6144\n")
        with mock.patch.object(resources.shutil, "which", return_value="nvidia-smi"), \
                mock.patch.object(resources.subprocess, "run", return_value=out):
            gpus = resources.gpu_info()
        self.assertEqual(gpus, [{"index": 0, "name": "NVIDIA GeForce RTX 3060 Laptop GPU", "driver": "560.94",
                                 "vram_total_mb": 6144.0}])

    def test_na_values(self):
        self.assertIsNone(resources._num("[N/A]"))


class MonitorTest(unittest.TestCase):
    def test_stage_summaries_and_since(self):
        m = resources.ResourceMonitor(interval_s=0.02).start()
        with m.stage("a"):
            sum(i * i for i in range(200000))
            time.sleep(0.06)
        since = m.mark()
        with m.stage("b"):
            time.sleep(0.03)
        m.stop()
        all_stages = m.stage_summaries()
        self.assertEqual(list(all_stages), ["a", "b"])
        self.assertGreaterEqual(all_stages["a"]["samples"], 2)
        self.assertGreater(all_stages["a"]["process_rss_mb"]["max"], 0)
        self.assertEqual(list(m.stage_summaries(since)), ["b"])
        self.assertIsNone(all_stages["a"]["gpu_util_percent"] if not m._gpu else None)

    def test_gpu_readings_with_fake_nvidia_smi(self):
        m = resources.ResourceMonitor(gpu_interval_s=0)
        m._gpu = True
        with mock.patch.object(resources, "_nvidia_smi", return_value=[["57", "2048"]]):
            with m.stage("asr"):
                pass
        s = m.summary("asr")
        self.assertEqual(s["gpu_samples"], 1)
        self.assertEqual(s["gpu_util_percent"], {"mean": 57.0, "max": 57.0})
        self.assertEqual(s["gpu_mem_used_mb"], {"mean": 2048.0, "max": 2048.0})


if __name__ == "__main__":
    unittest.main()
