# Prompt Workbench inputs and output

Use this guide when `get_context` returns `workbench: "prompt"`. For a Director task, the root sequence-director document supplies the film and segment rules.

## Write one clip

- Read the user's shot brief from `requirements` and preserve any explicit `trigger_words`. Use `frame_count` at 24 fps or `duration_seconds` for the sampled timeline, and `aspect_ratio` for the canvas. With missing settings, use 6 seconds or 16:9 for the missing value.
- Use `keyframes.first` and `keyframes.last` as the submitted locks, and `references[]` as the active Studio references. Use each reference's `note` with its source.
- `motion.present` selects continuation. When true, read `references/motion-context.md`. The newest predecessor still establishes the opening; an optional `motion.previous_prompt` supplies creative intent and sound direction. Use this clip's own requirements, timing and bindings for what happens next. When false, use the current shot brief and its bound keyframes.
- `motion.context_length` gives the repeated picture frames. `motion.audio_context_length` gives the carried sound in video-frame units. `motion.sample_duration_seconds` is the writing clock. `motion.delivered_duration_seconds` removes the repeated head and `motion.tail_trim_frames` from that clock. Geiru drop removes 17 tail frames on every clip.

## Match the attached media

Pass paths from the skill root to `read_skill`. For example, read the base guide with `{"path":"references/base-en.txt"}`. For media, match the one-based `attachment_index` and asset ID from `get_context` to the images attached to the initial prompt. MCP supplies metadata and writing documents. Each image is a lossless WebP with a maximum longer edge of 4000 pixels.

- A keyframe entry names its `asset_id`. An image reference points to `inspect.asset_ids[0]`. A video reference supplies up to eight chronological `inspect.frames[]`, each with an asset ID and timestamp, in seconds from the start of the selected clip. All its frames describe one video source.
- Audio references have `inspect.type="none"`. Use the user's notes for sound. A video's `include_audio` indicates whether its soundtrack is also an input.
- The ordered `motion.stills[]` show the previous clip. Their timestamps are relative to the earliest observation. Only bound media receive H3 labels.

## Cite the Hybrid inputs

Use numeric media labels for Prompt Workbench. Keep each source's assigned slot throughout the prompt, including when the first source mentioned in a sentence occupies slot 2.

- Number video references in video input order. For audio, count included video soundtracks in video input order, then standalone audio references in audio input order. For example, if only the second video includes sound, its labels are `<Video 2>` and `<Audio 1>`.
- Number image references in image input order. The Hybrid's `frame_picture_tags` determines where bound keyframes occupy Picture slots. With `before_refs`, count bound first and last keyframes before the image references. With `after_refs`, count them afterwards. With `none`, only image references occupy slots. A masked first keyframe loses its opening lock but retains its slot when the mode assigns one.
- When `frame_picture_tags` is absent or unknown, use the slot numbers established by the inputs or an explicit mapping in the brief. With image references alone, numbering starts at 1. Where adding keyframes makes a number ambiguous, identify the image by its role or appearance. Describe a keyframe without an assigned tag by its opening or closing role.

Return one nonempty markdown, text or unlabeled fence containing the finished H3 prompt. Apply the selected writer's structure and length limit to that text. Follow the immutable Workbench policy for requests outside prompt writing.
