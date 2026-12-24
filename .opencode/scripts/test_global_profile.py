import copy
import unittest

from global_profile import candidate


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.src = {
            "default_agent": "core/openagent",
            "agent": {
                "build": {"model": "unchanged"},
                "Reviewer": {"permission": {"edit": "deny"}, "model": "old"},
                "Tester": {"options": {"reasoning_effort": "low", "keep": True}},
            },
            "mcp": {"server": {"type": "local", "command": ["dummy"], "enabled": True}},
            "compaction": {"auto": True, "prune": False},
            "experimental": {"idle_compaction": True},
            "plugins": ["untouched"],
        }

    def test_merge_and_repeat(self):
        snapshot = copy.deepcopy(self.src)
        out = candidate(self.src)
        self.assertEqual(self.src, snapshot)
        self.assertEqual(candidate(out), out)
        self.assertEqual(out["agent"]["Reviewer"]["permission"], {"edit": "deny"})
        self.assertEqual(out["agent"]["Tester"]["options"], {"keep": True})
        self.assertEqual(out["agent"]["build"], snapshot["agent"]["build"])
        self.assertEqual(out["agents"]["core/openagent"]["model"], "zai-coding-plan/glm-5.4#high")
        self.assertEqual(out["agent"]["Reviewer"]["model"],
                         out["agents"]["subagents/code/reviewer"]["model"])
        self.assertTrue(out["mcp"]["servers"]["server"]["disabled"])
        for key in ("compaction", "experimental", "plugins"):
            self.assertEqual(out[key], snapshot[key])

    def test_reject_ambiguous_or_unexpected_input(self):
        for patch in ({"agents": {"core/openagent": {"model": "custom"}}},
                      {"default_agent": "someone-else"}, {"mcp": None},
                      {"agents": {"Reviewer": {}}}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                candidate({**self.src, **patch})
