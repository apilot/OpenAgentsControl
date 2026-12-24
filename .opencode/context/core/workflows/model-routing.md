<!-- Context: workflows/model-routing | Priority: critical | Version: 1.3 | Updated: 2026-12-24 -->

# Model Routing and Acceptance Pipeline

**Purpose**: Rules for choosing an executor and a model for delegated work, and for the mandatory acceptance pipeline. These are orchestrator rules, not technical automation: model configuration, limits and usage control are set up separately.

## Quick Reference

**Default is GLM-first**: work goes to GLM unless a rule below says otherwise.

| Work | Route |
|------|-------|
| OpenAgent: coordination, questions, docs, simple tasks (1-3 files) | GLM-5.4, reasoning high (candidate) |
| OpenCoder: simple exploration, small edits, docs | GLM-5.3 Flash, reasoning low |
| OpenCoder: standard implementation with tests | GLM-5.3 Flash, reasoning high |
| OpenCoder: complex work (architecture, refactoring, migrations, data-loss risk) | GLM-5.4, reasoning high |
| OpenCoder: max reasoning | only with a stated reason in the prompt |

- **The OpenCoder profile follows the risk and complexity of the task, never the number of files.** Raise the profile for risk (data loss, security, payments, migrations) even when the diff is small.
- **GPT Sol**: only when a concrete expected benefit justifies its cost and keeps the Astra acceptance reserve intact. Not for small tasks. Not a pipeline stage. Not a replacement for Astra.
- **GPT Terra and GPT Luna**: reserve until measured; do not assign them.
- **Benefit and cost** are judged by observed metrics only, never by guesses.
- **Quotas of both subscriptions**: no fixed share between them. An unknown remaining quota is not available quota. No paid fallback.
- **Concurrency**: at most 2 workers at a time, and only one heavy GLM worker among them.
- **Fresh sessions**: every new assignment starts in a new session; a resumed session only finishes the same item.
- **No progress**: after 3 repeats without progress, stop and report to the owner.
- **MCP**: enable only the servers the task needs. Before a heavy run, preflight: tools reachable, quota known, checkpoint path set.
- **MCP lifecycle**: start with all servers disabled. Prefer project isolation. The global switch affects other sessions: use only with permission and exclusive access, never during another task. Link `mcp_profile.py` and `mcp_switch.py` alongside the budget scripts below. For an installed V2 JSON profile, preview `python3 -B "$HOME/.config/opencode/scripts/mcp_switch.py" --only context7` (substitute the required exact names); add `--apply` only after confirming the baseline is off. Check the effective tool list before use. After the task, including failures, verify ownership of the active set, run `python3 -B "$HOME/.config/opencode/scripts/mcp_switch.py" --off --apply` and verify disconnection. Project overrides may still enable servers. Never infer connectivity from a file write. If access is shared or the state has drifted, stop rather than disabling someone else's tools.

## Session Budget (technical control)

For Z.AI Coding Plan, use the owner's opt-in direct source instead of interpreting cache tokens as allowance:
`python3 -B "$HOME/.config/opencode/scripts/session_metrics.py" --role worker --provider zai-coding-plan --model glm-5.4 --source zai`.
Substitute the actual role and target model. Install `zai_quota.py` alongside the metrics scripts. Only use trusted scripts for this credentialed check. One HTTPS GET to `api.z.ai/api/monitor/usage/quota/limit`, no redirects or retries, using `ZAI_CODING_PLAN_API_KEY` then `ZAI_API_KEY` from the process environment. Never pass a key on the command line. This observed endpoint is not a guaranteed public contract.

Read `quota.windows` (`quota.remote.windows` with `--profile`): `5h`, `weekly`, `mcp`, percentages **used**, reset timestamps in epoch milliseconds. MCP is separate from model availability. Strict `--source zai` is the standing call: missing weekly data is unknown — check the subscription dashboard with the owner, never infer it from the five-hour window. `--source zai-5h` is opt-in only, on the owner's explicit word: when the five-hour window is valid and below 100 and the weekly record is genuinely absent from the response, the report keeps `weekly: null` and does not block; a damaged, duplicated or present-but-invalid weekly row, any exhausted model window, or an incomplete or contradictory schema still stays unknown or blocks. A verified exhausted model window blocks. With a personal profile both checks must pass. Local operational limits, context and step checks still apply independently; opt-in never bypasses them. No automatic provider switch.

Before a heavy run and at every acceptance, check the three independent scales: working context per session, steps per session by role, accumulated input / output / cache.read / cache.write tokens. A large token total is not a large context, and neither says how many steps a session has made.

- **Trusted paths only.** Run every script named here by absolute path, never by a relative one: a relative path resolves against the current directory, so the copy in whatever project is open would run. Global mode uses only the installed `"$HOME/.config/opencode/scripts/<name>.py"`; a missing installed script is a stop and a report to the owner, never a reason to fall back to a project copy. Local mode (before the install, or to try a change) uses only a checkout the owner names as trusted, spelled out in full: `python3 -B "<trusted-checkout>/.opencode/scripts/<name>.py"`. Keep `-B` and do not add `-I` or `-P`: a script run by path imports from the directory of that path, not from the current directory, and isolated mode drops even that directory, while `session_metrics.py` imports `provider_budget.py` and `session_budget.py` and `mcp_switch.py` imports `mcp_profile.py` from it.
- **Two tools, one job each.** Offline `python3 -B "$HOME/.config/opencode/scripts/session_budget.py"` (Python stdlib, metrics JSON on stdin, no network) judges the supplied rows without an implicit quota threshold. Live `python3 -B "$HOME/.config/opencode/scripts/session_metrics.py"` evaluates an explicit profile using local OpenCode data. The install plan (`install_plan.json`, `add`) links `session_budget.py`, `session_metrics.py` and its import dependency `provider_budget.py` from one checkout into `$HOME/.config/opencode/scripts/`; they are installed together because `session_metrics.py` imports the other two.
- **Heavy-run preflight is mandatory**: `python3 -B "$HOME/.config/opencode/scripts/session_metrics.py" --provider <ID> --model <ID> --profile <PATH> --role worker [--purpose final_review] [--timeout SEC]`. Exit `1` (band over or a quota rule blocks), `2` (invalid arguments) and `3` (insufficient evidence) forbid the launch; `0` is evidence for this decision, not a license — re-check at every acceptance.
- **Profiles are explicit and personal**: one JSON per provider, passed by path, never autoloaded; personal profiles stay outside the repo (for example `~/.config/opencode/budgets/<provider>.json` or `/tmp/opencode/<slug>/`). Bump `profile_version` on any change; `checked_on` is audit metadata, not a freshness rule. Synthetic example for shape only:

```json
{
  "schema_version": 1,
  "profile_version": 3,
  "providerID": "synthetic-provider",
  "source": "synthetic policy",
  "checked_on": "2023-12-31",
  "status": "active",
  "owner_confirmed": true,
  "rules": [
    {"id": "total", "models": "*", "metric": "cache.read+write", "window": {"kind": "rolling", "seconds": 300}, "warn": 60, "limit": 100, "reserve": 20}
  ]
}
```

  Quota windows are proven by exact `plan_queries` intervals matched against per-counter stats and unique model / variant identifiers. An unavailable stats source or window leaves the rule `unknown`, never zero; incomplete quota evidence outranks `ok/warn`; a proven over stays `1`.
- **Standard profile by default**: warn at 55K, stop at 100K of working context. **Extended (120K–200K)** only with a written justification and a model window that holds the extended limit after a 25% reserve; the tool never raises the profile by itself.
- **Stop lines**: context over — checkpoint and decompose (end the stage: compact or continue in a fresh session); steps over — checkpoint and hand the next item to a fresh session. Token totals carry no universal stop line: quota bands come only from the profile a run passes.
- **Unknown is not zero**: offline session rows need separate facts for context, role and steps. Live mode reads context and steps from the usage endpoint; the operator supplies the role. Report missing evidence as unknown. Keep reasoning tokens separate.
- **Lifetime is not interval usage**: never sum full session counters selected by last activity to estimate a five-hour window. A session can include earlier work. Use the live profile's exact `[from, to)` stats interval instead. If the interval cannot be verified, the quota is unknown. A local cache threshold is not a subscription balance.
- **Call and facts, no files in a foreign project**: offline metrics go on stdin (`opencode api get /api/session | …`); the operator facts (role, steps, context_used, window, profile, justification, budget) go in an optional JSON file outside the project — `/tmp/opencode/<slug>/facts.json` — or in one wrapper document on stdin (`{"metrics": …, "sessions": …}`) for offline replay.
- **Local sources**: the live CLI reads `GET /api/session/{id}` for lifetime counters and `GET /api/experimental/session/{id}/context/usage?includeText=false` for context and steps. For applicable quota windows it queries `GET /api/experimental/session/stats?from=<ms>&to=<ms>&tools=none`. Use only IDs and variants from `tools.opencode.models`; catalog entries do not prove connection or subscription rights. Avoid `/api/provider` and `/api/model` because responses may contain secrets.
- **No profile → ask the owner and wait for confirmation**: the owner supplies the profile, or delegates research of official provider data, or allows a safe public API if one exists, or the run is postponed.
- The tools only recommend. They do not compact, move or close sessions, switch providers or start runs, they do not replace DCP, and they never estimate the remaining subscription quota, cost or tariffs; metrics they cannot see are reported as unavailable, never guessed.

## Acceptance Pipeline (mandatory)

1. GLM implements and tests.
2. Reviewer on GLM-5.4 reviews.
3. GLM fixes and re-verifies.
4. Independent final acceptance by read-only Astra in a fresh session: only the task, the diff and the tests; reasoning level by risk.
5. Any fix after step 4 repeats the Astra acceptance.

Without an accepted Astra review the task status stays `review`, never `done`. There are no substitutes: missing quota, an unavailable model or an earlier "good enough" review do not skip step 4.

## Not in the Route

Built-in **Build** and **Plan** agents are not used. Do not confuse them with the **Build Agent** (type check and build validation), which stays an ordinary worker.
