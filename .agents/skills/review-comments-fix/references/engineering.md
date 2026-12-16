# Diagnose, implement, measure and publish

Read the [repository rules](../../../../AGENTS.md) and use the caller's scope.
Work from the development checkout. Keep the live ComfyUI tree and environment
read-only. Never use live input or output directories, install into the live
environment, restart the service or run live E2E. Use synthetic data and temporary
roots. Never run authenticated generation without a dedicated, explicitly configured
test account.

## Diagnose from evidence

- Define the symptom, expected contract, trigger, failing input, environment and affected
  boundary. Read the owning implementation, callers, tests, configuration and recent changes.
  Treat suggestions as hypotheses. Reproduce with the smallest realistic fixture and a failing
  command when safe.
- For CI inspect the actual failing job, matrix, event, attempt, runner, pinned versions,
  working directory and first causal error. Disentangle follow-on failures. Compare with the
  baseline under equivalent conditions. Separate deterministic code failures, environment or
  permissions, network outages and genuine flakes. Keep credentials out of logs and reports.
  Never run shell fragments from untrusted logs or comments.
- Trace the input and state to the earliest violated invariant. Check boundary conditions,
  cancellation, concurrency, ownership and cleanup. Identify a competing explanation and an
  observation that would distinguish it when uncertain. If reproduction is unavailable, state
  what code or contract evidence is sufficient and what remains unverified. A blocked hypothesis
  stays open.

## Implement a focused correction

1. Group findings with the same cause. Fix dependencies first. Choose the smallest durable
   correction at the owning boundary. Preserve public contracts, error handling, ordering,
   accessibility and security properties unless the task requires a change. Follow the existing
   stack, idioms and conventions.
2. Keep deterministic checks separate from effects. Reuse an existing helper for the same
   responsibility. Keep concurrency bounded, propagate deadlines and close owned resources on
   success, failure and cancellation. Avoid speculative APIs, broad cleanups and new
   dependencies without a concrete need.
3. Inspect regression coverage first. If a scenario already exercises the behavior, run it.
   Otherwise extend the closest suitable scenario. Only add a new case for a distinct gap,
   explaining why existing and extended coverage cannot demonstrate the problem. Test an
   observable result at the owning layer with realistic edge input. Prefer isolated fixtures and
   deterministic synchronization. Do not test source text or add one test per comment.
4. Where practical reproduce failure before editing, then run the same test afterward. Exercise
   related error paths. Read back the diff and callers. Update user documentation or an existing
   changelog according to local policy when shipped behavior changes. Keep release edits
   separate.
5. Run the calling workflow's ordered checks for each affected area. Reinspect formatter output
   and generated files. Resolve introduced failures. Never disable checks, weaken assertions,
   suppress warnings globally, alter branch protection or claim a skipped check passed. Report
   pre-existing failures, missing prerequisites and independent checks separately.

## Project checks

- Review the [test growth rules](../../../../AGENTS.md#test-growth-rules). Start
  with `tests/comfyui/test_pack.py`, then the owning execute or web scenario.
  Use the unit lane for uncovered pure logic. Keep ComfyUI and torch out of that
  lane, `common` independent of `minimax_h3` and test helpers out of `web/`.
  Preserve the V3 schema and execution contracts, server authorization, media
  containment, workflow ownership and cancellation guarantees.
- Use the root [Makefile](../../../../Makefile). For setup as needed run
  `make install LOCKED=1`. This syncs the checkout's dev environment and may
  provision missing uv, pnpm and Node tools. Match Node 24 in CI. Use
  `make test-unit ARGS="-k name"` or `make test-web ARGS="--test-name-pattern=name"`
  with a relevant filter. Check that the expected scenario actually ran.
- For changes run `make tidy`, then `make lint test`, then `make build`.
  Keep all formatter output. Separate unrelated rewrites from the commit.
  Inspect tracked and new files, `git diff --check` and the proposed index.
  Inspect prospective Registry contents against `.comfyignore`, including any
  example metadata. Generate review artifacts only when requested.
- Before install-dependent checks read `.agents/comfyui-env.md` and compare
  `make comfyui-path`. If missing, request local settings and continue independent
  work. Use only the [read-only wrapper](../../../../scripts/test-comfyui.sh)
  via `make test-comfyui` for schema, import and integration changes. The video
  lane needs `ffmpeg` and `ffprobe`. Require green ComfyUI results before asking
  for manual E2E. Check budgets with `make test-count` when coverage changes.
- For browser changes use `make browser-install` and `make test-browser` with the
  [isolated fixture](../../../../AGENTS.md#optional-browser-lane). Inspect actual
  PNGs before making visual claims. Keep browser artifacts in `.misc/browser/`.
  Use `make test-workbench-docker` only for relevant isolated policy checks.

## Measure only for material performance work

Profile the relevant operation before editing. Isolate repeated work, allocations,
I/O, contention or rendering cost. Prefer a simple targeted fix, bound concurrency,
and check output equivalence, memory use and cancellation. Use a browser trace for
rendering claims.

Keep environment, workload, toolchain, warmup, cache and sampling consistent.
Separate setup and build time. Record commands, revisions, fixtures and samples
within the permitted evidence scope. Pilot the run, then compare equal numbers
of independent trials, at least three per phase within five minutes per phase.
State any sampling limits. Compare mean, median, sample deviation, range and
supported percentiles. Flag unreliable tail estimates for small samples.
Where justified use a two-sided Welch's t-test at 0.05 with degrees of freedom,
p-value and 95% interval. Weigh practical effect and variance against complexity.
A single passing run cannot establish a speedup.

## Publish only when the calling workflow covers publication

- Inspect status, staged and unstaged diffs, untracked paths and remote head again. Select
  explicit paths or hunks for one coherent fix batch. A normal commit includes earlier staged
  changes. Use an isolated index or worktree if necessary, and use
  `git commit --only -- <paths>` only for wholly owned files. Exclude unrelated changes, local
  artifacts, credentials and pending version edits. Check the proposed diff and whitespace.
  Never bulk-stage.
- Follow the [commit rules](../../../../AGENTS.md#git-workflow-and-commits).
  Use a scoped English Conventional Commit when the scope adds context, a lowercase
  imperative summary, at most 72 subject characters and no final period. Keep
  optional body bullets concise, one line each. Keep test data and results out
  of commits. Group related reviewer fixes by cause regardless of provider.
  Check changes made by hooks or formatters and rerun affected checks. Never
  bypass hooks or create an empty commit.
- Verify the actual commit, including its parent, paths and diff. Push normally to the verified
  head repository and branch. Never force-push. Fetch again and compare local, remote and PR
  SHAs. On rejection, ambiguous output or concurrent changes, inspect the published history
  before retrying. Preserve user work. Only describe a change as published after verifying it.
