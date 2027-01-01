# Check the revised prompts

Compare `director.original_prompts` with the revised targets in `director.segments`. Check the shared rules, preserved details and both joins of each target. Look for omitted actions, duplicated dialogue, changed identities, mismatched handoffs and reintroduced old details. When `director.grouped` is true, check the supplied group and its joins with neighbors. Distant shots can contain direction alone.

- Check each target against `director.revision_plan`. If `director.suggestions` is empty, also check the prompt against `director.request`. Otherwise, use `director.request` only as context for this follow-up. Check only the approved suggestions whose `segment_id` is in `director.targets`. Never flag an unselected change as missing.
- In `prompts` mode, accept differences from fixed direction that the plan's instruction for that segment explicitly permits. Still check both joins for continuity.
- For each `director.revision_plan.coverage` row, copy its exact requirement and all assigned IDs into `checks`. Include concrete evidence in `detail`. Use `pass` for agreement, `warning` for uncertainty and `conflict` for contradictions. Add separate join checks only if the response stays within 128 checks. Otherwise include join evidence in the relevant requirement's `detail`.
- Return `corrections` only for IDs in `director.targets`, the current review group. Return `suggestions` only for IDs in `director.suggestion_targets`, the segments outside the entire revision. If that list is empty, return `suggestions: []`.
- Describe problems that require edits in another review group only in `checks[].detail`. Never rewrite prompts during review.

Limit each `requirement` to 1,024 characters. Give each check a nonempty `segment_ids` list with no duplicate IDs.
