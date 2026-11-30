import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import check_skills  # noqa: E402

SKIPPED = """\x1b[?25l│
[SKILLS_SKILL_SKIPPED] ⚠ Skipped /r/skills/a/one/SKILL.md — YAML parse error: Nested mappings
◇  Found 1 skill
"""


class Problems(unittest.TestCase):
    def test_every_skill_found_passes(self):
        self.assertEqual(check_skills.problems("\x1b[?25h◇  Found 37 skills\n", 37), [])

    def test_a_skipped_skill_is_named_with_the_count(self):
        self.assertEqual(check_skills.problems(SKIPPED, 2), [
            "[SKILLS_SKILL_SKIPPED] ⚠ Skipped /r/skills/a/one/SKILL.md — YAML parse error: Nested mappings",
            "discovered 1 skills, expected 2"])

    def test_output_without_a_count_fails(self):
        self.assertEqual(check_skills.problems("error", 1), ["discovered 0 skills, expected 1"])


if __name__ == "__main__":
    unittest.main()
