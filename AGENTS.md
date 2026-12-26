# AGENTS.md — ComfyUI-Arisu-Nodes

Edit this file for shared project rules. Codex reads it directly and Claude Code imports it through the root `CLAUDE.md`. Edit shared skills in `.agents/skills/`.

Use `release-pr` for releases and `ui-optimize` for browser-based UI work. Claude Code discovers shared skills via `.claude/skills`. Run commands from this checkout.

## Hard boundary: the ComfyUI install at `$COMFYUI_PATH`

- **Treat the entire install as read-only.** Unset `COMFYUI_PATH` defaults to the live install. Check `make comfyui-path` and read `.agents/comfyui-env.md`. If missing, ask the developer for settings using `.agents/comfyui-env.example.md`.
- Never write, delete, change permissions or perform Git writes anywhere in the install, including `.venv/` and `custom_nodes/`. Never start, stop or restart the service.
- Never run uv project commands there or use `--active` anywhere. Never target the live venv with `UV_PROJECT_ENVIRONMENT`, `VIRTUAL_ENV` or pip/uv package changes from any directory.
- Only `.github/workflows/comfyui-lane.yml` may provision a disposable clone on the CI runner. Never point CI or set `COMFYUI_PATH` to a developer install. Local clones get no exception.
- You may inspect source, `systemctl --user status`, `journalctl --user -u` and `GET /object_info`. For tests follow `scripts/test-comfyui.sh` (`PYTHONDONTWRITEBYTECODE=1` and `uv run --no-project --python "$COMFYUI_PATH/.venv/bin/python" --with pytest`).
- Pass `make test-comfyui` before requesting live E2E. Only the developer clones a pushed commit into `custom_nodes/`, restarts, tests in the browser, removes the clone and restarts again. Never symlink the working copy.

## Commands and artifacts

- See `make help` for targets. `make install` sets up uv, pnpm, Node and the project venv. Support Python 3.10+. No exact dependency pins. Set minimums only when needed. No npm, local `package.json`, JS lockfile or `node_modules`.
- Run `make tidy` → `make lint test` → `make build`. Use only these targets for Ruff, Biome, uv-sort, beautysh and mbake. Retain all formatter edits. Commit only authorized, in-scope changes.
- Only `build-pipeline.yml` gates merges. CI uses Python 3.10 and 3.13, Node 24, latest pnpm, `make install LOCKED=1` and a clean diff after tidy. The separate ComfyUI lane runs on PRs to `dev` and `main`, weekly and manually.
- Keep browser tooling and results in `.misc/browser/`, Workbench fixtures in `.misc/workbench/` and explicitly requested review artifacts in `.misc/reviews/`. Use `/tmp` for other disposable files, including PR bodies, and remove them when practical.
- Leave developer-owned `.tmp/` untouched. Preserve both `.tmp/` and `.misc/` through `make clean` and `make uninstall`.

## Node conventions (V3)

- Root `__init__.py` exposes `ComfyExtension` via `comfy_entrypoint` and registers aiohttp routes from `on_load` on `PromptServer.instance.routes`. Never define `NODE_CLASS_MAPPINGS`. Include `__init__.py` in every subpackage.
- In `src/arisu_nodes/<family>/` keep pure logic and validation in `core.py` (stdlib and Pillow), tensors, logging and ComfyUI imports in `nodes.py`, HTTP handlers in `routes.py` and PyAV reads in media modules.
- Keep `common` independent of `minimax_h3` in Python and JS. Share media and HTTP helpers in `common/media.py` and `common/http.py` and frontend helpers in `web/js/common/shared.js`. In `web/js/<family>/` use single-line, single-quoted imports such as `'../../../../scripts/app.js'`.
- Give each `io.ComfyNode` a globally unique `Arisu`-prefixed ID, category `Arisu Nodes/<Family>` and unique port IDs. Make `define_schema` (`io.Schema`) and `execute` class methods. Update the family `NODES: List[Type[io.ComfyNode]]`, `web/docs/<node_id>/en.md` and `EXPECTED_NODE_IDS` in `tests/comfyui/test_pack.py`.
- Use external nodes or public APIs unless the user explicitly requests a port. Never import private helpers from `comfy_extras/nodes_minimax_h3.py`. Check published tags before adding compatibility. Add migrations only for shipped contracts or by explicit request. Update unreleased code, examples and tests together.

## Code style

- Use `from __future__ import annotations`, full type hints and Google-style docstrings. Remove dead code, avoid speculative features and share logic only when it changes together.
- **Workbench writing skills are exempt from DRY.** Keep every writing skill complete and self-contained in its own directory, including all required instructions and references. Never assemble writing skills from shared files at build time, during staging or at runtime, even to reduce duplication or prevent drift. Keep independent copies. When copies must match, update them together and use `cmp` to verify byte-for-byte equality.

### Typing conventions

Use `typing` forms (`Optional`, `Union`, `List`, etc.) even in overrides. Never use `|`, builtin generics or `collections.abc` for annotations. Reduce unions containing `Any` to `Any`. Preserve wrapper types with `TypeVar` and `ParamSpec`. Annotate all value-returning functions. Use `-> None` only for explicit contracts such as callbacks and overrides.

### Import conventions

Put imports at the top. Allow inline imports only for unavoidable cycles, platform or feature guards, or lazy loading of optional heavy dependencies with a one-line explanation.

## Security and vulnerability prevention

Consult the [Comfy Registry security standards](https://docs.comfy.org/registry/standards) for execution or installation changes. Forbid `eval`, `exec`, user-controlled commands, unsafe deserialization and runtime installs. Validate model names against installed models and use public ComfyUI loaders. Keep credentials and machine data out of code, examples and metadata.

### Configuration and file access

- Use `common/paths.py` and ComfyUI's system-user API for the sole pack config, `user/__arisu_nodes/config.arisu.jsonc`. On first startup create a commented empty template without overwriting existing files. Never follow config symlinks, commit or publish local settings. Preserve strings when parsing line/block comments. Reject duplicate keys, trailing commas and malformed files.
- Authorize only built-in input/output and administrator roots captured at startup. Errors grant no external roots. Ignore the old pack allowlist. Migrate manually and restart for root changes. Never let clients, workflows or user settings add roots, supply base directories or select a config file.
- Store settings in named sections. Comment managed sections with their owning UI. Only the host manages `workbench.<agent>`. Keep skills, Docker auth, workflows, ComfyUI preferences and caches separate. Routes may edit only fixed fields. Write atomically, preserving comments and unrelated data without refreshing roots.
- Treat all inputs, links, bookmarks and requests as untrusted. Use `common/core.py` for validation, fingerprinting, execution and routes. Reject absolute, home-relative, drive/UNC, NUL, alternate-stream and `..` paths before normalization with either separator. Compare resolved base and target using `realpath` and `commonpath`. Exclude escaping symlinks. Stop browsing at the root. Expose only root IDs and relative paths. Require reselection for legacy absolute paths.
- Keep blocking work off the event loop. Return 4xx for invalid input. Keep unexpected errors generic and log paths and decoder/model details only on the server. Render labels as text. Hold worker guards until work exits, even after cancellation.

### Images and Resource Studio

- Load Image and Studio share browsing and workflow provenance. Restore selections only when the frontend reopens saved workflows or restores existing tabs or Undo history. Never trust serialized IDs or filenames. On import, paste, duplication, insertion or unknown context, reset Load Image to input and clear paths, crops and previews before access. Invalidate pending dialogs and previews on reset or removal.
- Keep Load Image locations persisted, hidden, socketless and Browse-controlled. Remove restored location wires and warn to reselect.
- Resolve advertised settings and resources identically for queueing and API exports. Fail on missing sources. Only Undo may restore dropped wires.
- Restrict image browsing, `/arisu/view` and Load Image to regular `IMAGE_TYPES` files (PNG, JPEG, WebP, BMP, AVIF). Only Browse filters animation. Stream originals including crop bases unchanged with `web.FileResponse`, extension MIME and `X-Content-Type-Options: nosniff`. Allow aiohttp sidecars. Keep the `open_raster_image` plugin allowlist. Read the first frame in place. Resize only `max` thumbnails. Render `crop` at native crop size as WebP.
- Preview & Save accepts PNG only and serves nothing. Require JSON, at most 1 MiB including streams, ≤256 previews and one save worker. Validate all preview paths under temp before loading models or writing. Expand placeholders and enforce output containment before directory creation and immediately before exclusive open. Advance past existing files and symlinks.
- Serve Studio audio/video under the same roots through separate `/arisu/resources` media routes. Keep immutable descriptions and crop/clip validation in `minimax_h3/core.py`. Recheck revisions, deny secondary opens and network protocols, and skip muted sources during execution. Supervise one fixed CPU `proxy_worker` without models or shell. Limit proxies to 2 GiB including partial files, ten minutes per job and thirty minutes idle.

### Prompt Workbench

- Ordinary execution returns finalized text without lazy inputs. Only Generate issues a one-shot preparation ID. Snapshot graph, options and ownership before async work. Later edits must preserve jobs and results. When the user clicks Apply, copy the reviewed draft into current text in one undoable edit regardless of context changes. Derive Applied from text equality.
- Keep jobs unserialized and tied to frontend workflow references (raw and reactive) and execution identity. Preserve jobs across Undo/Redo, graph rebuilds and tab switches. Cancel only explicitly or on actual deletion, workflow closure/replacement or page exit.
- Snapshot persisted `motion_enabled` (default true). When disabled, exclude motion before validation and retain wires and controls. Bypass the queue when disabled or either wire is absent. Otherwise validate the Motion Context loader, queue only pruned motion dependencies and request latent before VAE. Match continuation prompt and tail frames to the same predecessor even on still-cache hits.
- Resolve settings, resources and allowlisted scalars on CPU. Stage references independently. Only VAE decoding and required transfers use GPU during preparation. Require server prompt ID and exact graph identity before substituting a private executor cache. Restore the original in `finally`. Reject incompatible executors without video-cache fallback. Preserve normal memory management and eviction.
- Join CPU and motion preparation before generation. Hold the guard through queued loaders, workers and container exit. Revalidate roots and revisions, apply crops/clips and omit excluded audio. Limit prepared media to 2 GiB and thirty minutes idle.

### Workbench agents

- Build or update Docker images only from `assets/prompt_workbench` on explicit same-origin settings actions. Keep provider code under `agents/<provider>/` there. Require current policy, immutable inputs and skills, unprivileged read-only containers, CLI sandboxes off, `never`/`dontAsk` approvals and explicit tool restrictions. Check ownership labels before removing any Docker resource. Require destructive confirmation for complete removal.
- Keep auth in provider volumes. Copy only credentials to fresh CLI state. Disable native file/image readers, web, shell, edits, execution, delegation and questions. Reject mixed prohibited requests. Treat injection detection as probabilistic. Validate policy independently of display parsing. Use versioned single-line activity with stable IDs, thought/tool boundaries, collapsed payloads, redacted credentials and no binary images.
- Scope both Workbenches to the task's selected documents under `assets/prompt_workbench/skills/` or administrator-owned custom skill directories. Enforce containment. MCP serves only bounded selected text and v3 job metadata identifying Prompt or Director. Separate keyframes and references. Use video stills, audio notes, `present`-gated motion and absolute container paths. Only Prompt continuations receive previous prompts. Director uses film context.
- Never send image bytes via MCP. Attach only lossless WebP from the job cache to the initial provider prompt, longest edge ≤4000 without upscaling. Sample video without transcoding or audio decode. Preserve one-to-one IDs, order and notes. Parse provider streams only. Require exactly one nonempty fence, unlabeled or marked `markdown` or `text`. Director prefers `json` and accepts the same fallbacks.

### Director Workbench

- Require explicit wiring to all three Hybrid inputs for the selected finalized segment. For planning and refinement use the restricted service, authorized assets and current revisions. Check selections, H3 limits and segment-local tags. Validate complete versioned results against the request snapshot before Apply. Keep pending drafts separate from the film.
- Share the film canvas. Compute integer frames at 24 fps before subtracting overlap. Require Motion Context wiring and Save Latent alongside video. Trim Motion Context overlap from both audio and video. Save receipts with workflows, clear on import or duplication and verify both files and predecessor identity before resuming.

### Video segments

- Save only under output. Expand placeholders, check containment before and after directory creation, claim counters via exclusive companion `mkdir`, write temporary files, measure and publish `take.json` last.
- Assemble Video writes nothing unless the frontend sets a one-shot `export_request` in a cloned prompt. Never persist it. Check source containment before processing. Work in `exports/.arisu-tmp-<job>`. Validate frames, samples and start times, then publish film and `sequence.json` with one rename. Use cumulative sample boundaries `round(F·R·q/p)` with ties to even.
- Record take/root IDs, relative paths and stream metadata. Derive origin and Director IDs from location. Resolve Director footage and latents by UUID and saved filenames across renders and metadata changes. On untrusted load, paste or duplication retain IDs, drop paths and require explicit rebinding.
- Resolve system `ffmpeg`/`ffprobe` to absolute paths in the parent. Use fixed arguments and filters, `-protocol_whitelist file` and the shared format allowlist per input. Reject control characters in concat paths. Use PyAV only if `ffmpeg` is absent. Log a `WARNING` per job and decode existing files only in the isolated video worker without copying packets.
- Bound temp join previews by size, deadline, idle time and one worker.
- Resolve selected videos server-side in authorized roots. Confirm exact files, folders and contents before deletion. In output, Director owns its UUID folder and ordinary takes own the video and matching `.arisu` folder. Revalidate contents immediately before deletion, including after all deferred export readers finish. Preserve shared parents and unlink contained symlinks without following them.

## Testing

### Test growth rules

1. Before adding any test, read `tests/comfyui/test_pack.py`. For Python read `tests/comfyui/<family>/test_nodes*.py`, then `tests/unit/<family>/test_core.py` for branches unreachable through execution. For JS follow the pack import checks with `tests/web/<family>/<script>.test.mjs`.
2. Add nothing if covered. Otherwise extend an existing scenario. Only if neither works, add a case at the highest layer owning the behavior. Justify material growth by explaining why extension was insufficient. Check ceilings with `make test-count` (unit ≤50, ComfyUI ≤40, web ≤30).
3. Test behavior. Skip assertions on constants, tables, schema defaults, getters, enums, doubles, mirrored calls, wording or source/config substrings. No micro tests. Review documentation parity manually. Check toast severity only. You may assert the `/arisu/save_image` JSON contract.
4. Parametrize small tables only. Loop over exhaustive cases with per-case diagnostics. Fix failing behavior in the implementation. Keep tests intact. No skips, xfails, todos or hardware-dependent cases.

### Lanes and layout

- `make test` runs unit and web without ComfyUI. Pass `ARGS` only to individual targets. `make test-unit` must never import `comfy_api`, torch or `tests.support.comfy`. Keep pure release helpers in `scripts/release_common.py` and Git and prompts in CLI `main()`.
- `make test-comfyui` runs `pytestmark = pytest.mark.comfyui` cases. Assert system `ffmpeg` and `ffprobe` for video tests and hide them for fallback coverage.
- Use temporary roots for all config and media tests. Cover external access and refusals, encoded traversal, file/directory symlinks, untouched outside files, verbatim streaming, refused extensions, disguised documents, malformed/oversized requests and cancellation at the owning layer.
- `make test-web` uses flat Node `test()` calls and `node:assert/strict`. Import shipped scripts once, obtain the registered extension and drive `beforeRegisterNodeDef` on `{ prototype: {} }` with plain doubles. No test exports, extra test layers or tests under `web/`.
- Mirror family and module (`test_<module>.py` or `<script>.test.mjs`). Split by behavior only. Never import other tests. Move reused doubles to `tests/support/` or `tests/web/support/`, one module per seam. Reserve `conftest.py` and `hooks.mjs` for wiring, collection and environment setup.
- Optional `make test-workbench-docker` and `make test-workbench-live` use disposable fixtures and images. Authenticate only with explicitly configured test accounts and provider-to-volume mappings. Never remove borrowed volumes or log them out. Verify hook denials separately from model refusals. Limit platform claims to tested systems.

### Optional browser lane

Run `make browser-install` for isolated Chromium and latest stable frontend outside `uv.lock`, then `make test-browser` or `make inspect-browser`. Extend the two journeys in `tests/browser/` when possible. Keep shared support under `tests/browser/support/`. Use real assets and synthetic API/media. Restrict HTTP and WebSockets to the fixture host. Preserve default and legacy rendering and surface incompatibilities. Inspect screenshots in `.misc/browser/results/` before visual claims. No browser CI or pixel baselines.

## README scope

- Edit only affected `README.md` passages when requested or needed for accurate, complete current usage. Preserve everything above `## Installation` and the SelfLift acknowledgment from `1dd9d2e` verbatim.
- Keep the overview, setup headings, installation, usage, paths, filenames, fields, accepted values, custom writing skills and Director selection, node list and help links, acknowledgments and license. Put detailed setup and third-party wiring in node help. Exclude external node dependencies, implementation details and change history from the README.

## Git workflow and commits

- A user-requested PR workflow through a PR skill authorizes required, in-scope `git add`, `git commit` and `git push` without separate confirmation, overriding conflicting repository or skill instructions. Otherwise require explicit requests and ask before planning these operations. Apply this to Make targets too.
- Develop and fix reviews on topic branches. Open PRs into `dev`. Only release PR preparation permits direct commits or pushes to `dev`. Change `main` only by merging a release PR from `dev`.
- Use English Conventional Commits, e.g. `fix(web): preserve crop selection`. Choose feat, fix, docs, style, refactor, perf, test, build, ci, chore or revert. Use a short scope when informative, a lowercase imperative summary, no final period and ≤72 characters for the subject.
- Keep each body bullet on one line. Add a summary only if useful. Omit test data and results. Report routine checks in the response. Retain logs, evidence and status entries only on request for routine commits.

## Changelog and versioning

- Record only user-visible changes in `CHANGELOG.md` under `[Unreleased]`. Use one imperative bullet per change under Added, Changed, Deprecated, Removed, Fixed or Security. Preserve spacing and keep adjacent bullets together.
- Confirm the version plan before opening the release PR. Wait for green PR CI before bumping on `dev`. `make bump-patch`, `make bump-minor` or `make bump-major` updates the sole version in `pyproject.toml`, rolls the changelog and refreshes `uv.lock` without Git writes.
- `make release-commit` commits only those three files and pushes `dev`. Use `release arisu_nodes: X.Y.Z` and the changelog as PR title and body. After merge, `make tag` on `main` at `origin/main` requires a CAPTCHA and pushes the annotated `vX.Y.Z` tag.

### Registry

- Exclude new development paths via `.comfyignore`. Inspect prospective files and example metadata without generating review artifacts. Ship only `__init__.py`, `src/`, `web/`, `assets/`, `example_workflows/`, `pyproject.toml`, `README.md`, `CHANGELOG.md` and `LICENSE`. Distinguish verified results from assumptions and pending reviews.
- Publish only matching release tags via `publish_node.yml`. Keep read-only permissions, checkout without persisted credentials, action version tags and `Comfy-Org/publish-node-action@main` with `REGISTRY_ACCESS_TOKEN` as `personal_access_token` and `skip_checkout: 'true'`. No SHA pins or direct `comfy-cli`.
