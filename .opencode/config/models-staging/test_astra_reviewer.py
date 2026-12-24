"""Checks of the read-only Astra reviewer: identity, model and the deny-all permission set."""
import unittest

import oac_checks as checks
from test_fragment import ASTRA, ASTRA_FILE, ROOT

AGENT_ID = "subagents/code/astra-reviewer"
ALLOWED = {"read", "glob"}
DENIED = {"shell", "edit", "subagent", "skill", "browser", "webfetch", "websearch", "question",
          "external_directory", "execute", "mcp_example_tool"}
SECRET_FILES = (".env", "config/.env", "app/.env.local")
REQUIRED_HEADINGS = ("## Input contract", "## Workflow", "## Output (returned to the orchestrator only)",
                     "## Hard rules")


def effects(rules, pairs):
    """{(action, resource): effect} for the given (action, resource) pairs."""
    return {(action, resource): checks.decide(rules, action, resource) for action, resource in pairs}


def with_file(actions, resource):
    return [(action, resource) for action in actions]


class AstraIdentity(unittest.TestCase):
    def setUp(self):
        self.frontmatter, self.body = checks.split_frontmatter(ASTRA_FILE.read_text(encoding="utf-8"))
        self.scalars = checks.frontmatter_scalars(self.frontmatter)

    def test_mode_is_subagent(self):
        self.assertEqual("subagent", self.scalars.get("mode"))

    def test_model_is_astra_with_base_reasoning(self):
        self.assertEqual(f"{ASTRA}#high", self.scalars.get("model"))

    def test_registry_id_of_the_file_is_the_agent_id(self):
        self.assertEqual(ASTRA_FILE, checks.agent_ids(ROOT / ".opencode/agent").get(AGENT_ID))

    def test_frontmatter_has_no_name_override(self):
        self.assertNotIn("name", self.scalars)

    def test_body_follows_the_repo_template(self):
        self.assertEqual([], [heading for heading in REQUIRED_HEADINGS if heading not in self.body])


class AstraPermissions(unittest.TestCase):
    def setUp(self):
        frontmatter, _ = checks.split_frontmatter(ASTRA_FILE.read_text(encoding="utf-8"))
        self.rules = checks.permission_rules(frontmatter)

    def test_first_rule_denies_everything(self):
        self.assertEqual(("*", "*", "deny"), self.rules[0])

    def test_only_read_and_glob_are_allowed(self):
        self.assertEqual(ALLOWED, {action for action, _, effect in self.rules if effect == "allow"})

    def test_read_and_glob_are_allowed(self):
        self.assertEqual({}, {p: e for p, e in effects(self.rules, with_file(ALLOWED, "src/app.py")).items()
                              if e != "allow"})

    def test_everything_else_is_denied(self):
        self.assertEqual({}, {p: e for p, e in effects(self.rules, with_file(DENIED, "src/app.py")).items()
                              if e != "deny"})

    def test_grep_is_denied(self):
        self.assertEqual("deny", checks.decide(self.rules, "grep", "src/app.py"))

    def test_env_files_stay_unreadable(self):
        self.assertEqual({}, {p: e for p, e in effects(self.rules, [("read", f) for f in SECRET_FILES]).items()
                              if e != "deny"})
