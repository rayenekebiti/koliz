"""The bundled skills are complete: names, licences, and everything interrogate tells the agent to read."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILLS = sorted(p for p in (ROOT / "skills").iterdir() if p.is_dir())


class SkillsTest(unittest.TestCase):
    def test_each_skill_is_named_for_its_folder_and_has_a_licence(self):
        self.assertIn("interrogate", [s.name for s in SKILLS])
        self.assertIn("install-anti-slop", [s.name for s in SKILLS])
        for skill in SKILLS:
            with self.subTest(skill=skill.name):
                front = (skill / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
                self.assertRegex(front, rf"(?m)^name: {re.escape(skill.name)}$")
                self.assertRegex(front, r"(?m)^description: \S")
                self.assertIn("MIT License", (skill / "LICENSE").read_text(encoding="utf-8"))

    def test_only_the_user_can_start_interrogate_and_the_skills_it_uses(self):
        for skill in SKILLS:
            with self.subTest(skill=skill.name):
                front = (skill / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
                manual = "disable-model-invocation: true" in front
                self.assertEqual(manual, skill.name != "install-anti-slop")

    def test_interrogate_removes_its_worktrees(self):
        text = (ROOT / "skills/interrogate/SKILL.md").read_text(encoding="utf-8")
        self.assertIn("git worktree remove --force", text)

    def test_relative_links_resolve(self):
        for skill in SKILLS:
            text = (skill / "SKILL.md").read_text(encoding="utf-8")
            for link in re.findall(r"\]\((?!https?:)([^)#]+)\)", text):
                with self.subTest(skill=skill.name, link=link):
                    self.assertTrue((skill / link).is_file())

    def test_skills_that_interrogate_uses_are_present(self):
        interrogate = (ROOT / "skills/interrogate/SKILL.md").read_text(encoding="utf-8")
        arena = (ROOT / "skills/arena/SKILL.md").read_text(encoding="utf-8")
        # interrogate follows arena's phases A, B and F, and skips C, D and E.
        used = interrogate + arena.split("## Phase C")[0] + arena.split("## Phase F")[1]
        names = set(re.findall(r"\*\*([a-z-]+)\*\* (?:principle )?skill", used))
        self.assertIn("arena", names)
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(any((ROOT / "skills" / n / "SKILL.md").is_file() for n in (name, f"principle-{name}")))

    @unittest.skipUnless(shutil.which("node"), "needs node")
    def test_anti_slop_installer_copies_the_rules_and_keeps_an_existing_copy(self):
        script = ROOT / "skills/install-anti-slop/scripts/install.mjs"
        with tempfile.TemporaryDirectory() as project:
            first = subprocess.run(["node", str(script)], cwd=project, capture_output=True, text=True, timeout=60)
            self.assertEqual(first.returncode, 0, first.stderr)
            entry = Path(project, "tools/oxlint/anti-slop/index.ts")
            imports = [(f, m) for f in entry.parent.rglob("*.ts")
                       for m in re.findall(r"""from\s+["'](\.[^"']+)["']""", f.read_text(encoding="utf-8"))]
            self.assertGreater(len(imports), 20)
            for source, target in imports:
                with self.subTest(source=source.name, target=target):
                    path = source.parent / target
                    self.assertTrue(path.is_file() or path.with_suffix(".d.ts").is_file())
            entry.write_text("mine")
            self.assertEqual(subprocess.run(["node", str(script)], cwd=project, capture_output=True, timeout=60).returncode, 1)
            self.assertEqual(entry.read_text(), "mine")


if __name__ == "__main__":
    unittest.main()
