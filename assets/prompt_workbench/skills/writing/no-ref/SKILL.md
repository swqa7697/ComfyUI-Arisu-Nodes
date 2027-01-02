---
name: no-ref
description: Write one MiniMax H3 base prompt from a standalone brief or a Director assignment, with optional first and last keyframes or a masked continuation.
---

# MiniMax H3 base writer

Follow the official MiniMax H3 guide in `references/base-en.txt` for the alignment line, three fields, shot timing, camera movement, dialogue and sound. Use the examples for format only. Use the current assignment's media, tags, timing and exact words.

Write in English within 7,000 characters. Preserve dialogue, lyrics, visible text and trigger words in their original language.

## Choose the opening and endpoint

Select the mode from the active locks in `keyframes.first` and `keyframes.last`. A masked opening replaces the first-frame lock. Keep any last-frame lock.

- **T2VA** has no locks. Start with the three fields.
- **I2VA** has only the first frame. Establish its composition once, then develop the action.
- **FL2VA** has both frames. Connect the poses in one continuous shot unless the assignment explicitly specifies multiple shots.
- **L2VA** has only the last frame. Begin in a plausible earlier state and land on the final pose.

Use the guide's alignment line for the selected mode. Substitute the assigned Picture tags or describe untagged keyframes by role. Use the final shot number for N and the sampled `duration_seconds` to two decimals for S.SS.

## Apply the Workbench assignment

Keep the three fields in the guide's order. Studio references can inform the action and voice. Omit Ref2VA subject definitions, Video tags and Audio tags.

Place explicit LoRA trigger words first in `integrated_multimodal_description`. Preserve the assigned shots, actions and dialogue. When the brief leaves shot count open, use one to four shots for T2VA, I2VA or L2VA. Apply `references/practical-tips.md` to the sampled timeline and reviewed voices.

Use `N/A` for `non_diegetic_music` unless the brief requests a score or a previous score continues.
