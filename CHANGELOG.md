# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Revise selected prompts or the entire film in Director Workbench with one request. Keep the shot structure, timing, assets and writing skills. Optionally update direction and check continuity across segments.
- Follow Director suggestions for unselected segments and correct flagged prompts from **Review Draft**, even when Workbench checks the film in groups. Review and apply the combined changes in one undoable edit.
- Choose which documents a custom director or writer uses for each task with an optional `workbench.json`. Include extra rules for revisions and Motion Context continuations.
- Test a saved **Audio Analysis** profile with one second of synthetic silence to check WAV input and the response format without uploading your recordings.

### Changed

- Limit system instructions and required bundled guide documents to the current Workbench task for Codex, Grok, API profiles and local models. Select **Update CLI** for each installed CLI provider before generating.
- Include the full official MiniMax H3 base guide with both bundled writers and the full reference guide with **with-ref**. Each writing call uses more context and can cost more on metered APIs.
- Cancel a running profile test from Agents settings or stop it by switching tabs or closing the dialog.

## [1.6.0] - 2026-12-30

### Added

- Use saved profiles for Chat Completions APIs or local ComfyUI models to draft prompts in Prompt Workbench and to plan films or revise segments in Director Workbench. Set reasoning effort for supported API models and test each connection with its saved token budget. Director Workbench matches attached images and video stills to their original library assets when a model cites an attachment ID. Follow API replies and provider reasoning in Activity. Both Workbenches accept API streams up to 64 MiB and continue receiving the answer after the reasoning preview fills up. Incoming stream data resets the profile timeout within the 60-minute generation limit.
- Choose separate agents, models and reasoning settings for the director and writer in Director Workbench. Combine API profiles, local models, Codex and Grok Build, or use one model with different reasoning effort for each role. Compact controls in Film Setup leave more room for Film Requirements. Manage shared profiles from Settings at the bottom left.
- Review the destination, guides and their linked documents, selected frames, estimated cost and call limit before API or local generation. Approve segment writing after planning or revision, including when switching providers. Workbench applies each API profile’s rates to its own reported usage.
- Open **Audio Analysis** directly from either Workbench node to analyze clips independently of writing. In Director Workbench, use **Revise Prompt** to analyze only the current segment’s audio selections. Save each node’s **Audio service** selection with the workflow. Eligible clips start checked for upload. On retry, Workbench preselects only as many distinct clips as the remaining attempts allow. Uploads and retries require your approval. Follow each clip’s progress, any reasoning the service shares and the cause of a failed analysis in **Audio Activity**, with optional live updates for services that support streaming. Review voice qualities and speaking style including language, dialect and accent, and save editable results alongside speaker notes. Writing reuses matching results by default without uploading audio. Control reuse beside **Reference Notes** in Prompt Workbench or in the **Film Setup** title bar in Director Workbench. Choose which details of the sample’s performance to include in each draft.
- Choose a custom director independently of the film and segment writers. Add guides under `user/__arisu_nodes/skills/director/` and `user/__arisu_nodes/skills/writing/`. Existing custom writers remain available.

### Changed

- Mark **After references** as the default for **Keyframe Picture Tags** in Director Workbench’s Film Setup.
- Run Codex and Grok film planning and revision in separate Docker tasks for the director and each assigned writer. Retry a failed step without repeating completed work. Use **Update CLI** for each installed provider.
- Have the bundled writers analyze references and plan shots in Prompt Workbench or follow an assigned segment in Director Workbench. Use a character note to keep a reference voice while changing the dialogue and performance. Check each draft's required fields, media tags and 7,000-character limit before accepting it.

## [1.5.0] - 2026-12-15

### Added

- Set one clip number in MiniMax H3 Motion Context Clip Index to load the previous clip and save the current one.

### Fixed

- Load the same Motion Context clip for rendering and Prompt Workbench when an integer constant, a reroute or a basic Math Expression supplies the index.
- Show why Grok generation failed in Prompt Workbench and Director Workbench. Activity includes the HTTP status and recognized error code when available and distinguishes unrecognized errors from missing details. For HTTP 403, Workbench identifies content, subscription or model restrictions only when Grok reports them.
- Show render progress and highlight running nodes when Director Workbench renders a segment or a sequence. Each completed segment updates the preview on its Save Video Segment node.
- Spell out “minutes” in the Target Film Runtime label in Director Workbench.

## [1.4.4] - 2026-12-09

### Fixed

- Center Arisu dialogs in the viewport when opened, including the media browser and Workbench agent settings.

## [1.4.3] - 2026-12-09

### Fixed

- Let image previews shrink with the node in Load Image (Browse), Preview & Save Image, Preview & Save Image (Upscale), and Resize Image. On the classic canvas, a single image can fill a preview larger than its source resolution. In Nodes 2.0, enlarging a preview node gives the extra space to the image below its controls.
- Preserve cached video results when Prompt Workbench prepares motion alongside another workflow on ComfyUI 0.48. Report preparation errors to the requesting client and in the queue history.

## [1.4.2] - 2026-12-07

### Fixed

- Export Assemble Video films with sound on a system FFmpeg 8, and without a system FFmpeg when the film does not end on a whole millisecond. These exports stopped with "the exported film does not match its plan". Save Video Segment now records the exact embedded sample count in the same cases.

## [1.4.1] - 2026-12-05

### Fixed

- Keep Director Workbench assets usable at their saved paths when files are replaced or their timestamps change. Existing workflows retain their crops, clips, and segment bindings.
- Let Workbench agents correct a missing skill document path during generation and report why a tool call was denied.

## [1.4.0] - 2026-12-03

### Added

- Add MiniMax H3 Director Workbench to plan a film from a brief and an asset library. Choose a film-wide writing skill or lock one per segment. Plan each segment with the bindings its writer supports and its own timing and transition, including masked Motion Context continuations with Geiru drop before footage exists. Review and revise individual segments and resume rendering from the latent saved beside each take's video.
- Add Save Video Segment to keep each render as a separate project take with an MP4, a take record, and uncompressed audio for editing. AV1 takes preserve small brightness changes at the start of the segment.
- Add Assemble Video to arrange saved takes and existing videos, import Director takes in film order, preview joins with sound, and export versioned films. Review and confirm file deletions from configured media directories.
- Add MiniMax H3 SelfLift Progressive Sampler for low-resolution sampling followed by full-resolution refinement, with optional learned latent upscaling. With a masked Motion Context hold, the learned lift uses the shared frames to preserve surface colors and fine detail throughout the continuation. With Geiru drop, SelfLift also uses the previous clip’s dropped tail to match brightness and color at the join. [Original sampler by facok](https://github.com/facok/comfyui-SelfLift)
- Add MiniMax H3 Unpack Video Settings to expose canvas dimensions, frame count, aspect ratio, and upscale settings as individual outputs.
- Add independent settings to save and restore the stacking order of overlapping nodes in workflows and subgraphs.
- Add a Grok context window setting shared by Prompt Workbench and Director Workbench.

### Changed

- Replace Prompt Workbench’s motion notes with the previous clip’s saved prompt and up to five seconds of delivered stills. Both Workbenches time new action and dialogue around the masked picture overlap, the carried soundtrack and the 17-frame Geiru tail cut.
- Allow Workbench agents up to 60 minutes to generate a draft after input preparation. Identify outdated agent images before generation and show which provider needs **Update CLI**.

### Fixed

- Use Hybrid's input order for numbered media references in Prompt Workbench drafts, including when the shot mentions the second input first.
- Prevent repeated activity updates from interrupting long Workbench jobs, preserve large writing references for Grok, and report provider errors when generation fails.
- Load MiniMax H3 checkpoints with stacked PDD output heads in native mode when the installed ComfyUI loader supports them.
- Preserve Path Builder's width when adding or removing a field.

## [1.3.2] - 2026-10-12

### Added

- Add an Anima example workflow and preview using Path Builder and Preview & Save Image (Upscale).

### Changed

- Match the optional Agents shortcut to ComfyUI's compact toolbar buttons with a borderless style, smaller icon, and subtle keyboard focus.

### Fixed

- Fix Grok Prompt Workbench image activation when the CLI reports the approved policy hook from multiple configuration sources, and show candidate-validation progress and failures in build logs.

## [1.3.1] - 2026-10-10

### Fixed

- Restore pack loading and MiniMax H3 reference-audio processing on current ComfyUI releases without torchaudio, while preserving older-release support.

## [1.3.0] - 2026-09-25

### Added

- Add MiniMax H3 Model Loader with `native` loading and experimental `hybrid` AdaLN replacement over an inclusive block range, an independent final-AdaLN toggle, source-checked native reload support, mode-first controls, and visible disabled `hybrid` settings in `native` mode; preserve model selections and node size across mode changes and workflow restoration, and update the example workflow to use the new loader.

### Changed

- Make Resize Image an output node so queuing a workflow previews the resized image even when its outputs are unconnected.

### Fixed

- Fix Resource Studio video playback conversion failing with PyAV 18.1.0 after the first frame.

## [1.2.4] - 2026-09-20

### Added

- Add an Enable motion context switch at the right of the Prompt Workbench section header, available when both motion sockets are wired; preserve connected wires and saved motion settings when disabled.
- Show elapsed agent generation time in Prompt Workbench and Generation Results, retaining the final duration.

### Fixed

- Treat Motion Context continuation clips as missing the first-frame lock in bundled Prompt Workbench skills, keep unfinished motion through the airlock, and invent a full clip story from a thin brief.
- Preserve the expanded or collapsed Motion Context section in Prompt Workbench across panel refreshes and connection changes.
- Prepare Prompt Workbench settings and references on CPU without waiting for video generation; isolate queued motion preparation caches while retaining normal memory-pressure relief.
- Stream Grok Prompt Workbench thoughts during generation and drain provider output promptly without waiting for a completed round.
- Allow Grok Prompt Workbench generation while MCP startup is pending and report clearer, bounded provider validation errors.

## [1.2.3] - 2026-09-17

### Fixed

- Resolve same-graph Set/Get routes for settings ownership and Workbench reference notes, refresh source changes, and reject stale or broken routed bundles.
- Fix Prompt Workbench generation with Get nodes and root-to-subgraph connections by resolving their upstream sources through a shared execution map.

## [1.2.2] - 2026-09-17

### Changed

- Show Codex and Grok thoughts in Prompt Workbench Activity, with agent responses, tool metadata, and loaded skills collapsed; review generated prompts in the Output Prompt tab.
- Keep Prompt Workbench generation and reviewed results through context, resource, settings, connection, and output edits, Undo/Redo, and open-workflow tab switches; apply results independently of later context changes.
- Raise Prompt Workbench's prepared-image limit to 32 MiB and container temporary space to 512 MiB; stream Grok's initial JSON prompt within a 384 MiB budget covering images, text, and metadata.
- Attach prepared images directly to Prompt Workbench agent prompts, with applied crops, a 4000-pixel maximum edge, and up to eight stills per video clip; transfer only metadata and selected skill text through MCP.

### Security

- Isolate Resource Studio and Prompt Workbench media workers from host secrets and Python environment overrides.
- Bound Prompt Workbench text reads and reject symlinks and non-regular files for context, skills, model catalogs, instructions, and tool audits.
- Restrict Prompt Workbench agents to prompt generation with immutable tool policies, isolated CLI state, read-only mounts, stream-only output, and rejection of mixed prohibited requests.

## [1.2.1] - 2026-09-15

### Changed

- Use consistent capitalization for node buttons, dialog fields, headings, and UI labels while preserving lowercase wired input/output labels and existing workflow values.
- Use standard red, yellow, and pale-blue node presets for Load Image/Resource Studio, Preview & Save Image, and Prompt Workbench; unify custom panels and dialogs with theme-aware media colors, prominent contrasting background-task buttons, and consistent hover/focus states. Use amber for Workbench generation and agent operations, blue for Apply confirmations, and retain native Save-button colors with subdued Cancel and navigation controls. Distinguish crop Reset and Auto-Crop tools with muted blue outlines and a separate confirmation group.
- Combine Workbench activity and the latest output in an always-available Generation results dialog, with explicit Apply actions and completion notifications instead of automatic review popups. Keep activity and unapplied output out of workflow copies.
- Consolidate Workbench model and reasoning preferences into `config.arisu.jsonc`, preserving comments and media-root settings.

## [1.2.0] - 2026-09-14

### Added

- Add MiniMax H3 Resource Studio to arrange, crop, trim, and mute keyframes and mixed media references, with timeline clip editing, media previews, and original-source Hybrid processing.
- Add MiniMax H3 Prompt Workbench with editable finalized text, resource and motion-context preparation, Docker-isolated Codex/Grok generation, live agent activity, and draft review before Apply.
- Bundle `with-ref` (default) and `no-ref` Prompt Workbench skills, support administrator-owned custom skills, and provide shared agent management with login, logs, and an optional Agents menu shortcut.
- Add aspect-ratio and `video_settings` bundle outputs to both MiniMax H3 Video Settings nodes, with bundle inputs on both Hybrid variants.
- Add per-keyframe resize, crop, pad, and stretch settings to both MiniMax H3 Hybrid nodes.
- Add inline names and renaming for saved Load Image browse paths.
- Add a ComfyUI setting for the default Load Image browse location, supporting configured roots and named bookmarks with fallback to `input`.

### Changed

- Coordinate MiniMax H3 settings and resource advertising across queueing and API exports, retain toggles across workflow loading and duplication, resolve competing advertisers per category, and reject missing sources or conflicting resource inputs.
- Place `video_settings` at output 0 of both Video Settings nodes; rewire existing outputs to their shifted slots or use the updated example workflow.
- Rename Video Settings `advertise` to `advertise_settings`; saved workflows retain the flag, but API-format exports must use the new key.
- Center-crop the first Hybrid keyframe by default instead of stretching it; API-format exports must supply the eight `first_frame_*` / `last_frame_*` fitting keys.
- Replace custom crop ratios with Free for unmatched saved crops and add a `21:9` preset.
- Improve Browse with media loading indicators and queued thumbnail requests, and move Load Image input/output shortcuts into the toolbar.
- Refresh the Arisu icon and add a light variant for the Agents shortcut.

### Fixed

- Preserve each image's applied crop ratio across Load Image and Resource Studio workflow reloads, including Free, and discard draft changes on cancellation.
- Preserve Hybrid dimensions across resource ownership changes and restore all Arisu nodes' saved sizes when reopening workflows, including manually minimized nodes.

## [1.1.2] - 2026-09-11

### Added

- Show the selected Load Image filename above Browse, with the full name available on hover.
- Add Codex project support with shared agent rules, a release PR skill, and a linked ComfyUI environment template.

### Changed

- Accept only PNG, JPEG, WebP, BMP and AVIF in Load Image (Browse); TIFF, GIF, SVG and other types are no longer listed or loaded.
- Render cropped Load Image previews as full-size WebP; Browse thumbnails remain the only resized previews.
- Handle static images only in Load Image (Browse): Browse no longer lists animated PNG, WebP or AVIF files, and the output is always one image.
- Show the browse dialog's current path as read-only text; navigate with the tree, up, roots, saved locations and thumbnails.
- Clear Load Image selections silently, including when removing legacy location wires.
- Preserve Load Image selections when reopening saved workflows or existing tabs, and require Browse reselection after workflow imports, insertion, or node/workflow duplication.

### Fixed

- Speed up Load Image (Browse) previews and the crop dialog by streaming the original file, as Load Image does, instead of re-encoding it as PNG.

### Security

- Move external image roots to protected `user/__arisu_nodes/config.arisu.jsonc`, support comments, and create an empty template on first startup without overwriting existing files; require manual migration from the old pack-local allowlist.
- Clear imported image selections before previewing and prevent delayed previews or dialog results from restoring stale paths.

## [1.1.1] - 2026-09-10

### Changed

- Select Load Image locations only through Browse in the node UI, preserve hidden selections in workflows, and require reselection when loading legacy wired locations.

### Security

- Contain image loading and browsing within configured roots, preserving external libraries through a local JSON allowlist and requiring reselection of legacy absolute paths.
- Prevent temp-preview and output-path symlink escapes, validate complete save batches before work, and create output files without overwriting existing targets.
- Serve decoded raster previews instead of source files, reject SVG and disguised document formats, and keep internal errors and physical root paths out of HTTP responses.
- Limit save requests to 1 MiB and 256 previews, and keep one save worker active until completion even after client cancellation.

## [1.1.0] - 2026-09-09

### Added

- Add the `ArisuLoadImage` node (category `Arisu Nodes/Common`), **Load Image (Browse)**: load one image from any path on the host, absolute, `~`, or relative to the input directory, with a `browse` button that opens a directory browser (a tree of the home directory and the mounted disks, input and output shortcuts, a list of saved directories kept in the ComfyUI user's settings, thumbnails, an image-name filter) served by two new routes, `/arisu/browse` and `/arisu/view`; the file is read in place, nothing is uploaded or copied, the picked image is shown on the node at its own resolution, the accepted file types match Load Image, and the one output is the `image` batch.
- Add a `crop…` button to **Load Image (Browse)** that opens a crop dialog on the picked image: draw, move and resize a box with the mouse, free or at a preset or custom aspect ratio remembered until another image is picked; the crop is saved with the workflow (a hidden `crop` input), previewed on the node, cut from every frame at run time, and never resized or padded; `/arisu/view` accepts a `crop` parameter.
- Add the `ArisuResizeImage` node (category `Arisu Nodes/Common`), **Resize Image**: resize an image batch to a size by cropping at a chosen anchor, padding with a colour, fitting, or stretching, snapped to a pixel grid, with only `width` and `height` on the node; `resize_method`, `mode`, `pad_color`, `crop_position` and `divisible_by` are edited as drop-downs and fields in a dialog behind a `settings…` button and saved with the workflow; the result is previewed on the node after a run, the outputs are the `image` and a `mask` marking the padding, and the resize runs on the CPU.

### Changed

- Calm the browse dialog: tree rows no longer animate, the image cards rise only on entering a directory, and the tree keeps its scroll position when a folder is expanded.

### Removed

- Remove the experimental `ArisuMiniMaxH3ContextLatentResize` node, **MiniMax H3 Context Latent Resize**, along with its help page.

## [1.0.2] - 2026-09-08

### Changed

- Ship only the runtime files in the Comfy Registry archive, leaving dev tooling and the test suite out of a ComfyUI-Manager install.

## [1.0.1] - 2026-09-08

### Added

- Add the pack icon, shown on the Comfy Registry and in ComfyUI-Manager.

## [1.0.0] - 2026-09-08

### Added

- Add the `ArisuMiniMaxH3HybridToVideo` node (category `Arisu Nodes/MiniMax H3`): MiniMax H3 conditioning with first/last keyframes and image, video, and audio references in one node, with a `frame_picture_tags` widget choosing how the keyframes are numbered for the prompt.
- Add the `ArisuMiniMaxH3HybridToVideoAdvanced` node (category `Arisu Nodes/MiniMax H3`): the hybrid node with `target_width` / `target_height` inputs and a third `positive (upscaled)` output whose keyframes are encoded at the upscaled size, for two-sampler latent-upscale workflows; reference images are sized for each pass, and keyframes or references already at a size are not resampled or encoded again.
- Add the `ArisuMiniMaxH3ContextLatentResize` node (category `Arisu Nodes/MiniMax H3`, beta): resize a saved MiniMax H3 AV latent to a new resolution for the `context_latent` input of motion-context clip chaining, decoding, lanczos-resizing, and re-encoding the video stream with the H3 video VAE while the audio stream and frame count pass through untouched.
- Add the `ArisuMiniMaxH3VideoSettings` and `ArisuMiniMaxH3VideoSettingsUpscale` nodes (category `Arisu Nodes/MiniMax H3`): canvas size from an aspect ratio and a megapixel budget, frame count from a duration in seconds, and for the upscale variant the target size of a latent-upscale pass; with `advertise` switched on (off by default) they drive every hybrid node in the same graph without a link, greying out its size and length widgets immediately and refusing links into them.
- Add the `ArisuPathBuilder` node (category `Arisu Nodes/Common`): join separate text fields into one `/`-separated path for `filename_prefix` inputs, with a `+ field` / `- field` button row that shows up to 16 fields and removes a field's input socket along with the field.
- Add the `ArisuExtractLastImages` node (category `Arisu Nodes/Common`): keep the last N images of a batch, capped at the batch size.
- Add the `ArisuPreviewSaveImage` node (category `Arisu Nodes/Common`): preview an image batch and pass it through unchanged; a run saves nothing, and a `save` button writes the previewed images under ComfyUI's output directory at `path` (Save Image's `filename_prefix` rules) without queueing a run.
- Add the `ArisuPreviewSaveImageUpscale` node (category `Arisu Nodes/Common`): the preview-and-save node with an `upscale_model` combo listing the installed upscale models; the save button upscales the previewed images with the selected model, the way Upscale Image (using Model) does, and `none` saves the original size.
- Add the ComfyUI extension entrypoint exposing the node list and the `./web` directory for frontend assets.
- Add project scaffolding: `src` layout, GPL-3.0-only license, README, ruff configuration, and a uv lockfile.
- Add CI workflows: linting and the unit lane on Python 3.10 and 3.13 for pull requests, the ComfyUI lane weekly against ComfyUI's latest release, and publishing to the Comfy registry on tag.
- Add two test lanes: `tests/unit` runs without ComfyUI, `tests/comfyui` loads the pack the way ComfyUI does and runs on ComfyUI's interpreter via `scripts/test-comfyui.sh`.
- Add a `Makefile` (`make help`) wrapping install, tidy, lint, test, and build, and run CI through it.
- Add `make comfyui-path`, which prints the ComfyUI install root that the ComfyUI lane and the repo's hard boundary resolve to.
- Add the release flow: `make bump-patch|minor|major`, `make release-commit`, and a CAPTCHA-gated `make tag`, plus the `/release-pr` Claude skill that opens the release PR.
