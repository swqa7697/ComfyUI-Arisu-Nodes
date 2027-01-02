# Design each segment and assign its writer

Each writer sees the film brief, outline, continuity, its assigned requirements and segment, its bound media, the previous ending and the next opening. Put the necessary direction in those fields.

1. Describe the visible action, camera movement, exact speech and timed sound cues in `intent`. Give each beat and reaction room to finish. Use `opening` and `closing` to specify the framing, positions, props, unfinished movements and sound at the visible boundaries.
2. Choose `seconds` within `director.film.min_seconds` and `director.film.max_seconds`. Equal bounds fix the duration. Use the optional `target_runtime` to pace the delivered film. Allow the action to determine where to cut.
3. For `continuation`, choose C from `director.limits.overlap_windows`. Check `min_sample_frames_by_overlap` for the incoming segment and ensure the predecessor has at least C frames left after its tail trim. For example, 124 sampled frames permit 5, 22 or 39 held frames.
4. Choose media and a compatible writer. Check that the writer can establish the required identity, action and sound with those sources alone.

For example, a character glances at a station clock and smiles. An overlap showing only the clock cannot establish the face for the reaction. Keep the three shots in one generation, split while the face is still visible, or bind a matching portrait for the next segment.

## Assign sources and writers

Recheck earlier bindings against the current inventory. List each source at most once per segment, in input order. Use `first`, `last` or `image` for an image, `video` for a video and `audio` for audio. Bind each character's voice where needed. Respect `director.limits.max_bindings_per_role`. Use an empty list when no sources are needed. Workbench handles crops, clips and soundtrack selections.

Honor a locked segment choice first, then `director.film.writing_skill`. For an open choice, select an automatic writer whose purpose and characteristics fit the action and sources.

Every automatic writer's `inputs` must support all chosen roles, even when the writer is fixed. An empty list permits no bindings for that writer. A manual-only writer has no declared role list. Adapt bindings to fixed choices.

Explain the choice in `skill_reason` even when the user selected the writer. Limit this field, `intent`, `opening` and `closing` to 4,096 characters each.
