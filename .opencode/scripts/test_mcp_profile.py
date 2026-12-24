"""Tests for mcp_profile: pure profiling of V2 MCP declarations, no I/O.

Every fixture is synthetic (absent commands, .invalid URLs); no real
configuration values, no network, no MCP execution.
"""
import copy
import unittest

from mcp_profile import McpProfileError, disable_all_except

LOCAL_CMD = ["/absent/s05-never-execute", "--flag"]
REMOTE_URL = "https://mcp.synthetic.invalid/endpoint"


def local_decl(enabled=None):
    """Build a synthetic V2 local declaration."""
    decl = {"type": "local", "command": list(LOCAL_CMD)}
    if enabled is not None:
        decl["enabled"] = enabled
    return decl


def remote_decl():
    """Build a synthetic V2 remote declaration."""
    return {"type": "remote", "url": REMOTE_URL, "headers": {"x-h": "1"}}


def v2_config(**servers):
    """Build a minimal config carrying only mcp.servers declarations."""
    return {"$schema": "synthetic", "mcp": {"servers": dict(servers)}}


def mixed_config():
    """Flat legacy declarations (typed, with enabled) next to servers, names apart."""
    return {
        "$schema": "synthetic",
        "mcp": {
            "legacy-on": {"type": "local", "command": ["legacy-on-cmd"], "env": {"K": "V"}, "enabled": True},
            "legacy-off": {"type": "remote", "url": "https://legacy.invalid/mcp", "enabled": False},
            "servers": {
                "new-local": local_decl(),
                "new-remote": remote_decl(),
            },
        },
    }


def error_of(fn, *args, **kwargs):
    """Run fn expecting McpProfileError; return the message for leak checks."""
    try:
        fn(*args, **kwargs)
    except McpProfileError as exc:
        return str(exc)
    raise AssertionError("McpProfileError not raised")


class TestDefaults(unittest.TestCase):
    def test_default_disables_every_server(self):
        out = disable_all_except(v2_config(a=local_decl(), b=remote_decl()))
        flags = {n: d["disabled"] for n, d in out["mcp"]["servers"].items()}
        self.assertEqual(flags, {"a": True, "b": True})

    def test_other_fields_preserved(self):
        out = disable_all_except(v2_config(a=local_decl(), b=remote_decl()))
        a, b = out["mcp"]["servers"]["a"], out["mcp"]["servers"]["b"]
        self.assertEqual(a["command"], LOCAL_CMD)
        self.assertEqual(a["type"], "local")
        self.assertEqual(b["url"], REMOTE_URL)
        self.assertEqual(b["headers"], {"x-h": "1"})
        self.assertNotIn("update", out)
        self.assertNotIn("enabled", a)
        self.assertNotIn("enabled", b)

    def test_config_without_mcp_is_copied_unchanged(self):
        src = {"agents": {"a1": {"model": "m"}}, "schema": "s"}
        out = disable_all_except(src)
        self.assertEqual(out, src)
        self.assertIsNot(out, src)
        out["agents"]["a1"]["model"] = "changed"
        self.assertEqual(src["agents"]["a1"]["model"], "m")


class TestAllowlist(unittest.TestCase):
    def test_exact_names_enabled_others_disabled(self):
        src = v2_config(a=local_decl(), b=remote_decl(), c=local_decl())
        out = disable_all_except(src, ["b"])
        flags = {n: d["disabled"] for n, d in out["mcp"]["servers"].items()}
        self.assertEqual(flags, {"a": True, "b": False, "c": True})

    def test_rerun_default_then_return(self):
        src = v2_config(a=local_decl(enabled=True), b=remote_decl())
        step1 = disable_all_except(src)
        self.assertTrue(all(d["disabled"] for d in step1["mcp"]["servers"].values()))
        step2 = disable_all_except(step1)
        self.assertEqual(step2["mcp"]["servers"], step1["mcp"]["servers"])
        step3 = disable_all_except(step2, ["a"])
        self.assertFalse(step3["mcp"]["servers"]["a"]["disabled"])
        self.assertTrue(step3["mcp"]["servers"]["b"]["disabled"])
        self.assertTrue(step3["mcp"]["servers"]["a"]["enabled"])

    def test_inverse_sync_only_where_legacy_enabled_exists(self):
        src = v2_config(on=local_decl(enabled=False), off=local_decl(enabled=True), bare=local_decl())
        out = disable_all_except(src, ["off"])
        s = out["mcp"]["servers"]
        self.assertTrue(s["on"]["disabled"])
        self.assertFalse(s["off"]["disabled"])
        # enabled is kept only where it existed and is the inverse of disabled.
        self.assertEqual(s["on"]["enabled"], False)
        self.assertEqual(s["off"]["enabled"], True)
        self.assertNotIn("enabled", s["bare"])


class TestLegacyMixed(unittest.TestCase):
    def test_only_flat_declarations_survive_disable_enable_and_reset(self):
        src = mixed_config()
        del src["mcp"]["servers"]
        snapshot = copy.deepcopy(src)
        off = disable_all_except(src)
        self.assertEqual(set(off["mcp"].get("servers", {})), set(src["mcp"]))
        for name, old in src["mcp"].items():
            expected = {k: v for k, v in old.items() if k != "enabled"}
            self.assertEqual(off["mcp"]["servers"][name], dict(expected, disabled=True))
        on = disable_all_except(off, ["legacy-off"])
        self.assertFalse(on["mcp"]["servers"]["legacy-off"]["disabled"])
        self.assertTrue(on["mcp"]["servers"]["legacy-on"]["disabled"])
        self.assertEqual(disable_all_except(on), off)
        self.assertEqual(src, snapshot)

    def test_flat_normalized_into_servers(self):
        src = mixed_config()
        snapshot = copy.deepcopy(src)
        out = disable_all_except(src, ["legacy-on"])
        self.assertEqual(src, snapshot)
        mcp = out["mcp"]
        self.assertNotIn("legacy-on", mcp)
        self.assertNotIn("legacy-off", mcp)
        self.assertEqual(set(mcp["servers"]), {"legacy-on", "legacy-off", "new-local", "new-remote"})
        s = mcp["servers"]
        self.assertEqual(s["legacy-on"]["command"], ["legacy-on-cmd"])
        self.assertEqual(s["legacy-on"]["env"], {"K": "V"})
        self.assertEqual(s["legacy-on"]["type"], "local")
        self.assertFalse(s["legacy-on"]["disabled"])
        self.assertNotIn("enabled", s["legacy-on"])
        self.assertTrue(s["legacy-off"]["disabled"])
        self.assertNotIn("enabled", s["legacy-off"])
        self.assertEqual(s["legacy-off"]["url"], "https://legacy.invalid/mcp")

    def test_mixed_rerun_default(self):
        once = disable_all_except(mixed_config(), ["legacy-on"])
        twice = disable_all_except(once)
        self.assertEqual(set(twice["mcp"]["servers"]), set(once["mcp"]["servers"]))
        self.assertTrue(all(d["disabled"] for d in twice["mcp"]["servers"].values()))
        for decl in twice["mcp"]["servers"].values():
            self.assertNotIn("enabled", decl)


class TestImmutability(unittest.TestCase):
    def test_input_untouched_and_deeply_independent(self):
        src = v2_config(a=local_decl(), b=remote_decl())
        src["mcp"]["servers"]["a"]["env"] = {"TOKEN": "v"}
        snapshot = copy.deepcopy(src)
        out = disable_all_except(src, ["a"])
        self.assertEqual(src, snapshot)
        out["mcp"]["servers"]["a"]["env"]["TOKEN"] = "mutated"
        out["mcp"]["servers"]["b"]["headers"]["x-h"] = "mutated"
        out["mcp"]["servers"].pop("a")
        self.assertEqual(src, snapshot)


class TestTypes(unittest.TestCase):
    def test_missing_or_unknown_type_rejected(self):
        error_of(disable_all_except, {"mcp": {"servers": {"a": {"command": ["x"]}}}})
        msg = error_of(disable_all_except, {"mcp": {"servers": {"a": {"type": "weird", "command": ["x"]}}}})
        self.assertNotIn("weird", msg)

    def test_local_with_url_rejected(self):
        src = {"mcp": {"servers": {"a": {"type": "local", "command": ["x"], "url": "https://mixed.invalid/m"}}}}
        error_of(disable_all_except, src)

    def test_remote_with_command_rejected(self):
        src = {"mcp": {"servers": {"a": {"type": "remote", "url": "https://mixed.invalid/m", "command": ["x"]}}}}
        error_of(disable_all_except, src)

    def test_local_command_must_be_non_empty_string_list(self):
        for command in ([], "cmd", [1], None):
            with self.subTest(command=type(command).__name__):
                src = {"mcp": {"servers": {"a": {"type": "local", "command": command}}}}
                error_of(disable_all_except, src)

    def test_remote_url_must_be_non_empty_string(self):
        for url in ("", 5, None):
            with self.subTest(url=type(url).__name__):
                src = {"mcp": {"servers": {"a": {"type": "remote", "url": url}}}}
                error_of(disable_all_except, src)


class TestRejections(unittest.TestCase):
    def test_unknown_allowlist_names(self):
        msg = error_of(disable_all_except, v2_config(a=local_decl()), ["ghost"])
        self.assertNotIn("ghost", msg)
        error_of(disable_all_except, {"agents": {}}, ["ghost"])

    def test_allowlist_must_be_collection_of_names(self):
        src = v2_config(a=local_decl())
        error_of(disable_all_except, src, "a")
        error_of(disable_all_except, src, 7)
        error_of(disable_all_except, src, ["a", 1])

    def test_string_instead_of_collection(self):
        error_of(disable_all_except, "not-a-config")
        error_of(disable_all_except, {"mcp": "flat"})
        error_of(disable_all_except, {"mcp": {"servers": "oops"}})

    def test_entries_must_be_mappings(self):
        error_of(disable_all_except, {"mcp": {"flat-a": "cmd"}})
        error_of(disable_all_except, {"mcp": {"servers": {"a": []}}})

    def test_name_collision_between_forms(self):
        src = {"mcp": {"dup": {"type": "local", "command": ["x"]}, "servers": {"dup": local_decl()}}}
        msg = error_of(disable_all_except, src)
        self.assertNotIn("dup", msg)

    def test_incomplete_declarations(self):
        error_of(disable_all_except, {"mcp": {"servers": {"a": {}}}})
        error_of(disable_all_except, {"mcp": {"servers": {"a": {"command": []}}}})
        error_of(disable_all_except, {"mcp": {"servers": {"a": {"url": ""}}}})
        error_of(disable_all_except, {"mcp": {"flat-a": {"enabled": True}}})

    def test_flat_with_disabled_flag_is_ambiguous(self):
        src = {"mcp": {"flat-a": {"type": "local", "command": ["x"], "disabled": False}}}
        error_of(disable_all_except, src)

    def test_errors_do_not_leak_values(self):
        secret_cmd = ["/home/me/secret-tool", "--key", "hunter2"]
        src = {"mcp": {"servers": {"svc": {"type": "local", "command": secret_cmd, "env": {"T": "hunter2"}}}}}
        cases = (
            lambda: disable_all_except(src, ["ghost"]),
            lambda: disable_all_except({"mcp": {"servers": {"svc": {"type": "local", "command": []}}}}),
            lambda: disable_all_except({"mcp": {"servers": {"svc": {"type": "weird", "command": secret_cmd}}}}),
            lambda: disable_all_except(
                {"mcp": {"servers": {"svc": {"type": "local", "command": secret_cmd, "url": "https://leak.invalid/x"}}}}
            ),
            lambda: disable_all_except(
                {"mcp": {"dup": {"type": "local", "command": secret_cmd}, "servers": {"dup": local_decl()}}}
            ),
            lambda: disable_all_except({"mcp": {"servers": "oops"}}),
            lambda: disable_all_except(src, "svc"),
        )
        for case in cases:
            with self.subTest(case=case):
                text = error_of(case)
                for value in ("hunter2", "svc", "ghost", "secret-tool", "weird", "leak.invalid"):
                    self.assertNotIn(value, text)


if __name__ == "__main__":
    unittest.main()
