# Practical Tips Distilled from Production Guides

- H3 prompts are timelines with stated [Shot N] and cut times, not free-form descriptions.
- Always fill the full requested duration with observable change (action, camera, light, micro-motion). Empty seconds cause drift.
- Audio is generated in the same pass. Fill both audio fields. Use `non_diegetic_music: N/A` unless the brief requests a score or a previous score continues.
- Spell every word that must be readable on screen; otherwise the model produces letter-shaped noise.
- Negative constraints (no subtitles, no watermarks, no soft dissolves, keep live-action texture) are free and high-leverage.
- When a reference image is bound to this clip, let it carry visual description and keep the text focused on motion and sound.
- Cite a bound character, costume or style picture inside its `<Subject N>` definition, using the Workbench's tag for that picture. Reserve standalone picture entries and their retention rows for reference images serving as frame or storyboard anchors.
- Prefer hard cuts between shots within a clip unless the brief requests a soft transition. Keep the clip's chosen incoming transition and opening.
- Camera language must use the official motion-type + amplitude + speed forms written as natural English inside the shot.
- Place any LoRA trigger words requested for this clip at the start of `detailed_description`.
- For a masked continuation, follow the Workbench-specific opening and sound guidance in `motion-context.md`. The held opening replaces the first-frame lock. A bound last-frame anchor targets the sampled end.
