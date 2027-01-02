# Masked continuation at 24 fps

## Match the previous ending

Carry names, wardrobe, props in hand, framing, camera movement and screen direction across the join. When matching stills exist, their timestamps belong to the preceding clip. The latest still establishes how far the action progressed. If the plan called for opening a door but the hand is still reaching for the handle, continue the reach.

## Time the visible action and sound

Let F be `frame_count` and C be `motion.context_length` or the assigned `overlap_frames`. The audience sees frames in [C, F − 17). Keep these calculations out of the prompt.

1. Omit first-frame alignment and lock language. Keep all assigned Picture slots, including any slot reserved for the masked first frame.
2. Give the matched framing time to register after the held frames. To keep it visible for two seconds, stay with it through sampled time 2 + C/24 seconds.
3. Maintain ambience, voices and score through the handover. Carried sound has no Audio tag. Start new speech and abrupt sound changes at or after (C + 17)/24 seconds.

With 192 frames and 22 held frames, picture starts at frame 22, new dialogue can start at frame 39, and frame 174 is the last visible frame. The audience sees 153 frames, or 6.375 seconds. The last keyframe still aligns to 8.00 seconds.
