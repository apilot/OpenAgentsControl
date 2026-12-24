import re
import unittest
from pathlib import Path

from global_roles import render_role, render_rules, SOURCE, ROLES


class GlobalRoles(unittest.TestCase):
    def test_rules_keep_personal_policy_and_update_once(self):
        source = "# Local\n5. **Бюджетный контроль:** /api/session 10M за 5 ч\n6. Keep\n"
        result = render_rules(source)
        self.assertIn("# Local\n", result)
        self.assertIn("6. Keep\n", result)
        self.assertNotIn("10M", result)
        self.assertIn("Z.AI", result)
        self.assertIn("не блокирует", result)
        self.assertIn("время проверки", result)
        self.assertIn("неизвестно", result)
        self.assertIn("zai_quota.py", result)
        self.assertEqual(render_rules(result.split("## OAC —")[0].rstrip() + "\n"), result)
        self.assertNotIn("/api/session ", result)
        for rule in ("55K", "100K", "Astra", "MCP", "GLM-5.4", "model-routing.md"):
            self.assertIn(rule, result)
        self.assertEqual(render_rules(result), result)
        for invalid in ("", source * 2, source.replace("10M", "12M"), result + "manual edit"):
            with self.assertRaises(ValueError):
                render_rules(invalid)

    def test_external_research_is_separate_from_private_handoff(self):
        for role in ("core/openagent", "core/opencoder"):
            text = render_role(role, Path("/example/config/opencode"))
            self.assertIn("subagents/core/externalscout", text)
            self.assertIn("public question inline", text)
            self.assertIn("never send a bundle", text)
            self.assertIn("verify Context7", text)

    def test_examples_are_registered_file_ids(self):
        for role in ROLES:
            text = render_role(role, Path("/example/config/opencode"))
            ids = re.findall(r'subagent_type="([^"]+)"', text)
            self.assertTrue(ids)
            for name in ids:
                self.assertTrue(name.startswith("subagents/"), name)
                self.assertTrue((SOURCE / f"{name}.md").is_file(), name)
            self.assertNotIn(".opencode/skills/task-management/router.sh", text)
            self.assertIn("/example/config/opencode/skills/task-management/router.sh", text)
            if role.startswith("core/"):
                self.assertIn("/example/config/opencode/context/core/workflows/model-routing.md", text)
                self.assertNotIn("loaded via @ reference", text)
                self.assertIn(".tmp/", text)

    def test_literal_paths_and_known_profiles_only(self):
        for path in ("relative", "/bad path", "/tmp/../other", "/tmp/*", "/tmp/$HOME"):
            with self.assertRaises(ValueError):
                render_role("core/openagent", Path(path))
        with self.assertRaises(ValueError):
            render_role("../other", Path("/example"))
