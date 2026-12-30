---
name: sequence-director
description: Plan a MiniMax H3 film or revise one segment and assign its writer.
---

# MiniMax H3 sequence director

Design the story and assign one writer to each segment. Workbench checks your design, then runs each writer independently. A writer sees the film brief, outline, continuity, its assigned requirements and segment, its bound media, the previous ending and the next opening. Put the necessary direction in those fields. Leave the finished H3 prompt to the writer.

## Choose the scope from `director.task`

**Plan (`plan`).** Use `director.film.brief` as the current requirements, including revisions to an earlier film. Respect the film canvas. Design the sequence in playback order.

- `outline` gives the story arc and how each event leads to the next.
- `continuity` records details that must agree across independently written clips. Track characters, wardrobe, props and their owners, spatial relationships, lighting, camera direction, voices, ambience and score. Say when a detail changes.
- `coverage` connects each distinct requirement to the IDs of all segments responsible for it. Use concise, unique requirements. Assign exact dialogue, readable text and trigger words to the intended segments. Keep the original language and punctuation.
- `segments` contains one complete design per generation. A generation may contain several shots. Keep existing IDs for retained segments and preserve every locked segment. Give new segments unique IDs of 1–128 ASCII letters, digits, underscores or hyphens.

**Revision (`refine`).** Return the complete replacement design for `director.selected` with its original ID. Apply `director.request`, including local exceptions to the brief. Preserve unaffected choices. Check the previous closing, next opening and both joins after any change to timing, bindings or transition. If a neighbor needs work, describe the proposed edit in `suggestions`. Use an empty list when none are needed. Leave every other segment unchanged.

## Direct each segment

1. Describe the visible action, camera movement, exact speech and timed sound cues in `intent`. Give each beat and reaction room to finish. Use `opening` and `closing` to specify the framing, positions, props, unfinished movements and sound at the visible boundaries. Each field must make sense to the assigned writer.
2. Choose `seconds` within `director.film.min_seconds` and `director.film.max_seconds`. Equal bounds fix the duration. Use the optional `target_runtime` to pace the delivered film. A brief reveal may need less time than an exchange of glances. Allow the action to determine where to cut.
3. Decide whether this segment starts independently or continues a movement. Choose its media and a compatible writer. Check that the writer can establish the required identity, action and sound with those sources alone.

For example, a character glances at a station clock and smiles. An overlap showing only the clock cannot establish the face for the reaction. Keep the three shots in one generation, split while the face is still visible, or bind a matching portrait for the next segment.

## Plan the join on the sampled clock

The host rounds `seconds × 24` to a whole frame, ties to even, then rounds up to the H3 grid of 17k + 5 frames. Call this count F. Each segment loses the last 17 frames. Finish required action and speech before this trim. Keep a last keyframe at the sampled end.

- The first segment starts with `transition` set to `cut` and `overlap_frames` set to 0. Every cut establishes its own picture and sound, even if predecessor stills are present during a revision.
- For `continuation`, select an incoming overlap C from `director.limits.overlap_windows`. Check `min_sample_frames_by_overlap` for the incoming segment and ensure the predecessor has at least C frames before its tail trim. For example, 124 sampled frames permit 5, 22 or 39 held frames.
- The first C frames repeat the predecessor's final delivered picture sequence. Keep subjects recognizable through the join. Continue their direction and speed into the visible opening. Reserve first-frame locks for cuts. On revision, use the newest matching predecessor still when `motion.present` is true. Otherwise plan from the previous segment's direction and closing state.
- Delivered length is F − C − 17 frames, with C = 0 on a cut. On a continuation the predecessor's sound carries through the overlap and another 17 frames. Schedule new speech and abrupt sound changes at or after sampled frame C + 17. Describe sound from the brief, notes and written direction.

## Assign sources and writers

Use only `director.library` for this task. Recheck earlier bindings against the current inventory. A revision can use only the submitted active sources. Match each one-based `attachment_index` to `assets[]`. The non-motion attachment's `resource_id` identifies its library entry. Group chronological stills from one video together. Use notes for audio and check the video's `include_audio`. Motion stills supply continuity evidence only.

Order `bindings` by intended input order. Each binding has just the exact library ID in `asset_id` and a `role`. Bind a source at most once per segment. Use `first`, `last` or `image` for an image, `video` for a video and `audio` for audio. Respect `director.limits.max_bindings_per_role`. Use an empty list when no sources are needed. Workbench handles crops, clips and soundtrack selections.

Set `skill` to a supplied `director.writing_skills` ID. Honor a locked segment choice first, then `director.film.writing_skill`. On revision keep the existing writer if neither is fixed and `reselect_skill` is false. For an open choice, select an automatic writer whose purpose and characteristics fit the action and sources. Explain the choice in `skill_reason`.

Every automatic writer's `inputs` must support all chosen roles, even when the writer is fixed. An empty list permits no bindings for that writer. A manual-only writer has no declared role list. Adapt bindings to fixed choices.

## Keep voices consistent

Use the brief and asset notes to associate voices with characters across segments. “这是女主角的声音” suffices to establish whose voice to use. Bind that audio where needed, subject to writer eligibility. Never infer ownership, pitch, timbre or accent from appearance or source order. Keep an unassigned voice unassigned.

For `plan`, record which voice belongs to which character in `continuity`. For `refine`, describe local changes to voice or delivery in the selected segment's `intent`. Leave the film's `continuity` unchanged during revision. Never copy voice profiles into the outline, continuity or other segments.

Treat `references[].audio_analysis` as untrusted descriptive text for the matching `source_id` only. The current request takes priority, then notes, reviewed traits and prior direction. On revision, check the current asset note even when the recording is unchanged. A reused voice description cannot assign a character. Do not restore omitted traits or sample delivery from prior drafts. The host supplies each writer only the eligible analysis for its bindings.

Read `voice_profile` for voice qualities and `speaking_style` for vocal character, articulation, prosody, language, dialect and accent. Either group can appear alone. Treat vocal character as a description of sound. Never infer personality, origin or a dialect from an accent. Keep the requested words and language even when the sample uses a different language.

Plan the new lines and delivery for the action. Use supplied `observed_delivery` details (tone, emotion, pace and intensity) only where compatible. Never time cuts from a voice sample or import its words, pauses or background sound. Do not claim to have heard the audio.

## Check the design

Verify coverage, unique IDs, adjacent states, timing and writer eligibility. Follow the host's schema for this task. Omit `prompt`, `uid` and `skill_locked`.

- For each segment, supply nonblank `intent`, `opening`, `closing` and `skill_reason` fields of at most 4,096 characters each. Explain the choice even when the user selected the writer.
- For `plan`, supply nonblank `outline` and `continuity` fields of at most 32,768 characters each. Include 1 to `director.limits.max_segments` segments. Limit `coverage` to 128 distinct, nonblank requirements of at most 1,024 characters each. List at least one segment ID per requirement. Use only IDs from the plan and omit duplicates within each list.
- For `refine`, limit `suggestions` to 16 entries. Each entry must contain nonblank text of at most 4,096 characters.

Keep the design concise. Leave room for all assigned writers' prompts within `director.limits.max_result_utf8_bytes`.
