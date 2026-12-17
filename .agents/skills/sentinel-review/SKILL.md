---
name: sentinel-review
description: Review a Sentinel diff, commit or pull request for actionable defects and test gaps. Use for read-only review requests.
---

# Review a change

Follow [AGENTS.md](../../../AGENTS.md) and consult [project state](../../../docs/PROJECT_STATE.md).
Keep the review read-only. Never apply fixes, stage files or post comments.

## Establish scope

- Identify the requested files, working tree, staged changes, commit or PR range.
- For a working-tree review, check staged and unstaged diffs separately.
  Inspect relevant untracked source files because ordinary diffs omit them.
- For a PR, compare its head to the merge base with its actual target branch.
  Keep local edits separate. State any uncertainty about available revisions.
- Read only the surrounding callers, contracts and tests needed to assess impact.
  Separate pre-existing issues from regressions introduced by the change.

## Assess impact

- Trace changed inputs through success, error and cancellation paths.
- Prioritize correctness, security boundaries, data loss, reliability and
  compatibility with existing callers and persisted records.
- For delivery changes, check what becomes durable before acknowledgment,
  what a replay can repeat and how ownership changes affect pending work.
- For enrichment changes, check lease ownership, concurrent updates and retries.
- Identify missing tests by naming the scenario and observable failure.
  Avoid style preferences and unrelated redesign suggestions.

## Report findings first

Order findings by severity. Use high for serious security, data loss or outage
risks, medium for functional regressions and low for limited-impact issues.
For each finding give a file and line reference, triggering condition, impact
and a focused correction or regression test.

Label a defect confirmed only when the available evidence establishes it.
List potential risks separately with the assumption or evidence needed to
resolve them. If no actionable defects are found, say so and identify coverage
limits. Distinguish inspected tests from tests actually executed.
