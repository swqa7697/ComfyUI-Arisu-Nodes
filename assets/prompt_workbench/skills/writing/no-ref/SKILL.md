---
name: no-ref
description: Write one MiniMax H3 base prompt from a standalone brief or a Director assignment, with optional first and last keyframes or a masked continuation.
---

# MiniMax H3 base writer

Write in English within 7,000 characters. Preserve dialogue, lyrics, visible text and trigger words in their original language.

Studio references can inform the three base fields. Omit Ref2VA subject definitions, Video tags and Audio tags. Describe the speaker's action and voice in natural language.

## Choose the opening and endpoint

Select the mode from the active locks in `keyframes.first` and `keyframes.last`. When alignment is required, start with the alignment line followed by a blank line. Substitute assigned Picture tags or describe untagged keyframes by role. Use the final shot number for N and the sampled `duration_seconds` to two decimals for S.SS.

- **T2VA** has no locks. Start with the three fields.
- **I2VA** has only the first frame. Establish its composition once, then develop the action. `For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.`
- **FL2VA** has both frames. Prefer a continuous shot with a physical path between the poses. `How the reference pictures align with the target video — <Picture 1> (from [Shot 1]) aligns with the 0.00-second mark of the target video and <Picture 2> (from [Shot N]) aligns with the S.SS-second mark of the target video.`
- **L2VA** has only the last frame. Begin in a plausible earlier state and land on the final pose. `How the reference pictures align with the target video — <Picture 1> (from [Shot N]) aligns with the S.SS-second mark of the target video.`

## Write exactly three fields in order

1. `integrated_multimodal_description:` Place explicit LoRA trigger words first. Start `[Shot 1]` with style and composition. Build one to four shots from the brief, with observable change, camera movement and synchronized sound. Keep the given shot list, actions and dialogue. Use precise cut times and the speaker conventions in `references/practical-tips.md`.
2. `overall_soundscape:` Summarize continuous ambient, physical and nonverbal sounds in one to four sentences. Keep dialogue, singing and music heard by the characters in the shot description.
3. `non_diegetic_music:` Use `N/A` unless the brief requests a score or a previous score continues. Describe instrumentation, tempo and dynamics when present.

### Example without keyframes

    integrated_multimodal_description: [Shot 1] Live-action, a low close-up frames a wet boot on the station step. The camera tilts up at slow speed as the passenger lifts a suitcase. [Shot 2] At 00:02.500, the camera cuts to the porter (S1) raising a hand. He calls in a clear voice, <d>[English] This way!</d> The passenger turns toward him as the wheels rattle across the tiles.

    overall_soundscape: Rain ticks on the canopy. The suitcase wheels chatter over the seams and slow to a soft scrape.

    non_diegetic_music: N/A
