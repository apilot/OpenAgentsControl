import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from provider_budget import UsageFact, evaluate_budget, plan_queries


NOW = 1_704_067_200_000


def epoch_ms(iso: str) -> int:
    return (datetime.fromisoformat(iso) - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(
        milliseconds=1
    )


def rule(**overrides):
    return {
        "id": "total",
        "models": "*",
        "metric": "cache.read+write",
        "window": {"kind": "rolling", "seconds": 300},
        "warn": 60,
        "limit": 100,
        "reserve": 20,
        **overrides,
    }


def profile(*rules, **overrides):
    return {
        "schema_version": 1,
        "profile_version": 3,
        "providerID": "synthetic-provider",
        "source": "synthetic policy",
        "checked_on": "2023-12-31",
        "status": "active",
        "owner_confirmed": True,
        "rules": list(rules) if rules else [rule()],
        **overrides,
    }


def plan(*rules, model="m1", **overrides):
    return plan_queries(profile(*rules, **overrides), "synthetic-provider", model, NOW)


def assess(plan, *values, purpose="work"):
    facts = tuple(UsageFact(query, value, True) for query, value in zip(plan.queries, values))
    return evaluate_budget(plan, facts, purpose=purpose)


class BudgetWindowTests(unittest.TestCase):
    def test_rolling_window_preserves_epoch_milliseconds(self):
        prepared = plan_queries(profile(), "synthetic-provider", "m1", NOW + 137)
        query, = prepared.queries
        self.assertEqual((query.from_ms, query.to_ms), (NOW - 300_000 + 137, NOW + 137))

    def test_calendar_window_uses_local_start_and_never_ends_in_the_future(self):
        zone = ZoneInfo("America/New_York")
        for kind, now, start in (
            ("day", "2024-03-10T12:00:00+00:00", "2024-03-10T05:00:00+00:00"),
            ("day", "2024-03-11T03:59:59.999+00:00", "2024-03-10T05:00:00+00:00"),
            ("day", "2024-11-04T04:59:59.999+00:00", "2024-11-03T04:00:00+00:00"),
            ("week", "2024-03-13T16:00:00+00:00", "2024-03-11T04:00:00+00:00"),
            ("week", "2024-01-01T04:59:59.999+00:00", "2023-12-25T05:00:00+00:00"),
            ("month", "2024-03-01T04:59:59.999+00:00", "2024-02-01T05:00:00+00:00"),
            ("month", "2024-03-01T05:00:00+00:00", "2024-03-01T05:00:00+00:00"),
        ):
            with self.subTest(kind=kind, now=now):
                prepared = plan_queries(
                    profile(rule(window={"kind": kind, "timezone": zone.key})),
                    "synthetic-provider", "m1", epoch_ms(now), zones={zone.key: zone},
                )
                query, = prepared.queries
                self.assertEqual((query.from_ms, query.to_ms), (epoch_ms(start), epoch_ms(now)))

    def test_midnight_gap_and_fold_have_exact_boundary(self):
        for name, now, start in (
            ("America/Sao_Paulo", "2018-11-04T12:00:00+00:00", "2018-11-04T03:00:00+00:00"),
            ("America/Havana", "2024-11-03T05:30:00+00:00", "2024-11-03T04:00:00+00:00"),
            ("America/Goose_Bay", "2006-10-29T03:20:00+00:00", "2006-10-29T03:00:00+00:00"),
        ):
            with self.subTest(timezone=name):
                prepared = plan_queries(
                    profile(rule(window={"kind": "day", "timezone": name})),
                    "synthetic-provider", "m1", epoch_ms(now), zones={name: ZoneInfo(name)},
                )
                self.assertEqual(prepared.queries[0].from_ms, epoch_ms(start))

    def test_missing_or_mislabelled_zone_is_unknown(self):
        name = "America/New_York"
        calendar = profile(rule(window={"kind": "day", "timezone": name}))
        for zones in (None, {name: ZoneInfo("UTC")}):
            with self.subTest(zones=zones):
                prepared = plan_queries(calendar, "synthetic-provider", "m1", NOW, zones=zones)
                self.assertEqual(evaluate_budget(prepared, ()).status, "unknown")


class BudgetEvaluationTests(unittest.TestCase):
    def test_thresholds_are_inclusive_and_review_can_use_only_the_reserve(self):
        prepared = plan()
        for purpose, value, expected in (
            ("work", 0, "ok"), ("work", 59, "ok"), ("work", 60, "warn"),
            ("work", 79, "warn"), ("work", 80, "blocked"), ("work", 101, "blocked"),
            ("final_review", 80, "warn"), ("final_review", 99, "warn"),
            ("final_review", 100, "blocked"), ("final_review", 101, "blocked"),
        ):
            with self.subTest(purpose=purpose, value=value):
                self.assertEqual(assess(prepared, value, purpose=purpose).status, expected)

    def test_zero_effective_work_limit_blocks_but_missing_data_remains_unknown(self):
        prepared = plan(rule(reserve=100))
        self.assertEqual(assess(prepared, 0).status, "blocked")
        self.assertEqual(assess(prepared).status, "unknown")

    def test_overlapping_groups_require_all_facts_and_any_breach_blocks(self):
        prepared = plan(
            rule(), rule(id="ab", models=["m1", "m2"]), rule(id="ac", models=["m3", "m1"]),
            rule(id="bc", models=["m2", "m3"]),
        )
        self.assertEqual(
            [(query.rule_id, query.models) for query in prepared.queries],
            [("total", None), ("ab", ("m1", "m2")), ("ac", ("m1", "m3"))],
        )
        self.assertEqual(assess(prepared, 1, 2, 60).status, "warn")
        self.assertEqual(assess(prepared, 1, 2).status, "unknown")
        self.assertEqual(assess(prepared, 1, 80).status, "blocked")
        self.assertEqual(assess(prepared, 1, 2, 80).status, "blocked")

    def test_known_breach_takes_precedence_over_unavailable_calendar_data(self):
        prepared = plan(rule(), rule(id="day", window={"kind": "day", "timezone": "UTC"}))
        self.assertEqual(assess(prepared, 0).status, "unknown")
        self.assertEqual(assess(prepared, 80).status, "blocked")

    def test_only_exact_complete_facts_match_and_other_providers_do_not_interfere(self):
        prepared = plan(rule(models=["m1", "m2"]))
        query, = prepared.queries
        for difference in (
            {"rule_id": "unrelated"}, {"provider_id": "other"}, {"unit": "USD"},
            {"metric": "input"}, {"models": ("m1",)}, {"profile_version": 2},
            {"from_ms": query.from_ms + 1}, {"to_ms": query.to_ms + 1},
            {"from_ms": float(query.from_ms)},
        ):
            with self.subTest(difference=difference):
                fact = UsageFact(replace(query, **difference), 100, True)
                self.assertEqual(evaluate_budget(prepared, (fact,)).status, "unknown")
                self.assertEqual(
                    evaluate_budget(prepared, (fact, UsageFact(query, 0, True))).status, "ok"
                )
        for facts in (
            (), (UsageFact(query, 0, False),), (UsageFact(query, 0, 1),),
            (UsageFact(query, 0, True), UsageFact(query, 1, True)),
        ):
            with self.subTest(facts=facts):
                self.assertEqual(evaluate_budget(prepared, facts).status, "unknown")

    def test_unknown_profile_and_exact_model_match(self):
        for policy in (
            None, profile(providerID="other"), profile(status="deferred"),
            profile(owner_confirmed=False), profile(owner_confirmed=1), profile(schema_version=2),
            profile(profile_version=True), profile(source=" "), profile(checked_on="2024-02-30"),
            profile(rules=[]), profile(rule(models=["M1"])),
        ):
            with self.subTest(policy=policy):
                prepared = plan_queries(policy, "synthetic-provider", "m1", NOW)
                self.assertFalse(prepared.queries)
                self.assertEqual(evaluate_budget(prepared, ()).status, "unknown")

    def test_invalid_rule_values_and_bad_now_do_not_produce_queries(self):
        for policy in (
            profile(rule(limit=True)), profile(rule(limit=0)), profile(rule(warn=101)),
            profile(rule(warn=-1)), profile(rule(reserve=101)), profile(rule(warn=float("nan"))),
            profile(rule(reserve=None)), profile(rule(models=["m1", "m1"])),
            profile(rule(models=["*"])), profile(rule(window={"kind": "rolling", "seconds": True})),
            profile(rule(metric=[])), profile(rule(), rule()),
            profile(rule(metric="money")), profile(rule(metric="money", currency="usd")),
            profile(rule(currency="USD")), profile(rule(window={"kind": "week"})),
            profile(rule(), rule(id="outside", models=["m2"], limit=0)),
        ):
            with self.subTest(policy=policy):
                prepared = plan_queries(policy, "synthetic-provider", "m1", NOW)
                self.assertFalse(prepared.queries)
                self.assertEqual(evaluate_budget(prepared, ()).status, "unknown")
        for now in (True, float(NOW), 10**30):
            with self.subTest(now=now):
                self.assertEqual(
                    evaluate_budget(plan_queries(profile(), "synthetic-provider", "m1", now), ()).status,
                    "unknown",
                )

    def test_rejects_bad_measurements_without_coercing_to_zero(self):
        prepared = plan(rule(metric="requests"))
        for value in (None, True, -1, 1.5, "12", Decimal("1"), float("inf")):
            with self.subTest(value=value):
                self.assertEqual(assess(prepared, value).status, "unknown")
        self.assertEqual(assess(prepared, 0, purpose="anything").status, "unknown")

    def test_metrics_and_exact_fractional_units(self):
        for metric, expected in (
            ("cache.read+write", "tokens"), ("input", "tokens"), ("output", "tokens"),
            ("requests", "requests"), ("credits", "credits"),
        ):
            with self.subTest(metric=metric):
                self.assertEqual(plan(rule(metric=metric)).queries[0].unit, expected)
        prepared = plan(rule(metric="money", currency="EUR", warn="0.05", limit="0.3", reserve="0.1"))
        self.assertEqual(prepared.queries[0].unit, "EUR")
        self.assertEqual(assess(prepared, Decimal("0.199999999999")).status, "warn")
        self.assertEqual(assess(prepared, "0.2").status, "blocked")
        self.assertEqual(assess(prepared, "0.3", purpose="final_review").status, "blocked")
        for value in (0.2, Decimal("sNaN"), Decimal("1e-100000000"), "0.1234567890123"):
            with self.subTest(value=value):
                self.assertEqual(assess(prepared, value).status, "unknown")

    def test_zero_length_window_still_requires_a_complete_fact(self):
        prepared = plan_queries(
            profile(rule(window={"kind": "day", "timezone": "UTC"})),
            "synthetic-provider", "m1", NOW, zones={"UTC": ZoneInfo("UTC")},
        )
        self.assertEqual(assess(prepared).status, "unknown")
        self.assertEqual(assess(prepared, 0).status, "ok")
        self.assertEqual(assess(prepared, 1).status, "unknown")


if __name__ == "__main__":
    unittest.main()
