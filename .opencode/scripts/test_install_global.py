"""The CLI on isolated copies of the real layout; live and sources are only read.

OAC_REHEARSAL=<folder holding replica.py> is required; every class builds
its own copy once. The CLI runs as a separate process with umask 0: it has
to narrow it itself.
"""
import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import install_global

SCRIPT = Path(__file__).resolve().with_name("install_global.py")
REFUSED = "install_global: refused: "
REHEARSAL = os.environ.get("OAC_REHEARSAL")


def run(*args):
    """The CLI as a user runs it; stdout and stderr are text."""
    command = [sys.executable, "-B", str(SCRIPT), *map(str, args)]
    return subprocess.run(command, capture_output=True, text=True, umask=0, check=False)


def cli(root, *args, legacy=None):
    """The CLI for one installation; `legacy` is passed when given."""
    return run("--root", root, *(("--legacy", legacy) if legacy else ()), *args)


def done(vault, kind):
    """Names the journal reports as switched by apply or recover."""
    lines = map(json.loads, (vault / "journal").read_text().splitlines())
    return [name for action, phase, name in lines if action == kind and phase == "done"]


def mode(path):
    return stat.S_IMODE(path.lstat().st_mode)


def kind(value):
    return "link" if isinstance(value, Path) else "text" if value is not None else "park"


def summary(names):
    """The last line preview prints for a plan."""
    counts = dict.fromkeys(("link", "text", "park"), 0)
    for value in names.values():
        counts[kind(value)] += 1
    return f"entries {len(names)}: " + ", ".join(f"{name} {count}" for name, count in counts.items())


class Copy(unittest.TestCase):
    """One isolated copy of the live installation, built once per class."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, REHEARSAL)
        import replica
        cls.replica, cls.copy = replica, replica.build()

    def check_original(self):
        """The copy is exactly the live tree it was made from; live and sources are untouched."""
        replica, copy = self.replica, self.copy
        self.assertEqual(replica.fingerprint(copy.root), copy.live)
        replica.check_sources(copy)

    def check_applied(self, steps):
        """Every entry reached its planned state, text is private, and nothing else moved."""
        replica, t = self.replica, self.copy
        replica.validate(t)
        changed = [name for name in t.names if replica.state(t.root / name) != t.live.get(name)]
        self.assertEqual(len(changed), steps)
        for name, value in t.names.items():
            if value is None:
                self.assertIsNone(replica.state(t.root / name), name)
            elif isinstance(value, str):
                path = t.root / name
                self.assertEqual(path.read_bytes(), value.encode("utf-8"), name)
                self.assertEqual(mode(path), 0o600, name)
        replica.check_sources(t)


@unittest.skipUnless(REHEARSAL, "OAC_REHEARSAL=<folder with replica.py> required")
class Replanned(Copy):
    """prepare refuses a plan that is not the same when read again; the root is never written."""

    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))  # main() narrows the umask of its caller

    def prepare(self, vault):
        """prepare in this process: the exit code and the line on stderr."""
        t, replica = self.copy, self.replica
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            code = install_global.main(["--root", str(t.root), "--legacy", str(replica.D),
                                        "prepare", "--vault", str(vault)])
        return code, out.getvalue()

    def test_prepare_refuses_a_plan_that_changes_between_two_readings(self):
        t, replica = self.copy, self.replica
        vault = t.base / "vault-read"
        first = install_global.plan(t.root, replica.R, replica.D)
        second = dict(first, **{"AGENTS.md": first["AGENTS.md"] + "\n"})
        with mock.patch.object(install_global, "plan", side_effect=[first, second]):
            self.assertEqual(self.prepare(vault),
                             (1, REFUSED + "inputs changed while planning; nothing was prepared\n"))
        self.assertFalse(vault.exists())
        self.check_original()

    def test_prepare_refuses_inputs_that_change_while_the_vault_is_written(self):
        t, replica = self.copy, self.replica
        vault = t.base / "vault-written"
        first = install_global.plan(t.root, replica.R, replica.D)
        third = dict(first, **{"AGENTS.md": "changed"})
        with mock.patch.object(install_global, "plan", side_effect=[first, first, third]):
            self.assertEqual(self.prepare(vault),
                             (1, REFUSED + "inputs changed while planning; do not apply this vault\n"))
        self.assertTrue((vault / "manifest").is_file())
        self.assertEqual(mode(vault), 0o700)
        self.assertEqual(mode(vault / "manifest"), 0o600)
        self.check_original()


@unittest.skipUnless(REHEARSAL, "OAC_REHEARSAL=<folder with replica.py> required")
class RoundTrip(Copy):
    """The real cycle through the CLI. The argument tests only read: any order is fine."""

    def test_cycle_through_the_cli(self):
        replica, t = self.replica, self.copy
        root, vault, entries = t.root, t.base / "vault-cli", len(t.names)
        seen = cli(root, legacy=replica.D)  # preview is the default
        self.assertEqual((seen.returncode, seen.stderr), (0, ""), seen.stderr)
        self.assertEqual(seen.stdout.splitlines()[-1], summary(t.names))
        self.check_original()
        listed = cli(root, "preview", "--names", legacy=replica.D).stdout.splitlines()
        expected = [f"{kind(value)} {name}" for name, value in t.names.items()]
        self.assertEqual(sorted(listed[3:-1]), sorted(expected))  # the order is not a contract
        self.assertEqual(listed[-1], summary(t.names))
        for value in t.names.values():
            if isinstance(value, str):
                self.assertNotIn(value[:200], "\n".join(listed))
        absent = cli(root, "apply", "--vault", t.base / "absent", "--yes")
        self.assertEqual((absent.returncode, absent.stdout), (1, ""))
        self.assertNotIn("Traceback", absent.stderr)
        self.assertEqual(len(absent.stderr.splitlines()), 1)
        made = cli(root, "prepare", "--vault", vault, legacy=replica.D)
        self.assertEqual((made.returncode, made.stderr), (0, ""), made.stderr)
        self.assertEqual(made.stdout.splitlines(), [f"prepared {vault}: entries {entries}"])
        self.check_original()
        self.assertEqual((mode(vault), mode(vault / "manifest"), mode(vault / "journal")),
                         (0o700, 0o600, 0o600))
        staged = [p for p in vault.glob("new*") if not p.is_symlink()]
        self.assertEqual({mode(p) for p in staged}, {0o600})
        self.assertEqual(len(staged), sum(isinstance(v, str) for v in t.names.values()))
        checked = cli(root, "verify", "--vault", vault, "--expect", "recovered")
        self.assertEqual((checked.returncode, checked.stdout.splitlines()),
                         (0, [f"verified recovered: entries {entries}"]), checked.stderr)
        refused = cli(root, "apply", "--vault", vault)
        self.assertEqual((refused.returncode, refused.stdout), (1, ""))
        self.assertEqual(refused.stderr, REFUSED + "apply changes the root; --yes confirms\n")
        self.check_original()
        applied = cli(root, "apply", "--vault", vault, "--yes")
        self.assertEqual((applied.returncode, applied.stderr), (0, ""), applied.stderr)
        steps = int(applied.stdout.split()[1])
        self.assertEqual(applied.stdout.splitlines(), [f"applied {steps} steps"])
        self.assertTrue(0 < steps <= entries)
        self.check_applied(steps)
        checked = cli(root, "verify", "--vault", vault, "--expect", "applied")
        self.assertEqual((checked.returncode, checked.stdout.splitlines()),
                         (0, [f"verified applied: entries {entries}"]), checked.stderr)
        refused = cli(root, "recover", "--vault", vault)
        self.assertEqual((refused.returncode, refused.stdout), (1, ""))
        self.assertEqual(refused.stderr, REFUSED + "recover changes the root; --yes confirms\n")
        self.check_applied(steps)
        recovered = cli(root, "recover", "--vault", vault, "--yes")
        self.assertEqual((recovered.returncode, recovered.stderr), (0, ""), recovered.stderr)
        self.assertEqual(recovered.stdout.splitlines(), [f"recovered {steps} steps"])
        self.check_original()
        again = cli(root, "recover", "--vault", vault, "--yes")
        self.assertEqual((again.returncode, again.stdout.splitlines()), (0, ["recovered 0 steps"]))
        self.check_original()
        checked = cli(root, "verify", "--vault", vault, "--expect", "recovered")
        self.assertEqual((checked.returncode, checked.stdout.splitlines()),
                         (0, [f"verified recovered: entries {entries}"]), checked.stderr)
        spent = cli(root, "apply", "--vault", vault, "--yes")
        self.assertEqual((spent.returncode, spent.stdout), (1, ""))
        self.assertNotIn("Traceback", spent.stderr)
        self.check_original()
        self.assertEqual((len(done(vault, "apply")), len(done(vault, "recover"))), (steps, steps))
        self.assertEqual(list(vault.glob("conflict-*")), [])
        print("cli cycle verified", t.base, "entries", entries, "steps", steps)

    def test_legacy_is_required_to_plan_and_refused_with_a_vault(self):
        t, replica = self.copy, self.replica
        unplanned = t.base / "vault-unplanned"
        planning = cli(t.root, "prepare", "--vault", unplanned)
        self.assertEqual((planning.returncode, planning.stdout), (1, ""))
        self.assertEqual(planning.stderr, REFUSED + "--legacy is required to plan\n")
        self.assertFalse(unplanned.exists())
        vaulted = cli(t.root, "apply", "--vault", t.base / "vault-cli", "--yes", legacy=replica.D)
        self.assertEqual((vaulted.returncode, vaulted.stdout), (1, ""))
        self.assertEqual(vaulted.stderr, REFUSED + "--legacy is not used with a vault\n")
        self.check_original()

    def test_usage_errors_print_the_usage_and_never_the_arguments(self):
        missing = run("preview")
        self.assertEqual((missing.returncode, missing.stdout), (2, ""))
        self.assertTrue(missing.stderr.startswith("usage: install_global "), missing.stderr)
        self.assertTrue(missing.stderr.endswith("install_global: invalid usage\n"))
        wrong = run("--root", self.copy.root, "verify", "--vault", "v", "--expect", "s3cr3t-value")
        self.assertEqual((wrong.returncode, wrong.stdout), (2, ""))
        self.assertNotIn("s3cr3t-value", wrong.stderr)
        self.assertNotIn("Traceback", wrong.stderr)
        self.check_original()


if __name__ == "__main__":
    unittest.main()
