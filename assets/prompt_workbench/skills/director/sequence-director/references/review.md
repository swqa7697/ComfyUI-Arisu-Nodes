# Check the revised prompts

Match originals to revised prompts by segment ID. For a blank original, use the segment design and approved changes as the baseline. Check shared rules and protected details for omitted actions, duplicated dialogue, changed identities and reintroduced old details.

- When `director.suggestions` is nonempty, use the request only as context. Check only approved edits for this group's targets. Never flag an unselected change as missing.
- Compare neighboring prompts against the plan's `boundaries`, even across review groups. Use direction where a prompt is unavailable. In `prompts` mode, accept explicit exceptions to fixed direction while flagging actual mismatches between prompts.
- If a fix requires changing a locked field, describe it only in `checks[].detail`. A neighbor under review in another group is also ineligible for edits here, even if its prompt is visible.

Use `pass` for agreement, `warning` for uncertainty and `conflict` for contradictions. If separate join checks would exceed 128 checks, include join evidence in the relevant requirement's `detail`. Limit each `requirement` to 1,024 characters and give it a nonempty list of unique segment IDs.
