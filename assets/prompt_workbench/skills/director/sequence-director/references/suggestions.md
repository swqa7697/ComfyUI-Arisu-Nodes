# Suggest follow-up revisions

Give each suggestion or correction one existing `segment_id`, a short `category`, an observable `reason`, a self-contained `instruction` and a list of details to `preserve`. Use `required` priority for a direct contradiction, `recommended` for a continuity improvement and `optional` for a creative alternative. Keep each instruction within the allowed scope. The user chooses which items to send for another revision. Use empty lists when no changes are needed.

Combine related issues for the same segment when they need the same fix. Avoid duplicate entries. The revision plan and all review groups share a limit of 128 suggestions. All review groups share a separate limit of 128 corrections.

For each suggestion or correction, limit `category` to 128 characters and `reason` and `instruction` to 4,096 characters each. Supply `preserve` as an array of up to 32 strings of at most 1,024 characters each.
