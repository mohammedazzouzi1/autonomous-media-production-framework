import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageFont

from media_framework import render2d


class Render2DTests(unittest.TestCase):
    def test_easing_endpoints(self):
        for name, ease in render2d.EASINGS.items():
            with self.subTest(easing=name):
                self.assertEqual(ease(0), 0)
                self.assertEqual(ease(1), 1)
        self.assertGreater(render2d.ease_out_back(0.7), 1)

    def test_keyframe_interpolation(self):
        keys = [render2d.Keyframe(1, 10, "ease_in_out_cubic"),
                render2d.Keyframe(3, 18), render2d.Keyframe(4, 24)]
        for time, expected in [(0, 10), (1, 10), (1.5, 10.5), (3, 18), (3.5, 21), (5, 24)]:
            with self.subTest(time=time):
                self.assertAlmostEqual(render2d.interpolate(keys, time), expected)
        self.assertEqual(render2d.interpolate(7, 50), 7)

    def test_text_wrap(self):
        font = ImageFont.load_default()
        width = font.getlength("one two")
        self.assertEqual(render2d.wrap_text("one two three\n\nfour", font, width),
                         ["one two", "three", "", "four"])
        self.assertEqual(render2d.wrap_text("longword", font, 1), ["longword"])

    def test_render_still(self):
        timeline = render2d.Timeline([
            render2d.Background(top="black", bottom="black"),
            render2d.Rect(width=100, height=100, x=20, y=30, color="red"),
            render2d.Text("one two", x=200, y=30, word_timings=[0, 1]),
        ], supersampling=2)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "preview.png"
            render2d.render_still(timeline, 0.5, target)
            with Image.open(target) as preview:
                self.assertEqual(preview.format, "PNG")
                self.assertEqual(preview.size, (1080, 1920))
                self.assertEqual(preview.getpixel((50, 50)), (255, 0, 0))
                self.assertIsNotNone(preview.crop((200, 30, 380, 100)).getbbox())

    def test_hardware_failure_restarts_segment_set_on_cpu(self):
        encoded = []

        def encode(path, command, painter, timeline, first, stop, fps):
            encoder = command[command.index("-c:v") + 1]
            encoded.append((encoder, first))
            if encoder == "h264_nvenc" and first:
                raise RuntimeError("encoder unavailable")
            path.touch()

        def concatenate(command, *, check):
            Path(command[-1]).touch()

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "clip.mp4"
            timeline = render2d.Timeline([render2d.Background()], size=(16, 16))
            with (
                patch.object(render2d, "_nvenc_available", return_value=True),
                patch.object(render2d, "_segment", side_effect=encode),
                patch.object(render2d.subprocess, "run", side_effect=concatenate),
            ):
                render2d.render(timeline, target, 1, fps=2, checkpoint_every=1)
                self.assertTrue(target.is_file())
                self.assertEqual(encoded, [
                    ("h264_nvenc", 0), ("h264_nvenc", 1), ("libx264", 0), ("libx264", 1),
                ])
                encoded.clear()
                render2d.render(timeline, target, 1, fps=2, checkpoint_every=1)
                self.assertEqual(encoded, [])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"),
                         "FFmpeg and ffprobe are required")
    def test_render_resumes_and_produces_valid_mp4(self):
        timeline = render2d.Timeline([
            render2d.Background(),
            render2d.Circle(radius=25, x=[render2d.Keyframe(0, 10), render2d.Keyframe(1, 130)]),
        ])
        encode_segment = render2d._segment
        starts = []

        def interrupt(path, command, painter, scene, first, stop, fps):
            if first:
                raise InterruptedError("simulated interruption")
            encode_segment(path, command, painter, scene, first, stop, fps)

        def resume(path, command, painter, scene, first, stop, fps):
            starts.append(first)
            encode_segment(path, command, painter, scene, first, stop, fps)

        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "short.mp4"
            options = {"size": (270, 480), "checkpoint_every": 15}
            with patch.object(render2d, "_nvenc_available", return_value=False):
                with patch.object(render2d, "_segment", side_effect=interrupt):
                    with self.assertRaises(InterruptedError):
                        render2d.render(timeline, target, 1, **options)
                self.assertFalse(target.exists())
                with patch.object(render2d, "_segment", side_effect=resume):
                    render2d.render(timeline, target, 1, **options)
            self.assertEqual(starts, [15])
            probe = subprocess.run(
                ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                 "-show_entries", "stream=codec_name,width,height,nb_read_frames:format=duration",
                 "-of", "json", str(target)],
                capture_output=True, text=True, check=True,
            )
            data = json.loads(probe.stdout)
            stream, = data["streams"]
            self.assertEqual((stream["codec_name"], stream["width"], stream["height"]),
                             ("h264", 270, 480))
            self.assertEqual(int(stream["nb_read_frames"]), 30)
            self.assertAlmostEqual(float(data["format"]["duration"]), 1, places=2)
