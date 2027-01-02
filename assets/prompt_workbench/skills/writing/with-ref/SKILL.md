---
name: with-ref
description: Write one six-section MiniMax H3 Ref2VA or Hybrid prompt from a standalone brief or a Director assignment, including optional masked continuation.
---

# MiniMax H3 reference writer

Follow the official MiniMax H3 guide in `references/ref-en.txt` for the six fields, reference labels, task types and retention markers. Use `references/base-en.txt` for the shared shot, camera, dialogue and sound conventions. Keep the six-field format for every assignment, even without references.

Use the examples for format only. Use the current assignment's media, tags, timing and exact words. Write in English within 7,000 characters. Preserve dialogue, lyrics, visible text and trigger words in their original language.

## Apply Hybrid keyframes

A masked opening replaces the first-frame lock. Use Hybrid if either keyframe lock remains active, otherwise Ref2VA. An active first-frame lock allows an alignment line followed by a blank line, for example `For the target video, at 0.00 seconds into the target video, the first frame is fully referenced as the opening keyframe.`

Keep Hybrid first and last keyframes out of standalone Picture rows. Cite assigned keyframe tags by role and describe untagged keyframes by role alone. Add a lock line for each active keyframe at its sampled time in `retention_analysis`.

## Apply the Workbench assignment

Start each field with its literal name and colon on a new line. Omit heading symbols, section numbers and styling.

- In `subject_definitions`, account for every bound reference and enabled soundtrack. Keep one Audio tag per source. Use `N/A` when no items need separate definitions.
- In `summary`, include `video continuation` for a masked opening. For video editing, use the opening sentence from section 3 of `references/ref-en.txt` with the assigned source tag. For motion alone, borrow the relevant movement or camera path. Reproduce the full timeline only on request.
- In `retention_analysis`, apply the guide's marker definitions to each independently defined label. Use `N/A` only when there are no independent items or active locks.
- In `detailed_description`, place explicit LoRA trigger words first, then establish the style before `[Shot 1]`. Preserve the assigned beats and dialogue. Apply `references/practical-tips.md` to the sampled timeline and reviewed voices.
- For new dialogue in a reference voice, pair `audio reference` in the summary with `reference` in the retention analysis. Connect the subject, speaker ID, voice source and action in the same beat. For example, `<Subject 1> (S1) turns and shouts in alarm, using the voice from <Audio 1>, <d>[Chinese] 快跑！</d>`
- Cite the relevant Audio tag for referenced ambience in `overall_soundscape` or a referenced score in `non_diegetic_music`. Use `N/A` for the score unless the brief requests one or a previous score continues.
