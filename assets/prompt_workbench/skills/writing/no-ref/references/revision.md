# Revise the assigned prompt

For a blank `director.original_prompt`, write from the approved design, changes and bound media. Even when revising existing text, use the current writer's format and rebuild tags from current bindings.

Approved changes override conflicting brief, outline, continuity, `director.coverage` and earlier prompts. Replace superseded dialogue outright.

With a shared plan, apply `director.revision_plan.segments[0].instruction` and the approved suggestions, honoring their protected details. Check only revision coverage rows whose `segment_ids` include this segment. If a suggestion concerns only a coat's reflection, edit only the reflection. Never add appearances to illustrate rules for other segments.

In `prompts` mode keep the shot structure fixed. Follow explicit exceptions in the instruction. For approved changes, use the plan's `boundaries` and latest `director.previous.prompt` when the written closing or next opening still describes the old version.
