# Revise the assigned prompt

If `director.original_prompt` is blank, write a complete prompt from the approved design, assigned changes and bound media. Otherwise, revise the original and preserve unaffected details. In both cases use the current writer's format and derive tags from the current bindings.

Approved changes override conflicting brief, outline, continuity, `director.coverage` and earlier prompts. Use only the replacement for a superseded line.

Without a shared plan, apply `director.request` within the approved design. With `director.revision_plan`, use the request as context. Apply only `director.revision_plan.segments[0].instruction` and approved `director.suggestions`. Respect their protected details and the plan's `global_rules`, `preserve`, `continuity` and `boundaries`. Check only revision coverage rows whose `segment_ids` include this segment.

Keep completed changes. If a suggestion concerns only a coat's reflection, edit only the reflection. Never add appearances to illustrate rules for other segments.

In `prompts` mode keep the shot structure fixed. Follow the instruction for explicit exceptions to existing direction. For a written handoff, use the plan's `boundaries` and latest `director.previous.prompt` for approved changes even if the previous closing or next opening still describes the old version.
