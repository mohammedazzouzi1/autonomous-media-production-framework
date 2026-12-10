import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from media_framework import brands, checkpoint, studio


class BrandTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.registry = self.workspace / "brands"
        self.template = json.loads((brands.TEMPLATE_DIR / "brand.json").read_text(encoding="utf-8"))

    def test_scaffold_and_registry_isolate_brands(self):
        first = brands.create_brand("first-profile", self.template, registry=self.registry)
        second = brands.create_brand("second-profile", self.template, registry=self.registry)
        for paths in (first, second):
            for directory in (paths.assets, paths.queue, paths.episodes, paths.thumbnails,
                              paths.analytics, paths.accounts):
                self.assertTrue(directory.is_dir())
                self.assertEqual(directory.parent, paths.root)
            self.assertEqual(json.loads(paths.topics.read_text(encoding="utf-8")), [])
            self.assertEqual(json.loads(paths.accounts_json.read_text(encoding="utf-8")), {
                "handles": {"example": "<handle>"}, "publishing_enabled": False,
            })
        first.topics.write_text('["a topic"]', encoding="utf-8")
        self.assertEqual(json.loads(second.topics.read_text(encoding="utf-8")), [])
        self.assertEqual(brands.list_brands(registry=self.registry), ["first-profile", "second-profile"])
        self.assertEqual(brands.load_brand("first-profile", registry=self.registry)["id"], "first-profile")
        self.assertEqual(self.template["id"], "_template")

    def test_create_refuses_to_overwrite_and_rejects_invalid_ids(self):
        paths = brands.create_brand("example", self.template, registry=self.registry)
        original = paths.brand_json.read_bytes()
        with self.assertRaises(FileExistsError):
            brands.create_brand("example", {**self.template, "name": "Changed"}, registry=self.registry)
        self.assertEqual(paths.brand_json.read_bytes(), original)
        for brand_id in ("..", "../example", "a/b", "a\\b", "T:example", "NUL", "example.", "_TEMPLATE"):
            with self.subTest(brand_id=brand_id), self.assertRaises(ValueError):
                brands.create_brand(brand_id, self.template, registry=self.registry)

    def test_load_and_create_validate_schema(self):
        paths = brands.create_brand("example", self.template, registry=self.registry)
        valid = json.loads(paths.brand_json.read_text(encoding="utf-8"))
        for changes in (
            {"id": "wrong-folder"}, {"status": "unknown"}, {"palette": {"bg": "#FFFFFF"}},
            {"voice": {**valid["voice"], "speed": False}},
            {"subtitles": {**valid["subtitles"], "size": 0}}, {"compliance": {}},
            {"compliance": [False]},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                paths.brand_json.write_text(json.dumps(valid | changes), encoding="utf-8")
                brands.load_brand("example", registry=self.registry)
        with self.assertRaises(ValueError):
            brands.create_brand("invalid", {"name": "Incomplete"}, registry=self.registry)
        self.assertFalse(brands.brand_paths("invalid", registry=self.registry).root.exists())

    def test_checkpoint_is_brand_qualified_and_keeps_unqualified_keys(self):
        root = self.workspace / "checkpoints"
        checkpoint.mark_done("first/same", "tts", [], directory=root)
        checkpoint.mark_done("same", "qc", [], directory=root)
        self.assertTrue((root / "first" / "same.json").is_file())
        self.assertTrue(checkpoint.is_done("first/same", "tts", directory=root))
        self.assertFalse(checkpoint.is_done("second/same", "tts", directory=root))
        self.assertTrue(checkpoint.is_done("same", "qc", directory=root))
        for unsafe in ("first/../same", "first/..", "/same", "first/", "first\\same"):
            with self.subTest(unsafe=unsafe), self.assertRaises(ValueError):
                checkpoint.is_done(unsafe, "tts", directory=root)

    def test_cli_scaffold_and_list(self):
        args = ["--workspace", str(self.workspace)]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(studio.main(args + ["new-brand", "example-profile"]), 0)
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(studio.main(args + ["brands"]), 0)
        self.assertEqual(output.getvalue().splitlines(), ["example-profile"])
        self.assertEqual(brands.load_brand("example-profile", registry=self.registry)["name"],
                         "Example Profile")

    def test_voice_override_preserves_defaults_and_explicit_speed_wins(self):
        brand = {"voice": {"engine": "mock", "voice": "mock", "speed": 0.9}}
        episode = {"voice": {"voice": "alternate", "speed": 1.25}, "speed": 1.1}
        actual = studio._voice_config(brand, episode)
        self.assertEqual(actual, {"engine": "mock", "voice": "alternate", "speed": 1.1})
        self.assertEqual(brand["voice"]["speed"], 0.9)
