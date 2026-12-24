import tempfile
import unittest
from pathlib import Path

from global_scout import render


class GlobalScoutTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="oac-scout-")).resolve()
        self.live = self.base / "global/context"
        self.repo = self.base / "repo/.opencode/context"
        for root in (self.live, self.repo):
            root.mkdir(parents=True)

    def test_exact_canonical_roots_and_fallback(self):
        alias = self.base / "checkout"
        alias.symlink_to(self.repo.parent.parent)
        doc = render(self.live, alias / ".opencode/context")
        header, body = doc.split("\n---\n", 1)
        rules = [line.strip() for line in header.splitlines() if not line.strip().startswith("#")]
        actions = [line for line in rules if line.startswith("- action:")]
        self.assertEqual(actions, ['- action: "*"', '- action: read'] +
                         ['- action: external_directory', '- action: read'] * 2)
        for root in (self.live, self.repo):
            self.assertEqual(rules.count(f'resource: "{root}/**"'), 2)
        self.assertIn(str(self.live / "core/config/paths.json"), body)
        self.assertNotIn("{{OAC_CONTEXT_ROOT}}", doc)

    def test_reject_unsafe_roots(self):
        for name in ("other", "wild*/context", "bad\nline/context", "bad?/context"):
            path = self.base / name
            path.mkdir(parents=True)
            with self.assertRaises(ValueError):
                render(path, self.repo)

    def test_no_duplicate_grants(self):
        doc = render(self.repo, self.repo)
        self.assertEqual(doc.count(f'resource: "{self.repo}/**"'), 2)

    def test_explicit_extension_is_one_file_not_a_directory(self):
        extra = self.base / "local/context/core/standards/ruby.md"
        extra.parent.mkdir(parents=True)
        extra.write_text("local")
        installed = self.live / "core/standards/ruby.md"
        installed.parent.mkdir(parents=True)
        installed.symlink_to(extra)
        doc = render(self.live, self.repo, extensions=[installed])
        self.assertEqual(doc.count(f'resource: "{extra}"'), 2)
        self.assertNotIn(f"{extra.parent}/**", doc)
        with self.assertRaises(ValueError):
            render(self.live, self.repo, extensions=[extra])
        with self.assertRaises(ValueError):
            render(self.live, self.repo, extensions=[installed.parent])
