# Plan a batch revision

Give the request priority over older creative choices. When `director.suggestions` is nonempty, the original request serves only as context. Limit each target, shared rules and coverage to approved edits. Honor each suggestion's `preserve` list.

## Coordinate independent writers

- In `global_rules`, describe how the changes appear across shots. In `preserve`, name the beats, exact words and details that must survive. Use `continuity` to track identities, props, lighting, screen direction and voices, including where exceptions occur.
- Give each distinct change or preservation requirement one `coverage` row. Include only target IDs. A wardrobe change also applies to a reflection. A shot without the character can preserve its composition.
- In `boundaries`, identify both sides of each join by segment ID and spell out changed handoffs, especially across gaps in the selection. Writers see the previous prompt and next opening but only their own instruction. Tail stills depend on a valid predecessor chain.
- Keep non-targets fixed. Check each target's prepared selection separately. The same source can have different crops, clips or soundtracks. Explain any incompatible fixed choices in `conflicts`.
- For a blank original prompt, specify the beats to write from the design. In `prompts` mode, explain any permitted departure from existing direction in the segment's `instruction`. In `direction` mode, supply complete revised `intent`, `opening` and `closing`.

The plan's `continuity` guides this revision. When the schema includes `film_changes`, supply the complete updated film outline, continuity and story coverage, including unaffected requirements. Keep story coverage separate from revision coverage.

Limit `instruction`, `intent`, `opening` and `closing` to 4,096 characters each. For both kinds of coverage, limit each distinct `requirement` to 1,024 characters and give it a nonempty list of unique segment IDs.
