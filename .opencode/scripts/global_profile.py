"""Prepare an OAC profile in memory. Does not install, log or invoke providers."""
import json
from pathlib import Path

from mcp_profile import disable_all_except


FRAGMENT = (Path(__file__).resolve().parents[1] / "config/models-staging"
            / "staging-models.v2.fragment.json")
COMPAT = {
    "Task Manager": "subagents/core/task-manager",
    "Coder Agent": "subagents/code/coder-agent",
    "Documentation": "subagents/core/documentation",
    "Reviewer": "subagents/code/reviewer",
    "Tester": "subagents/code/test-engineer",
    "Build Agent": "subagents/code/build-agent",
    "Codebase Pattern Analyst": "subagents/core/contextscout",
    "explore": "subagents/core/contextscout",
}


def candidate(current):
    profile = disable_all_except(current)
    if profile.get("default_agent") != "core/openagent":
        raise ValueError("unexpected primary agent")
    assignments = json.loads(FRAGMENT.read_text(encoding="utf-8"))["agents"]
    legacy = profile.get("agent", {})
    agents = profile.setdefault("agents", {})
    if not isinstance(legacy, dict) or not isinstance(agents, dict):
        raise ValueError("invalid agent mappings")
    if legacy.keys() & (agents.keys() | assignments.keys()):
        raise ValueError("ambiguous agent mapping")
    for name, entry in assignments.items():
        if agents.setdefault(name, entry) != entry:
            raise ValueError("conflicting local assignment")
    for name in COMPAT.keys() & legacy.keys():
        if not isinstance(legacy[name], dict):
            raise ValueError("invalid compatibility role")
        legacy[name]["model"] = assignments[COMPAT[name]]["model"]
    options = legacy.get("Tester", {}).get("options", {})
    if not isinstance(options, dict):
        raise ValueError("invalid tester options")
    options.pop("reasoning_effort", None)
    return profile
