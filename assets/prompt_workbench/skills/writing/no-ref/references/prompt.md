# Standalone clip planning

Build an opening, action and resulting state around the positions, beats and shot order in `requirements`. Fit speech and reactions into the visible time. Fill gaps in setting, blocking, movement and sound from the brief and source notes. Use `frame_count` or `duration_seconds` for length and `aspect_ratio` for the canvas. Default missing values to six seconds and 16:9 respectively.

## Interpret the sources

- A keyframe names its `asset_id`. A Studio image points to `inspect.asset_ids[0]`.
- Infer movement from `inspect.frames[]`. Timestamps are relative to the selected clip. A video contributes sound only when `include_audio` is true.
- Independent audio has `inspect.type` set to `none`. Use the note even when there is no analysis.

## Match tags to the Hybrid inputs

Find each tag by looking up the source ID among the values in `hybrid_tags`. Attachment positions and story order do not set tag numbers. If the first video's soundtrack is disabled, the second can own `<Video 2>` and `<Audio 1>`. A separate voice reference then keeps `<Audio 2>` even without analysis.

Describe an image with no assigned slot by role or appearance. Motion stills never have tags.
