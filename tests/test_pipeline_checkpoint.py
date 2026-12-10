import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from media_framework import checkpoint


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(checkpoint, "CHECKPOINT_DIR", self.directory))

    def test_stages_depend_on_outputs_and_reset_independently(self):
        audio = self.directory / "voice.wav"
        audio.touch()
        checkpoint.mark_done("ep", "tts", [audio])
        checkpoint.mark_done("ep", "mix", [])
        self.assertTrue(checkpoint.is_done("ep", "tts"))
        self.assertTrue(checkpoint.is_done("ep", "mix"))
        audio.unlink()
        self.assertFalse(checkpoint.is_done("ep", "tts"))
        checkpoint.reset("ep", "tts")
        self.assertTrue(checkpoint.is_done("ep", "mix"))
        self.assertEqual(json.loads((self.directory / "ep.json").read_text()), {"mix": []})

    def test_failed_replace_leaves_valid_checkpoint_and_cleans_temp_file(self):
        checkpoint.mark_done("ep", "tts", [])
        path = self.directory / "ep.json"
        original = path.read_bytes()
        with patch.object(checkpoint.os, "replace", side_effect=OSError("interrupted")) as replace:
            with self.assertRaises(OSError):
                checkpoint.mark_done("ep", "mix", [])
        temp_path, target = replace.call_args.args
        self.assertEqual(temp_path.parent, target.parent)
        self.assertEqual(target, path)
        self.assertEqual(path.read_bytes(), original)
        self.assertFalse(temp_path.exists())

    def test_missing_stage_and_unsafe_episode(self):
        checkpoint.reset("ep", "tts")
        self.assertFalse(checkpoint.is_done("ep", "tts"))
        with self.assertRaises(ValueError):
            checkpoint.mark_done("../ep", "tts", [])
