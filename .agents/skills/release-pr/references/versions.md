# Version review and publication

## Establish the candidate

Use the source selected in [release-pr](../SKILL.md). Inspect the
[Makefile](../../../../Makefile) and delegated scripts at that revision before
using a recipe. The entire pack has one SemVer version in `pyproject.toml`
under `[project]`. The editable `arisu-nodes` entry in `uv.lock` follows it.

1. Fetch and record the `main` and source tips. Read `pyproject.toml`, `uv.lock`
   and `CHANGELOG.md` at both SHAs, for example `git show "${head_sha}:pyproject.toml"`.
   Compare the complete three-dot diff, main-only changes and the last published
   `vX.Y.Z` release. Check the published baseline even when `main` has moved.
2. Inspect committed, staged and working changes separately, including a local
   release commit ahead of origin. Match any pending edits to the intended source.
   Preserve staged-only changes and unrelated work. Reconcile conflicts before
   mutation. Require an aligned checkout for new release work.
3. Audit user-visible behavior, node IDs and saved port order, workflows, help,
   dependency changes and configuration. Inspect prospective Registry contents
   under `.comfyignore` including new files and example metadata. Compare numeric
   version components. Recommend patch for compatible fixes, minor for compatible
   new capabilities or major for broken shipped contracts. For tooling, docs,
   tests or internal refactors alone, consider a no-bump plan.
4. Compare the required change with **all** committed and pending bumps. Preserve
   a sufficient increase. Flag malformed, conflicting, decreasing, insufficient
   or unexplained versions and already used tags. Resolve partial metadata before
   publication. Locate the release commit in the range even if a later repair
   is at the tip. Check the subject and parent diff against
   [release_common.py](../../../../scripts/release_common.py).
5. Verify that `CHANGELOG.md` reflects shipped behavior using the repository's
   existing categories, spacing and imperative bullets. For a new bump ensure
   `## [Unreleased]` has an actual entry. Include any missing notes in the plan.
   Never invent a change to satisfy the bump helper.

## User decision

Before changing release files, publishing or creating or editing the PR, present
the source and base SHAs, the proposed title and body, file changes, exact commands,
their push destination and current validation. Populate one row with actual values.

| Package | Main | Committed source | Pending | Proposed | Evidence and rationale |
| --- | --- | --- | --- | --- | --- |
| `arisu_nodes` | Base version | Source version | Local value or dash | Target version | Required change or existing coverage |

Obtain an explicit decision on the concrete plan, including reuse or no bump.
Honor an exact decision already given for this scope. Neither a generic request
to open a PR nor `YES=1` approves an inferred version. Keep an unanswered decision
pending. After a pause or repair, fetch again and recheck branches, changes, tools
and checks. Seek a new decision only when the approved plan materially changes.

## Publish exactly once

Use the first incomplete phase. Check the pre-bump CI requirement in
[release-pr](../SKILL.md#verify-hosted-ci-and-repair-failures) before a fresh bump.

1. If missing notes need a separate commit, publish the reviewed notes first
   and obtain green hosted CI on that head. For a fresh approved bump run exactly
   one of `make bump-patch`, `make bump-minor` or `make bump-major` at the root.
   [release_bump.py](../../../../scripts/release_bump.py) requires clean tracked
   release files and a bullet under `[Unreleased]`. The helper updates the version,
   rolls notes to `## [X.Y.Z] - YYYY-MM-DD`, opens an empty `[Unreleased]` and runs
   `uv lock` without Git writes. Inspect partial results if locking fails.
   Skip this phase for an existing correct bump.
2. Verify the exact three-file diff, including lockfile churn, dated notes and
   version agreement. Run the [project checks](../../review-comments-fix/references/engineering.md#project-checks)
   on the candidate. Recheck origin, the index and working tree. Keep unrelated
   changes out of the release checkout. Never bypass a failing validator.
3. For approved prepared files use `make release-commit YES=1` once.
   [release_commit.py](../../../../scripts/release_commit.py) requires a non-main
   branch, a version different from HEAD, the version heading and no other tracked
   changes. An existing origin branch must equal HEAD. The helper stages
   `pyproject.toml`, `CHANGELOG.md` and `uv.lock`, commits exactly
   `release arisu_nodes: X.Y.Z` and pushes the current branch to origin with
   upstream tracking. An absent source branch is created by the push.
4. Verify the commit, parent, files and remote tip. If a previous attempt committed
   but failed to push, verify the local commit and remote ancestry before retrying
   only the outstanding normal push. Never repeat a successful push or rewrite
   history. A PR metadata error alone requires no version commit. An approved
   no-bump plan runs neither Make target and cannot publish a new Registry version.
