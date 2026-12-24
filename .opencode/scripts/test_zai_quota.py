import contextlib
import io
import json
import os
import unittest
from unittest.mock import Mock, patch

import session_metrics
import zai_quota as zai

NOW = 1800000000000


def window(unit=3, number=5, **changes):
    return {"type": "TOKENS_LIMIT", "unit": unit, "number": number,
            "percentage": 10, "nextResetTime": NOW + 10000, **changes}


def payload(*windows):
    return {"success": True, "code": 200, "data": {"limits": windows and list(windows) or []}}


class QuotaTests(unittest.TestCase):
    def test_partial_realistic_response(self):
        mcp = window(5, 1, type="TIME_LIMIT", usage=1000, remaining=809, percentage=19)
        q = zai.parse(payload(mcp, window()), NOW)
        self.assertEqual(q["status"], "unknown")
        self.assertIsNone(q["windows"]["weekly"])
        self.assertEqual(q["windows"]["5h"]["used_percent"], 10)
        self.assertEqual(q["windows"]["mcp"]["remaining"], 809)
        text = zai.display(q)
        self.assertIn("использовано 10%, осталось 90%", text)
        self.assertIn("Неделя: неизвестно", text)
        self.assertIn("809 из 1000", text)
        self.assertNotIn("осталось 100%", zai.display(zai.parse(None, NOW)))

    def test_exhaustion_and_missing_evidence(self):
        week = window(6, 1)
        self.assertEqual(zai.parse(payload(window(), week), NOW)["status"], "ok")
        for item in (window(percentage=100), window(6, 1, percentage=100)):
            self.assertEqual(zai.parse(payload(item), NOW)["status"], "blocked")
        for item in (window(percentage=True), window(percentage=-1), window(percentage=101),
                     window(nextResetTime=NOW), window(nextResetTime=NOW+18000001),
                     window(unit=True), window(percentage="0")):
            self.assertEqual(zai.parse(payload(item, week), NOW)["status"], "unknown")
        for data in (None, {}, payload(week, week, window()), payload(window(), week, None),
                     dict(payload(window(), week), success=False)):
            self.assertEqual(zai.parse(data, NOW)["status"], "unknown")

    @patch("zai_quota.http.client.HTTPSConnection")
    def test_transport(self, connection):
        client = connection.return_value
        response = client.getresponse.return_value
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(zai.fetch(5)["status"], "unknown")
            connection.assert_not_called()
        with patch.dict("os.environ", {"ZAI_API_KEY": "private-example"}, clear=True):
            response.status = 302
            self.assertEqual(zai.fetch(5)["status"], "unknown")
            response.read.assert_not_called()
            client.request.assert_called_once()
            self.assertEqual(connection.call_args.args, ("api.z.ai",))
            self.assertEqual(client.request.call_args.args, ("GET", "/api/monitor/usage/quota/limit"))
            response.status = 200
            for body in (b"private-example", b"x"*131073, json.dumps(payload(window())).encode()):
                response.read.return_value = body
                self.assertNotIn("private-example", json.dumps(zai.fetch(5)))
            client.request.side_effect = TimeoutError("private-example")
            self.assertEqual(zai.fetch(5)["status"], "unknown")
            self.assertEqual(client.close.call_count, 5)

    def test_no_implicit_provider_request(self):
        for args in ([], ["--provider", "other", "--model", "any"]):
            self.assertIsNone(session_metrics.parse_args(args)["source"])
            with self.assertRaises(ValueError):
                session_metrics.parse_args(args + ["--source", "zai"])

    def test_parse_args_accepts_zai_5h_only_for_the_coding_plan(self):
        target = ["--provider", "zai-coding-plan", "--model", "glm-5.4"]
        self.assertIsNone(session_metrics.parse_args(target)["source"])
        self.assertEqual(session_metrics.parse_args(target + ["--source", "zai"])["source"], "zai")
        self.assertEqual(session_metrics.parse_args(target + ["--source", "zai-5h"])["source"], "zai-5h")
        for wrong in (["--provider", "other", "--model", "any", "--source", "zai-5h"],
                      ["--provider", "zai-coding-plan", "--source", "zai-5h"],
                      ["--role", "worker", "--source", "zai-5h"]):
            with self.assertRaises(ValueError):
                session_metrics.parse_args(wrong)

    def test_zai_5h_tolerates_only_absent_weekly(self):
        five = window()
        ok = zai.parse(payload(five), NOW, weekly_optional=True)
        self.assertEqual(ok["status"], "ok")
        self.assertIsNone(ok["windows"]["weekly"])
        self.assertEqual(zai.parse(payload(five), NOW)["status"], "unknown")
        for damaged in (payload(window(percentage=True), five), payload(window(unit=True), five),
                        payload(window(6, 1, percentage=True), five), payload(five, None),
                        payload(), payload(five, {})):
            self.assertEqual(zai.parse(damaged, NOW, weekly_optional=True)["status"], "unknown")
        duplicate = payload(window(6, 1), window(6, 1), five)
        self.assertEqual(zai.parse(duplicate, NOW, weekly_optional=True)["status"], "unknown")
        for exhausted in (payload(window(percentage=100)), payload(window(percentage=100), window(6, 1))):
            self.assertEqual(zai.parse(exhausted, NOW, weekly_optional=True)["status"], "blocked")
        complete = zai.parse(payload(five, window(6, 1)), NOW, weekly_optional=True)
        self.assertEqual(complete["status"], "ok")
        self.assertEqual(complete["windows"]["weekly"]["used_percent"], 10)

    def test_preflight_merges_local_and_remote(self):
        for local, remote, expected in (("blocked", "ok", "blocked"),
                                        ("unknown", "blocked", "blocked"),
                                        ("ok", "unknown", "unknown"),
                                        ("warn", "ok", "warn")):
            q = session_metrics.combine_quota({"status": local}, {"status": remote})
            self.assertEqual(q["status"], expected)


class CommandLineOptIn(unittest.TestCase):
    """The CLI merges remote opt-in evidence; local failures are never bypassed."""

    SID = "ses_optin0000000000000000"
    ARGS = ["--role", "worker", "--provider", "zai-coding-plan", "--model", "glm-5.4"]

    def endpoints(self):
        return {f"/api/session/{self.SID}":
                    {"id": self.SID, "title": "private conversation",
                     "tokens": {"input": 1000, "output": 100, "reasoning": 50,
                                "cache": {"read": 100, "write": 0}},
                     "model": {"providerID": "zai-coding-plan", "id": "glm-5.4"}},
                session_metrics.USAGE_PATH.format(id=self.SID):
                    {"window": {"measured": 40000, "limit": 150000},
                     "steps": [{"seq": step} for step in range(10)]}}

    def run_main(self, argv, remote, profile_path=None):
        client = Mock()
        response = client.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(remote).encode()
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ,
                              {"OPENCODE_SESSION_ID": self.SID,
                               "ZAI_API_KEY": "private-example"}, clear=True))
            stdout = stack.enter_context(patch("sys.stdout", new_callable=io.StringIO))
            stack.enter_context(patch("sys.stderr", new_callable=io.StringIO))
            stack.enter_context(patch("session_metrics.api_get",
                                      side_effect=lambda path, _: self.endpoints()[path]))
            stack.enter_context(patch("zai_quota.http.client.HTTPSConnection", return_value=client))
            stack.enter_context(patch("zai_quota.time.time", return_value=NOW / 1000))
            if profile_path is not None:
                stack.enter_context(patch("builtins.open", side_effect=OSError("private diagnostic")))
            code = session_metrics.main(argv)
        return code, json.loads(stdout.getvalue())

    def test_zai_5h_allows_absent_weekly_and_strict_zai_does_not(self):
        remote = payload(window())
        code, report = self.run_main(self.ARGS + ["--source", "zai-5h"], remote)
        self.assertEqual(code, 0)
        self.assertEqual(report["quota"]["status"], "ok")
        self.assertIsNone(report["quota"]["windows"]["weekly"])
        code, report = self.run_main(self.ARGS + ["--source", "zai"], remote)
        self.assertEqual(code, 3)
        self.assertEqual(report["quota"]["status"], "unknown")

    def test_zai_5h_refuses_damage_duplicate_and_exhaustion(self):
        for remote, expected in ((payload(window(percentage=True), window()), 3),
                                 (payload(window(6, 1), window(6, 1), window()), 3),
                                 (payload(window(percentage=100)), 1)):
            code, report = self.run_main(self.ARGS + ["--source", "zai-5h"], remote)
            self.assertEqual(code, expected)
            self.assertEqual(report["quota"]["status"], "blocked" if expected == 1 else "unknown")

    def test_unreadable_local_profile_is_not_bypassed_by_remote_ok(self):
        code, report = self.run_main(
            self.ARGS + ["--source", "zai-5h", "--profile", "/explicit/private.json"],
            payload(window()), profile_path="/explicit/private.json")
        self.assertEqual(code, 3)
        self.assertEqual(report["quota"]["local"]["status"], "unknown")
