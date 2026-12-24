"""Reversible switch of config files through a private vault (Linux, nothing deleted).

prepare() backs up the current entries and stages the planned ones in a new
vault directory without writing to the root. apply() switches the root to the
plan, recover() switches it back. recover() may be interrupted and repeated;
after an interrupted apply() only recover() is possible.
"""
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

FORMAT = 1


class Conflict(Exception):
    """Refused: the disk, the arguments or the vault differ from what is recorded."""


def require(ok):
    if not ok:
        raise Conflict("unexpected transaction state")


def state(p):
    """None, ('link', text), ('dir', mode) or ('file', mode, sha256)."""
    try:
        info = os.lstat(p)
    except FileNotFoundError:
        return None
    if stat.S_ISLNK(info.st_mode):
        return "link", os.readlink(p)
    if stat.S_ISDIR(info.st_mode):
        return "dir", stat.S_IMODE(info.st_mode)
    require(stat.S_ISREG(info.st_mode))
    fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        return "file", stat.S_IMODE(info.st_mode), hashlib.sha256(src.read()).hexdigest()


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def owned(path):
    return path.stat().st_uid == os.getuid()


def check_root(root):
    require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir())
    require(owned(root))


def private_dir(path):
    """A real directory that only its owner, the caller, may enter."""
    require(path.resolve(strict=True) == path and state(path) == ("dir", 0o700) and owned(path))


def read_private(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as src:
        info = os.fstat(src.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid())
        return src.read()


def safe(scope, name):
    """Path of a plan entry: canonical relative name below a real directory we own."""
    require(name == str(Path(name)) and name != "." and not Path(name).is_absolute()
            and ".." not in Path(name).parts)
    p = scope.root / name
    parent = p.parent
    require(parent.resolve(strict=True) == parent and parent.is_dir() and owned(parent))
    return p


@dataclass(frozen=True)
class Scope:
    root: Path
    trusted: tuple
    records: dict


def link_target(scope, p, item):
    """Where a link state points: another entry (alias) or a file below a trusted root."""
    if not item or item[0] != "link":
        return None
    direct = p.parent / item[1]
    # A short alias depends on another transaction entry. Its final realpath
    # legitimately changes as that entry switches between its two states.
    if direct.is_relative_to(scope.root):
        key = str(direct.relative_to(scope.root))
        if key in scope.records:
            require(safe(scope, key) == direct and direct != p)
            return {"entry": key}
    target = direct.resolve()
    require(any(target.is_relative_to(root) for root in scope.trusted))
    return [str(target), list(state(target) or ())]


def preserve(vault, p, name):
    """Keep a copy of a drifted item in the vault, then refuse."""
    folder = Path(tempfile.mkdtemp(dir=vault, prefix="conflict-"))
    snapshot = folder / "snapshot"
    if p.is_symlink() or p.is_file():
        shutil.copy2(p, snapshot, follow_symlinks=False)
        if not snapshot.is_symlink():
            sync(snapshot)
    (folder / "path").write_text(name, encoding="utf-8")
    sync(folder / "path")
    sync(folder)
    sync(vault)
    raise Conflict("drift detected; original left in place")


def verify(scope, vault, name, record):
    """Check the entry's directory and both recorded link states against the disk."""
    p = safe(scope, name)
    parent = p.parent.stat()
    require(record["parent"] == [parent.st_dev, parent.st_ino])
    for item, expected in zip(record["items"], record["links"], strict=True):
        actual = link_target(scope, p, item)
        if isinstance(expected, dict):
            ref = safe(scope, expected["entry"])
            require(actual == expected)
            observed = state(ref)
            if (list(observed) if observed else None) not in scope.records[expected["entry"]]["items"]:
                preserve(vault, ref, expected["entry"])
            continue
        if actual != expected:
            require(isinstance(actual, list) and expected and actual[0] == expected[0])
            preserve(vault, Path(actual[0]), name)
    return p


def log(vault, undo, phase, name):
    fd = os.open(vault / "journal", os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
    with os.fdopen(fd, "a", encoding="utf-8") as out:
        print(json.dumps(["recover" if undo else "apply", phase, name]), file=out, flush=True)
        os.fsync(fd)


@contextmanager
def exclusive(base):
    """Serialize every transaction that keeps its vault under the same directory."""
    private_dir(base)
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def survey(scope, plan, before):
    """Validate the plan against the disk before anything is created."""
    rows = []
    for name, value in plan.items():
        p = safe(scope, name)
        current = state(p)
        require(current == before.get(name) and (current is None or current[0] != "dir"))
        require(value is None or isinstance(value, str)
                or (isinstance(value, Path) and value.is_absolute() and value.is_file()))
        if current is not None and current[0] == "link":
            link_target(scope, p, current)
        if isinstance(value, Path):
            link_target(scope, p, ("link", str(value)))
        rows.append((name, value, p, current))
    return rows


def stage_entry(new, value):
    """Create the staged entry inside the vault."""
    if isinstance(value, Path):
        new.symlink_to(value)
    elif value is not None:
        new.write_text(value, encoding="utf-8")
    return state(new)


def stage(scope, vault, plan, before):
    rows = survey(scope, plan, before)
    require(state(vault) is None)
    vault.mkdir(mode=0o700)
    os.chmod(vault, 0o700)
    entries = []
    for i, (name, value, p, current) in enumerate(rows):
        old, new = vault / f"old{i}", vault / f"new{i}"
        require(p.parent.stat().st_dev == vault.stat().st_dev)
        if current is not None:
            shutil.copy2(p, old, follow_symlinks=False)
            require(state(p) == state(old))
        staged = stage_entry(new, value)
        for f in (old, new):
            if not f.is_symlink() and f.exists():
                sync(f)
        parent = p.parent.stat()
        items = [current, staged]
        entries.append([name, dict(items=items, parent=[parent.st_dev, parent.st_ino],
                                   links=[link_target(scope, p, item) for item in items])])
    (vault / "journal").touch(mode=0o600, exist_ok=False)
    sync(vault / "journal")
    manifest = dict(format=FORMAT, root=str(scope.root), trusted=[str(r) for r in scope.trusted], entries=entries)
    (vault / "manifest").write_text(json.dumps(manifest), encoding="utf-8")
    sync(vault / "manifest")
    sync(vault)
    sync(vault.parent)
    scope, entries = load(vault, scope.root)
    recheck(scope, entries, vault)
    return vault


def recheck(scope, entries, vault):
    """Refuse if the root moved while the vault was being written."""
    for name, record in entries:
        old = record["items"][0]
        require(state(verify(scope, vault, name, record)) == (tuple(old) if old else None))


def load(vault, root):
    """Rebuild the scope from the manifest; a vault belongs to exactly one root."""
    root, vault = Path(root), Path(vault)
    check_root(root)
    private_dir(vault)
    try:
        data = json.loads(read_private(vault / "manifest"))
    except ValueError as error:
        raise Conflict("unreadable manifest") from error
    require(isinstance(data, dict) and set(data) == {"format", "root", "trusted", "entries"})
    require(data["format"] == FORMAT and data["root"] == str(root))
    entries = data["entries"]
    names = dict(entries)
    require(len(entries) == len(names))
    return Scope(root, tuple(Path(item) for item in data["trusted"]), names), entries


def prepare(root, vault, trusted, plan, before):
    """Create the vault for plan; the root is read, never written.

    plan maps a relative name to a Path (symlink to it), str (text) or None
    (park the entry in the vault); before holds the state() of every entry
    when the plan was made.
    """
    root, vault = Path(root), Path(vault)
    check_root(root)
    require(vault.is_absolute() and not vault.is_relative_to(root) and not root.is_relative_to(vault))
    trusted = tuple(Path(item) for item in trusted)
    require(all(item.is_absolute() for item in trusted))
    trusted = tuple(item.resolve(strict=True) for item in trusted)
    require(all(item.is_dir() for item in trusted))
    with exclusive(vault.parent):
        return stage(Scope(root, trusted, dict(plan)), vault, plan, before)


def operations(scope, vault, entries, undo):
    """Validate every entry before the first change; yield the steps still to do."""
    for i, (name, record) in enumerate(entries):
        p = verify(scope, vault, name, record)
        a, b = record["items"]
        old, new = vault / f"old{i}", vault / f"new{i}"
        a, b = tuple(a) if a else None, tuple(b) if b else None
        current = state(p)
        if current not in (a, b):
            preserve(vault, p, name)
        if a == b:
            require(current == a)
            continue
        if undo and current == a:
            continue
        start, end = (b, a) if undo else (a, b)
        require(current == start and state(old) == a)
        require(state(new) == (None if undo else b))
        parking = vault / f"park{i}"
        require(state(parking) is None or (undo and b is None and state(parking) == a))
        yield p, name, start, end, old if undo else new, parking, record


def execute_steps(scope, vault, entries, undo, hook):
    steps = list(operations(scope, vault, entries, undo))
    if undo:
        steps.reverse()
    for i, (p, name, start, end, target, parking, record) in enumerate(steps, 1):
        log(vault, undo, "start", name)
        verify(scope, vault, name, record)
        if state(p) != start:
            preserve(vault, p, name)
        require(state(target) == end)
        if end is None:
            require(state(parking) is None)
            p.rename(parking)
        else:
            target.replace(p)
        sync(p.parent)
        sync(vault)
        hook(i)
        require(state(p) == end)
        log(vault, undo, "done", name)
    finish(scope, vault, entries, undo)
    return len(steps)


def finish(scope, vault, entries, undo):
    """Confirm every entry reached its recorded final state."""
    for name, record in entries:
        p = verify(scope, vault, name, record)
        expected = record["items"][0 if undo else 1]
        if list(state(p) or ()) != (expected or []):
            preserve(vault, p, name)


def change(vault, root, undo, hook):
    vault = Path(vault)
    with exclusive(vault.parent):
        scope, entries = load(vault, root)
        return execute_steps(scope, vault, entries, undo, hook or (lambda i: None))


def apply(vault, root, hook=None):
    """Switch the root to the plan; refused once any step was done."""
    return change(vault, root, False, hook)


def recover(vault, root, hook=None):
    """Switch the root back to the recorded original state; safe to repeat."""
    return change(vault, root, True, hook)
