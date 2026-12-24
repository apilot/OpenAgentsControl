"""Read-only plan of the managed OpenCode configuration.

`plan()` says what every managed entry below an installation `root` must
become: the `Path` of the file it links to, the `str` it holds, or `None`
to park a duplicate alias. The narrow list of managed names is recorded in
`install_plan.json`; anything else below `root` is left alone. A name that
is not in the recorded state is refused, never overwritten. Nothing here
writes: `install_transaction` executes a plan.
"""
import json
import os
from pathlib import Path

from global_profile import candidate
from global_roles import ROLES, render_role, render_rules
from global_scout import render
from mcp_switch import unique

MANAGED = Path(__file__).resolve().with_name("install_plan.json")


def directory(path):
    """The real directory `path` leads to; a missing path or a file is an error."""
    real = path.resolve(strict=True)
    if not real.is_dir():
        raise ValueError(f"expected a directory: {path}")
    return real


def relative(name):
    """A canonical relative name such as `agent/a.md`: never absolute, empty, `.` or `..`."""
    path = Path(name)
    if not path.parts or name != str(path) or path.is_absolute() or ".." in path.parts:
        raise ValueError(f"unsafe relative name: {name!r}")
    return path


def entry(root, name):
    """Path of a managed name below a real directory we can speak about."""
    path = root / relative(name)
    if path.parent.resolve(strict=True) != path.parent or not path.parent.is_dir():
        raise ValueError(f"{name}: parent is not a real directory")
    return path


def samefile(path, other):
    """True when both paths exist and are the same file."""
    try:
        return path.samefile(other)
    except OSError:
        return False


def legacy_link(path, legacy, name, rel):
    """Refuse unless `path` is a link to the file `rel` of the legacy configuration."""
    if not path.is_symlink() or not samefile(path, legacy / relative(rel)):
        raise ValueError(f"{name}: expected a link into the legacy configuration")
    return path


def source_file(source, name):
    """The file a managed name takes from `source`; it has to be there."""
    path = source / relative(name)
    if not path.is_file():
        raise ValueError(f"{name}: missing from source")
    return path


def relinked(root, source, legacy, names):
    """Recorded legacy links are pointed at the file of the same name below `source`."""
    entries = {}
    for name, rel in names.items():
        wanted = source_file(source, name)
        legacy_link(entry(root, name), legacy, name, rel)
        entries[name] = wanted
    return entries


def parked(root, aliases):
    """A duplicate alias is parked; it has to alias its canonical entry."""
    entries = {}
    for name, canonical in aliases.items():
        path, keep = entry(root, name), entry(root, canonical)
        if not path.is_symlink() or not samefile(path, keep):
            raise ValueError(f"{name}: expected an alias of {canonical}")
        entries[name] = None
    return entries


def repaired(root, legacy, names):
    """A legacy link left dangling is pointed at the file the legacy tree holds now."""
    entries = {}
    for name, fix in names.items():
        path, wanted = entry(root, name), legacy / relative(fix["file"])
        if (not path.is_symlink() or path.exists() or os.readlink(path) != fix["link"]
                or not wanted.is_file()):
            raise ValueError(f"{name}: expected the recorded dangling legacy link and its file")
        entries[name] = wanted
    return entries


def added(root, source, names):
    """A name new to the installation links to `source`; one already linked to that file stays."""
    entries = {}
    for name in names:
        wanted = source_file(source, name)
        path = entry(root, name)
        if path.is_symlink() and samefile(path, wanted):
            continue
        if path.is_symlink() or path.exists():
            raise ValueError(f"{name}: unexpected local entry")
        entries[name] = wanted
    return entries


def kept(root, legacy, names):
    """Local-only exceptions keep their current bytes; each has to be the recorded legacy link."""
    entries = {}
    for name, rel in names.items():
        path = legacy_link(entry(root, name), legacy, name, rel)
        entries[name] = path.read_bytes().decode("utf-8")
    return entries


def rendered(root, source, legacy, spec):
    """Rules, roles, the scout and the profile as the generators make them.

    The first three replace a legacy link of the same name; the profile is
    the local file rewritten through the candidate."""
    names = [spec["rules"], *(f"agent/{role}.md" for role in ROLES), spec["scout"]["name"]]
    for name in names:
        legacy_link(entry(root, name), legacy, name, name)
    profile = entry(root, spec["profile"])
    if profile.is_symlink() or not profile.is_file():
        raise ValueError(f"{spec['profile']}: expected a local regular file")
    rules = entry(root, spec["rules"]).read_text(encoding="utf-8")
    current = json.loads(profile.read_bytes(), object_pairs_hook=unique)
    extensions = [entry(root, name) for name in spec["scout"]["extensions"]]
    return {
        spec["rules"]: render_rules(rules),
        **{f"agent/{role}.md": render_role(role, root) for role in ROLES},
        spec["scout"]["name"]: render(root / "context", source / "context", extensions=extensions),
        spec["profile"]: json.dumps(candidate(current), indent=2, allow_nan=False) + "\n",
    }


def plan(root, source, legacy, managed=None):
    """Entries `{name: Path | str | None}` for the installation at `root`.

    `source` is the `.opencode` checkout the entries are taken from, `legacy`
    the external configuration `root` currently links into and `managed` the
    manifest (default: the one shipped next to this module). Reads only;
    refuses with `ValueError` naming the entry — never its content — when the
    disk is not in the recorded state; a missing directory raises
    `FileNotFoundError`.
    """
    root, source, legacy = (directory(path) for path in (root, source, legacy))
    spec = json.loads(Path(managed or MANAGED).read_bytes())
    return (relinked(root, source, legacy, spec["link"])
            | parked(root, spec["park"])
            | repaired(root, legacy, spec["repair"])
            | added(root, source, spec["add"])
            | kept(root, legacy, spec["snapshot"])
            | rendered(root, source, legacy, spec))
