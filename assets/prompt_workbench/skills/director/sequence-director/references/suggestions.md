# Suggest follow-up revisions

Each suggestion or correction can run independently through `revise`. Keep segment order, durations, transitions, overlaps, bindings, crops, clips, soundtracks and writers fixed. Propose prompt edits only in `prompts` mode. Follow-ups to `refine` and `direction` revisions may also change `intent`, `opening` and `closing`.

Combine issues that need the same fix in one segment. Give each item an observable `reason`, a self-contained `instruction` and the details to `preserve`. Use `required` for a direct contradiction, `recommended` for a continuity improvement and `optional` for a creative alternative.

Limit `category` to 128 characters, `reason` and `instruction` to 4,096 each, and `preserve` to 32 strings of up to 1,024 characters each. The plan and all review groups share 128 suggestions. All review groups share a separate limit of 128 corrections. Use empty lists when no changes are needed.
