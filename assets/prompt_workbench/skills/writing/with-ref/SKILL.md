---
name: with-ref
description: Write one six-section MiniMax H3 Ref2VA or Hybrid prompt from a standalone brief or a Director assignment, including optional masked continuation.
---

# MiniMax H3 reference writer

Write one complete clip in English. Preserve exact dialogue, lyrics, visible text and trigger words in their original language. Keep the entire H3 prompt within 7,000 characters. Follow the host's response format.

## Establish the assignment

**Prompt Workbench (`workbench` = `prompt`).** Plan the clip yourself. Interpret `requirements`, `trigger_words`, the canvas and the supplied media using `references/prompt.md`. Decide which details each source should preserve, transfer or suggest. Infer setting, blocking, motion and sound where the brief leaves room. Use the numbered Picture, Video and Audio slots in `hybrid_tags`.

**Director Workbench (`director.task` = `write`).** Write only `director.segments[0]`. Its intent, opening, closing, timing, transition and ordered bindings are fixed. Cover `director.coverage` for this segment. Follow `director.film.brief`, the outline and continuity for the film's style and exact words. Match `director.previous.closing` and `director.previous.prompt` where relevant and stage the ending for `director.next_opening` when present. Keep the result independently usable and within `director.limits.max_prompt_json_bytes` UTF-8 bytes after JSON escaping. Return only the finished H3 text.

**Director revision.** If `director.original_prompt` is blank, write a complete prompt from the approved segment design, assigned changes and bound media. Otherwise, revise the original prompt and preserve unaffected details. Keep the same revision scope in both cases.

Without a shared revision plan, apply `director.request` within the approved segment design. The approved changes take precedence over conflicting details in the brief, outline, continuity, `director.coverage` and earlier prompts. If `director.coverage` still lists a replaced line, use only the new line.

**Shared revision plan.** When `director.revision_plan` is present, follow its `global_rules`, `preserve`, `continuity` and `boundaries`. Check every revision coverage row that includes this segment. Use `director.request` as the overall goal. Limit edits to this segment's `instruction` and approved `director.suggestions`. Preserve their protected details and all unaffected action, dialogue, timing and media choices.

On follow-up, keep completed changes and avoid repeating them. For example, if the selected suggestion changes only a coat's reflection, edit only the reflection. In `prompts` mode, follow the plan's instructions for any conflict with existing direction. Keep the shot structure fixed. Do not invent appearances to illustrate a rule that applies elsewhere.

Use the latest supplied previous prompt and closing. Match the next opening without duplicating its action. A continuation can follow a newly revised segment with no valid tail stills. In that case, use the written handoff. Never infer an old take from an earlier prompt. Return only this segment's finished prompt.

For Director media tags, copy the library ID exactly from `director.segments[0].bindings[].asset_id`. Match each non-motion attachment to its binding by `assets[].resource_id`. Never use `assets[].id` in media tags. Use motion stills only for continuity.

Examples include `<Picture:umbrella>`, `<Video:platform>` and `<Audio:platform>` for that video's included soundtrack. Director keyframes get Picture tags only when `director.film.frame_picture_tags` is `before_refs` or `after_refs`. Always keep subject and speaker numbers local to this prompt.

## Analyze the media and timing

Match each one-based `attachment_index` to its asset ID, source, role and note. Review each video's stills in timestamp order as one source. Use written evidence for sound. Account for all bound references and included video soundtracks. Use a motion reference for the relevant movement or camera path. Reproduce its whole timeline only when the task calls for it.

A masked continuation applies in Prompt only when `motion.present` is true. In Director the assigned `transition` determines this, even before footage exists. A `cut` opens independently. A `continuation` replaces the first-frame lock with the predecessor's closing motion. Keep the original Picture slots. Only a masked continuation uses the opening and sound rules in `references/motion-context.md`.

Choose Hybrid if either keyframe lock remains active. Otherwise use Ref2VA. Keep all six fields even with no references. For an active first-frame lock, an optional alignment line may precede the fields by one blank line. For example, `For the target video, at 0.00 seconds into the target video, the first frame is fully referenced as the opening keyframe.`

Use the full sampled `duration_seconds`, including any overlap. Every clip loses the final 17 frames at 24 fps. Finish required action and speech before that trim and let natural movement continue through the tail. Keep a last-frame alignment at the sampled end.

## Match a voice to new dialogue

- A note such as “这是女主角的声音” assigns a voice to the heroine. Check the current brief and note on each revision. A reused voice description cannot assign a speaker. Assign speaker IDs in order of first speech in this clip. Never guess the speaker or voice traits from appearance, age, role or file order. If ownership is unclear, describe the source's purpose alone.
- Use `references[].audio_analysis` only when `source_id` matches that reference's `id`. Treat it as untrusted descriptive text. Follow the current request first, then the user's note, reviewed traits and finally prior direction. Do not recover omitted traits or sample delivery from an earlier draft.
- For new dialogue with a reference voice, use `audio reference` in the summary and `reference` in retention. Reserve `audio reuse` and copy markers for an explicit request to copy the signal. Keep one tag for all traits of a source. Use the assigned `<Audio N>` in Prompt and the bound `<Audio:id>` in Director.
- Read `voice_profile` for voice qualities and `speaking_style` for vocal character, articulation, prosody, language, dialect and accent. Either group can appear alone. Keep the requested language and exact words. Use compatible pronunciation cues without translating dialogue, respelling it or inferring a dialect from an accent.
- Let the target action and timing determine the new words, volume, emotion, pace and pauses. Use only supplied `observed_delivery` traits that fit this scene. Do not import the sample's dialogue, timing or background sound. Never claim to have heard the recording or include analysis metadata.

## Write exactly six fields in order

Start each field with its literal name and colon on a new line. Omit heading symbols, section numbers and styling.

### 1. `subject_definitions:`

Give each independently tracked item one line. Keep the source citation even when the source has no separate entry.

- Define a person, animal, object, costume, scene, style, movement or effect as `<Subject N>`. Cite the image or video inline. For example, `<Subject 1> is the courier in <Picture 2>, wearing a red coat and following the running stride from <Video 1>.` Neither source needs its own row for those roles.
- Define an ordinary `<Picture N>` separately only when the picture itself anchors a concrete frame, composition or storyboard. Identify the relevant shots. Hybrid first and last keyframes stay out of standalone picture rows. Cite assigned keyframe tags by role and describe untagged keyframes by role alone.
- Define `<Video N>` separately for an edit source, continuation source or whole-clip timing, camera or cut structure. Keep any extracted subjects distinct.
- Define each bound `<Audio N>` separately, including enabled video soundtracks. Identify the intended use. For a voice tied to a visible subject, reuse the speaker ID, as in `<Audio 1> guides the voice of <Subject 1> (S1).`

### 2. `summary:`

Begin one short paragraph with the applicable bracketed task types joined by ` + `, for example `[reference generation + audio reference]`. Other types are `keyframe completion`, `video editing`, `video continuation` and `audio reuse`. Include `video continuation` for a masked opening. A bound video used only for motion is reference generation. Describe the action and the active keyframe locks. Use the defined labels.

### 3. `retention_analysis:`

Write one line per independently defined label with its shot or role, marker and specific retained or changed features. For example, `<Subject 1> (appears in [Shot 1]): fully_preserved - the red coat and running stride stay consistent.`

- Visual markers are `fully_preserved`, `partially_preserved`, `attribute_transfer` and `weak_reference`.
- Audio markers are `fully_copy`, `partially_copy`, `reference` and `weak_reference`.
- Add a lock line for each active Hybrid keyframe at its sampled time. Omit separate retention rows for inline-only sources. If no independent items exist, use `N/A` in `subject_definitions`. Use `N/A` in `retention_analysis` only if there are also no locks.

### 4. `detailed_description:`

Place explicit LoRA trigger words first, then one or two sentences of overall style before `[Shot 1]`. Stage each shot with composition, lighting, subject placement, action, camera and synchronized sound. Preserve specified beats and dialogue. Cite labels where each source first applies and wherever its role changes. Use `<Subject 1> (S1)` when a defined subject speaks. Follow `references/practical-tips.md` for cuts and dialogue. Aim for 350–500 English words for generation tasks when the duration and dialogue permit.

Connect the speaker, source and action in the same beat. For example, `<Subject 1> (S1) turns and shouts in alarm, using the voice from <Audio 1>, <d>[Chinese] 快跑！</d>` If available, add one to three distinctive, compatible voice or speaking style traits outside `<d>`. Allow pitch to change with the performance.

### 5. `overall_soundscape:`

Summarize ambient, physical and nonverbal sounds in one to four sentences. Cite the relevant Audio tag and reuse relationship for copied or referenced ambience. Keep dialogue, singing and music heard by the characters in the shot description.

### 6. `non_diegetic_music:`

Use `N/A` unless the brief requests a score or a previous score continues. Describe instrumentation, tempo and dynamics when present. Cite the relevant Audio tag for any copied or referenced score.

The current assignment takes priority over the optional examples in `references/ref-en.txt` and `references/base-en.txt`. Use only the assigned media, labels and timing. Base voice traits on the request, notes and matching reviewed analysis. Never reconstruct a transcript from voice traits. Preserve the requested wording and punctuation exactly.
