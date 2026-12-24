"""Synthetic trees only; OAC_PLAN_TEST_DIR keeps every fixture under one folder.

OAC_REHEARSAL=<folder holding replica.py> adds the comparison with the full
private copy the rehearsal builds: names and values are checked one by one
and no content is ever printed."""
import getpass
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from global_profile import candidate
from global_roles import ROLES, render_role, render_rules
from global_scout import render
from install_plan import MANAGED, plan
from install_transaction import Scope, state, survey

RULE = "5. **Бюджетный контроль:** /api/session 10M за 5 ч\n"
RULES = "# Rules\n" + RULE + "6. Keep\n"
STOCK = "stock\n"
PROFILE = {"default_agent": "core/openagent",
           "mcp": {"servers": {"demo": {"type": "local", "command": ["dummy"]}}}}
SCOUT = "agent/scout.md"
TRIVIAL_LOGINS = {"root", "user", "admin", "test", "guest", "runner"}


def folder(base=None):
    """A fresh private directory for one fixture tree."""
    return Path(tempfile.mkdtemp(prefix="oac-plan-", dir=base)).resolve()


def fingerprint(tree):
    """What a plan must leave untouched: type, mode, link text and bytes of every path."""
    out = {}
    for path in sorted(tree.rglob("*")):
        info = path.lstat()
        name = str(path.relative_to(tree))
        if stat.S_ISLNK(info.st_mode):
            out[name] = "link", os.readlink(path)
        elif stat.S_ISDIR(info.st_mode):
            out[name] = "dir", stat.S_IMODE(info.st_mode)
        else:
            out[name] = "file", stat.S_IMODE(info.st_mode), hashlib.sha256(path.read_bytes()).hexdigest()
    return out


class Layout:
    """A tiny installation (root), its source checkout and the legacy tree it links into."""

    def __init__(self, base, stock=True):
        self.base = base
        self.root, self.source, self.legacy = (base / part for part in ("root", "source", "legacy"))
        for tree in (self.root, self.source):
            for part in ("agent", "context"):
                (tree / part).mkdir(parents=True)
        (self.legacy / "agent").mkdir(parents=True)
        self.spec = {"link": {}, "park": {}, "repair": {}, "add": [], "snapshot": {},
                     "rules": "AGENTS.md", "profile": "opencode.json",
                     "scout": {"name": SCOUT, "extensions": []}}
        if stock:
            for name in ("AGENTS.md", SCOUT, *(f"agent/{role}.md" for role in ROLES)):
                self.paired(name, RULES if name == "AGENTS.md" else STOCK)
            self.file(self.root, "opencode.json", json.dumps(PROFILE) + "\n")

    def file(self, tree, name, text):
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def link(self, name, target):
        """A relative link in root; `target` may not exist."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(os.path.relpath(target, path.parent))
        return path

    def paired(self, name, text):
        """`name` as on a stock installation: a file of both trees, linked to the legacy one."""
        self.file(self.source, name, text)
        return self.link(name, self.file(self.legacy, name, text))

    def plan(self):
        manifest = self.base / "managed.json"
        manifest.write_text(json.dumps(self.spec), encoding="utf-8")
        return plan(self.root, self.source, self.legacy, manifest)


class Plan(unittest.TestCase):
    def setUp(self):
        self.layout = Layout(folder(os.environ.get("OAC_PLAN_TEST_DIR")))

    def generated(self):
        """The six entries every plan carries, as the generators make them."""
        root, source = self.layout.root, self.layout.source
        entries = {"AGENTS.md": render_rules(RULES),
                   SCOUT: render(root / "context", source / "context"),
                   "opencode.json": json.dumps(candidate(PROFILE), indent=2, allow_nan=False) + "\n"}
        entries.update({f"agent/{role}.md": render_role(role, root) for role in ROLES})
        return entries

    def test_generated_entries_come_from_the_generators(self):
        entries = self.layout.plan()
        self.assertEqual(entries, self.generated())
        self.assertNotIn("10M", entries["AGENTS.md"])
        self.assertIn(str(self.layout.root / "context"), entries[SCOUT])

    def test_generated_entries_require_their_legacy_links_and_a_local_profile(self):
        bare = Layout(folder(self.layout.base), stock=False)
        bare.file(bare.root, "AGENTS.md", RULES)  # a local copy where the legacy link belongs
        with self.assertRaisesRegex(ValueError, "^AGENTS.md: "):
            bare.plan()
        bare = Layout(folder(self.layout.base), stock=False)
        for name in ("AGENTS.md", SCOUT, *(f"agent/{role}.md" for role in ROLES)):
            bare.paired(name, RULES)
        bare.link("opencode.json", bare.file(bare.legacy, "opencode.json", json.dumps(PROFILE)))
        with self.assertRaisesRegex(ValueError, "^opencode.json: "):
            bare.plan()

    def test_links_take_the_file_of_the_same_name_from_source(self):
        layout = self.layout
        for name in ("agent/a.md", "context/core/b.md"):
            layout.paired(name, STOCK)
            layout.spec["link"][name] = name
        wanted = {name: layout.source / name for name in ("agent/a.md", "context/core/b.md")}
        self.assertEqual(layout.plan(), self.generated() | wanted)

    def test_links_refuse_anything_but_the_recorded_legacy_link(self):
        layout, spec = self.layout, self.layout.spec
        layout.file(layout.legacy, "agent/absent.md", "x\n")
        layout.link("agent/absent.md", layout.legacy / "agent/absent.md")  # no counterpart in source
        for tree in (layout.source, layout.legacy):
            for name in ("agent/copy.md", "agent/else.md", "agent/outside.md"):
                layout.file(tree, name, "same bytes\n")
        layout.file(layout.root, "agent/copy.md", "same bytes\n")  # a local copy of the same bytes
        layout.link("agent/else.md", layout.legacy / "agent/copy.md")  # a link to another legacy file
        layout.link("agent/outside.md", layout.file(layout.base, "elsewhere.md", "x\n"))
        for name in ("agent/absent.md", "agent/copy.md", "agent/else.md", "agent/outside.md"):
            spec["link"] = {name: name}
            with self.assertRaisesRegex(ValueError, f"^{name}: ", msg=name):
                layout.plan()

    def test_duplicate_alias_is_parked_only_while_it_aliases_its_canonical(self):
        layout, spec = self.layout, self.layout.spec
        canonical = layout.paired("agent/canonical.md", STOCK)
        layout.link("agent/alias.md", canonical)
        spec["park"] = {"agent/alias.md": "agent/canonical.md"}
        self.assertEqual(layout.plan(), self.generated() | {"agent/alias.md": None})
        layout.link("agent/elsewhere.md", layout.file(layout.legacy, "agent/other.md", "other\n"))
        layout.file(layout.root, "agent/copy.md", "legacy\n")
        for name in ("agent/elsewhere.md", "agent/copy.md"):
            spec["park"] = {"agent/alias.md": "agent/canonical.md", name: "agent/canonical.md"}
            with self.assertRaisesRegex(ValueError, f"^{name}: ", msg=name):
                layout.plan()

    def test_recorded_dangling_link_is_pointed_at_the_legacy_file(self):
        layout, spec = self.layout, self.layout.spec
        files = {"a": "agent/seo/seo-a.md", "b": "agent/seo/seo-b.md", "c": "agent/seo/seo-c.md",
                 "d": "agent/stock.md"}  # d resolves already
        links = {letter: layout.link(f"agent/seo-{letter}.md",
                                     layout.root / file if letter != "d" else layout.legacy / file)
                 for letter, file in files.items()}  # a, b, c keep the dangling text seo/<rel>
        record = {letter: {"file": f"agent/seo/seo-{letter}.md", "link": os.readlink(link)}
                  for letter, link in links.items()}
        for name in ("agent/seo/seo-a.md", "agent/seo/seo-c.md", "agent/stock.md"):
            layout.file(layout.legacy, name, "seo\n")
        spec["repair"] = {"agent/seo-a.md": record["a"]}
        self.assertEqual(layout.plan(), self.generated()
                         | {"agent/seo-a.md": layout.legacy / "agent/seo/seo-a.md"})
        record["c"]["link"] = "seo/elsewhere.md"  # not the text on disk
        for letter in "bcd":  # b: legacy file missing, c: other link text, d: not dangling
            spec["repair"] = {"agent/seo-a.md": record["a"], f"agent/seo-{letter}.md": record[letter]}
            with self.assertRaisesRegex(ValueError, f"^agent/seo-{letter}.md: ", msg=letter):
                layout.plan()

    def test_missing_names_are_added_and_a_connected_one_is_left_alone(self):
        layout, spec = self.layout, self.layout.spec
        for name in ("scripts/new.py", "scripts/connected.py", "scripts/local.py"):
            layout.file(layout.source, name, "print(1)\n")
        layout.link("scripts/connected.py", layout.source / "scripts/connected.py")
        layout.file(layout.root, "scripts/local.py", "print(1)\n")  # same bytes, but local
        spec["add"] = ["scripts/new.py", "scripts/connected.py"]
        self.assertEqual(layout.plan(), self.generated() | {"scripts/new.py": layout.source / "scripts/new.py"})
        for name in ("scripts/local.py", "scripts/vanished.py"):  # a local file; nothing to link to
            spec["add"] = [name]
            with self.assertRaisesRegex(ValueError, f"^{name}: ", msg=name):
                layout.plan()

    def test_snapshots_keep_the_local_bytes_of_legacy_links(self):
        layout, spec = self.layout, self.layout.spec
        layout.paired("plugin/notify.ts", "export const local = 1;\n")
        spec["snapshot"] = {"plugin/notify.ts": "plugin/notify.ts"}
        self.assertEqual(layout.plan(), self.generated() | {"plugin/notify.ts": "export const local = 1;\n"})
        layout.file(layout.root, "command/mine.md", "# mine\n")  # local-only, never a legacy link
        spec["snapshot"]["command/mine.md"] = "command/mine.md"
        with self.assertRaisesRegex(ValueError, "^command/mine.md: "):
            layout.plan()

    def test_unsafe_names_and_unreliable_arguments_are_refused(self):
        layout, spec = self.layout, self.layout.spec
        for name in ("", ".", "..", "/agent/a.md", "agent/../a.md", "agent//a.md", "./agent/a.md", "agent/"):
            spec["add"] = [name]
            with self.assertRaises(ValueError, msg=name):
                layout.plan()
        layout.file(layout.source, "scripts/nowhere/new.py", "print(1)\n")
        spec["add"] = ["scripts/nowhere/new.py"]  # its directory does not exist in root
        with self.assertRaises(FileNotFoundError):
            layout.plan()
        args = (layout.root, layout.source, layout.legacy)
        not_a_directory = layout.file(layout.base, "not-a-directory", "x\n")
        for position in range(3):
            with self.assertRaises(ValueError, msg=str(position)):
                plan(*args[:position], not_a_directory, *args[position + 1:], layout.base / "managed.json")
        with self.assertRaises(FileNotFoundError):
            plan(layout.base / "missing", *args[1:], layout.base / "managed.json")

    def test_plan_reads_the_trees_and_changes_nothing(self):
        layout = self.layout
        layout.paired("agent/a.md", STOCK)
        layout.spec["link"]["agent/a.md"] = "agent/a.md"
        layout.file(layout.source, "scripts/new.py", "print(1)\n")
        (layout.root / "scripts").mkdir()
        layout.spec["add"].append("scripts/new.py")
        trees = (layout.root, layout.source, layout.legacy)
        before = [fingerprint(tree) for tree in trees]
        layout.plan()
        self.assertEqual([fingerprint(tree) for tree in trees], before)


class Packaged(unittest.TestCase):
    @staticmethod
    def privacy_pattern():
        """Manifest must stay free of private paths, the current login and long ids."""
        pattern = r"home/|/mnt|/tmp|dotfiles|[0-9a-f]{32,}"
        login = getpass.getuser()
        if len(login) >= 4 and login.lower() not in TRIVIAL_LOGINS:
            pattern = "|".join((pattern, re.escape(login)))
        return pattern

    def test_manifest_is_narrow_neutral_and_disjoint(self):
        spec = json.loads(MANAGED.read_bytes())
        groups = [set(spec[group]) for group in ("link", "park", "repair", "add", "snapshot")]
        self.assertEqual(len(set.union(*groups)), sum(map(len, groups)))
        self.assertEqual(len(spec["snapshot"]), 3)
        self.assertIn("scripts/zai_quota.py", spec["add"])
        checkout = MANAGED.parent.parent
        for group in ("link", "add", "snapshot"):
            for name in spec[group]:
                self.assertTrue((checkout / name).is_file(), name)
        names = [name for group in groups for name in group]
        names += [spec["rules"], spec["profile"], spec["scout"]["name"], *spec["scout"]["extensions"]]
        names += [rel for group in ("park", "snapshot", "link") for rel in spec[group].values()]
        names += [fix[key] for fix in spec["repair"].values() for key in ("file", "link")]
        for name in names:
            self.assertEqual(name, str(Path(name)), msg=name)
            self.assertFalse(Path(name).is_absolute() or ".." in Path(name).parts, msg=name)
        self.assertNotRegex(MANAGED.read_text(encoding="utf-8"),
                            self.privacy_pattern())


@unittest.skipUnless(os.environ.get("OAC_REHEARSAL"), "OAC_REHEARSAL=<folder with replica.py> required")
class FullCopy(unittest.TestCase):
    """The full private copy of the installation the rehearsal builds; it is built once."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.environ["OAC_REHEARSAL"])
        import replica
        cls.replica, cls.copy = replica, replica.build()
        cls.entries = plan(cls.copy.root, replica.R, replica.D)

    def test_plan_equals_the_rehearsal_name_by_name(self):
        self.assertEqual(sorted(self.entries), sorted(self.copy.names))
        for name, value in self.copy.names.items():
            self.assertIs(type(self.entries[name]), type(value), name)
            self.assertTrue(self.entries[name] == value, name)  # the value itself is never printed

    def test_the_copy_is_untouched(self):
        self.assertEqual(self.replica.fingerprint(self.copy.root), self.copy.live)

    def test_the_transaction_accepts_the_plan_without_writing(self):
        copy, replica = self.copy, self.replica
        before = {name: state(copy.root / name) for name in self.entries}
        scope = Scope(copy.root, (replica.R, replica.D, copy.root / "agent"), dict(self.entries))
        survey(scope, self.entries, before)
        self.assertEqual(replica.fingerprint(copy.root), copy.live)


if __name__ == "__main__":
    unittest.main()
