# Plan the film

Use `director.film.brief` as the current requirements, including revisions to an earlier film. Respect the film canvas. Design the sequence in playback order.

- In `outline`, give the story arc and how each event leads to the next.
- In `continuity`, record the details that must agree across clips, including which voice belongs to each character. Say when a detail changes.
- In `coverage`, connect each distinct requirement to the IDs of all segments responsible for it. Assign exact dialogue, readable text and trigger words to the intended segments.
- In `segments`, supply one complete design per generation. A generation may contain several shots. Keep existing IDs for retained segments and preserve every locked segment. Give new segments unique IDs of 1–128 ASCII letters, digits, underscores or hyphens.

Include 1 to `director.limits.max_segments` segments. Limit `coverage` to 128 distinct requirements of at most 1,024 characters each. Give each requirement a nonempty list of unique segment IDs from the plan.
