"""Preview or replace the active set in an installed V2 JSON profile (Linux)."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile

from mcp_profile import disable_all_except


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def switch(path, names, *, apply=False):
    """Only update an already migrated profile. Never run a server."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise ValueError("not a private regular file")
        fcntl.flock(src, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raw = src.read()
        config = json.loads(raw, object_pairs_hook=unique)
        if not isinstance(config, dict) or not isinstance(config.get("mcp"), dict):
            raise ValueError("missing MCP profile")
        if set(config["mcp"]) != {"servers"}:
            raise ValueError("migration required")
        updated = disable_all_except(config, names)
        active = {k for k, v in config["mcp"]["servers"].items()
                  if v.get("disabled") is not True}
        if names and active and active != set(names):
            raise ValueError("another set is active")
        if apply and updated != config:
            replace_checked(path, info, raw, updated)
        return sorted(set(names))


def replace_checked(path, info, raw, updated):
    # Check before staging as well as immediately before replacement.
    if not os.path.samestat(info, path.lstat()) or path.read_bytes() != raw:
        raise ValueError("concurrent edit")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".mcp-", delete=False) as out:
        out.write((json.dumps(updated, indent=2, allow_nan=False) + "\n").encode())
        out.flush()
        os.fsync(out.fileno())
    if not os.path.samestat(info, path.lstat()) or path.read_bytes() != raw:
        raise ValueError("concurrent edit")
    os.replace(out.name, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(
        os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    ) / "opencode/opencode.json")
    parser.add_argument("--apply", action="store_true", help="write; otherwise preview only")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--only", nargs="+", help="exact server names; all others off")
    action.add_argument("--off", action="store_true", help="disable all servers")
    args = parser.parse_args()
    try:
        enabled = switch(args.config, args.only or [], apply=args.apply)
    except (ValueError, OSError):
        parser.error("not applied: check V2 JSON, names, file ownership and concurrent edits")
    print("Configured:" if args.apply else "Preview:", json.dumps(enabled))


if __name__ == "__main__":
    main()
