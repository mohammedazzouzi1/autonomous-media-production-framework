import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_framework import qc


FFMPEG_STDERR = """
[Parsed_metadata_2 @ ptr] lavfi.black_start=0
[blackdetect @ ptr] black_start:1.25 black_end:1.5 black_duration:0.25
[freezedetect @ ptr] lavfi.freezedetect.freeze_start: 2.5
[freezedetect @ ptr] lavfi.freezedetect.freeze_duration: 1.1
[freezedetect @ ptr] lavfi.freezedetect.freeze_end: 3.6
[silencedetect @ ptr] silence_start: 0
[silencedetect @ ptr] silence_end: 1.2 | silence_duration: 1.2
[silencedetect @ ptr] silence_start: 5.1
[Parsed_ebur128_1 @ ptr] t: 5.2 M: -9.0 S: -10.0 I: -12.5 LUFS
[Parsed_ebur128_1 @ ptr] Summary:

  Integrated loudness:
    I:           -14.2 LUFS
    Threshold:   -24.2 LUFS

  True peak:
    Peak:        -1.4 dBFS
"""


class QCTests(unittest.TestCase):
    def test_ffmpeg_summary_and_detection(self):
        result = qc.parse_ffmpeg(FFMPEG_STDERR, 6.0)
        self.assertEqual(result["black"], [(1.25, 1.5)])
        self.assertEqual(result["freeze"], [(2.5, 3.6)])
        self.assertEqual(result["silence"], [(0.0, 1.2), (5.1, 6.0)])
        self.assertTrue(result["first_frame_black"])
        self.assertEqual(result["loudness_lufs"], -14.2)
        self.assertEqual(result["true_peak_dbtp"], -1.4)

    def test_first_frame_detection_without_minimum_black_duration(self):
        result = qc.parse_ffmpeg("[metadata] lavfi.black_start=0", 1)
        self.assertTrue(result["first_frame_black"])
        self.assertEqual(result["black"], [])
        self.assertIsNone(result["loudness_lufs"])

    def test_coverage_uses_union_and_excludes_silence(self):
        events = [(0, 3), (2, 4), (5, 6), (7, 9)]
        silence = [(0, 2), (4, 6), (8, 10)]
        self.assertAlmostEqual(qc.subtitle_coverage(events, silence, 10), 0.75)
        self.assertEqual(qc.subtitle_coverage(events, [(0, 10)], 10), 0)

    def test_qc_reports_measured_values_and_thresholds(self):
        probe = {
            "format": {"duration": "6"},
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264",
                 "width": 1080, "height": 1920, "avg_frame_rate": "30/1"},
                {"index": 1, "codec_type": "audio", "codec_name": "aac"},
            ],
        }
        expected = qc.DEFAULT_EXPECTED | {"min_dur": 5, "max_dur": 7}
        with tempfile.TemporaryDirectory() as directory:
            ass = Path(directory) / "captions.ass"
            ass.write_text(
                "[Events]\nFormat: Layer, Start, End, Text\n"
                "Dialogue: 0,0:00:00.00,0:00:06.00,caption, with comma\n",
                encoding="utf-8",
            )
            report = Path(directory) / "qc.md"
            with patch.object(qc, "_probe", return_value=probe):
                with patch.object(qc, "_run_ffmpeg", side_effect=[FFMPEG_STDERR, ""]):
                    checks = qc.qc_video("clip.mp4", expected, ass, report)
            self.assertIn("| true peak | Pass | -1.4 |", report.read_text(encoding="utf-8"))
        self.assertEqual(checks["resolution"], {"pass": True, "value": (1080, 1920)})
        self.assertEqual(checks["duration"], {"pass": True, "value": 6.0})
        self.assertFalse(checks["black"]["pass"])
        self.assertFalse(checks["first_frame"]["pass"])
        self.assertEqual(checks["subtitle_coverage"], {
            "pass": True, "value": 1.0, "method": "silence_proxy",
        })

    def test_qc_word_coverage_uses_overlap_and_reports_uncovered_midpoints(self):
        timings = {
            "duration": 30,
            "lines": [
                {"words": [{"w": "first", "start": 2, "end": 20}]},
                {"words": [{"w": "last", "start": 25, "end": 27}]},
            ],
        }
        probe = {
            "format": {"duration": "30"},
            "streams": [{"index": 0, "codec_type": "audio", "codec_name": "aac"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            timing_path = Path(directory) / "timings.json"
            timing_path.write_text(json.dumps(timings), encoding="utf-8")
            ass = Path(directory) / "captions.ass"
            report = Path(directory) / "qc.md"
            for subtitle_end, expected_value, passed in (("26.00", 0.95, True), ("25.80", 0.94, False)):
                with self.subTest(subtitle_end=subtitle_end):
                    ass.write_text(
                        "[Events]\nFormat: Layer, Start, End, Text\n"
                        "Dialogue: 0,0:00:02.00,0:00:16.00,first\n"
                        "Dialogue: 0,0:00:10.00,0:00:21.00,first\n"
                        f"Dialogue: 0,0:00:25.00,0:00:{subtitle_end},last\n"
                        "Comment: 0,0:00:25.00,0:00:27.00,ignored\n",
                        encoding="utf-8",
                    )
                    with (
                        patch.object(qc, "_probe", return_value=probe),
                        patch.object(qc, "_run_ffmpeg", return_value=FFMPEG_STDERR) as ffmpeg,
                    ):
                        checks = qc.qc_video(
                            "clip.mp4", qc.DEFAULT_EXPECTED, ass, report, timings_json=timing_path,
                        )
                    ffmpeg.assert_called_once()
                    coverage = checks["subtitle_coverage"]
                    self.assertAlmostEqual(coverage["value"], expected_value)
                    self.assertEqual(coverage["pass"], passed)
                    self.assertEqual(coverage["method"], "word_timings")
                    self.assertEqual(coverage["words_uncovered"], [{"w": "last", "start": 25}])
                    self.assertIn('words_uncovered=[{"w": "last", "start": 25}]',
                                  report.read_text(encoding="utf-8"))

    def test_cli_forwards_word_timings_path(self):
        with patch.object(qc, "qc_video", return_value={}) as qc_video:
            self.assertEqual(qc.main(["clip.mp4", "--ass", "captions.ass", "--timings", "words.json"]), 0)
        qc_video.assert_called_once_with(
            Path("clip.mp4"), qc.DEFAULT_EXPECTED, Path("captions.ass"), None,
            timings_json=Path("words.json"),
        )
