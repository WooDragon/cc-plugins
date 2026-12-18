# github-collab

GitHub maintainer/collaborator workflow skill for Claude Code — teaches Claude how each role actually works once a repository is set up so that main is branch-protected and nothing lands without the maintainer's approval.

A **pure skill plugin** (no hooks, no scripts). Its core `SKILL.md` is a routing entry: role boundaries plus a module index. The detailed workflows live in `skills/github-collab/references/` and are loaded on demand, one module at a time, so a task pays only for the part it needs.

## Installation

```bash
# From marketplace
claude plugin marketplace add WooDragon/cc-plugins
claude plugin install github-collab@cc-plugins
```

## What it does

| Role | What the skill covers |
|------|------------------------|
| **Maintainer** | Agreeing the issue boundary before anyone starts — whoever filed it — with the issue body as the single source of truth and assignment as the go signal, triaging incoming PRs (CI first, then code), delegating first-pass review to AI while owning the accept/reject call, `Request changes` vs. comment, merging with squash + delete-branch, and the `--admin` bypass needed to merge your own PR (GitHub forbids self-approval) |
| **Collaborator** | Claiming an assigned issue or filing your own (writing the acceptance criteria into the body yourself, and waiting for the assignment rather than self-assigning), same-repo branch vs. fork (token scope and first-time-contributor gotchas), what a PR body should contain, diagnosing your own CI failures, responding to review comments line by line, and why `BLOCKED` / `REVIEW_REQUIRED` is expected — not a permission bug |
| **Friction lookup** | A symptom → root cause → who-fixes-it table for the ways a PR gets stuck: red CI, a check stuck pending forever, unresolved review threads, a stale branch, unmatched CODEOWNERS |
| **Repo setup (appendix only)** | Personal-account permission granularity vs. organizations, a copy-pasteable branch protection payload, four traps (`enforce_admins` deadlock on single-maintainer repos, conditional-job required checks that never resolve, CODEOWNERS needing to land on the default branch first, and the `paths-ignore` vs. required-check tradeoff), and repo maintenance defaults: auto-delete merged head branches and never use GitHub-hosted macOS runners |
| **Issue governance** | Bulk-cleaning open issues: verifying whether the stated goal is actually met (not whether a commit cites the issue number), FIXED / PARTIAL / OPEN / STALE verdicts with `completed` and `not planned` kept apart, telling the same defect from a neighboring change, migration and relocation checks, the three kinds of issue that should not linger, upstream-rooted issues, and cleanup discipline (per-issue evidence comments, never overwriting an author's body, no auto-linking external issue references) |

It deliberately points to the `pr-review` skill for AI review backends/commands rather than duplicating them, and does not cover GitHub Enterprise org migration runbooks or non-GitHub platforms (CODEOWNERS, `enforce_admins`, and required status checks are GitHub-specific concepts).

## Triggering

Activation is purely semantic — the skill's `description` covers both roles' phrasing: "how do I handle a collaborator's PR" / "how do I assign work to a collaborator" as well as "how do I open a PR against this repo" / "how do I respond to review feedback" / "my PR shows BLOCKED and won't merge", plus issue cleanup phrasing such as "how do I check whether these old issues are already fixed before closing them". No hook, no manual invocation required.

**Why no hook?** None of the steps in either workflow — opening a branch, pushing a PR, responding to review — produces a decidable tool-level signal. A `PreToolUse` matcher sees the tool name, not the intent, and gating high-frequency Bash/git calls would cost more than it catches. Semantic matching leaves the judgment to the model that reads the description every turn.

## Skill: github-collab

The plugin bundles one skill (`skills/github-collab/SKILL.md`). It is the routing core: role boundaries and a module index. Five modules under `skills/github-collab/references/` hold the detailed content, and a task reads only the ones it needs:

| Module | Loaded when |
|--------|-------------|
| `maintainer-workflow.md` | You are the maintainer: issue boundary, PR triage, review, merge |
| `collaborator-workflow.md` | You are a collaborator: claiming issues, branch vs. fork, PR body, CI and review responses |
| `friction-lookup.md` | A PR is stuck: symptom → root cause → who fixes it |
| `repo-setup.md` | One-time repo configuration: permission granularity, branch protection template, four traps, maintenance baseline |
| `issue-governance.md` | Verifying and bulk-closing open issues |
