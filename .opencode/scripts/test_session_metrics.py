"""Synthetic V2 payloads; no tests contact the local service."""
import io
import json
import os
import subprocess
import unittest
from unittest import mock

import session_budget
import session_metrics as adapter

NOW = 1_704_067_200_000
FRM = NOW - 300_000
SID = "ses_private_test"
PROVIDER = "arbitrary/acme"
OTHER = "experimental:unrelated"
MODEL = "model-a"
ROLES = session_budget.ROLES


def row_payload(read=100, write=0, **counters):
    """Build one anonymised session row in the confirmed V2 shape."""
    tokens = {"input": 1000, "output": 100, "reasoning": 50, "cache": {"read": read, "write": write}}
    tokens.update(counters)
    return {"id": SID, "tokens": tokens, "title": "private conversation",
            "model": {"providerID": PROVIDER, "id": MODEL}}


def usage_payload(measured=40_000, limit=150_000, steps=10):
    """Build one anonymised context-usage document."""
    return {
        "throughSeq": 45,
        "compacted": False,
        "window": {"measured": measured, "limit": limit, "compactionTrigger": 127_500},
        "steps": [{"seq": index} for index in range(steps)],
    }


def model_entry(pid, read, write, steps=2, variant=None, model_id=MODEL):
    """Build one anonymised stats model entry."""
    model = {"id": model_id, "providerID": pid}
    if variant is not None:
        model["variant"] = variant
    return {
        "model": model,
        "steps": steps,
        "tokens": {"input": 5, "output": 1, "reasoning": 0, "cache": {"read": read, "write": write}},
        "cost": 0.1,
    }


def stats_payload(models, tokens=None, steps=None, start=FRM):
    """Build one anonymised stats document for an exact planned window."""
    if tokens is None:
        fields = ("input", "output", "reasoning")
        tokens = {name: sum(entry["tokens"][name] for entry in models) for name in fields}
        tokens["cache"] = {
            "read": sum(entry["tokens"]["cache"]["read"] for entry in models),
            "write": sum(entry["tokens"]["cache"]["write"] for entry in models),
        }
    return {
        "range": {"from": start, "to": NOW},
        "sessions": 1,
        "steps": sum(entry["steps"] for entry in models) if steps is None else steps,
        "tokens": tokens,
        "models": models,
    }


def paths(row=..., usage=..., stats=...):
    """Build the fake endpoint map for one session."""
    return {
        f"/api/session/{SID}": row if row is not ... else row_payload(),
        adapter.USAGE_PATH.format(id=SID): usage if usage is not ... else usage_payload(),
        adapter.STATS_PATH.format(frm=FRM, to=NOW): stats if stats is not ... else stats_payload(
            [model_entry(PROVIDER, 20, 0)]),
    }


def rule(rule_id="private rule name", metric="cache.read+write", models="*", window=None):
    return {"id": rule_id, "metric": metric, "models": models,
            "window": window or {"kind": "rolling", "seconds": 300},
            "warn": 60, "limit": 100, "reserve": 20}


def profile(*rules, provider=PROVIDER):
    return {"schema_version": 1, "profile_version": 3, "providerID": provider,
            "source": "private profile source", "checked_on": "2023-12-31",
            "status": "active", "owner_confirmed": True, "rules": list(rules or (rule(),))}


def collect(role="worker", row=..., usage=..., stats=..., api=None, **options):
    """Run collect against synthetic payloads."""
    options.setdefault("profile", profile())
    return adapter.collect(role, SID, api or paths(row=row, usage=usage, stats=stats).__getitem__,
                           now_ms=NOW, **options)


def collect_report(**kwargs):
    """Collect and attach the exit code the CLI would return for it."""
    report = collect(**kwargs)
    return report, session_budget.EXIT_CODES[report["decision"]]


class IdAndRoleValidation(unittest.TestCase):
    """The operator input is validated before any call is made."""

    def test_rejects_missing_and_malformed_ids(self):
        for value in (None, "", "ses test", "x" * 201, 123, "ses/test"):
            with self.assertRaises(ValueError):
                adapter.validate_id(value)

    def test_accepts_a_well_shaped_id(self):
        self.assertEqual(adapter.validate_id("ses_abc-123:4.5"), "ses_abc-123:4.5")

    def test_rejects_unknown_roles(self):
        for role in (None, "", "boss", "worker "):
            with self.assertRaises(ValueError):
                adapter.validate_role(role)

    def test_accepts_every_standing_role(self):
        for role in ROLES:
            self.assertEqual(adapter.validate_role(role), role)

    def test_rejects_bad_timeouts(self):
        for value in ("0", "-1", "121", "abc"):
            with self.assertRaises(ValueError):
                adapter.parse_args(["--role", "worker", "--timeout", value])

    def test_rejects_unknown_arguments(self):
        with self.assertRaises(ValueError):
            adapter.parse_args(["--role", "worker", "extra"])


class ProfileAssessment(unittest.TestCase):
    def test_context_steps_and_lifetime_are_separate(self):
        report, code = collect_report(row=row_payload(read=50_000_000))
        context = report["session"]["context"]["sessions"]["own"]
        steps = report["session"]["steps"]["sessions"]["own"]
        self.assertEqual(context["used"], 40_000)
        self.assertEqual(steps["steps"], 10)
        self.assertEqual(steps["role"], "worker")
        self.assertEqual(report["session"]["tokens"]["cache_read"], 50_000_000)
        self.assertNotIn("status", report["session"]["tokens"])
        self.assertEqual(code, 0)

    def test_group_variants_and_independent_provider_profiles(self):
        models = [
            model_entry(PROVIDER, 20, 1),
            model_entry(PROVIDER, 19, 0, variant="high"),
            model_entry(PROVIDER, 20, 1, model_id="model-b"),
            model_entry(PROVIDER, 900, 0, model_id="outside-group"),
            model_entry(OTHER, 80, 0),
        ]
        stats = stats_payload(models)
        report, code = collect_report(stats=stats, profile=profile(rule(models=[MODEL, "model-b"])))
        self.assertEqual((code, report["quota"]["status"], report["quota"]["rules"][0]["used"]),
                         (0, "warn", 61))
        report, code = collect_report(stats=stats, profile=profile(provider=OTHER),
                                      provider=OTHER, model=MODEL)
        self.assertEqual((code, report["quota"]["rules"][0]["reason"]), (1, "review_reserve"))

    def test_protective_and_hard_thresholds_depend_on_purpose(self):
        for read, purpose, status, code in ((80, "work", "blocked", 1),
                                            (80, "final_review", "warn", 0),
                                            (100, "final_review", "blocked", 1)):
            with self.subTest(read=read, purpose=purpose):
                stats = stats_payload([model_entry(PROVIDER, read, 0)])
                report, exit_code = collect_report(stats=stats, purpose=purpose)
                self.assertEqual((report["quota"]["status"], exit_code), (status, code))

    def test_fetches_each_exact_window_once_with_one_clock_read(self):
        rules = (rule(), rule("input", "input"),
                 rule("output", "output", window={"kind": "day", "timezone": "Europe/Paris"}))
        start = NOW - 3_600_000
        mapping = {**paths(), adapter.STATS_PATH.format(frm=start, to=NOW):
                   stats_payload([model_entry(PROVIDER, 1, 0)], start=start)}
        api = mock.Mock(side_effect=mapping.__getitem__)
        with mock.patch.object(adapter.time, "time", return_value=NOW / 1000) as clock:
            report = adapter.collect("worker", SID, api, profile=profile(*rules))
        self.assertEqual(report["quota"]["status"], "ok")
        self.assertEqual(api.call_args_list, [mock.call(path) for path in mapping])
        clock.assert_called_once_with()

    def test_no_profile_gives_four_options_and_does_not_query_stats(self):
        api = mock.Mock(side_effect=paths().__getitem__)
        report, code = collect_report(profile=None, api=api)
        self.assertEqual((code, len(report["quota"]["next_steps"]), api.call_count), (3, 4, 2))

    def test_non_token_metrics_remain_unknown_and_do_not_query_stats(self):
        api = mock.Mock(side_effect=paths().__getitem__)
        report, code = collect_report(profile=profile(rule(metric="requests")), api=api)
        self.assertEqual((code, report["quota"]["status"], api.call_count), (3, "unknown", 2))

    def test_known_block_overrides_unknown_rule(self):
        report, code = collect_report(stats=stats_payload([model_entry(PROVIDER, 90, 0)]),
                                      profile=profile(rule(), rule("requests", "requests")))
        self.assertEqual((code, report["quota"]["status"]), (1, "blocked"))


class IncompleteData(unittest.TestCase):
    def test_unavailable_stats_never_allows_healthy_session(self):
        def api(path):
            if path.startswith("/api/experimental/session/stats"):
                raise adapter.ApiError(f"private stderr, {SID}")
            return paths()[path]
        report, code = collect_report(api=api, usage=...)
        self.assertEqual((report["session"]["steps"]["status"], code), ("ok", 3))
        self.assertNotIn("private stderr", json.dumps(report))

    def test_missing_target_provider_never_allows_healthy_session(self):
        report, code = collect_report(stats=stats_payload([model_entry(OTHER, 20, 0)]))
        self.assertEqual((report["session"]["context"]["status"], report["quota"]["status"], code),
                         ("ok", "unknown", 3))

    def test_invalid_or_unproven_stats_cannot_allow(self):
        entry = model_entry(PROVIDER, 10, 0)
        other_model = model_entry(PROVIDER, 10, 0, model_id="")
        wrong_totals = {"cache": {"read": 11, "write": 0}}
        missing_counter = {"model": entry["model"], "steps": 2, "tokens": {"cache": {"read": 10}}}
        cases = (None, {}, stats_payload([entry], start=FRM + 1),
                 stats_payload([entry], tokens=wrong_totals), stats_payload([entry], steps=5),
                 stats_payload([entry, entry]), stats_payload([entry, other_model]),
                 stats_payload([missing_counter], tokens={"cache": {"read": 10, "write": 0}}))
        for stats in cases:
            with self.subTest(stats=stats):
                report, code = collect_report(stats=stats)
                self.assertEqual((code, report["quota"]["rules"][0]["used"]), (3, None))

    def test_missing_group_member_is_not_treated_as_zero(self):
        _, code = collect_report(profile=profile(rule(models=[MODEL, "model-b"])))
        self.assertEqual(code, 3)

    def test_missing_own_target_does_not_fall_back_to_profile_identity(self):
        _, code = collect_report(row={})
        self.assertEqual(code, 3)

    def test_profile_for_another_provider_cannot_supply_a_verdict(self):
        api = mock.Mock(side_effect=paths().__getitem__)
        report, code = collect_report(profile=profile(provider=OTHER), api=api)
        self.assertEqual((code, len(report["quota"]["next_steps"]), api.call_count), (3, 4, 2))

    def test_cache_fields_are_reconciled_separately_and_reasoning_is_not_required(self):
        entry = model_entry(PROVIDER, 20, 1)
        stats = stats_payload([entry])
        del stats["tokens"]["reasoning"]
        report, code = collect_report(stats=stats)
        self.assertEqual((code, report["quota"]["rules"][0]["used"]), (0, 21))
        stats["tokens"]["cache"] = {"read": 19, "write": 2}
        report, code = collect_report(stats=stats)
        self.assertEqual((code, report["quota"]["rules"][0]["used"]), (3, None))

    def test_known_operational_overrides_unknown_quota(self):
        report, code = collect_report(stats=None, usage=usage_payload(steps=72))
        self.assertEqual((code, report["quota"]["status"]), (1, "unknown"))


class CommandLine(unittest.TestCase):
    """The CLI validates its input before calling anything."""

    def run_main(self, argv, env):
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("sys.stdout", new_callable=io.StringIO) as stdout, \
                mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
            code = adapter.main(argv)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_bad_role_is_exit_two_without_calls(self):
        code, _, err = self.run_main(["--role", "boss"], {"OPENCODE_SESSION_ID": SID})
        self.assertEqual(code, session_budget.EXIT_INVALID)
        payload = json.loads(err)
        self.assertEqual(payload["tool"], adapter.TOOL)
        self.assertIn("role", payload["error"])

    def test_missing_session_id_is_exit_two(self):
        code, _, err = self.run_main(["--role", "worker"], {})
        self.assertEqual(code, session_budget.EXIT_INVALID)
        self.assertIn("OPENCODE_SESSION_ID", json.loads(err)["error"])

    def test_malformed_session_id_is_exit_two(self):
        code, _, _ = self.run_main(["--role", "worker"], {"OPENCODE_SESSION_ID": "bad id"})
        self.assertEqual(code, session_budget.EXIT_INVALID)

    def test_cli_passes_only_explicit_profile_path_and_never_echoes_private_data(self):
        path = "/explicit/private-profile.json"
        api = paths(stats=stats_payload([model_entry(OTHER, 80, 0)]))
        with mock.patch("builtins.open", mock.mock_open(read_data=json.dumps(profile(provider=OTHER)))) as load, \
                mock.patch.object(adapter, "api_get", side_effect=lambda endpoint, _: api[endpoint]), \
                mock.patch.object(adapter.time, "time", return_value=NOW / 1000):
            code, out, err = self.run_main(
                ["--role", "worker", "--provider", OTHER, "--model", MODEL, "--profile", path],
                {"OPENCODE_SESSION_ID": SID})
        load.assert_called_once_with(path, encoding="utf-8")
        self.assertEqual((code, err), (1, ""))
        for secret in (path, SID, "private rule name", "private profile source", "private conversation"):
            self.assertNotIn(secret, out)

    def test_unreadable_profile_is_unknown_without_echoing_path_or_error(self):
        path = "/explicit/private-profile.json"
        with mock.patch("builtins.open", side_effect=OSError("private diagnostic")), \
                mock.patch.object(adapter, "api_get", side_effect=lambda endpoint, _: paths()[endpoint]):
            code, out, err = self.run_main(["--role", "worker", "--profile", path],
                                           {"OPENCODE_SESSION_ID": SID})
        self.assertEqual((code, err), (3, ""))
        self.assertNotIn("private", out)

    def test_target_requires_both_options(self):
        with mock.patch.object(adapter, "api_get") as api:
            code, _, err = self.run_main(["--role", "worker", "--provider", OTHER],
                                         {"OPENCODE_SESSION_ID": SID})
        api.assert_not_called()
        self.assertEqual(code, 2)
        self.assertNotIn(OTHER, err)


class ApiGet(unittest.TestCase):
    """The API reader fails closed on every kind of failure."""

    def test_timeout_raises_the_fixed_phrase(self):
        def boom(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd="opencode", timeout=1)
        with mock.patch.object(adapter.subprocess, "run", boom):
            with self.assertRaises(adapter.ApiError) as caught:
                adapter.api_get("/api/session")
        self.assertEqual(str(caught.exception), adapter.API_TIMEOUT)

    def test_nonzero_exit_raises_the_fixed_phrase(self):
        fake = subprocess.CompletedProcess(args=[], returncode=1, stdout=b"", stderr=b"secret detail")
        with mock.patch.object(adapter.subprocess, "run", lambda *a, **k: fake):
            with self.assertRaises(adapter.ApiError) as caught:
                adapter.api_get("/api/session")
        self.assertEqual(str(caught.exception), adapter.API_FAILED)

    def test_malformed_json_raises_the_fixed_phrase(self):
        fake = subprocess.CompletedProcess(args=[], returncode=0, stdout=b"not json", stderr=b"")
        with mock.patch.object(adapter.subprocess, "run", lambda *a, **k: fake):
            with self.assertRaises(adapter.ApiError) as caught:
                adapter.api_get("/api/session")
        self.assertEqual(str(caught.exception), adapter.API_MALFORMED)

    def test_unwraps_the_data_envelope(self):
        fake = subprocess.CompletedProcess(args=[], returncode=0, stdout=b'{"data":{"a":1}}', stderr=b"")
        with mock.patch.object(adapter.subprocess, "run", lambda *a, **k: fake):
            self.assertEqual(adapter.api_get("/api/session"), {"a": 1})


if __name__ == "__main__":
    unittest.main()
