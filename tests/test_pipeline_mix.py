import unittest
from unittest.mock import patch

import numpy as np

from media_framework.audio import mix


class MixTests(unittest.TestCase):
    def test_envelope_attacks_faster_than_it_releases(self):
        samples = np.zeros((48000, 2))
        samples[:24000] = 0.2
        envelope = mix._duck_envelope(samples)
        self.assertAlmostEqual(envelope[1440], 1 - np.exp(-1), places=5)
        self.assertAlmostEqual(envelope[36000], np.exp(-1), places=5)

    def test_mix_loops_bed_and_clips_cue_to_bounds(self):
        narration = np.zeros((2, 2))
        music = np.array([[0.1, 0.2], [0.3, 0.4]])
        effect = np.ones((3, 2)) * 0.25
        cues = [{"sfx_path": "effect", "t": -1 / 48000, "gain_db": 0}]
        with patch.object(mix, "_read_stereo", side_effect=[narration, music, effect]):
            with patch.object(mix, "_normalize") as normalize:
                mix.mix("narration", "music", cues, "mixed.wav", music_gain_db=0)
        output, path = normalize.call_args.args
        self.assertEqual(path, "mixed.wav")
        self.assertEqual(output.shape, (72002, 2))
        np.testing.assert_allclose(output[:2], music + 0.25)
        np.testing.assert_allclose(output[-2:], music)

    def test_loudnorm_measurements_are_passed_to_second_pass(self):
        first_pass = """
        {
          "input_i": "-20.10", "input_tp": "-5.25", "input_lra": "4.10",
          "input_thresh": "-32.00", "target_offset": "0.15"
        }
        """
        self.assertEqual(
            mix._second_pass_filter(first_pass),
            "loudnorm=I=-14:TP=-1.5:LRA=11:linear=true:measured_I=-20.1:"
            "measured_TP=-5.25:measured_LRA=4.1:measured_thresh=-32.0:offset=0.15",
        )
