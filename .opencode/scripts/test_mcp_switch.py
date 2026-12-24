import json
import tempfile
import unittest
from pathlib import Path

from mcp_switch import replace_checked, switch


class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="oac-mcp-"))
        self.path = self.root / "opencode.json"
        self.config = {"other": {"keep": True}, "mcp": {"servers": {
            "a": {"type": "local", "command": ["absent"], "disabled": True},
            "b": {"type": "remote", "url": "https://example.invalid", "disabled": True},
        }}}
        self.path.write_text(json.dumps(self.config))

    def test_preview_apply_reset(self):
        before = self.path.read_bytes()
        self.assertEqual(switch(self.path, ["a"]), ["a"])
        self.assertEqual(self.path.read_bytes(), before)
        switch(self.path, ["a"], apply=True)
        expected = json.loads(before)
        expected["mcp"]["servers"]["a"]["disabled"] = False
        self.assertEqual(json.loads(self.path.read_bytes()), expected)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        switch(self.path, [], apply=True)
        self.assertEqual(json.loads(self.path.read_bytes()), self.config)
        inode = self.path.stat().st_ino
        switch(self.path, [], apply=True)
        self.assertEqual(self.path.stat().st_ino, inode)

    def test_refuse_unknown_duplicate_and_legacy(self):
        for content in [self.path.read_text(), '{"mcp": {}, "mcp": {}}',
                        '{"mcp":{"x":{"type":"local","command":["x"]}}}']:
            self.path.write_text(content)
            with self.assertRaises(ValueError):
                switch(self.path, ["x"] if "servers" in content else [], apply=True)
            self.assertEqual(self.path.read_text(), content)

    def test_refuse_link(self):
        link = self.root / "alias"
        link.symlink_to(self.path)
        with self.assertRaises((ValueError, OSError)):
            switch(link, ["b"], apply=True)
        self.assertEqual(json.loads(self.path.read_bytes()), self.config)

    def test_refuse_concurrent_edit(self):
        info, raw = self.path.stat(), self.path.read_bytes()
        self.path.write_text('{"edited":true}')
        with self.assertRaises(ValueError):
            replace_checked(self.path, info, raw, self.config)
        self.assertEqual(self.path.read_text(), '{"edited":true}')

    def test_do_not_disable_another_tasks_server(self):
        switch(self.path, ["a"], apply=True)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            switch(self.path, ["b"], apply=True)
        self.assertEqual(self.path.read_bytes(), before)
