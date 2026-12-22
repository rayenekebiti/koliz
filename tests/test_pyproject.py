"""pyproject.toml keeps the ruff configuration the checks rely on."""
from __future__ import annotations

from pathlib import Path
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PyprojectTest(unittest.TestCase):
    def test_pyproject_toml_has_ruff_config(self) -> None:
        pyproject = ROOT / "pyproject.toml"
        self.assertTrue(pyproject.is_file(), "pyproject.toml must exist")
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        self.assertIn("ruff", data.get("tool", {}))
        self.assertIn("target-version", data["tool"]["ruff"])
        self.assertEqual(data["tool"]["ruff"]["lint"]["ignore"], ["E402", "E501"])
        self.assertNotIn("per-file-ignores", data["tool"]["ruff"]["lint"])


if __name__ == "__main__":
    unittest.main()
