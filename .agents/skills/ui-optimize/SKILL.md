---
name: ui-optimize
description: "Improve ComfyUI-Arisu-Nodes panels with local UI skill discovery, real-browser before/after comparisons and interaction checks. Use for responsive layout, accessibility, interaction, motion or screenshot-driven usability improvements."
---

# Optimize the ComfyUI frontend

Work from this development checkout. Use `/ui-optimize` in Claude Code or
`$ui-optimize` in Codex.

Read the [optional browser lane instructions](../../../AGENTS.md#optional-browser-lane)
and the [owning journeys](../../../tests/browser/test_panels.py). Render the shipped extension
in the real ComfyUI frontend using the existing fixture host.

## Discover design and motion companions on every run

Before choosing changes, search the current catalog and inspect local UI skills under
`~/.agents/skills` when present. Search descriptions for design, accessibility,
responsive layout, testing, input and motion guidance beyond the examples below.
Check frontmatter and invocation metadata. Respect user exclusions and explicit-only
settings such as `disable-model-invocation` or `allow_implicit_invocation: false`.

Select only relevant, permitted companions. Announce each exact canonical name,
including any plugin namespace, before use. Read the selected instructions at the
catalog paths. Do not install, fetch or copy companions. If none are available,
report the limitation briefly and continue with the browser procedure below.

| Companion | Use in this checkout |
| --- | --- |
| `emil-design-eng` | Use for hierarchy, spacing, interaction and visual feedback. Include a Before/After/Why table for UI code review. |
| `find-animation-opportunities` | Assess the target during baseline inspection, even when motion was not explicitly requested. Record justified candidates and why others were rejected. |
| `animate` | Assess a concrete candidate if discovery is unavailable, or implement a justified transition with interruption, exit and reduced-motion behavior. |
| `remove-animations` | Remove distracting or slow motion and check visibility, focus and cleanup after removal. |
| `animation-performance` | Diagnose dropped frames or expensive rendering with a browser recording or profile. |
| `review-animations` | Review existing or changed motion for a focused motion review. |
| `improve-animations` | Conduct a broader motion audit or produce a roadmap. |
| `mobile-native` | Check touch interactions, scrolling or mobile inputs. |
| `apple-design` | Preserve continuity in gestures such as dragging a crop handle. |
| `break-ui` | Exercise contract-bounded worst-case data for a dedicated stress assessment. Keep diagnostic controls in the development fixture. |

Honor explicit-only policies, including those for `prototype` and `pick-ui-library`.
Keep discovery and audit passes read-only. For an improvement request, carry justified
findings through implementation and verification. For an assessment, report the findings.

Evaluate motion by frequency, purpose, speed and function. An occasional dialog opening
may benefit from visual continuity. Canvas dragging, keyboard commands and frequent
generation or playback updates need immediate feedback. Use existing ComfyUI widgets,
DOM, CSS or the Web Animations API when appropriate. Preserve focus, undo, teardown and
useful reduced-motion feedback. If no candidate improves the scoped task, record why.

## Establish the target and baseline

- Start with the reported problem. Without a named panel, inspect Resource Studio
  and Prompt Workbench first. Trace `WEB_DIRECTORY` in `__init__.py` through the
  relevant `app.registerExtension` hook to the widget, state owner, owning
  `tests/web/` regression and browser fixture. Reuse `web/js/common/theme.js`,
  `dom.js` and existing widgets. Keep `common` independent of `minimax_h3`.
- Preserve the existing ComfyUI design language and default appearance. Do not add a theme
  matrix, adopt a new design system, or redesign unrelated panels without that scope.
- Run `make browser-install` once at the beginning of a new optimization task to refresh the
  latest stable frontend in `.misc/browser/env/`. Keep that version throughout
  the comparisons. Never pin or downgrade to make tests pass.

Choose the matching journey in `tests/browser/test_panels.py` for a fresh baseline.
Source paths in the table are relative to `web/js/`.

| Panel and source | Browser command | Result directory prefix |
| --- | --- | --- |
| Resource Studio (`minimax_h3/resource_studio.js`), native nodes and layers | `make test-browser ARGS="-k resource_studio"` | `studio-` |
| Load Image and previews (`common/load_image.js`, `common/preview_save_image.js`) | `make test-browser ARGS="-k resource_studio"` | `image-previews-` |
| Prompt and Director (`minimax_h3/prompt_workbench.js`, `minimax_h3/director_workbench.js`), Assemble Video (`common/assemble_video.js`) | `make test-browser ARGS="-k prompt_workbench"` | `workbench-` |

Use `make test-browser` for both journeys. The loopback fixture uses synthetic
APIs and media with Nodes 2.0 disabled. Use `make inspect-browser` for optional
desktop exploration. Keep the same Chromium, fixture, zoom, pixel ratio, theme,
locale and state at 1440×900 and 1024×768. Retain the 390×620 Director dialog
check when relevant.

- Open the actual PNGs in `.misc/browser/results/<prefix><width>/`, for example
  `.misc/browser/results/image-previews-1024/`. Read `diagnostics.json` and inspect
  `trace.zip` to investigate failures. DOM text alone cannot establish appearance.
- Before rerunning, copy the relevant baseline screenshots and diagnostics to a fresh
  `.misc/browser/reviews/<task>/before/` directory. Each run replaces scenario outputs.
  Save matching final captures in `after/`. Record the revision, relevant local edits,
  commands, viewports and browser/frontend versions alongside sanitized diagnostics.
  Keep subsequent comparison copies under that same task directory, logs under
  `.misc/browser/logs/`, and temporary scripts under `.misc/browser/scratch/`. Create no files
  directly in `.misc/` and no tracked screenshot baselines or review reports. Follow
  session rules for disposable files and leave `.tmp/` untouched.

## Inspect, change, render and compare

1. Set an observable goal based on the baseline. A node resize might need to keep
   labels readable, primary actions reachable or dialog controls free of clipping.
2. Check relevant states including empty and populated content, long labels and text,
   loading/error/unavailable states, crop/clip or review/settings dialogs, and canvas zoom and
   node resizing. Judge hierarchy, spacing, alignment, text contrast, control density, focus,
   keyboard access, scrolling, and whether the next action is clear. Check Escape,
   focus containment and return, touch targets and keyboard alternatives to drag.
3. Make a focused change in the shipped frontend. Preserve workflow values, undo behavior,
   selection provenance, path authorization, and async cancellation. Preserve
   LiteGraph hook receivers, return values and vetoes. Check `selection_context.js`
   for media restoration and `workbench_sessions.js` for job and draft lifetimes.
   ComfyUI loads every shipped JS module. Keep test helpers out of `web/`.
4. Run the affected browser journey and `make test-web ARGS="--test-name-pattern=name"`
   with a matching scenario name. Confirm the test ran. Reuse or extend the
   owning scenario according to the repository's test-growth ladder. For an uncovered UI,
   extend the real-frontend fixture/journey enough to exercise it before claiming improvement.
   Keep fixtures faithful to actual route and schema contracts, with synthetic data only.
5. For changed motion, exercise entry and exit, rapid reversal, keyboard input, and relevant
   pointer types. The [browser harness](../../../tests/browser/support/harness.py) requests
   reduced motion by default. Keep that coverage and also exercise the same state with
   Playwright's `page.emulate_media(reduced_motion="no-preference")`. Use a recording or
   performance trace for timing or smoothness claims. Record any unverified device behavior.
6. Open the new screenshots at both viewport sizes and compare the same state with the saved
   baseline. Verify interactions through real browser mouse and keyboard input,
   including repeated input. Check for displaced controls, clipped content, broken
   media, lost focus or new console errors. Preserve useful comparison
   screenshots under `.misc/browser/reviews/<task>/` before the next run.
7. Keep the change only if the evidence supports it. Otherwise revise or undo that batch while
   preserving unrelated user work. Continue until the requested problems are resolved and the
   affected states remain usable. Stop polishing once those criteria are met.

A green test does not prove good appearance. A screenshot does not prove an interaction works.
Use both. Do not weaken layout assertions, hide errors, shrink the viewport coverage, or remove
controls merely to obtain a green run. Distinguish a frontend compatibility failure or incorrect
fixture from a defect in the shipped UI. Do not add diagnostic exceptions to conceal failures.

## Finish with evidence

For implementation work, run `make tidy`, then `make lint test`, the full
`make test-browser`, `make test-count` and `make build`. Check `.agents/comfyui-env.md`
and `make comfyui-path` before install-dependent checks. Use the read-only
`make test-comfyui` wrapper when schema, Python integration or frontend imports change
and before requesting a manual live-install E2E, as required by the project rules. After any
final rendering change, inspect freshly regenerated screenshots again. Update user-facing help
or README only as needed under AGENTS.md. Record user-visible changes under Unreleased.

Report Before/After/Why, the selected companions, the motion decision, checks run, browser
and frontend versions, and remaining limitations. Link directly to representative before/after
PNGs using the session's screenshot-access guidance. If browser setup or image viewing is unavailable, complete
independent work and report the gap in visual verification. Do not substitute mock renders
or claim the UI is verified. Clean up owned previews when no longer needed.

The fixture cannot establish live backend, model or agent correctness. Never restart the
live service, use the live installation as a destination or generate with a real account.
A UI polish request alone grants no permission to stage, commit, push or publish.
