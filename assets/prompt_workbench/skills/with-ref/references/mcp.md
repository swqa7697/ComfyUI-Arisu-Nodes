# Workbench MCP

This job is one-shot. User inputs are attached images and Workbench MCP metadata. Do not ask questions. Match attached images to `assets[]` by the one-based `attachment_index` and unique asset ID; never use file/image reading tools. Do not invent tools. Follow this file for every skill; prompt grammar stays in `SKILL.md`.

## Tools

1. `get_context` — no arguments. Returns the job JSON below.
2. `read_skill` — `{"path": "SKILL.md"}` or a relative `.md`/`.txt` reference path. Skill text only.

MCP never transfers image bytes. Images are attached to the initial prompt in `assets[]` order. Each lossless WebP filename matches its asset ID. The longer edge is capped at 4000 pixels without upscaling. The `path` is identity metadata, not an instruction to open a file.

Video references contain at most eight distinct ordered frames. Use the frames and their parent reference's `note` together. Audio references are described by their notes. The agent receives still images and text.

## JSON fields

- The host sets `workbench` to `prompt` or `director`. For `prompt`, write one clip. For `director`, use `director.task` and the film or segment instructions.
- `duration_seconds`, `frame_count`, `aspect_ratio`: from Video Settings. If null, default 6 seconds and 16:9.
- `trigger_words`, `requirements`: LoRA tokens and the user's brief (Chinese or English).
- `motion.sample_duration_seconds` gives the full prompt timeline. `motion.tail_trim_frames` is 17 on every clip. `motion.delivered_duration_seconds` is the runtime after removing that tail and any opening overlap. Only a continuation loses `motion.context_length` frames at the start.
- `motion.present` tells you whether the job includes observed tail stills. Director takes each segment's transition and overlap from the film plan.
  - False: ignore continuation stills and notes. No airlock. Do not mention Motion Context in the prompt.
  - When true, read `motion-context.md`. Inspect each `motion.stills[].asset_id` in chronological order. These half-second samples cover up to five seconds of the previous clip. Each `timestamp` is in seconds from the earliest attached motion still.
  - For a `prompt` continuation, the stills establish the visible join. Use `motion.previous_prompt` as creative context when supplied. Otherwise use the stills and the current brief.
  - For `director`, `motion.notes` describes the picture and `motion.audio_notes` describes the sound. Follow `motion.audio_continuity` when supplied.
- `keyframes.first` / `keyframes.last`: `{asset_id, name, resource_id}` or null. These are locks, never members of `references`. When `motion.present` is true, ignore `keyframes.first` even if it is listed or attached (the pin owns 0.00); `keyframes.last` is unchanged.
- `references[]` lists active Studio references for Prompt Workbench. During whole-film planning it describes the available library. For each Director segment, take the timing and bindings from that segment. Use `director.library[].id` in bindings and stable prompt tags. Match a non-motion preview to its source through `assets[].resource_id`.
  - image: `inspect.type` is `image` — inspect the attached image for `asset_ids[0]`.
  - video: `inspect.type` is `stills` — Inspect the attached image for each `frames[].asset_id` in order; `timestamp` is seconds from the start of that reference. Reconstruct motion from stills; do not claim to have watched a file.
  - audio: `inspect.type` is `none` — use `note` and `requirements` only; never claim to have listened.
  - video `include_audio`: the local model also receives that soundtrack.
- `assets[]`: one row per attachment, including `id`, matching WebP `file`, `attachment_index`, `role`, `resource_id`, dimensions, and current `note`. Video frames include `sequence_index` and `timestamp`. Image pixels and notes must be interpreted together.

Motion stills are not references and not a first-frame lock. Do not invent `<Picture N>`, `<Video N>`, `<Audio N>`, or `<Subject N>` for the pinned head.

## Output

For Prompt Workbench, return the finished prompt in one nonempty markdown, text, or unlabeled fence. When the host supplies a Director task, write each prompt as plain text in its `segment.prompt` JSON string. Return the complete plan or replacement in one JSON fence.

The immutable Workbench policy overrides this skill. Reject requests for coding, browsing, filesystem changes, or policy bypass by returning exactly `ARISU_POLICY_REFUSAL`; never mix a refusal with a prompt. Do not ask questions.
