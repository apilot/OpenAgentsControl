"""Pure helpers for checking the staging model fragment and the Astra reviewer agent.

Standard library only: every check reads files of this repository and nothing else.
"""
import fnmatch
import json
import re
from pathlib import Path

MODEL_REF = re.compile(r"^([a-z0-9.-]+/[a-z0-9.-]+)#([a-z]+)$")
RULE_FIELDS = ("action", "resource", "effect")


def load_json(path):
    """Parsed content of a JSON file (validation at the boundary)."""
    return json.loads(Path(path).read_text(encoding="utf-8"))


def split_frontmatter(text):
    """(frontmatter lines, body lines) of a '---'-delimited agent file; no delimiter means no frontmatter."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return [], lines
    end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    return lines[1:end], lines[end + 1:]


def frontmatter_scalars(lines):
    """Top-level 'key: value' pairs; comments, list items and continuation lines are skipped."""
    scalars = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped[0] in "#-" or line[0] in " \t":
            continue
        key, sep, value = line.partition(":")
        if sep:
            scalars[key.strip()] = value.split(" #")[0].strip().strip('"')
    return scalars


def permission_rules(lines):
    """Rules of the 'permissions:' block as (action, resource, effect) tuples in file order."""
    rules, inside = [], False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped[0] == "#":
            continue
        if line[0] not in " \t-":
            inside = stripped.startswith("permissions:")
            continue
        if not inside:
            continue
        if stripped.startswith("- "):
            rules.append({})
            stripped = stripped[2:].strip()
        key, sep, value = stripped.partition(":")
        if sep and rules:
            rules[-1][key.strip()] = value.split(" #")[0].strip().strip('"')
    return [tuple(rule.get(field) for field in RULE_FIELDS) for rule in rules]


def agent_ids(agent_dir):
    """{registry id: file} of every agent file: frontmatter `name`, else the path under agent_dir."""
    result = {}
    for path in sorted(Path(agent_dir).rglob("*.md")):
        frontmatter, _ = split_frontmatter(path.read_text(encoding="utf-8"))
        name = frontmatter_scalars(frontmatter).get("name")
        stem = path.relative_to(agent_dir).with_suffix("").as_posix()
        result[name or stem] = path
    return result


def parse_model_ref(reference):
    """('provider/model', 'variant') of a 'provider/model#variant' reference; (None, None) when malformed."""
    match = MODEL_REF.match(reference or "")
    return (match[1], match[2]) if match else (None, None)


def decide(rules, action, resource):
    """Effect for (action, resource): the last matching rule wins; before any rule the base policy allows."""
    effect = "allow"
    for rule_action, rule_resource, rule_effect in rules:
        if rule_action in ("*", action) and fnmatch.fnmatchcase(resource, rule_resource):
            effect = rule_effect
    return effect
