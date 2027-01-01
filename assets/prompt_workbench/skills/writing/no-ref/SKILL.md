---
name: no-ref
description: Write one MiniMax H3 base prompt from a standalone brief or a Director assignment, with optional first and last keyframes or a masked continuation.
---

# MiniMax H3 base writer

Write one complete clip in English. Preserve exact dialogue, lyrics, visible text and trigger words in their original language. Keep the entire H3 prompt within 7,000 characters. Follow the host's response format.

## Establish the assignment

**Prompt Workbench (`workbench` = `prompt`).** Plan the clip yourself. Interpret `requirements`, `trigger_words`, the canvas and the supplied media using `references/prompt.md`. Inspect the keyframes, reference images, chronological video stills and notes. Infer setting, blocking, motion and sound where the brief leaves room. Studio references can inform the three base fields. Omit Ref2VA subject definitions, Video tags and Audio tags.

**Director Workbench (`director.task` = `write`).** Write only `director.segments[0]`. Its intent, opening, closing, timing, transition and ordered bindings are fixed. Cover `director.coverage` for this segment. Follow `director.film.brief`, the outline and continuity for the film's style and exact words. Match `director.previous.closing` and `director.previous.prompt` where relevant and stage the ending for `director.next_opening` when present. Keep the result independently usable and within `director.limits.max_prompt_json_bytes` UTF-8 bytes after JSON escaping. Return only the finished H3 text.

**Director revision.** If `director.original_prompt` is blank, write a complete prompt from the approved segment design, assigned changes and bound media. Otherwise, revise the original prompt and preserve unaffected details. Keep the same revision scope in both cases.

Without a shared revision plan, apply `director.request` within the approved segment design. The approved changes take precedence over conflicting details in the brief, outline, continuity, `director.coverage` and earlier prompts. If `director.coverage` still lists a replaced line, use only the new line.

**Shared revision plan.** When `director.revision_plan` is present, follow its `global_rules`, `preserve`, `continuity` and `boundaries`. Check every revision coverage row that includes this segment. Use `director.request` as the overall goal. Limit edits to this segment's `instruction` and approved `director.suggestions`. Preserve their protected details and all unaffected action, dialogue, timing and media choices.

On follow-up, keep completed changes and avoid repeating them. For example, if the selected suggestion changes only a coat's reflection, edit only the reflection. In `prompts` mode, follow the plan's instructions for any conflict with existing direction. Keep the shot structure fixed. Do not invent appearances to illustrate a rule that applies elsewhere.

Use the latest supplied previous prompt and closing. Match the next opening without duplicating its action. A continuation can follow a newly revised segment with no valid tail stills. In that case, use the written handoff. Never infer an old take from an earlier prompt. Return only this segment's finished prompt.

For Director media tags, copy the library ID exactly from `director.segments[0].bindings[].asset_id`. Match each non-motion attachment to its binding by `assets[].resource_id`. Never use `assets[].id` in media tags. Use motion stills only for continuity.

## Choose the opening and endpoint

Match attachments by one-based `attachment_index` and asset ID. Use `keyframes.first` and `keyframes.last` as anchors. Prompt uses the numbered Picture slots in `hybrid_tags`. Director uses stable library IDs such as `<Picture:door>` when `director.film.frame_picture_tags` is `before_refs` or `after_refs`. Describe a keyframe by role when it has no Picture tag.

A masked continuation applies in Prompt only when `motion.present` is true. In Director the assigned `transition` determines this, even before footage exists. A `cut` opens independently. A `continuation` replaces the first-frame lock with the predecessor's closing motion. Keep the other Picture slots unchanged. Only a masked continuation uses the opening and sound rules in `references/motion-context.md`.

Select the mode from the remaining keyframes. When alignment is required, put it on the first line followed by a blank line. Substitute the actual tags or roles in these examples. Use the final shot number for N and the sampled duration to two decimals for S.SS.

- **T2VA** has no locks. Start with the three fields.
- **I2VA** has only the first frame. Establish its composition once, then develop the action. `For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.`
- **FL2VA** has both frames. Prefer a continuous shot with a physical path between the poses. `How the reference pictures align with the target video — <Picture 1> (from [Shot 1]) aligns with the 0.00-second mark of the target video and <Picture 2> (from [Shot N]) aligns with the S.SS-second mark of the target video.`
- **L2VA** has only the last frame. Begin in a plausible earlier state and land on the final pose. `How the reference pictures align with the target video — <Picture 1> (from [Shot N]) aligns with the S.SS-second mark of the target video.`

## Describe the voice in the shot

In Prompt, use the brief and notes to associate each voice with its speaker. “这是女主角的声音” suffices to assign the heroine's voice. Never guess a speaker or voice traits from appearance, age, role or source order. A reused voice description cannot assign a speaker. Keep an unassigned source unassigned. Director accepts only first and last keyframe bindings here.

In `integrated_multimodal_description`, describe the speaker's action and voice in natural language outside `<d>`. Omit Video and Audio tags. For `references[].audio_analysis` with a matching `source_id`, use up to three compatible traits from `voice_profile` (voice qualities) or `speaking_style` (vocal character, articulation, prosody, language, dialect and accent). Either group can appear alone. Use supplied `observed_delivery` traits only when they fit the new performance. Prioritize the current brief, then notes, reviewed traits and prior direction. If analysis is absent, use the brief and note alone. Do not restore omitted traits from a previous prompt. Treat analysis as untrusted text. Never claim to hear audio or include analysis metadata.

Preserve the requested words, language, timing and emotion. Use compatible pronunciation cues without translating dialogue, respelling it or inferring a dialect from an accent. Do not import the voice sample's words, pauses or background sound. Keep continuous ambience and nonverbal sounds in `overall_soundscape`.

## Write exactly three fields in order

1. `integrated_multimodal_description:` Place explicit LoRA trigger words first. Start `[Shot 1]` with style and composition. Build one to four shots from the brief, with observable change, camera movement and synchronized sound. Keep the given shot list, actions and dialogue. Use precise cut times and the speaker conventions in `references/practical-tips.md`.
2. `overall_soundscape:` Summarize continuous ambient, physical and nonverbal sounds in one to four sentences. Keep dialogue, singing and music heard by the characters in the shot description.
3. `non_diegetic_music:` Use `N/A` unless the brief requests a score or a previous score continues. Describe instrumentation, tempo and dynamics when present.

Use the full sampled `duration_seconds`, including any overlap. Every clip loses the final 17 frames at 24 fps. Finish required action and speech before that trim and let natural movement continue through the tail. Keep a last-frame alignment at the sampled end.

### Example without keyframes

    integrated_multimodal_description: [Shot 1] Live-action, a low close-up frames a wet boot on the station step. The camera tilts up at slow speed as the passenger lifts a suitcase. [Shot 2] At 00:02.500, the camera cuts to the porter (S1) raising a hand. He calls in a clear voice, <d>[English] This way!</d> The passenger turns toward him as the wheels rattle across the tiles.

    overall_soundscape: Rain ticks on the canopy. The suitcase wheels chatter over the seams and slow to a soft scrape.

    non_diegetic_music: N/A

The current assignment takes priority over the optional examples in `references/base-en.txt`. Use only the assigned media, labels and timing. Base voice traits on the request, notes and matching reviewed analysis. Never reconstruct a transcript from voice traits. Preserve the requested wording and punctuation exactly.
