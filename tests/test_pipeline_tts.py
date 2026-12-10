import json
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from media_framework import tts


class TimingTests(unittest.TestCase):
    def test_syllable_weights(self):
        cases = {
            "": 1, "strengths": 1, "observe": 2, "banana": 3,
            "15": 2, "42": 3, "007": 6, "100": 3,
            "1,000": 3, "3.14": 4, "20%": 4,
        }
        for token, expected in cases.items():
            with self.subTest(token=token):
                self.assertEqual(tts.syllable_weight(token), expected)

    def test_snap_selects_nearest_valley_within_radius(self):
        energy = [4, 2, 4, 3, 2, 3, 4]
        self.assertAlmostEqual(tts.snap_to_valley(0.034, energy), 0.04)
        self.assertAlmostEqual(tts.snap_to_valley(0.16, energy), 0.16)

    def test_distribution_is_weighted_and_skips_unvoiced_edges(self):
        sample_rate = 1000
        wave = np.r_[np.zeros(40), np.ones(400), np.zeros(50)]
        words = tts.distribute_words("one banana", wave, sample_rate, start=4)
        self.assertEqual([word["w"] for word in words], ["one", "banana"])
        self.assertAlmostEqual(words[0]["start"], 4.04)
        self.assertAlmostEqual(words[0]["end"], 4.14)
        self.assertEqual(words[0]["end"], words[1]["start"])
        self.assertAlmostEqual(words[1]["end"], 4.44)

    def test_distribution_with_pauses_and_many_words_stays_inside_line(self):
        wave = np.r_[np.ones(30), np.zeros(30), np.ones(40)]
        words = tts.distribute_words("a b c d e f", wave, 1000, start=1)
        for word in words:
            self.assertLessEqual(1, word["start"])
            self.assertLess(word["start"], word["end"])
            self.assertLessEqual(word["end"], 1.1)
        self.assertEqual([word["end"] for word in words[:-1]], [word["start"] for word in words[1:]])

    def test_trim_retains_thirty_milliseconds(self):
        samples = np.r_[np.zeros(70), np.ones(80), np.zeros(60)]
        self.assertEqual(len(tts._trim_silence(samples, 1000)), 140)
        self.assertEqual(len(tts._trim_silence(np.zeros(100), 1000)), 0)

    def test_blank_lines_write_default_pause_and_real_wav_without_kokoro(self):
        with tempfile.TemporaryDirectory() as directory:
            audio = Path(directory) / "tts.wav"
            json_path = Path(directory) / "timings.json"
            timings = tts.synth_script([{"text": ""}, {"text": " ", "pause_after": 0.08}], audio, json_path)
            with wave.open(str(audio), "rb") as wav:
                self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate()), (1, 2, 48000))
                self.assertEqual(wav.getnframes(), 9600)
            self.assertEqual(timings, json.loads(json_path.read_text(encoding="utf-8")))
            self.assertEqual(timings["duration"], 0.2)
            self.assertEqual(timings["lines"][1], {"text": " ", "start": 0.12, "end": 0.12, "words": []})

    def test_mock_narration_is_deterministic_and_respects_speed(self):
        provider = tts.MockTTS()
        options = {"voice": "mock", "lang": "en-us"}
        first, rate = provider.create("A simple sample.", speed=1, **options)
        second, _ = provider.create("A simple sample.", speed=1, **options)
        faster, _ = provider.create("A simple sample.", speed=2, **options)
        self.assertEqual(rate, 24_000)
        np.testing.assert_array_equal(first, second)
        self.assertEqual(len(first), 2 * len(faster))
        self.assertGreater(np.max(np.abs(first)), 0.1)
