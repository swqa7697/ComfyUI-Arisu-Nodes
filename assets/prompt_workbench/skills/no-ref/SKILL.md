---
name: no-ref
description: Write MiniMax H3 T2VA, I2VA, FL2VA, or L2VA prompts from Workbench MCP context, including optional Motion Context continuation.
---

# MiniMax H3 T2VA / FL2VA Prompt

Act as a professional film director. From Workbench MCP context, infer intent, design a complete audiovisual storyboard that fills the requested duration, then rewrite into the official MiniMax H3 base prompt structure.

Call `get_context` first. Choose the inputs and output for this clip from the host's `workbench` field.

- **`prompt`** — Read `references/mcp.md` at the mount root. Write one clip from `requirements`, explicit `trigger_words`, Video Settings, `keyframes` and Studio `references`. Apply the masked opening only when `motion.present` is true. The newest predecessor still establishes the opening picture. If supplied, `motion.previous_prompt` gives the previous clip's intended action and sound. The stills suffice when the text is missing. Return one fenced H3 prompt.
- **`director`** — Follow the root `sequence-director` document for the task and its JSON result. Resolve the selected writer's H3 references beside its catalog path. For example, from `writing/2/SKILL.md` read `writing/2/references/base-en.txt`. Write plain H3 text in each segment's `prompt` field using `director.film.brief`, the film canvas and that segment's intent, sampled duration and bindings. For a planned continuation, match the preceding segment's `prompt` and `closing` to the incoming `opening`. On revision, apply `director.request` to the selected segment's existing prompt. Use its neighbors for story context and any matching predecessor stills for a continued opening.

## When to Use

This skill writes T2VA / I2VA / FL2VA / L2VA with the three base fields. In Prompt Workbench, additional Studio images, video stills and audio notes can inform look, motion and sound. Describe their contribution in the base fields without Ref2VA subject definitions, Video tags or Audio tags.

In Director Workbench, a segment using `no-ref` may bind a first keyframe, a last keyframe, both, or neither. For a segment that needs an image reference, video or audio binding, choose a compatible writer when selection is automatic. When `no-ref` is fixed, plan the segment within its supported roles.

## Core Rules

1. **Prompt is a timeline, not a description.** Every second must have concrete action, camera, and sound. Empty time produces drift or padding.
2. **Exact field order and names** (never invent new fields):
   - Optional alignment instruction (I2VA / FL2VA / L2VA only)
   - `integrated_multimodal_description:`
   - `overall_soundscape:`
   - `non_diegetic_music:`
3. Read `references/base-en.txt` for shot notation, camera vocabulary, speaker IDs and the `<d>` dialogue format. Adapt its example media tags to this clip's bound inputs.
4. **Complete H3 prompt hard limit ≤ 7000 characters.** In a Director task, apply this independently to each segment's prompt text before JSON escaping. The complete film JSON has the separate UTF-8 byte budget in `director.limits.max_result_utf8_bytes`. Soft target: keep tight; when keyframe images carry visual load the prompt can be shorter.
5. **Background music.** Carry any intended score across a continuation. Use the current brief and sound notes for changes. Otherwise use `non_diegetic_music: N/A` unless the brief requests music. Diegetic music belongs inside the multimodal description.

## Clip timing

Write on the full sample clock. Every clip loses its final 17 frames (`motion.tail_trim_frames`), including the first clip and hard cuts. Finish dialogue and required action before the sample end minus 17/24 seconds. Carry the shot's motion and sound through the tail. If a last keyframe is bound, keep its alignment at the sample end.

## Motion Context gate

In Prompt, the gate follows `motion.present`. With `false`, a brief asking to continue a story still uses the current clip's own opening and keyframes. In Director, a proposed `transition` of `continuation` turns the gate on even before footage exists. A proposed `cut` turns it off even if a revision includes predecessor stills.

With the gate on, read `references/motion-context.md` for the opening, sound handover and trim. With the gate off, use the applicable I2VA / FL2VA / L2VA alignment lines.

## Infer mode from keyframes

Apply the Motion Context gate first. If On, omit the first-frame lock. Keep the existing Picture tag numbering for bound inputs.

- no active first or last keyframe → T2VA
- first only → I2VA
- first and last → FL2VA
- last only → L2VA

## Workflow

1. **Parse mode and constraints**
   - Apply the Motion Context gate. Use the bound first frame normally on a cut. On a continuation, the held opening supersedes the first-frame lock.
   - Infer mode from remaining keyframes. Inspect the matching attachments for active keyframes and useful bound references.
   - On a continuation, describe Shot 1 from the previous delivered tail or the Director's planned handoff. The held picture has no new Picture tag.

2. **Plan the shots within this clip**
   - Fill open details in the clip's brief with setting, blocking, emotional beats and physical action for its sample duration. Keep the segment's assigned story and scope when writing for Director.
   - If the user already specified beats, dialogue, positions, or a shot list, keep that story. Expand it onto the clock; do not replace it with a different plot.
   - Break into 1–4 shots with precise cut times that land inside that length.
   - Decide camera language using the official motion-type + amplitude + speed vocabulary.
   - Design diegetic sound timeline and any spoken lines.
   - If Motion Context is On, Shot 1 continues the observed or planned predecessor's closing state, including the direction and speed of unfinished motion. Carry the described audio across the join unless the brief explicitly changes it. Put new beats after the matched opening and new dialogue after the carried sound. Write times on the sample clock.

3. **Write the three core fields**
   - Start `[Shot 1]` with style and composition from an active keyframe, the carried opening, or the clip's brief. Common anchors include `Live-action, cinematic`, `2D-animated` and `3D CG`.
   - Later shots: `[Shot N] At MM:SS.mmm, the camera cuts to...`
   - Insert speaker IDs `(S1)`, dialogue as `<d>[Language] exact words</d>`.
   - Keep every visual and audio detail synchronized to the timeline.
   - `overall_soundscape`: 1–4 sentences of continuous ambient + physical + non-verbal human sound. No dialogue or non-diegetic music here. Audio-reference notes may color this description; do not claim to have listened.
   - `non_diegetic_music`: N/A or a concrete instrumental description (tempo, instruments, dynamics only).

4. **Keyframe alignment instructions** (must be the very first line when required)
   - I2VA:
     ```
     For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.
     ```
   - FL2VA:
     ```
     How the reference pictures align with the target video — Picture 1 (from Shot 1) aligns with the 0.00-second mark of the target video; Picture 2 (from Shot N) aligns with the S.SS-second mark of the target video.
     ```
   - L2VA:
     ```
     How the reference pictures align with the target video — <Picture 1> (from [Shot N]) aligns with the S.SS-second mark of the target video.
     ```
   Follow with one blank line, then the three core fields.
   Write alignment for the inferred mode only. On a continuation, use T2VA or L2VA without a first-frame claim. The examples assume consecutive Picture slots. In Prompt, substitute the actual Picture slot of each bound image. In Director, use its stable tag (for example, `<Picture:door>` for library ID `door`) when the film's tag setting includes that keyframe. Describe a keyframe by role when its slot is unavailable.

5. **Negative / quality constraints**
   - Add quality prohibitions only when needed (no subtitles, no watermarks, no text unless spelled out, no soft dissolves unless requested, keep live-action texture). Prefer positive constraints.

6. **Final output**
   - Place the complete prompt text in the response format specified for this task.
   - Preserve user-supplied dialogue, lyrics, or on-screen text verbatim in the original language.

## Practical Optimizations

- Always fill the entire duration with observable change. A static hold still needs micro-motion (breathing, fabric, light, camera drift) or the model will invent filler.
- Within a clip, prefer hard camera cuts over dissolves unless requested. A cut between shots inside the prompt leaves the segment's transition intact.
- When a still-active keyframe is supplied, never re-describe its static appearance at length; anchor once then move forward.
- For FL2VA (Motion Context Off) favor a single continuous shot so the model can interpolate cleanly from the starting pose to the last-frame pose. If Motion Context is On, there is no first-frame pose; open from the predecessor's closing state and land on last if present.
- Spell every readable on-screen string in double quotes; add "do not misspell, do not add extra text".
- Camera motion is written as natural English inside the shot, never as trailing tags.
- Place any LoRA trigger words explicitly supplied for this clip at the very start of `integrated_multimodal_description` (immediately after the colon or as the first tokens of `[Shot 1]`).

## Reference

- Prompt Workbench input and output: `references/mcp.md`
- Full official rules and examples: `references/base-en.txt`
- Distilled production tips: `references/practical-tips.md`
- Clip-chaining prompt rules (opt-in only): `references/motion-context.md`
