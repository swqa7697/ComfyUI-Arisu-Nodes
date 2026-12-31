---
name: topic-pr
description: "Open or update a normal ComfyUI-Arisu-Nodes pull request from any topic or feature branch into dev. Wait for CI and configured CodeRabbit or Greptile reviews, fix findings, push, repeat and refresh the PR."
---

# Open or update a topic PR into dev

Use `$topic-pr` in Codex or `/topic-pr` in Claude Code. Read the
[repository rules](../../../AGENTS.md) and [PR procedure](references/pr.md).
A full PR request authorizes scoped staging, commits and normal pushes, including
verified repairs. Keep a preview or audit read-only. Leave merge and publication
of releases to the maintainer.

## Prepare the branch

1. Verify the repository, authenticated account, source, upstream and `origin/dev`.
   Use the specified or current topic branch with no naming prefix requirement.
   Exclude detached HEAD, `dev`, `main` and release branches. Never create a missing
   integration branch or redirect a topic to `main`.
2. Inspect the index, working tree, local commits and full diff against the fetched
   base. Separate unrelated work. Run the [project checks](../review-comments-fix/references/engineering.md#project-checks)
   for changes being published. Use the scoped commit procedure there for any
   intended work still requiring a commit. Publish the intended branch if necessary
   and verify the remote tip.
3. Review the complete published diff. Create or resume the exact PR using the
   [PR procedure](references/pr.md). Preserve existing content. Follow a PR template
   when present, otherwise use a short English imperative title with a useful scope.
   Summarize the problem, significant changes, workflow compatibility, verification
   and any operator steps. The pack has one version. Topic PRs have no automatic
   module labels or release bump.

## Follow through on the PR

- Announce the verified URL. Run the [CI and review loop](references/loop.md)
  on both new and existing PRs. Check both CI build jobs, the ComfyUI lane and
  the applicable Greptile and CodeRabbit reviews independently after every push.
- For bot feedback, announce `review-comments-fix` before using
  [review-comments-fix](../review-comments-fix/SKILL.md) with the PR URL and head SHA.
  If unavailable in the catalog, follow the [feedback procedure](../review-comments-fix/references/feedback.md)
  and [engineering procedure](../review-comments-fix/references/engineering.md) directly.
  Follow the [false positive discussion loop](../review-comments-fix/references/feedback.md#false-positive-discussion-loop)
  for disputed findings. Publish validated fixes together by cause and verify
  the automatic review after every push, including CI-only fixes. Consider a
  manual [Greptile summary refresh](references/loop.md#check-the-greptile-summary-after-resolution)
  only when the round has no fixes to publish.
- Refresh stale authored fields and check labels against the final diff, including
  when a blocker prevents full verification. Read back the PR and revisit new work.
  Report the URL, labels, published and reviewed SHAs, each check and provider,
  fix commits, evidence for skipped findings and outstanding issues.
