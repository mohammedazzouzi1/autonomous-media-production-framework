import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

from media_framework.audio import sfx


class SoundTests(unittest.TestCase):
    def test_effect_lengths_and_peaks(self):
        effects = {
            sfx.whoosh: 0.55, sfx.hit: 0.38, sfx.riser: 2, sfx.pop: 0.14,
            sfx.tick: 0.055, sfx.ding: 0.75, sfx.sub_boom: 0.95, sfx.glitch: 0.30,
        }
        for effect, duration in effects.items():
            with self.subTest(effect=effect.__name__):
                samples = effect()
                self.assertEqual(samples.shape, (round(duration * 48000),))
                self.assertAlmostEqual(float(np.max(np.abs(samples))), 10 ** (-1 / 20))

    def test_wav_and_seeded_bed(self):
        first = sfx.music_bed(0.4, 90, "F# minor", "pulse", 42)
        np.testing.assert_array_equal(first, sfx.music_bed(0.4, 90, "F# minor", "pulse", 42))
        self.assertFalse(np.array_equal(first, sfx.music_bed(0.4, 90, "F# minor", "pulse", 43)))
        self.assertEqual(len(first), 19200)
        self.assertAlmostEqual(float(np.max(np.abs(first))), 10 ** (-1 / 20))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "riser.wav"
            sfx.riser(path)
            with wave.open(str(path), "rb") as output:
                self.assertEqual(output.getparams()[:4], (1, 2, 48000, 96000))

    def test_key_signature_handles_uppercase_flat_accidentals(self):
        self.assertEqual(sfx._key_signature("EB major"), sfx._key_signature("Eb major"))
        self.assertEqual(sfx._key_signature("BB minor"), sfx._key_signature("Bb minor"))
