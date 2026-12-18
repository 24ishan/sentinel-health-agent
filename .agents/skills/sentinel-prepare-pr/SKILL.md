---
name: sentinel-prepare-pr
description: Draft a Sentinel Git checkpoint, pull request description or both from scoped changes and verification evidence. Preparation only.
---

# Prepare a checkpoint or PR

Follow [AGENTS.md](../../../AGENTS.md) and consult [project state](../../../docs/PROJECT_STATE.md).
Keep preparation read-only. Return the requested deliverables and any unresolved
documentation findings. Propose state-changing commands only. Never edit files,
stage, commit, push, open a PR, edit a PR or merge it.

## Establish the evidence

- Inspect branch, HEAD, Git status, staged and unstaged diffs, and relevant
  untracked paths. Flag unrelated changes, sensitive files and mixed hunks.
- Distinguish committed work from local edits and identify what is known to
  be pushed. Do not assume ChatGPT or a remote reviewer can see local files.
- Match verification evidence to the change scope and revision. Separate local
  results from hosted checks. Flag stale, missing or failed checks explicitly.
- Preparation does not authorize running tests, starting infrastructure,
  changing branches or publishing anything.

## Check documentation for every request

- Compare the actual checkpoint or full PR diff with affected README sections,
  subsystem contracts, examples, project state, instructions and skills.
  Check for missing updates, contradictory claims and stale links. Unaffected
  documentation needs no change.
- Check merge claims against Git history and hosted checks against the matching
  revision and event. Distinguish local tests, CI, activation and deployment.
  Flag planned work described as complete and any lost evidence limitations.
- Report unresolved issues with file references, the conflicting or missing
  evidence and a proposed correction. Withhold a PR readiness recommendation
  until the documentation issues are resolved. A provisional draft is allowed.

## Checkpoint only

- Propose a coherent set of files and a concise commit message that captures
  the change and its purpose. Identify anything to leave out.
- Give exact, shell-quoted `git add --` commands for reviewed paths only.
  Use `git add -p --` for separable tracked hunks and describe which to select.
  Avoid blanket staging. Flag unrelated staged content before proposing a commit.
- Include `git diff --cached --check` and `git diff --cached` as review steps.
  If nothing needs staging, say so.

## PR only

- Confirm the intended base and head. Inspect the branch commits and the full
  merge-base diff against the target, including earlier checkpoints.
- If the base is unavailable or stale, label the draft provisional.
  Identify unpublished changes separately from the current PR contents.
- Draft a title and ready-to-paste Markdown description covering motivation,
  scope, verification, limitations and any migration or rollout implications.
  Omit unsupported claims and unrelated work.

## Combined preparation

For combined requests, follow both the “Checkpoint only” and “PR only” procedures in full.
Give the checkpoint first, then the PR draft. Label any proposed local changes
included in the draft as pending publication. Do not repeat verification details.
