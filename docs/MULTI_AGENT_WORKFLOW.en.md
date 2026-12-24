# Agent-Agnostic Multi-Agent Workflow

This guide defines a role and file interface for Codex, Antigravity, OpenCode, Claude Code, Cursor, Windsurf, Gemini CLI, Hermes, Aider, WorkBuddy, or another agent. The operator assigns roles and approves scope, routes, execution environment, and gate commands. Tool names do not determine task permissions.

## Roles and boundaries

- The planner submits a plan against the approved spec. The plan auditor records a verdict and exact findings without editing the plan.
- The executor changes files only in an isolated Git worktree and commits a candidate.
- The gate checks the locked spec digest, clean worktree, base-commit ancestry, approved commands, and binary diff.
- A final auditor uses a fresh session to review the spec, gate report, diff, and test output. The operator retains acceptance authority.
- Record agent_id, adapter_mode, model_hint, independence tier, and route verification status. Fail closed on missing or unverified routes.
- Put review verdicts in the first five lines of audit files. Record tool and provider identity accurately. A local test or desktop bridge alone does not establish cross-vendor independence.

## External artifacts and execution

Keep workflow artifacts in a private directory outside the target repository, with a unique job ID. Typical files are 00-control.json, 01-spec.md, 02-plan.md, 03-plan-audit.md, 04-gate-report.json, 04-diff.patch, and 05-final-audit.md.

Lock the spec SHA-256 and a full 40-character base commit. Record the plan digest and plan verdict. After explicit operator approval, implement and commit in the isolated worktree. Before running approved argv commands, check that the worktree is clean and the base commit is an ancestor of the candidate. Save the binary diff, digest, command results, logs, and test output.

Use separate circuit-breaker counters with these default limits: one plan revision, three gate failures per round, and two final-audit retries. Stop for human handling when any limit is reached. A changed requirement gets a new job ID linked to the superseded job. Hashes detect content drift but do not prove signer identity or prevent an account from changing both content and its digest record.

## Optional handoffctl relationship

An external sidecar owns workflow state, gate profiles, Git worktrees, candidate commits, and audit artifacts. Do not add these states to handoffctl ledger.sqlite3 schema v2. handoff_ref may hold an optional read-only association. The sidecar must run independently without handoffctl.

The operator may use existing handoffctl commands for bundles, submit, channel, receipt, and checkpoints when task-original verification is needed. handoffctl has no gate, route-check, or review-state command. A claimed job with an unknown result must be looked up by the original key. Preserve CLAIMED or UNKNOWN and do not dispatch it again under a new key.

For checkout or channel checkout, follow the documented POSIX constraints including a private parent, same mount, output outside state, no whitespace in paths, and no btrfs. Verify actual CLI output.

## Delivery

Provide base and candidate commits, clean-worktree output, changed-file list, diff, gate report, test results, route status, tool versions, and untested items. Keep private originals, ledgers, conversations, and credentials out of public archives. Public docs must pass the release allowlist and privacy-marker checks.

This guide defines collaboration boundaries. Use the independent sidecar repository documentation and tests for its actual commands and state transitions.
