# Write the assigned segment

Write only `director.segments[0]`. Keep its intent, opening, closing, timing, transition and ordered bindings. Cover `director.coverage`. Follow `director.film.brief`, outline and continuity for style and exact words.

Use the assigned `transition` even before footage exists. A `cut` opens independently. For `continuation`, match `director.previous.closing` and the latest `director.previous.prompt`. Use this written handoff if no valid tail stills exist. Never infer an old take from an earlier prompt. Set up `director.next_opening` without repeating its action.

Replace numbered media examples with stable tags. Copy `director.segments[0].bindings[].asset_id` exactly. Match attachments by `assets[].resource_id`. Never tag `assets[].id` or motion stills.

Tag keyframes as in `<Picture:door>` only when `director.film.frame_picture_tags` is `before_refs` or `after_refs`. Otherwise use their roles. The base format accepts only first and last keyframe bindings. In the reference format, `<Video:platform>` and its enabled soundtrack `<Audio:platform>` share an ID. Keep subject and speaker numbers local.

Return only the complete, independently usable H3 prompt within `director.limits.max_prompt_json_bytes` UTF-8 bytes after JSON escaping.
