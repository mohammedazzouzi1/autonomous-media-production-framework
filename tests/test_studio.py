import io
import json
import shutil
import tempfile
import unittest
import wave
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from media_framework import brands, demo, studio


class StudioTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.brand, self.episode = demo.EXAMPLES[0]
        shutil.copytree(brands.BRANDS_DIR / self.brand, self.workspace / "brands" / self.brand,
                        ignore=shutil.ignore_patterns("work"))

    def runner(self, *, ffmpeg=False, preview=True):
        return studio.StudioEpisode(self.workspace, self.brand, self.episode, preview=preview,
                                    ffmpeg=ffmpeg, ffprobe=False)

    def test_resume_reuses_committed_tts_after_interruption(self):
        initial = self.runner()

        def interrupt(stage):
            self.assertEqual(stage, "tts")
            raise InterruptedError("simulated stop after checkpoint")

        with self.assertRaises(InterruptedError):
            initial.run(on_complete=interrupt)
        self.assertEqual(initial.status(), {
            "tts": "done", "render": "skipped", "audio": "pending", "subs": "pending", "qc": "pending",
        })
        resumed = self.runner()
        with patch.object(studio.tts, "synth_script", side_effect=AssertionError("repeated TTS")):
            status = resumed.run(resume=True)
        self.assertEqual(status, {
            "tts": "done", "render": "skipped", "audio": "done", "subs": "done", "qc": "done",
        })
        self.assertEqual(self.runner(preview=False).status()["tts"], "pending")

    def test_resume_rebuilds_downstream_when_an_output_is_missing(self):
        run = self.runner()
        self.assertEqual(run.run()["qc"], "done")
        (run.work / "mix.wav").unlink()
        rebuilt = []
        self.assertEqual(self.runner().run(resume=True, on_complete=rebuilt.append)["qc"], "done")
        self.assertEqual(rebuilt, ["audio", "subs", "qc"])

    def test_failed_stage_stays_pending_and_resume_retries_it(self):
        run = self.runner()
        with patch.object(studio.mix, "mix", side_effect=OSError("interrupted mix")):
            with self.assertRaisesRegex(OSError, "interrupted mix"):
                run.run()
        self.assertEqual(run.status()["audio"], "pending")
        self.assertEqual(run.status()["qc"], "pending")
        self.assertEqual(self.runner().run(resume=True)["qc"], "done")

    def test_render_gate_defers_and_preserves_tts_checkpoint(self):
        run = self.runner(ffmpeg=True)
        with patch.object(studio.resources, "check_resources", side_effect=studio.resources.ResourceUnavailable):
            with self.assertRaises(studio.resources.ResourceUnavailable):
                run.run()
        self.assertEqual(run.status()["tts"], "done")
        self.assertEqual(run.status()["render"], "pending")
        self.assertFalse((run.work / "video.mp4").exists())

    def test_cli_run_resume_and_status(self):
        prefix = ["--workspace", str(self.workspace)]
        with patch.object(studio.shutil, "which", return_value=None):
            for command in ("run", "resume", "status"):
                with self.subTest(command=command), redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(studio.main(prefix + [command, self.brand, self.episode, "--preview"]), 0)
                    status = json.loads(output.getvalue())
                    self.assertEqual(status["qc"], "done")
                    self.assertEqual(status["render"], "skipped")

    def test_demo_offline_produces_two_short_previews_and_qc_reports(self):
        output = self.workspace / "exports"
        with patch.object(studio.shutil, "which", return_value=None), redirect_stdout(io.StringIO()) as log:
            self.assertEqual(demo.main(["--out", str(output)]), 0)
        self.assertIn("Resume reused the TTS checkpoint.", log.getvalue())
        destination, = output.iterdir()
        for brand_id, episode_id in demo.EXAMPLES:
            directory = destination / brand_id / episode_id
            self.assertTrue((directory / "captions.ass").is_file())
            self.assertFalse((directory / "episode.mp4").exists())
            with wave.open(str(directory / "mix.wav"), "rb") as wav:
                self.assertLessEqual(wav.getnframes() / wav.getframerate(), 4)
            checks = json.loads((directory / "qc.json").read_text(encoding="utf-8"))
            self.assertTrue(checks["subtitle_coverage"]["pass"])
            self.assertIsNone(checks["audiovisual_analysis"]["pass"])
