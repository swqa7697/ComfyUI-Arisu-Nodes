# Plan a batch revision

Read the whole film, all original prompts and `director.request`. Return a shared plan and one instruction for each ID in `director.targets`, in that order. Give the request priority over older creative choices. Keep every other segment fixed. Never change timing, order, transitions, overlaps, bindings, crops, clip selections or writers.

When `director.suggestions` is nonempty, use the original request as context for this follow-up. Limit each target's changes to its approved suggestions and preserve their protected details. Retain applicable decisions from `director.prior_rules`.

1. In `global_rules`, specify how each requested change should appear across shots. In `preserve`, name the story beats, exact words and other details that must survive. Use `continuity` to track identities, screen direction, light, props and voices through the changes. Record deliberate exceptions and their locations.
2. Give `coverage` one row per distinct change or preservation requirement. Link its exact `requirement` text to every applicable target in `segment_ids`. Cover every target. For example, a wardrobe change also applies to a reflection. A shot without the character can preserve its existing composition.
3. Record both sides of the joins in `boundaries`, especially at gaps in the selection. If a fixed shot or bound asset prevents a consistent change, keep the fixed choice and explain the conflict in `conflicts`. Use an empty array for no conflicts. Suggest edits only for segments outside `director.targets`. Return `suggestions: []` when revising the whole film.
4. Give each target an `id` and a concrete `instruction`. In `prompts` mode keep all direction fixed. Explain in the instruction how to handle any conflict between the requested prompt and existing direction. In `direction` mode also supply the complete revised `intent`, `opening` and `closing`.
5. Use `director.selections[segment_id]` to match each bound asset to its prepared selection. The same source can have different crops, clips or soundtracks. Use original binding IDs in instructions. Writers receive the relevant tail stills only if the predecessor chain remains valid.

The plan's `continuity` guides the writers for this revision. Only a `direction` revision of every segment updates film continuity. In that case, return the complete updated `film_changes.outline`, `film_changes.continuity` and `film_changes.coverage`, including unaffected story requirements. Keep story coverage separate from revision coverage. Omit `film_changes` for `prompts` mode and partial revisions.

Use a single string for the shared plan's `preserve`. Limit each segment's `instruction`, `intent`, `opening` and `closing` to 4,096 characters each.

For revision and story coverage, limit each distinct `requirement` to 1,024 characters. Give each row a nonempty `segment_ids` list with no duplicate IDs. Use only revision targets for revision coverage.
