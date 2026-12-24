# Staging model assignments — OpenCode V2 fragment

`staging-models.v2.fragment.json` declares the model and reasoning variant of each role on the staging stand. It implements the owner's decision of 2026-12-23 written down in `context/core/workflows/model-routing.md`.

It is a fragment on purpose:

- **Not auto-loaded.** OpenCode reads only `opencode.json(c)` and `.opencode/opencode.json(c)`; nothing here has such a name, and `config/` is not copied into staging builds. The live configuration is not touched.
- **Pointwise.** It holds only `agents.<id>.model` keys. Applying it means merging these keys into the staging `opencode.json`; nothing else is replaced.
- **Portable.** No paths, accounts or machine-specific data. `catalog.json` is a snapshot of model names and variants, `registry-ids.json` a snapshot of the agent IDs of the stand.

## Declared assignments

| Roles | Agent IDs | Model |
|---|---|---|
| Orchestrator | `core/openagent` | `zai-coding-plan/glm-5.4#high` |
| Base coder | `core/opencoder` | `zai-coding-plan/glm-5.3-flash#high` |
| Routine scouts | `subagents/core/contextscout`, `subagents/core/externalscout` | `zai-coding-plan/glm-5.3-flash#low` |
| Implementation, tests, build validation, docs | `subagents/code/coder-agent`, `subagents/code/test-engineer`, `subagents/code/build-agent`, `subagents/core/documentation`, `subagents/development/frontend-specialist` | `zai-coding-plan/glm-5.3-flash#high` |
| DevOps | `subagents/development/devops-specialist` | `zai-coding-plan/glm-5.3-flash#high`; escalation to `zai-coding-plan/glm-5.4#high` for complex work (see below) |
| Image analysis | `subagents/utils/image-specialist` | `zai-coding-plan/glm-5.3-flash#high` — conditional: image input of this model is not confirmed (see below) |
| Complex planning, system design, primary review | `subagents/core/task-manager`, `subagents/core/stage-orchestrator`, `subagents/planning/adr-manager`, `subagents/planning/architecture-analyzer`, `subagents/planning/contract-manager`, `subagents/planning/prioritization-engine`, `subagents/planning/story-mapper`, `subagents/system-builder/agent-generator`, `subagents/system-builder/command-creator`, `subagents/system-builder/context-organizer`, `subagents/system-builder/domain-analyzer`, `subagents/system-builder/workflow-designer`, `subagents/code/reviewer` | `zai-coding-plan/glm-5.4#high` |
| Final acceptance | `subagents/code/astra-reviewer` — declared in the agent file, not in the fragment | `openai/gpt-6.3-astra#high` |

Everything else is not assigned and inherits the parent's model: `batch-executor` (it only delegates), `context-manager`, `context-retriever`, `eval-runner`, `simple-responder`, the primary agents `meta/*`, `content/*`, `data/*`, `seo-*`, and the built-ins (including `build` and `plan`, which are not used).

Two rows carry a condition. Both are the owner's decisions of the closure round of 2026-12-23.

- **Escalation of the DevOps role.** The declared level is GLM-5.3-Flash `high`. Complex work — an infrastructure rewrite, a migration with a risk of data loss, a change of the deployment topology — is delegated with the explicit override `subagent(model="zai-coding-plan/glm-5.4#high", …)` and the reason in the prompt. That decision pre-approves this one escalation; any other override still needs the owner's request. The escalation is per task: the declared level does not change.
- **The image specialist role is conditional.** The saved catalog data (`catalog.json`) lists model names and variants only; it has no input-modality field, so image input of GLM-5.3-Flash is `unconfirmed`. Until a real image task on the stand proves that the model accepts images, the role must not be relied on for vision work. No vision probe was run for this fragment. `high` is the level the routing rules give to work that is not routine; the owner named the model, not the variant. When the stand confirms image input, set the status to `confirmed` in `catalog.json` and drop the word `conditional` from the table row — the tests require the two to agree.

## Choosing low, high or max for a task

A child session resolves its model in this order: an explicit tool override → the `model` of the selected agent, with its variant → the parent's model. A delegation never changes the parent's model.

| Need | Mechanism | Allowed when |
|---|---|---|
| Default level of a role | `agents.<id>.model` in this fragment | always — it is static |
| The orchestrator's own level | At launch: `opencode --model zai-coding-plan/glm-5.4#high` | the owner starts the session |
| Another level for one task, for example `#max` | `subagent(model="zai-coding-plan/glm-5.3-flash#max")` plus the reason written in the prompt | only on an explicit request of the owner |
| Changing the parent's model mid-session (`/model`, `/api/session/{id}/model`) | Not used | never |

Only the variants of the catalog snapshot exist: GLM-5.4 and GLM-5.3-Flash have `low`, `high`, `max` (no `medium`, no `fast`); Astra has `low` to `max`. An unknown variant is an error.

The final acceptance review is the read-only agent `agent/subagents/code/astra-reviewer.md`. Its model is intrinsic to the agent file, so the agent stays on Astra even without the fragment. `high` is the base level; for a risky change the orchestrator raises it through the explicit override and names the risk in the prompt. The diff is passed by the orchestrator (inline or as a patch file to read): the agent has no shell and cannot produce it.

## A declaration is not a runtime

- The fragment declares. That the stand loaded it is proven only on the stand, and which model a child session really used is visible only in that session. Neither is checked here: the tests verify structure, IDs and constraints offline, without a single model call.
- Selecting a primary agent by ID does not change the session model, so `core/openagent` and `core/opencoder` take effect when they are delegated to.
- When a model is unavailable the catalog silently picks the newest available one. An unavailable Astra therefore means no final acceptance: the status stays `review`.

## Applying to staging — gates

1. Merge the `agents.<id>.model` keys into the staging `opencode.json` and install the agent file. Never replace the file as a whole.
2. `GET /api/config` of the stand lists the entries — the declaration is loaded.
3. `GET /api/agent` still returns every listed agent with its own rules (the scouts keep deny-all first) — a partial `agents.<id>` entry must merge with the agent file, not replace it. **Blocker:** this merge behaviour is not verified; stop if a record lost its rules.
4. The registry lists `subagents/code/astra-reviewer` with `mode: subagent`.
5. The child session's model report equals the declared reference. This needs real model calls — the owner's decision.

The agent file sits in an auto-loaded directory: it registers the role in every stand built from this repository, and the role runs only when it is delegated to.

## What only a real V2 integration run can prove (next stage; not run here)

The tests are offline: they check the files, not OpenCode. Nothing of the following was run for this fragment. Each item is a gate of the next stage on the staging stand.

1. **Config load.** The staging `opencode.json` with the merged `agents.<id>.model` keys is accepted by the schema, and `GET /api/config` lists them (gate 2).
2. **Merge semantics.** `GET /api/agent` still returns each listed agent with the rules of its file: a partial `agents.<id>` entry merged with the file instead of replacing it (gate 3).
3. **Registry.** `subagents/code/astra-reviewer` is listed with `mode: subagent` (gate 4).
4. **Real model of a child session.** The session report names the declared `provider/model` and variant of a delegated agent, and the catalog fallback to the newest available model did not fire (gate 5).
5. **Permissions under the real engine.** For the Astra reviewer: deny-all first; `read`, `glob` allowed; `grep` denied — directory-wide content search cannot be constrained by name patterns; everything else denied; `*.env` unreadable. Plus symlink canonicalization and paths outside the project root for a deny-all agent.
6. **Image input of GLM-5.3-Flash.** One real image task of the image specialist on the stand; it changes the `unconfirmed` status.
7. **Availability of Astra** for the account. Without it there is no final acceptance.

## Known limitations and open questions

- The `agents.<id>.model` shape follows the V2 notes of 2026-12-23; the published schema was not re-fetched for this fragment (offline work). Gate 2 catches a rejected shape.
- A variant can come only from `model`: V2 preserves the agent `request` block but does not send it.
- The Astra reviewer's `read` is limited by action and by the `*.env` denies, not by directory — glob semantics for paths outside the project root were not verified, so no root restriction is expressed.
- Image input of GLM-5.3-Flash is not confirmed by the saved data: the assignment of the image specialist stays conditional until item 6 above is run.
- New files under `.opencode/` are hidden by the global gitignore; committing them needs `git add -f`.

## Tests

```sh
python3 -B -m unittest discover -s .opencode/config/models-staging -p 'test_*.py'
```

Expected: `OK`. `OAC_ROOT=<tree>` points the tests at another copy (the red run before applying, mutation copies).
