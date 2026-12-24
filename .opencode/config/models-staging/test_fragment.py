"""Checks of the staging model fragment: structure, exact agent IDs, model references, approved roles.

Offline, standard library only. From the repository root:
    python3 -B -m unittest discover -s .opencode/config/models-staging -p 'test_*.py'
OAC_ROOT points the checks at another tree (the red run before applying, mutation copies);
the fixtures next to this file are always read from here.
"""
import os
import re
import unittest
from pathlib import Path

import oac_checks as checks

ROOT = Path(os.environ.get("OAC_ROOT") or Path(__file__).resolve().parents[3])
HERE = Path(__file__).resolve().parent
FRAGMENT = ROOT / ".opencode/config/models-staging/staging-models.v2.fragment.json"
ASTRA_FILE = ROOT / ".opencode/agent/subagents/code/astra-reviewer.md"
AUTO_LOADED_NAMES = ("opencode.json", "opencode.jsonc")
BUILTINS = {"build", "plan", "general", "explore", "compaction", "title", "summary"}
NEW_AGENTS = {"subagents/code/astra-reviewer"}  # present in the repository, absent from the saved registry
GLM, FLASH, ASTRA = "zai-coding-plan/glm-5.4", "zai-coding-plan/glm-5.3-flash", "openai/gpt-6.3-astra"
SCOUTS = ("subagents/core/contextscout", "subagents/core/externalscout")
IMPLEMENTATION = ("subagents/code/coder-agent", "subagents/code/test-engineer", "subagents/code/build-agent",
                  "subagents/core/documentation", "subagents/development/frontend-specialist",
                  "subagents/development/devops-specialist")
PLANNING = ("subagents/core/task-manager", "subagents/core/stage-orchestrator", "subagents/planning/adr-manager",
            "subagents/planning/architecture-analyzer", "subagents/planning/contract-manager",
            "subagents/planning/prioritization-engine", "subagents/planning/story-mapper")
SYSTEM_BUILDERS = ("subagents/system-builder/agent-generator", "subagents/system-builder/command-creator",
                   "subagents/system-builder/context-organizer", "subagents/system-builder/domain-analyzer",
                   "subagents/system-builder/workflow-designer")
DEVOPS = "subagents/development/devops-specialist"
IMAGE_SPECIALIST = "subagents/utils/image-specialist"
SYSTEM_BUILDERS_PREFIX = "subagents/system-builder/"
# Owner's decisions of 2026-12-23 (workflows/model-routing.md and its closure round): role -> model reference.
# The requirement is written here by hand; it is never derived from the fragment.
EXPECTED = {
    "core/openagent": f"{GLM}#high",
    "core/opencoder": f"{FLASH}#high",
    **{agent: f"{FLASH}#low" for agent in SCOUTS},
    **{agent: f"{FLASH}#high" for agent in IMPLEMENTATION + (IMAGE_SPECIALIST,)},
    **{agent: f"{GLM}#high" for agent in PLANNING + SYSTEM_BUILDERS + ("subagents/code/reviewer",)},
}
MACHINE_PATHS = tuple("".join(parts) for parts in (("/ho", "me/"), ("/tm", "p/"), ("/Use", "rs/")))


def model_refs():
    """The fact: agent ID -> model reference string, as the fragment declares them now."""
    return {agent: entry["model"] for agent, entry in checks.load_json(FRAGMENT)["agents"].items()}


def agents_in_repository():
    """Registry IDs of every agent file of the tree under test."""
    return set(checks.agent_ids(ROOT / ".opencode/agent"))


def system_builders_in_repository():
    """Every agent file under subagents/system-builder, whatever the repository holds tomorrow."""
    return sorted(agent for agent in agents_in_repository() if agent.startswith(SYSTEM_BUILDERS_PREFIX))


def readme_text(agent):
    """The lines of README.md that name the agent by its registry ID."""
    lines = (HERE / "README.md").read_text(encoding="utf-8").splitlines()
    return "\n".join(line for line in lines if agent in line)


class FragmentStructure(unittest.TestCase):
    def setUp(self):
        self.fragment = checks.load_json(FRAGMENT)

    def test_top_level_key_is_agents_only(self):
        self.assertEqual(["agents"], list(self.fragment))

    def test_every_entry_is_exactly_one_model_string(self):
        self.assertEqual([], [agent for agent, entry in self.fragment["agents"].items()
                              if not isinstance(entry, dict) or set(entry) != {"model"}
                              or not isinstance(entry["model"], str)])


class ModelReferences(unittest.TestCase):
    def test_every_reference_names_a_catalog_model_and_variant(self):
        catalog = checks.load_json(HERE / "catalog.json")["chat"]
        known = {(base, variant) for base, variants in catalog.items() for variant in variants}
        self.assertEqual([], [ref for ref in model_refs().values()
                              if checks.parse_model_ref(ref) not in known])


class AgentIds(unittest.TestCase):
    def setUp(self):
        self.agents = set(model_refs())
        self.registry = set(checks.load_json(HERE / "registry-ids.json")["agents"])
        self.in_repository = agents_in_repository()

    def test_keys_are_exact_registry_ids(self):
        self.assertEqual([], sorted(self.agents - self.registry))

    def test_builtin_agents_are_not_assigned(self):
        self.assertEqual([], sorted(BUILTINS & self.agents))

    def test_every_assigned_agent_exists_in_the_repository(self):
        self.assertEqual([], sorted(self.agents - self.in_repository))

    def test_agents_unknown_to_the_saved_registry_are_declared(self):
        self.assertEqual(NEW_AGENTS, self.in_repository - self.registry)


class ApprovedRoles(unittest.TestCase):
    def test_fragment_equals_approved_table(self):
        self.assertEqual(EXPECTED, model_refs())

    def test_only_glm_models_are_assigned_in_the_fragment(self):
        self.assertEqual({GLM, FLASH}, {checks.parse_model_ref(ref)[0] for ref in model_refs().values()})


class OwnerDecisions(unittest.TestCase):
    """Decisions of the closure round (2026-12-23), checked against the repository and the README facts."""

    def test_every_system_builder_agent_of_the_repository_is_on_glm_high(self):
        refs = model_refs()
        self.assertEqual([], [agent for agent in system_builders_in_repository() if refs.get(agent) != f"{GLM}#high"])

    def test_devops_escalation_to_glm_is_documented(self):
        documented = readme_text(DEVOPS)
        self.assertEqual([], [piece for piece in ("escalat", f"{GLM}#high") if piece not in documented])

    def test_image_specialist_is_marked_conditional_while_image_input_is_unconfirmed(self):
        unconfirmed = checks.load_json(HERE / "catalog.json").get("image_input", {}).get(FLASH) != "confirmed"
        self.assertEqual(unconfirmed, "conditional" in readme_text(IMAGE_SPECIALIST))


class ScriptPaths(unittest.TestCase):
    """The scripts the routing rules run are reached by absolute path only, and only where the plan installs them."""

    ROUTING = ROOT / ".opencode/context/core/workflows/model-routing.md"
    TEXTS = (ROUTING, ROOT / ".opencode/scripts/session_budget.py")
    RELATIVE = re.compile(r"python3(?: -\w+)* \.opencode/scripts/")
    INSTALLED = re.compile(r"\$HOME/\.config/opencode/scripts/([\w.]+\.py)")

    def test_no_command_runs_a_script_by_a_path_relative_to_the_working_directory(self):
        for path in self.TEXTS:
            with self.subTest(path=path.relative_to(ROOT).as_posix()):
                found = self.RELATIVE.search(path.read_text(encoding="utf-8"))
                self.assertIsNone(found, "a command runs a script by a path relative to the working directory")

    def test_every_installed_script_the_routing_doc_names_is_added_by_the_plan(self):
        added = checks.load_json(ROOT / ".opencode/scripts/install_plan.json")["add"]
        for name in self.INSTALLED.findall(self.ROUTING.read_text(encoding="utf-8")):
            with self.subTest(script=name):
                self.assertIn("scripts/" + name, added)



class Portability(unittest.TestCase):
    def test_deliverables_have_no_machine_specific_paths(self):
        files = sorted(HERE.glob("*.json")) + sorted(HERE.glob("*.md")) + sorted(HERE.glob("*.py"))
        self.assertEqual([], [p.name for p in files + [ASTRA_FILE]
                              if any(part in p.read_text(encoding="utf-8") for part in MACHINE_PATHS)])

    def test_fragment_is_not_an_auto_loaded_config_name(self):
        self.assertNotIn(FRAGMENT.name, AUTO_LOADED_NAMES)

    def test_directory_holds_no_auto_loaded_config(self):
        self.assertEqual([], [p.name for p in HERE.iterdir() if p.name in AUTO_LOADED_NAMES])
