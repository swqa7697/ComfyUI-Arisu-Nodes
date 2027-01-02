# Write the assigned segment

Use the film brief, outline and continuity for style and exact words. Set up `director.next_opening` without repeating its action. For a continuation without footage, use `director.previous.closing` and the latest `director.previous.prompt` as the written handoff.

Replace numbered media examples with stable tags from `director.segments[0].bindings[].asset_id`. Never tag motion stills. Keep subject and speaker numbers local.

Tag keyframes as in `<Picture:door>` only when `director.film.frame_picture_tags` is `before_refs` or `after_refs`. Otherwise use their roles. The base format accepts only first and last keyframe bindings. In the reference format, `<Video:platform>` and its enabled soundtrack `<Audio:platform>` share an ID.

Keep the prompt within `director.limits.max_prompt_json_bytes` UTF-8 bytes after JSON escaping.
