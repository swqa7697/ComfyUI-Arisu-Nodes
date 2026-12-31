---
name: review-comments-fix
description: "Investigate CodeRabbit or Greptile feedback on a current or specified ComfyUI-Arisu-Nodes PR. Use for PR review triage, verified fixes and in-thread discussion of false positives."
---

# Review comments for ComfyUI-Arisu-Nodes

Use `$review-comments-fix` in Codex or `/review-comments-fix` in Claude Code.
Read the [repository rules](../../../AGENTS.md). Keep assessment-only requests
read-only. Standalone fixes stay local by default. In a requested PR workflow
return one validated batch to the caller for publication. Leave replies and
thread resolution to explicitly authorized actions.

## Identify the PR and checkout

1. Check `origin` and the authenticated GitHub target against
   `swqa7697/ComfyUI-Arisu-Nodes`. Use the specified PR URL or number. Otherwise
   resolve the current branch's unique PR, including the head repository for forks.
   Ask for a URL if the match is ambiguous.
2. Report the URL, state, base, head repository, branch and SHA. Verify any SHA
   supplied by the caller. Compare HEAD, staged, unstaged and untracked changes
   with the published revision. Track ahead-only fixes as unpublished.
   Isolate a mismatched checkout safely before editing. Preserve unrelated work.

## Investigate and fix

1. Follow the [feedback procedure](references/feedback.md), including pagination
   of reviews, summaries, inline comments and thread replies. Check both CodeRabbit
   and Greptile unless the user limited the scope. Inspect existing feedback even
   when current [review filters](../topic-pr/references/loop.md#expected-automation)
   exclude a follow-up. Use human feedback as context and handle human requests
   when explicitly included.
2. Evaluate every claim against the current implementation and shipped contracts.
   Deduplicate by root cause while retaining each link. Use the
   [engineering procedure](references/engineering.md) to reproduce and correct
   confirmed defects. Leave version choices to the release workflow.
3. For changes run the [project checks](references/engineering.md#project-checks).
   Inspect the final diff and callers. Fetch the PR head, threads and summaries
   again and reconcile changed commits or feedback.
4. For disputed findings follow the [false positive discussion loop](references/feedback.md#false-positive-discussion-loop).
   Continue authorized discussions through reassessment even when no push is needed.
   Check Greptile's summary and Confidence Score after triage. Defer to automatic
   review whenever this round has fixes to publish.
   Return to step 2 for new evidence or a confirmed defect.
5. Report the reviewed SHA and findings with links, decisions, supporting evidence,
   changes, checks and blockers. Distinguish local fixes, published fixes and
   GitHub thread state. Link the exchange and identify any pending reply.
   If no findings apply, leave the tree unchanged.
