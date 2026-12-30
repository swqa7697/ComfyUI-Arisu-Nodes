---
name: release-pr
description: "Prepare or resume a ComfyUI-Arisu-Nodes release PR from dev into main. Review the version plan, verify and repair hosted CI, publish approved metadata and update release notes."
---

# Prepare the pack's release PR

Run from the development checkout with Git and authenticated `gh`. Codex invokes
`$release-pr` and Claude Code invokes `/release-pr`. Read the
[repository rules](../../../AGENTS.md), [release targets](../../../Makefile) and
[PR workflow](../../../.github/workflows/build-pipeline.yml). A request to carry out
`release-pr` authorizes the workflow's scoped staging, commits and normal pushes,
including CI repairs. Preserve unrelated changes, including anything already staged.
Merge, tag, Registry publication and live-install E2E are subsequent maintainer actions.

## Verify the branches and review the plan

1. Follow the [PR procedure](../topic-pr/references/pr.md) for identity, scope
   and read-only lookup. The only valid pair is `dev` into `main`. Verify the
   head repository and the exact open PR if any. Never create a separate
   release branch or commit on `main`.
2. Fetch both refs, inspect the complete candidate and record both SHAs.

   ```bash
   git fetch origin --prune
   base_sha=$(git rev-parse --verify 'refs/remotes/origin/main^{commit}')
   head_sha=$(git rev-parse --verify 'refs/remotes/origin/dev^{commit}')
   git log "${base_sha}..${head_sha}" --no-merges --format='%h %s'
   git diff --stat "${base_sha}...${head_sha}"
   ```

   Stop if either remote branch is missing or the published range is empty.
   Before any write, verify the `dev` checkout, pending files and local commits.
3. Follow the [version review](references/versions.md). **Obtain the user's
   decision on the exact version plan before modifying release files, publishing
   or creating or updating the PR.** Include already prepared and no-bump plans.
   Reuse an unchanged decision already given. This decision concerns release
   content. The workflow request covers the necessary Git operations.

## Open or resume the PR

After approval, use the [PR procedure](../topic-pr/references/pr.md) to reuse or
create the matching PR with the `release` label (`#0e8a16`). Preserve manual
sections, bot content and draft state. Never infer module labels.

- For a new bump from a published source, open the PR first so hosted CI can run
  on the unbumped head. Use a provisional title such as
  `chore(release): prepare Arisu Nodes release`, summarize the range and identify
  pending checks. Announce the URL and complete the pre-bump checks below.
- For an existing bump, verify the prepared files and finish only any missing
  [publication steps](references/versions.md#publish-exactly-once) before opening
  the PR. Use the release subject and dated notes immediately. Report which
  pre-bump checks actually ran. For approved no-bump work use a descriptive
  title and skip the bump and release commit.

## Verify hosted CI and repair failures

Use the [CI and review loop](../topic-pr/references/loop.md) when opening or
resuming the PR and after **every** push, even for metadata alone. Verify the latest
applicable run against the actual source and base SHAs. Require both **CI build**
jobs (Ubuntu, Python 3.10 and 3.13) and track the separate **ComfyUI lane** PR job.
Check current branch rules. The `release` label disables automatic Greptile review
where the tracked configuration applies. Verify the actual exclusion and check
CodeRabbit independently. Process existing feedback even when a review is skipped.
Carry authorized [false positive discussions](../review-comments-fix/references/feedback.md#false-positive-discussion-loop)
through reassessment and verify the outcome against the current release head.
Run the [Greptile summary check](../topic-pr/references/loop.md#check-the-greptile-summary-after-resolution)
after resolving Greptile false positives. Skip manual refreshes when review is
excluded or a repair or release push is due.

- Diagnose failed steps from the job logs. Reproduce and fix confirmed release
  CI failures on `dev`, preserving assertions and coverage. Use the
  [project checks and scoped commit procedure](../review-comments-fix/references/engineering.md)
  and a normal repair commit. Do not push ordinary reviewer fixes directly to
  `dev`. When authorized, announce `topic-pr` before using
  [topic-pr](../topic-pr/SKILL.md) for those fixes. Re-evaluate the release
  after integration. Report outstanding findings and run links.
- Obtain green hosted CI on the unbumped PR before making a fresh bump. Refresh
  both tips and recheck coverage after repairs. Follow the
  [version procedure](references/versions.md#publish-exactly-once) for the
  approved bump and `make release-commit YES=1`. Verify the remote subject,
  released files and complete diff against the plan. Reuse an existing valid bump.
- Verify the final pushed pair independently. Carry the approved version through
  subsequent repairs and refresh notes if needed. Report concrete blockers and
  partial results with the PR and run URLs.

## Update the same PR and finish

Use the exact verified `release arisu_nodes: X.Y.Z` subject for a versioned PR.
Update the same PR with an English body based on the published diff.

- Under `## Release overview`, use the table header
  `| Package | Previous version | New version |`. For `arisu_nodes`, read
  the previous version from `pyproject.toml` at the verified base SHA and
  the new version at the verified head SHA. Bold the new version and explain
  the version choice below the table.
- Highlights for ComfyUI users and the populated sections from the dated changelog.
- Affected node IDs and help pages, workflow compatibility and runtime dependency changes.
  Identify any human-only live environment steps from AGENTS.md.
- Actual local checks, pre-bump CI when observed, final CI links, tested SHAs and any
  repair or outstanding verification. Include the non-merge commit list in collapsed details.
- Maintainer checklist for a green merge and manual live ComfyUI E2E. For a new
  version only, the maintainer runs `make tag` on up-to-date `main` after merge.
  The interactive CAPTCHA protects the annotated `vX.Y.Z` tag. Its push triggers
  [Registry publication](../../../.github/workflows/publish_node.yml), which
  requires a matching version and `REGISTRY_ACCESS_TOKEN`. Mark publication
  complete only when independently observed.

Use the [PR procedure](../topic-pr/references/pr.md) to refresh stale fields and
successful run links. Read back the URL, repository pair, labels, draft state,
title, body, version table, SHAs and checks. Repeat verification if anything moved.
Report the URL, version decision, release commit when applicable, final head,
CI and reviewer outcomes, outstanding blockers and maintainer steps. Separate
successful publication of the commit from any failure updating PR metadata.
