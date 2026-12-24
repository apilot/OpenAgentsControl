#!/usr/bin/env python3
"""Session budget control for OpenCode V2 orchestrator sessions.

Reads session metrics as JSON on stdin and judges three independent scales:

* working context per session — tokens held in the model window,
* steps per session by role,
* accumulated input, output, cache.read and cache.write tokens.

The metrics come from ``GET /api/session``: rows with ``id`` and ``tokens``.
They carry no working-context size, role or step count, so the operator
supplies those facts per session. Whatever is missing is reported as
``unknown``, never as zero. Reasoning tokens are shown on their own and are
never added to output or to any sum: a provider may already count them in
output, and the metrics do not say.

The verdict is a recommendation for the orchestrator. The tool does not
compact, move or close sessions, it does not replace DCP, and it never
estimates the subscription remainder, cost or tariffs.

Usage, by the absolute path of a checkout the owner trusts, never by a path
relative to the working directory::

    opencode api get /api/session | python3 -B "<trusted-checkout>/.opencode/scripts/session_budget.py" /tmp/opencode/<slug>/facts.json
    python3 -B "<trusted-checkout>/.opencode/scripts/session_budget.py" < input.json

Global use: the install plan (``install_plan.json``, ``add``) links the script
into the config directory once, like ``token-stats.py``. Every project then
calls it by that absolute path, without a local copy, without falling back to
one when the installed script is missing, and without creating files there::

    opencode api get /api/session | python3 -B "$HOME/.config/opencode/scripts/session_budget.py" /tmp/opencode/<slug>/facts.json

The metrics on stdin are the rows of the scope: one ``GET /api/session``
page, the merged pages of the last hours, or one wrapper document that
carries everything (offline replay). The tool judges exactly the rows it
receives. It has no time field, so a sample of unknown span is not a
5-hour figure.

The optional ``facts.json`` carries every wrapper field except ``metrics``:
``sessions`` (``role``, ``steps``, ``context_used`` per session id), ``window``
(model context window in tokens), ``profile`` (``standard`` or ``extended``),
``justification`` and ``budget`` (an override of DEFAULTS). It may live
anywhere outside the project, for example ``/tmp/opencode/<slug>/facts.json``.

Rows are unique per session id: when the scope carries a row twice, the
last one wins. Accumulated counters are informational unless an explicit
snapshot budget is configured. A configured cache total remains unknown if
cache.write is missing, unless the known part alone reaches the limit.
Use session_metrics.py for an exact-window provider profile assessment.

Exit codes: 0 no scale is over, 1 a scale is over, 2 invalid input or
budget, 3 nothing could be judged.
"""
import copy
import json
import math
import sys

TOOL = "session-budget"
OK, WARN, OVER, UNKNOWN = "ok", "warn", "over", "unknown"
RANK = {OK: 0, WARN: 1, OVER: 2}
EXIT_CODES = {OK: 0, WARN: 0, OVER: 1, UNKNOWN: 3}
EXIT_INVALID = 2
ROLES = ("lead", "docs", "review", "orchestrator", "worker")
PROFILES = ("standard", "extended")
TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write", "reasoning")
TOKEN_NAMES = TOKEN_FIELDS + ("cache_total",)
WRAPPER_KEYS = ("metrics", "sessions", "window", "profile", "justification", "budget")
FACT_KEYS = ("role", "steps", "context_used", "reasoning")
NOT_MEASURED = ("subscription remaining", "cost and tariffs", "time window of the scope")

# The owner's standing numbers. Every band is {"warn": first signal, "limit": stop line}.
DEFAULTS = {
    "context": {
        "standard": {"warn": 55_000, "limit": 100_000},
        "extended": {"warn": 120_000, "limit": 200_000},
        "reserve_ratio": 0.25,
    },
    "steps": {
        "lead": {"warn": 25, "limit": 30},
        "docs": {"warn": 12, "limit": 18},
        "review": {"warn": 15, "limit": 18},
        "orchestrator": {"warn": 50, "limit": 70},
        "worker": {"warn": 50, "limit": 70},
    },
    "tokens": {"scope": {}, "roles": {}},
}

FOLLOW_UPS = {
    "context": {
        WARN: "checkpoint at the end of the current block",
        OVER: "checkpoint now; decompose: end the stage, compact or continue in a fresh session",
    },
    "steps": {
        WARN: "checkpoint at the end of the current block",
        OVER: "checkpoint now; hand the next item to a fresh session",
    },
    "tokens": {
        WARN: "report to the owner before the next launch",
        OVER: "no new launches; report the configured snapshot threshold to the owner",
    },
}


def worst(statuses):
    """Return the worst known status; an unknown never masks a known one."""
    known = [status for status in statuses if status in RANK]
    return max(known, key=RANK.get, default=UNKNOWN)


def count(value, what):
    """Return value as a non-negative integer, or None when it is missing."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{what} must be a non-negative integer or null, got {value!r}")
    return value


def empty_if_absent(value):
    """Return value, or {} when the key is absent or null; other falsy values are rejected."""
    return {} if value is None else value


def mapping(value, what):
    """Return value when it is an object, otherwise reject it."""
    if not isinstance(value, dict):
        raise ValueError(f"{what} must be an object, got {type(value).__name__}")
    return value


def reject_unknown_keys(value, keys, what):
    """Reject an object that carries keys outside keys."""
    extra = sorted(set(value) - set(keys))
    if extra:
        raise ValueError(f"{what}: unknown keys {extra}")


def merge(base, override):
    """Return a new mapping with override applied over base; neither argument is touched."""
    if not (isinstance(base, dict) and isinstance(override, dict)):
        return copy.deepcopy(override)
    merged = {key: copy.deepcopy(value) for key, value in base.items()}
    for key, value in override.items():
        merged[key] = merge(base[key], value) if key in base else copy.deepcopy(value)
    return merged


def validate_pair(pair, what):
    """Check one warn/limit pair of the budget."""
    pair = mapping(pair, what)
    if set(pair) != {"warn", "limit"}:
        raise ValueError(f"{what}: must have exactly the keys warn and limit")
    warn = count(pair["warn"], f"{what}.warn")
    limit = count(pair["limit"], f"{what}.limit")
    if not limit:
        raise ValueError(f"{what}.limit must be a positive integer")
    if warn is not None and warn > limit:
        raise ValueError(f"{what}.warn must not exceed {what}.limit")


def validate_named(named, what):
    """Check a map of token budgets: known token names only, each a valid pair."""
    named = mapping(named, what)
    reject_unknown_keys(named, TOKEN_NAMES, what)
    for name, pair in named.items():
        validate_pair(pair, f"{what}.{name}")


def validate_budget(budget):
    """Reject a merged budget that is not well formed."""
    budget = mapping(budget, "budget")
    reject_unknown_keys(budget, ("context", "steps", "tokens"), "budget")
    context = mapping(budget["context"], "context")
    reject_unknown_keys(context, (*PROFILES, "reserve_ratio"), "context")
    ratio = context["reserve_ratio"]
    if isinstance(ratio, bool) or not isinstance(ratio, (int, float)) or not 0 <= ratio < 1:
        raise ValueError("context.reserve_ratio must be a number in [0, 1)")
    steps = mapping(budget["steps"], "steps")
    reject_unknown_keys(steps, ROLES, "steps")
    if set(steps) != set(ROLES):
        raise ValueError(f"steps must define a band for every role {ROLES}")
    tokens = mapping(budget["tokens"], "tokens")
    reject_unknown_keys(tokens, ("scope", "roles"), "tokens")
    roles = mapping(tokens["roles"], "tokens.roles")
    reject_unknown_keys(roles, ROLES, "tokens.roles")
    for name in PROFILES:
        validate_pair(context[name], f"context.{name}")
    for role in ROLES:
        validate_pair(steps[role], f"steps.{role}")
    validate_named(tokens["scope"], "tokens.scope")
    for role, named in roles.items():
        validate_named(named, f"tokens.roles.{role}")


def token_fields(row):
    """Return the token counters of one metrics row; an absent counter is None."""
    tokens = mapping(empty_if_absent(row.get("tokens")), f"tokens of session {row.get('id')!r}")
    cache = mapping(empty_if_absent(tokens.get("cache")), "tokens.cache")
    values = {
        "input": tokens.get("input"),
        "output": tokens.get("output"),
        "cache_read": cache.get("read"),
        "cache_write": cache.get("write"),
        "reasoning": tokens.get("reasoning"),
    }
    return {name: count(value, f"tokens.{name}") for name, value in values.items()}


def token_terms(fields):
    """Return the terms of every token budget for one row or session."""
    terms = {name: [fields[name]] for name in TOKEN_FIELDS}
    terms["cache_total"] = [fields["cache_read"], fields["cache_write"]]
    return terms


def judge(value, warn, limit):
    """Judge one value, known or missing, against its warn and limit thresholds."""
    if value is None:
        return UNKNOWN
    if value >= limit:
        return OVER
    if warn is not None and value >= warn:
        return WARN
    return OK


def judge_sum(terms, warn, limit):
    """Judge a sum of terms: unknown while a term is missing, unless the known part is over."""
    if not terms:
        return UNKNOWN
    known = sum(term for term in terms if term is not None)
    if known >= limit:
        return OVER
    return UNKNOWN if any(term is None for term in terms) else judge(known, warn, limit)


def context_band(window, profile, budget):
    """Return the effective context thresholds for a model window of the given size."""
    band = budget[profile]
    warn, limit = band["warn"], band["limit"]
    reserve = usable = None
    if window is not None:
        reserve = math.ceil(window * budget["reserve_ratio"])
        usable = window - reserve
        limit = min(limit, usable)
        warn = None if warn is None else min(warn, limit * warn // band["limit"])
    return {"warn": warn, "limit": limit, "reserve": reserve, "usable": usable}


def admit_extended(profile, justification, window, budget):
    """Admit the extended profile only with a justification and a window that holds its limit."""
    admission = {"requested": profile == "extended", "accepted": False, "reasons": []}
    if not admission["requested"]:
        return "standard", admission
    reasons = []
    if not justification.strip():
        reasons.append("no justification given")
    if window is None:
        reasons.append("model window unknown")
    elif context_band(window, "extended", budget)["usable"] < budget["extended"]["limit"]:
        reasons.append(f"usable window below the extended limit {budget['extended']['limit']}")
    if reasons:
        admission["reasons"] = reasons
        return "standard", admission
    admission["accepted"] = True
    return "extended", admission


def load_rows(value):
    """Return one row per session id from a list, a page object, or nothing.

    The last row of an id wins, so a scope that carries a session twice counts it once.
    """
    if value is None:
        return []
    if isinstance(value, dict):
        value = value.get("data")
    if not isinstance(value, list):
        raise ValueError("metrics must be a list of session rows or a page object with data")
    rows = {}
    for index, row in enumerate(value):
        row = mapping(row, f"metrics[{index}]")
        if "id" not in row:
            raise ValueError(f"metrics[{index}]: session row without id")
        if not isinstance(row["id"], str) or not row["id"]:
            raise ValueError(f"metrics[{index}]: session id must be a non-empty string")
        token_fields(row)
        rows[row["id"]] = row
    return list(rows.values())


def load_sessions(value):
    """Return the operator facts per session; missing numbers stay None."""
    sessions = {}
    for sid, facts in mapping(empty_if_absent(value), "sessions").items():
        facts = mapping(facts, f"sessions[{sid}]")
        reject_unknown_keys(facts, FACT_KEYS, f"sessions[{sid}]")
        role = facts.get("role")
        if role is not None and role not in ROLES:
            raise ValueError(f"sessions[{sid}]: unknown role {role!r}")
        numbers = {key: count(facts.get(key), f"sessions[{sid}].{key}") for key in FACT_KEYS[1:]}
        sessions[sid] = {"role": role, **numbers}
    return sessions


def normalize(doc):
    """Turn any accepted input shape into rows, session facts and settings."""
    if isinstance(doc, list) or (isinstance(doc, dict) and "data" in doc):
        doc = {"metrics": doc}
    doc = mapping(doc, "input")
    reject_unknown_keys(doc, WRAPPER_KEYS, "input")
    profile = "standard" if doc.get("profile") is None else doc["profile"]
    if profile not in PROFILES:
        raise ValueError(f"profile must be one of {PROFILES}, got {profile!r}")
    justification = "" if doc.get("justification") is None else doc["justification"]
    if not isinstance(justification, str):
        raise ValueError("justification must be a string")
    budget = merge(DEFAULTS, mapping(empty_if_absent(doc.get("budget")), "budget"))
    validate_budget(budget)
    return {
        "rows": load_rows(doc.get("metrics")),
        "sessions": load_sessions(doc.get("sessions")),
        "window": count(doc.get("window"), "window"),
        "profile": profile,
        "justification": justification,
        "budget": budget,
    }


def follow_up(label, scale, status):
    """Return the action line owed for a status, or None when nothing is due."""
    text = FOLLOW_UPS[scale].get(status)
    return f"{label} {status}: {text}" if text else None


def collect(scale, action=None, gap=None):
    """Append an action line and an unknown line to a scale when they exist."""
    if action is not None:
        scale["actions"].append(action)
    if gap is not None:
        scale["unknown"].append(gap)


def new_scale(**parts):
    """Start a scale report with its own action and unknown lists."""
    return {"status": UNKNOWN, "actions": [], "unknown": [], **parts}


def judge_context(sessions, band):
    """Judge the working context of every session against the effective band."""
    scale = new_scale(sessions={})
    collect(scale, gap=None if sessions else "context: no sessions supplied")
    for sid, facts in sessions.items():
        used = facts["context_used"]
        status = judge(used, band["warn"], band["limit"])
        scale["sessions"][sid] = {"used": used, "status": status}
        collect(
            scale,
            follow_up(f"context[{sid}]", "context", status),
            None if used is not None else f"context[{sid}]: context_used not supplied",
        )
    scale["status"] = worst(entry["status"] for entry in scale["sessions"].values())
    return scale


def judge_steps(sessions, bands):
    """Judge the steps of every session against the band of its role."""
    scale = new_scale(sessions={})
    collect(scale, gap=None if sessions else "steps: no sessions supplied")
    for sid, facts in sessions.items():
        role, steps = facts["role"], facts["steps"]
        band = bands.get(role, {"warn": None, "limit": None})
        status = judge(steps, band["warn"], band["limit"]) if role else UNKNOWN
        scale["sessions"][sid] = {"role": role, "steps": steps, **band, "status": status}
        gap = None
        if role is None:
            gap = f"steps[{sid}]: role not supplied"
        elif steps is None:
            gap = f"steps[{sid}]: steps not supplied"
        collect(scale, follow_up(f"steps[{sid}]", "steps", status), gap)
    scale["status"] = worst(entry["status"] for entry in scale["sessions"].values())
    return scale


def session_fields(row_fields, fact):
    """Return a session's counters: metrics first, the operator's reasoning only as a filler."""
    if row_fields is None:
        return dict.fromkeys(TOKEN_FIELDS)
    if row_fields["reasoning"] is None and fact.get("reasoning") is not None:
        return {**row_fields, "reasoning": fact["reasoning"]}
    return row_fields


def named_budgets(terms, named):
    """Judge every configured token budget against its terms."""
    budgets = {}
    for name, pair in named.items():
        listed = terms.get(name, [])
        known = sum(term for term in listed if term is not None)
        used = None if not listed or None in listed else known
        status = judge_sum(listed, pair["warn"], pair["limit"])
        budgets[name] = {"used": used, "known": known if listed else None, **pair, "status": status}
    return budgets


def collect_budgets(scale, label, budgets):
    """Attach the verdicts of token budgets to a scale: actions owed and facts missing."""
    for name, entry in budgets.items():
        gap = None if entry["used"] is not None else f"{label}.{name}: incomplete, known part {entry['known']}"
        collect(scale, follow_up(f"{label}.{name}", "tokens", entry["status"]), gap)


def judge_tokens(rows, sessions, budget):
    """Judge the accumulated tokens: the scope total and the opt-in budgets of each role."""
    scale = new_scale(scope={"rows": len(rows)}, sessions={})
    by_id = {row["id"]: token_fields(row) for row in rows}
    scope_terms = {}
    for sid, fields in by_id.items():
        for name, terms in token_terms(fields).items():
            scope_terms.setdefault(name, []).extend(terms)
        for name in TOKEN_FIELDS:
            collect(scale, gap=None if fields[name] is not None else f"tokens[{sid}].{name}: not reported")
    for sid in sorted(set(sessions) | set(by_id)):
        fact = sessions.get(sid, {})
        fields = session_fields(by_id.get(sid), fact)
        role = fact.get("role")
        named = budget["roles"].get(role, {}) if role else {}
        budgets = named_budgets(token_terms(fields), named)
        scale["sessions"][sid] = {"role": role, **fields, "budgets": budgets}
        collect_budgets(scale, f"tokens[{sid}]", budgets)
        collect(scale, gap=None if sid in by_id else f"tokens[{sid}]: no metrics row supplied")
    collect(scale, gap=None if rows else "tokens: no session rows supplied")
    scope_budgets = named_budgets(scope_terms, budget["scope"])
    scale["scope"]["budgets"] = scope_budgets
    collect_budgets(scale, "tokens.scope", scope_budgets)
    statuses = [entry["status"] for entry in scope_budgets.values()]
    statuses += [entry["status"] for item in scale["sessions"].values() for entry in item["budgets"].values()]
    scale["status"] = worst(statuses)
    return scale


def evaluate(doc, *, anonymize=False):
    """Judge the three scales of an input document and build the report."""
    facts = normalize(doc)
    sessions, rows, budget = facts["sessions"], facts["rows"], facts["budget"]
    if anonymize:
        ids = sorted(set(sessions) | {row["id"] for row in rows})
        labels = {sid: f"session-{index}" for index, sid in enumerate(ids, 1)}
        sessions = {labels[sid]: fact for sid, fact in sessions.items()}
        rows = [{**row, "id": labels[row["id"]]} for row in rows]
    profile, admission = admit_extended(facts["profile"], facts["justification"], facts["window"], budget["context"])
    band = context_band(facts["window"], profile, budget["context"])
    scales = (
        judge_context(sessions, band),
        judge_steps(sessions, budget["steps"]),
        judge_tokens(rows, sessions, budget["tokens"]),
    )
    actions = [line for scale in scales for line in scale.pop("actions")]
    unknown = [line for scale in scales for line in scale.pop("unknown")]
    return {
        "tool": TOOL,
        "decision": worst(scale["status"] for scale in scales),
        "context": {
            **scales[0],
            "profile": profile,
            "extended": admission,
            "window": facts["window"],
            **band,
        },
        "steps": scales[1],
        "tokens": scales[2],
        "actions": list(dict.fromkeys(actions)),
        "unknown": list(dict.fromkeys(unknown)),
        "not_measured": list(NOT_MEASURED),
    }


def load_input(stream, args):
    """Read stdin; with a facts file path in args the file supplies everything but metrics."""
    if len(args) > 1:
        raise ValueError("usage: session_budget.py [facts.json] < metrics")
    doc = json.load(stream)
    if not args:
        return doc
    with open(args[0], encoding="utf-8") as handle:
        facts = mapping(json.load(handle), "facts file")
    if "metrics" in facts or (isinstance(doc, dict) and "metrics" in doc):
        raise ValueError("with a facts file the metrics come from stdin; the file must not carry metrics")
    return {**facts, "metrics": doc}


def main(argv=None):
    """Run the command line: JSON in on stdin, report JSON out, exit code as documented."""
    args = sys.argv[1:] if argv is None else argv
    try:
        report = evaluate(load_input(sys.stdin, args), anonymize=True)
    except (ValueError, OSError, OverflowError, RecursionError):
        json.dump({"tool": TOOL, "error": "invalid or unreadable budget input"}, sys.stderr)
        sys.stderr.write("\n")
        return EXIT_INVALID
    json.dump(report, sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")
    return EXIT_CODES[report["decision"]]


if __name__ == "__main__":
    sys.exit(main())
