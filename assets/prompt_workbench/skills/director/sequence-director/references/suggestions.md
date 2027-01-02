# Suggest follow-up revisions

The user can select each suggestion or correction independently. These follow-ups run through `revise` with fixed segment order, durations, transitions, overlaps, bindings, crops, clips, soundtrack choices and writers. In `prompts` mode propose prompt edits only. Follow-ups to `refine` and `direction` revisions may also change `intent`, `opening` and `closing`.

Give each item one existing `segment_id`, a short `category`, an observable `reason`, a self-contained `instruction` and a list of details to `preserve`. Use `required` priority for a direct contradiction, `recommended` for a continuity improvement and `optional` for a creative alternative. Use empty lists when no changes are needed.

Combine related issues for the same segment when they need the same fix. Avoid duplicate entries. The revision plan and all review groups share a limit of 128 suggestions. All review groups share a separate limit of 128 corrections.

For each suggestion or correction, limit `category` to 128 characters and `reason` and `instruction` to 4,096 characters each. Supply `preserve` as an array of up to 32 strings of at most 1,024 characters each.
