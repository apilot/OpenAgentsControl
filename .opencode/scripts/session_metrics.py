#!/usr/bin/env python3
"""Report current-session metrics and assess an explicit single-provider profile.

Usage: session_metrics.py --role ROLE [--profile PATH] [--provider ID --model ID]
        [--purpose work|final_review] [--timeout SEC] [--source zai|zai-5h]

The local API supplies the target when omitted; lifetime tokens are informational.
An exit of 0 means measured bands are ok/warn, 1 a band is over or a quota
rule blocks, 2 invalid arguments, and 3 insufficient evidence. No exit code
authorizes a launch, switches the target, or estimates a subscription balance.
"""
import json
import os
import re
import subprocess
import sys
import time
from decimal import Decimal
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import provider_budget
import session_budget

TOOL = "session-metrics"
DEFAULT_TIMEOUT = 30
MAX_TIMEOUT = 120
ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
USAGE_PATH = "/api/experimental/session/{id}/context/usage?includeText=false"
STATS_PATH = "/api/experimental/session/stats?from={frm}&to={to}&tools=none"
API_TIMEOUT = "api call timed out"
API_FAILED = "api call failed"
API_MALFORMED = "api returned unusable data"
FIELDS = session_budget.TOKEN_FIELDS
STATS_FIELDS = {
    "cache.read+write": ("cache_read", "cache_write"),
    "input": ("input",),
    "output": ("output",),
}
PROFILE_OPTIONS = (
    "enter and confirm the provider limits yourself",
    "delegate official-source research, then confirm the profile",
    "authorize access to a supported provider quota API",
    "defer; observe without admission",
)


class ApiError(Exception):
    """One endpoint could not deliver usable data; the message is a fixed phrase."""


def api_get(path, timeout=DEFAULT_TIMEOUT):
    """Read one endpoint through the local CLI; return the data envelope or raise ApiError."""
    try:
        proc = subprocess.run(
            ["opencode", "api", "get", path], capture_output=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        raise ApiError(API_TIMEOUT) from None
    except OSError:
        raise ApiError(API_FAILED) from None
    if proc.returncode != 0:
        raise ApiError(API_FAILED)
    try:
        payload = json.loads(proc.stdout)
    except (ValueError, RecursionError):
        raise ApiError(API_MALFORMED) from None
    return payload.get("data", payload) if isinstance(payload, dict) else payload


def opt_int(value):
    """Return value as a non-negative integer, or None when missing or unusable."""
    try:
        return session_budget.count(value, "value")
    except ValueError:
        return None


def usage_facts(usage):
    """Extract the working-context and step facts of one usage document."""
    usage = usage if isinstance(usage, dict) else {}
    window = usage.get("window")
    window = window if isinstance(window, dict) else {}
    steps = usage.get("steps")
    return {
        "context_used": opt_int(window.get("measured")),
        "window": opt_int(window.get("limit")),
        "steps": len(steps) if isinstance(steps, list) else None,
    }


def obj(value):
    return value if isinstance(value, dict) else {}


def identifier(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def load_profile(path):
    """Read only the explicit path; non-readable or invalid JSON is no evidence."""
    if path is not None:
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle, parse_float=Decimal)
        except (ValueError, OSError, RecursionError):
            return None
    return None


def profile_zones(profile):
    """Resolve only declared calendar zones, leaving unavailable ones unverified."""
    rules = obj(profile).get("rules")
    zones = {}
    for rule in rules if isinstance(rules, list) else ():
        window = obj(obj(rule).get("window"))
        key = window.get("timezone")
        if window.get("kind") in ("day", "week", "month") and identifier(key) and key not in zones:
            try:
                zones[key] = ZoneInfo(key)
            except (ValueError, OSError, ZoneInfoNotFoundError):
                continue
    return zones


def stats_counts(row):
    """Extract independent counters without invalidating unrelated token metrics."""
    tokens = obj(row.get("tokens"))
    cache = obj(tokens.get("cache"))
    return {
        "input": opt_int(tokens.get("input")),
        "output": opt_int(tokens.get("output")),
        "cache_read": opt_int(cache.get("read")),
        "cache_write": opt_int(cache.get("write")),
        "steps": opt_int(row.get("steps")),
    }


def reconcile_stats(stats, start, end):
    """Index the exact interval's unique variants and retain only proven totals."""
    stats = obj(stats)
    window = obj(stats.get("range"))
    models = stats.get("models")
    if (type(window.get("from")) is not int or type(window.get("to")) is not int
            or (window["from"], window["to"]) != (start, end) or not isinstance(models, list)):
        return {}, set()
    rows = {}
    for row in models:
        identity = obj(obj(row).get("model"))
        provider, model, variant = (identity.get(name) for name in ("providerID", "id", "variant"))
        if not (identifier(provider) and identifier(model) and (variant is None or identifier(variant))):
            return {}, set()
        key = (provider, model, variant)
        if key in rows:
            return {}, set()
        rows[key] = stats_counts(row)

    proven = set()
    for name, total in stats_counts(stats).items():
        parts = [row[name] for row in rows.values()]
        if total is not None and None not in parts and total == sum(parts):
            proven.add(name)
    return rows, proven


def quota_usage(query, rows, proven):
    """Sum the selected provider and all required models across variants."""
    fields = STATS_FIELDS[query.metric]
    if "steps" not in proven or not all(field in proven for field in fields):
        return None
    selected = [(model, row) for (provider, model, _), row in rows.items()
                if provider == query.provider_id and (query.models is None or model in query.models)]
    if not selected or (query.models is not None and {model for model, _ in selected} != set(query.models)):
        return None
    return sum(row[field] for _, row in selected for field in fields)


def read_api(api, path, scale, gaps):
    try:
        return api(path)
    except ApiError as error:
        reason = str(error)
        if reason not in (API_TIMEOUT, API_FAILED, API_MALFORMED):
            reason = API_FAILED
        gaps.append(f"{scale}: {reason}")
        return None


def assess_quota(profile, provider, model, now_ms, purpose, api, gaps):
    plan = provider_budget.plan_queries(profile, provider, model, now_ms, zones=profile_zones(profile))
    windows, facts = {}, {}
    for query in plan.queries:
        if query.unit != "tokens" or query.metric not in STATS_FIELDS:
            continue
        bounds = (query.from_ms, query.to_ms)
        if bounds not in windows:
            stats = read_api(api, STATS_PATH.format(frm=bounds[0], to=bounds[1]), "quota stats", gaps)
            windows[bounds] = reconcile_stats(stats, *bounds)
        used = quota_usage(query, *windows[bounds])
        facts[query] = provider_budget.UsageFact(query, used, complete=used is not None)
    assessment = provider_budget.evaluate_budget(plan, tuple(facts.values()), purpose=purpose)
    by_rule = {query.rule_id: query for query in plan.queries}
    rules = []
    for result in assessment.rules:
        query = by_rule.get(result.rule_id)
        fact = facts.get(query)
        rule = {"status": result.status, "reason": result.reason,
                "used": fact.used if fact and result.status != "unknown" else None}
        if query is not None:
            rule.update(metric=query.metric, **{"from": query.from_ms, "to": query.to_ms})
        rules.append(rule)
    needs_profile = profile is None or plan.reason == "unknown_profile"
    return {"status": assessment.status, "reason": assessment.reason, "rules": rules,
            "next_steps": list(PROFILE_OPTIONS) if needs_profile else []}


def combine_quota(local, remote):
    if local is None:
        return remote
    statuses = (local["status"], remote["status"])
    status = next(s for s in ("blocked", "unknown", "warn", "ok") if s in statuses)
    return {"status": status, "local": local, "remote": remote}


def collect(role, session_id, api, now_ms=None, *, profile=None, provider=None, model=None,
            purpose="work", remote_reader=None):
    """Collect numeric facts and keep lifetime, operational bands and quotas separate."""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    gaps = []
    encoded = quote(session_id, safe=":-_.")
    row = obj(read_api(api, f"/api/session/{encoded}", "tokens", gaps))
    usage = read_api(api, USAGE_PATH.format(id=encoded), "context/steps", gaps)
    if row.get("id") != session_id:
        row = {}
    if provider is None and model is None:
        target = obj(row.get("model"))
        provider = target.get("providerID")
        model = target.get("id", target.get("modelID"))
    fields = None
    if row:
        try:
            fields = session_budget.token_fields(row)
        except ValueError:
            gaps.append(f"tokens: {API_MALFORMED}")
    if fields is None:
        gaps.append("tokens: lifetime counters unavailable")
    else:
        gaps += [f"tokens.{name}: not reported" for name in FIELDS if fields[name] is None]
    facts = {"own": {"role": role, **usage_facts(usage)}}
    budget = session_budget.DEFAULTS
    band = session_budget.context_band(facts["own"]["window"], "standard", budget["context"])
    context = session_budget.judge_context(facts, band)
    steps = session_budget.judge_steps(facts, budget["steps"])
    quota = assess_quota(profile, provider, model, now_ms, purpose, api, gaps)
    if remote_reader is not None:
        quota = combine_quota(quota if profile is not None else None, remote_reader())
    actions = [line for scale in (context, steps) for line in scale.pop("actions")]
    unknown = [line for scale in (context, steps) for line in scale.pop("unknown")]
    statuses = (context["status"], steps["status"],
                session_budget.OVER if quota["status"] == "blocked" else quota["status"])
    decision = next(status for status in ("over", "unknown", "warn", "ok") if status in statuses)
    return {
        "tool": TOOL,
        "decision": decision,
        "session": {
            "role": role,
            "context": {"profile": "standard", "window": facts["own"]["window"], **band, **context},
            "steps": steps,
            "tokens": fields,
        },
        "quota": quota,
        "actions": list(dict.fromkeys(actions)),
        "unknown": list(dict.fromkeys(unknown + gaps)),
        "not_measured": (["subscription remaining"] if remote_reader is None else [])
                        + ["requests, credits, cost and tariffs"],
    }


def validate_id(session_id):
    """Reject a missing or malformed session id before any call is made."""
    if not isinstance(session_id, str) or not ID_PATTERN.fullmatch(session_id):
        raise ValueError("OPENCODE_SESSION_ID is missing or malformed")
    return session_id


def validate_role(role):
    """Reject a role outside the standing session_budget roles."""
    if role not in session_budget.ROLES:
        raise ValueError(f"role must be one of {session_budget.ROLES}")
    return role


def parse_args(args):
    """Parse explicit options without reflecting arguments in errors."""
    opts = {"role": None, "timeout": DEFAULT_TIMEOUT, "profile": None,
             "provider": None, "model": None, "purpose": "work", "source": None}
    index = 0
    while index < len(args):
        arg = args[index]
        if arg.startswith("--") and arg[2:] in opts and index + 1 < len(args):
            opts[arg[2:]] = args[index + 1]
            index += 2
        else:
            raise ValueError("invalid options; see session_metrics.py usage")
    try:
        opts["timeout"] = int(opts["timeout"])
    except (TypeError, ValueError):
        raise ValueError("timeout must be an integer") from None
    if not 1 <= opts["timeout"] <= MAX_TIMEOUT:
        raise ValueError(f"timeout must be between 1 and {MAX_TIMEOUT} seconds")
    if ((opts["provider"] is not None or opts["model"] is not None)
            and not (identifier(opts["provider"]) and identifier(opts["model"]))):
        raise ValueError("supply both --provider and --model")
    if opts["purpose"] not in ("work", "final_review"):
        raise ValueError("purpose must be work or final_review")
    if opts["source"] is not None and (opts["source"] not in ("zai", "zai-5h")
                                       or opts["provider"] != "zai-coding-plan"):
        raise ValueError("--source zai or zai-5h requires --provider zai-coding-plan and --model")
    return opts


def main(argv=None):
    """Run the command line: report JSON on stdout, exit code as documented."""
    args = sys.argv[1:] if argv is None else argv
    try:
        opts = parse_args(args)
        session_id = validate_id(os.environ.get("OPENCODE_SESSION_ID"))
        role = validate_role(opts["role"])
    except ValueError as error:
        json.dump({"tool": TOOL, "error": str(error)}, sys.stderr)
        sys.stderr.write("\n")
        return session_budget.EXIT_INVALID
    reader = None
    profile = load_profile(opts["profile"])
    if opts["source"] in ("zai", "zai-5h"):
        import zai_quota
        if opts["profile"] is not None and profile is None:
            profile = {}  # A failed local profile must not be bypassed by remote evidence.
        reader = lambda: zai_quota.fetch(opts["timeout"],
                                         weekly_optional=opts["source"] == "zai-5h")
    report = collect(role, session_id, lambda path: api_get(path, opts["timeout"]),
                     profile=profile, provider=opts["provider"],
                     model=opts["model"], purpose=opts["purpose"], remote_reader=reader)
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return session_budget.EXIT_CODES[report["decision"]]


if __name__ == "__main__":
    sys.exit(main())
