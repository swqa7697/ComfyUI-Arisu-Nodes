# Masked continuation at 24 fps

In Prompt, use a masked opening only when `motion.present` is true. In Director, use the assigned `transition`. A continuation may be planned before footage exists. A revision to a cut opens independently, even if predecessor stills are present.

## Match the previous ending

For a continuation, follow the closing direction and unfinished action. Use `motion.previous_prompt` when supplied in Prompt, or `director.previous` in Director. Keep names, wardrobe, props in hand, framing, camera movement, screen direction and speed consistent. Leave completed actions and dialogue in the previous clip.

For new speech, follow the current brief, segment direction, notes and eligible voice traits. Never restore omitted voice traits or sample delivery from the previous prompt.

When matching stills exist, inspect them in order. Their timestamps belong to the preceding clip. The latest still establishes how far the action progressed. If the plan called for opening a door but the hand is still reaching for the handle, continue the reach. With no footage, match the written closing to the assigned opening.

## Time the visible action and sound

Let F be `frame_count` and C be the held picture length in `motion.context_length` or the assigned `overlap_frames`. Use the full sampled clock. The audience sees frames in [C, F − 17). Keep these calculations out of the prompt.

1. The first C frames repeat the picture immediately before the predecessor's dropped tail. This replaces any first-frame lock. Omit its alignment and lock language. Keep any assigned Picture slots and the last keyframe at the sampled end.
2. Continue movement through the join. Give the matched framing time to register after the held frames. To keep it visible for two seconds, stay with it through sampled time 2 + C/24 seconds.
3. Sound carries for C + 17 frames. Keep the intended ambience, voices and score consistent through the handover. Start new speech and abrupt sound changes at or after (C + 17)/24 seconds. Carried sound has no Audio tag.
4. Finish essential beats and dialogue before (F − 17)/24 seconds. Keep movement and sound natural through the outgoing tail.

For example, with 192 frames and 22 held frames, picture starts at frame 22, new dialogue can start at frame 39, and frame 174 is the last visible frame. The audience sees 153 frames, or 6.375 seconds. The last keyframe still aligns to 8.00 seconds.
