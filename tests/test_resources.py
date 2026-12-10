import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock

from media_framework import resources


class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ram = Mock(return_value=1024)
        self.disk = Mock(return_value=2048)
        self.busy = Mock(return_value=False)
        self.gpu = Mock(return_value=60)
        self.probes = resources.ResourceProbes(self.ram, self.disk, self.busy, self.gpu)

    def test_allows_exact_thresholds_and_passes_workspace_to_disk_probe(self):
        policy = resources.ResourcePolicy(min_free_ram_bytes=1024, min_free_disk_bytes=2048)
        resources.check_resources(self.root, policy, probes=self.probes)
        self.disk.assert_called_once_with(self.root)

    def test_daytime_window_has_inclusive_start_and_exclusive_end(self):
        policy = resources.ResourcePolicy(windows=(("06:00", "09:00"), ("14:00", "16:30")))
        for hour, minute in [(6, 0), (16, 29)]:
            with self.subTest(hour=hour, minute=minute):
                resources.check_resources(self.root, policy, probes=self.probes,
                                          clock=lambda: datetime(2000, 1, 1, hour, minute))
        self.busy.reset_mock()
        with self.assertRaisesRegex(resources.ResourceUnavailable, "operating windows"):
            resources.check_resources(self.root, policy, probes=self.probes,
                                      clock=lambda: datetime(2000, 1, 1, 9, 0))
        self.busy.assert_not_called()

    def test_overnight_window(self):
        policy = resources.ResourcePolicy(windows=(("22:00", "02:00"),))
        for hour in (22, 1):
            resources.check_resources(self.root, policy, probes=self.probes,
                                      clock=lambda: datetime(2000, 1, 1, hour))
        with self.assertRaises(resources.ResourceUnavailable):
            resources.check_resources(self.root, policy, probes=self.probes,
                                      clock=lambda: datetime(2000, 1, 1, 2))

    def test_busy_renderer_defers_before_memory_probe(self):
        self.busy.return_value = True
        with self.assertRaisesRegex(resources.ResourceUnavailable, "FFmpeg"):
            resources.check_resources(self.root, resources.ResourcePolicy(min_free_ram_bytes=1),
                                      probes=self.probes)
        self.ram.assert_not_called()

    def test_window_can_require_time_remaining(self):
        policy = resources.ResourcePolicy(windows=(("22:00", "02:00"),), min_window_minutes=30)
        resources.check_resources(self.root, policy, probes=self.probes,
                                  clock=lambda: datetime(2000, 1, 1, 1, 30))
        with self.assertRaisesRegex(resources.ResourceUnavailable, "operating windows"):
            resources.check_resources(self.root, policy, probes=self.probes,
                                      clock=lambda: datetime(2000, 1, 1, 1, 30, 1))

    def test_gpu_threshold_is_optional_and_defers_when_exceeded(self):
        resources.check_resources(self.root, probes=self.probes)
        self.gpu.assert_not_called()
        policy = resources.ResourcePolicy(max_gpu_utilization=60)
        resources.check_resources(self.root, policy, probes=self.probes)
        self.gpu.return_value = 61
        with self.assertRaisesRegex(resources.ResourceUnavailable, "GPU utilization"):
            resources.check_resources(self.root, policy, probes=self.probes)

    def test_low_resources_and_invalid_probe_results_defer(self):
        for policy, message in (
            (resources.ResourcePolicy(min_free_ram_bytes=1025), "free RAM"),
            (resources.ResourcePolicy(min_free_disk_bytes=2049), "free disk"),
        ):
            with self.subTest(policy=policy), self.assertRaisesRegex(resources.ResourceUnavailable, message):
                resources.check_resources(self.root, policy, probes=self.probes)
        self.busy.return_value = None
        with self.assertRaisesRegex(resources.ResourceUnavailable, "could not check running renderers"):
            resources.check_resources(self.root, probes=self.probes)

    def test_force_keeps_shared_lock_and_job_error_releases_it(self):
        policy = resources.ResourcePolicy(lock_file="shared/custom.lock")
        with self.assertRaisesRegex(RuntimeError, "failed stage"):
            with resources.heavy_job(self.root, policy, force=True, probes=self.probes):
                self.assertTrue((self.root / policy.lock_file).exists())
                with self.assertRaisesRegex(resources.ResourceUnavailable, "custom.lock"):
                    with resources.heavy_job(self.root, policy, force=True, probes=self.probes):
                        self.fail("two jobs acquired the same lock")
                raise RuntimeError("failed stage")
        with resources.heavy_job(self.root, policy, force=True, probes=self.probes):
            self.busy.assert_not_called()

    def test_preflight_deferral_releases_lock(self):
        self.busy.side_effect = OSError("probe unavailable")
        with self.assertRaisesRegex(resources.ResourceUnavailable, "could not check"):
            with resources.heavy_job(self.root, probes=self.probes):
                self.fail("job started without a working process probe")
        with resources.heavy_job(self.root, force=True, probes=self.probes):
            self.busy.assert_called_once()

    def test_lock_file_rejects_traversal_and_absolute_paths(self):
        for bad in ("", "   ", "../escape.lock", "locks/../../escape.lock", "locks/", str(self.root / "abs.lock")):
            with self.subTest(lock_file=bad), self.assertRaises(ValueError):
                resources.ResourcePolicy(lock_file=bad)
