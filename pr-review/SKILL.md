---
name: pr-review
description: Review open GitHub pull requests the way Greptile does and post the result on the PR, with a 1-5 confidence score, a summary comment, and inline P0/P1/P2 comments. Use when Mason asks an agent (usually Codex) to "review the open PRs", "review PR 25", "give it a Greptile-style review", or "score this PR 1 to 5". Read-only on code; it only posts comments.
---

# PR review

Review pull requests and post findings to GitHub in Greptile's shape: one
summary comment that carries a **Confidence Score: N/5**, and one review whose
inline comments are tagged P0, P1, or P2. The review reads the code and posts
comments. It never edits, pushes, approves, requests changes, or merges.

The review covers three axes. **Correctness** finds bugs and leads the
review. **Standards** and **Spec** come from Matt Pocock's `code-review`
skill (`npx skills add mattpocock/skills -s code-review`). Report them
separately and never let one hide another.

## Inputs

- `repo`: `OWNER/NAME`. Infer it from the current checkout's `origin` when
  omitted.
- PR numbers, or "all open" (the default). Skip drafts unless asked.
- `--force`: review again even when the head commit was already reviewed.

## 1. Pick the PRs

```bash
gh pr list --repo OWNER/NAME --state open --json number,title,isDraft,headRefOid,baseRefName
python <skill-dir>/scripts/post_review.py --repo OWNER/NAME --pr N --last-reviewed
```

Skip a PR when `reviewed_sha` equals `headRefOid`, unless `--force` is set.
When the PR has new commits since `reviewed_sha`, focus on
`git diff <reviewed_sha>..<head>` but score the whole PR again.

## 2. Check out the PR without touching anyone's work

Never switch a shared checkout or another task's worktree. Use a detached
worktree in a temp or scratch folder:

```bash
git -C <repo-checkout> fetch origin pull/N/head:refs/remotes/origin/pr/N <base>
git -C <repo-checkout> worktree add --detach <scratch>/pr-N refs/remotes/origin/pr/N
cd <scratch>/pr-N
HEAD_SHA=$(git rev-parse HEAD)          # must equal the PR's headRefOid
git diff origin/<base>...HEAD           # three dots: against the merge-base
git log origin/<base>..HEAD --oneline
```

Remove the worktree when the PR is done (`git worktree remove --force`).

## 3. Gather context

- PR title, body, and linked issues (`Closes #12`, `Fixes #12`). Read each
  linked issue: it is the spec. Also look for a matching spec under `docs/`,
  `specs/`, or a PRD the PR edits. If nothing exists, the Spec axis reports
  "no spec available".
- Standards sources: `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`,
  `CODING_STANDARDS.md`, `docs/` style guides, and lint configs.
- Existing review threads (`gh api repos/OWNER/NAME/pulls/N/comments`), from
  Greptile, people, and earlier runs of this skill. Do not repeat a finding
  that is already open or was resolved. Note when a new commit fixes an
  earlier finding.

## 4. Review

Read every changed file in full, not only the hunks. Follow callers and
callees outside the diff when a change affects them.

**Correctness** (the main axis). Look for logic errors, broken edge cases,
error handling that drops or hides failures, races and ordering bugs,
resource leaks, security problems (injection, auth gaps, secrets, unsafe
input), data loss, broken migrations or config, API contract changes that
break callers, platform-specific code where the repo promises portability,
and tests that do not test what they claim.

**Standards.** Flag every place the diff breaks a documented repo rule, citing
the file and rule. Add Fowler smells as judgement calls ("possible Feature
Envy"): Mysterious Name, Duplicated Code, Feature Envy, Data Clumps,
Primitive Obsession, Repeated Switches, Shotgun Surgery, Divergent Change,
Speculative Generality, Message Chains, Middle Man, Refused Bequest. A
documented repo rule overrides a smell. Skip anything a linter or formatter
already enforces.

**Spec.** Quote the spec line for each finding: requirements missing or
partial, behavior nobody asked for, and requirements that look done but are
wrong.

### Verify before you post

For each candidate finding, reread the code and trace the failing path.
Run the repo's fast checks (from `AGENTS.md`, `README.md`, or CI config)
when they settle a doubt, for example a type check or one focused test. Drop
any finding you cannot back with a concrete scenario. Greptile's value is
few, real comments. A false P1 costs more than a missed P2.

### Severity

| Tag | Meaning |
|---|---|
| P0 | Breaks the build, loses or corrupts data, opens a security hole, or breaks a main path for most users. Must fix before merge. |
| P1 | A real bug on a plausible path, a broken documented contract, or a spec requirement that is missing or wrong. Should fix before merge. |
| P2 | Maintainability, a standards breach with no runtime effect, a smell, or a minor edge case. Fine to fix later. |

### Confidence score

The score answers "how safe is it to merge this PR as it stands?"

| Score | When |
|---|---|
| 5 | No findings, or only trivial P2s. Safe to merge. |
| 4 | Only P2s, or one low-impact P1 with a clear fix. Safe after small fixes. |
| 3 | One or more P1s that should be fixed before merge. |
| 2 | Several P1s that interact, or a P0 that has a contained fix. Needs rework. |
| 1 | A P0 with wide impact, or the PR does not do what it claims. Do not merge. |

A P0 caps the score at 2 and a P1 caps it at 4; the helper rejects a score
above the cap. Score the whole PR at its current head, not only the newest
commits.

## 5. Write the review file

Write `review.json` in the scratch folder (format in the docstring of
`scripts/post_review.py`). Write for a busy person:

- `summary`: one plain sentence on what the PR does, then 3-6 bullets on how
  it works. Describe behavior, not file names.
- `verdict`: one sentence on why the score is what it is.
- `files`: only the files that matter, each with a one-line overview.
- `diagram`: a short mermaid `flowchart` or `sequenceDiagram` when the PR
  changes how parts talk to each other. Leave it out otherwise.
- `standards` and `spec`: short markdown lists, or leave them out when empty.
- Each comment: `title` is the claim in a few words ("Token never expires").
  `body` says what breaks, on which input, and what to change, in 2-5
  sentences. Add `suggestion` only when the exact replacement lines are
  certain. `line` (and `start_line` for a range) must be lines on the new side
  of the diff.

Run `/unslop` over the summary, verdict, and comment text before posting.

## 6. Post

```bash
python <skill-dir>/scripts/post_review.py --repo OWNER/NAME --pr N --review review.json --dry-run
python <skill-dir>/scripts/post_review.py --repo OWNER/NAME --pr N --review review.json
```

The helper refuses to post if the PR head moved after you read it; review the
new commits and try again. It posts the inline comments as one `COMMENT`
review, moves any comment GitHub cannot place on the diff into the summary,
and edits this skill's earlier summary comment instead of adding a second one.
Pass `--reviewer "Codex (gpt-5.5)"` to name the model in the footer.

## 7. Report back

For each PR, reply with one line: PR link, score, finding counts, and the
worst finding. List the PRs you skipped and why (draft, already reviewed).
