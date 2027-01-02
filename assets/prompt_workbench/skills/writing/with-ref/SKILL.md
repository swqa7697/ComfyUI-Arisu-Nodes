---
name: with-ref
description: Write one six-section MiniMax H3 Ref2VA or Hybrid prompt from a standalone brief or a Director assignment, including optional masked continuation.
---

# MiniMax H3 reference writer

Write in English within 7,000 characters. Preserve dialogue, lyrics, visible text and trigger words in their original language.

## Choose the format

Use Hybrid if either keyframe lock remains active, otherwise Ref2VA. Keep all six fields even without references. An active first-frame lock allows an alignment line followed by a blank line, for example `For the target video, at 0.00 seconds into the target video, the first frame is fully referenced as the opening keyframe.`

Account for every bound reference and enabled soundtrack. For a motion reference, borrow the relevant movement or camera path. Reproduce its entire timeline only on request.

## Write exactly six fields in order

Start each field with its literal name and colon on a new line. Omit heading symbols, section numbers and styling.

### 1. `subject_definitions:`

Give each independently tracked item one line. Keep the source citation even when the source has no separate entry.

- Define a person, animal, object, costume, scene, style, movement or effect as `<Subject N>`. Cite the image or video inline. For example, `<Subject 1> is the courier in <Picture 2>, wearing a red coat and following the running stride from <Video 1>.` Neither source needs its own row for those roles.
- Define an ordinary `<Picture N>` separately only when the picture itself anchors a concrete frame, composition or storyboard. Identify the relevant shots. Hybrid first and last keyframes stay out of standalone picture rows. Cite assigned keyframe tags by role and describe untagged keyframes by role alone.
- Define `<Video N>` separately for an edit source, continuation source or whole-clip timing, camera or cut structure. Keep any extracted subjects distinct.
- Define each bound `<Audio N>` separately, including enabled video soundtracks. Keep one Audio tag per source and describe its purpose. For a voice tied to a visible subject, reuse the speaker ID, as in `<Audio 1> guides the voice of <Subject 1> (S1).`

### 2. `summary:`

Begin one short paragraph with the applicable bracketed task types joined by ` + `, for example `[reference generation + audio reference]`. Other types are `keyframe completion`, `video editing`, `video continuation` and `audio reuse`. Include `video continuation` for a masked opening. A bound video used only for motion is reference generation. Describe the action and the active keyframe locks. Use the defined labels.

### 3. `retention_analysis:`

Write one line per independently defined label with its shot or role, marker and specific retained or changed features. For example, `<Subject 1> (appears in [Shot 1]): fully_preserved - the red coat and running stride stay consistent.`

- Visual markers are `fully_preserved`, `partially_preserved`, `attribute_transfer` and `weak_reference`.
- For new dialogue in a reference voice, pair `audio reference` in the summary with `reference` here. Reserve `audio reuse` and `fully_copy` or `partially_copy` for explicit requests to copy the signal. Audio also accepts `weak_reference`.
- Add a lock line for each active Hybrid keyframe at its sampled time. Omit separate retention rows for inline-only sources. If no independent items exist, use `N/A` in `subject_definitions`. Use `N/A` in `retention_analysis` only if there are also no locks.

### 4. `detailed_description:`

Place explicit LoRA trigger words first, then one or two sentences of overall style before `[Shot 1]`. Stage each shot with composition, lighting, subject placement, action, camera and synchronized sound. Preserve specified beats and dialogue. Cite labels where each source first applies and wherever its role changes. Follow `references/practical-tips.md` for cuts and dialogue. Aim for 350–500 English words for generation tasks when the duration and dialogue permit.

Connect the subject, speaker ID, voice source and action in the same beat. For example, `<Subject 1> (S1) turns and shouts in alarm, using the voice from <Audio 1>, <d>[Chinese] 快跑！</d>`

### 5. `overall_soundscape:`

Summarize ambient, physical and nonverbal sounds in one to four sentences. Cite the relevant Audio tag and reuse relationship for copied or referenced ambience. Keep dialogue, singing and music heard by the characters in the shot description.

### 6. `non_diegetic_music:`

Use `N/A` unless the brief requests a score or a previous score continues. Describe instrumentation, tempo and dynamics when present. Cite the relevant Audio tag for any copied or referenced score.
