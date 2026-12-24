"""Tests for the session budget control: boundaries, missing values and the CLI.

Every metric row is an anonymised structure in the confirmed V2 list shape
(``id``, ``parentID``, ``title``, ``cost``, ``tokens``); no real session data.
"""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest

import session_budget

HERE = os.path.dirname(os.path.abspath(__file__))
LEAD = {"role": "lead", "steps": 3, "context_used": 10000}


def row(sid, read=0, write=0, parent=None, **counters):
    """Build one anonymised session row in the confirmed V2 list shape."""
    tokens = {"input": 1200, "output": 300, "cache": {"read": read}}
    if write is not None:
        tokens["cache"]["write"] = write
    tokens.update(counters)
    return {"id": sid, "parentID": parent, "title": "anonymised session", "cost": 0.5, "tokens": tokens}


def wrap(rows=(), sessions=None, **settings):
    """Build the wrapper input: metrics plus the operator facts and settings."""
    return {"metrics": list(rows), "sessions": {} if sessions is None else sessions, **settings}


def scoped(rows, limit=10_000_000):
    """Explicit snapshot threshold, not a provider quota or default."""
    return wrap(rows, budget={"tokens": {"scope": {"cache_total": {"warn": None, "limit": limit}}}})


def family_page():
    """Build an anonymised page: a parent, two children, 9.95M cache tokens in total."""
    return {
        "data": [
            row("parent", read=400000, write=50000),
            row("child-a", read=900000, write=100000, parent="parent"),
            row("child-b", read=7500000, write=1000000, parent="parent"),
        ],
        "cursor": {"next": None},
    }


def family_facts():
    """Build the operator facts of the family: the worker has exhausted its step band."""
    return {
        "parent": {"role": "orchestrator", "steps": 60, "context_used": 70000},
        "child-a": {"role": "lead", "steps": 20, "context_used": 48000},
        "child-b": {"role": "worker", "steps": 72, "context_used": 30000},
    }


def context_of(used, **settings):
    """Judge the working context of one lead session under the given settings."""
    return session_budget.evaluate(wrap(sessions={"s1": {**LEAD, "context_used": used}}, **settings))["context"]


def steps_of(facts, **settings):
    """Judge the steps of one session under the given settings."""
    return session_budget.evaluate(wrap(sessions={"s1": facts}, **settings))["steps"]["sessions"]["s1"]


def keys_of(value):
    """Return every key of a nested JSON structure."""
    if isinstance(value, dict):
        return set(value).union(*(keys_of(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(keys_of(item) for item in value))
    return set()


class ContextScaleTests(unittest.TestCase):
    def test_standard_band_warns_at_55k_and_ends_at_100k(self):
        for used, expected in ((54999, "ok"), (55000, "warn"), (99999, "warn"), (100000, "over")):
            with self.subTest(used=used):
                context = context_of(used)
                self.assertEqual(context["sessions"]["s1"]["status"], expected)
                self.assertEqual((context["warn"], context["limit"]), (55000, 100000))

    def test_context_warn_asks_for_a_checkpoint_only(self):
        report = session_budget.evaluate(wrap(sessions={"s1": {**LEAD, "context_used": 55000}}))
        self.assertEqual(report["decision"], "warn")
        self.assertEqual(len(report["actions"]), 1)
        self.assertIn("context[s1] warn: ", report["actions"][0])
        self.assertIn("checkpoint", report["actions"][0])
        self.assertNotIn("decompose", report["actions"][0])

    def test_context_over_requires_checkpoint_and_decomposition(self):
        report = session_budget.evaluate(wrap(sessions={"s1": {**LEAD, "context_used": 100000}}))
        self.assertEqual(report["decision"], "over")
        self.assertEqual(report["context"]["status"], "over")
        actions = "\n".join(report["actions"])
        self.assertIn("context[s1] over: ", actions)
        self.assertIn("checkpoint", actions)
        self.assertIn("decompose", actions)

    def test_profile_is_never_raised_automatically(self):
        context = context_of(150000, window=1000000)
        self.assertEqual(context["profile"], "standard")
        self.assertEqual(context["extended"]["requested"], False)
        self.assertEqual(context["sessions"]["s1"]["status"], "over")

    def test_extended_requires_a_justification(self):
        context = context_of(150000, profile="extended", window=1000000)
        self.assertEqual(context["profile"], "standard")
        self.assertEqual(context["extended"]["accepted"], False)
        self.assertTrue(any("justification" in reason for reason in context["extended"]["reasons"]))

    def test_extended_requires_a_known_window(self):
        context = context_of(150000, profile="extended", justification="1M-token model")
        self.assertEqual(context["profile"], "standard")
        self.assertTrue(any("window" in reason for reason in context["extended"]["reasons"]))

    def test_extended_requires_a_usable_window_of_at_least_its_limit(self):
        context = context_of(150000, profile="extended", justification="1M-token model", window=200000)
        self.assertEqual(context["profile"], "standard")
        self.assertTrue(any("usable" in reason for reason in context["extended"]["reasons"]))

    def test_extended_is_admitted_with_justification_and_window_reserve(self):
        for used, expected in ((119999, "ok"), (150000, "warn"), (200000, "over")):
            with self.subTest(used=used):
                context = context_of(used, profile="extended", justification="1M-token model", window=1000000)
                self.assertEqual(context["profile"], "extended")
                self.assertEqual(context["extended"]["accepted"], True)
                self.assertEqual((context["warn"], context["limit"]), (120000, 200000))
                self.assertEqual(context["sessions"]["s1"]["status"], expected)

    def test_smaller_window_warns_earlier(self):
        context = context_of(53000, window=128000)
        self.assertEqual(
            (context["reserve"], context["usable"], context["warn"], context["limit"]),
            (32000, 96000, 52800, 96000),
        )
        self.assertEqual(context["sessions"]["s1"]["status"], "warn")

    def test_unknown_window_keeps_the_standard_band(self):
        context = context_of(99999)
        self.assertEqual((context["window"], context["reserve"], context["usable"]), (None, None, None))
        self.assertEqual((context["warn"], context["limit"]), (55000, 100000))
        self.assertEqual(context["sessions"]["s1"]["status"], "warn")

    def test_missing_context_size_is_unknown_not_zero(self):
        report = session_budget.evaluate(wrap(sessions={"s1": {"role": "lead", "steps": 3}}))
        self.assertEqual(report["context"]["sessions"]["s1"], {"used": None, "status": "unknown"})
        self.assertEqual(report["context"]["status"], "unknown")
        self.assertIn("context[s1]: context_used not supplied", report["unknown"])


class StepsScaleTests(unittest.TestCase):
    def test_lead_warns_at_25_and_ends_at_30(self):
        for steps, expected in ((24, "ok"), (25, "warn"), (29, "warn"), (30, "over")):
            with self.subTest(steps=steps):
                self.assertEqual(steps_of({**LEAD, "steps": steps})["status"], expected)

    def test_every_role_has_its_own_band(self):
        bands = {"lead": (25, 30), "docs": (12, 18), "review": (15, 18), "orchestrator": (50, 70), "worker": (50, 70)}
        for role, band in bands.items():
            with self.subTest(role=role):
                entry = steps_of({**LEAD, "role": role})
                self.assertEqual((entry["warn"], entry["limit"]), band)

    def test_steps_over_hands_the_next_item_to_a_fresh_session(self):
        report = session_budget.evaluate(wrap(sessions={"s1": {**LEAD, "steps": 30}}))
        self.assertEqual(report["steps"]["status"], "over")
        self.assertEqual(report["decision"], "over")
        self.assertTrue(any(line.startswith("steps[s1] over:") and "fresh session" in line for line in report["actions"]))

    def test_unknown_role_is_rejected(self):
        with self.assertRaises(ValueError):
            session_budget.evaluate(wrap(sessions={"s1": {"role": "admin", "steps": 1}}))

    def test_missing_role_or_steps_is_unknown(self):
        for facts in ({"steps": 3}, {"role": "lead"}):
            with self.subTest(facts=facts):
                report = session_budget.evaluate(wrap(sessions={"s1": facts}))
                self.assertEqual(report["steps"]["sessions"]["s1"]["status"], "unknown")
                self.assertEqual(report["steps"]["status"], "unknown")


class TokenScaleTests(unittest.TestCase):
    def test_absent_counter_is_unknown_not_zero(self):
        report = session_budget.evaluate([row("s1", read=1000, write=None)])
        session = report["tokens"]["sessions"]["s1"]
        self.assertEqual((session["input"], session["output"], session["cache_read"]), (1200, 300, 1000))
        self.assertIsNone(session["cache_write"])
        self.assertIsNone(session["reasoning"])
        self.assertIn("tokens[s1].cache_write: not reported", report["unknown"])
        self.assertIn("tokens[s1].reasoning: not reported", report["unknown"])

    def test_empty_input_judges_nothing(self):
        for doc in ([], {"data": []}, {}):
            with self.subTest(doc=doc):
                report = session_budget.evaluate(doc)
                self.assertEqual(report["decision"], "unknown")
                self.assertEqual([report[scale]["status"] for scale in ("context", "steps", "tokens")], ["unknown"] * 3)

    def test_scope_total_stays_unknown_while_a_term_is_missing(self):
        report = session_budget.evaluate(scoped([row("s1", read=1000, write=None),
                                                 row("s2", read=2000, write=None)]))
        scope = report["tokens"]["scope"]["budgets"]["cache_total"]
        self.assertEqual((scope["used"], scope["known"], scope["status"]), (None, 3000, "unknown"))
        self.assertTrue(any(line.startswith("tokens.scope.cache_total") for line in report["unknown"]))

    def test_scope_is_over_when_the_known_part_alone_exceeds_the_limit(self):
        report = session_budget.evaluate(scoped([row("s1", read=10000000, write=None)]))
        scope = report["tokens"]["scope"]["budgets"]["cache_total"]
        self.assertEqual((scope["known"], scope["status"]), (10000000, "over"))
        self.assertEqual(report["decision"], "over")
        self.assertTrue(any("no new launches" in line for line in report["actions"]))

    def test_scope_cache_total_boundary(self):
        for read, expected in ((9999999, "ok"), (10000000, "over")):
            with self.subTest(read=read):
                scope = session_budget.evaluate(scoped([row("s1", read=read, write=0)]))["tokens"]["scope"]["budgets"]["cache_total"]
                self.assertEqual((scope["used"], scope["status"]), (read, expected))

    def test_reasoning_is_kept_apart_from_output_and_sums(self):
        budget = {"tokens": {"roles": {"lead": {"output": {"warn": 5000, "limit": 6000}}},
                             "scope": {"cache_total": {"warn": None, "limit": 1000}}}}
        report = session_budget.evaluate(wrap([row("s1", read=100, write=50, output=5000, reasoning=1000)], {"s1": {"role": "lead"}}, budget=budget))
        session = report["tokens"]["sessions"]["s1"]
        self.assertEqual((session["output"], session["reasoning"]), (5000, 1000))
        self.assertEqual(session["budgets"]["output"], {"used": 5000, "known": 5000, "warn": 5000, "limit": 6000, "status": "warn"})
        self.assertEqual(report["tokens"]["scope"]["budgets"]["cache_total"]["used"], 150)

    def test_operator_reasoning_fills_in_only_when_the_row_has_none(self):
        facts = {"s1": {"role": "lead", "reasoning": 1000}, "s2": {"role": "lead", "reasoning": 1000}}
        report = session_budget.evaluate(wrap([row("s1", read=10), row("s2", read=10, reasoning=7)], facts))
        sessions = report["tokens"]["sessions"]
        self.assertEqual((sessions["s1"]["reasoning"], sessions["s2"]["reasoning"]), (1000, 7))

    def test_large_totals_do_not_mean_a_large_context(self):
        report = session_budget.evaluate(wrap([row("s1", read=10000000)], {"s1": LEAD}))
        self.assertEqual((report["context"]["status"], report["steps"]["status"], report["tokens"]["status"]), ("ok", "ok", "unknown"))
        self.assertEqual(report["tokens"]["sessions"]["s1"]["cache_read"], 10_000_000)

    def test_large_context_does_not_need_large_totals(self):
        report = session_budget.evaluate(wrap([row("s1", read=10)], {"s1": {**LEAD, "context_used": 100000}}))
        self.assertEqual((report["context"]["status"], report["steps"]["status"], report["tokens"]["status"]), ("over", "ok", "unknown"))
        self.assertEqual(report["tokens"]["sessions"]["s1"]["cache_read"], 10)

    def test_role_token_budgets_are_opt_in(self):
        rows, facts = [row("s1", read=100)], {"s1": {"role": "lead"}}
        self.assertEqual(session_budget.evaluate(wrap(rows, facts))["tokens"]["sessions"]["s1"]["budgets"], {})
        budget = {"tokens": {"roles": {"lead": {"input": {"warn": 1000, "limit": 1200}}}}}
        report = session_budget.evaluate(wrap(rows, facts, budget=budget))
        self.assertEqual(report["tokens"]["sessions"]["s1"]["budgets"]["input"]["status"], "over")
        self.assertEqual(report["tokens"]["status"], "over")


class BudgetTests(unittest.TestCase):
    def test_override_moves_a_step_band(self):
        report = session_budget.evaluate(wrap(sessions={"s1": {"role": "docs", "steps": 50}}, budget={"steps": {"docs": {"warn": 100, "limit": 200}}}))
        self.assertEqual(report["steps"]["sessions"]["s1"]["status"], "ok")
        self.assertEqual(session_budget.DEFAULTS["steps"]["docs"], {"warn": 12, "limit": 18})

    def test_warn_above_limit_is_rejected(self):
        with self.assertRaises(ValueError):
            session_budget.evaluate(wrap(budget={"steps": {"docs": {"warn": 50, "limit": 20}}}))

    def test_malformed_budget_is_rejected(self):
        budgets = (
            {"step": {}},
            {"tokens": {"roles": {"lead": {"input": {"warn": 5}}}}},
            {"steps": {"lead": {"warn": 5, "limit": 0}}},
            {"steps": {"admin": {"warn": 5, "limit": 5}}},
            {"context": {"reserve_ratio": 1}},
            {"tokens": {"scope": {"clicks": {"warn": 5, "limit": 5}}}},
            {"tokens": {"roles": {"admin": {"input": {"warn": 5, "limit": 5}}}}},
        )
        for budget in budgets:
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                session_budget.evaluate(wrap(budget=budget))

    def test_invalid_counts_are_rejected(self):
        for facts in ({"steps": -1}, {"steps": True}, {"steps": 2.5}, {"steps": "7"}, {"context_used": -5}):
            with self.subTest(facts=facts), self.assertRaises(ValueError):
                session_budget.evaluate(wrap(sessions={"s1": {**LEAD, **facts}}))

    def test_invalid_metric_counter_is_rejected(self):
        for bad in (-1, True, 1.5, "10"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                session_budget.evaluate([row("s1", read=bad)])

    def test_row_without_id_is_rejected(self):
        with self.assertRaises(ValueError):
            session_budget.evaluate([{"title": "no id", "tokens": {}}])

    def test_merge_does_not_touch_the_defaults(self):
        before = copy.deepcopy(session_budget.DEFAULTS)
        merged = session_budget.merge(session_budget.DEFAULTS, {"steps": {"docs": {"warn": 100, "limit": 200}}})
        self.assertEqual(session_budget.DEFAULTS, before)
        self.assertEqual(merged["steps"]["docs"], {"warn": 100, "limit": 200})
        self.assertEqual(merged["steps"]["lead"], {"warn": 25, "limit": 30})
        merged["steps"]["lead"]["warn"] = 1
        self.assertEqual(session_budget.DEFAULTS["steps"]["lead"]["warn"], 25)

    def test_unknown_profile_is_rejected(self):
        with self.assertRaises(ValueError):
            context_of(10000, profile="huge")

    def test_report_names_what_it_does_not_measure(self):
        report = session_budget.evaluate(wrap([row("s1", read=1)], {"s1": {"role": "lead"}}))
        self.assertEqual(report["not_measured"], list(session_budget.NOT_MEASURED))
        self.assertIn("subscription remaining", report["not_measured"])
        self.assertNotIn("cost", keys_of(report))
        self.assertNotIn("0.5", json.dumps(report))


class InputBoundaryTests(unittest.TestCase):
    # The input boundary: session ids, duplicates and values that only look empty.

    def test_session_id_must_be_a_non_empty_string(self):
        for sid in (7, None, True, "", []):
            with self.subTest(sid=sid):
                with self.assertRaises(ValueError):
                    session_budget.evaluate(wrap([{"id": sid, "tokens": {}}]))

    def test_falsy_wrapper_values_are_rejected_not_emptied(self):
        for settings in ({"sessions": []}, {"sessions": 0}, {"sessions": ""},
                         {"budget": []}, {"budget": 0},
                         {"profile": ""}, {"profile": 0}, {"profile": []},
                         {"justification": 0}, {"justification": []}):
            with self.subTest(settings=settings):
                with self.assertRaises(ValueError):
                    session_budget.evaluate(wrap([row("s1", read=1)], **settings))

    def test_null_wrapper_values_keep_their_defaults(self):
        doc = wrap([row("s1", read=1000)], profile=None, justification=None, budget=None)
        report = session_budget.evaluate(doc)
        self.assertEqual(report["context"]["profile"], "standard")
        self.assertEqual(report["context"]["status"], "unknown")
        self.assertEqual(report["tokens"]["scope"]["budgets"], {})

    def test_falsy_token_containers_in_a_row_are_rejected(self):
        for tokens in ([], 0, "", {"input": 1, "cache": []}):
            with self.subTest(tokens=tokens):
                with self.assertRaises(ValueError):
                    session_budget.evaluate(wrap([{"id": "s1", "tokens": tokens}]))

    def test_duplicate_session_ids_are_counted_once_and_the_last_row_wins(self):
        rows = [row("s1", read=1000, write=500), row("s1", read=2000, write=500)]
        report = session_budget.evaluate(scoped(rows))
        self.assertEqual(report["tokens"]["scope"]["rows"], 1)
        self.assertEqual(report["tokens"]["scope"]["budgets"]["cache_total"]["used"], 2500)
        self.assertEqual(list(report["tokens"]["sessions"]), ["s1"])

    def test_row_without_cache_write_stays_unknown_not_zero(self):
        report = session_budget.evaluate(scoped([row("s1", read=1000, write=None)]))
        budget = report["tokens"]["scope"]["budgets"]["cache_total"]
        self.assertEqual((budget["status"], budget["used"], budget["known"]), ("unknown", None, 1000))
        self.assertIsNone(report["tokens"]["sessions"]["s1"]["cache_write"])
        self.assertIn("tokens[s1].cache_write: not reported", report["unknown"])
        self.assertIn("tokens.scope.cache_total: incomplete, known part 1000", report["unknown"])


class CommandLineTests(unittest.TestCase):
    def run_cli(self, stdin, *args):
        """Run the tool as a subprocess exactly as an operator would."""
        command = [sys.executable, "-B", os.path.join(HERE, "session_budget.py"), *args]
        return subprocess.run(command, input=stdin, capture_output=True, text=True, cwd=HERE)

    def test_family_with_an_exhausted_worker_exits_one(self):
        result = self.run_cli(json.dumps(wrap(family_page()["data"], family_facts(), window=200000)))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(result.stderr, "")
        report = json.loads(result.stdout)
        self.assertEqual(report["tool"], "session-budget")
        self.assertEqual(report["decision"], "over")
        self.assertEqual(report["steps"]["sessions"]["session-2"]["status"], "over")
        self.assertEqual(report["context"]["sessions"]["session-3"]["status"], "warn")
        self.assertEqual(report["context"]["sessions"]["session-1"]["status"], "ok")
        self.assertEqual(report["tokens"]["scope"]["budgets"], {})
        self.assertNotIn("child-b", result.stdout)
        self.assertTrue(any("fresh session" in line for line in report["actions"]))

    def test_raw_session_page_on_stdin_is_accepted(self):
        result = self.run_cli(json.dumps(family_page()))
        self.assertEqual(result.returncode, 3, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["decision"], "unknown")
        self.assertEqual(report["tokens"]["scope"]["rows"], 3)
        self.assertEqual(report["tokens"]["scope"]["budgets"], {})
        self.assertEqual(report["context"]["status"], "unknown")
        self.assertEqual(report["steps"]["status"], "unknown")

    def test_facts_file_supplies_what_the_metrics_lack(self):
        facts = {"sessions": {"child-b": {"role": "worker", "steps": 72}}, "window": 200000}
        with tempfile.TemporaryDirectory() as tmp:
            facts_path = os.path.join(tmp, "facts.json")
            with open(facts_path, "w", encoding="utf-8") as handle:
                json.dump(facts, handle)
            result = self.run_cli(json.dumps(family_page()), facts_path)
        self.assertEqual(result.returncode, 1, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["steps"]["sessions"]["session-2"]["status"], "over")
        self.assertEqual(report["context"]["window"], 200000)

    def test_facts_file_must_not_carry_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            facts_path = os.path.join(tmp, "facts.json")
            with open(facts_path, "w", encoding="utf-8") as handle:
                json.dump({"metrics": []}, handle)
            result = self.run_cli(json.dumps(family_page()), facts_path)
        self.assertEqual(result.returncode, 2)
        self.assertIn("input", json.loads(result.stderr)["error"])

    def test_invalid_input_never_echoes_a_session_identifier_or_counter(self):
        result = self.run_cli(json.dumps([row("private-session-id", read="private-counter")]))
        self.assertEqual((result.returncode, result.stdout), (2, ""))
        self.assertNotIn("private", result.stderr)

    def test_broken_json_exits_two_with_an_error_on_stderr(self):
        result = self.run_cli("{not json")
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertEqual(json.loads(result.stderr)["tool"], "session-budget")
        self.assertIn("error", json.loads(result.stderr))

    def test_unknown_role_exits_two(self):
        result = self.run_cli(json.dumps(wrap(sessions={"s1": {"role": "admin"}})))
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")

    def test_nothing_judgeable_exits_three(self):
        result = self.run_cli("{}")
        self.assertEqual(result.returncode, 3)
        self.assertEqual(json.loads(result.stdout)["decision"], "unknown")

    def test_non_string_session_ids_exit_two(self):
        proc = self.run_cli(json.dumps({"data": [{"id": "ses_a"}, {"id": 7}]}))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(proc.stdout, "")
        self.assertIn("error", json.loads(proc.stderr))

    def test_falsy_sessions_value_exits_two(self):
        proc = self.run_cli(json.dumps(wrap([row("s1")], sessions=[])))
        self.assertEqual(proc.returncode, 2)
        self.assertIn("error", json.loads(proc.stderr))

    def test_each_stop_line_alone_exits_one(self):
        cases = {
            "context": wrap(sessions={"s1": {"role": "lead", "steps": 1, "context_used": 100000}}),
            "steps": wrap(sessions={"s1": {"role": "lead", "steps": 30, "context_used": 1000}}),
            "tokens": scoped([row("s1", read=10000000)]),
        }
        for scale, doc in cases.items():
            with self.subTest(scale=scale):
                proc = self.run_cli(json.dumps(doc))
                report = json.loads(proc.stdout)
                self.assertEqual((proc.returncode, proc.stderr), (1, ""))
                self.assertEqual(report["decision"], "over")
                self.assertEqual(report[scale]["status"], "over")
                self.assertNotIn("over", [report[other]["status"] for other in cases if other != scale])

    def test_each_warn_line_alone_exits_zero(self):
        cases = {
            "context": wrap(sessions={"s1": {"role": "lead", "steps": 1, "context_used": 55000}}),
            "steps": wrap(sessions={"s1": {"role": "lead", "steps": 25, "context_used": 1000}}),
            "tokens": wrap([row("s1", read=1000)],
                           budget={"tokens": {"scope": {"cache_total": {"warn": 1000, "limit": 10000000}}}}),
        }
        for scale, doc in cases.items():
            with self.subTest(scale=scale):
                proc = self.run_cli(json.dumps(doc))
                report = json.loads(proc.stdout)
                self.assertEqual((proc.returncode, proc.stderr), (0, ""))
                self.assertEqual(report["decision"], "warn")
                self.assertEqual(report[scale]["status"], "warn")

    def test_row_without_cache_write_exits_three_under_the_limit_and_one_at_it(self):
        under = self.run_cli(json.dumps(scoped([row("s1", read=1000, write=None)])))
        self.assertEqual(under.returncode, 3)
        cache_total = json.loads(under.stdout)["tokens"]["scope"]["budgets"]["cache_total"]
        self.assertEqual(cache_total["status"], "unknown")
        at_limit = self.run_cli(json.dumps(scoped([row("s1", read=10000000, write=None)])))
        self.assertEqual(at_limit.returncode, 1)
        cache_total = json.loads(at_limit.stdout)["tokens"]["scope"]["budgets"]["cache_total"]
        self.assertEqual(cache_total["status"], "over")


if __name__ == "__main__":
    unittest.main()
