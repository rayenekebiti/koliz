"""Integration tests for the vendored anti-slop Oxlint plugin (oxlint.config.ts)."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
OXLINT = ROOT / "node_modules" / ".bin" / "oxlint"
BAD_TS = "const u: string[] = [];\nexport const e = u.filter((x) => x).map((x) => x);\n"
GOOD_TS = "export const e: readonly string[] = [];\n"


def _run(source: str) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        shutil.copy(ROOT / "oxlint.config.ts", work / "oxlint.config.ts")
        (work / "tools").symlink_to(ROOT / "tools", target_is_directory=True)
        (work / "node_modules").symlink_to(ROOT / "node_modules", target_is_directory=True)
        (work / "sample.ts").write_text(source, encoding="utf-8")
        return subprocess.run(
            [str(OXLINT), "-c", "oxlint.config.ts", "sample.ts"],
            cwd=work, capture_output=True, text=True, timeout=120, check=False,
        )


@unittest.skipUnless(OXLINT.exists(), "run `npm ci` first: oxlint is not installed")
class TestAntiSlopPlugin(unittest.TestCase):
    def test_violation_is_reported_with_nonzero_exit(self) -> None:
        result = _run(BAD_TS)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("anti-slop(no-array-filter-map)", result.stdout)

    def test_clean_source_passes(self) -> None:
        result = _run(GOOD_TS)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_repo_has_no_js_findings(self) -> None:
        result = subprocess.run([str(OXLINT)], cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class TestAntiSlopConfig(unittest.TestCase):
    def test_versions_are_pinned_exactly_and_match(self) -> None:
        dev = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["devDependencies"]
        self.assertEqual(dev["oxlint"], dev["@oxlint/plugins"])
        for version in dev.values():
            self.assertRegex(version, r"^\d+\.\d+\.\d+$")

    def test_config_enables_every_generic_rule(self) -> None:
        config = (ROOT / "oxlint.config.ts").read_text(encoding="utf-8")
        rules = (ROOT / "tools/oxlint/anti-slop/rules").glob("*.ts")
        for rule in (p.stem for p in rules if not p.stem.endswith(".test")):
            self.assertIn(f'"anti-slop/{rule}": "error"', config)

    def test_provenance_recorded(self) -> None:
        text = (ROOT / "tools/oxlint/anti-slop/UPSTREAM.md").read_text(encoding="utf-8")
        self.assertRegex(text, r"[0-9a-f]{40}")


if __name__ == "__main__":
    unittest.main()
