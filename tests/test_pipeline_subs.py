import tempfile
import unittest
from pathlib import Path

from media_framework.subs import ass_time, build_ass, chunk_words, escape_ass


class SubtitleTests(unittest.TestCase):
    def test_chunk_caps_and_single_long_word(self):
        words = "a b c d extraordinaryword last".split()
        chunks = list(chunk_words([{"w": word} for word in words]))
        self.assertEqual([[word["w"] for word in chunk] for chunk in chunks],
                         [["a", "b", "c"], ["d"], ["extraordinaryword"], ["last"]])

    def test_escaping_and_time_carry(self):
        self.assertEqual(escape_ass(r"{hi}\N"), "\\{hi\\}\\\u200bN")
        self.assertEqual(ass_time(0.156), "0:00:00.16")
        self.assertEqual(ass_time(3599.999), "1:00:00.00")
        self.assertEqual(ass_time(-0.5), "0:00:00.00")

    def test_each_word_has_state_and_chunks_do_not_cross_lines(self):
        timings = {"lines": [
            {"words": [{"w": "Hi", "start": 0.0, "end": 0.05},
                       {"w": "there", "start": 0.05, "end": 0.3}]},
            {"words": [{"w": "Again", "start": 0.5, "end": 0.7}]},
        ]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "captions.ass"
            build_ass(timings, path, {"highlight": "&H00010203", "font": "", "fallback": "Arial"})
            script = path.read_text(encoding="utf-8")
        self.assertIn("PlayResX: 1080\nPlayResY: 1920", script)
        self.assertIn("Style: Default,Arial,92", script)
        events = [row for row in script.splitlines() if row.startswith("Dialogue:")]
        self.assertEqual(len(events), 3)
        self.assertIn(r"\fscx115\fscy115\t(0,80,\fscx100\fscy100)", events[0])
        self.assertIn(r"\t(0,30,\fscx100\fscy100)", events[1])
        self.assertIn(r"\1c&H010203&\1a&H00&}there", events[1])
        self.assertNotIn("there", events[2])
        self.assertNotIn(r"\k", script)

    def test_font_rejects_ass_field_delimiters(self):
        timings = {"lines": [{"words": [{"w": "Hi", "start": 0.0, "end": 0.2}]}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "captions.ass"
            for bad_font in ("Arial,99", "Arial\nStyle: Bad"):
                with self.subTest(font=bad_font), self.assertRaises(ValueError):
                    build_ass(timings, path, {"font": bad_font})
