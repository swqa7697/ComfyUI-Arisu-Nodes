# CI and review loop for topic and release PRs

Carry the verified PR, base, published head SHA, checks and finding list across
rounds. On resumption reuse completed results only after verifying the same
revisions, latest attempts and fresh feedback. Use `repo` and `number` from the
[PR procedure](pr.md) and set `sha` to the verified PR head SHA.

## Expected automation

Inspect the workflows on the relevant refs and verify branch protection separately.
Both workflows subscribe to `pull_request` targeting `main` and `dev`, with no path
filter. This includes the ComfyUI lane despite older schedule-only descriptions.

- [CI build](../../../../.github/workflows/build-pipeline.yml) is the documented
  PR gate. Require both Ubuntu matrix jobs (Python 3.10 and 3.13, Node 24, latest
  pnpm). Each runs `make install LOCKED=1`, `make tidy` with `git diff --exit-code`,
  `make lint`, `make test` and `make build`.
- [ComfyUI lane](../../../../.github/workflows/comfyui-lane.yml) also tests PRs.
  Track the separate Python 3.13 CPU job with FFmpeg and a disposable ComfyUI
  release. Investigate failures and report the outcome separately. Only claim a
  required merge check if verified. The weekly and manual events cannot stand
  in for a PR run. Registry publication runs on release tags only.
- Greptile configuration may differ between the base, head and default branch.
  Inspect `.greptile/config.json` and `.greptile/files.json` where present and
  verify effective hosted settings. The local policy requests a status check
  and automatic review on open, push and rebase for `main` and `dev`. Drafts,
  `release` or `do-not-review` labels, `dependabot[bot]` or `renovate[bot]` authors and
  the keywords `WIP`, `DO NOT MERGE` and `diff preview` can exclude a review.
  Check `ignorePatterns` including negations against the actual changed files.
  Examples include exclusions for `.agents/**`, tests and `uv.lock`, with exceptions
  to broad text filters for `AGENTS.md`, `CHANGELOG.md` and Workbench instructions
  and writing documents. Check both the whole PR and incremental changes.
- CodeRabbit has no checked-in configuration here. Inspect current app activity,
  hosted rules, filters and incremental review settings. Verify installation and
  actual coverage for each provider independently. A Greptile exclusion never
  establishes a CodeRabbit exclusion or excuses missing CI.

## 1. Determine what must finish

Use the calling workflow's expected automation and inspect current branch rules, CI jobs and
filters, draft, labels, title, author, changed paths and provider settings. Re-evaluate when
metadata changes. For each CI context and each provider independently classify expected,
explicitly excluded, absent by verified policy, or unknown. Account for organization-level
settings and newly observed bot activity. Do not require both services when only one applies. If
both run, account for both.

Capture check runs, statuses, a PR-level check view, workflow attempts and provider output
including [all feedback surfaces](../../review-comments-fix/references/feedback.md). Use an
equivalent API where needed.

```bash
gh pr view "$number" --repo "$repo" --json state,baseRefName,baseRefOid,headRefName,headRefOid,headRepository,headRepositoryOwner,isDraft,labels,statusCheckRollup
gh pr checks "$number" --repo "$repo" --json name,state,bucket,link,workflow,event
gh api --method GET --paginate "repos/$repo/commits/$sha/check-runs?per_page=100"
gh api --method GET --paginate "repos/$repo/commits/$sha/statuses?per_page=100"
# For each applicable Actions run, set run_id from the check link.
gh run view "$run_id" --repo "$repo" --json event,status,conclusion,attempt,jobs,url
```

A nonzero checks exit may mean pending or failed checks. Inspect the result and distinguish
access errors. Match checks, statuses and reviews to the exact SHA. For a synthetic merge job
require evidence tying the run to this PR and current head/base pair. Distinguish workflows,
matrix cells, apps and reruns. Newer in-progress attempts supersede old successes. A green check
for one job cannot cover a missing required job.

- **CI** — Track required and applicable jobs, including external statuses. A cancelled,
  missing, timed out or unexpectedly skipped required check stays incomplete. For failures
  inspect the exact run and failed step, for example
  `gh run view "$run_id" --repo "$repo" --log-failed`. Diagnose the first causal error with the
  [engineering procedure](../../review-comments-fix/references/engineering.md). Fix reproducible
  in-scope failures even when there are no bot comments. Retry a demonstrated transient failure
  only when permitted, then verify the new attempt. Do not loop on an outage.
- **CodeRabbit** — Inspect verified app checks, legacy statuses, commit-bound reviews, progress
  and skip messages. Respect branch and incremental review settings. Require evidence of a
  completed review for this head. Read findings even on success or failure. A walkthrough or an
  older terminal record cannot cover a pending round.
- **Greptile** — Correlate app activity with commit-bound reviews, completed checks and the
  actual reviewed-commit link in the latest summary when available. Re-fetch edited comments by
  ID. Inspect review bodies and inline findings even when the overview looks favorable. An
  updated timestamp, a confidence score, a mention, or automatic marking of an older item does
  not establish review of a new SHA.
- **No applicable provider** — Complete CI and process all known actionable findings. Report the
  actual coverage. For uncertain configuration allow detection time and explicitly distinguish
  no observed trigger from a verified exclusion. A missing expected review is never a pass.

## 2. Wait and collect

Poll pending work about every 30 seconds with progress updates while active. Honor user
deadlines and project CI timings. Otherwise allow about two minutes for a trigger, twenty
minutes for a running review and forty-five minutes for running CI. Adjust for known queues and
API rate limits. Bound waiting per attempt and avoid resetting the clock on each poll.
Productive repair rounds are independent of those timers.

Recheck the PR identity and SHA on every poll. Stop mutations if it closes, merges or changes
base or head branch. For unexpected commits inspect the delta and reconcile safely before
restarting on the new head. A changed base can invalidate merge tests and the diff. Never
overwrite another contributor's work.

Diagnose available failures while other signals are pending. Collect all known feedback even if
a provider was skipped or timed out. Let applicable in-progress attempts finish where possible
before batching fixes. Respect draft and review controls. Keep authorized questions in the
original review thread. Never alter filters or create empty commits to provoke a trigger.
The [Greptile summary check](#check-the-greptile-summary-after-resolution) is the only
exception to the ban on bot commands and manual review requests. On a timeout, outage or
missing expected result, continue independent fixes and report any unresolved coverage.

### Check the Greptile summary after resolution

**Decide once for the whole round, after [repair triage](#3-repair-publish-and-repeat).**
If any confirmed review or CI issue needs a fix, or a push is pending, skip the manual request.
This includes local fixes awaiting validation, commit or publication. After the push, use
the automatic review on the new SHA to verify the summary and score. Never carry a manual
request for the old SHA into the new round. If publication is blocked, report the blocker.

Only consider a manual review when the round has no fixes to publish and the head is unchanged.

1. **Compare the evidence.** After Greptile withdraws a finding and the thread is verified
   resolved, let any active review finish. Re-read the latest verified summary by ID for the
   current head. Record its URL, reviewed SHA, Confidence Score and verdict. Continue only
   if the summary still counts the withdrawn claim as an active problem. A historical
   mention, an unchanged score or a score below 5/5 alone gives no reason to rerun.
2. **Limit manual requests to one per PR and head SHA.** Group withdrawn findings across
   threads. Check prior requests, review IDs and running attempts before acting, including
   on resumption. Recheck the open PR, head, [review eligibility](#expected-automation)
   and any late findings or pending fixes before posting.
   If a request already exists or delivery is uncertain, go directly to step 3 without
   posting again. A manual review may consume credits. If excluded or outside explicit
   user authorization, report the stale summary and stop the refresh. Otherwise post one
   [top-level PR comment](https://www.greptile.com/docs/code-review/developer-essentials)
   containing only `@greptileai` and save its permalink.
3. **Verify the result.** Use the [polling limits](#2-wait-and-collect) above. Verify a new
   completed Greptile review on that exact SHA and re-fetch the summary, including edits.
   An earlier green check or a timestamp change alone is insufficient. If the head changes,
   reassess on the new SHA. Re-read checks and [all feedback](../../review-comments-fix/references/feedback.md)
   even without a push. Route new findings through the caller's normal discussion and repair
   loop. Report the before and after scores, verdict, links and any stale claim or verification
   blocker. Keep settled threads closed. Never retry for a higher score or require 5/5 to finish.

## 3. Repair, publish and repeat

1. For actionable or disputed feedback announce `review-comments-fix` before using
   [review-comments-fix](../../review-comments-fix/SKILL.md) with the PR URL
   and expected SHA. If unavailable in the catalog follow the
   [feedback](../../review-comments-fix/references/feedback.md) and
   [engineering](../../review-comments-fix/references/engineering.md)
   procedures directly. Use the same diagnosis for CI failures.
   Track each authorized [false positive discussion](../../review-comments-fix/references/feedback.md#false-positive-discussion-loop)
   independently of CI and review checks. Revisit replies and edited objections even
   on an unchanged head. Feed confirmed defects back into this repair round.
2. Deduplicate across CI and reviewers. Validate a coherent batch, retaining
   evidence per finding. Preserve pending release edits, including staged changes.
   For a release follow the [release repair rules](../../release-pr/SKILL.md#verify-hosted-ci-and-repair-failures)
   before any publication. Keep ordinary fixes out of the version commit.
3. Confirm the PR is still open and the remote tip matches. Publish only validated,
   in-scope changes with the [scoped commit procedure](../../review-comments-fix/references/engineering.md#publish-only-when-the-calling-workflow-covers-publication).
   Verify the pushed SHA. Reconcile findings against published code, respecting
   reply and resolution permissions. Leave blocked issues open. Skip empty commits
   and pushes. Refresh [PR metadata and labels](pr.md) from the entire diff.
4. **Every push restarts step 1 on the new SHA**, including CI-only changes and
   release commits. After reconciliation or a metadata update, re-fetch the PR,
   check attempts, threads, reviews and edited summaries even without a push.
   Wait again for pending work and handle late findings.

## 4. Finish on evidence

Return success only on a stable published SHA with passing applicable CI, completed reviews from
all expected providers, no in-progress attempts, complete fresh retrieval and no actionable
unresolved issues. Require a verified fix, a demonstrated prior correction or evidence
contradicting each claim. An authorized discussion remains pending until reassessment
and verification of the requested thread actions. Report links to both sides of the exchange
and any unresolved disagreement. Distinguish excluded providers, thread state and any outstanding
manual actions. A review explicitly skipped by policy can be inapplicable. An unknown,
untriggered or failed expected review remains unverified.

Continue while a sound next fix or new result exists. If a blocker remains, an attempt makes no
progress, the same unsolved failure repeats, or access and concurrency prevent verification,
return incomplete with URLs, latest reviewed and published SHAs, validation, committed changes,
remaining evidence and the specific blocker. Preserve progress. On resumption start from the
actual published PR.
