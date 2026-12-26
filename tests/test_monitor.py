"""CPU/RAM math, NVIDIA CSV parsing and the system monitor."""

from __future__ import annotations

import os
import time
import unittest

from dock import monitor


def gpu(index=0, used_mb=9000.0, total_mb=16000.0, pct=None, name="Test GPU"):
    if pct is None:
        pct = round(used_mb * 100.0 / total_mb, 1) if total_mb else None
    return {
        "index": index,
        "name": name,
        "utilPct": 5.0,
        "memUsedMb": used_mb,
        "memTotalMb": total_mb,
        "memUsedPct": pct,
        "tempC": 60.0,
    }


class CsvAndMathTests(unittest.TestCase):
    def test_to_float(self):
        self.assertEqual(monitor._to_float(" 12.5 "), 12.5)
        self.assertEqual(monitor._to_float("0"), 0.0)
        for value in (None, "", "N/A", "Not Supported", "[N/A]", "abc"):
            self.assertIsNone(monitor._to_float(value), value)

    def test_parse_gpu_csv(self):
        text = (
            "0, NVIDIA GeForce RTX 5060 Ti, 12, 9000, 16311, 55\n"
            "1, NVIDIA GeForce RTX 5060 Ti, N/A, N/A, 16311, N/A\n"
            "bad,row\n"
            "x, Not a gpu, 1, 2, 3, 4\n"
        )
        gpus = monitor.parse_gpu_csv(text)
        self.assertEqual(len(gpus), 2)
        first, second = gpus
        self.assertEqual(first["index"], 0)
        self.assertEqual(first["name"], "NVIDIA GeForce RTX 5060 Ti")
        self.assertEqual(first["utilPct"], 12.0)
        self.assertEqual(first["memUsedMb"], 9000.0)
        self.assertEqual(first["memTotalMb"], 16311.0)
        self.assertEqual(first["memUsedPct"], round(9000 * 100.0 / 16311, 1))
        self.assertEqual(first["tempC"], 55.0)
        self.assertIsNone(second["utilPct"])
        self.assertIsNone(second["memUsedMb"])
        self.assertIsNone(second["memUsedPct"])
        self.assertIsNone(second["tempC"])

    def test_cpu_percent(self):
        prev = (100, 200, 300)
        curr = (150, 300, 400)
        # idle +50, kernel +100, user +100 -> 150/200 busy = 75%
        self.assertEqual(monitor.cpu_percent(prev, curr), 75.0)
        self.assertIsNone(monitor.cpu_percent(None, curr))
        self.assertIsNone(monitor.cpu_percent(prev, None))
        self.assertIsNone(monitor.cpu_percent(prev, prev))

    def test_gpus_over_threshold(self):
        gpus = [gpu(0, pct=56.2), gpu(1, pct=10.0), gpu(2)]
        gpus[2]["memUsedPct"] = None  # telemetry missing -> never "over threshold"
        self.assertEqual(monitor.gpus_over_threshold(gpus, 0), [])
        self.assertEqual(monitor.gpus_over_threshold(gpus, None), [])
        self.assertEqual([g["index"] for g in monitor.gpus_over_threshold(gpus, 50)], [0])
        self.assertEqual([g["index"] for g in monitor.gpus_over_threshold(gpus, 56.2)], [0])
        self.assertEqual(monitor.gpus_over_threshold(gpus, 100), [])
        self.assertEqual(monitor.gpus_over_threshold([], 50), [])

    def test_process_usage_self(self):
        cpu, mem = monitor.process_usage(os.getpid())
        self.assertGreaterEqual(cpu, 0)
        self.assertGreater(mem, 0)


class FakeProcs:
    def active_job_info(self):
        return {}


class MonitorTests(unittest.TestCase):
    def wait_for(self, predicate, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.1)
        self.fail("condition not met within timeout")

    def test_monitor_samples_and_reports_gpus(self):
        provider_calls = []

        def provider():
            provider_calls.append(1)
            return [gpu(0)], None

        mon = monitor.SystemMonitor(FakeProcs(), interval=1, gpu_provider=provider, idle_timeout=60)
        mon.touch()
        mon.start()
        self.addCleanup(mon.stop)
        snap = self.wait_for(lambda: (lambda s: s if s["gpus"] and s["cpuPct"] is not None else None)(mon.snapshot()))
        self.assertTrue(snap["gpuAvailable"])
        self.assertIsNone(snap["gpuNote"])
        self.assertEqual(snap["gpus"][0]["index"], 0)
        self.assertIsNotNone(snap["ramTotalBytes"])
        self.assertGreater(snap["ramTotalBytes"], 0)
        self.assertEqual(snap["perRun"], {})
        self.assertEqual(snap["probes"], {})
        self.assertTrue(provider_calls)
        fresh, error = mon.vram_for_launch()
        self.assertIsNone(error)
        self.assertEqual(fresh[0]["index"], 0)

    def test_monitor_gpu_error_note(self):
        mon = monitor.SystemMonitor(FakeProcs(), interval=1, gpu_provider=lambda: ([], "boom"), idle_timeout=60)
        mon.touch()
        mon.start()
        self.addCleanup(mon.stop)
        snap = self.wait_for(lambda: (lambda s: s if s["gpuNote"] == "boom" else None)(mon.snapshot()))
        self.assertFalse(snap["gpuAvailable"])
        self.assertEqual(snap["gpus"], [])
        fresh, error = mon.vram_for_launch()
        self.assertEqual(error, "boom")
        self.assertEqual(fresh, [])

    def test_cpu_percent_helper_clamps(self):
        prev = (0, 0, 0)
        curr = (0, 1000, 1000)
        self.assertEqual(monitor.cpu_percent(prev, curr), 100.0)


if __name__ == "__main__":
    unittest.main()
