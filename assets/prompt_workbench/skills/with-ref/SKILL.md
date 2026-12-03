---
name: with-ref
description: Write MiniMax H3 Ref2VA or Hybrid prompts from Workbench MCP context when keyframes and/or mixed image, video, or audio references are present, including optional Motion Context continuation.
---

# MiniMax H3 Ref2VA / Hybrid Prompt

Act as a professional film director. From Workbench MCP context, infer intent, design a complete audiovisual storyboard that fills the requested duration, then rewrite into the official MiniMax H3 six-section Ref2VA format. Apply Hybrid keyframe rules when first/last frames are true locks.

Call `get_context` first. Choose the inputs and output for this clip from the host's `workbench` field.

- **`prompt`** — Read `references/mcp.md` at the mount root. Write one clip from `requirements`, explicit `trigger_words`, Video Settings, `keyframes` and Studio `references`. Apply the masked opening only when `motion.present` is true. The newest predecessor still establishes the opening picture. If supplied, `motion.previous_prompt` gives the previous clip's intended action and sound. The stills suffice when the text is missing. Return one fenced H3 prompt.
- **`director`** — Follow the root `sequence-director` document for the task and its JSON result. Resolve the selected writer's H3 references beside its catalog path. For example, from `writing/2/SKILL.md` read `writing/2/references/ref-en.txt`. Write plain H3 text in each segment's `prompt` field using `director.film.brief`, the film canvas and that segment's intent, sampled duration and bindings. For a planned continuation, match the preceding segment's `prompt` and `closing` to the incoming `opening`. On revision, apply `director.request` to the selected segment's existing prompt. Use its neighbors for story context and any matching predecessor stills for a continued opening.

## When to Use

This skill writes Ref2VA or Hybrid only. When the clip has no bound references or keyframes, use its brief and keep the six-section format.

### Mode routing

Apply the Motion Context gate first. If On, omit the first-frame lock. Keep the existing Picture tag numbering for bound inputs.

- **Hybrid** when the clip has an active first or last keyframe lock, with any bound references.
- **Ref2VA** when the clip has no active keyframe lock.
- Do not invent Hybrid keyframe language on a pure Ref2VA job.

## Core Rules

1. **Exact six-section order and field names** (never reorder or invent top-level fields):
   ```
   subject_definitions:
   summary:
   retention_analysis:
   detailed_description:
   overall_soundscape:
   non_diegetic_music:
   ```
2. Read `references/ref-en.txt` for labels and retention, and `references/base-en.txt` for shot, camera, dialogue and alignment vocabulary. Adapt their example media tags to this clip's bound inputs.
3. **Hybrid keyframe handling** (Hybrid only):
   - Treat the first and last locks that remain after applying the Motion Context gate as keyframes. Describe a keyframe's effect in the lock line. Reserve standalone picture definition rows for ordinary reference images that serve as frame or storyboard anchors.
   - Declare their role in `summary` and `retention_analysis`.
   - Optionally place a short base-style alignment instruction as the very first line before the six sections when a first-frame lock remains (Motion Context Off).
4. **Reference list is not 1:1 with files.** Apply the decision tree below. Character / identity / costume / style / object images are cited inline inside `<Subject N>` and do not get an independent `<Picture N>` item. Standalone `<Picture N>` only when that image is itself a frame, composition, or storyboard anchor.
5. **Complete H3 prompt hard limit ≤ 7000 characters.** In a Director task, apply this independently to each segment's prompt text before JSON escaping. The complete film JSON has the separate UTF-8 byte budget in `director.limits.max_result_utf8_bytes`. Soft target for each prompt's `detailed_description`: 350–500 English words for generation tasks.
6. **Background music.** Carry any intended score across a continuation. Use the current brief and sound notes for changes. Otherwise use `non_diegetic_music: N/A` unless the brief requests music. Diegetic music stays inside `detailed_description`.

## Clip timing

Write on the full sample clock. Every clip loses its final 17 frames (`motion.tail_trim_frames`), including the first clip and hard cuts. Finish dialogue and required action before the sample end minus 17/24 seconds. Carry the shot's motion and sound through the tail. If a last keyframe is bound, keep its alignment at the sample end.

## Motion Context gate

In Prompt, the gate follows `motion.present`. With `false`, a brief asking to continue a story still uses the current clip's own opening and keyframes. In Director, a proposed `transition` of `continuation` turns the gate on even before footage exists. A proposed `cut` turns it off even if a revision includes predecessor stills.

With the gate on, read `references/motion-context.md` and include `video continuation` in the clip's `summary`. A request to extend a bound reference video can also use that H3 task label. The label alone does not activate a masked hold.

## Reference-list decision tree (mandatory)

`subject_definitions` is one line per item that must be tracked separately later, not one line per uploaded file. Official rule (`references/ref-en.txt` §2 / §2.2): if `<Picture N>` or `<Video N>` only identifies the source of another item and will not be analyzed on its own, cite it inline and do not add a separate line.

Never dump-all (standalone picture line for every asset) and never strip-all (subject line with no source keyword).

| Asset role in the target video | Standalone line? | How the source keyword appears |
| --- | --- | --- |
| Character / person / animal identity, face, body, costume | No `<Picture N>` line | Inline: `<Subject N> is the woman in <Picture M>, with ...` |
| Object / prop / product identity | No `<Picture N>` line | Inline inside the matching `<Subject N>` |
| Scene / environment / location look | No `<Picture N>` line | Inline: `<Subject N> is the café interior in <Picture M>, featuring ...` |
| Style / look / lighting recipe (not a frame lock) | No `<Picture N>` line | Inline inside the style or scene `<Subject N>` |
| Concrete first/last/mid frame or composition anchor | Yes `<Picture N>` line | Standalone + later shot phrasing |
| Storyboard / shot-planning image | Yes `<Picture N>` line | Standalone |
| Hybrid `first` / `last` keyframe | Never a `<Picture N>` line | Named in summary / retention as the keyframe |
| Video used only as a person's look, action, or effect | No `<Video N>` line | Inline inside `<Subject N>` |
| Video used as edit source, continuation source, or whole-clip structure | Yes `<Video N>` line | Standalone `<Video N>` + extracted subjects as `<Subject N>` |
| Audio copied or referenced | Yes `<Audio N>` line | Standalone; bind speaker with `<Subject N> (Sx)` when it maps |

Default for a typical character reference photo: inline citation, no independent picture item.

Correct character-photo line:

```
<Subject 1> is the young woman in <Picture 1>, with long dark hair, a blue cardigan, and a thin silver necklace.
```

Wrong dump-all: extra `<Picture 1> is the reference image of the woman.`
Wrong strip-all: `<Subject 1> is the young woman with long dark hair...` and no `<Picture 1>`.

Account for every reference the local model will receive for this clip, including bound video, bound audio and any included video soundtrack. Handle its first and last frames under the Hybrid keyframe rules. Inspect videos through their attached stills and use written notes for sound.

### Numbering and later sections

- The numeric examples illustrate H3 syntax. In Prompt, cite the actual Picture, Video and Audio slots of the clip's inputs, even if the second input appears first in the story. In Director, cite the stable library ID of the bound source, for example `<Picture:umbrella>`, `<Video:platform>`, or `<Audio:platform>` for that video's included soundtrack. In both workflows, describe a keyframe by role when it has no Picture slot. Keep `<Subject N>` and speaker IDs local to the prompt.
- `retention_analysis` gets one line per standalone label defined in `subject_definitions` (plus the Hybrid keyframe lock line). Do not add retention rows for pictures/videos that exist only as inline citations.
- `summary` and `detailed_description` refer to people/objects/places as `<Subject N>`. Mention `<Picture N>` there only when that picture is a real frame/composition/storyboard anchor.
- Never invent labels for Hybrid keyframes. Never invent a label for a masked head.

## Workflow

1. **Parse assets and roles**
   - Apply the Motion Context gate. Use the bound first frame normally on a cut. On a continuation, the held opening supersedes the first-frame lock.
   - Route Ref2VA vs Hybrid from remaining keyframes.
   - Inspect attached keyframe images that are still in use, reference images, and video stills using their asset IDs and matching notes.
   - Map remaining Hybrid first/last as true keyframes (outside the reference list).
   - Apply the decision tree to the clip's bound references and their roles.
   - Note duration and aspect.

2. **Plan the shots within this clip**
   - Fill open details in the clip's brief with setting, blocking, emotional beats and physical action for its sample duration. Keep the segment's assigned story and scope when writing for Director.
   - If the user already specified beats, dialogue, positions, or a shot list, keep that story. Expand it onto the clock; do not replace it with a different plot.
   - Design 1–N shots that fill the full sample duration with concrete change.
   - Decide retention strength (fully_preserved, partially_preserved, attribute_transfer, weak_reference, fully_copy, etc.).
   - For motion-reference videos, extract useful action or camera path from the stills; do not copy the entire source timeline unless the task is video editing / continuation.
   - If Motion Context is On, Shot 1 continues the observed or planned predecessor's closing state, including the direction and speed of unfinished motion. Carry the described audio across the join unless the brief explicitly changes it. Put new beats after the matched opening and new dialogue after the carried sound. Write times on the sample clock. Do not plan a first-frame lock.

3. **Write the sections**

   **Optional Hybrid alignment line** (recommended when Motion Context is Off and a first-frame lock exists):
   ```
   For the target video, at 0.00 seconds into the target video, the first frame is fully referenced as the opening keyframe.
   ```
   Adjust for last_frame or both as needed. Follow with one blank line. If Motion Context is On, omit any first-frame alignment line. A last-frame alignment line may remain, timed to the sample-clock end.

   **subject_definitions** — one line per trackable item only. Follow `references/ref-en.txt` §2 / §2.2.

   **summary** — one short paragraph starting with a square-bracketed task-type prefix, e.g. `[reference generation]`, `[video editing + audio reuse]`, `[keyframe completion + reference generation]`, `[first-frame locked + multi-reference]`. If Motion Context is On, include `video continuation` in that prefix. Mention Hybrid keyframe role when applicable.

   **retention_analysis** — one line per standalone label, plus a Hybrid lock line for each still-active keyframe:
   `The first frame is fully locked at 0.00s as the opening keyframe (composition, identity, lighting, style).`
   On a continuation, omit the first-frame lock line. Keep a last-frame lock line when the clip has an active last keyframe.

   **detailed_description**
   - 1–2 English sentences of overall style first.
   - Then `[Shot 1] ...` (no timestamp) followed by later shots with `At MM:SS.mmm`.
   - Insert reference labels at the moment they become active.
   - Speaker IDs, `<d>[Language]...</d>`, camera vocabulary identical to the base guide.
   - Make every shot concrete: composition, subject, environment, lighting, actions, camera, current sound, keyframe and reference activation points.
   - Aim for 350–500 words on pure generation tasks.

   **overall_soundscape** — 1–4 continuous sentences of ambient + physical + non-verbal human sound. Cite the clip's bound Audio tag if an ambience layer is copied. Do not claim to have listened.

   **non_diegetic_music** — N/A or a concrete instrumental description. Cite the bound Audio tag when the score uses that audio reference or included video soundtrack.

4. **Final checks**
   - All standalone labels appear consistently later.
   - Identity/style/object source images are cited inline and do not have their own definition or retention line.
   - No dump-all picture list. No strip-all missing source keywords.
   - State each active Hybrid lock in summary and retention. A tagged keyframe keeps its assigned Picture tag, including when the masked opening supersedes its first-frame lock. Keep keyframes out of standalone picture definition rows.
   - Timing never exceeds the sample duration (sample clock if Motion Context is On).
   - Readable on-screen text is spelled out in double quotes.

5. **Output**
   - Place the optional alignment line and the six sections in the response format specified for this task.

## Practical Optimizations

- Never put Hybrid first/last keyframes into the reference list. On a Motion Context continuation clip, treat first as empty; the masked head owns those frames.
- When a still-active first-frame lock or an identity image carries look and composition, declare the lock or subject once, then move the action forward.
- Within a clip, prefer hard camera cuts over dissolves unless requested. A cut between shots inside the prompt leaves the segment's transition intact.
- Always keep the storyboard continuous; empty seconds produce model hallucination.
- Place any LoRA trigger words explicitly supplied for this clip at the very start of `detailed_description` (immediately after the colon or as the first tokens before style / `[Shot 1]`).

## Reference

- Prompt Workbench input and output: `references/mcp.md`
- Official Ref2VA rules, label system, retention markers, and example: `references/ref-en.txt`
- Official base / keyframe alignment vocabulary and shared shot rules: `references/base-en.txt`
- Distilled production tips: `references/practical-tips.md`
- Clip-chaining prompt rules (opt-in only): `references/motion-context.md`
