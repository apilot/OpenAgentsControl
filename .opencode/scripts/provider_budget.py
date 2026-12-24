"""Plan usage queries and assess quota evidence, without I/O or launch authorization."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
from typing import Literal
from zoneinfo import ZoneInfo


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MS = timedelta(milliseconds=1)
_METRIC_UNITS = {
    "cache.read+write": "tokens", "input": "tokens", "output": "tokens",
    "requests": "requests", "credits": "credits",
}
_DECIMAL_TEXT = re.compile(r"[0-9]{1,30}(?:\.[0-9]{1,12})?")

BudgetStatus = Literal["ok", "warn", "unknown", "blocked"]
BudgetPurpose = Literal["work", "final_review"]
Amount = int | Fraction


@dataclass(frozen=True)
class UsageQuery:
    provider_id: str
    profile_version: int
    rule_id: str
    models: tuple[str, ...] | None
    metric: str
    unit: str
    from_ms: int
    to_ms: int


@dataclass(frozen=True)
class UsageFact:
    query: UsageQuery
    used: object
    complete: bool


@dataclass(frozen=True)
class RuleAssessment:
    rule_id: str
    status: BudgetStatus
    reason: str | None = None


@dataclass(frozen=True)
class BudgetAssessment:
    status: BudgetStatus
    reason: str | None = None
    rules: tuple[RuleAssessment, ...] = ()


@dataclass(frozen=True)
class _Window:
    kind: str
    seconds: int = 0
    timezone_key: str = ""


@dataclass(frozen=True)
class _Rule:
    rule_id: str
    models: tuple[str, ...] | None
    metric: str
    unit: str
    window: _Window
    warn: Amount
    limit: Amount
    reserve: Amount


@dataclass(frozen=True)
class BudgetPlan:
    _rules: tuple[tuple[UsageQuery, _Rule], ...] = ()
    _unavailable: tuple[str, ...] = ()
    reason: str | None = None

    @property
    def queries(self) -> tuple[UsageQuery, ...]:
        return tuple(query for query, _ in self._rules)


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _amount(value: object, metric: str) -> Amount | None:
    if type(value) is int:
        if value < 0 or (metric in ("money", "credits") and value >= 10**30):
            return None
        return value
    if metric not in ("money", "credits"):
        return None
    if isinstance(value, str) and _DECIMAL_TEXT.fullmatch(value):
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        return None
    exponent = value.as_tuple().exponent
    if type(exponent) is not int or not -12 <= exponent <= 29 or value.adjusted() > 29:
        return None
    return Fraction(value)


def _parse_window(window: object) -> _Window:
    if isinstance(window, dict):
        kind = window.get("kind")
        if kind == "rolling" and window.keys() == {"kind", "seconds"}:
            seconds = window["seconds"]
            if type(seconds) is int and seconds > 0:
                return _Window(kind, seconds=seconds)
        if kind in ("day", "week", "month") and window.keys() == {"kind", "timezone"}:
            key = window["timezone"]
            if _text(key):
                return _Window(kind, timezone_key=key)
    raise ValueError("invalid window")


def _parse_models(value: object) -> tuple[str, ...] | None:
    if value == "*":
        return None
    if isinstance(value, list) and value and all(_text(model) and model != "*" for model in value):
        if len(set(value)) == len(value):
            return tuple(sorted(value))
    raise ValueError("invalid model scope")


def _parse_rule(raw: object) -> _Rule:
    required = {"id", "models", "metric", "window", "warn", "limit", "reserve"}
    if not isinstance(raw, dict) or not _text(raw.get("id")):
        raise ValueError("invalid rule")
    metric = raw.get("metric")
    if metric == "money":
        currency = raw.get("currency")
        if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
            raise ValueError("invalid currency")
        unit = currency
        required.add("currency")
    elif isinstance(metric, str) and metric in _METRIC_UNITS:
        unit = _METRIC_UNITS[metric]
    else:
        raise ValueError("invalid metric")
    if raw.keys() != required:
        raise ValueError("invalid rule fields")
    warn, limit, reserve = (_amount(raw[key], metric) for key in ("warn", "limit", "reserve"))
    if warn is None or limit is None or reserve is None or not limit or max(warn, reserve) > limit:
        raise ValueError("invalid thresholds")
    return _Rule(raw["id"], _parse_models(raw["models"]), metric, unit,
                 _parse_window(raw["window"]), warn, limit, reserve)


def _profile_rules(profile: object, provider_id: str) -> tuple[int, tuple[_Rule, ...]]:
    fields = {
        "schema_version", "profile_version", "providerID", "source", "checked_on",
        "status", "owner_confirmed", "rules",
    }
    if not isinstance(profile, dict) or profile.keys() != fields:
        raise ValueError("missing or invalid profile")
    schema, version = profile["schema_version"], profile["profile_version"]
    if type(schema) is not int or schema != 1 or type(version) is not int or version <= 0:
        raise ValueError("unsupported schema or invalid revision")
    if (profile["providerID"] != provider_id or profile["status"] != "active"
            or profile["owner_confirmed"] is not True or not _text(profile["source"])):
        raise ValueError("profile is not confirmed for this provider")
    checked_on = profile["checked_on"]
    if not isinstance(checked_on, str) or date.fromisoformat(checked_on).isoformat() != checked_on:
        raise ValueError("invalid verification date")
    raw_rules = profile["rules"]
    if not isinstance(raw_rules, list) or not raw_rules:
        raise ValueError("missing rules")
    rules = tuple(_parse_rule(raw) for raw in raw_rules)
    if len({rule.rule_id for rule in rules}) != len(rules):
        raise ValueError("duplicate rule IDs")
    return version, rules


def _first_midnight(day: date, zone: ZoneInfo) -> int:
    midnight = datetime.combine(day, time.min)
    candidates = sorted(
        (midnight.replace(tzinfo=zone, fold=fold) - _EPOCH) // _MS for fold in (0, 1)
    )

    def local_wall(ms: int) -> datetime:
        return (_EPOCH + ms * _MS).astimezone(zone).replace(tzinfo=None)

    for candidate in candidates:
        if local_wall(candidate) == midnight:
            return candidate
    # A gap may start before midnight; locate the transition, not midnight plus the gap.
    before, after = candidates
    while after - before > 1:
        middle = (before + after) // 2
        if local_wall(middle) < midnight:
            before = middle
        else:
            after = middle
    return after


def _period_day(day: date, kind: str) -> date:
    if kind == "week":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1) if kind == "month" else day


def _window_start(window: _Window, now: datetime, now_ms: int,
                  zones: Mapping[str, ZoneInfo]) -> int:
    if window.kind == "rolling":
        return now_ms - window.seconds * 1000
    zone = zones.get(window.timezone_key)
    if not isinstance(zone, ZoneInfo) or zone.key != window.timezone_key:
        raise ValueError("timezone was not resolved")
    local = now.astimezone(zone)
    day = _period_day(local.date(), window.kind)
    if local.fold:
        # A rollback can temporarily return to yesterday after the next period already began.
        following = _period_day(local.date() + timedelta(days=1), window.kind)
        if following != day and _first_midnight(following, zone) <= now_ms:
            day = following
    return _first_midnight(day, zone)


def plan_queries(
    profile: object, provider_id: str, model_id: str, now_ms: int, *,
    zones: Mapping[str, ZoneInfo] | None = None,
) -> BudgetPlan:
    """Build matching queries from a decoded v1 profile and one supplied UTC instant."""
    if not _text(provider_id) or not _text(model_id) or type(now_ms) is not int:
        return BudgetPlan(reason="invalid_target_or_time")
    try:
        now = _EPOCH + now_ms * _MS
    except OverflowError:
        return BudgetPlan(reason="invalid_target_or_time")
    try:
        version, rules = _profile_rules(profile, provider_id)
    except ValueError:
        return BudgetPlan(reason="unknown_profile")
    planned: list[tuple[UsageQuery, _Rule]] = []
    unavailable: list[str] = []
    for rule in rules:
        if rule.models is not None and model_id not in rule.models:
            continue
        try:
            start = _window_start(rule.window, now, now_ms, zones or {})
        except (ValueError, OverflowError):
            unavailable.append(rule.rule_id)
            continue
        if start > now_ms:
            unavailable.append(rule.rule_id)
            continue
        query = UsageQuery(provider_id, version, rule.rule_id, rule.models,
                           rule.metric, rule.unit, start, now_ms)
        planned.append((query, rule))
    reason = "model_outside_rules" if not planned and not unavailable else None
    return BudgetPlan(tuple(planned), tuple(unavailable), reason)


def _matches(candidate: object, query: UsageQuery) -> bool:
    return (
        isinstance(candidate, UsageQuery)
        and type(candidate.profile_version) is int
        and type(candidate.from_ms) is int
        and type(candidate.to_ms) is int
        and candidate == query
    )


def _assess_rule(query: UsageQuery, rule: _Rule, facts: Sequence[UsageFact],
                 purpose: BudgetPurpose) -> RuleAssessment:
    matches = [fact for fact in facts if isinstance(fact, UsageFact) and _matches(fact.query, query)]
    if len(matches) != 1 or matches[0].complete is not True:
        return RuleAssessment(rule.rule_id, "unknown", "missing_partial_or_duplicate_fact")
    used = _amount(matches[0].used, rule.metric)
    if used is None or (query.from_ms == query.to_ms and used != 0):
        return RuleAssessment(rule.rule_id, "unknown", "invalid_usage")
    if used >= rule.limit:
        return RuleAssessment(rule.rule_id, "blocked", "hard_limit")
    if purpose == "work" and used >= rule.limit - rule.reserve:
        return RuleAssessment(rule.rule_id, "blocked", "review_reserve")
    return RuleAssessment(rule.rule_id, "warn" if used >= rule.warn else "ok")


def evaluate_budget(
    plan: BudgetPlan, facts: Sequence[UsageFact] | None, *, purpose: BudgetPurpose = "work",
) -> BudgetAssessment:
    """Compare complete evidence to every overlapping rule; this never authorizes a request."""
    if purpose not in ("work", "final_review"):
        return BudgetAssessment("unknown", "invalid_purpose")
    if plan.reason or not (plan._rules or plan._unavailable):
        return BudgetAssessment("unknown", plan.reason or "empty_plan")
    usable_facts = facts if isinstance(facts, Sequence) else ()
    results = tuple(_assess_rule(query, rule, usable_facts, purpose) for query, rule in plan._rules)
    results += tuple(RuleAssessment(rule_id, "unknown", "unavailable_window")
                     for rule_id in plan._unavailable)
    for result_status in ("blocked", "unknown", "warn"):
        if any(result.status == result_status for result in results):
            return BudgetAssessment(result_status, rules=results)
    return BudgetAssessment("ok", rules=results)
