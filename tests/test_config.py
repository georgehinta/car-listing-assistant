"""Tests for services.config."""

import tempfile
import unittest
from pathlib import Path

from services.config import DEFAULTS, ConfigError, load_config, parse_env_file


class ParseEnvFileTest(unittest.TestCase):
    def test_parses_comments_quotes_export_and_inline_comments(self):
        text = "\n".join([
            "# comment",
            "",
            "A=1",
            "export B = two ",
            'C="quoted # not a comment"',
            "D='single'",
            "E=value # trailing comment",
            "F=",
            "not a pair",
        ])
        self.assertEqual(
            parse_env_file(text),
            {"A": "1", "B": "two", "C": "quoted # not a comment", "D": "single", "E": "value", "F": ""},
        )


class LoadConfigTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.env_file = self.root / ".env"

    def tearDown(self):
        self._tmp.cleanup()

    def load(self, file_text=None, environ=None):
        if file_text is not None:
            self.env_file.write_text(file_text, encoding="utf-8")
        return load_config(env_file=self.env_file, environ=environ or {}, root=self.root)

    def test_defaults_when_nothing_set(self):
        config = self.load()
        self.assertEqual(config.ollama_base_url, DEFAULTS["OLLAMA_BASE_URL"])
        self.assertEqual(config.default_model, "qwen3:8b")
        self.assertEqual(config.max_output_tokens, 600)
        self.assertTrue(config.require_human_approval)
        self.assertEqual(config.data_dir, (self.root / "data").resolve())
        self.assertEqual(config.runs_dir, config.data_dir / "runs")

    def test_environment_overrides_file_and_empty_means_unset(self):
        config = self.load(
            "OLLAMA_DEFAULT_MODEL=from-file\nMAX_OUTPUT_TOKENS=100\nOLLAMA_LARGE_MODEL=\n",
            {"OLLAMA_DEFAULT_MODEL": "from-env", "MAX_OUTPUT_TOKENS": "  "},
        )
        self.assertEqual(config.default_model, "from-env")
        self.assertEqual(config.max_output_tokens, 100)
        self.assertEqual(config.large_model, DEFAULTS["OLLAMA_LARGE_MODEL"])

    def test_trailing_slash_removed_from_base_url(self):
        self.assertEqual(self.load("OLLAMA_BASE_URL=http://host:1/\n").ollama_base_url, "http://host:1")

    def test_invalid_values_raise(self):
        for text in ["MAX_INPUT_TOKENS=abc", "MAX_OUTPUT_TOKENS=0", "REQUIRE_HUMAN_APPROVAL=maybe"]:
            with self.subTest(text=text), self.assertRaises(ConfigError):
                self.load(text)

    def test_example_file_loads(self):
        root = Path(__file__).resolve().parent.parent
        config = load_config(env_file=root / ".env.example", environ={}, root=root)
        self.assertEqual(config.default_model, "qwen3:8b")
        self.assertEqual(config.large_model, "qwen3:14b")


if __name__ == "__main__":
    unittest.main()
