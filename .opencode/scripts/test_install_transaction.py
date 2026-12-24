"""Synthetic files only. OAC_TX_TEST_DIR keeps every fixture under one folder."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from install_transaction import Conflict, apply, prepare, recover, state

STEPS = 6
SCRIPTS = Path(__file__).resolve().parent
CRASH = """import os, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from install_transaction import apply
def crash(i):
    if i == int(sys.argv[4]):
        os._exit(73)
apply(Path(sys.argv[2]), Path(sys.argv[3]), crash)
"""
LOCKED = """import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from install_transaction import apply
try:
    apply(Path(sys.argv[2]), Path(sys.argv[3]))
except BlockingIOError:
    sys.exit(71)
"""


def fingerprint(root):
    return {str(p.relative_to(root)): state(p) for p in root.rglob("*")}


def journal(vault):
    return [json.loads(line) for line in (vault / "journal").read_text().splitlines()]


class InstallTransaction(unittest.TestCase):
    def setUp(self):
        base = os.environ.get("OAC_TX_TEST_DIR")
        if base:
            Path(base).mkdir(parents=True, exist_ok=True)
        self.base = Path(tempfile.mkdtemp(prefix="tx-", dir=base)).resolve()
        self.root, self.private, self.src = (self.base / n for n in ("root", "private", "src"))
        for folder in (self.root / "agent/sub", self.private, self.src):
            folder.mkdir(parents=True)
        os.chmod(self.private, 0o700)
        (self.src / "a.md").write_text("source a\n")
        (self.src / "b.md").write_text("source b\n")
        (self.root / "keep.txt").write_text("keep\n")
        (self.root / "agent/local.md").write_text("local\n")
        (self.root / "agent/sub/canon.md").write_text("canon\n")
        (self.root / "agent/alias.md").symlink_to("sub/canon.md")
        (self.root / "agent/old-link.md").symlink_to(self.src / "b.md")
        (self.root / "agent/gone.txt").write_text("gone\n")
        (self.root / "agent/same.txt").write_text("same\n")
        self.plan = {
            "agent/local.md": "rendered\n",            # file -> text
            "agent/sub/canon.md": self.src / "a.md",   # file -> link
            "agent/alias.md": None,                    # alias -> parked
            "agent/old-link.md": "text\n",             # link -> text
            "agent/gone.txt": None,                    # file -> parked
            "agent/new.md": self.src / "b.md",         # absent -> link
            "agent/same.txt": "same\n",                # unchanged: no step
        }
        self.before = {name: state(self.root / name) for name in self.plan}
        self.original = fingerprint(self.root)

    def vault(self, label):
        return self.private / f"vault-{label}"

    def crash(self, code, vault, step):
        cmd = [sys.executable, "-B", "-c", code, str(SCRIPTS), str(vault), str(self.root), str(step)]
        return subprocess.run(cmd).returncode

    def test_apply_switches_and_recover_restores_without_deleting(self):
        vault = prepare(self.root, self.vault("a"), [self.src], self.plan, self.before)
        self.assertEqual(fingerprint(self.root), self.original)
        self.assertEqual(apply(vault, self.root), STEPS)
        self.assertEqual((self.root / "agent/local.md").read_text(), "rendered\n")
        self.assertTrue((self.root / "agent/sub/canon.md").samefile(self.src / "a.md"))
        self.assertTrue((self.root / "agent/new.md").samefile(self.src / "b.md"))
        self.assertEqual((self.root / "agent/old-link.md").read_text(), "text\n")
        self.assertEqual(journal(vault)[-1], ["apply", "done", "agent/new.md"])
        parked = {p.name: state(p) for p in vault.glob("park*")}
        self.assertEqual(parked, {"park2": ("link", "sub/canon.md"), "park4": self.before["agent/gone.txt"]})
        self.assertEqual(recover(vault, self.root), STEPS)
        self.assertEqual(fingerprint(self.root), self.original)
        self.assertEqual(recover(vault, self.root), 0)
        with self.assertRaises(Conflict):
            apply(vault, self.root)
        self.assertEqual(fingerprint(self.root), self.original)

    def test_process_loss_is_finished_by_repeated_rollback(self):
        for limit in (2, STEPS):
            with self.subTest(limit=limit):
                vault = prepare(self.root, self.vault(f"crash{limit}"), [self.src], self.plan, self.before)
                self.assertEqual(self.crash(CRASH, vault, limit), 73)
                lines = journal(vault)
                self.assertEqual((lines[-1][:2], len(lines)), (["apply", "start"], 2 * limit - 1))
                self.assertEqual(self.crash(CRASH.replace("apply", "recover"), vault, 2), 73)
                self.assertEqual(journal(vault)[-1][:2], ["recover", "start"])
                self.assertEqual(recover(vault, self.root), limit - 2)
                self.assertEqual(recover(vault, self.root), 0)
                self.assertEqual(fingerprint(self.root), self.original)
                self.assertEqual(list(vault.glob("conflict-*")), [])

    def test_drift_in_root_refuses_and_keeps_a_snapshot(self):
        vault = prepare(self.root, self.vault("drift"), [self.src], self.plan, self.before)
        apply(vault, self.root)
        path = self.root / "agent/local.md"
        path.write_text("changed outside transaction")
        changed = fingerprint(self.root)
        with self.assertRaises(Conflict):
            recover(vault, self.root)
        self.assertEqual([p.read_text() for p in vault.glob("conflict-*/snapshot")],
                         ["changed outside transaction"])
        self.assertEqual([p.read_text() for p in vault.glob("conflict-*/path")], ["agent/local.md"])
        self.assertEqual(fingerprint(self.root), changed)
        path.write_text("rendered\n")
        self.assertEqual(recover(vault, self.root), STEPS)
        self.assertEqual(fingerprint(self.root), self.original)

    def test_edit_since_plan_refuses_before_creating_a_vault(self):
        (self.root / "agent/local.md").write_text("user edit")
        changed = fingerprint(self.root)
        vault = self.vault("stale")
        with self.assertRaises(Conflict):
            prepare(self.root, vault, [self.src], self.plan, self.before)
        self.assertEqual((state(vault), fingerprint(self.root)), (None, changed))

    def test_alias_and_link_target_are_tracked(self):
        vault = prepare(self.root, self.vault("alias"), [self.src], self.plan, self.before)
        apply(vault, self.root)
        canon, alias = self.root / "agent/sub/canon.md", self.root / "agent/alias.md"
        saved = self.base / "saved-link"
        canon.rename(saved)
        canon.symlink_to(self.root / "keep.txt")
        with self.assertRaises(Conflict):
            recover(vault, self.root)
        self.assertFalse(alias.is_symlink())
        canon.rename(self.base / "unexpected-link")
        saved.rename(canon)
        (self.src / "b.md").write_text("user change")
        with self.assertRaises(Conflict):
            recover(vault, self.root)
        self.assertEqual((self.src / "b.md").read_text(), "user change")
        self.assertEqual([p.read_text() for p in vault.glob("conflict-*/snapshot") if not p.is_symlink()],
                         ["user change"])
        (self.src / "b.md").write_text("source b\n")
        self.assertEqual(recover(vault, self.root), STEPS)
        self.assertEqual(fingerprint(self.root), self.original)

    def test_refuses_unsafe_or_untrusted_plan_before_creating_a_vault(self):
        vault = self.vault("bad")
        for name in ("../escape", "/tmp/escape", "agent/./local.md", ".", ""):
            with self.subTest(name=name), self.assertRaises(Conflict):
                prepare(self.root, vault, [self.src], self.plan | {name: "x\n"}, self.before)
        outside = self.base / "outside.md"
        outside.write_text("x\n")
        with self.assertRaises(Conflict):
            prepare(self.root, vault, [self.src], self.plan | {"agent/new.md": outside}, self.before)
        self.assertEqual((state(vault), fingerprint(self.root)), (None, self.original))

    def test_refuses_unprotected_layout_and_foreign_owner(self):
        open_dir = self.base / "open"
        open_dir.mkdir()
        os.chmod(open_dir, 0o755)
        layouts = ((self.root, open_dir / "vault-x"), (self.root, self.root / "vault-x"),
                   ("relative", self.vault("rel")))
        for root, vault in layouts:
            with self.subTest(vault=vault), self.assertRaises(Conflict):
                prepare(root, vault, [self.src], self.plan, self.before)
        self.assertEqual((state(open_dir / "vault-x"), state(self.vault("rel"))), (None, None))
        vault = prepare(self.root, self.vault("owner"), [self.src], self.plan, self.before)
        with mock.patch("os.getuid", return_value=os.getuid() + 1), self.assertRaises(Conflict):
            apply(vault, self.root)
        self.assertEqual(fingerprint(self.root), self.original)

    def test_vault_is_bound_to_one_root(self):
        vault = prepare(self.root, self.vault("bound"), [self.src], self.plan, self.before)
        other = self.base / "other"
        other.mkdir()
        with self.assertRaises(Conflict):
            apply(vault, other)
        (vault / "manifest").write_text("[]")
        with self.assertRaises(Conflict):
            apply(vault, self.root)
        self.assertEqual(fingerprint(self.root), self.original)

    def test_parallel_transaction_is_refused_by_the_lock(self):
        vault = prepare(self.root, self.vault("lock"), [self.src], self.plan, self.before)
        fd = os.open(self.private, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            cmd = [sys.executable, "-B", "-c", LOCKED, str(SCRIPTS), str(vault), str(self.root)]
            self.assertEqual(subprocess.run(cmd).returncode, 71)
        finally:
            os.close(fd)
        self.assertEqual(fingerprint(self.root), self.original)
        self.assertEqual(apply(vault, self.root), STEPS)
