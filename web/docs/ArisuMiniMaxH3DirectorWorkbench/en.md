# MiniMax H3 Director Workbench

Add **MiniMax H3 Director Workbench** to plan a film and render its segments in order. Connect its `prompt`, `video_settings`, and `resources` outputs to the matching inputs on **MiniMax H3 Hybrid to Video**.

To use a single setting elsewhere, also connect `video_settings` to **MiniMax H3 Unpack Video Settings**. Its `length` output gives the selected segment's generation frame count before trimming. Select **masked** hold and enable **Geiru drop** on Motion Context. Director budgets a 17-frame tail cut on every segment.

## Plan the Film

1. Open **Film Setup** (or **Set up the film** on an empty sequence) to write the **Film Requirements**. Use your own format, including Markdown, for the story, required events, exact words, or continuity instructions. Set the canvas size in megapixels and use the two sliders to choose a generation range within 5–15 seconds per segment. Enter an optional runtime target in minutes, including fractional minutes. The plan can run shorter or longer to give the action and dialogue the time they need.
2. Open **Asset Library** to add images, videos, or audio and give each asset a note. Mute an asset to keep it in the library and exclude it from planning. Drag an asset by its handle to reorder the library, or focus the handle and press the up or down arrow key. Each asset keeps its notes and segment bindings when moved. Select its thumbnail to edit the default crop or clip. For video, choose whether to include its soundtrack.
3. In **Film Setup**, [choose the agents](#choose-an-agent-and-review-calls) for **Director** and **Writer**. Select a **Director Skill** and optionally a **Writing Skill for the Film**. Choose **Plan the film**. The director designs the sequence, continuity, requirement coverage, transitions, bindings and writer assignments. Workbench validates the design and runs a fresh writer for each segment in order. For API or local generation, review the inputs and approve each proposed stage. Planning and refinement each have up to 60 minutes from the first call.
4. Compare the submitted requirements with the coverage the Director identified, the segments that cover each item, and the estimated runtime. Apply the plan in one edit. To change the whole sequence, edit **Film Requirements** and choose **Replan the film**. Undo restores the previous plan. If a plan exceeds the agent budget, reduce the brief or the requested scope and try again.
5. A film-wide writing skill applies to all segments except those with a locked choice. Automatic selection records the skill and its reason for each segment.

Each segment uses the film’s **Writer** agent and its assigned writing skill. It receives the film brief, outline and continuity, its assigned requirements and media, the previous ending and accepted prompt, and the next opening when available. A writer cannot modify the design or another writer's prompt.

Administrators can add a director at `user/__arisu_nodes/skills/director/<name>/SKILL.md`. Give instructions for `director.task` values `plan` (film design), `refine` (single segment), `revise` (shared revision plan) and `review` (consistency check). The host supplies the design schema and a catalog of eligible writers. Choose from their IDs and bind prepared assets by `asset_id` and `role`. The host preserves existing crop, clip and soundtrack overrides on retained bindings during revision. Leave the H3 text to the [assigned writer](../ArisuMiniMaxH3PromptWorkbench/en.md#writing-skills).

For `review`, return `corrections` only for IDs in `director.targets`, the current review group. Use `suggestions` only for IDs in `director.suggestion_targets`, which excludes every segment selected for this revision. For a whole-film revision, return an empty `suggestions` array even when Workbench splits the review. Describe issues in other groups in `checks[].detail`.

To start over, open **Film Setup**, choose **Clear all segments**, then confirm with **Clear segments**. The next plan starts from your film requirements, settings and asset library. Clearing removes all segments, prompts, the outline, continuity decisions, requirement coverage and render records from the workflow. It also discards pending drafts and cancels active planning or revision. One workflow Undo restores the applied plan, selection and render records. Previously rendered files stay on disk.

A shot change can happen within a segment. For example, if a character has no visual reference, Director can keep a cutaway and the character’s return in one generation. It can then place the boundary where the character is recognizable in the final frames that Motion Context carries into the next segment. A matching visual reference bound to the next segment can also establish the character’s appearance after a hard cut.

A film can contain up to 128 segments and 256 library assets. The saved film document is limited to 1 MiB. Each structured agent result is limited to 256 KiB of UTF-8 text, including all prompts and planning fields. The bundled writing skills' 7000-character prompt limit applies separately to each segment, before JSON escaping. The with-ref 350–500-word target applies to each prompt's detailed description. The provider’s context and output limits can be lower.

### Director documents

To [select documents by task](../ArisuMiniMaxH3PromptWorkbench/en.md#select-documents-by-task), put `workbench.json` beside the director's `SKILL.md`. This example matches the bundled director's document selection.

```json
{
  "version": 1,
  "tasks": {
    "plan": ["references/design.md", "references/plan.md"],
    "refine": ["references/design.md", "references/refine.md", "references/suggestions.md"],
    "revise": ["references/revise.md", "references/suggestions.md"],
    "review": ["references/review.md", "references/suggestions.md"]
  }
}
```

For example, a film plan uses `SKILL.md`, `design.md` and `plan.md`. Each subsequent `write` call uses the assigned writer's own folder and configuration. Without `workbench.json`, each role follows its own local text references recursively.

## Choose an agent and review calls

In **Film Setup**, choose **Director Agent** for planning and revision and **Writer Agent** for the segment prompts. Open **Settings** at the bottom left to manage [shared agents and profiles](../ArisuMiniMaxH3PromptWorkbench/en.md#agent-setup). After saving a profile, close Settings and select it in either agent menu. A normal Run uses the selected finalized segment without contacting an agent.

- **Same as Director** follows the director’s agent and model. This is the default for new and existing workflows.
- **Inherit** uses the selected agent’s saved setting for that role. A director override leaves the writer’s effort unchanged. For example, select one API profile for both roles and choose `max` for the director and `high` for the writer if the model supports both.
- **API** uses the model in the selected profile. Choose a **Reasoning effort** the provider supports. With **Inherit** and a profile set to **Model default**, Workbench omits `reasoning_effort`. The explicit `none` option requests no reasoning.
- **Codex** and **Grok Build** offer the models and effort levels available to your account. Select the same CLI explicitly in both roles to pick different models. If the saved effort is unavailable for the chosen model, **Inherit** shows the compatible default.
- For local generation, [save a profile under **Local Models**](../ArisuMiniMaxH3PromptWorkbench/en.md#local-models). Select the saved profile for either role. If the generator supports **Thinking**, choose **Inherit**, **on** or **off**.

Save the workflow to keep these choices. The same controls in **Revise Prompt** and **Revise Prompts** apply to the whole film. Edits affect future jobs and leave shared settings unchanged. Reselect API profiles after importing or duplicating a node.

For API and local generation, check **Review inputs** before approving. An API receives the film context and the listed director documents and media. A local model runs on this ComfyUI server and waits its turn on the queue. Inspect any reduced frame sampling. Render settings and source media stay unchanged.

Planning starts with one outline call. Once Director validates the outline, **Review changes** shows the writers, skills and images for the proposed sequence. Allow one further call per segment. For example, seven segments need eight calls in total on the first attempt. A segment revision takes two calls, one to revise the design and one to rewrite the selected prompt. The **Call limit** counts attempts across the whole job. With separate role settings, the first approval covers the director alone. Check the writer’s model, destination, effort and images before approving the next stage. Each API call uses its profile’s rates. Workbench totals reported costs separately for each currency. Estimates can differ from the final charge.

When **Use saved analysis** is off or unavailable, a Codex or Grok director starts automatically. Writers using the same CLI also start automatically. When the backend changes, review the writer before its first request. **Total step limit** counts each API or local call and each Docker task as one step. A CLI task can make several model calls.

For new dialogue in a reference voice, identify each speaker in **Asset Notes**. You can write with notes alone or [configure Audio Analysis](../ArisuMiniMaxH3PromptWorkbench/en.md#audio-analysis). With a previously installed Codex or Grok image, select **Update CLI** for each provider before generating.

- Add or unmute a standalone audio clip in **Asset Library**. Close the library and open **Audio Analysis** on the Director Workbench node. Choose an **Audio service** and click **Analyze audio** to review the clips at their library selections. No film plan or writing agent is required. In **Revise Prompt**, the same action uses only the selected segment’s active audio bindings, including clip overrides. Soundtracks and the previous segment’s audio stay out of analysis.
- In **Review audio**, **Upload** starts checked for each eligible clip. Uncheck any clips you want to exclude before choosing **Approve upload**. For retries, Workbench preselects the first eligible clips up to the [remaining retry limit](../ArisuMiniMaxH3PromptWorkbench/en.md#limits-and-session-cache). Adjust the selection before choosing **Approve audio retry**. Clear all checkboxes to **Continue without upload**.
- Open [**Audio Activity**](../ArisuMiniMaxH3PromptWorkbench/en.md#follow-audio-analysis) on the node or in **Review analysis** to follow each call and any reasoning the service shares. Enable **Stream responses** in the audio profile for live updates on supported services.
- Edit [voice qualities and speaking style](../ArisuMiniMaxH3PromptWorkbench/en.md#review-the-voice-and-performance), choose **Update preview** after changes and click **Save analysis result** for each result you want to keep. **Done** ends the review. The current film, draft, revision request and asset notes remain intact. Save the workflow to keep the node’s **Audio service** choice and saved results. Reselect the service after importing the workflow or duplicating the node.
- Planning, revision and continuity checks never upload or analyze recordings. **Use saved analysis** is on by default when saved results are available. Review, edit or exclude matching results before approving the director. Select the sample’s pace, tone, emotion or intensity only when it fits the new scene. Turn off **Use saved analysis** to rely on notes alone.
- With saved analysis enabled, review the proposed segments and approve the writer separately, even with **Same as Director**. Each segment receives voice descriptions only for its bound samples with matching selections. A different selection falls back to notes. The plan and earlier prompts may also mention voices. Switching providers can share that text with a new recipient.
- Manage [saved results](../ArisuMiniMaxH3PromptWorkbench/en.md#keep-a-voice-for-another-shot) in **Audio Analysis**. Choose **Review saved analysis** to edit them without a service. For a fresh analysis, select a service, check **Reanalyze saved or cached clips** if shown, click **Analyze audio** and approve the clips. Save again to replace a result.

Open **Review Draft → Activity** to follow each API call and retry. Activity shows any reasoning the provider shares. Expand **Agent response** to read the reply. Only validated replies contribute to the film draft.

With **Stream responses** on, each block of incoming data restarts the API profile’s timeout. With streaming off, the timeout covers the entire call. The director, writers, later approvals and retries share the same 60-minute limit.

Workbench accepts up to 64 MiB per API stream, including repeated event metadata. The 2 MiB reasoning preview limit only stops further updates to that preview. See [API Profiles](../ArisuMiniMaxH3PromptWorkbench/en.md#api-profiles) for the other response limits. If a stream exceeds 64 MiB, turn off **Stream responses** or lower **Reasoning effort** and start a new plan or revision. **Approve retry** uses the original settings.

A review expires after five minutes. **Cancel job** discards work in progress. The director and all writers share three retries per writing job. A separate audio analysis job has its own 60-minute window and three retries. When **Review retry** is available, you can authorize another attempt at the failed segment and resume in order. Earlier successful steps stay with the active job. An interrupted remote request may still incur a charge. If the job expires, the selected profile changes or an input file is replaced, generate again. Only a complete, validated draft can be applied. Your current film remains editable throughout.

When upgrading an existing Codex or Grok installation for batch revisions, open **Film Setup → Settings**, select the named provider, and click **Update CLI** before planning or refining a segment.

If Grok fails during planning or refinement, open **Generation Results → Activity** and expand **Grok result details**. Check the failure category, HTTP status and recognized error code when available. Workbench hides raw error messages to protect private inputs.

For HTTP 403, check `reason`. A value of `permission` means Workbench could not identify why Grok denied the request. If Grok reports `content_policy`, review the film brief, segment instructions, assets and writing skill. For `subscription` or `model_access`, check whether your plan includes the selected model.

For longer briefs and plans, open **Settings → Grok Build → Context window (tokens)**.
Keep **Model default** or choose a larger window offered by the selected model.
This window applies to roles using the configured Grok model. Other Grok models use their own default window.

## Review a Segment

The **Sequence** cards show each segment’s intent, timing, transition, asset count, and render status. Click a card to select that segment for rendering. Click **Edit** on any card to edit that segment, or **Edit Segment** below the sequence to edit the current selection. Use **+ Add** to write a segment manually. **Prompt** holds the finalized text and any rendered footage. **Direction** holds the intent, timing, transition, opening and closing states, and sequence order. **Assets & Skill** holds the bound assets and writing skill. Edits are saved as you work. Use the arrow keys to switch focused tabs; close the dialog, choose **Done**, or press Escape to return to the cards. Library assets are available to the director during planning. Only the current segment’s bindings are sent to Hybrid. Select a bound thumbnail to override the crop or clip interval for that segment. Video bindings also have a segment soundtrack setting.

Prompt tags follow the segment’s input order. For example, `<Picture 1>` refers to the first numbered picture for the selected keyframe tag setting. A saved stable tag such as `<Picture:umbrella>` follows the asset with ID `umbrella` as bindings move. A draft that refers to a video preview uses the source video's library ID. If you mute, remove, or replace a source before applying a draft, **Review Draft** identifies the affected segment. Unmute or restore the submitted source to apply that draft, or generate a new one with the current library.

To revise one segment, select it and open **Revise Prompt**. Describe the change for that segment and choose **Refine current segment**. The director reads the whole plan and revises the selected design. Its writer receives the original prompt and the revision request. For a continuation, Director verifies the previous take’s saved video and samples its final seconds on the CPU. These stills remain available if you remove the latent. If the video is missing or cannot be read, Director uses the film plan alone. If the new design opens with a cut, the writer receives no predecessor stills. The draft review shows which context it used. Include any sound you heard or want to change in the request. Review the proposed replacement before applying it. You can [follow suggestions](#follow-suggestions-and-correct-a-draft) for other segments before or after applying this change.

## Revise several prompts

Open **Revise Prompts** beside **+ Add** in **Sequence**. The current render selection stays in place.

1. Choose **Entire film**, **Selected segments** or **Current segment**. For a range, click the first checkbox and Shift-click the last. Use **Invert** to switch the selection. Assign a writing skill to each target before starting.
2. Enter one **Revision request**. Include the details to preserve. For example, “Give the courier a blue coat whenever she appears. Keep the dialogue and the station clock unchanged.”
3. Choose **Prompts only** to keep the shot directions. **Prompts and direction** also updates each target's intent, opening and closing. When you select every segment, this mode also revises the outline, continuity and story coverage. To retain your request for future plans, select **Append request to Film Requirements** and review the proposed text.
4. Leave **Check continuity after revision** on for a separate Director check. Start the revision and approve the requested stages. Review the proposed prompts, directions, preserved details, conflicts and checks in **Review Draft**. Inspect the joins yourself. A model can miss a mismatch.

Both modes preserve segment count, order, timing, transitions, overlap, asset bindings, crop and clip selections, soundtrack choices and writing skills. To change the structure, use **Replan the film**.

The director reads the full film, including prompts outside the selection. Only media bound to the targets is prepared. The writers work in playback order. Each receives the original request, shared rules, its own instruction, original prompt, selected media and adjacent story states. A writer can see the preceding writer's new prompt. A continuation can use verified tail frames from an unchanged predecessor chain. A revision earlier in that chain makes the old frames unsuitable until a cut. The writer then uses the written handoff. Applying a changed prompt can require rendering it and subsequent continuations again. Existing files stay on disk.

Allow one planning step, one step per target and one optional continuity check. For eight targets, expect ten steps with the check enabled. The check uses the Director agent, even when a different agent wrote the prompts. If the comparison exceeds the input budget, Workbench can request separate approvals for smaller groups. Groups share the same rules and include both sides of each join. If the initial plan or a single group cannot fit, reduce the material or choose a larger context window.

## Follow suggestions and correct a draft

In **Review Draft**, check the target, reason and instruction under **Suggested revisions**. Required and recommended items start checked. Optional items start unchecked. Choose **Revise selected** to run another revision with those instructions and your original request. Older custom directors can still return text-only advice. To make an item actionable, return `segment_id`, `category`, `priority` (`required`, `recommended` or `optional`), `reason`, `instruction` and a `preserve` list.

- Before Apply, the next request uses a temporary copy that includes the pending changes. Earlier changes stay fixed. After Apply, you can still extend the draft while the film matches the proposal.
- Under **Suggested corrections**, choose **Fix selected** to revise flagged targets. You can run up to two correction rounds per draft. Each follow-up starts a new job with its own approvals and limits. New suggestions always need a choice. Check **Previous draft review** for earlier findings when available.
- A failed or cancelled follow-up leaves the preceding draft available. A change to the film or a bound asset can prevent application. Restore the submitted state or start a new revision.
- **Apply to Workbench** saves the combined draft in one edit. Undo restores the state immediately before that Apply. Unapplied drafts and suggestions are session data.

## Render and Resume

To use the render controls, connect one Motion Context Load Latent to Motion Context. Feed Hybrid’s conditioning and latent into Motion Context. Connect Motion Context’s `conditioning` and `latent` outputs to SelfLift. A **SamplerCustomAdvanced** can take that latent and a **Basic Guider** built from the same conditioning. Connect the sampled latent to Motion Context Save Latent and to both VAE decoders. Feed the decoded picture and sound through Motion Context Trim. Connect Motion Context’s `trim_frames` and `geiru_drop` outputs to the corresponding Trim inputs. Set Trim and Create Video to 24 fps and connect both trimmed outputs to Create Video. Connect Create Video to **Save Video** or **Save Video Segment**. When several savers follow Create Video, choose a **Video saver for renders**.

Motion Context and the sampler can live in a subgraph. The optional previous latent and `trim_frames` inputs on SelfLift help reconstruct the carried picture at low resolution. Bypass H3 Join Match when using masked hold. Connect Motion Context's `trim_frames` and `geiru_drop` to Save Latent's `pin_frames` and `geiru_drop`, respectively. Connect the finalized prompt to the saver's `prompt` input to record the text with the take. Director runs **Motion Context Save Latent** and the selected video saver in the same render.

The generation range applies to requested seconds. Set both sliders to the same value to request a fixed duration. The backend converts each request to frames at 24 fps and aligns it upward on the H3 grid. For example, 15 seconds produces 362 frames (about 15.08 seconds). A continuation cuts its carried overlap from the start of the picture and soundtrack. Every segment, including a cut, also loses its last 17 frames. A 362-frame continuation with 22 frames of overlap then delivers 323 frames. The timeline, planning prompts and saved take revisions account for this cut. Keep complete dialogue and required actions within the delivered frames.

Motion Context's masked hold requires the carried picture and sound each to occupy less than half the incoming latent. The carried sound spans the overlap and the predecessor's 17-frame tail. For a 124-frame segment, 22 or 39 frames of overlap fit. A 56-frame overlap needs at least 158 sampled frames. Plan the opening from the predecessor's closing framing even before a take exists. Allow the carried sound to hand over before introducing new speech, and keep any essential closing pose visible before the tail cut.

Each take gets its own directory, which holds its video and its latent. With **Save Video**, or with a blank project on **Save Video Segment**, that is `arisu_director/<take id>/` under the ComfyUI output directory. With a project `P` on **Save Video Segment** it is `P/director/<take id>/`, beside the project's other videos, and the take is published with a record that **Assemble Video** can list. Director reads the project before the run, so type it on the saver or build it with **Path Builder**, string primitives, or **Concatenate Text**. In that directory, **Save Video Segment** writes `clip.mp4` and **Motion Context Save Latent** writes `clip_00001.safetensors`. Each segment keeps its own UUID when moved or edited. Assemble Video groups rerenders by this identity and shows the segment number alongside a still. Changing the project affects later renders. Earlier takes stay where they were saved and remain usable.

**Render current segment** renders the selected segment. **Render remaining segments** works forward from the selection and checks completed takes before submitting another generation. Stopping lets the current render finish. A continuation needs a current predecessor take with both its video and latent in the recorded UUID directory. A card that shows **Latent removed** still has its footage for playback, revision and assembly. Render that segment again to restore its latent before rendering a continuation.

A saved continuation whose render record predates hold-mode tracking shows **Needs rerender**. Its video remains available for playback and assembly. Render it again to resume that chain. Existing hard cuts can still serve as predecessors.

Save the workflow to keep the applied film, library, segment selection, and render records. Keep the corresponding rendered videos and latent files under the ComfyUI output directory to resume. Planning drafts and agent activity live in the open workflow. A normal ComfyUI Run emits the selected segment’s finalized outputs. Use the Director render buttons to record takes for later segments.
