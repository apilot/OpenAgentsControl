"""Render the installed ContextScout in memory; no writes to the checkout or HOME."""
from pathlib import Path
import re


TEMPLATE = Path(__file__).resolve().parents[1] / "agent/subagents/core/contextscout.md"


def canonical(path):
    root = path.resolve(strict=True)
    if (not root.is_dir() or root.name != "context"
            or not re.fullmatch(r"/[A-Za-z0-9_./ -]+", str(root))):
        raise ValueError("expected a literal context directory")
    return root


def extension_resource(root, path):
    relative = path.relative_to(root)
    target = path.resolve(strict=True)
    if (".." in relative.parts or not target.is_file() or target.suffix != ".md"
            or not re.fullmatch(r"/[A-Za-z0-9_./ -]+", str(target))
            or target.parts[-len(relative.parts)-1:] != ("context", *relative.parts)):
        raise ValueError("expected an explicitly selected context document")
    return str(target)


def render(installed_context, source_context, *, extensions=()):
    installed = canonical(installed_context)
    roots = dict.fromkeys((installed, canonical(source_context)))
    template = TEMPLATE.read_text(encoding="utf-8")
    header, body = template.split("\n---\n", 1)
    prefix, rules = header.split("permissions:\n", 1)
    local, marker, grants = rules.partition("  # Install-time only")
    if not marker or grants.count("{{OAC_CONTEXT_ROOT}}") != 2:
        raise ValueError("unexpected grant template")
    grants = grants.split("\n", 1)[1].replace("  # ", "  ")
    resources = [f"{root}/**" for root in roots]
    resources.extend(extension_resource(installed, path) for path in extensions)
    expanded = "".join(grants.replace("{{OAC_CONTEXT_ROOT}}/**", item).rstrip() + "\n"
                       for item in resources)
    metadata = "\n".join(line for line in prefix.splitlines() if not line.startswith("#"))
    location = f"Read `{installed}/core/config/paths.json` for local and global roots."
    body = body.replace("paths.json (loaded via @ reference).", "paths.json. " + location)
    return f"{metadata}\npermissions:\n{local}{expanded}---\n{body}"
