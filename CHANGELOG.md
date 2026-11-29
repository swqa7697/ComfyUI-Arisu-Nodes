# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Choose a supported Grok context window in the shared Prompt and Director Workbench agent settings, or follow the selected model’s default.
- Add MiniMax H3 Unpack Video Settings to extract canvas dimensions, generation frame count, aspect ratio, and upscale values from Director Workbench or either Video Settings node. Bundles without upscale values yield a factor of 1.0 and the original canvas dimensions.
- Add independent Save Node Layer Order (default off) and Restore Node Layer Order (default on) switches under Arisu Nodes → Workflow settings to preserve overlapping node order across workflows and subgraphs, including workflows without Arisu nodes.
- Add MiniMax H3 Director Workbench to plan a film from one free-form brief, review how the plan covers its requirements, and revise individual segments with the full plan and stills sampled directly from the preceding take’s verified video, even after its latent is removed. Start a fresh plan from the current requirements, settings and library with Clear all segments in Film Setup. Undo restores the applied plan and its render records. Select a segment from its card and use **Edit** to open its editor with separate prompt, direction, asset and writing skill, and revision sections. Choose any fixed duration or range from 5 to 15 seconds per segment, with automatic H3 frame alignment. Director times segments to the action and plans cuts around the visual details each segment can carry forward. An optional total runtime in minutes guides the pace. Use consistent hover feedback for asset controls. Drag to reorder library assets, identify muted assets by their dimmed grayscale cards, and open crop and clip editors from library or segment thumbnails. Plan with active library assets and bind each preview image or video still to its original source. Restore a removed or muted source to apply a pending draft. Preserve the selected agent with the workflow, including Undo and Redo. Review complete segment prompts with independent length limits. Extract a single JSON code block from surrounding commentary. Report incomplete plans, invalid or unread writing skills, and confirmed output limits separately. Review drafts, render individual segments, and resume a sequence with its saved Motion Context. Keep the starting widget settings, including rgthree Power Lora Loader values, throughout a render sequence. Resolve rgthree Seed controls for each queued segment and include its actual seed and selected segment in the workflow metadata. Render with SelfLift or a guided ComfyUI sampler, saving and decoding the same final latent. Film Setup can trim the last 17 frames of each shot with Motion Context v0.8 Geiru drop and account for them in the plan, timeline and render records. Render through Save Video or Save Video Segment; with a project, each take is stored under the project's `director/` folder, and its video stays available for assembly after the latent is removed.
- Add Save Video Segment to save each render as a new take under a project: an MP4 in H.264, H.265 or AV1 with a selectable CRF, a take record, and the sound as float PCM. Choose the project directory with `project_prefix` and the file name with `clip_name`; earlier takes are never replaced. Director renders store an unnumbered clip and continuation latent per take, with stable film and segment identities. The v0.8 workflow records the shot prompt, overlap and tail trim in each latent.
- Add Assemble Video to build a film from saved takes, Director renders and existing videos. Choose clips by thumbnail and duration, open a separate preview from the thumbnail, and browse Director takes by segment number in film order. Import the current Director takes in film order, with confirmation before replacing an existing edit. Each imported take keeps its UUID, segment, predecessor and PCM soundtrack. Reorder, replace and exclude takes, loop each join with sound, optionally apply a bounded colour match or a short click fade, and check the planned frame count, duration and per-track operation before exporting. Select videos from any configured media root and confirm deletion in one dialog. Deleting a Director take removes the entire UUID folder, including its latent and all clips. Deleting an ordinary take removes its video and dedicated `.arisu/` folder. Each export is a separate version with a record of its sources. Compatible video is copied without loss and sound is encoded once on a continuous sample timeline. Uses the system FFmpeg, with a PyAV fallback that logs a warning.
- Port the original MiniMax H3 SelfLift Progressive Sampler to Arisu with single-conditioning sampling at CFG 1.0, SelfLift-zero correction and optional learned latent upscaling. [Original sampler by facok](https://github.com/facok/comfyui-SelfLift)
  - Fix high-resolution tiled sampling for Motion Context workflows that use timed audio anchors or combine video anchors with visual references. All tiles contribute to the soundtrack. Tiling remains experimental and defaults to off because it can change both picture and sound.
  - Carry native H3 video and audio masks through both sampling resolutions, including Motion Context v0.8 masked holds and gradual sound release. Use the prepared latent directly in the bundled workflows.
  - Address brief blur at clip starts and reduce color changes where Motion Context clips are joined. The learned lift runs existing LBH-compatible 3D checkpoints through ComfyUI’s native H3 upscaler. For low-resolution guidance, the sampler resizes Arisu keyframe images before VAE encoding and encodes the previous clip’s resized tail as one continuous video. After upscaling, the known motion overlap calibrates latent channels without another VAE pass through the video body.

### Changed

- Let Prompt Workbench use the same Geiru drop switch as Motion Context to sample the actual join and reserve the trimmed tail when writing dialogue and action.
- Omit image crop coordinates, video and audio trim ranges, and source timestamps from Prompt Workbench agent context.
- Sample the previous clip’s final five seconds at half-second intervals for Prompt Workbench while keeping prompt timing tied to the selected H3 context length. Provide separate visual and audio notes and carry described sounds, including background music, into the next clip unless Requirements explicitly change them.

### Fixed

- Extract a single markdown, text, or unlabeled code block in Prompt Workbench, preserving the prompt’s indentation and line breaks when the agent adds an introduction or closing remarks.
- Deliver complete job context and writing references to Grok in Prompt and Director Workbench when a tool result exceeds 20,000 bytes.
- Detect outdated Codex and Grok images before Workbench generation and show which provider needs **Update CLI**.
- Prepare full-length video references in Prompt Workbench when the container and the decoder round the final frame's end time one timestamp tick apart.
- Show the reported cause of Codex and Grok generation failures in Workbench status and activity, including request limits, service interruptions, and Grok model refusals. Report an empty final response even if the agent sent draft text earlier. Let Codex finish reconnecting or switching to HTTPS during the same generation.
- Give Workbench agents up to 60 minutes to generate a prompt or film draft after input preparation finishes, and report timeouts separately from cancellation.
- Prevent repeated Grok and Codex activity snapshots from exhausting the Workbench log budget during long generations, while preserving complete activity text and output limits.
- Use ComfyUI’s Load Diffusion Model for MiniMax H3 native loading so checkpoints with stacked PDD output heads pass through to the installed loader.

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
