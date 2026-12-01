---
name: supervise-aiand-opencode
description: Run and supervise OpenCode implementation with an existing ai& organization balance. Use for unattended coding, scoped retries after a stalled session, or separating coding usage from application and AMD deployment verification.
---

# Supervise OpenCode on ai&

## Work in this repository

Read [the parallel implementation plan](../../../PARALLEL_PLAN.md) for the lane's branch, file ownership, and acceptance checks. Use a separate checkout or worktree for each lane and start OpenCode in that directory. If this skill is already loaded in the lane's OpenCode session, work in that session. The CLI commands below are for the teammate or coordinator who is starting or supervising a run.

Use the supplied dummy data and mocked model responses for lane tests. Route live application benchmarks through the designated inference owner. After successful tests, commit and immediately push the lane branch. The integrator pushes the tested merge to `main`. [Repository workflow](../../../AGENTS.md)

## Confirm the active provider

Check `aiand opencode status`, `opencode --version`, `opencode run --help`, and `opencode models`. OpenCode 2.4.3 lists all models with `opencode models`, so filter locally for `^aiand/`. A configured provider and a catalog entry do not establish that inference works.

On ai& CLI 0.8.0, `aiand key export --for https://api.aiand.com` returns the active key. Pipe it directly into a process that reads stdin and passes the key in the authorization header to the official `GET https://api.aiand.com/billing/balance`. Print only `balance` and `currency`. This endpoint reports the active key's organization and the settled ledger, which can lag recent requests. Never display the key or place it in a command argument. Check the balance before starting and after paid runs when the user commits a credit budget. OpenCode 2.4.3 has no per-run cost cap. [ai& Balance API](https://docs.aiand.com/billing/balance/)

## Run scoped implementation

Run from the intended checkout. Give the agent concrete write ownership, acceptance tests, and the available test interpreter. Use `opencode run --model 'aiand/<catalog-id>' --title '<task>' '<prompt>'`. Append `#<variant>` only if the local OpenCode model catalog exposes it. For example, `opencode api GET /api/model` exposed `low`, `high`, and `max` for `aiand/moonshotai/kimi-k3.1-pro` during verification. `--auto` approves requests unless explicitly denied. Use it only within the authorized execution scope. [OpenCode CLI](https://opencode.ai/docs/cli/commands/) · [OpenCode permissions](https://opencode.ai/docs/permissions/)

Observe terminal output, checkout diffs, and `opencode api session.active`. The project-scoped `opencode session list` can omit a running session. Match the active session to the intended title and directory before steering or interrupting it. When a run repeatedly spends time reading context without editing, use a smaller write scope and a supported lower reasoning variant if it fits the task. Independent parallel runs need non-overlapping file ownership and agreed interfaces.

Pass a targeted correction between model calls through OpenCode 2.4.3 with `opencode api session.prompt --param sessionID=<id> --data '<json>'`. Build the JSON as `{"text": "<correction>", "delivery": "steer"}` and shell-quote it. If a run has stalled, interrupt the matching session with `opencode api session.interrupt --param sessionID=<id>` and verify the checkout before starting a replacement against the same files. Verify settled usage again even after interruption. An interrupted request may have a charge. [OpenCode API](https://opencode.ai/docs/api)

## Verify the result

Review and test the resulting files through the application's normal entry point. Track coding-tool usage separately from application model tests. `aiand logs --json` may include key metadata, so filter to status, model, token counts, request ID, duration, and cost before displaying it. A successful public ai& API response proves that the selected model responded through ai&. AMD execution requires evidence for the assigned deployment, such as deployment metadata or organizer confirmation tied to the tested endpoint. [ai& Request Logs](https://docs.aiand.com/analytics/logs/) · [ai& Response Headers](https://docs.aiand.com/reference/response-headers/)
